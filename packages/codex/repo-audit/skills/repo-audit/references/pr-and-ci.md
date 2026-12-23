# Commits and PRs

## PR mode (asked once at intake)
- **auto-PR:** push slice branch and open PR once local gates pass.
- **local:** commit on slice branch and stop; report branch, diff stat, and gate results; push/PR only after user confirms.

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
