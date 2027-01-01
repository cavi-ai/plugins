"""Markdown, ASCII diagram, and compact JSON output formatters."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .io_lock import COMPLETION_SECTIONS, escape_table_cell

COMPACT_SCHEMA_VERSION = 1


def _collapse_single_line(text: Any) -> str:
    return re.sub(r"\s*[\r\n]+\s*", " ", str(text)).strip()


def render_tracker(state: dict[str, Any], repo_root: Path) -> str:
    phase_lookup = {phase["id"]: phase for phase in state["phases"]}
    validations_by_target: dict[str, list[dict[str, Any]]] = {}
    for validation in state["validations"]:
        target_id = validation.get("target_id")
        if not target_id:
            continue
        validations_by_target.setdefault(target_id, []).append(validation)

    feature_validations = validations_by_target.get(state["feature_id"], [])
    last_feature_validation = (
        f"{feature_validations[-1]['date']} (`{feature_validations[-1]['path']}`)"
        if feature_validations
        else "-"
    )

    is_light = state.get("mode") == "light"
    lines = [
        f"# Tracker — {state['feature_title']}",
        "",
        "## Overview",
        f"- Feature ID: `{state['feature_id']}`",
    ]
    if is_light:
        lines.append("- Mode: `light`")
    lines.extend(
        [
            f"- Source Analysis: `{state['analysis_source']}`" if state.get("analysis_source") else "- Source Analysis: not recorded",
            f"- Status: `{state['status']}`",
            f"- Completion: `{state['completion']['status']}`",
            f"- Last Validation: {last_feature_validation}",
        ]
    )
    if state["completion"].get("path"):
        lines.append(f"- Completion File: `{state['completion']['path']}`")
    if state["completion"].get("doc_path"):
        lines.append(f"- Docs Entry: `{state['completion']['doc_path']}`")
    if state.get("reviews"):
        latest_review = state["reviews"][-1]
        lines.append(
            f"- Latest Review: `{latest_review['verdict']}` by `{latest_review['reviewer']}` on {latest_review['timestamp']}"
        )
    if state.get("ci"):
        ci_info = state["ci"]
        ci_ref = f" ({ci_info['ref']})" if ci_info.get("ref") else ""
        lines.append(f"- CI Status: `{ci_info['status']}`{ci_ref}")

    if not (is_light and not state["phases"]):
        lines.extend(["", "## Phases", "", "| Phase | Status | Specs Done/Total | Last Validation | Notes |", "|---|---|---:|---|---|"])
        if state["phases"]:
            for phase in state["phases"]:
                phase_specs = [spec for spec in state["specs"] if spec["phase_id"] == phase["id"]]
                done_count = sum(1 for spec in phase_specs if spec["status"] == "done")
                last_validation = validations_by_target.get(phase["id"], [])
                last_validation_date = last_validation[-1]["date"] if last_validation else "-"
                note_text = "; ".join(note["text"] for note in phase.get("notes", [])) or "-"
                lines.append(
                    f"| {escape_table_cell(phase['title'])} | `{phase['status']}` | {done_count}/{len(phase_specs)} | {escape_table_cell(last_validation_date)} | {escape_table_cell(note_text)} |"
                )
        else:
            lines.append("| No phases recorded | - | 0/0 | - | - |")

    lines.extend(["", "## Specs", "", "| Spec | Phase | Status | Last Validation | Affected Areas |", "|---|---|---|---|---|"])
    if state["specs"]:
        for spec in state["specs"]:
            default_phase_label = "Light" if is_light else "Feature"
            phase_title = phase_lookup.get(spec["phase_id"], {}).get("title", default_phase_label)
            last_validation = validations_by_target.get(spec["id"], [])
            last_validation_date = last_validation[-1]["date"] if last_validation else "-"
            affected = ", ".join(spec.get("affected_areas", [])[:3]) or "-"
            lines.append(
                f"| `{escape_table_cell(spec['id'])}` | {escape_table_cell(phase_title)} | `{spec['status']}` | {escape_table_cell(last_validation_date)} | {escape_table_cell(affected)} |"
            )
    else:
        lines.append("| No specs recorded | - | - | - | - |")

    if state.get("reviews"):
        lines.extend(["", "## Reviews", "", "| Target | Verdict | Reviewer | HEAD SHA | Timestamp | Note |", "|---|---|---|---|---|---|"])
        for review in state["reviews"]:
            head_short = (review.get("head_sha") or "-")[:12]
            lines.append(
                f"| `{escape_table_cell(review['target_id'])}` | `{escape_table_cell(review['verdict'])}` | "
                f"`{escape_table_cell(review['reviewer'])}` | `{escape_table_cell(head_short)}` | "
                f"{escape_table_cell(review['timestamp'])} | {escape_table_cell(review.get('note') or '-')} |"
            )

    if state.get("ci"):
        ci_info = state["ci"]
        lines.extend(["", "## CI", ""])
        lines.append(f"- Status: `{ci_info['status']}`")
        if ci_info.get("ref"):
            lines.append(f"- Ref: `{ci_info['ref']}`")
        if ci_info.get("head_sha"):
            lines.append(f"- HEAD SHA: `{ci_info['head_sha']}`")
        if ci_info.get("note"):
            lines.append(f"- Note: {_collapse_single_line(ci_info['note'])}")

    if state.get("runs"):
        lines.extend(["", "## Verification history", ""])
        for run in state["runs"]:
            outcome = "passed" if run["passed"] else run["reason"]
            lines.append(f"- {run['finished']} · {outcome} · `{run['head_sha'][:12]}` · `{run['evidence']}`")

    lines.extend(["", "## Notes", ""])
    note_targets: list[tuple[str, list[dict[str, Any]]]] = []
    if state.get("notes"):
        note_targets.append(("Feature", state["notes"]))
    for phase in state["phases"]:
        if phase.get("notes"):
            note_targets.append((phase["title"], phase["notes"]))
    for spec in state["specs"]:
        if spec.get("notes"):
            note_targets.append((spec["title"], spec["notes"]))
    if note_targets:
        for label, notes in note_targets:
            lines.append(f"### {label}")
            for note in notes:
                lines.append(f"- {note['timestamp']}: {_collapse_single_line(note['text'])}")
            lines.append("")
    else:
        lines.append("- No notes recorded yet.")

    return "\n".join(lines).strip() + "\n"


def render_completion_document(title: str, fields: dict[str, str]) -> str:
    lines = [f"# {title}", ""]
    for heading, key in COMPLETION_SECTIONS:
        lines.append(f"## {heading}")
        lines.append(fields[key].rstrip())
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_list(index: dict[str, Any], level: str) -> str:
    if level == "all":
        return "\n\n".join(
            [
                render_list(index, "feature"),
                render_list(index, "phase"),
                render_list(index, "spec"),
            ]
        )
    if level == "feature":
        items = index["features"]
    elif level == "phase":
        items = index["phases"]
    else:
        items = index["specs"]
    lines = [f"# {level.capitalize()} List", ""]
    if not items:
        lines.append("- No entries found.")
        return "\n".join(lines)
    for position, item in enumerate(items, start=1):
        details = [f"`{item['id']}`", item["title"], f"status={item['status']}"]
        if level == "feature":
            details.append(f"phases={item['phase_count']}")
            details.append(f"specs={item['spec_count']}")
            details.append(f"completion={item['completion_status']}")
        if level == "phase":
            details.append(f"feature={item['feature_title']}")
            details.append(f"specs={item['spec_count']}")
        if level == "spec":
            details.append(f"feature={item['feature_title']}")
            if item.get("phase_id"):
                details.append(f"phase={item['phase_id']}")
        details.append(f"path={item['path'] if level != 'feature' else item['feature_path']}")
        lines.append(f"{position}. " + " | ".join(details))
    return "\n".join(lines)


def render_lanes_diagram(plan: dict[str, Any]) -> str:
    waves = plan.get("waves", [])
    edges = plan.get("edges", [])
    if not waves and not plan.get("blocked"):
        return "No pending work items to schedule."
    graph_info = plan.get("graph") or {}
    lines: list[str] = [
        f"Execution Graph: {plan.get('target_id') or 'none'} "
        f"(graph={plan.get('graph_status', 'unknown')}, "
        f"waves={len(waves)}, edges={len(edges)})",
    ]
    if graph_info.get("stale") is True:
        graph_sha = (graph_info.get("graph_head_sha") or "unknown")[:12]
        repo_sha = (graph_info.get("repo_head_sha") or "unknown")[:12]
        lines.append(
            f"WARNING: graph.stale=true (graph={graph_sha}, head={repo_sha}) "
            "— refresh .code-review-graph/graph.db for accurate coupling."
        )
    if not plan.get("ready"):
        lines.append("Forecast only. Check the pre-dispatch gate before starting work.")
    for item in plan.get("blocked", []):
        lines.append(f"BLOCKED {item['id']} — {item['reason']}")
    lines.append("")
    short_id = {}
    for wave in waves:
        for lane in wave["lanes"]:
            short_id[lane["spec_id"]] = lane["lane_id"]
    for idx, wave in enumerate(waves):
        mode = "PARALLEL" if wave["parallel"] else "SEQUENTIAL"
        lines.append(f"+-- Wave {wave['wave']} [{mode}] " + "-" * 42)
        for lane in wave["lanes"]:
            scope = ", ".join(lane["write_scope"][:3])
            if len(lane["write_scope"]) > 3:
                scope += f" (+{len(lane['write_scope']) - 3})"
            tests = ", ".join(lane["covering_tests"][:2])
            if len(lane["covering_tests"]) > 2:
                tests += f" (+{len(lane['covering_tests']) - 2})"
            lines.append(
                f"|  [{lane['lane_id']}] {lane['spec_id']} "
                f"| write: [{scope or 'none'}] | tests: [{tests or 'none'}]"
            )
        lines.append("+" + "-" * 60)
        if idx < len(waves) - 1:
            wave_specs = {l["spec_id"] for l in wave["lanes"]}
            next_specs = {l["spec_id"] for l in waves[idx + 1]["lanes"]}
            step_edges = [e for e in edges if e["from"] in wave_specs and e["to"] in next_specs]
            if step_edges:
                for e in step_edges[:8]:
                    f_id = short_id.get(e["from"], e["from"])
                    t_id = short_id.get(e["to"], e["to"])
                    lines.append(f"      {f_id} ──({e['reason']})──▶ {t_id}")
                if len(step_edges) > 8:
                    lines.append(f"      ... (+{len(step_edges) - 8} more edges)")
            else:
                lines.append("      │ (wave barrier)")
                lines.append("      ▼")
    return "\n".join(lines)


def render_lanes_markdown(plan: dict[str, Any]) -> str:
    lines = [
        f"# Execution Lanes — {plan.get('target_id') or 'none'}",
        "",
        f"- Feature ID: `{plan.get('feature_id') or 'none'}`",
        f"- Graph Available: `{plan['graph']['available']}`",
    ]
    if plan["graph"].get("db_path"):
        lines.append(f"- Graph DB: `{plan['graph']['db_path']}` (stale=`{plan['graph']['stale']}`)")
    if not plan["waves"] and not plan.get("blocked"):
        lines.extend(["", "- No pending work items to schedule."])
        return "\n".join(lines)
    lines.extend(["", "## Execution Graph", "", "```text", render_lanes_diagram(plan), "```"])
    for wave in plan["waves"]:
        mode = "parallel" if wave["parallel"] else "sequential"
        lines.extend(["", f"## Wave {wave['wave']} ({mode})", ""])
        for lane in wave["lanes"]:
            scope = ", ".join(f"`{p}`" for p in lane["write_scope"]) or "none"
            tests = ", ".join(f"`{t}`" for t in lane["covering_tests"]) or "none"
            lines.append(f"- **{lane['lane_id']}**: `{lane['spec_id']}` ({lane['status']})")
            lines.append(f"  - Path: `{lane['path']}`")
            lines.append(f"  - Write Scope: {scope}")
            if lane.get("recommended_test_scope"):
                rec_tests = ", ".join(f"`{t}`" for t in lane["recommended_test_scope"])
                lines.append(f"  - Recommended Test Scope: {rec_tests}")
            lines.append(f"  - Covering Tests: {tests}")
            trunc = int(lane.get("read_only_context_truncated", 0) or 0)
            if lane["read_only_context"] or trunc > 0:
                ctx = ", ".join(f"`{c}`" for c in lane["read_only_context"]) or "none"
                if trunc > 0:
                    ctx = f"{ctx} (+{trunc} truncated)"
                lines.append(f"  - Read-Only Context: {ctx}")
            if lane.get("preflight_commands"):
                lines.append("  - Preflight: " + "; ".join(lane["preflight_commands"]))
            if lane["verification_commands"]:
                cmds = "; ".join(f"`{c}`" for c in lane["verification_commands"])
                lines.append(f"  - Verification: {cmds}")
            if lane.get("unresolved_tests"):
                lines.append(f"  - Supply a project command for {', '.join(lane['unresolved_tests'])}")
            if lane["handoff_path"]:
                lines.append(f"  - Handoff: `{lane['handoff_path']}`")
    return "\n".join(lines)


def render_gate_markdown(result: dict[str, Any]) -> str:
    status_label = "PASSED" if result["passed"] else "BLOCKED"
    lines = [
        f"# Quality Gate — {result['stage']} ({status_label})",
        "",
        f"- Feature ID: `{result['feature_id']}`",
        f"- Stage: `{result['stage']}`",
        f"- Passed: `{result['passed']}`",
        "",
        "## Checks",
    ]
    for check in result["checks"]:
        marker = "PASS" if check["passed"] else "FAIL"
        lines.append(f"- [{marker}] `{check['name']}`: {check['detail']}")
    if result["blockers"]:
        lines.extend(["", "## Blockers"])
        for blocker in result["blockers"]:
            lines.append(f"- {blocker}")
    return "\n".join(lines)


def json_compact_dumps(payload: Any) -> str:
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)


def compact_lane_payload(lane: dict[str, Any]) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": lane["spec_id"],
        "path": lane["path"],
        "status": lane["status"],
        "write_scope": list(lane.get("write_scope", [])),
        "read_only_context": list(lane.get("read_only_context", [])),
        "depends_on": list(lane.get("depends_on", [])),
        "verify_commands": list(lane.get("verification_commands", [])),
    }
    for key in ("preflight_commands", "unresolved_tests"):
        if lane.get(key):
            item[key] = lane[key]
    truncated = int(lane.get("read_only_context_truncated", 0) or 0)
    if truncated > 0:
        item["read_only_context_truncated"] = truncated
    if lane.get("handoff_path"):
        item["handoff_path"] = lane["handoff_path"]
    return item


def _planning_metadata(plan: dict[str, Any]) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    if plan.get("graph_status") is not None:
        metadata["graph_status"] = plan["graph_status"]
    if plan.get("blocked"):
        metadata["blocked"] = plan["blocked"]
    metadata["ready"] = bool(plan.get("ready"))
    return metadata


def compact_lanes_payload(plan: dict[str, Any]) -> dict[str, Any]:
    return {
        "v": COMPACT_SCHEMA_VERSION,
        "target": plan.get("target_id"),
        **_planning_metadata(plan),
        "waves": [
            {
                "wave": wave["wave"],
                "parallel": bool(wave.get("parallel")),
                "lanes": [compact_lane_payload(lane) for lane in wave.get("lanes", [])],
            }
            for wave in plan.get("waves", [])
        ],
    }


def _dispatch_lane_payload(lane: dict[str, Any]) -> dict[str, Any]:
    item = compact_lane_payload(lane)
    item["recommended_test_scope"] = list(lane.get("recommended_test_scope", []))
    return item


def format_lanes_dispatch(plan: dict[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "v": COMPACT_SCHEMA_VERSION,
        "target": plan.get("target_id"),
        **_planning_metadata(plan),
        "waves": [
            {
                "wave": wave["wave"],
                "parallel": bool(wave.get("parallel", False)),
                "lanes": [_dispatch_lane_payload(lane) for lane in wave.get("lanes", [])],
            }
            for wave in plan.get("waves", [])
        ],
    }
    if plan.get("graph", {}).get("stale"):
        payload["graph_stale"] = True
    return payload


def compact_next_payload(result: dict[str, Any]) -> dict[str, Any]:
    if not result.get("target"):
        return {"v": COMPACT_SCHEMA_VERSION, "target": None, "parallel": False, **_planning_metadata(result)}
    lanes = [_dispatch_lane_payload(lane) for lane in result.get("parallel_lanes", [])]
    payload: dict[str, Any] = {
        "v": COMPACT_SCHEMA_VERSION,
        "target": result["target"],
        **_planning_metadata(result),
        "wave": result["wave"],
        "parallel": result["parallel_available"],
        "lanes": lanes,
    }
    if not lanes:
        payload["status"] = result["status"]
        payload["path"] = result["path"]
    return payload


def compact_list_payload(index: dict[str, Any], level: str) -> dict[str, Any]:
    def _compact_entries(items: list[dict[str, Any]], *, path_key: str = "path") -> list[dict[str, Any]]:
        return [
            {
                "id": item["id"],
                "status": item["status"],
                "path": item.get(path_key, item.get("path", "")),
            }
            for item in items
        ]

    payload: dict[str, Any] = {"v": COMPACT_SCHEMA_VERSION}
    for name in ("feature", "phase", "spec"):
        if level in ("all", name):
            key = f"{name}s"
            payload[key] = _compact_entries(index[key], path_key="feature_path" if name == "feature" else "path")
    return payload


def compact_validate_payload(result: dict[str, Any]) -> dict[str, Any]:
    scores = result.get("scores", {})
    min_score = min(scores.values()) if scores else 0
    low_count = sum(1 for score in scores.values() if score < 7)
    payload: dict[str, Any] = {
        "v": COMPACT_SCHEMA_VERSION,
        "ok": result.get("passed", low_count == 0 and bool(scores)),
        "basis": result.get("basis", "structural"),
        "min": min_score,
        "recs": len(result.get("recommendations", [])),
        "report": result["report_path"],
    }
    if low_count:
        payload["low"] = low_count
    if result.get("repairs"):
        payload["repair"] = result["repairs"][0]
    return payload


def compact_gate_payload(result: dict[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "v": COMPACT_SCHEMA_VERSION,
        "stage": result["stage"],
        "passed": bool(result["passed"]),
        "failed": [check["name"] for check in result.get("checks", []) if not check.get("passed")],
    }
    blockers = result.get("blockers", [])
    if blockers:
        visible = blockers[:3] if result["stage"] == "pre-dispatch" else blockers
        payload["blockers"] = list(visible)
        if len(visible) < len(blockers):
            payload["blockers_truncated"] = len(blockers) - len(visible)
    for check in result.get("checks", []):
        if check.get("repairs"):
            payload["repair"] = check["repairs"][0]
            break
    return payload


def compact_doctor_payload(report: dict[str, Any]) -> dict[str, Any]:
    checks = [
        {
            "name": check["name"],
            "status": check["status"],
            "ok": bool(check["ok"]),
            **({"detail": check["detail"]} if not check.get("ok") else {}),
        }
        for check in report.get("checks", [])
    ]
    payload: dict[str, Any] = {
        "v": COMPACT_SCHEMA_VERSION,
        "ok": bool(report.get("ok")),
        "checks": checks,
    }
    failed = [check["name"] for check in report.get("checks", []) if not check.get("ok")]
    if failed:
        payload["failed"] = failed
    return payload


def format_doctor_markdown(report: dict[str, Any]) -> str:
    verdict = "OK" if report.get("ok") else "DEGRADED"
    lines = [f"# Spec Workflow Doctor ({verdict})", ""]
    for check in report.get("checks", []):
        tag = str(check.get("status") or ("ok" if check.get("ok") else "degraded")).upper()
        lines.append(f"- [{tag}] `{check['name']}`: {check['detail']}")
    return "\n".join(lines)
