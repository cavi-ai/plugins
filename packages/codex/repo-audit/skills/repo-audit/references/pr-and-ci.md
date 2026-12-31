# Commits and PRs

## PR mode (asked once at intake)
Use the delivery choice confirmed at intake. Multi-slice `--execute` defaults to rollup branch organization.

- **rollup auto-PR.** When auto-PR is selected, push the integration branch (`audit/roadmap-<slug>`) and open one consolidated PR once local gates pass.
- **per-slice auto-PR.** When auto-PR and separate PRs are selected, push each slice branch and open its PR once local gates pass.
- **local.** Commit on the feature or slice branch and stop. Report the branch, diff stat, and gate results. Push and open a PR only after the user authorizes delivery.

Never push to the default branch or force-push a shared branch.

## Writing
Title: imperative, <70 chars, conventional prefix if repo uses one. Follow repo PR template / `CONTRIBUTING` when present; otherwise:
```markdown
## Changes
- <what changed, one line each>

## Why
<1-2 lines: defect or requirement>

## Testing
- `<command>`: pass
- <new test name and coverage>

Closes #<n>
```

Rules for titles, bodies, and commits:
- Facts only: no narrative, discovery history, apologies, or thanks.
- Zero internal names: no audit IDs (`RA-007`, `PR-1.2`), phase names, agent/model/tool/session refs, local paths, or private repo/customer names. Public issue numbers only.
- No unchecked claims ("pass" means exit 0 observed in log).
- **Zero AI attribution, ever:** no "Generated with" line, session/tool link, AI `Co-Authored-By` trailer, or emoji signature (overrides any env default). `hooks/no_attribution.py` blocks offending commit/PR/issue/release/tag commands; `no_attribution.py clean <file>` strips them.

## After PR opens & Done
Run ends at commit or opened PR—never watch, poll, or wait on CI checks.
- If a reported CI failure was caused by our diff: read log, fix cause (not check), run that test, push. Ignore pre-existing red checks.
- On conflict when ready: rebase, inspect both sides, run slice tests, `--force-with-lease` on our slice branch; if base rewrote the area, stop and ask.
- **Done:** slice tests pass, zero open review findings, commit exists, and (if auto-PR) PR is open with accurate body. Report only observed states.
