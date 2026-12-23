# code-review-graph

Use the graph first to answer structural questions (callers, blast radius, tests, entry points, communities) before opening files.

## Turn-1 MCP requirement
When `code-review-graph` MCP is connected, Turn 1 MUST query the graph FIRST before any `read`, `grep`, or `glob`, batching independent queries with `Promise.all`:
- `get_minimal_context_tool` — repo stats, risk score, communities, affected flows.
- `get_architecture_overview_tool` — module boundaries, cross-community coupling.
- `semantic_search_nodes_tool` — locate symbols/files with `line_start`/`line_end`.
- `query_graph_tool` — `callers_of`, `callees_of`, `references_to`, `importers_of`, `tests_for`, `children_of`.
- `get_impact_radius_tool`, `get_review_context_tool` — blast radius & diff review.

If MCP is absent, fall back to `code-review-graph` CLI; if uninstalled, record "graph unavailable" in `method` and use direct bounded reading (never install without asking).

## Detect & freshness
```sh
command -v code-review-graph && code-review-graph --version
code-review-graph status --json --repo <repo>
```
| State | Action |
| --- | --- |
| No `.code-review-graph/` or `nodes == 0` | `code-review-graph build --repo <repo>` |
| `built_at_commit != current_sha`, same branch, ancestor | `code-review-graph update --base <built_at_commit> --repo <repo>` |
| Other branch, non-ancestor, or update fails | `code-review-graph build --repo <repo>` |
| Uncommitted source changes | `code-review-graph update --repo <repo>` after above |
| `built_at_commit == current_sha` & clean tree | use as is |

Confirm `built_at_commit == HEAD` via `status --json`; record node/edge/file counts. Exclude `.code-review-graph/` in `.git/info/exclude` (not `.gitignore` unless user asks). Never pass cloud `--embedding-provider`; local embeddings only if preconfigured.

## Audit queries (prefer MCP equivalents)
| Question | CLI fallback |
| --- | --- |
| System shape | `architecture --detail-level standard` |
| Cohesion / clusters | `communities --sort cohesion` |
| Critical paths | `flows --sort criticality --limit 20`, `flow <id>` |
| Oversized units | `large-functions --min-lines 80 --limit 50` |
| Unreferenced code | `dead-code --json` (verify dynamic dispatch/exports) |
| Fan-in / tests | `query callers_of <sym>`, `query tests_for <sym>` |
| Blast radius / concept | `impact --files <paths> --depth 2`, `search "<term>" --kind Function` |
| Churn risk | `detect-changes --base <ref> --churn --brief` |

## Bounded reads & subagent instruction
Use graph `line_start`/`line_end` for bounded `read({ path, offset, limit })` (never whole-file reads when ranges are known) and batch independent calls with `Promise.all`. Update graph once at run start, never per task/agent. Paste into every subagent prompt:

> This repo is graph-backed. On Turn 1, query code-review-graph MCP tools (`get_minimal_context_tool`, `get_architecture_overview_tool`, `semantic_search_nodes_tool`, `query_graph_tool` callers_of/callees_of/tests_for, `get_impact_radius_tool`, `get_review_context_tool`) FIRST before any Grep, Glob, or Read (CLI fallback: `code-review-graph search|query|impact`). Read only graph-identified files and `line_start`/`line_end` ranges via bounded `read({ path, offset, limit })`, and batch independent graph queries and bounded reads with `Promise.all`.
