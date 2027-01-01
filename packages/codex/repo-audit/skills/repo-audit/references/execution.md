# Execution

Spec-driven execution without wasted turns or merge stalls. Never run: the complete test suite, a full-project build, a round-2 re-review loop, CI polling/watching, or per-task graph rebuilds.

## Execution modes

- **`rollup` (default for multi-slice `--execute`).** Create one clean worktree and integration branch (`audit/roadmap-<slug>`) off `<default-branch>`. Initialize specs once for the requested scope. Commit slices in dependency order on that branch and deliver using the intake choice.
- **`per-slice` (opt-in).** Use separate branches for slices (`PR-N.M`) when requested. Confirm each slice's prerequisite changes are in its base branch before starting it.

## Host-agnostic handoff (`spec-workflow`)

Execute from a clean worktree using `spec_cli.py` on any host. Use the absolute `audit_run_dir` that contains the selected plan, whether it was freshly generated or reused.

1. **Select scope and check prerequisites.** Resolve the target against private `plan.md` (`PR-N.M` for one slice, `phase-N` for one phase, or bare `--execute` for the full roadmap). Reject unknown targets. In rollup mode, keep dependencies between selected slices on the same branch. Before importing a selected scope, confirm every prerequisite outside that scope is already in the base branch. In per-slice mode, check the base for all prerequisites before each slice. If a required base change is missing, report the blocker.
2. **Clean worktree & git-exclude:** Create a clean worktree from an up-to-date default branch:
   `git worktree add <worktree> -b audit/roadmap-<slug> <default-branch>` (or `audit/<pr-id>-<slug>` in `per-slice` mode; branch in our fork if not owner).
   Append `.specs/` to `$(git -C <worktree> rev-parse --path-format=absolute --git-path info/exclude)` if not already ignored.
3. **Initialize feature specs once per branch.**
   - For a full roadmap rollup, use `$audit_run_dir/plan.md`.
   - For `phase-N` in rollup mode, copy the selected phase heading and its slices into `$audit_run_dir/phase-N.analysis.md`. For a single-slice handoff, copy only the selected slice and its phase heading into `$audit_run_dir/PR-N.M.analysis.md` and use the PR ID and title as the document title.
   - In a scoped copy, retain dependencies between included slices and record prerequisites confirmed in the base as context. Omit those satisfied external IDs from the copy's `Depends On` fields, using `none` when no in-scope dependencies remain.
   - Run `spec_cli.py --repo-root <worktree> preview <selected-analysis.md>` and confirm it lists exactly the items to execute on this branch. Run `spec_cli.py --repo-root <worktree> init --analysis <selected-analysis.md>` and use the returned `<feature-id>`. Use `--light` in both commands only for a small 1–3 file single-slice fix.
4. **Populate and sync.** Populate scope, approach, constraints, affected files, risks, validation checklist, and acceptance criteria from the task contracts. Run `spec_cli.py --repo-root <worktree> sync-state`.
5. **Validate, lanes & pre-dispatch gate:**
   - `spec_cli.py --repo-root <worktree> validate --target <feature-id>`
   - `spec_cli.py --repo-root <worktree> lanes --target <feature-id> --format dispatch --compact`
   - `spec_cli.py --repo-root <worktree> gate --feature <feature-id> --stage pre-dispatch`
6. **Execute and replan.** After each slice's narrow tests pass, commit it and run `spec_cli.py --repo-root <worktree> track --target <work-item-id> --status done` before dispatching dependent work. Rerun `lanes` after each wave to select the next eligible slices.
7. **Review, verify and deliver.**
   - Run one independent review of the candidate (`git diff <default-branch>...HEAD`). If it finds defects, fix and commit them, then have the same reviewer confirm the fixes on the new candidate.
   - On the final clean commit, run `spec_cli.py --repo-root <worktree> verify --target <work-item-id> -- <program> [args...]` for each narrow check. Repeat `--target` for items covered by the same command. Every item needs passing evidence on the final commit, including items unchanged by review fixes.
   - Record the independent verdict on that same commit:
     `spec_cli.py --repo-root <worktree> review --target <feature-id> --verdict <approve|changes-requested> --reviewer <reviewer>`
   - Run `spec_cli.py --repo-root <worktree> gate --feature <feature-id> --stage pre-pr`. Follow the intake delivery choice in `pr-and-ci.md` once the gate passes.
   - With matching passing CI receipt: `spec_cli.py --repo-root <worktree> gate --feature <feature-id> --stage done`

## Subagent session & tool isolation

- **Batch sequential slices:** Group sequential slices within a phase or wave into **one** isolated worker session rather than spawning a fresh subagent per micro-slice. Keep heavy Stage 0-8 audit history out of Stage 9 worker prompts (pass only contract paths, allowed files, and narrow test commands).
- **Minimal tool grants per role:**
  - **Implementation workers:** file read/write, shell, and `code-review-graph` MCP tools. Disable unrelated MCP servers and nested subagent tools.
  - **Reviewers:** read-only file inspection and `code-review-graph` MCP tools. Disable write, shell, unrelated MCP servers, and nested subagent tools.
  - Never disable `code-review-graph` MCP on a repo subagent or fall back to reading source files 1-by-1.
- Every subagent prompt repeats the Turn-1 `code-review-graph` MCP query-first rule. Set `repo_root=<worktree>` to the absolute path of the checkout the subagent is implementing in or reviewing. Use graph line ranges only when the graph is current for that worktree’s checked-out commit and source. If the graph is missing or stale, locate and read the relevant ranges directly in the same worktree. Batch independent queries and bounded `read({ path, offset, limit })` calls with `Promise.all`.

## Review discipline (kill review ping-pong)

- **Skip separate adversarial plan-validation spawns** when Stage 5/7 task contracts already specify verified `file:line`, `failing_test`, and `acceptance`. Reserve plan validation for ambiguous architecture changes or explicit user requests.
- **Skip adversarial spawns on docs-only or trivial mechanical slices.**
- **One single-pass diff review per PR.** Audit `git diff <default-branch>...HEAD` once. Limit follow-up to confirming the fixes with the same reviewer and recording approval on the final candidate. Repeat a full diff review only if requested.

## Runtime precheck & before first slice

Before creating branches, initializing `.specs/`, or spawning agents, verify:
- `spec_cli.py` is available,
- repo is reachable from execution agents,
- the selected reviewer is callable through its review interface (`references/models.md`),
- any desired brainstorming/plan-review skill is installed.

If anything required is missing, stop and report options. Before slice 1, confirm intake answers, the clean worktree and branch, the slice spec, prerequisite status from step 1, and a narrow `testCmd`. Update the graph once if stale.

## Command & input validation
- **Git refs (`branch`/`baseBranch`):** non-empty, no leading `-`, no whitespace/control chars, no `..`, no `~ ^ : ? * [ \`.
- **POSIX quoting:** single-quote every interpolated path, ref, log path, pair id, and timeout.

## Cost, front-loaded design & kick-backs
- **Chain cost:** `max(400000, 3 x buildCap)` tokens (`buildCap` default `200000`). Show chain cost next to slice value at `Estimate` and wait for explicit `approvedChain`. Halt at 2x approved chain (commit green work, report).
- **Front-loaded plan:** Planner brainstorms alternatives, edge cases (empty/huge/malformed/duplicate/first-run), every error branch with honest code/message, every invariant with type/test enforcement (comments are not enforcement), non-vacuous tests (fail if production change removed), and hostile reviewer questions. Validator treats this as the real review.
- **Kick-backs:** Any gap from worker, verify, or review returns straight to planner (dispose: fix with tasks, or reject with evidence) -> validator -> build -> verify (not re-reviewed). Max 2 kick-backs -> user. Zero open, noted, or deferred findings ("out of scope", "unreachable", "nit" are not dispositions; unrelated bugs become new audit issues).

## Executor rules, gates & stop conditions
- `deep` executor briefs workers with graph-first rule, exact allowed/`do_not_touch` files, check command, exit-code rule, and output format; pilots tool permissions before remaining tasks; never patches ad hoc (brief flaw -> kick-back; pure worker fumble -> 1 stronger-tier retry); stops churning/out-of-scope workers; owns all git commits (workers never touch git).
- **Quality gates:** clean format/lint on changed code; slice tests pass once with regression test failing before change; perf before/after numbers for perf slices; no new warnings, skipped tests, or weakened checks; docs/CHANGELOG updated for behavior changes; no secrets/machine paths/private notes in diff.
- **Stop when:** runtime unavailable, plan/amendment rejected twice, pilot permission wall, issues remain after 2 kick-backs, scope expansion needed, non-mechanical base conflict, or spend exceeds approval.
- **After each slice.** Continue with eligible slices inside the requested scope until that scope is complete or a stop condition applies. Get authorization before starting work outside that scope.
