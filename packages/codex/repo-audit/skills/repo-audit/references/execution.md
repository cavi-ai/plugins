# Execution

Spec-driven, one PR slice at a time. Never run: the complete test suite, a full-project build, a second review pass, CI polling/watching, or per-task graph rebuilds.

## Host-agnostic handoff (`spec-workflow`)

Execute from a clean worktree using `spec_cli.py` on any host (keep `.specs/` and `.repo-audit/` untracked and git-excluded, and all audit artifacts in project-local `<audit_dir>`):

1. **Select & verify deps:** Resolve target against private `plan.md` (`PR-N.M`, `phase-N`, or bare `--execute` for full roadmap). Reject unknown targets. Run selected slices in dependency/roadmap order; before each slice, confirm prerequisite PR merges exist in its base (else stop and report the blocker).
2. **Clean worktree & git-exclude:** Create a clean worktree from an up-to-date default branch:
   `git worktree add <worktree> -b audit/<pr-id>-<slug> <default-branch>` (or branch in our fork if not owner).
   Append `.specs/` and `.repo-audit/` to `$(git -C <worktree> rev-parse --path-format=absolute --git-path info/exclude)` if not already ignored.
3. **Initialize feature specs:**
   - **Full roadmap handoff:** `spec_cli.py --repo-root <worktree> init <audit_dir>/plan.md`
   - **Single-slice handoff (recommended per PR):** Copy the selected slice with its `## Phase N` heading into project-local `<audit_dir>/PR-N.M.analysis.md` (title = PR ID + title, exactly one PR entry) and run `spec_cli.py --repo-root <worktree> init --analysis <slice-analysis.md>` (add `--light` for small 1-3 file fixes). Use the returned `<feature-id>`.
4. **Populate & sync:** Copy scope, approach, constraints, affected files, risks, validation checklist, acceptance criteria, and verified prerequisite merge refs from the slice task contract into the generated specs (keep `- Depends On: none` for single-item in-feature deps). Run `spec_cli.py --repo-root <worktree> sync-state`.
5. **Validate, lanes & pre-dispatch gate:**
   - `spec_cli.py --repo-root <worktree> validate --target <feature-id>`
   - `spec_cli.py --repo-root <worktree> lanes --target <feature-id> --format diagram`
   - `spec_cli.py --repo-root <worktree> gate --feature <feature-id> --stage pre-dispatch`
6. **Track, review & delivery gates:**
   - `spec_cli.py --repo-root <worktree> track --target <work-item-id> --status done --verified-by <command>`
   - Commit the slice, then record independent verdict on that commit:
     `spec_cli.py --repo-root <worktree> review --target <feature-id> --verdict <approve|changes-requested> --reviewer <reviewer>`
   - Before PR: `spec_cli.py --repo-root <worktree> gate --feature <feature-id> --stage pre-pr`
   - With matching passing CI receipt: `spec_cli.py --repo-root <worktree> gate --feature <feature-id> --stage done`

Every subagent prompt repeats Turn-1 MCP `code-review-graph` query-first, symbol-range bounded `read({ path, offset, limit })`, and `Promise.all` batching.

## Runtime precheck & before first slice

Before creating branches, initializing `.specs/`, or spawning agents, verify:
- `spec_cli.py` is available (or, when explicitly using Claude Code's optional adapter, `Workflow` lists `repo-audit:audit-execute`),
- repo is reachable from execution agents,
- chosen reviewer is callable (for `codex`: `agent-sessions partner show <pair>` is connected; `references/models.md`),
- any desired brainstorming/plan-review skill is installed.

If anything required is missing, stop and report options; never silently substitute routes or models. Before slice 1: confirm intake answers, clean worktree/branch, slice spec + merged deps, narrow `testCmd` (never full suite), and update graph once if stale.

## Optional Claude Code adapter (`audit-execute`)

`Workflow({name: "repo-audit:audit-execute", args})` (`workflows/audit-execute.js`) resolves host-neutral tiers via `CLAUDE_TIER_MODEL`:

| Phase | Tier | Gate |
| --- | --- | --- |
| Estimate | none | Returns chain cost; spawns nothing until `approvedChain` covers it |
| Plan | `deep` | Brainstorm first, then tasks (files, tier, check); every brainstorm item maps to a task + test |
| Validate | `adversarial` | Attacks plan for any future review issue; `approve` or `revise` (2 rounds -> user) |
| Pilot | 1 worker | Task 1 only; reports tools, permission denials, plan gaps, check exit status |
| Build | workers | Sequential, plan order; max 8 plan tasks, 4 per kick-back (else split slice) |
| Verify | `deep` | Format, lint, slice tests once (exit read from logs); diff inside scope |
| Review | chosen | One pass; ships only with zero open findings |
| Deliver | `deep` | Commit; open PR if auto-PR, else stop with branch + summary |

## Command & input validation
- **Git refs (`branch`/`baseBranch`):** non-empty, no leading `-`, no whitespace/control chars, no `..`, no `~ ^ : ? * [ \`.
- **POSIX quoting:** single-quote every interpolated path, ref, log path, pair id, and timeout.
- **Codex reviewer:** `codexPair` matches `/^[A-Za-z0-9][A-Za-z0-9._:-]*$/`; `codexTimeout` positive safe int (default `900`); `--prompt-file` payload <= **64 KiB** (65,536 UTF-8 bytes).

## Cost, front-loaded design & kick-backs
- **Chain cost:** `max(400000, 3 x buildCap)` tokens (`buildCap` default `200000`). Show chain cost next to slice value at `Estimate` and wait for explicit `approvedChain`. Halt at 2x approved chain (commit green work, report).
- **Front-loaded plan:** Planner brainstorms alternatives, edge cases (empty/huge/malformed/duplicate/first-run), every error branch with honest code/message, every invariant with type/test enforcement (comments are not enforcement), non-vacuous tests (fail if production change removed), and hostile reviewer questions. Validator treats this as the real review.
- **Kick-backs:** Any gap from worker, verify, or review returns straight to planner (dispose: fix with tasks, or reject with evidence) -> validator -> build -> verify (not re-reviewed). Max 2 kick-backs -> user. Zero open, noted, or deferred findings ("out of scope", "unreachable", "nit" are not dispositions; unrelated bugs become new audit issues).

## Executor rules, gates & stop conditions
- `deep` executor briefs workers with graph-first rule, exact allowed/`do_not_touch` files, check command, exit-code rule, and output format; pilots tool permissions before remaining tasks; never patches ad hoc (brief flaw -> kick-back; pure worker fumble -> 1 stronger-tier retry); stops churning/out-of-scope workers; owns all git commits (workers never touch git).
- **Quality gates:** clean format/lint on changed code; slice tests pass once with regression test failing before change; perf before/after numbers for perf slices; no new warnings, skipped tests, or weakened checks; docs/CHANGELOG updated for behavior changes; no secrets/machine paths/private notes in diff.
- **Stop when:** runtime unavailable, plan/amendment rejected twice, pilot permission wall, issues remain after 2 kick-backs, scope expansion needed, non-mechanical base conflict, or spend exceeds approval.
- **After slice:** Name the next unblocked slice; do not start without user go-ahead unless a whole phase was requested.
