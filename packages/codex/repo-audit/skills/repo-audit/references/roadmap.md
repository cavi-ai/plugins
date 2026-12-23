# Roadmap to 10/10

Built from each dimension's `to_ten` list so completing it closes the score gap. Skip empty phases; state each phase's expected score.

## Phase order
1. **Safety:** P0s, then P1 `security` and `urgent` bugs (smallest diffs).
2. **Delivery:** `gap` issues, functional gaps (`GP-`), and core-journey bugs, each with a journey test.
3. **Structure:** `Strong` deepening candidates (`AR-`, top first), then `Worth exploring` (1 module/PR after surrounding tests exist; fold duplication in).
4. **Performance & memory:** with before/after measurements.
5. **Agent readiness:** when applicable (earlier if agent P0/P1 exists).
6. **Features:** `Now` and `Next` (`FT-`), vertical slices after `depends_on`.
7. **Polish:** P3/P4.
8. **Product bets:** `Later` features & research items (only if requested).

Items with non-empty `decisions` get a user-approved decision-spec slice before implementation.

## PR slices
One PR = one goal, reviewable in one sitting (~<400 changed lines excl. generated/lockfiles). Fields: `id` (`PR-<phase>.<n>`), imperative `title`, `closes`, `scope`, machine-runnable `acceptance`, `depends_on`, `model` (`light|standard|deep` + reason if `deep`), `effort` (`S|M|L`).
Rules: behavior fixes ship with regression tests; refactors state no behavior change and pass unchanged suite; never mix refactor and fix; keep `main` releasable after each merge; flag conflicts with open PRs/branches.

## `plan.md` & handoff to `spec-workflow`
Write `plan.md` in project-local `<audit_dir>/<YYYY-MM-DD>/` (`<repo>/.repo-audit/<YYYY-MM-DD>/`, git-excluded via `info/exclude`) next to `audit.json` and `report.html`, never committed. First line MUST be: `Private. Not for the repository.`

Format each `## Phase N: <title>` using **either**:
1. Single-line `- **PR-N.M: <title>**: ...` bullets, **or**
2. `### PR-N.M: <title>` with plain `Key: value` lines (`Closes:`, `Scope:`, `Acceptance:`, `Depends on:`, `Model:`, `Effort:`, `Summary:`) and **zero** `- ` markers inside `## Phase N`.

Store full multi-bullet task contracts and slice specs (objective, why, scope, out of scope, constraints, approach, affected areas, dependencies, risks, validation checklist, acceptance criteria) in `<audit_dir>/<YYYY-MM-DD>/specs/phase-NN/PR-N.M.spec.md`.
Stages 0-8 keep all audit files strictly inside project-local `<audit_dir>` (git-excluded via `info/exclude`). Opt-in Stage 9 hands off `plan.md` (or a per-slice analysis file) into `spec-workflow` inside a clean worktree via `spec_cli.py init` with `.specs/` and `.repo-audit/` git-excluded (`execution.md`).

## Ceiling
If a dimension cannot reach 10 (upstream limit or confirmed trade-off), document the reason and max score in `roadmap.ceiling`; never pad the roadmap.
