---
name: repo-audit
description: Top-down project audit producing a 1-10 HTML report with evidence, core-journey traces, P0-P4 issues, deepening candidates, gaps, features (with task contracts), optional agent eval/research, and a phased PR roadmap to 10/10 with host-agnostic spec-workflow handoff. Use for /repo-audit or whole-repo audit, score, health-check, or roadmap execution.
---

# Project audit

Produce a deterministic HTML report, 1-10 score, and phased roadmap to 10/10 with four lists (issues, deepening candidates, gaps, features), each with a task contract (`goal`, `scope`, `do_not_touch`, `steps`, `failing_test`, `acceptance`, `decisions`).

Stages 0-8 and opt-in Stage 9 (`spec-workflow`) run on any skill host (Claude Code, Codex, Antigravity, Gemini CLI, OpenCode, Agent Skills); `workflows/audit-execute.js` is Claude Code's optional Workflow adapter. Models use host-neutral tiers (`deep`, `adversarial`, `standard`, `light`; `references/models.md`).

**Invariants:** Audit the project (purpose, delivery, design, code); omit hosting, branch settings, CI/release pipelines, dependency bookkeeping, and doc housekeeping. Every finding requires `file:line` + verification (else drop/label unverified). **Static & single-reader (Stages 0-8):** never build, run tests/linters, query CI, fan out agents, create branches/worktrees, or switch checkouts.

## Stages 0-9

- **0. Preflight:** Set `skill_dir` to the absolute directory containing this SKILL.md and run `python3 "$skill_dir/scripts/preflight.py" "<repo>"`. Before creating any audit artifact, require `audit_dir_excluded: true`. If false, append the returned `audit_dir_exclude_pattern` to `git_exclude_path` (Git's local `info/exclude`) and rerun preflight. If either value is missing or Git still does not ignore the directory, stop and report the resolved destination. Create and use the returned absolute `audit_run_dir` for all artifacts and keep `previous_audit` for the report. The default parent is `<repo>/.repo-audit`. Keep audit artifacts private and uncommitted.
- **1. Intake:** Batch unanswered flags once: (1) Execute afterwards? (default: report only); if executing: (2) auto-PR or local commits? (3) reviewer (`adversarial`, `deep`, or `codex` + `agent-sessions` pair id)? (4) worker tier (`models.md`). Never run `adversarial` or a Codex pair unnamed by the user.
- **2. Graph (`graph.md`):** Turn 1 MUST query `code-review-graph` MCP FIRST (`get_minimal_context_tool`, `get_architecture_overview_tool`, `semantic_search_nodes_tool`, `query_graph_tool`) before any `read`/`grep`/`glob`, batched via `Promise.all`. Update once if stale. Repeat graph-first, bounded `read({ path, offset, limit })`, and `Promise.all` in every Stage 9 subagent prompt. Fallback: CLI, else note in `method` + bounded reads.
- **3. Analysis & 3b. Deepening (`lenses.md`, `architecture.md`):** Top down: purpose, promises, 3-8 core journeys -> `project.journeys` (`works|partial|broken|unverified`). Walk lenses on journeys first via bounded `read` + `Promise.all`; record strengths; re-open cited ranges to verify. In 3b, pick 2-6 deepening candidates + `architecture.top` using `module/interface/depth/seam/adapter/leverage/locality` vocabulary and dependency categories.
- **4. Agent eval (`agent-eval.md`):** Skip under `--quick`. If the project is an MCP server, run `mcpeval` >= 0.6.0 on an already-built MCP binary. For other agentic projects (SDK, tools, plugin/skill, loop), use the project's eval suite, the private `claude plugin eval` invocation in `agent-eval.md`, or inspection. Do not run `mcpeval` without an MCP server. If the project is not agentic, omit.
- **5. Score, issues & 5b. gaps/features (`scoring.md`, `issues.md`, `audit-schema.md`, `features.md`):** Score 0-10 from findings; apply weighted average + caps (P0 <= 4.0, broken journey <= 5.0, P1 `security` <= 6.0); write `$audit_run_dir/audit.json`. Set `method.partial: true` under `--quick`. Issues: P0-P4 tagged `security|bug|gap|perf|tests|arch|debt|agent` with graph-scoped contracts and HEAD-failing tests. List functional gaps and 3-8 features (`Now|Next|Later`, size, contract); neither moves score.
- **6. Research (`--research`, `research.md`):** Skip under `--quick`, even when `--research` is set. Cited competitors/moats; never moves code score.
- **7. Roadmap (`roadmap.md`):** Risk-ordered phases of reviewable PRs in `$audit_run_dir/plan.md` to 10/10 (or `roadmap.ceiling`).
- **8. Report:** Run `python3 "$skill_dir/scripts/render_report.py" "$audit_run_dir/audit.json" --out "$audit_run_dir/report.html"`. Add `--previous "$previous_audit"` when preflight returned a prior audit. Reply with score, journeys, top 3 findings, P0/P1 count, top candidate, gaps, `Now` features, report path; stop unless `--execute`.
- **9. Execution (`--execute`, `execution.md`, `pr-and-ci.md`):**
  - **Host-agnostic `spec-workflow` handoff:** Create clean worktree (`git worktree add <wt> -b audit/<slug> <default-branch>`), exclude `.specs/` in `$(git -C <wt> rev-parse --path-format=absolute --git-path info/exclude)`, run `spec_cli.py --repo-root <wt> init "$audit_run_dir/plan.md"` (or `--analysis <slice-analysis.md>`), then `sync-state`, `validate`, `lanes`, `gate --stage pre-dispatch`, `track`, `review`, `gate --stage pre-pr|done`.
  - **Optional Claude adapter:** `Workflow({name: "repo-audit:audit-execute", args})`; needs chain-cost approval `max(400k, 3x buildCap)`.
  - **Guardrails:** Check host/reviewer first; no plan no build (2 rejections -> user); zero open/deferred findings; 1-worker pilot then sequential graph-first briefs; `light` read-only only; slice fmt/lint/tests once (no full suite/build); 1 review pass; stop at commit/PR (no CI watching); facts-only PRs, zero AI attribution.

## References (`references/`)
`graph.md` | `lenses.md` | `architecture.md` | `agent-eval.md` | `scoring.md` | `issues.md` | `features.md` | `audit-schema.md` | `research.md` | `roadmap.md` | `execution.md` | `models.md` | `pr-and-ci.md`
