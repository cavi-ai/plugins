"""Pure dependency resolution, blocker propagation, and work-item helpers."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any


class _DependencyPlanError(SystemExit):
    """A dependency error scoped to one plan."""


def is_work_item(spec: dict[str, Any]) -> bool:
    match = re.match(r"^(\d+)-", Path(spec["relative_path"]).name)
    return match is not None and int(match.group(1)) > 0


def phase_work_items(phase: dict[str, Any], specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    phase_id = phase["id"]
    return [spec for spec in specs if spec.get("phase_id") == phase_id and is_work_item(spec)]


def phase_is_effectively_done(phase: dict[str, Any], specs: list[dict[str, Any]]) -> bool:
    items = phase_work_items(phase, specs)
    if items:
        return all(item.get("status") == "done" for item in items)
    return phase.get("status") == "done"


def blocked_reasons(
    state: dict[str, Any],
    pending: list[dict[str, Any]],
    dependencies: dict[str, set[str]],
    phase_order: dict[str, int],
    cross_phase: bool,
) -> dict[str, str]:
    blocked: dict[str, str] = {}
    blocked_phases = {p["id"] for p in state["phases"] if p["status"] == "blocked"}
    for spec in pending:
        if state.get("status") == "blocked":
            blocked[spec["id"]] = "Feature blocked"
        elif spec.get("phase_id") in blocked_phases:
            blocked[spec["id"]] = "Phase blocked"
        elif spec["status"] == "blocked":
            blocked[spec["id"]] = "Item blocked"

    # Keep unsatisfied dependencies in the graph until all descendants and
    # later phases have inherited the blocker. Filtering first loses edges.
    while blocked:
        previous = len(blocked)
        first_phase = min(
            phase_order.get(spec.get("phase_id"), -1) for spec in pending if spec["id"] in blocked
        )
        for spec in pending:
            sid = spec["id"]
            if sid in blocked:
                continue
            waiting = dependencies[sid].intersection(blocked)
            if waiting:
                blocked[sid] = f"Waiting for {min(waiting)}"
            elif not cross_phase and phase_order.get(spec.get("phase_id"), -1) > first_phase:
                blocked[sid] = "Earlier phase blocked"
        if previous == len(blocked):
            break
    return blocked


def resolve_execution_dependencies(
    state: dict[str, Any],
    pending_specs: list[dict[str, Any]],
) -> dict[str, set[str]]:
    """Resolve explicit edges and reject unsafe plans without walking the project."""
    pending_by_id = {spec["id"]: spec for spec in pending_specs}
    pending_by_phase: dict[str | None, list[str]] = {}
    for spec in pending_specs:
        pending_by_phase.setdefault(spec.get("phase_id"), []).append(spec["id"])

    known_specs = {spec["id"]: spec for spec in state.get("specs", [])}
    known_phases = {phase["id"]: phase for phase in state.get("phases", [])}
    explicit_deps: dict[str, set[str]] = {spec["id"]: set() for spec in pending_specs}
    for spec in pending_specs:
        for dep in spec.get("depends_on", []):
            if dep == spec["id"]:
                raise _DependencyPlanError(f"Self-dependency cycle detected: spec '{spec['id']}' depends on itself.")
            if spec.get("phase_id") and dep == spec["phase_id"]:
                raise _DependencyPlanError(
                    f"Self-dependency cycle detected: spec '{spec['id']}' depends on its own containing phase '{dep}'."
                )
            if dep in pending_by_id:
                explicit_deps[spec["id"]].add(dep)
            elif dep in pending_by_phase:
                for dep_spec_id in pending_by_phase[dep]:
                    if dep_spec_id != spec["id"]:
                        explicit_deps[spec["id"]].add(dep_spec_id)
            elif dep in known_specs:
                if known_specs[dep].get("status") != "done":
                    raise _DependencyPlanError(
                        f"Spec '{spec['id']}' depends on unfinished out-of-scope spec '{dep}' "
                        f"(status: {known_specs[dep].get('status')})."
                    )
            elif dep in known_phases:
                phase_record = known_phases[dep]
                if not phase_is_effectively_done(phase_record, state.get("specs", [])):
                    raise _DependencyPlanError(
                        f"Spec '{spec['id']}' depends on unfinished out-of-scope phase '{dep}' "
                        f"(status: {phase_record.get('status')})."
                    )
            else:
                raise _DependencyPlanError(f"Spec '{spec['id']}' has unknown Depends On target '{dep}'.")

    visit_state: dict[str, int] = {}

    def _check_cycle(node: str, trail: list[str]) -> None:
        visit_state[node] = 1
        for dep in sorted(explicit_deps.get(node, set())):
            if visit_state.get(dep) == 1:
                cycle_start = trail.index(dep) if dep in trail else 0
                cycle_path = " -> ".join(trail[cycle_start:] + [dep])
                raise _DependencyPlanError(f"Dependency cycle detected among specs: {cycle_path}")
            if visit_state.get(dep, 0) == 0:
                _check_cycle(dep, trail + [dep])
        visit_state[node] = 2

    for spec_id in list(pending_by_id):
        if visit_state.get(spec_id, 0) == 0:
            _check_cycle(spec_id, [spec_id])

    return explicit_deps
