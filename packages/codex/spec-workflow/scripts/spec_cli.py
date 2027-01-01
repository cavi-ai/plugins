#!/usr/bin/env python3
"""Thin CLI entrypoint and backward-compatible facade for spec-workflow."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from spec_workflow import gates, graph, io_lock, lanes, parser, render, state  # noqa: E402
from spec_workflow.evidence import command_resume, command_verify  # noqa: E402
from spec_workflow.gates import (  # noqa: E402
    _check_git_hygiene,
    _check_test_secret_hygiene,
    _is_exempt_untracked_git_path,
    _is_forbidden_git_path,
    _is_test_path,
    _parse_diff_plus_file,
    build_validation,
    command_ci,
    command_gate,
    command_review,
    command_validate,
    spec_quality_metrics,
)
from spec_workflow.graph import (  # noqa: E402
    GraphAdapter,
    compute_spec_hash,
    git_head_sha,
    is_git_repo,
    load_graph_insights,
)
from spec_workflow.io_lock import (  # noqa: E402
    DEFAULT_CONSTRAINTS,
    DEFAULT_MAX_CONTEXT,
    IMPLEMENT_CATEGORY_VALUES,
    LIGHT_REQUIRED_SECTIONS,
    PLUGIN_ROOT,
    REQUIRED_SECTIONS,
    SCRIPT_DIR,
    STATUS_VALUES,
    TEMPLATES_DIR,
    clean_inline_markdown,
    ensure_safe_path,
    load_json,
    locked_specs,
    relative_display,
    render_template,
    write_json,
    write_text,
)
from spec_workflow.lanes import (  # noqa: E402
    command_implement,
    command_lanes,
    command_next,
    plan_execution_waves,
)
from spec_workflow.parser import (  # noqa: E402
    _normalize_file_candidate,
    _normalize_scope_path,
    _paths_overlap,
    build_light_spec_context,
    build_spec_context,
    evidence_fragments,
    extract_affected_files,
    extract_file_paths,
    first_heading_title,
    parse_analysis_blueprint,
    parse_execution_section,
    parse_markdown_sections,
    parse_spec_sections,
    scopes_overlap,
    split_bullet_title,
)
from spec_workflow.render import (  # noqa: E402
    compact_gate_payload,
    compact_lane_payload,
    compact_lanes_payload,
    compact_list_payload,
    compact_next_payload,
    compact_validate_payload,
    format_lanes_dispatch,
    json_compact_dumps,
    render_completion_document,
    render_gate_markdown,
    render_lanes_diagram,
    render_lanes_markdown,
    render_list,
    render_tracker,
)
from spec_workflow.state import (  # noqa: E402
    command_complete,
    command_init,
    command_preview,
    command_publish,
    command_track,
    create_feature_from_analysis,
    find_target_record,
    is_work_item,
    open_feature,
    resolve_init_analysis_arg,
    resolve_target,
    save_feature,
    sync_feature,
    sync_state,
)


def _plugin_version() -> str:
    try:
        return str(json.loads((PLUGIN_ROOT / "plugin.json").read_text(encoding="utf-8")).get("version") or "unknown")
    except (OSError, ValueError):
        return "unknown"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Spec workflow CLI")
    parser.add_argument("--version", action="version", version=f"spec-workflow {_plugin_version()}")
    parser.add_argument("--repo-root", default=".", help="Repository root. Defaults to the current working directory.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser("init", help="Create specs from an analysis file.")
    init_parser.add_argument("analysis_path", nargs="?", help="Path to the source analysis markdown file.")
    init_parser.add_argument("--analysis", dest="analysis_flag", help="Path to the source analysis markdown file.")
    init_parser.add_argument("--light", action="store_true", help="Create a flat single-item light feature folder (<= 4 files, <= 4 KB) for small 1-3 file fixes.")

    preview = subparsers.add_parser("preview", help="Inspect planned items and dependencies without writing.")
    preview.add_argument("analysis_path", nargs="?")
    preview.add_argument("--analysis", dest="analysis_flag")
    preview.add_argument("--light", action="store_true")

    verify = subparsers.add_parser("verify", help="Run an explicit check and record its output for named work items.")
    verify.add_argument("--target", action="append", required=True, help="Repeat for each covered item.")
    verify.add_argument("--cwd", default=".", help="Working directory under the repository.")
    verify.add_argument("--timeout", type=int, default=600, help="Command timeout in seconds (default: 600).")
    verify.add_argument("--from-lane", action="store_true", help="Run the lane's unambiguous verification command.")
    verify.add_argument("argv", nargs=argparse.REMAINDER, help="-- PROGRAM [ARG ...]")

    resume = subparsers.add_parser("resume", help="Identify work items with missing or stale verification.")
    resume.add_argument("--feature", required=True)

    subparsers.add_parser("sync-state", help="Rescan .specs and rebuild state.json and index.json.")

    next_parser = subparsers.add_parser("next", help="Return the current or next work item.")
    next_parser.add_argument("--feature", help="Limit the search to one feature ID.")
    next_parser.add_argument("--compact", action="store_true", help="Emit minified compact JSON without verbose fields.")
    next_parser.add_argument("--max-context", type=int, default=DEFAULT_MAX_CONTEXT,
                             help=f"Maximum read_only_context neighbors per lane (default: {DEFAULT_MAX_CONTEXT}).")
    next_parser.add_argument("--no-graph", action="store_true", help="Disable .code-review-graph/graph.db lookup.")
    next_parser.add_argument("--strict-graph", action="store_true", help="Serialize all cross-spec graph edges.")
    next_parser.add_argument("--cross-phase", action="store_true", help="Allow parallel scheduling across phases.")

    lanes_parser = subparsers.add_parser("lanes", help="Plan deterministic parallel execution waves.")
    lanes_parser.add_argument("--target", help="Feature or phase ID to partition into waves.")
    lanes_parser.add_argument("--format", choices=("json", "markdown", "diagram", "dispatch"), default="json")
    lanes_parser.add_argument("--compact", action="store_true", help="Emit minified compact JSON without verbose fields.")
    lanes_parser.add_argument("--max-context", type=int, default=DEFAULT_MAX_CONTEXT,
                              help=f"Maximum read_only_context neighbors per lane (default: {DEFAULT_MAX_CONTEXT}).")
    lanes_parser.add_argument("--write-handoffs", action="store_true", help="Generate handoff markdown for each lane.")
    lanes_parser.add_argument("--no-graph", action="store_true", help="Disable .code-review-graph/graph.db lookup.")
    lanes_parser.add_argument("--strict-graph", action="store_true", help="Serialize all cross-spec graph edges.")
    lanes_parser.add_argument("--cross-phase", action="store_true", help="Allow parallel scheduling across phases.")

    list_parser = subparsers.add_parser("list", help="List feature, phase, or spec IDs.")
    list_parser.add_argument("--level", choices=("all", "feature", "phase", "spec"), default="all")
    list_parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    list_parser.add_argument("--compact", action="store_true", help="Emit minified compact JSON with essential fields only.")

    validate_parser = subparsers.add_parser("validate", help="Validate a feature, phase, or spec ID.")
    validate_parser.add_argument("--target", required=True)
    validate_parser.add_argument("--compact", action="store_true", help="Emit minified compact validation summary JSON.")

    track_parser = subparsers.add_parser("track", help="Update status and notes for a target ID.")
    track_parser.add_argument("--target", required=True)
    track_parser.add_argument("--status", required=True, choices=STATUS_VALUES)
    track_parser.add_argument("--note")
    track_parser.add_argument("--verified-by", action="append", default=[], help="Historical command note. Use verify for gate evidence.")

    review_parser = subparsers.add_parser("review", help="Record an independent review verdict.")
    review_parser.add_argument("--target", required=True)
    review_parser.add_argument("--verdict", required=True, choices=("approve", "changes-requested"))
    review_parser.add_argument("--reviewer", required=True)
    review_parser.add_argument("--note")

    ci_parser = subparsers.add_parser("ci", help="Record CI verification status for a feature.")
    ci_parser.add_argument("--feature", required=True)
    ci_parser.add_argument("--status", choices=("passed", "failed", "pending"))
    ci_parser.add_argument("--from-gh", action="store_true", help="Query live GitHub check-runs and commit statuses for HEAD.")
    ci_parser.add_argument("--pr", help="Optional PR number associated with --from-gh.")
    ci_parser.add_argument("--ref")
    ci_parser.add_argument("--note")

    gate_parser = subparsers.add_parser("gate", help="Evaluate quality gates for a feature stage.")
    gate_parser.add_argument("--feature", required=True)
    gate_parser.add_argument("--stage", required=True, choices=("pre-dispatch", "pre-pr", "done"))
    gate_parser.add_argument("--format", choices=("json", "markdown"), default="json")
    gate_parser.add_argument("--compact", action="store_true", help="Emit minified compact gate verdict JSON.")
    gate_parser.add_argument("--live-ci", action="store_true", help="Verify live GitHub CI checks for HEAD on stage=done.")

    complete_parser = subparsers.add_parser("complete", help="Write .completed.md for a feature.")
    complete_parser.add_argument("--feature", required=True)

    publish_parser = subparsers.add_parser("publish", help="Write a numbered completion note under docs/completed.")
    publish_parser.add_argument("--feature", required=True)
    publish_parser.add_argument("--docs-dir")
    publish_parser.add_argument("--preview", action="store_true", help="Show the document without publishing.")
    publish_parser.add_argument("--live-ci", action="store_true", help="Verify live GitHub CI checks for HEAD before publishing.")
    for reader in (gate_parser, complete_parser, publish_parser):
        reader.add_argument("--trusted-signers", type=Path, help="Require SSH signatures using this external allowed signers file.")
    for writer in (review_parser, ci_parser):
        group = writer.add_mutually_exclusive_group()
        group.add_argument("--print-payload", action="store_true", help="Print the exact bytes to sign without recording.")
        group.add_argument("--signature", type=Path, help="Record a detached SSH signature of the payload.")

    implement_parser = subparsers.add_parser("implement", help="Write a reference-only implementation handoff.")
    implement_parser.add_argument("--target", required=True)
    implement_parser.add_argument("--out")
    implement_parser.add_argument("--category", choices=IMPLEMENT_CATEGORY_VALUES)
    implement_parser.add_argument("--no-graph", action="store_true", help="Disable .code-review-graph/graph.db lookup.")

    doctor_parser = subparsers.add_parser("doctor", help="Run read-only environment and repository health checks.")
    doctor_parser.add_argument("--format", choices=("json", "markdown"), default="json")
    doctor_parser.add_argument("--compact", action="store_true", help="Emit minified compact doctor JSON.")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    repo_root = Path(args.repo_root).expanduser().resolve()
    compact_mode = bool(getattr(args, "compact", False))

    try:
        if args.command == "preview":
            analysis = resolve_init_analysis_arg(args.analysis_path, args.analysis_flag)
            result = command_preview(repo_root, analysis, light=args.light)
            print(json.dumps(result, indent=2))
            return 0 if result["ok"] else 1
        if args.command == "verify":
            if args.from_lane and args.argv:
                raise SystemExit("--from-lane cannot be combined with an explicit command after --.")
            argv = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
            result = command_verify(
                repo_root, args.target, argv, args.cwd, timeout=args.timeout,
                from_lane=args.from_lane, lane_resolver=lanes.resolve_lane_verification_command,
            )
            print(json.dumps(result, indent=2))
            return 0 if result["passed"] else 1
        if args.command == "resume":
            print(json.dumps(command_resume(repo_root, args.feature), indent=2))
            return 0
        if args.command == "init":
            analysis_arg = resolve_init_analysis_arg(args.analysis_path, args.analysis_flag)
            state = command_init(repo_root, analysis_arg, light=args.light)
            payload: dict[str, Any] = {
                "feature_id": state["feature_id"],
                "path": relative_display(repo_root / ".specs" / state["feature_folder"], repo_root),
            }
            if state.get("mode") == "light":
                payload["mode"] = "light"
            print(json.dumps(payload, indent=2))
            return 0
        if args.command == "sync-state":
            index = sync_state(repo_root)
            print(json.dumps({"features": len(index["features"]), "phases": len(index["phases"]), "specs": len(index["specs"])}, indent=2))
            return 0
        if args.command == "next":
            result = command_next(
                repo_root, args.feature, use_graph=not args.no_graph, strict_graph=args.strict_graph,
                cross_phase=args.cross_phase, max_context=args.max_context,
            )
            if args.compact:
                print(json_compact_dumps(compact_next_payload(result)))
            else:
                print(json.dumps(result, indent=2))
            return 0
        if args.command == "lanes":
            plan = command_lanes(repo_root, args.target, use_graph=not args.no_graph, strict_graph=args.strict_graph,
                                 cross_phase=args.cross_phase, write_handoffs=args.write_handoffs, max_context=args.max_context)
            if args.format == "dispatch":
                print(json_compact_dumps(format_lanes_dispatch(plan)))
            elif args.compact:
                print(json_compact_dumps(compact_lanes_payload(plan)))
            elif args.format == "markdown":
                print(render_lanes_markdown(plan))
            elif args.format == "diagram":
                print(render_lanes_diagram(plan))
            else:
                print(json.dumps(plan, indent=2))
            return 0
        if args.command == "list":
            index = sync_state(repo_root)
            if args.compact:
                print(json_compact_dumps(compact_list_payload(index, args.level)))
            elif args.format == "json":
                key = {"feature": "features", "phase": "phases", "spec": "specs"}.get(args.level)
                payload = index[key] if key else {k: index[k] for k in ("features", "phases", "specs")}
                print(json.dumps(payload, indent=2))
            else:
                print(render_list(index, args.level))
            return 0
        if args.command == "validate":
            result = command_validate(repo_root, args.target)
            if args.compact:
                print(json_compact_dumps(compact_validate_payload(result)))
            else:
                print(json.dumps(result, indent=2))
            return 0
        if args.command == "track":
            state = command_track(repo_root, args.target, args.status, args.note, verified_by=args.verified_by)
            _kind, target_record = find_target_record(state, args.target)
            print(json.dumps({"target_id": args.target, "status": target_record["status"], "feature_id": state["feature_id"],
                              "feature_status": state["status"], "verified_by": target_record.get("verified_by", [])}, indent=2))
            return 0
        if args.command == "review":
            result = command_review(repo_root, args.target, args.verdict, args.reviewer, args.note,
                                    signature=args.signature, print_payload=args.print_payload)
            if args.print_payload:
                sys.stdout.write(result["payload"])
            else:
                print(json.dumps(result, indent=2))
            return 0
        if args.command == "ci":
            if not args.from_gh and not args.status:
                raise SystemExit("Supply --status or --from-gh.")
            result = command_ci(repo_root, args.feature, args.status, args.ref, args.note, from_gh=args.from_gh,
                                pr=args.pr, signature=args.signature, print_payload=args.print_payload)
            if args.print_payload:
                sys.stdout.write(result["payload"])
                return 0
            print(json.dumps(result, indent=2))
            return 1 if args.from_gh and result.get("status") != "passed" else 0
        if args.command == "gate":
            try:
                result = command_gate(repo_root, args.feature, args.stage,
                                      trusted_signers=args.trusted_signers, live_ci=args.live_ci)
            except SystemExit as exc:
                result = {"feature_id": args.feature, "stage": args.stage, "passed": False,
                          "checks": [{"name": "input", "passed": False, "detail": str(exc)}],
                          "blockers": [str(exc)]}
            if args.compact:
                print(json_compact_dumps(compact_gate_payload(result)))
            elif args.format == "markdown":
                print(render_gate_markdown(result))
            else:
                print(json.dumps(result, indent=2))
            return 0 if result["passed"] else 1
        if args.command == "complete":
            print(json.dumps(command_complete(repo_root, args.feature, trusted_signers=args.trusted_signers), indent=2))
            return 0
        if args.command == "publish":
            docs_dir = Path(args.docs_dir).expanduser() if args.docs_dir else None
            result = command_publish(repo_root, args.feature, docs_dir, preview=args.preview,
                                     trusted_signers=args.trusted_signers, live_ci=args.live_ci)
            print(json.dumps(result, indent=2))
            return 0
        if args.command == "implement":
            result = command_implement(
                repo_root, args.target, out_path=args.out, category_override=args.category, use_graph=not args.no_graph,
            )
            print(json.dumps(result, indent=2))
            return 0
        if args.command == "doctor":
            result = gates.command_doctor(repo_root)
            if args.compact:
                print(json_compact_dumps(render.compact_doctor_payload(result)))
            elif args.format == "markdown":
                print(render.format_doctor_markdown(result))
            else:
                print(json.dumps(result, indent=2))
            return 0 if result["ok"] else 1
    except SystemExit as exc:
        if compact_mode and isinstance(exc.code, str) and exc.code:
            print(json_compact_dumps({"v": render.COMPACT_SCHEMA_VERSION, "ok": False, "error": exc.code}))
            return 1
        raise exc
    except Exception as exc:  # pragma: no cover - defensive CLI guard
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
