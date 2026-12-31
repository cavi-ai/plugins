# Validation Rubric

Validation reports use a 0–10 structural score for each category. Feature and phase scores take the lowest value for each category across numbered items. A passing structure still needs independent behavior checks.

1. Requirements coverage
2. Architecture and maintainability
3. Security and privacy
4. Edge cases and conflict mitigation
5. Test and verification readiness
6. Redundancy and technical-debt risk

## Recommendation guardrails

- Recommend specific improvements that raise confidence or reduce ambiguity.
- Keep suggestions compatible with enterprise security and maintainability.
- Do not recommend shortcuts that defer necessary work.
- Do not recommend duplicate abstractions, speculative layers, placeholder TODO debt, or fake/tautological tests.
- **No Fake / Tautological Tests (Every Test Needs a Specific Purpose)**: Tests that merely mirror mocks, assert trivial getters/constants, or exist "for test's sake" are negative value—they burn tokens and CI time on every future session without catching regressions. Every test must prove a real behavior, real failure mode, real cross-boundary contract, or real invariant; otherwise delete it.
- Prefer concrete acceptance criteria, bounded file scope, explicit validation steps, and conflict-aware sequencing.
- Score source text. Stock sentences repeated by init are not evidence.

## Pre-dispatch gate floor

- `spec_cli.py gate --feature <feature_id> --stage pre-dispatch` requires every rubric category score `>= 7` and concrete, non-empty `Affected Areas` before dispatching implementation lanes.
- Specs scoring below `7` in any category must be refined and re-validated before parallel or sequential execution begins.

## Execution, lane planning, and containment evidence

- **`## Execution` metadata**: Verify `Execution Mode` (`auto | parallel | sequential`) and `Depends On` accurately reflect ordering constraints and file boundaries.
- **Graph-aware `lanes` partitioning**: Confirm parallel lanes have strictly disjoint `write_scope` paths, honor phase barriers and explicit dependencies, and account for `.code-review-graph/graph.db` coupling (`IMPORTS_FROM`, `CALLS`, `INHERITS`, `TESTED_BY`).
- **Systems & CLI security containment**: For scripts, CLIs, and local data adapters, require explicit containment evidence—such as `symlink` rejection, path-`traversal` checks, `read-only` database access (`?mode=ro`), `sandbox` / workspace boundaries, and `secret` / `injection` hygiene—rather than generic security boilerplate.

## Verification receipts and lifecycle gates

- Use distinct validation and acceptance statements. For example, run `python3 -m unittest tests.test_retry` and expect a 31-second input to produce a 30-second delay.
- Run reviewed commands with `verify --target <item-id> -- <program> [args...]` after committing the candidate. Use `resume --feature <feature-id>` to identify stale proof. See [verification and completion](spec-layout.md#verification-and-completion).
- **Independent review (`review`)**: Record `review --target <id> --verdict <approve|changes-requested> --reviewer "<id>"`; approvals bind to the current `spec_hash` and git `HEAD` SHA and become stale if specs or `HEAD` change.
- **CI and stage gates (`ci`, `gate`)**:
  - `gate --stage pre-dispatch`: enforces rubric scores `>= 7` and concrete `Affected Areas`.
  - `gate --stage pre-pr`: enforces all phases/specs `done`, current execution results, non-stale `approve` review, and clean git status/diff hygiene.
  - `gate --stage done`: enforces all `pre-pr` checks plus `ci --status passed`.

## Independent Review Checklist

Before recording `review --verdict approve`, an independent reviewer must audit the implementation through six adversarial lenses (and flag any fake/tautological tests for deletion):

1. **Path canonicalization & unfamiliar extensions**: Verify relative paths normalize internal `/./`, `//`, and `/../` segments (rejecting escaping `..`) before overlap or containment checks, and confirm multi-segment repo paths with domain-specific extensions (e.g. `.unity`, `.wgsl`, `.tf`) are preserved rather than silently dropped by narrow allowlists.
2. **Concurrent CLI file locking & atomic writes**: Verify parallel workers mutating shared state (`state.json`, `tracker.md`, `.specs/index.json`) acquire an exclusive cross-process file lock and write via same-directory temporary file + atomic `os.replace` so concurrent updates never clobber receipts or produce partial JSON.
3. **Secret redaction in diagnostics**: Verify hygiene checks, gate blockers, and error logs report only file/line and identifier metadata (`<redacted>`) and never echo matched credential literals into stdout, JSON, or Markdown output.
4. **Fail-closed git & SHA verification**: Verify git hygiene and review/CI freshness gates fail closed when `git` errors, times out, runs outside a valid worktree, or cannot resolve a non-empty `HEAD` SHA—never treating missing SHAs or failed subprocesses as clean.
5. **End-to-end command-sequence & flag-combination invariants**: Verify documented workflows execute cleanly end-to-end (e.g., tracking work items to `done` before `gate --stage pre-pr`, explicit self-dependency rejection, single-phase wave boundaries without `--cross-phase`, and `--no-graph` honored across `lanes --write-handoffs` and `implement`).
6. **End-to-end cross-boundary & composition-root wiring**:
   - **Client / Service & Runtime Parity**: Verify every new/changed UI or service limit, runtime name, model or schema format, and CLI/credential flag (such as auth token flags, payload limits, or route aliases) against the actual backend server or runtime implementation—never assume backend support from client types alone.
   - **No Unwired Helpers or Doc-Only Features**: Verify every new service helper, lifecycle hook (such as preflight or startup callbacks), or documented UI control is actually wired at the application composition root (app container, routes, views) and reachable by users; if a control is not wired yet, do not promise it in docs.
   - **Producer/Consumer & Live-State Invariants**: Verify validators match runners (e.g., accepted output node classes vs supported execution formats) and live-state features (ingress routes, connection shortcuts, service routers) check active listener state and advertised routes rather than fabricating routes or redirecting to stopped listeners.
