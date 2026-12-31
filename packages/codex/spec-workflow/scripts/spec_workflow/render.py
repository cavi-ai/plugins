"""Markdown, ASCII diagram, and compact JSON output formatters."""

from __future__ import annotations

import json
from typing import Any

from .state import render_completion_document, render_tracker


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
    return item


def _planning_metadata(plan: dict[str, Any]) -> dict[str, Any]:
    metadata = {key: plan[key] for key in ("graph_status", "blocked") if plan.get(key)}
    metadata["ready"] = bool(plan.get("ready"))
    return metadata


def compact_lanes_payload(plan: dict[str, Any]) -> dict[str, Any]:
    return {
        "target": plan.get("target_id"),
        **_planning_metadata(plan),
        "waves": [
            {
                "wave": wave["wave"],
                "lanes": [compact_lane_payload(lane) for lane in wave.get("lanes", [])],
            }
            for wave in plan.get("waves", [])
        ],
    }


def _dispatch_lane_payload(lane: dict[str, Any]) -> dict[str, Any]:
    item = compact_lane_payload(lane)
    item["recommended_test_scope"] = list(lane.get("recommended_test_scope", []))
    if lane.get("handoff_path"):
        item["handoff_path"] = lane["handoff_path"]
    return item


def format_lanes_dispatch(plan: dict[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {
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
        return {"target": None, **_planning_metadata(result)}
    lanes = [_dispatch_lane_payload(lane) for lane in result.get("parallel_lanes", [])]
    payload: dict[str, Any] = {
        "target": result["target"],
        **_planning_metadata(result),
        "wave": result["wave"],
        "lanes": lanes,
    }
    if not lanes:
        payload["status"] = result["status"]
        payload["path"] = result["path"]
    return payload


def compact_list_payload(index: dict[str, Any], level: str) -> Any:
    def _compact_entries(items: list[dict[str, Any]], *, path_key: str = "path") -> list[dict[str, Any]]:
        return [
            {
                "id": item["id"],
                "status": item["status"],
                "path": item.get(path_key, item.get("path", "")),
            }
            for item in items
        ]

    if level == "all":
        return {
            "features": _compact_entries(index["features"], path_key="feature_path"),
            "phases": _compact_entries(index["phases"]),
            "specs": _compact_entries(index["specs"]),
        }
    if level == "feature":
        return _compact_entries(index["features"], path_key="feature_path")
    if level == "phase":
        return _compact_entries(index["phases"])
    return _compact_entries(index["specs"])


def compact_validate_payload(result: dict[str, Any]) -> dict[str, Any]:
    scores = result.get("scores", {})
    min_score = min(scores.values()) if scores else 0
    low_count = sum(1 for score in scores.values() if score < 7)
    payload: dict[str, Any] = {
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
