# Roadmap to 10/10

Built from each dimension's `to_ten` list so completing it closes the score gap. Skip empty phases; state each phase's expected score.

## Phase order
1. **Safety:** P0s, then P1 `security` and `urgent` bugs (smallest diffs).
2. **CI/CD:** P1 `cicd` issues: missing CI, cache, matrix sprawl, duplicate runners, uncancelled duplicate triggers.
3. **Delivery:** `gap` issues, functional gaps (`GP-`), and core-journey bugs, each with a journey test.
4. **Structure:** `Strong` deepening candidates (`AR-`, top first), then `Worth exploring` (1 module/PR after surrounding tests exist; fold duplication in).
5. **Performance & memory:** with before/after measurements.
6. **Agent readiness:** when applicable (earlier if agent P0/P1 exists).
7. **Features:** `Now` and `Next` (`FT-`), vertical slices after `depends_on`.
8. **Polish:** P3/P4.
9. **Product bets:** `Later` features & research items (only if requested).

Items with non-empty `decisions` get a user-approved decision-spec slice before implementation.

## PR slices
One PR = one goal, reviewable in one sitting (~<400 changed lines excl. generated/lockfiles). Fields: `id` (`PR-<phase>.<n>`), imperative `title`, `closes`, `scope`, machine-runnable `acceptance`, `depends_on`, `model` (`light|standard|deep` + reason if `deep`), `effort` (`S|M|L`).
Rules: behavior fixes ship with regression tests; refactors state no behavior change and pass unchanged suite; never mix refactor and fix; keep `main` releasable after each merge; flag conflicts with open PRs/branches.

## `plan.md` & handoff to `spec-workflow`
Write `plan.md` in the private `audit_run_dir` from Stage 0 next to `audit.json` and `report.html`. First line MUST be: `Private. Not for the repository.`

Format each `## Phase N: <title>` using **either**:
1. Single-line `- **PR-N.M: <title>**: ...` bullets, **or**
2. `### PR-N.M: <title>` with plain `Key: value` lines (`Closes:`, `Scope:`, `Acceptance:`, `Depends on:`, `Model:`, `Effort:`, `Summary:`) and **zero** `- ` markers inside `## Phase N`.

Store full multi-bullet task contracts and slice specs (objective, why, scope, out of scope, constraints, approach, affected areas, dependencies, risks, validation checklist, acceptance criteria) in `$audit_run_dir/specs/phase-NN/PR-N.M.spec.md`.
Opt-in Stage 9 hands off the plan or a per-slice analysis file into `spec-workflow` in a clean worktree via `spec_cli.py init` with `.specs/` git-excluded (`execution.md`).

## Ceiling
If a dimension cannot reach 10 (upstream limit or confirmed trade-off), document the reason and max score in `roadmap.ceiling`; never pad the roadmap.
