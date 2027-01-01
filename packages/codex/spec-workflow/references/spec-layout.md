# Spec layout

## Repo-local roots

- Working specs live under `.specs/<analysis-slug>-<YYYY-MM-DD>[-NN]/`
- Completion notes publish into `docs/completed/` unless `--docs-dir` names another directory
- Implementation handoffs live under the feature `handoffs/` directory unless `--out` names another directory

## Feature folder

Each feature folder contains:

- `00-feature-overview.spec.md`
- `state.json`
- `tracker.md`
- `phase-01-<subject>/`, `phase-02-<subject>/`, ... when phases exist
- `validations/` for dated validation reports
- `handoffs/` after `implement`
- `.completed.md` once the feature is complete

With `init --light` (for small 1-3 file fixes), the CLI creates a flat single-item light feature folder (`<= 4` files, `<= 4 KB`) with one item spec, `state.json`, and `tracker.md` instead of an overview and phase subdirectories.

## Spec naming

- Feature overview: `00-feature-overview.spec.md`
- Phase overview: `00-<phase-subject>.spec.md`
- Phase item specs: `01-<subject>.spec.md`, `02-<subject>.spec.md`, ...

## Preview and import

Run `preview plan.md` with the same options as `init`. Check proposed IDs, paths, acceptance, dependencies and missing fields before writing. Folder suffixes can change if another feature is created before init.

Use a separate `### PR-1.1: Title` heading for each structured item in a phase. Give it plain lines for `Scope:`, `Acceptance:`, `Depends on:` and `Summary:`. Separate dependencies with commas. A one-line `- **PR-1.2: Title**: Scope: src/change.py; Depends on: PR-1.1` is also supported.

## Generation and spec sections

- Derive phases in priority order: explicit `Phase 1/2/3...` headings first, else `P0/P1/P2` sections, else main analysis themes.
- Place each source item in `## Objective` and `## Scope`. Leave `## Constraints`, `## Implementation Approach`, `## Risks / Conflicts`, `## Validation Checklist`, and `## Acceptance Criteria` empty unless stated in the source analysis.
- Keep the fixed spec sections: `## Objective`, `## Why`, `## Scope`, `## Constraints`, `## Implementation Approach`, `## Affected Areas`, `## Dependencies`, `## Execution`, `## Risks / Conflicts`, `## Validation Checklist`, and `## Acceptance Criteria`.

## `## Execution` section

Unknown modes, conflicting declarations and ambiguous dependency paths require correction. Phase item specs support an optional `## Execution` section between `## Dependencies` and `## Risks / Conflicts`:

- `Execution Mode: auto | parallel | sequential` (default: `auto` when omitted)
- `Depends On: none | <spec-or-phase-ids-or-paths>` (default: `none` / `[]` when omitted)

Specs that omit `## Execution` remain backward-compatible and resolve to `execution_mode: "auto"` and `depends_on: []`.

## Graph-aware wave planning (`lanes` and `next`)

`spec_cli.py lanes [--target <feature|phase>] [--format dispatch|diagram|json|markdown] [--compact] [--max-context N] [--write-handoffs] [--no-graph] [--strict-graph] [--cross-phase]` partitions pending work-item specs into deterministic execution waves:

- **Read-only graph adapter**: When `.code-review-graph/graph.db` is present (and `--no-graph` is not passed), `spec_cli.py` validates the path against symlinks and opens it strictly read-only (`file:...?mode=ro`). It reads `metadata` (`repo_root`, `git_head_sha`) to normalize paths and flag stale graphs against `git rev-parse HEAD`, and inspects `IMPORTS_FROM`, bound `CALLS`, `INHERITS`, and `TESTED_BY` edges to derive:
  - Cross-spec coupling (`graph_coupled_with`)
  - 1-hop non-test neighbor files (`read_only_context`, capped by `--max-context N`, default `8`)
  - Test targets (`covering_tests`, falling back to `tests/test_<stem>.py` heuristics when `graph.db` is absent or `--no-graph` is set)
- **Wave partitioning rules**:
  - Enforces phase barriers unless `--cross-phase` is specified (pass `--cross-phase` when phases are thematic buckets rather than strict serial stages).
  - Respects explicit `Depends On` edges and detects dependency cycles.
  - Places `sequential` specs or specs with an empty `write_scope` in solo waves.
  - Enforces strict `write_scope` disjointness across parallel lanes (exact path, parent-directory, and glob overlap).
  - In `auto` mode, serializes cyclic imports and test-vs-subject coupling; under `--strict-graph`, serializes all cross-spec graph edges.
- **Eligibility**. Check `ready` before acting on `lanes` or `next`. Later waves are forecasts. `blocked` lists withheld tasks. Inspect `graph_status` for `disabled`, `unavailable`, `unverified`, `stale` or `fresh`. Strict mode requires fresh data.
- **Dispatch**. Each wave includes `parallel` and `lanes`. Each lane provides `id`, `path`, `status`, `write_scope`, `recommended_test_scope`, `read_only_context`, `depends_on` and `verify_commands`. Run `preflight_commands` separately and resolve `unresolved_tests` with the project runner. Full JSON uses `spec_id` and `verification_commands`.
- **Containment**. Limit writes to assigned paths and tests. Confirm the runner exercises the actual behavior. Recompute the plan after completing a wave. Follow the user's permissions for dispatch.

## CLI commands and flags

- `init "<analysis-path>" [--light]` (or `--analysis "<analysis-path>"`) scaffolds the feature folder, specs, `state.json`, and `tracker.md` (`--light` creates a flat single-item folder `<= 4` files / `<= 4 KB` for small 1-3 file fixes).
- `list [--level all|feature|phase|spec] [--format markdown|json] [--compact]` lists real IDs. Compact JSON includes schema version `v` and the selected collections (`features`, `phases`, `specs`). Each entry contains `id`, `status`, and `path`.
- `validate --target "<id>" [--compact]` writes a dated rubric report under `validations/` (`--compact` emits minified `{ok, min, recs, report[, low]}`).
- `implement --target "<id>" [--category FRONTEND|BACKEND|DEVOPS|K8S|SCRIPTS|CICD|QA|GENERAL] [--out "<dir>"]` writes a single reference-only handoff.
- `sync-state` rescans `.specs/` after manual edits (other commands auto-sync before acting).

## State, tracking, and quality gates

- Spec files are the source for structure, titles, affected areas, `## Execution` metadata, and validation links.
- `state.json` preserves status, notes, and quality-gate state across a rescan, including extended fields:
  - `execution_mode`, `depends_on`, `verified_by`
  - `reviews` (verdict, reviewer, SHA-256 `spec_hash`, git `HEAD` SHA)
  - `ci` (status, ref, git `HEAD` SHA)
- `tracker.md` and `.specs/index.json` are regenerated by `sync-state`, rendering `verified_by`, `reviews`, and `ci` summaries.
- Target IDs are stable and path-based:
  - `feature:<feature-folder>`
  - `phase:<feature-folder>:<phase-folder>`
  - `spec:<feature-folder>:<relative-spec-path-without-ext>`

## Verification and completion

Use `verify --target <item-id> [--target <other-item>] [--cwd <dir>] -- <program> [args...]` for a real check against a clean committed worktree. The CLI executes argv directly. Review commands before use. Avoid secrets in arguments and logs. Output files, digests, exit status, Git revision and covered spec fingerprints stay in the feature's `evidence/` directory. A failing command, a detected empty suite, changed inputs or missing logs cannot satisfy verification. Check the relevance of each passing command independently.

For multi-item features, prefer single-branch batch execution: stack phase or wave commits on one integration branch, run batch `verify --target <id1> --target <id2> -- <cmd>` (or once per candidate commit), and run one single-pass review before `gate --stage pre-pr` instead of per-slice PRs and repeated review loops.

`track --target <id> --status done` updates progress. Manual `--verified-by` entries remain historical. `resume --feature <feature-id>` lists missing or stale checks. Reopening work or editing a spec invalidates its proof and that of dependent items. A new Git HEAD requires rechecking the candidate.

`gate --feature <feature-id> --stage <stage>` returns a nonzero exit and blockers on failure. Compact output includes the first structural repair. Use full JSON for all blockers.

- `pre-dispatch` checks each item, its scope and dependencies.
- `pre-pr` also requires completed work, current verification, a clean tree, test hygiene, `codeql_hygiene` (no raw URL/domain substring checks in added Python lines), and current feature approval. Resolve each change request with approval on the same target by the requesting reviewer, then refresh feature approval.
- `done` adds passing CI for the same revision (pass `--live-ci` to verify live GitHub check-runs/statuses for `HEAD`, overriding stale manual attestations; `ci --from-gh` queries live GitHub checks and fails closed on failing/pending/empty results).

`complete` checks pre-PR readiness and creates `.completed.md`. `publish --feature <feature-id> --preview` shows its content. Without `--preview`, publication checks the done gate and writes a numbered local document. Repeating an unchanged request returns the same path. Tracker notes and validation paths stay private. Reopening, changing the candidate or editing the completion file requires fresh completion.

## Signed evidence

By default, `review` and `ci` record attestations. They do not query a provider. A reviewer or CI service can sign the exact stdout of the corresponding command with `--print-payload` using OpenSSH `ssh-keygen -Y sign` and namespace `spec-workflow`. The CI signer should check the candidate SHA, run reference and result against the provider before signing. Keep private signing keys with their owners.

Repeat the same command with `--signature <file.sig>` to record a detached signature. Use `--trusted-signers <file>` on pre-PR and done gates, complete and publish. The OpenSSH allowed signers file must live outside the checkout. Authorize reviewer identities as `review:<reviewer-id>` and the CI service as `ci` using distinct keys. With trusted signers, the done gate requires a signed run reference even when `--live-ci` is enabled. Missing or invalid signatures fail closed. A signature authenticates a submitted record. It cannot determine review quality.

## Implementation handoff

- `implement` writes a reference-only markdown handoff; `lanes --write-handoffs` generates wave-aware lane handoffs with disjoint `write_scope`, `read_only_context`, `covering_tests`, and `verification_commands`.
- The filename format is `<CATEGORY>-<repo-name>-<semantic-slug>.md`.
- Categories: `FRONTEND`, `BACKEND`, `DEVOPS`, `K8S`, `SCRIPTS`, `CICD`, `QA`, `GENERAL`.
- The handoff references existing spec paths, tracker, state, and recent validations. It does not copy spec bodies.
