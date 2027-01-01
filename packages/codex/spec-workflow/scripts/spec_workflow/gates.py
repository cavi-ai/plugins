"""Spec quality scoring, validation, Git/secret hygiene, and stage gate evaluation."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from bisect import bisect_left
from pathlib import Path
from typing import Any

from . import io_lock as _io_lock
from .ci_checks import fetch_github_ci
from .deps import blocked_reasons, resolve_execution_dependencies
from .evidence import signed_by, signing_payload, verification_status
from .git_hygiene import (
    EXEMPT_UNTRACKED_GIT_PREFIXES,
    FORBIDDEN_GIT_PREFIXES,
    _canonicalize_git_rel_path,
    _is_exempt_untracked_git_path,
    _is_forbidden_git_path,
    git_head_sha,
    is_git_repo,
    is_local_state_path,
    resolve_git_base_ref,
    split_nul_paths,
    working_tree_violations,
)
from .graph import FALLBACK_PRUNE_DIRS, GraphAdapter, compute_spec_hash
from .io_lock import (
    LIGHT_REQUIRED_SECTIONS,
    REQUIRED_SECTIONS,
    clean_inline_markdown,
    dedupe_preserve_order,
    ensure_safe_path,
    escape_table_cell,
    markdown_bullets,
    now_iso,
    relative_display,
    render_template,
    slugify,
    today_string,
    unique_dated_file,
    write_text,
)
from .parser import (
    _normalize_scope_path,
    evidence_fragments,
    extract_affected_files,
    extract_bullets,
    extract_file_paths,
    is_generated_evidence,
    is_placeholder,
    parse_spec_sections,
)
from .state import (
    append_note,
    is_work_item,
    open_feature,
    phase_is_effectively_done,
    register_gate_evaluator,
    resolve_target,
    save_feature,
    target_slug,
    target_title,
    work_items,
)


def _is_overview_spec_path(path_value: str | None) -> bool:
    if not path_value:
        return False
    return Path(path_value).name.startswith("00-")


def select_validation_specs(parsed_specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not parsed_specs:
        return []
    work_item_specs = [
        spec
        for spec in parsed_specs
        if not _is_overview_spec_path(spec.get("relative_path") or spec.get("path"))
    ]
    return work_item_specs or list(parsed_specs)


def _has_unsafe_path_reference(text: str) -> bool:
    if not text:
        return False
    for line in text.splitlines():
        cleaned = clean_inline_markdown(line).strip()
        if not cleaned or is_placeholder(cleaned) or is_generated_evidence(cleaned):
            continue
        # Path extraction drops escapes, so also check the original declarations.
        # A valid sibling must not hide a rejected path on a different line.
        for token in cleaned.replace("\\", "/").split():
            path = token.strip("()[]{}'\";,")
            if re.match(r"^(?:[a-zA-Z]:)?/\S", path):
                return True
            if ".." in path.split("/") and not _normalize_scope_path(path)[0]:
                return True
    return False


def spec_quality_metrics(
    parsed_specs: list[dict[str, Any]],
    *,
    light_mode: bool = False,
) -> dict[str, Any]:
    evaluated_specs = select_validation_specs(parsed_specs)
    effective_light = light_mode or (
        bool(evaluated_specs) and all(bool(parsed.get("light_mode")) for parsed in evaluated_specs)
    )
    required_sections = LIGHT_REQUIRED_SECTIONS if effective_light else REQUIRED_SECTIONS
    section_presence = {key: 0 for key in required_sections}
    acceptance_count = 0
    validation_count = 0
    affected_area_count = 0
    concrete_file_count = 0
    specs_with_concrete_paths = 0
    specs_with_constraints = 0
    specs_with_risks = 0
    specs_with_validation = 0
    specs_with_acceptance = 0
    unsafe_path_count = 0
    debt_markers = 0

    for parsed in evaluated_specs:
        sections = parsed["sections"]
        evidenced = {key: evidence_fragments(sections.get(key, "")) for key in required_sections}
        for key in required_sections:
            if evidenced[key]:
                section_presence[key] += 1
        if evidenced["acceptance_criteria"]:
            specs_with_acceptance += 1
        if evidenced["validation_checklist"]:
            specs_with_validation += 1
        if evidenced["constraints"]:
            specs_with_constraints += 1
        if evidenced["risks_conflicts"]:
            specs_with_risks += 1
        acceptance_count += len(evidenced["acceptance_criteria"])
        validation_count += len(evidenced["validation_checklist"])

        concrete_areas = [
            item
            for item in parsed.get("affected_areas", [])
            if item and not is_generated_evidence(item) and not is_placeholder(item)
        ]
        affected_area_count += len(concrete_areas)

        affected_section = sections.get("affected_areas", "")
        if _has_unsafe_path_reference(affected_section):
            unsafe_path_count += 1

        candidate_files = list(parsed.get("affected_files", []))
        candidate_files.extend(extract_affected_files(affected_section))
        if concrete_areas:
            candidate_files.extend(extract_file_paths("\n".join(concrete_areas)))
        concrete_files = dedupe_preserve_order(
            [
                fp
                for fp in candidate_files
                if fp and not fp.startswith("/") and ".." not in Path(fp).parts
            ]
        )
        if concrete_files:
            specs_with_concrete_paths += 1
            concrete_file_count += len(concrete_files)

        full_text = " ".join(" ".join(items) for items in evidenced.values()).lower()
        debt_markers += len(re.findall(r"\b(todo|tbd|later|future|placeholder|quick fix|temporary|hack)\b", full_text))

    return {
        "spec_count": len(evaluated_specs),
        "total_input_specs": len(parsed_specs),
        "excluded_overview_count": len(parsed_specs) - len(evaluated_specs),
        "light_mode": effective_light,
        "required_sections": required_sections,
        "section_presence": section_presence,
        "acceptance_count": acceptance_count,
        "validation_count": validation_count,
        "affected_area_count": affected_area_count,
        "concrete_file_count": concrete_file_count,
        "specs_with_concrete_paths": specs_with_concrete_paths,
        "specs_with_constraints": specs_with_constraints,
        "specs_with_risks": specs_with_risks,
        "specs_with_validation": specs_with_validation,
        "specs_with_acceptance": specs_with_acceptance,
        "unsafe_path_count": unsafe_path_count,
        "debt_markers": debt_markers,
    }


_SCORE_NOTES = {
    "requirements_coverage": "Objective, scope, acceptance criteria and required framing.",
    "architecture_maintainability": "Implementation approach and bounded repository paths.",
    "security_privacy": "Stated constraints, path containment and validation coverage.",
    "edge_cases_conflict_mitigation": "Explicit risks, constraints and dependencies.",
    "test_verification_readiness": "A check and a distinct observable result for a concrete case.",
    "redundancy_technical_debt_risk": "Recorded scope, implementation details and unresolved placeholders.",
}


def _proof_fields(sections: dict[str, str]) -> tuple[bool, bool]:
    # These are structural signals. The independent review still has to establish
    # that the proposed check actually exercises the behavior in question.
    checks = evidence_fragments(sections.get("validation_checklist", ""))
    outcomes = evidence_fragments(sections.get("acceptance_criteria", ""))

    def words(line: str) -> tuple[str, ...]:
        return tuple(re.findall(r"\w+", line.casefold()))

    normalized = {words(line) for line in outcomes}
    independent = [line for line in checks if words(line) not in normalized]
    method = any(
        re.search(r"(?:^|\s)(?:\S+[/._]\S+|--?\w+)|\b(?:pytest|unittest|vitest|jest)\b", line, re.I)
        or re.search(r"^(?:make|go|cargo|npm|pnpm|yarn|gradle|mvn)\s+\S+", line, re.I)
        or re.search(
            r"\b(?:run|check|test|verify|inspect|compare|confirm|submit|open|send|assert|"
            r"given|when|with|without|if|on)\s+\S+\s+\S+", line, re.I
        )
        for line in independent
    )
    outcome = any(
        re.search(r"\S\s*(?:[=<>→]|->|=>)\s*\S", line)
        or (
            len(words(line)) >= 3
            and re.search(
                r"\b\d+|\b(?:without|when|if|within|after|before|given|unless|passes|fails?|"
                r"returns?|rejects?|accepts?|match(?:es)?|preserves?|contains?|displays?|shows?|"
                r"produces?|outputs?|writes?|exits?|equals?|remains?|stays?|normalizes?)\b", line, re.I
            )
        )
        for line in outcomes
    )
    return method, outcome


def _item_readiness(
    parsed: dict[str, Any], light_mode: bool, repo_root: Path | None
) -> tuple[dict[str, int], list[dict[str, Any]], list[str]]:
    metrics = spec_quality_metrics([parsed], light_mode=light_mode)
    present = metrics["section_presence"]
    missing = [key for key, count in present.items() if not count]
    deps = light_mode or bool(present.get("dependencies"))
    why = light_mode or bool(present.get("why"))
    method, outcome = _proof_fields(parsed["sections"])
    unsafe = bool(metrics["unsafe_path_count"])
    scoped = bool(metrics["specs_with_concrete_paths"])
    if repo_root is not None:
        paths = parsed["affected_files"]
        scoped = scoped and bool(paths)
        for path in paths:
            try:
                ensure_safe_path(repo_root, repo_root / path, "affected path")
            except (SystemExit, OSError, RuntimeError):
                unsafe = True
                break
    scoped = scoped and not unsafe
    approach = present["implementation_approach"]
    risks = present["risks_conflicts"]
    constraints = present["constraints"]
    scores = {
        "requirements_coverage": 4 * present["objective"] + 3 * present["scope"] + 2 * outcome + int(why and deps),
        "architecture_maintainability": 4 * approach + 4 * scoped + risks * (1 + int(deps)),
        "security_privacy": min(5 if unsafe else 10, 4 * constraints + 4 * method + 2 * scoped),
        "edge_cases_conflict_mitigation": 5 * risks + 3 * constraints + 2 * deps,
        "test_verification_readiness": 5 * method + 5 * outcome,
        "redundancy_technical_debt_risk": (
            4 + 2 * approach + 2 * present["affected_areas"] + method + outcome - 4 * bool(metrics["debt_markers"])
        ),
    }
    if not present["scope"]:
        scores["requirements_coverage"] = min(6, scores["requirements_coverage"])
    repairs: list[dict[str, Any]] = []
    target = parsed.get("id", parsed.get("path", ""))

    def repair(field: str, code: str, reason: str) -> None:
        repairs.append({
            "id": target, "field": field, "code": code, "reason": reason,
            "command": ["validate", "--target", target, "--compact"],
        })

    if not scoped:
        repair(
            "affected_areas", "unsafe_scope" if unsafe else "missing_scope",
            "List repository-relative paths without escaping the checkout or following symlinks.",
        )
    if not outcome:
        repair("acceptance_criteria", "missing_outcome", "Specify an input and the observable result it must produce.")
    if not method:
        repair("validation_checklist", "missing_check", "Give a targeted command or independent check for the expected result.")
    for field in ("objective", "scope", "constraints", "implementation_approach", "risks_conflicts"):
        if not present[field]:
            repair(field, "missing_section", f"Describe the {field.replace('_', ' ')} from the source plan.")
    if metrics["debt_markers"]:
        repair("redundancy_technical_debt_risk", "unresolved_marker", "Resolve outstanding placeholders in the item.")
    return scores, repairs, missing


def _assess_items(
    items: list[dict[str, Any]], light_mode: bool, repo_root: Path | None = None, target_id: str = ""
) -> dict[str, Any]:
    # The weakest score in each category is the feature/phase score. Never let
    # evidence on one item fill a gap on another.
    scores = dict.fromkeys(_SCORE_NOTES, 10 if items else 0)
    repairs = []
    missing: list[str] = []
    for parsed in items:
        item_scores, problems, fields = _item_readiness(parsed, light_mode, repo_root)
        for category, score in item_scores.items():
            scores[category] = min(scores[category], score)
        repairs.extend(problems)
        missing.extend(fields)
    if not items:
        repairs.append({
            "id": target_id, "field": "specs", "code": "no_work_items",
            "reason": "Restore or add a numbered work item before dispatch.",
            "command": ["validate", "--target", target_id, "--compact"],
        })
    recommendations = []
    if missing:
        labels = [field.replace("_", " ") for field in dedupe_preserve_order(missing)]
        recommendations.append("Fill these sections from the analysis: " + ", ".join(labels) + ".")
    recommendations.extend(dedupe_preserve_order([r["reason"] for r in repairs]))
    if not recommendations:
        recommendations.append("Review the proposed checks against the actual behavior before recording verification.")
    return {
        "scores": scores, "basis": "structural", "recommendations": recommendations, "repairs": repairs,
        "passed": not repairs and min(scores.values()) >= 7,
    }


def build_validation(
    parsed_specs: list[dict[str, Any]],
    *,
    light_mode: bool = False,
) -> tuple[dict[str, int], dict[str, str], list[str]]:
    items = select_validation_specs(parsed_specs)
    result = _assess_items(items, light_mode or all(item.get("light_mode") for item in items))
    return result["scores"], dict(_SCORE_NOTES), result["recommendations"]


def assess_readiness(
    repo_root: Path, feature_dir: Path, state: dict[str, Any],
    scoped_specs: list[dict[str, Any]] | None = None, *, target_id: str | None = None,
) -> dict[str, Any]:
    specs = state["specs"] if scoped_specs is None else scoped_specs
    items = [
        parse_spec_sections(ensure_safe_path(feature_dir, repo_root / spec["path"], "spec file"))
        | {"id": spec["id"], "path": spec["path"], "relative_path": spec["relative_path"]}
        for spec in specs if is_work_item(spec)
    ]
    return _assess_items(items, state.get("mode") == "light", repo_root, target_id or state["feature_id"])


def command_validate(repo_root: Path, target_id: str) -> dict[str, Any]:
    with _io_lock.locked_specs(repo_root):
        feature_dir, state = open_feature(repo_root, target_id)
        target_kind, record, scoped_specs, _context = resolve_target(state, target_id)
        resolved_title = target_title(target_kind, record, state)
        resolved_slug = target_slug(target_kind, record, state)

        result = assess_readiness(repo_root, feature_dir, state, scoped_specs, target_id=target_id)
        scores = result["scores"]
        findings = [f"{r['id']} {r['field']}: {r['reason']}" for r in result["repairs"]]
        if not findings:
            findings.append("The structural checks passed. Independent review must still verify the behavior.")

        score_rows = "\n".join(
            f"| {escape_table_cell(category.replace('_', ' ').title())} | {score} | {escape_table_cell(_SCORE_NOTES[category])} |"
            for category, score in scores.items()
        )
        report_context = {
            "target_title": resolved_title,
            "date": today_string(),
            "target_id": target_id,
            "target_kind": target_kind,
            "feature_title": state["feature_title"],
            "scope_count": str(sum(is_work_item(spec) for spec in scoped_specs)),
            "summary": (
                f"Structural readiness for `{target_id}` uses the lowest score in each category across work items. "
                "The scores describe proposed checks. They do not certify execution or correctness."
            ),
            "coverage": markdown_bullets([f"`{item['path']}`" for item in scoped_specs if is_work_item(item)]),
            "score_rows": score_rows,
            "findings": markdown_bullets(findings),
            "recommendations": markdown_bullets(result["recommendations"]),
        }
        validations_dir = ensure_safe_path(feature_dir, feature_dir / "validations", "validations directory")
        validations_dir.mkdir(exist_ok=True)
        report_stem = f"{target_kind}--{slugify(resolved_slug, max_length=60)}--{today_string()}"
        report_path = ensure_safe_path(validations_dir, unique_dated_file(validations_dir, report_stem, ".validation.md"), "validation report")
        write_text(report_path, render_template("validation-report.md.tmpl", report_context))

        if target_kind == "feature":
            state["notes"] = append_note(state.get("notes", []), f"Validated feature scope via `{relative_display(report_path, repo_root)}`.")
        save_feature(repo_root, feature_dir, state)
        return {"report_path": relative_display(report_path, repo_root), **result}


def command_review(
    repo_root: Path,
    target_id: str,
    verdict: str,
    reviewer: str,
    note: str | None = None,
    *, signature: Path | None = None, print_payload: bool = False,
) -> dict[str, Any]:
    if verdict not in ("approve", "changes-requested"):
        raise SystemExit(f"Invalid verdict '{verdict}'. Expected approve or changes-requested.")
    clean_reviewer = reviewer.strip()
    if not clean_reviewer:
        raise SystemExit("Reviewer identifier cannot be empty.")
    with _io_lock.locked_specs(repo_root):
        feature_dir, state = open_feature(repo_root, target_id)
        kind, _record, primary_specs, _context = resolve_target(state, target_id)
        entry = {
            "target_id": target_id,
            "target_kind": kind,
            "verdict": verdict,
            "reviewer": clean_reviewer,
            "note": (note or "").strip() or None,
            "spec_hash": compute_spec_hash(repo_root, feature_dir, primary_specs),
            "head_sha": git_head_sha(repo_root),
            "timestamp": now_iso(),
        }
        entry["epoch"] = state.get("epoch", 0)
        if print_payload:
            return {"payload": signing_payload(entry)}
        if signature:
            entry["signature"] = signature.read_text(encoding="utf-8")
        if verdict == "changes-requested":
            # An approval made before this objection cannot be replayed to close it.
            state["epoch"] = entry["epoch"] + 1
            state["completion"] = {"status": "incomplete"}
            if state["status"] == "done":
                state["status"] = "in-progress"
        state.setdefault("reviews", []).append(entry)
        save_feature(repo_root, feature_dir, state)
        return entry


def command_ci(
    repo_root: Path,
    feature_id: str,
    status: str | None = None,
    ref: str | None = None,
    note: str | None = None,
    *,
    from_gh: bool = False,
    pr: str | None = None,
    signature: Path | None = None,
    print_payload: bool = False,
    runner: Any = None,
) -> dict[str, Any]:
    if not from_gh and status not in ("passed", "failed", "pending"):
        raise SystemExit(f"Invalid CI status '{status}'. Expected passed, failed, or pending (or pass --from-gh).")
    with _io_lock.locked_specs(repo_root):
        feature_dir, state = open_feature(repo_root, feature_id)
        kind, _record, _primary, _context = resolve_target(state, feature_id)
        if kind != "feature":
            raise SystemExit(f"Target {feature_id} is not a feature ID.")
        head_sha = git_head_sha(repo_root)
        extra: dict[str, Any] = {}
        if from_gh:
            if not head_sha:
                raise SystemExit("Unable to resolve current git HEAD SHA for live CI recording.")
            if working_tree_violations(repo_root):
                raise SystemExit("Live CI check requires a clean Git worktree.")
            live = fetch_github_ci(
                repo_root,
                head_sha,
                pr=pr,
                runner=runner or subprocess.run,
            )
            status = live["status"]
            ref = (ref or "").strip() or live.get("ref")
            extra["basis"] = "provider-gh"
            extra["checks"] = {
                "total": live["total"],
                "passed": live["passed"],
                "failed": live["failed"],
                "pending_count": live["pending_count"],
                "skipped": live["skipped"],
                "failing": live["failing"],
                "pending": live["pending"],
            }
            if not note:
                note = live["reason"]
        elif status == "passed" and is_git_repo(repo_root) and working_tree_violations(repo_root):
            raise SystemExit("Cannot record passed CI on a dirty Git worktree.")
        entry: dict[str, Any] = {
            "status": status,
            "ref": (ref or "").strip() or None,
            "note": (note or "").strip() or None,
            "head_sha": head_sha,
            "timestamp": now_iso(),
        }
        entry.update(extra)
        entry.update(target_id=feature_id, epoch=state.get("epoch", 0))
        if print_payload:
            return {"payload": signing_payload(entry)}
        if signature:
            entry["signature"] = signature.read_text(encoding="utf-8")
        state["ci"] = entry
        if status == "failed":
            state["completion"] = {"status": "incomplete"}
            if state.get("status") == "done":
                state["status"] = "in-progress"
        save_feature(repo_root, feature_dir, state)
        return entry


def _forbidden_test_secret_pattern() -> re.Pattern[str]:
    names = "|".join(
        (
            "sec" + "ret",
            "pass" + "word",
            "api" + "_key",
            "access" + "_token",
            "private" + "_key",
        )
    )
    return re.compile(
        rf"\b((?:{names})[A-Za-z0-9_]*)"
        rf"(?:\s*:=|\s*(?::[ \t]*[A-Za-z0-9_<>,.\[\]|& \t?]+?)?\s*=)\s*[fFrRbBuU]{{0,2}}"
        rf"(?:'''[\s\S]*?\S[\s\S]*?'''|\"\"\"[\s\S]*?\S[\s\S]*?\"\"\"|'''|\"\"\"|'[^'\n]+'|\"[^\"\n]+\"|\x60[^\x60\n]+\x60)",
        re.IGNORECASE,
    )


def _check_git_hygiene(repo_root: Path) -> tuple[bool, list[str]]:
    if not is_git_repo(repo_root):
        return False, ["git-error:not-a-git-repository"]
    violations: list[str] = []
    try:
        head_proc = subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, [f"git-error:head-check-failed:{type(exc).__name__}"]
    if head_proc.returncode != 0 or not head_proc.stdout.strip():
        violations.append("git-error:unresolved-head")

    try:
        merge_base = resolve_git_base_ref(repo_root)
    except (OSError, subprocess.SubprocessError) as exc:
        violations.append(f"git-error:base-ref-failed:{type(exc).__name__}")
        return False, sorted(set(violations))

    if merge_base is not None:
        diff_checks = [
            (
                ["git", "diff", "-z", "--no-renames", "--name-only", "--diff-filter=d", f"{merge_base}..HEAD", "--"],
                "tracked",
                "diff",
            ),
            (
                ["git", "diff", "-z", "--cached", "--no-renames", "--name-only", "--diff-filter=d", "--"],
                "staged",
                "cached-diff",
            ),
        ]
        for diff_cmd, prefix_label, err_label in diff_checks:
            try:
                diff_proc = subprocess.run(
                    diff_cmd,
                    cwd=str(repo_root),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                    timeout=5,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                violations.append(f"git-error:{err_label}-failed:{type(exc).__name__}")
            else:
                if diff_proc.returncode != 0:
                    violations.append(f"git-error:{err_label}-exit-{diff_proc.returncode}")
                else:
                    for rel_path in split_nul_paths(diff_proc.stdout):
                        if rel_path and _is_forbidden_git_path(rel_path):
                            violations.append(f"{prefix_label}:{rel_path}")
    else:
        try:
            tracked_proc = subprocess.run(
                ["git", "ls-files", "-z"],
                cwd=str(repo_root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            violations.append(f"git-error:ls-files-failed:{type(exc).__name__}")
        else:
            if tracked_proc.returncode != 0:
                violations.append(f"git-error:ls-files-exit-{tracked_proc.returncode}")
            else:
                for rel_path in split_nul_paths(tracked_proc.stdout):
                    if rel_path and _is_forbidden_git_path(rel_path):
                        violations.append(f"tracked:{rel_path}")

    violations.extend(working_tree_violations(repo_root))
    return not violations, sorted(set(violations))


_TEST_BASENAME_DOT_RE = re.compile(r"^.+\.(?:test|spec)\.[^.]+$", re.IGNORECASE)

_TEST_BASENAME_UNDERSCORE_RE = re.compile(r"^.+_test\.[^.]+$", re.IGNORECASE)

_DIFF_BLOB_RE = re.compile(r"^index [0-9a-f]+\.\.([0-9a-f]+)(?: |$)")

_HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def _is_test_path(rel_path: str) -> bool:
    normalized = rel_path.replace("\\", "/")
    if normalized.startswith("/"):
        return False
    segments = [seg for seg in normalized.split("/") if seg and seg != "."]
    if not segments or ".." in segments:
        return False
    if segments[0].lower() == ".specs":
        return False
    lower_base = segments[-1].lower()
    if lower_base.endswith((".md", ".markdown", ".rst", ".txt")):
        return False
    if any(seg.lower() in ("tests", "test", "__tests__") for seg in segments[:-1]):
        return True
    if lower_base.startswith("test_") and lower_base.endswith(".py"):
        return True
    if _TEST_BASENAME_DOT_RE.match(lower_base) or _TEST_BASENAME_UNDERSCORE_RE.match(lower_base):
        return True
    return False


def _parse_diff_plus_file(line: str) -> str | None:
    if not line.startswith("+++ "):
        return None
    stripped = line.rstrip("\r\n")
    if stripped.endswith("\t"):
        stripped = stripped[:-1]
    raw = stripped[4:]
    if raw == "/dev/null":
        return None
    if raw.startswith('"') and raw.endswith('"') and len(raw) >= 2:
        inner = raw[1:-1]
        buf = bytearray()
        idx = 0
        length = len(inner)
        simple_escapes = {
            "\\": ord("\\"),
            '"': ord('"'),
            "t": ord("\t"),
            "n": ord("\n"),
            "r": ord("\r"),
            "a": 0x07,
            "b": 0x08,
            "f": 0x0C,
            "v": 0x0B,
        }
        while idx < length:
            ch = inner[idx]
            if ch == "\\" and idx + 1 < length:
                nxt = inner[idx + 1]
                if nxt in simple_escapes:
                    buf.append(simple_escapes[nxt])
                    idx += 2
                    continue
                if idx + 3 < length and all(c in "01234567" for c in inner[idx + 1 : idx + 4]):
                    buf.append(int(inner[idx + 1 : idx + 4], 8) & 0xFF)
                    idx += 4
                    continue
                buf.extend(nxt.encode("utf-8"))
                idx += 2
                continue
            buf.extend(ch.encode("utf-8"))
            idx += 1
        decoded = buf.decode("utf-8", errors="replace")
        if decoded.startswith("b/"):
            return decoded[2:]
        return None
    if raw.startswith("b/"):
        return raw[2:]
    return None


def _changed_test_lines(diff_text: str) -> dict[tuple[str, str], list[int]]:
    changed: dict[tuple[str, str], list[int]] = {}
    current_file: str | None = None
    blob_id = ""
    new_lineno: int | None = None

    for line in diff_text.split("\n"):
        if line.startswith("diff --git "):
            current_file = None
            blob_id = ""
            new_lineno = None
            continue

        hunk_match = _HUNK_HEADER_RE.match(line)
        if hunk_match:
            new_lineno = int(hunk_match.group(1))
        elif new_lineno is None:
            if line.startswith("+++ "):
                path = _parse_diff_plus_file(line)
                current_file = path if path and _is_test_path(path) else None
            else:
                blob_match = _DIFF_BLOB_RE.match(line)
                if blob_match:
                    blob_id = blob_match.group(1)
        elif line.startswith(("+", " ")):
            if current_file is not None and line.startswith("+"):
                changed.setdefault((current_file, blob_id), []).append(new_lineno)
            new_lineno += 1
    return changed


def _test_secret_hits(
    text: str,
    pattern: re.Pattern[str],
    rel_path: str,
    changed_lines: list[int] | None = None,
) -> list[str]:
    hits: list[str] = []
    for match in pattern.finditer(text):
        lineno = text.count("\n", 0, match.start()) + 1
        if changed_lines is not None:
            first_change = bisect_left(changed_lines, lineno)
            last_lineno = lineno + text.count("\n", match.start(), match.end())
            if first_change == len(changed_lines) or changed_lines[first_change] > last_lineno:
                continue
        hits.append(f"{rel_path}:{lineno} ({match.group(1)} = <redacted>)")
    return hits


def _scan_git_test_secrets(
    repo_root: Path, diff_text: str, pattern: re.Pattern[str], *, working_tree: bool
) -> list[str]:
    hits: list[str] = []
    for (rel_path, blob_id), changed_lines in _changed_test_lines(diff_text).items():
        try:
            if working_tree:
                path = repo_root / rel_path
                if path.is_symlink():
                    continue
                safe_file = ensure_safe_path(repo_root, path, "test file")
                if not safe_file.is_file():
                    raise OSError("Test file changed during the scan")
                content = safe_file.read_bytes()
            else:
                # Read the committed or indexed postimage identified by this exact patch.
                content = subprocess.run(
                    ["git", "cat-file", "blob", blob_id],
                    cwd=str(repo_root),
                    capture_output=True,
                    check=True,
                    timeout=5,
                ).stdout
        except (OSError, subprocess.SubprocessError, SystemExit) as exc:
            hits.append(f"{rel_path} (git-diff-error:{type(exc).__name__})")
            continue
        hits.extend(_test_secret_hits(content.decode("utf-8", errors="replace"), pattern, rel_path, changed_lines))
    return hits


def _walk_test_files_for_secrets(repo_root: Path, pattern: re.Pattern[str]) -> list[str]:
    hits: list[str] = []
    if not repo_root.exists() or not repo_root.is_dir():
        return hits
    safe_root = ensure_safe_path(repo_root, repo_root, "repository root")
    for dirpath, dirnames, filenames in os.walk(safe_root, followlinks=False):
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in FALLBACK_PRUNE_DIRS
            and not is_local_state_path((Path(dirpath) / d).relative_to(safe_root).as_posix())
            and not (Path(dirpath) / d).is_symlink()
        )
        for filename in sorted(filenames):
            candidate = Path(dirpath) / filename
            if candidate.is_symlink() or not candidate.is_file():
                continue
            safe_file = ensure_safe_path(safe_root, candidate, "test file")
            rel_path = relative_display(safe_file, repo_root)
            if not _is_test_path(rel_path):
                continue
            try:
                text = safe_file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            hits.extend(_test_secret_hits(text, pattern, rel_path))
    return hits


def _check_test_secret_hygiene(repo_root: Path) -> tuple[bool, list[str]]:
    pattern = _forbidden_test_secret_pattern()
    hits: list[str] = []
    run_fallback_walk = True
    if is_git_repo(repo_root):
        try:
            merge_base = resolve_git_base_ref(repo_root)
        except (OSError, subprocess.SubprocessError) as exc:
            hits.append(f"tests/ (git-diff-error:{type(exc).__name__})")
            return False, dedupe_preserve_order(hits)

        diff_options = [
            "git", "-c", "core.quotepath=false", "diff",
            "--src-prefix=a/", "--dst-prefix=b/", "--no-color", "--no-relative",
            "--no-ext-diff", "--no-textconv", "--unified=0", "--full-index",
            "--no-renames", "--diff-filter=d",
        ]
        comparisons = [("--cached", False)]
        if merge_base is not None:
            run_fallback_walk = False
            comparisons.insert(0, (f"{merge_base}..HEAD", False))
            comparisons.append(("HEAD", True))
        else:
            try:
                head_proc = subprocess.run(
                    ["git", "rev-parse", "--verify", "--quiet", "HEAD^{commit}", "--"],
                    cwd=str(repo_root),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                    timeout=5,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                hits.append(f"tests/ (git-diff-error:{type(exc).__name__})")
                return False, dedupe_preserve_order(hits)
            if head_proc.returncode == 0 and head_proc.stdout.strip():
                comparisons.insert(0, ("HEAD", True))

        for comparison, working_tree in comparisons:
            try:
                proc = subprocess.run(
                    [*diff_options, comparison, "--"],
                    cwd=str(repo_root),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                    timeout=5,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                hits.append(f"tests/ (git-diff-error:{type(exc).__name__})")
                continue
            if proc.returncode not in (0, 1):
                hits.append(f"tests/ (git-diff-error:exit-{proc.returncode})")
                continue
            hits.extend(_scan_git_test_secrets(repo_root, proc.stdout, pattern, working_tree=working_tree))

    if run_fallback_walk:
        hits.extend(_walk_test_files_for_secrets(repo_root, pattern))

    deduped = dedupe_preserve_order(hits)
    return len(deduped) == 0, deduped


_CODEQL_URL_SUBSTR_RE = re.compile(
    r"""['"](?:https?://[^'"\s]+|[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|org|net|io|dev|gov|edu|app))['"]\s+(?:not\s+)?in\b""",
    re.IGNORECASE,
)


def _codeql_hits_from_diff(diff_text: str) -> list[str]:
    hits: list[str] = []
    current_file: str | None = None
    new_lineno: int | None = None
    for line in diff_text.split("\n"):
        if line.startswith("diff --git "):
            current_file = None
            new_lineno = None
            continue
        hunk_match = _HUNK_HEADER_RE.match(line)
        if hunk_match:
            new_lineno = int(hunk_match.group(1))
            continue
        if new_lineno is None:
            if line.startswith("+++ "):
                path = _parse_diff_plus_file(line)
                current_file = path if path and path.endswith(".py") else None
            continue
        if line.startswith("+"):
            if current_file is not None:
                code = line[1:]
                stripped = code.strip()
                if (
                    stripped
                    and not stripped.startswith("#")
                    and "codeql-ok" not in stripped.lower()
                    and "urlparse(" not in stripped
                    and "has_endpoint(" not in stripped
                    and _CODEQL_URL_SUBSTR_RE.search(stripped)
                ):
                    hits.append(f"{current_file}:{new_lineno} (incomplete-url-substring-check)")
            new_lineno += 1
        elif line.startswith(" "):
            new_lineno += 1
    return hits


def _codeql_hits_in_text(text: str, rel_path: str) -> list[str]:
    hits: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if (
            stripped
            and not stripped.startswith("#")
            and "codeql-ok" not in stripped.lower()
            and "urlparse(" not in stripped
            and "has_endpoint(" not in stripped
            and _CODEQL_URL_SUBSTR_RE.search(stripped)
        ):
            hits.append(f"{rel_path}:{lineno} (incomplete-url-substring-check)")
    return hits


def _walk_py_files_for_codeql(repo_root: Path) -> list[str]:
    hits: list[str] = []
    if not repo_root.exists() or not repo_root.is_dir():
        return hits
    safe_root = ensure_safe_path(repo_root, repo_root, "repository root")
    for dirpath, dirnames, filenames in os.walk(safe_root, followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in FALLBACK_PRUNE_DIRS
            and not is_local_state_path((Path(dirpath) / d).relative_to(safe_root).as_posix())
            and not (Path(dirpath) / d).is_symlink()
        )
        for filename in sorted(filenames):
            if not filename.endswith(".py"):
                continue
            candidate = Path(dirpath) / filename
            if candidate.is_symlink() or not candidate.is_file():
                continue
            safe_file = ensure_safe_path(safe_root, candidate, "python file")
            rel_path = relative_display(safe_file, repo_root)
            try:
                text = safe_file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            hits.extend(_codeql_hits_in_text(text, rel_path))
    return hits


def _check_codeql_hygiene(repo_root: Path) -> tuple[bool, list[str]]:
    if not is_git_repo(repo_root):
        return True, []
    try:
        merge_base = resolve_git_base_ref(repo_root)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, [f"codeql (git-diff-error:{type(exc).__name__})"]
    diff_options = [
        "git", "-c", "core.quotepath=false", "diff",
        "--src-prefix=a/", "--dst-prefix=b/", "--no-color", "--no-relative",
        "--no-ext-diff", "--no-textconv", "--unified=0", "--full-index",
        "--no-renames", "--diff-filter=d",
    ]
    comparisons = ["--cached"]
    run_fallback_walk = merge_base is None
    if merge_base is not None:
        comparisons.insert(0, f"{merge_base}..HEAD")
        comparisons.append("HEAD")
    else:
        try:
            head_proc = subprocess.run(
                ["git", "rev-parse", "--verify", "--quiet", "HEAD^{commit}", "--"],
                cwd=str(repo_root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return False, [f"codeql (git-diff-error:{type(exc).__name__})"]
        if head_proc.returncode == 0 and head_proc.stdout.strip():
            comparisons.insert(0, "HEAD")

    hits: list[str] = []
    for comparison in comparisons:
        try:
            proc = subprocess.run(
                [*diff_options, comparison, "--"],
                cwd=str(repo_root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            hits.append(f"codeql (git-diff-error:{type(exc).__name__})")
            continue
        if proc.returncode not in (0, 1):
            hits.append(f"codeql (git-diff-error:exit-{proc.returncode})")
            continue
        hits.extend(_codeql_hits_from_diff(proc.stdout))
    if run_fallback_walk:
        hits.extend(_walk_py_files_for_codeql(repo_root))
    deduped = dedupe_preserve_order(hits)
    return len(deduped) == 0, deduped


def command_gate(
    repo_root: Path,
    feature_id: str,
    stage: str,
    *,
    trusted_signers: Path | None = None,
    live_ci: bool = False,
    runner: Any = None,
) -> dict[str, Any]:
    if stage not in ("pre-dispatch", "pre-pr", "done"):
        raise SystemExit(f"Invalid gate stage '{stage}'. Expected pre-dispatch, pre-pr, or done.")
    with _io_lock.locked_specs(repo_root):
        feature_dir, state = open_feature(repo_root, feature_id)
        kind, _record, _primary, _context = resolve_target(state, feature_id)
        if kind != "feature":
            raise SystemExit(f"Target {feature_id} is not a feature ID.")

        return evaluate_gate(repo_root, feature_dir, state, stage, trusted_signers, live_ci=live_ci, runner=runner)


def _verified_published_untracked_path(
    repo_root: Path, state: dict[str, Any], current_head: str | None
) -> str | None:
    completion = state.get("completion") or {}
    if completion.get("status") != "complete" or not current_head:
        return None
    if completion.get("head_sha") != current_head:
        return None
    doc_rel = completion.get("doc_path")
    expected_digest = completion.get("digest")
    if not isinstance(doc_rel, str) or not doc_rel:
        return None
    if not isinstance(expected_digest, str) or not expected_digest:
        return None
    if "\\" in doc_rel or doc_rel.startswith("/") or Path(doc_rel).is_absolute():
        return None
    if any(seg in ("", ".", "..") for seg in doc_rel.split("/")):
        return None
    if _is_forbidden_git_path(doc_rel):
        return None
    try:
        candidate = ensure_safe_path(repo_root, repo_root / doc_rel, "published doc")
        if relative_display(candidate, repo_root) != doc_rel:
            return None
        if not candidate.is_file():
            return None
        if hashlib.sha256(candidate.read_bytes()).hexdigest() != expected_digest:
            return None
    except (SystemExit, OSError, ValueError):
        return None
    return doc_rel


def _review_blockers(state: dict, trusted_signers: Path | None, root: Path) -> list[str]:
    pending = set()
    refresh = False
    for review in state.get("reviews", []):
        target = review["target_id"]
        key = target, review["reviewer"]
        if review["verdict"] == "changes-requested":
            pending.add(key)
        elif key in pending:
            if trusted_signers and not signed_by(review, "review:" + key[1], trusted_signers, root):
                continue
            pending.remove(key)
            refresh = True
        if target == state["feature_id"] and review["verdict"] == "approve":
            refresh = False
    reasons = [f"Unresolved changes-requested on {t} by {r}" for t, r in sorted(pending)]
    if refresh:
        reasons.append("Refresh feature approval after resolving descendant review requests.")
    return reasons


def evaluate_gate(repo_root: Path, feature_dir: Path, state: dict, stage: str,
                  trusted_signers: Path | None = None, *, published: str | None = None,
                  cross_phase: bool = False, live_ci: bool = False, runner: Any = None) -> dict:
    """Evaluate the same locked snapshot for reporting and state transitions."""
    feature_id = state["feature_id"]
    checks: list[dict[str, Any]] = []
    blockers: list[str] = []

    assessment = assess_readiness(repo_root, feature_dir, state)
    scores = assessment["scores"]
    repairs = assessment["repairs"]
    low_scores = {cat: score for cat, score in scores.items() if score < 7}
    rubric_ok = assessment["passed"]
    checks.append(
        {
            "name": "rubric_floor",
            "passed": rubric_ok,
            "detail": "Every item scored at least 7" if rubric_ok else f"Categories below 7: {low_scores}",
            "basis": assessment["basis"],
            "scores": scores,
            "repairs": repairs,
        }
    )
    if not rubric_ok:
        blockers.extend(
            f"{repair['id']} {repair['field']}: {repair['reason']}" for repair in repairs
        )

    missing_areas = [r["id"] for r in repairs if r["field"] in ("affected_areas", "specs")]
    checks.append(
        {
            "name": "affected_areas",
            "passed": not missing_areas,
            "detail": "All work items have bounded paths" if not missing_areas else f"Invalid scopes: {missing_areas}",
        }
    )

    dep_errors: list[str] = []
    for spec in state.get("specs", []):
        for dep in spec.get("depends_on", []):
            if dep == spec["id"] or (spec.get("phase_id") and dep == spec["phase_id"]):
                dep_errors.append(f"Self-dependency cycle detected: {spec['id']} -> {dep}")
    if not dep_errors:
        try:
            # Check completed dependencies too, even if the runnable queue is empty.
            plan_state = dict(state, specs=[dict(item, status="todo") for item in state["specs"]])
            resolve_execution_dependencies(plan_state, work_items(plan_state))
        except SystemExit as exc:
            dep_errors.append(str(exc))
    deps_ok = len(dep_errors) == 0
    checks.append(
        {
            "name": "dependency_graph",
            "passed": deps_ok,
            "detail": "Dependency graph is acyclic and all targets resolve" if deps_ok else "; ".join(dep_errors),
        }
    )
    if not deps_ok:
        blockers.extend(dep_errors)

    blocked = [item["id"] for item in state["phases"] + work_items(state) if item["status"] == "blocked"]
    if state["status"] == "blocked":
        blocked.append(feature_id)
    if blocked and stage == "pre-dispatch" and deps_ok:
        pending = [item for item in work_items(state) if item["status"] != "done"]
        order = {phase["id"]: i for i, phase in enumerate(state["phases"])}
        waiting = blocked_reasons(state, pending, resolve_execution_dependencies(state, pending), order, cross_phase)
        if any(item["id"] not in waiting for item in pending):
            blocked = []
    if blocked:
        blockers.append("Blocked work: " + ", ".join(blocked))
        checks.append({"name": "blocked", "passed": False, "detail": blockers[-1]})
    if stage in ("pre-pr", "done"):
        incomplete_phases = [
            phase["id"]
            for phase in state.get("phases", [])
            if not phase_is_effectively_done(phase, state.get("specs", []))
        ]
        incomplete_specs = [spec["id"] for spec in work_items(state) if spec["status"] != "done"]
        done_ok = bool(work_items(state)) and not incomplete_phases and not incomplete_specs
        if not work_items(state):
            blockers.append("Cannot finish a feature with no work items.")
        checks.append(
            {
                "name": "all_done",
                "passed": done_ok,
                "detail": "All phases and work-item specs are done" if done_ok else f"Incomplete phases={incomplete_phases}, specs={incomplete_specs}",
            }
        )
        if not done_ok:
            if incomplete_phases:
                blockers.append("Incomplete phases: " + ", ".join(incomplete_phases))
            if incomplete_specs:
                blockers.append("Incomplete work-item specs: " + ", ".join(incomplete_specs))

        current_head = git_head_sha(repo_root)
        evidence = verification_status(repo_root, feature_dir, state, current_head)
        missing = evidence["stale"]
        detail = "All work items have current verification results"
        if missing:
            detail = "Run verify (--verified-by is history only): " + ", ".join(
                f"{item['id']} ({item['reason']})" for item in missing
            )
            blockers.append(detail)
        checks.append({"name": "verified_by", "passed": not missing, "detail": detail, "stale": missing})

        feature_reviews = [r for r in state.get("reviews", []) if r.get("target_id") == feature_id]
        latest_review = feature_reviews[-1] if feature_reviews else None
        current_spec_hash = compute_spec_hash(repo_root, feature_dir, state.get("specs", []))
        review_reason = ""
        if not latest_review:
            review_ok = False
            review_reason = "No feature-level review recorded."
        elif latest_review.get("verdict") != "approve":
            review_ok = False
            review_reason = f"Latest review verdict is '{latest_review.get('verdict')}' (expected 'approve')."
        elif latest_review.get("epoch", 0) != state.get("epoch", 0):
            review_ok = False
            review_reason = "Latest review predates reopened work."
        elif latest_review.get("spec_hash") != current_spec_hash:
            review_ok = False
            review_reason = "Latest review is stale: spec files changed since review."
        elif not current_head:
            review_ok = False
            review_reason = "Unable to resolve current git HEAD SHA for review verification."
        elif not latest_review.get("head_sha"):
            review_ok = False
            review_reason = "Latest review is missing a recorded git HEAD SHA."
        elif latest_review.get("head_sha") != current_head:
            review_ok = False
            review_reason = "Latest review is stale: git HEAD changed since review."
        elif trusted_signers and not signed_by(latest_review, "review:" + latest_review["reviewer"], trusted_signers, repo_root):
            review_ok = False
            review_reason = "Missing or untrusted reviewer signature."
        else:
            review_ok = True
            review_reason = f"Approved by {latest_review['reviewer']} at {latest_review['timestamp']}"
        objections = _review_blockers(state, trusted_signers, repo_root)
        if objections:
            review_reason = "; ".join(([] if review_ok else [review_reason]) + objections)
            review_ok = False
        checks.append({"name": "review_approved", "passed": review_ok, "detail": review_reason,
                       "basis": "signature" if trusted_signers else "attestation"})
        if not review_ok:
            blockers.append(review_reason)

        git_ok, git_violations = _check_git_hygiene(repo_root)
        exempt_doc = published or _verified_published_untracked_path(repo_root, state, current_head)
        if exempt_doc:
            # A publish retry or verified current-HEAD doc has already matched the exact output digest.
            git_violations = [v for v in git_violations if v != f"??:{exempt_doc}"]
            git_ok = not git_violations
        checks.append(
            {
                "name": "git_hygiene",
                "passed": git_ok,
                "detail": "Working tree clean and no forbidden scratch paths tracked" if git_ok else f"Git hygiene violations: {git_violations}",
            }
        )
        if not git_ok:
            blockers.append("Git working tree is dirty or tracks forbidden local/scratch paths: " + ", ".join(git_violations))

        secret_ok, secret_hits = _check_test_secret_hygiene(repo_root)
        checks.append(
            {
                "name": "test_credential_hygiene",
                "passed": secret_ok,
                "detail": "No hardcoded credential-named literals in tests/" if secret_ok else f"Flagged assignments in tests/: {len(secret_hits)}",
            }
        )
        if not secret_ok:
            shown_hits = "; ".join(secret_hits[:10])
            extra = f" (+{len(secret_hits) - 10} more)" if len(secret_hits) > 10 else ""
            blockers.append("Credential-named literal assignment detected in tests/: " + shown_hits + extra)

        codeql_ok, codeql_hits = _check_codeql_hygiene(repo_root)
        checks.append(
            {
                "name": "codeql_hygiene",
                "passed": codeql_ok,
                "detail": "No raw URL substring checks in added Python lines" if codeql_ok else f"Flagged URL substring checks: {len(codeql_hits)}",
            }
        )
        if not codeql_ok:
            shown_ql = "; ".join(codeql_hits[:10])
            extra_ql = f" (+{len(codeql_hits) - 10} more)" if len(codeql_hits) > 10 else ""
            blockers.append("CodeQL-class Python URL substring check detected (use urlparse or has_endpoint): " + shown_ql + extra_ql)

    if stage == "done":
        ci_ok = True
        if not live_ci or trusted_signers:
            ci_info = state.get("ci")
            if not ci_info:
                ci_ok = False
                ci_detail = "No CI status recorded. Check the actual run and record its result."
            elif ci_info.get("status") != "passed":
                ci_ok = False
                ci_detail = f"CI status is '{ci_info.get('status')}' (expected 'passed')."
            elif not current_head:
                ci_ok = False
                ci_detail = "Unable to resolve current git HEAD SHA for CI verification."
            elif not ci_info.get("head_sha"):
                ci_ok = False
                ci_detail = "CI receipt is missing a recorded git HEAD SHA."
            elif ci_info.get("head_sha") != current_head:
                ci_ok = False
                ci_detail = "CI receipt is stale: git HEAD changed since CI passed."
            elif ci_info.get("epoch", 0) != state.get("epoch", 0):
                ci_ok = False
                ci_detail = "CI status predates reopened work."
            elif trusted_signers and (not ci_info.get("ref") or ci_info.get("target_id") != feature_id
                                      or not signed_by(ci_info, "ci", trusted_signers, repo_root)):
                ci_ok = False
                ci_detail = "A signed CI result with a run reference is required."
            else:
                ci_ok = True
                ci_detail = f"CI passed ({ci_info.get('ref') or ci_info['timestamp']})"
            ci_basis = "signature" if trusted_signers else (ci_info.get("basis", "attestation") if ci_info else "attestation")
        if live_ci and ci_ok:
            ci_basis = "provider-gh"
            if not current_head:
                ci_ok = False
                ci_detail = "Unable to resolve current git HEAD SHA for live CI verification."
            else:
                try:
                    live = fetch_github_ci(repo_root, current_head, runner=runner or subprocess.run)
                except SystemExit as exc:
                    ci_ok = False
                    ci_detail = str(exc)
                else:
                    ci_ok = live["status"] == "passed"
                    ci_detail = f"Live CI {live['status']}: {live['reason']}"
        checks.append({"name": "ci_passed", "passed": ci_ok, "detail": ci_detail, "basis": ci_basis})
        if not ci_ok:
            blockers.append(ci_detail)

    return {
        "feature_id": feature_id,
        "stage": stage,
        "passed": len(blockers) == 0,
        "checks": checks,
        "blockers": blockers,
    }


register_gate_evaluator(evaluate_gate)


def command_doctor(repo_root: Path) -> dict[str, Any]:
    """Run strictly read-only repository, containment, graph, and tooling diagnostics."""
    checks: list[dict[str, Any]] = []

    in_git = is_git_repo(repo_root)
    head_sha = git_head_sha(repo_root) if in_git else None
    violations = working_tree_violations(repo_root) if in_git else []
    if not in_git:
        git_status, git_ok, git_detail = "degraded", False, "Not inside a Git worktree."
    elif not head_sha:
        git_status, git_ok, git_detail = "degraded", False, "Git HEAD is unresolved (no committed HEAD)."
    elif violations:
        git_status = "degraded"
        git_ok = False
        git_detail = f"Working tree is dirty ({len(violations)} violation(s)): {', '.join(violations[:5])}"
    else:
        git_status, git_ok, git_detail = "ok", True, f"Clean Git worktree at HEAD {head_sha[:12]}."
    checks.append({
        "name": "git",
        "status": git_status,
        "ok": git_ok,
        "detail": git_detail,
        "head_sha": head_sha,
        "violations": violations,
    })

    specs_dir = repo_root / ".specs"
    symlinks: list[str] = []
    if specs_dir.is_symlink():
        specs_status, specs_ok, specs_detail = "degraded", False, ".specs is a symbolic link."
    elif not specs_dir.exists():
        specs_status, specs_ok, specs_detail = "absent", True, ".specs directory is absent."
    elif not specs_dir.is_dir():
        specs_status, specs_ok, specs_detail = "degraded", False, ".specs exists but is not a directory."
    else:
        try:
            ensure_safe_path(repo_root, specs_dir, ".specs")
        except SystemExit as exc:
            specs_status, specs_ok, specs_detail = "degraded", False, str(exc)
        else:
            walk_errors: list[OSError] = []
            for dirpath, dirnames, filenames in os.walk(specs_dir, onerror=walk_errors.append, followlinks=False):
                kept: list[str] = []
                for dirname in sorted(dirnames):
                    cand = Path(dirpath) / dirname
                    if cand.is_symlink():
                        symlinks.append(cand.relative_to(repo_root).as_posix())
                    else:
                        kept.append(dirname)
                dirnames[:] = kept
                for filename in sorted(filenames):
                    cand = Path(dirpath) / filename
                    if cand.is_symlink():
                        symlinks.append(cand.relative_to(repo_root).as_posix())
            if walk_errors:
                specs_status = "degraded"
                specs_ok = False
                specs_detail = f"Unable to inspect .specs/: {walk_errors[0]}"
            elif symlinks:
                specs_status = "degraded"
                specs_ok = False
                specs_detail = f"Symlink(s) inside .specs/: {', '.join(symlinks[:5])}"
            else:
                specs_status = "ok"
                specs_ok = True
                specs_detail = ".specs/ containment verified (no symlinks)."
    specs_check: dict[str, Any] = {
        "name": "specs_containment",
        "status": specs_status,
        "ok": specs_ok,
        "detail": specs_detail,
    }
    if symlinks:
        specs_check["symlinks"] = symlinks
    checks.append(specs_check)

    graph_db_path: str | None = None
    graph_stale: bool | None = None
    graph_head: str | None = None
    try:
        insights = GraphAdapter(repo_root, use_graph=True).load()
    except SystemExit as exc:
        graph_status, graph_ok, graph_detail = "degraded", False, str(exc)
    else:
        graph_db_path = insights.get("db_path")
        graph_stale = insights.get("stale")
        graph_head = insights.get("graph_head_sha")
        if insights.get("error"):
            graph_status, graph_ok, graph_detail = "degraded", False, f"Graph DB error: {insights['error']}"
        elif not insights.get("available"):
            local_db = repo_root / ".code-review-graph" / "graph.db"
            if local_db.exists():
                graph_status, graph_ok, graph_detail = "degraded", False, ".code-review-graph/graph.db is not a regular file."
            else:
                graph_status, graph_ok, graph_detail = "absent", True, "No .code-review-graph/graph.db found."
        elif graph_stale is True:
            g_sha = (graph_head or "unknown")[:12]
            r_sha = (insights.get("repo_head_sha") or "unknown")[:12]
            graph_status = "degraded"
            graph_ok = False
            graph_detail = f"Graph DB at {graph_db_path} is stale (graph={g_sha}, head={r_sha}). Refresh the index."
        elif graph_stale is None:
            graph_status = "degraded"
            graph_ok = False
            graph_detail = f"Graph DB at {graph_db_path} has unverified freshness (missing HEAD metadata)."
        else:
            graph_status = "ok"
            graph_ok = True
            graph_detail = f"Graph DB at {graph_db_path} is fresh."
    checks.append({
        "name": "graph",
        "status": graph_status,
        "ok": graph_ok,
        "detail": graph_detail,
        "db_path": graph_db_path,
        "stale": graph_stale,
        "head_sha": graph_head,
    })

    keygen_path = shutil.which("ssh-keygen")
    checks.append({
        "name": "ssh_keygen",
        "status": "ok" if keygen_path else "absent",
        "ok": True,
        "available": bool(keygen_path),
        "path": keygen_path,
        "detail": (
            f"ssh-keygen available at {keygen_path}."
            if keygen_path
            else "ssh-keygen not found on PATH (optional; needed only for --trusted-signers)."
        ),
    })

    return {
        "ok": all(check["ok"] for check in checks),
        "checks": checks,
    }
