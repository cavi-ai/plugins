# Functional gaps and recommended features

Output: `product` in `audit.json`. Neither list moves the code score; every item carries a `task` contract.

## Functional gaps (`product.gaps`)
Promised or core-journey-required capabilities missing from code. Check in order:
1. Promises: README, docs, PRD/spec, tool/command descriptions, public API, UI copy, TODO/FIXME on core journeys.
2. Journey dead ends: unreachable exits, write-only stored fields, unrecoverable errors, no-op settings.
3. Missing counterparts: create without delete, write without export, unpopulated data-model modes/tiers.

Record promise source, actual `file:line`, and who is blocked. Link partial-delivery `gap` issues in `issues` instead of duplicating.
```json
{
  "id": "GP-001",
  "title": "Export promises CSV and JSON; only CSV exists",
  "promise": {"source": "README.md:41", "text": "Export widgets as CSV or JSON"},
  "actual": {"file": "src/tools/export.ts", "line": 20, "note": "format allowlist holds csv only"},
  "who": "Agents feeding exports into JSON pipelines",
  "issues": [],
  "task": { "see": "issues.md, task contract" }
}
```

## Recommended features (`product.features`)
3-8 high-value features grounded in existing working code. Each names: `builds_on` (working strength/journey), `user`, `job`, `measure`, `horizon` (`Now` = small on working journey; `Next` = blocked by `depends_on`; `Later` = product bet), `size` (`S|M|L`), `basis` (`"project"` without `--research`, or `"research"` with `sources`), and `task`.
```json
{
  "id": "FT-001",
  "title": "Low-stock alert tool",
  "user": "Inventory agent",
  "job": "Find widgets below reorder threshold in one call",
  "builds_on": "src/tools/inventory.ts (count journey)",
  "measure": "Calls/day; list_widgets calls replaced",
  "horizon": "Now",
  "size": "S",
  "basis": "project",
  "depends_on": [],
  "task": { "see": "issues.md, task contract" }
}
```

Rules: no duplicates of gaps; respect repo principles/constraints (spec, `AGENTS.md`, `CLAUDE.md`); no speculative platform rewrites/multi-tenancy unless promised. Gaps feed Delivery phase; `Now`/`Next` feed Features phase after Structure; `Later` stays in report only unless requested.
