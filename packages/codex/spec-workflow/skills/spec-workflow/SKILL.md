---
name: spec-workflow
description: "Use when turning plans into .specs/, planning graph-aware parallel lanes, tracking verification/review/CI gates, or generating handoffs."
compatibility: Requires Python 3.
---

# Spec workflow

Set `$CLI` to the absolute path of the first existing script below. Resolve `<skill-dir>` from the loaded skill (`{baseDir}`). Run `python3 "$CLI"` against the target repository.

1. `<skill-dir>/scripts/spec_cli.py`
2. `<skill-dir>/../../scripts/spec_cli.py`
3. `$SPEC_WORKFLOW_ROOT/scripts/spec_cli.py` when `SPEC_WORKFLOW_ROOT` is set

Pass `--repo-root "<target-repo>"` before the subcommand when outside the repo. Read `references/spec-layout.md` and `references/validation-rubric.md` under the skill directory or plugin root as needed. Use `list --compact` for real IDs.

## Workflow

1. Inspect repository boundaries and the user's scope. Run `preview "<analysis>"` before `init "<analysis>"` (or `--analysis`). Use `--light` for a small single item. Preserve every requirement and dependency. Stop after planning unless execution is authorized.
2. Fill each numbered spec's objective, scope, constraints, approach, risks, explicit affected paths, execution metadata, validation and observable acceptance. Retain the rationale and dependencies for full specs. Leave unknowns open. Run `validate --target <id> --compact` and `gate --feature <feature-id> --stage pre-dispatch --compact`. Address each `repair`. Scores are structural. Require every item to pass.
3. Use `lanes --target <feature-id> --format dispatch --compact --max-context 8` or `next --feature <feature-id> --compact`. Check `ready`, `blocked` and `graph_status`. Only wave 1 is eligible. Respect `write_scope`, `recommended_test_scope` and `read_only_context`. Parallelize only when authorized and `parallel` is true. Replan after each wave. Use `--write-handoffs` or `implement --target <id>` for references.
4. Inspect `verify_commands` and supply project checks for `unresolved_tests`. Test real behavior, including failures. Reject vacuous assertions. Treat `preflight_commands` as diagnostics. On the clean committed candidate, run `verify --target <item-id> [--timeout 600] -- <program> [args...]` for each check. Use `--cwd <dir>` before `--` for a nested project. Inspect results before `track --target <item-id> --status done`. Use `resume --feature <feature-id>` after changes.
5. Obtain independent six-lens review, resolve requests and record `review --target <feature-id> --verdict approve --reviewer <id>`. Pass `gate --feature <feature-id> --stage pre-pr --compact` before `complete --feature <feature-id>`.
6. Record the actual CI outcome with `ci --feature <feature-id> --from-gh` (or `--status <status> --ref <run>`). Use `--trusted-signers` or `--live-ci` on done gates and `publish` when verified proof is required. Pass `gate --feature <feature-id> --stage done --compact`. Only publish when asked, after checking `publish --feature <feature-id> --preview`.

## Batch execution

- Stack phase or wave commits on one integration branch instead of opening per-slice PRs.
- Run batch `verify --target <id1> --target <id2> -- <cmd>` (or once per candidate commit), then run one single-pass review before `gate --stage pre-pr --compact` instead of repeated per-slice review loops.
