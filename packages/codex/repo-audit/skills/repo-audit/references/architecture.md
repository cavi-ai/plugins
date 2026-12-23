# Architecture: deepening opportunities

Identifies ranked refactors turning shallow modules into deep ones, ready for agent implementation. Output: `architecture` in `audit.json`.

## Vocabulary
Use these terms verbatim in the report and task contracts. Never substitute component/service/unit/layer/wrapper (for `module`), API/signature (for `interface`), or boundary (for `seam`).

| Term | Meaning |
| --- | --- |
| `module` | anything with an interface and implementation (function, class, package, cross-tier slice) |
| `interface` | all a caller must know: types, invariants, ordering, errors, config, performance |
| `implementation` | code inside the module |
| `depth` | behaviour exercised per unit of interface learned |
| `deep` / `shallow` | rich behaviour behind a small interface / interface nearly as large as implementation |
| `seam` | where the interface lives; behaviour changes there without editing callers |
| `adapter` | concrete implementation filling a seam (Postgres store, in-memory fake, HTTP client) |
| `leverage` | caller gain from depth: more capability per unit of interface |
| `locality` | maintainer gain: change, bugs, and verification in one place |

Principles:
- **Deletion test:** If deleting a module makes complexity vanish, it was pass-through; if complexity spreads across N callers, it earns its keep.
- **Interface is the test surface:** Tests reaching past the interface signal wrong module shape.
- **Two adapters make a real seam:** Never propose a port with one adapter.
- **Replace, don't layer:** Move tests to the deepened interface; delete tests of absorbed shallow modules.

## Where to look & signals
1. Hot spots: `git log --since=6.months --name-only --format= | sort | uniq -c | sort -rn | head -30` (weight hot + large).
2. Graph: `communities --sort cohesion` (low first), `large-functions`, `query callers_of` on hot nodes, `flows` on core journeys.
3. Core journeys first; edges second.
4. Domain terms & ADRs (`GLOSSARY.md`, `CONTEXT.md`, `docs/adr/`): name candidates in domain terms; note if reopening an ADR is justified.

Signals: one concept split across many tiny modules; shallow pass-throughs; pure functions extracted for tests while bugs sit in callers; seam leaks (cross-community edges into non-exported nodes); god modules (high fan-in/fan-out); hard-to-test interfaces.

## Dependency categories
| Category | Dependencies | Test across the seam |
| --- | --- | --- |
| `in-process` | pure logic, in-memory state | test new interface directly |
| `local-substitutable` | local stand-in (PGlite, test DB, memfs) | run stand-in in suite |
| `ports-and-adapters` | own network services | port at seam; in-memory adapter in tests, network in prod |
| `mock` | third-party services | injected port, mock adapter in tests |

## Candidate record
```json
{
  "id": "AR-001",
  "title": "Deepen the Inventory module",
  "strength": "Strong | Worth exploring | Speculative",
  "category": "local-substitutable",
  "files": ["src/tools/list.ts", "src/tools/inventory.ts", "src/store/index.ts"],
  "problem": "One sentence in glossary terms.",
  "solution": "One sentence on what changes.",
  "before": ["list tool -> store.raw()", "count tool -> store.query() + own totals"],
  "after": ["Inventory module: list(cursor), count()", "store is its internal adapter"],
  "wins": ["locality: paging and totals in one module", "leverage: one interface, 3 tools"],
  "evidence": [{"file": "src/tools/list.ts", "line": 17, "note": "SQL in tool"}],
  "issues": ["RA-004"],
  "adr": null,
  "task": { "see": "issues.md, task contract" }
}
```
- 2-6 candidates; pick `architecture.top` + one-sentence `architecture.why`.
- `before`/`after`: 2-5 module-level lines each. `wins`: <=4 bullets, <=6 words each, glossary terms only (never "cleaner"/"easier to maintain").
- `strength: "Strong"` only when deletion test and evidence both agree. Leave detailed interface design to the implementing agent's plan.
- Each candidate carries a refactor `task` contract (no behaviour change; `failing_test` pins current behaviour at the new interface; acceptance includes touched package's unchanged suite). Feeds roadmap's Structure phase; score moves via the `arch`/`debt` issues closed.
