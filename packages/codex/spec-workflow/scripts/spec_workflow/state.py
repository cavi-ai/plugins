"""Feature state synchronization, tracker rendering, and lifecycle state commands."""

from __future__ import annotations

import hashlib
import re
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Any

from . import io_lock as _io_lock
from .graph import compute_spec_hash, git_commit_is_ancestor, git_head_sha
from .io_lock import (
    COMPLETION_SECTIONS,
    STATUS_VALUES,
    clean_inline_markdown,
    dedupe_preserve_order,
    ensure_safe_path,
    escape_table_cell,
    load_json,
    markdown_bullets,
    now_iso,
    relative_display,
    render_template,
    slugify,
    title_case_from_slug,
    today_string,
    write_json,
    write_text,
)
from .parser import (
    _extract_section_items,
    build_light_spec_context,
    build_spec_context,
    extract_file_paths,
    feature_folder_name,
    first_heading_title,
    infer_dependencies,
    parse_analysis_blueprint,
    parse_execution_section,
    parse_plan_item,
    parse_markdown_sections,
    parse_spec_sections,
    parse_validation_report,
    phrase_is_generic,
    semantic_slug_from_phrases,
    stated_reason,
)


_LIGHT_SCAFFOLD_MAX_BYTES = 4096


def discover_feature_dirs(spec_root: Path) -> list[Path]:
    if spec_root.is_symlink():
        raise SystemExit(f".specs directory is a symbolic link: {spec_root}")
    if not spec_root.exists():
        return []
    ensure_safe_path(spec_root.parent, spec_root, ".specs")
    feature_dirs: list[Path] = []
    for path in sorted(spec_root.iterdir()):
        if path.is_symlink():
            raise SystemExit(f"Feature directory is a symbolic link: {path}")
        if path.is_dir():
            ensure_safe_path(spec_root, path, "feature directory")
            feature_dirs.append(path)
    return feature_dirs


def find_target_record(state: dict[str, Any], target_id: str) -> tuple[str, dict[str, Any]]:
    if target_id == state["feature_id"]:
        return "feature", state
    for phase in state["phases"]:
        if phase["id"] == target_id:
            return "phase", phase
    for spec in state["specs"]:
        if spec["id"] == target_id:
            return "spec", spec
    raise SystemExit(f"Unknown target ID: {target_id}")


def collect_scope_specs(state: dict[str, Any], target_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    feature_overview = next(
        (item for item in state["specs"] if item["phase_id"] is None and not is_work_item(item)),
        None,
    )
    target_kind, target_record = find_target_record(state, target_id)
    primary: list[dict[str, Any]] = []
    context: list[dict[str, Any]] = []
    if target_kind == "feature":
        primary = list(state["specs"])
    elif target_kind == "phase":
        primary = [spec for spec in state["specs"] if spec["phase_id"] == target_id]
        if feature_overview:
            context.append(feature_overview)
    else:
        primary = [target_record]
        if target_record["phase_id"]:
            phase_overview = next(
                (
                    item
                    for item in state["specs"]
                    if item["phase_id"] == target_record["phase_id"] and item["relative_path"].split("/")[-1].startswith("00-")
                ),
                None,
            )
            if phase_overview and phase_overview["id"] != target_record["id"]:
                context.append(phase_overview)
        if feature_overview and feature_overview["id"] != target_record["id"]:
            context.append(feature_overview)
    return primary, context


def relevant_validations_for_target(state: dict[str, Any], target_id: str, primary_specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    validation_targets = {target_id}
    validation_targets.update(spec["id"] for spec in primary_specs)
    relevant = [item for item in state.get("validations", []) if item.get("target_id") in validation_targets]
    return sorted(relevant, key=lambda item: (item.get("date") or "", item["path"]))


def implementation_slug(repo_root: Path, state: dict[str, Any], target_id: str, primary_specs: list[dict[str, Any]], primary_parsed: list[dict[str, Any]]) -> str:
    target_kind, target_record = find_target_record(state, target_id)
    phrases: list[str] = []

    feature_title = state["feature_title"]
    if not phrase_is_generic(feature_title):
        phrases.append(feature_title)

    if target_kind == "feature":
        child_titles = [spec["title"] for spec in primary_specs if not phrase_is_generic(spec["title"])]
        phrases.extend(child_titles[:3])
    elif target_kind == "phase":
        if not phrase_is_generic(target_record["title"]):
            phrases.append(target_record["title"])
        child_titles = [spec["title"] for spec in primary_specs if not phrase_is_generic(spec["title"])]
        phrases.extend(child_titles[:3])
    else:
        if not phrase_is_generic(target_record["title"]):
            phrases.append(target_record["title"])
        parsed = primary_parsed[0] if primary_parsed else {}
        sections = parsed.get("sections", {})
        phrases.extend(
            [
                sections.get("objective", ""),
                sections.get("why", ""),
                sections.get("scope", ""),
            ]
        )

    slug = semantic_slug_from_phrases(phrases)
    if slug == "implementation-handoff":
        fallback = semantic_slug_from_phrases([state["analysis_slug"], target_record.get("title", "")])
        return fallback
    return slug


def find_feature_dir_for_target(target: str, index: dict[str, Any], repo_root: Path) -> Path:
    prefixes = {
        "feature": index.get("features", []),
        "phase": index.get("phases", []),
        "spec": index.get("specs", []),
    }
    prefix = target.split(":", 1)[0]
    spec_root = repo_root / ".specs"
    for item in prefixes.get(prefix, []):
        if item["id"] == target:
            return ensure_safe_path(spec_root, repo_root / item["feature_path"], "feature directory")
    raise SystemExit(f"Unknown target ID: {target}")


def resolve_dependency_ref(
    raw_ref: str,
    spec: dict[str, Any],
    phases: list[dict[str, Any]],
    specs: list[dict[str, Any]],
) -> str:
    ref = raw_ref.strip().strip("`").strip()
    if not ref:
        return ""
    spec_ids = {item["id"] for item in specs}
    phase_ids = {item["id"] for item in phases}
    if ref in spec_ids or ref in phase_ids:
        return ref
    ref_clean = ref.rstrip("/")
    ref_no_md = ref_clean[:-3] if ref_clean.endswith(".md") else ref_clean
    ref_no_spec = ref_no_md[:-5] if ref_no_md.endswith(".spec") else ref_no_md
    for phase in phases:
        phase_rel = phase["relative_path"].rstrip("/")
        if ref_clean in {phase["path"].rstrip("/"), phase_rel, Path(phase_rel).name}:
            return phase["id"]
    same_phase = [item for item in specs if item.get("phase_id") == spec.get("phase_id")]
    for pool in (same_phase, specs):
        matches = []
        for candidate in pool:
            rel = candidate["relative_path"]
            rel_no_md = rel[:-3] if rel.endswith(".md") else rel
            rel_no_spec = rel_no_md[:-5] if rel_no_md.endswith(".spec") else rel_no_md
            name = Path(rel).name
            name_no_md = name[:-3] if name.endswith(".md") else name
            name_no_spec = name_no_md[:-5] if name_no_md.endswith(".spec") else name_no_md
            if ref_clean in {candidate["path"], rel, name} or ref_no_md in {rel_no_md, name_no_md} or ref_no_spec in {rel_no_spec, name_no_spec}:
                matches.append(candidate["id"])
        if len(matches) > 1:
            raise SystemExit(f"{spec['path']}: Execution: Ambiguous Depends On target {ref!r}. Use a full ID.")
        if matches:
            return matches[0]
    return ref


def _numbered_path_key(path: Path) -> tuple[int, str]:
    match = re.match(r"^(?:phase-)?(\d+)-", path.name)
    return (int(match.group(1)) if match else -1, path.name)


def sync_feature(feature_dir: Path, repo_root: Path) -> dict[str, Any]:
    with _io_lock.locked_specs(repo_root):
        spec_root = repo_root / ".specs"
        feature_dir = ensure_safe_path(spec_root, feature_dir, "feature directory")
        state_path = ensure_safe_path(feature_dir, feature_dir / "state.json", "state file")
        existing = load_json(state_path, {})

        feature_name = feature_dir.name
        feature_id = f"feature:{feature_name}"
        analysis_slug = existing.get("analysis_slug")
        if not analysis_slug:
            match = re.match(r"^(.*)-\d{4}-\d{2}-\d{2}(?:-\d{2})?$", feature_name)
            analysis_slug = match.group(1) if match else feature_name

        feature_title = existing.get("feature_title") or title_case_from_slug(analysis_slug)
        analysis_source = existing.get("analysis_source")
        analysis_title = existing.get("analysis_title") or feature_title
        feature_notes = existing.get("notes", [])
        feature_status = existing.get("status", "todo")
        created_at = existing.get("created_at", now_iso())

        existing_phases = {item["id"]: item for item in existing.get("phases", [])}
        existing_specs = {item["id"]: item for item in existing.get("specs", [])}
        existing_validations = {item["id"]: item for item in existing.get("validations", [])}
        existing_completion = existing.get("completion", {})
        existing_verified_by = list(dict.fromkeys(existing.get("verified_by", [])))
        existing_reviews = list(existing.get("reviews", []))
        existing_ci = existing.get("ci")

        specs: list[dict[str, Any]] = []
        phases: list[dict[str, Any]] = []

        root_spec_paths = sorted(feature_dir.glob("*.spec.md"), key=_numbered_path_key)
        for spec_path in root_spec_paths:
            spec_path = ensure_safe_path(feature_dir, spec_path, "spec file")
            if not spec_path.is_file():
                continue
            relative = relative_display(spec_path, feature_dir)
            spec_id = f"spec:{feature_name}:{relative[:-3]}"
            parsed = parse_spec_sections(spec_path)
            previous = existing_specs.get(spec_id, {})
            specs.append(
                {
                    "id": spec_id,
                    "title": parsed["title"],
                    "status": previous.get("status", "todo"),
                    "notes": previous.get("notes", []),
                    "path": relative_display(spec_path, repo_root),
                    "relative_path": relative,
                    "phase_id": None,
                    "affected_areas": parsed["affected_areas"],
                    "affected_files": list(dict.fromkeys(parsed["affected_files"])),
                    "execution_mode": parsed.get("execution_mode", "auto"),
                    "depends_on": list(parsed.get("depends_on", [])),
                    "verified_by": list(dict.fromkeys(previous.get("verified_by", []))),
                    "validation_ids": [],
                }
            )

        phase_dirs = sorted(feature_dir.glob("phase-*"), key=_numbered_path_key)
        for phase_dir in phase_dirs:
            phase_dir = ensure_safe_path(feature_dir, phase_dir, "phase directory")
            if not phase_dir.is_dir():
                continue
            phase_id = f"phase:{feature_name}:{phase_dir.name}"
            phase_title = title_case_from_slug(re.sub(r"^phase-\d+-", "", phase_dir.name))
            previous_phase = existing_phases.get(phase_id, {})
            phase_spec_ids: list[str] = []
            phase_affected_areas: list[str] = []
            phase_affected_files: list[str] = []
            for spec_path in sorted(phase_dir.glob("*.spec.md"), key=_numbered_path_key):
                spec_path = ensure_safe_path(feature_dir, spec_path, "spec file")
                if not spec_path.is_file():
                    continue
                relative = relative_display(spec_path, feature_dir)
                spec_id = f"spec:{feature_name}:{relative[:-3]}"
                parsed = parse_spec_sections(spec_path)
                previous_spec = existing_specs.get(spec_id, {})
                phase_spec_ids.append(spec_id)
                phase_affected_areas.extend(parsed["affected_areas"])
                phase_affected_files.extend(parsed["affected_files"])
                specs.append(
                    {
                        "id": spec_id,
                        "title": parsed["title"],
                        "status": previous_spec.get("status", "todo"),
                        "notes": previous_spec.get("notes", []),
                        "path": relative_display(spec_path, repo_root),
                        "relative_path": relative,
                        "phase_id": phase_id,
                        "affected_areas": parsed["affected_areas"],
                        "affected_files": list(dict.fromkeys(parsed["affected_files"])),
                        "execution_mode": parsed.get("execution_mode", "auto"),
                        "depends_on": list(parsed.get("depends_on", [])),
                        "verified_by": list(dict.fromkeys(previous_spec.get("verified_by", []))),
                        "validation_ids": [],
                    }
                )
            phase_work_specs = [
                s for s in specs if s.get("phase_id") == phase_id and is_work_item(s)
            ]
            prev_phase_status = previous_phase.get("status", "todo")
            if phase_work_specs:
                if all(s.get("status") == "done" for s in phase_work_specs):
                    derived_phase_status = "done"
                elif prev_phase_status == "done":
                    derived_phase_status = (
                        "todo"
                        if all(s.get("status") == "todo" for s in phase_work_specs)
                        else "in-progress"
                    )
                else:
                    derived_phase_status = prev_phase_status
            else:
                derived_phase_status = prev_phase_status
            phases.append(
                {
                    "id": phase_id,
                    "title": previous_phase.get("title", phase_title),
                    "status": derived_phase_status,
                    "notes": previous_phase.get("notes", []),
                    "path": relative_display(phase_dir, repo_root),
                    "relative_path": relative_display(phase_dir, feature_dir),
                    "spec_ids": phase_spec_ids,
                    "affected_areas": list(dict.fromkeys(phase_affected_areas)),
                    "affected_files": list(dict.fromkeys(phase_affected_files)),
                    "verified_by": list(dict.fromkeys(previous_phase.get("verified_by", []))),
                    "validation_ids": [],
                }
            )

        validations_dir = ensure_safe_path(feature_dir, feature_dir / "validations", "validations directory")
        validations: list[dict[str, Any]] = []
        if validations_dir.exists():
            for report_path in sorted(validations_dir.glob("*.validation.md")):
                report_path = ensure_safe_path(feature_dir, report_path, "validation report")
                if not report_path.is_file():
                    continue
                report_name = report_path.name
                match = re.match(r"^(feature|phase|spec)--(.+?)--(\d{4}-\d{2}-\d{2})(?:--\d{2})?\.validation\.md$", report_name)
                report_id = f"validation:{feature_name}:{report_name[:-3]}"
                previous = existing_validations.get(report_id, {})
                parsed_report = parse_validation_report(report_path)
                validations.append(
                    {
                        "id": report_id,
                        "target_kind": parsed_report.get("target_kind") or previous.get("target_kind", match.group(1) if match else "feature"),
                        "target_id": parsed_report.get("target_id") or previous.get("target_id"),
                        "target_slug": previous.get("target_slug", match.group(2) if match else report_name),
                        "date": parsed_report.get("date") or previous.get("date", match.group(3) if match else today_string()),
                        "path": relative_display(report_path, repo_root),
                        "summary": parsed_report.get("summary") or previous.get("summary"),
                        "scores": parsed_report.get("scores") or previous.get("scores", {}),
                        "recommendations": parsed_report.get("recommendations") or previous.get("recommendations", []),
                    }
                )

        validation_ids_by_target: dict[str, list[str]] = {}
        for validation in validations:
            if validation.get("target_id"):
                validation_ids_by_target.setdefault(validation["target_id"], []).append(validation["id"])

        feature_validation_ids = list(dict.fromkeys(validation_ids_by_target.get(feature_id, [])))
        for phase in phases:
            phase["validation_ids"] = list(dict.fromkeys(validation_ids_by_target.get(phase["id"], [])))
        for spec in specs:
            spec["validation_ids"] = list(dict.fromkeys(validation_ids_by_target.get(spec["id"], [])))
            resolved_deps = [
                resolve_dependency_ref(dep, spec, phases, specs)
                for dep in spec.get("depends_on", [])
            ]
            spec["depends_on"] = dedupe_preserve_order([dep for dep in resolved_deps if dep])

        feature_affected_areas: list[str] = []
        feature_affected_files: list[str] = []
        for spec in specs:
            feature_affected_areas.extend(spec.get("affected_areas", []))
            feature_affected_files.extend(spec.get("affected_files", []))

        completion_file = ensure_safe_path(feature_dir, feature_dir / ".completed.md", "completion file")
        completion = dict(existing_completion)
        if completion.get("status") == "complete":
            head = git_head_sha(repo_root)
            if (not completion_file.is_file() or not head
                    or not git_commit_is_ancestor(repo_root, completion.get("head_sha"), head)
                    or completion.get("spec_hash") != compute_spec_hash(repo_root, feature_dir, specs)
                    or completion.get("digest") != hashlib.sha256(completion_file.read_bytes()).hexdigest()
                    or not any(is_work_item(item) for item in specs)
                    or any(item["status"] != "done" for item in specs if is_work_item(item))):
                completion = {"status": "incomplete"}
        if completion.get("status") != "complete":
            completion = {"status": "incomplete", "path": None, "completed_at": None, "doc_path": None}
            if feature_status == "done":
                feature_status = "in-progress"

        has_overview = any(
            spec.get("phase_id") is None and not is_work_item(spec)
            for spec in specs
        )
        has_root_work_items = any(
            spec.get("phase_id") is None and is_work_item(spec)
            for spec in specs
        )
        existing_mode = existing.get("mode")
        if phases:
            feature_mode = "full"
        elif existing_mode in ("light", "full"):
            feature_mode = existing_mode
        elif not has_overview and has_root_work_items:
            feature_mode = "light"
        else:
            feature_mode = "full"

        state = {
            "version": 1,
            "mode": feature_mode,
            "feature_id": feature_id,
            "feature_folder": feature_name,
            "feature_title": feature_title,
            "analysis_slug": analysis_slug,
            "analysis_title": analysis_title,
            "analysis_source": analysis_source,
            "created_at": created_at,
            "updated_at": now_iso(),
            "status": feature_status,
            "notes": feature_notes,
            "affected_areas": list(dict.fromkeys(feature_affected_areas)),
            "affected_files": list(dict.fromkeys(feature_affected_files)),
            "validation_ids": feature_validation_ids,
            "verified_by": existing_verified_by,
            "reviews": existing_reviews,
            "ci": existing_ci,
            "phases": phases,
            "specs": specs,
            "validations": validations,
            "completion": completion,
        }
        for key in ("epoch", "reopened", "runs"):
            if key in existing:
                state[key] = existing[key]
        tracker_path = ensure_safe_path(feature_dir, feature_dir / "tracker.md", "tracker file")
        write_json(state_path, state)
        write_text(tracker_path, render_tracker(state, repo_root))
        return state


def sync_state(repo_root: Path, pre_synced: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    with _io_lock.locked_specs(repo_root):
        spec_root = ensure_safe_path(repo_root, repo_root / ".specs", ".specs")
        spec_root.mkdir(parents=True, exist_ok=True)
        features: list[dict[str, Any]] = []
        for feature_dir in discover_feature_dirs(spec_root):
            if pre_synced and feature_dir.name in pre_synced:
                features.append(pre_synced[feature_dir.name])
            else:
                features.append(sync_feature(feature_dir, repo_root))
        index = {"generated_at": now_iso(), "features": [], "phases": [], "specs": []}
        for feature in features:
            feature_path = relative_display(repo_root / ".specs" / feature["feature_folder"], repo_root)
            index["features"].append(
                {
                    "id": feature["feature_id"],
                    "title": feature["feature_title"],
                    "status": feature["status"],
                    "feature_path": feature_path,
                    "phase_count": len(feature["phases"]),
                    "spec_count": len(feature["specs"]),
                    "completion_status": feature["completion"]["status"],
                }
            )
            for phase in feature["phases"]:
                index["phases"].append(
                    {
                        "id": phase["id"],
                        "title": phase["title"],
                        "status": phase["status"],
                        "feature_id": feature["feature_id"],
                        "feature_title": feature["feature_title"],
                        "feature_path": feature_path,
                        "path": phase["path"],
                        "spec_count": len(phase["spec_ids"]),
                    }
                )
            for spec in feature["specs"]:
                index["specs"].append(
                    {
                        "id": spec["id"],
                        "title": spec["title"],
                        "status": spec["status"],
                        "feature_id": feature["feature_id"],
                        "feature_title": feature["feature_title"],
                        "feature_path": feature_path,
                        "phase_id": spec["phase_id"],
                        "path": spec["path"],
                    }
                )
        write_json(ensure_safe_path(spec_root, spec_root / "index.json", "index file"), index)
        return index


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
            lines.append(f"- Note: {ci_info['note']}")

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
                lines.append(f"- {note['timestamp']}: {note['text']}")
            lines.append("")
    else:
        lines.append("- No notes recorded yet.")

    return "\n".join(lines).strip() + "\n"


def _prepare_import(repo_root: Path, analysis_path: Path, *, light: bool) -> dict[str, Any]:
    """Allocate stable item IDs before resolving any source references or writing files."""
    blueprint = parse_analysis_blueprint(analysis_path)
    spec_root = ensure_safe_path(repo_root, repo_root / ".specs", ".specs")
    slug = slugify(blueprint["title"])
    if not slug or slug == "item":
        slug = slugify(analysis_path.stem)
    folder = feature_folder_name(slug, today_string(), spec_root)
    blueprint.update(analysis_slug=slug, feature_folder=folder)
    items: list[dict[str, Any]] = []
    sources: dict[str, str] = {}
    errors: list[str] = []
    used_dirs: set[str] = set()
    protected = set(blueprint["protected_paths"])

    def paths(text: str) -> list[str]:
        return [path for path in extract_file_paths(text) if path not in protected]

    for phase in blueprint["phases"] or [blueprint]:
        is_root = phase is blueprint
        prefix = ""
        if is_root:
            raw_items = blueprint.get("root_items") or [blueprint["feature_summary"]]
            phase_paths = blueprint["analysis_paths"]
        else:
            raw_items = phase["items"] or [phase["summary"]]
            phase_paths = paths(phase["content"])
            subject = slugify(phase["subject"], max_length=40)
            base = f"phase-{phase['phase_number']:02d}-{subject}"
            directory = base
            suffix = 2
            while directory in used_dirs:
                directory = f"{base}-{suffix:02d}"
                suffix += 1
            used_dirs.add(directory)
            phase.update(directory=directory, slug=subject, affected_files=phase_paths)
            prefix = directory + "/"

        planned = []
        for index, raw in enumerate(raw_items, 1):
            item = parse_plan_item(raw)
            source_id, fields = item["source_id"], item["fields"]
            item_slug = slugify(item["title"], max_length=40)
            rel = f"{prefix}{index:02d}-{item_slug}.spec.md"
            scope = item.get("scope", item["objective"])
            files = paths(scope) if source_id else paths(scope) or phase_paths
            if source_id and "out of scope" in fields:
                conflicts = sorted(set(files).intersection(paths(fields["out of scope"])))
                if conflicts:
                    errors.append(f"{source_id}: scope also excludes {', '.join(conflicts)}.")
            item.update(
                id=f"spec:{folder}:{rel[:-3]}", relative_path=rel, scope=scope, affected_files=files,
                acceptance_criteria=[fields["acceptance"]] if "acceptance" in fields else [],
                depends_on=[], execution_mode="auto",
            )
            if source_id:
                if source_id in sources:
                    errors.append(f"Duplicate source ID {source_id}.")
                sources[source_id] = item["id"]
            planned.append(item)
            items.append(item)
        phase["planned_items"] = planned
        if not is_root and any(it["source_id"] for it in planned):
            phase["affected_files"] = sorted({p for it in planned for p in it["affected_files"]})

    if sources:
        # File names in acceptance commands and exclusions are not edit permissions.
        blueprint["analysis_paths"] = sorted({p for item in items for p in item["affected_files"]})

    for item in items:
        fields = item["fields"]
        if not fields:
            continue
        try:
            mode, refs = parse_execution_section(
                "Execution Mode: " + fields.get("execution mode", "auto")
                + "\nDepends On: " + fields.get("depends on", "none").rstrip(".")
            )
        except SystemExit as exc:
            errors.append(f"{item['source_id']}: Execution: {exc}")
            continue
        item["execution_mode"] = mode
        for ref in refs:
            if ref.upper() not in sources:
                errors.append(f"{item['source_id']}: unknown Depends On target {ref!r}.")
            else:
                item["depends_on"].append(sources[ref.upper()])
    try:
        TopologicalSorter({it["id"]: it["depends_on"] for it in items}).prepare()
    except CycleError as exc:
        errors.append("Dependency cycle in source plan: " + " -> ".join(exc.args[1]))

    if light:
        if sources and len(items) > 1:
            errors.append("A multi-item roadmap requires separate specs. Omit --light.")
        else:
            rel = f"01-{slugify(slug, max_length=40)}.spec.md"
            combined = items[0] if sources else {
                "title": blueprint["title"], "source_id": None, "depends_on": [],
                "affected_files": blueprint["analysis_paths"], "acceptance_criteria": blueprint["acceptance_items"],
            }
            combined.update(id=f"spec:{folder}:{rel[:-3]}", relative_path=rel, execution_mode="sequential")
            items = [combined]

    blueprint.update(import_items=items, errors=errors)
    return blueprint


def command_preview(repo_root: Path, analysis_arg: str | None, *, light: bool = False) -> dict[str, Any]:
    """Preview the source-to-spec mapping without acquiring a lock or creating .specs."""
    try:
        plan = _prepare_import(repo_root, _analysis_path(repo_root, analysis_arg), light=light)
    except SystemExit as exc:
        return {"ok": False, "items": [], "errors": [str(exc)]}
    fields = ("source_id", "id", "title", "depends_on", "affected_files", "acceptance_criteria", "execution_mode")
    return {
        "ok": not plan["errors"],
        "items": [
            {**{k: item[k] for k in fields},
             "missing": [key for key in ("affected_files", "acceptance_criteria") if not item[key]]}
            for item in plan["import_items"]
        ],
        "errors": plan["errors"],
    }


def create_feature_from_analysis(repo_root: Path, analysis_path: Path, *, light: bool = False) -> dict[str, Any]:
    blueprint = _prepare_import(repo_root, analysis_path, light=light)
    if blueprint["errors"]:
        raise SystemExit("\n".join(blueprint["errors"]))
    spec_root = ensure_safe_path(repo_root, repo_root / ".specs", ".specs")
    spec_root.mkdir(parents=True, exist_ok=True)
    analysis_slug = blueprint["analysis_slug"]
    folder_name = blueprint["feature_folder"]
    feature_dir = ensure_safe_path(spec_root, spec_root / folder_name, "feature directory")
    feature_dir.mkdir(parents=True, exist_ok=False)

    analysis_rel = relative_display(analysis_path, repo_root)
    feature_title = blueprint["title"]
    feature_summary = blueprint["feature_summary"]
    phases = blueprint["phases"]
    major_areas = blueprint["analysis_paths"]

    if light:
        raw_sections = parse_markdown_sections(analysis_path.read_text(encoding="utf-8"))
        explicit_objective = _extract_section_items(raw_sections, {"objective"})
        explicit_scope = _extract_section_items(raw_sections, {"scope"})
        explicit_approach = _extract_section_items(raw_sections, {"implementation approach", "approach"})
        light_objective = explicit_objective[0] if explicit_objective else feature_summary
        if explicit_scope:
            light_scope = explicit_scope
        elif phases:
            light_scope = []
            for phase in phases:
                phase_items = phase.get("items") or ([phase["summary"]] if phase.get("summary") else [])
                light_scope.extend(phase_items)
            light_scope = dedupe_preserve_order(light_scope)
        else:
            light_scope = [item for item in blueprint.get("root_items", []) if item] or [light_objective]

        item = blueprint["import_items"][0]
        if item["source_id"]:
            light_objective = f"{item['title']} — {item['objective']}"
            light_scope = [item["scope"]]
            if "out of scope" in item["fields"]:
                blueprint["constraints"].append(f"Out of scope: {item['fields']['out of scope']}")
        light_context = build_light_spec_context(
            title=feature_title,
            objective=light_objective,
            scope_items=light_scope,
            approach_items=explicit_approach,
            affected_areas=item["affected_files"],
            risks=blueprint.get("risks", []),
            validation_items=blueprint.get("validation_items", []),
            acceptance_items=item["acceptance_criteria"],
            constraints=blueprint.get("constraints", []),
            execution_items=["Execution Mode: sequential", "Depends On: none"],
        )
        spec_path = feature_dir / item["relative_path"]
        state_path = feature_dir / "state.json"
        write_text(spec_path, render_template("light-item.spec.md.tmpl", light_context))
        initial_light_state = {
            "version": 1,
            "mode": "light",
            "feature_id": f"feature:{folder_name}",
            "feature_folder": folder_name,
            "feature_title": feature_title,
            "analysis_slug": analysis_slug,
            "analysis_title": blueprint["title"],
            "analysis_source": analysis_rel,
            "created_at": now_iso(),
            "updated_at": now_iso(),
            "status": "todo",
            "notes": [],
            "affected_areas": major_areas,
            "affected_files": [item for item in major_areas if "/" in item],
            "phases": [],
            "specs": [],
            "validations": [],
            "completion": {
                "status": "incomplete",
                "completed_at": None,
                "path": None,
                "doc_path": None,
            },
        }
        write_json(state_path, initial_light_state)
        state = sync_feature(feature_dir, repo_root)
        scaffold_paths = (spec_path, state_path, feature_dir / "tracker.md")
        scaffold_bytes = sum(path.stat().st_size for path in scaffold_paths)
        if scaffold_bytes > _LIGHT_SCAFFOLD_MAX_BYTES:
            for path in scaffold_paths:
                path.unlink()
            feature_dir.rmdir()
            raise SystemExit(
                f"Light scaffold is {scaffold_bytes} bytes; limit is {_LIGHT_SCAFFOLD_MAX_BYTES} bytes. "
                "Shorten the analysis or omit --light."
            )
        sync_state(repo_root, pre_synced={feature_dir.name: state})
        return state

    (feature_dir / "validations").mkdir(exist_ok=True)
    source_scope = [phase["subject"] for phase in phases if phase.get("subject")]
    if not source_scope:
        source_scope = [item for item in blueprint.get("root_items", []) if item]

    overview_context = build_spec_context(
        title=f"{feature_title} — Feature Overview",
        objective=feature_summary,
        why=feature_summary,
        scope_items=source_scope,
        approach_items=[],
        affected_areas=major_areas,
        dependencies=infer_dependencies(feature_title, analysis_rel),
        risks=blueprint.get("risks", []),
        validation_items=blueprint.get("validation_items", []),
        acceptance_items=blueprint.get("acceptance_items", []),
        constraints=blueprint.get("constraints", []),
    )
    write_text(feature_dir / "00-feature-overview.spec.md", render_template("feature-overview.spec.md.tmpl", overview_context))

    for phase in phases:
        phase_slug = phase["slug"]
        phase_dir = feature_dir / phase["directory"]
        phase_dir.mkdir(exist_ok=True)
        phase_title = f"Phase {phase['phase_number']}: {phase['subject']}"
        phase_context = build_spec_context(
            title=phase_title,
            objective=phase["summary"],
            why=stated_reason(phase["summary"], phase["source_heading"], feature_summary),
            scope_items=phase["items"] or [phase["summary"]],
            approach_items=[],
            affected_areas=phase["affected_files"],
            dependencies=infer_dependencies(
                phase["subject"],
                analysis_rel,
                extra=[
                    f"Feature overview: `{relative_display(feature_dir / '00-feature-overview.spec.md', repo_root)}`",
                    f"Source section: `{phase['source_heading']}`",
                ],
            ),
            risks=[],
            validation_items=[],
            acceptance_items=[],
            constraints=[],
        )
        write_text(phase_dir / f"00-{phase_slug}.spec.md", render_template("phase-overview.spec.md.tmpl", phase_context))

    for phase in phases or [blueprint]:
        item_prefix = feature_title
        why = feature_summary
        extra = []
        if phase is not blueprint:
            item_prefix = f"Phase {phase['phase_number']}: {phase['subject']}"
            why = stated_reason(phase["summary"], phase["source_heading"], feature_summary)
            overview = feature_dir / phase["directory"] / f"00-{phase['slug']}.spec.md"
            extra.append(f"Phase overview: `{relative_display(overview, repo_root)}`")
        for item in phase["planned_items"]:
            source_metadata = []
            if item["source_id"]:
                source_metadata.append(f"Source item: {item['source_id']}")
                for key in ("closes", "model", "effort"):
                    if key in item["fields"]:
                        source_metadata.append(f"{key.title()}: {item['fields'][key]}")
            item_context = build_spec_context(
                title=f"{item_prefix} — {item['title']}",
                objective=item["objective"],
                why=feature_summary if item["source_id"] else why,
                scope_items=[item["scope"]],
                approach_items=[],
                affected_areas=item["affected_files"],
                dependencies=infer_dependencies(item["objective"], analysis_rel, extra=extra + source_metadata),
                execution_items=[
                    f"Execution Mode: {item['execution_mode']}",
                    "Depends On: " + (", ".join(item["depends_on"]) or "none"),
                ],
                risks=[],
                validation_items=[],
                acceptance_items=item["acceptance_criteria"],
                constraints=[f"Out of scope: {item['fields']['out of scope']}"] if "out of scope" in item["fields"] else [],
            )
            write_text(feature_dir / item["relative_path"], render_template("phase-item.spec.md.tmpl", item_context))

    initial_state = {
        "version": 1,
        "feature_id": f"feature:{folder_name}",
        "feature_folder": folder_name,
        "feature_title": feature_title,
        "analysis_slug": analysis_slug,
        "analysis_title": blueprint["title"],
        "analysis_source": analysis_rel,
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "status": "todo",
        "notes": [],
        "affected_areas": major_areas,
        "affected_files": [item for item in major_areas if "/" in item],
        "phases": [],
        "specs": [],
        "validations": [],
        "completion": {
            "status": "incomplete",
            "completed_at": None,
            "path": None,
            "doc_path": None,
        },
    }
    write_json(feature_dir / "state.json", initial_state)
    state = sync_feature(feature_dir, repo_root)
    sync_state(repo_root, pre_synced={feature_dir.name: state})
    return state


def append_note(existing_notes: list[dict[str, str]], note: str) -> list[dict[str, str]]:
    clean_note = note.strip()
    if not clean_note:
        return existing_notes
    if existing_notes and existing_notes[-1]["text"] == clean_note:
        return existing_notes
    return existing_notes + [{"timestamp": now_iso(), "text": clean_note}]


def open_feature(repo_root: Path, target_id: str) -> tuple[Path, dict[str, Any]]:
    parts = target_id.split(":")
    if (
        len(parts) >= 2
        and parts[0] in {"feature", "phase", "spec"}
        and parts[1]
        and parts[1] not in {".", ".."}
        and "/" not in parts[1]
        and "\\" not in parts[1]
    ):
        spec_root = repo_root / ".specs"
        if not spec_root.is_symlink() and spec_root.exists():
            candidate = spec_root / parts[1]
            if candidate.is_symlink():
                raise SystemExit(f"Feature directory is a symbolic link: {candidate}")
            if candidate.exists() and candidate.is_dir():
                safe_dir = ensure_safe_path(spec_root, candidate, "feature directory")
                state = sync_feature(safe_dir, repo_root)
                return safe_dir, state
    index = sync_state(repo_root)
    feature_dir = find_feature_dir_for_target(target_id, index, repo_root)
    state = load_json(ensure_safe_path(feature_dir, feature_dir / "state.json", "state file"), {})
    return feature_dir, state


def save_feature(repo_root: Path, feature_dir: Path, state: dict[str, Any]) -> dict[str, Any]:
    state["updated_at"] = now_iso()
    state_path = ensure_safe_path(feature_dir, feature_dir / "state.json", "state file")
    write_json(state_path, state)
    synced = sync_feature(feature_dir, repo_root)
    sync_state(repo_root, pre_synced={feature_dir.name: synced})
    return synced


def resolve_target(state: dict[str, Any], target_id: str) -> tuple[str, dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    kind, record = find_target_record(state, target_id)
    primary, context = collect_scope_specs(state, target_id)
    return kind, record, primary, context


def target_title(kind: str, record: dict[str, Any], state: dict[str, Any]) -> str:
    if kind == "feature":
        return state["feature_title"]
    return record.get("title", state["feature_title"])


def target_slug(kind: str, record: dict[str, Any], state: dict[str, Any]) -> str:
    if kind == "feature":
        return state["feature_folder"]
    return record["relative_path"]


def render_completion_document(title: str, fields: dict[str, str]) -> str:
    lines = [f"# {title}", ""]
    for heading, key in COMPLETION_SECTIONS:
        lines.append(f"## {heading}")
        lines.append(fields[key].rstrip())
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def command_track(
    repo_root: Path,
    target_id: str,
    status: str,
    note: str | None,
    verified_by: list[str] | None = None,
) -> dict[str, Any]:
    if status not in STATUS_VALUES:
        raise SystemExit(f"Invalid status '{status}'. Expected one of: {', '.join(STATUS_VALUES)}")
    with _io_lock.locked_specs(repo_root):
        feature_dir, state = open_feature(repo_root, target_id)
        _kind, record, _primary, _context = resolve_target(state, target_id)
        if status != "done" and record["status"] == "done":
            state["epoch"] = state.get("epoch", 0) + 1
            reopened = state.setdefault("reopened", {})
            for spec in _primary:
                reopened[spec["id"]] = state["epoch"]
            state["completion"] = {"status": "incomplete"}
            state["status"] = "in-progress"
        if _kind == "feature" and status == "done" and state["completion"]["status"] != "complete":
            raise SystemExit("Use complete to finish a feature after the pre-PR gate.")
        record["status"] = status
        record["notes"] = append_note(record.get("notes", []), note or "")
        if verified_by:
            existing_vb = list(record.get("verified_by", []))
            for cmd in verified_by:
                cleaned = cmd.strip()
                if cleaned and cleaned not in existing_vb:
                    existing_vb.append(cleaned)
            record["verified_by"] = existing_vb
        return save_feature(repo_root, feature_dir, state)


def is_work_item(spec: dict[str, Any]) -> bool:
    match = re.match(r"^(\d+)-", Path(spec["relative_path"]).name)
    return match is not None and int(match.group(1)) > 0


def work_items(state: dict[str, Any]) -> list[dict[str, Any]]:
    return [spec for spec in state["specs"] if is_work_item(spec)]


def phase_work_items(phase: dict[str, Any], specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    phase_id = phase["id"]
    return [spec for spec in specs if spec.get("phase_id") == phase_id and is_work_item(spec)]


def phase_is_effectively_done(phase: dict[str, Any], specs: list[dict[str, Any]]) -> bool:
    items = phase_work_items(phase, specs)
    if items:
        return all(item.get("status") == "done" for item in items)
    return phase.get("status") == "done"


def pending_completion_items(state: dict[str, Any]) -> list[str]:
    items = [f"{spec['id']} is `{spec['status']}`" for spec in work_items(state) if spec["status"] != "done"]
    for phase in state.get("phases", []):
        if not phase_work_items(phase, state.get("specs", [])) and not phase_is_effectively_done(
            phase, state.get("specs", [])
        ):
            items.append(f"{phase['id']} is `{phase['status']}`")
    return items


def _require_gate(root: Path, folder: Path, state: dict, stage: str, signers: Path | None,
                  *, published: str | None = None, live_ci: bool = False) -> None:
    from .gates import evaluate_gate

    decision = evaluate_gate(root, folder, state, stage, signers, published=published, live_ci=live_ci)
    if not decision["passed"]:
        raise SystemExit(f"Cannot proceed. {stage} blockers:\n- " + "\n- ".join(decision["blockers"]))


def command_complete(repo_root: Path, feature_id: str, *, trusted_signers: Path | None = None) -> dict[str, Any]:
    with _io_lock.locked_specs(repo_root):
        feature_dir, state = open_feature(repo_root, feature_id)
        kind, _record, _primary, _context = resolve_target(state, feature_id)
        if kind != "feature":
            raise SystemExit(f"Target {feature_id} is not a feature ID.")
        _require_gate(repo_root, feature_dir, state, "pre-pr", trusted_signers)
        current_head = git_head_sha(repo_root)
        if (
            state["completion"]["status"] == "complete"
            and current_head
            and state["completion"].get("head_sha") == current_head
        ):
            if trusted_signers and not state["completion"].get("signed"):
                state["completion"]["signed"] = True
                save_feature(repo_root, feature_dir, state)
            return {"completed_path": state["completion"]["path"]}
        state["status"] = "done"
        for phase in state["phases"]:
            phase["status"] = "done"
        for spec in state["specs"]:
            spec["status"] = "done"

        why_items = []
        overview_path = ensure_safe_path(feature_dir, feature_dir / "00-feature-overview.spec.md", "overview spec")
        if overview_path.exists():
            overview = parse_spec_sections(overview_path)
            why_text = overview["sections"].get("why", "").strip()
            if why_text:
                why_items.append(clean_inline_markdown(why_text))
        if not why_items and state.get("specs"):
            first_spec_path = ensure_safe_path(feature_dir, repo_root / state["specs"][0]["path"], "spec file")
            if first_spec_path.exists():
                first_parsed = parse_spec_sections(first_spec_path)
                obj_text = first_parsed["sections"].get("objective", "").strip()
                if obj_text:
                    why_items.append(clean_inline_markdown(obj_text))
        if not why_items and state.get("analysis_title"):
            why_items.append(f"This feature was created from the analysis `{state['analysis_title']}`.")

        # Tracker notes, reviewer messages and validation paths stay in the feature directory.
        items = work_items(state)
        problem_items = [spec["title"] for spec in items]
        affected_items = dedupe_preserve_order([area for item in items for area in item["affected_files"]])
        note_items = [f"Verified {len(items)} work item(s)."]

        completed_fields = {
            "why": markdown_bullets(why_items),
            "problems_solved": markdown_bullets(problem_items),
            "files_affected": markdown_bullets(affected_items),
            "additional_notes": markdown_bullets(note_items),
            "completion_date": f"- {today_string()}",
        }
        completed_path = ensure_safe_path(feature_dir, feature_dir / ".completed.md", "completion file")
        write_text(completed_path, render_completion_document(state["feature_title"], completed_fields))

        state["completion"] = {
            "status": "complete",
            "completed_at": now_iso(),
            "path": relative_display(completed_path, repo_root),
            "head_sha": current_head,
            "spec_hash": compute_spec_hash(repo_root, feature_dir, state["specs"]),
            "digest": hashlib.sha256(completed_path.read_bytes()).hexdigest(),
            "signed": trusted_signers is not None,
        }
        save_feature(repo_root, feature_dir, state)
        return {"completed_path": relative_display(completed_path, repo_root)}


def next_doc_path(docs_root: Path, analysis_slug: str) -> Path:
    docs_root.mkdir(parents=True, exist_ok=True)
    numbered = []
    for path in sorted(docs_root.glob("*.md")):
        match = re.match(r"^(\d+)-(.+)\.md$", path.name)
        if match:
            numbered.append((int(match.group(1)), len(match.group(1))))
    if numbered:
        next_number = max(number for number, _ in numbered) + 1
        width = max(3, max(width for _, width in numbered))
    else:
        next_number = 1
        width = 3
    return docs_root / f"{next_number:0{width}d}-{analysis_slug}.md"


def command_publish(
    repo_root: Path, feature_id: str, docs_dir: Path | None = None, *,
    preview: bool = False, trusted_signers: Path | None = None, live_ci: bool = False,
) -> dict[str, Any]:
    with _io_lock.locked_specs(repo_root):
        feature_dir, state = open_feature(repo_root, feature_id)
        kind, _record, _primary, _context = resolve_target(state, feature_id)
        if kind != "feature":
            raise SystemExit(f"Target {feature_id} is not a feature ID.")
        completed_path = ensure_safe_path(feature_dir, feature_dir / ".completed.md", "completion file")
        completion = state["completion"]
        if completion["status"] != "complete" or not completed_path.is_file():
            raise SystemExit("No current completion. Run complete first.")
        if completion.get("signed") and not trusted_signers:
            raise SystemExit("Supply --trusted-signers for this signed completion.")
        completed_text = completed_path.read_text(encoding="utf-8")
        if preview:
            return {"content": completed_text}
        current_head = git_head_sha(repo_root)
        if not current_head or completion.get("head_sha") != current_head:
            raise SystemExit("Candidate Git revision changed since completion. Run complete again.")
        if docs_dir is None:
            docs_root = ensure_safe_path(repo_root, repo_root / "docs" / "completed", "docs directory")
        elif not docs_dir.is_absolute():
            docs_root = ensure_safe_path(repo_root, repo_root / docs_dir, "docs directory")
        else:
            if docs_dir.is_symlink():
                raise SystemExit(f"docs directory is a symbolic link: {docs_dir}")
            docs_root = docs_dir.resolve()
        if completion.get("doc_path"):
            existing = ensure_safe_path(docs_root, repo_root / completion["doc_path"], "published doc")
            if existing.is_file() and hashlib.sha256(existing.read_bytes()).hexdigest() == completion["digest"]:
                _require_gate(repo_root, feature_dir, state, "done", trusted_signers, published=completion["doc_path"], live_ci=live_ci)
                return {"doc_path": completion["doc_path"]}
            raise SystemExit("The previously published file changed or disappeared. Check it before retrying.")
        _require_gate(repo_root, feature_dir, state, "done", trusted_signers, live_ci=live_ci)
        doc_path = ensure_safe_path(docs_root, next_doc_path(docs_root, state["analysis_slug"]), "published doc")
        write_text(doc_path, completed_text)
        completion["doc_path"] = relative_display(doc_path, repo_root)
        save_feature(repo_root, feature_dir, state)
        return {"doc_path": relative_display(doc_path, repo_root)}


def resolve_init_analysis_arg(positional: str | None, flag_value: str | None) -> str | None:
    if positional and flag_value:
        if Path(positional).expanduser() != Path(flag_value).expanduser():
            raise SystemExit(
                f"Conflicting analysis paths provided: positional '{positional}' vs --analysis '{flag_value}'."
            )
        return positional
    return flag_value or positional


def _analysis_path(repo_root: Path, analysis_path_arg: str | None) -> Path:
    if not analysis_path_arg:
        raise SystemExit("Analysis path is required. Pass a file path to initialize specs.")
    analysis_path = Path(analysis_path_arg).expanduser()
    if not analysis_path.is_absolute():
        analysis_path = (repo_root / analysis_path).resolve()
    if not analysis_path.is_file():
        raise SystemExit(f"Analysis file not found: {analysis_path}")
    return analysis_path


def command_init(repo_root: Path, analysis_path_arg: str | None, *, light: bool = False) -> dict[str, Any]:
    analysis_path = _analysis_path(repo_root, analysis_path_arg)
    with _io_lock.locked_specs(repo_root):
        return create_feature_from_analysis(repo_root, analysis_path, light=light)
