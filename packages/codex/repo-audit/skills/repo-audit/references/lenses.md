# Analysis lenses

Audit the project itself: purpose, delivery, design, code, and CI/CD. Never report hosting account settings, UI branch protection, live CI dashboards, dependency bookkeeping unrelated to CI, or doc housekeeping.

Work top down before opening files:
1. Purpose and users (2-3 sentences).
2. Promises: every claimed capability (README, docs, tool/command descriptions, public API).
3. Core journeys: 3-8 paths users/agents take through the code, with entry points.

Apply lenses to core journeys first, rest of code second. Every finding requires `file:line`, defect, user impact, and verification method.

## Delivery: does it do what it claims
Trace each promise end to end (`flows`, `callees_of`): stubs, hard-coded/no-op success returns, partial delivery on claimed platforms/engines/large inputs/retries, swallowed errors returning empty results, opaque fallbacks, missing code for claims or undocumented capabilities, setup/usage friction. Evidence: line-by-line journey traces.

## Correctness and reliability
Swallowed errors, broad catches, unchecked results, missing timeouts/retries on network/subprocess calls, partial writes without cleanup; shared mutable state, lock order, unbounded queues, unawaited/uncancelled async work, TOCTOU races; boundary inputs (empty/huge/malformed/duplicate/out-of-order); resource leaks (files, sockets, procs, temp dirs, leases); unrecoverable crash/restart state.

## Architecture and design
Fitness for purpose (simpler model possible, or model cannot deliver promise); community alignment vs cross-cluster internal reach, cyclic imports, god modules (high fan-in/fan-out); layering violations, leaked abstractions, config/I/O in core logic; duplicate/legacy migration mechanisms; single-implementation extension points; shallow pass-through modules (apply deletion test in `architecture.md`). Evidence: `architecture`, `communities`, `query importers_of`, `flows`. Feed into Stage 3b.

## Security of the product
Injection (shell, SQL, path, template), SSRF, unsafe deserialization, AuthN/AuthZ gaps, committed secrets, missing input limits, disabled TLS verification, unchecked trust-boundary data. Report input-reachable defects (unreachable theoretical sinks <= P3).

## Performance, memory, algorithms
Hot-path repeated parse/compile in loops, sync I/O on async path, per-request large allocations, N+1 calls, missing pagination; unbounded caches/buffers, whole-file reads of unbounded inputs, long-lived leaks, large clones; quadratic+ on growing input, linear scans where map fits. State input size where it matters (below that, omit). Mark unmeasured findings "by inspection".

## CI/CD
Required. Run `scripts/inspect_ci.py` and apply `cicd.md`. Missing CI, uncached installs, version-matrix sprawl, duplicate jobs/runners, and uncancelled `push`+`pull_request` full runs are P1 `cicd`. Wasteful CI/CD cannot score as a healthy repository.

## Tests
Core journeys with/without failure-catching tests (`query tests_for`); vacuous tests (no assertions, mock unit under test, pass with prod code deleted); untested error/concurrency/recovery paths.

## Maintainability and duplication
Duplicated logic across files, large functions/files, deep nesting, boolean flags, dead code, large+high-churn files.

## Strengths
Record what works well with the same evidence standard (clean seams, strong hard-path tests, safety/privacy invariants, complete journeys) so the roadmap protects them.
