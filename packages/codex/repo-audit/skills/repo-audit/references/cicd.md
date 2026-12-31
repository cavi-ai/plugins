# CI/CD

CI/CD is in scope. Wasteful pipelines are defects. Inspect workflow and pipeline files. Do not query live CI status, poll checks, or run jobs.

Stage 0 runs `scripts/inspect_ci.py <repo>`. Every `findings[]` row becomes an issue unless re-opened evidence disproves it. Cite `file:line` from the inspector or the workflow.

## Required checks
- A code repository has CI. Missing CI is P1 `cicd`.
- Dependency install and language setup use a cache. Repeated uncached installs are P1 `cicd`.
- One runtime matrix stays within the versions the project claims to support. Three or more versions of the same runtime, or a cartesian product that repeats the same suite, is P1 `cicd`.
- The same test, lint, or build command does not run on multiple jobs or runners. Duplicate work is P1 `cicd`.
- `push` and `pull_request` do not both run the full suite unless `cancel-in-progress` is set. Uncancelled duplicate triggers are P1 `cicd`.
- Jobs that do not depend on each other run in parallel. A `needs` chain that only orders independent work is P1 `cicd`.
- Runtime versions are pinned. `latest`, `3.x`, and `*` are P2 `cicd`.

## Also report
Unpinned third-party actions, jobs that rebuild artifacts another job already produced, missing path filters on docs-only repos, secrets echoed in logs, and `permissions: write-all`. Tag these `cicd`. Priority follows impact: secret leak is P0 `security`; wasted runners stay `cicd`.

Assess run duration against the project's target when recorded timings are available. Recommend fixes for verified bottlenecks while preserving coverage. Treat job timeouts as execution limits and exclude them from duration findings and scoring.

## Score
Score the `cicd` dimension from these findings. Any open P1 tagged `cicd` caps the overall score at 6.0. A 10 requires no open P0-P3 `cicd` issues.

## Out of scope
Hosting account settings, branch protection clicks in a UI, and live run dashboards. The files in the repository are the evidence.
