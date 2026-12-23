# Agent evaluation

## Detection
Project is agentic if it has an MCP server (SDK import, `tools/list`, `mcpServers` launch entry), agent SDK usage, model tool/function definitions, a plugin/skill/hook package, or an agent loop. Check graph and manifests, not just README. Record surface and path; if none, omit the `agent` dimension.

## MCP server (`mcpeval`)
Requires `mcpeval` >= 0.6.0. Verify first:
```sh
mcpeval --version          # must be >= 0.6.0
command -v -a mcpeval      # report stale copies if >1 path
```
If older or missing, stop and ask user approval to install (`npm install --global @cavi-ai/mcp-eval`, `cargo install mcpeval --locked`, or `brew install cavi-ai/tap/mcpeval`). Never report a score from an older binary.

Find launch command from repo (`package.json` bin, `Cargo.toml` bin, README, `mcp-eval.manifest.json`). Run against an already-built binary; if unbuilt, score by inspection and state so.
```sh
mcpeval score --server <name> --format json -- <server cmd> > mcpeval.score.json
# If mcp-eval.manifest.json exists, also run the gate:
mcpeval probe --server <name> --manifest mcp-eval.manifest.json --format json -- <server cmd> > mcpeval.report.json
```
Use `--url <endpoint>` instead of `-- <server cmd>` for Streamable HTTP.

Rules:
- Read-only by default; never pass `--allow-mutation`.
- Pass `--confirm-read-only` only after reading unannotated tools or user confirmation; otherwise note untested coverage penalty.
- For credentialed/live servers, ask for a sandbox; never target production.
- Exit codes: 0 pass, 1 failed case, 2 usage error, 3 incomplete (report unmeasured, not zero).
- Run `mcpeval explain <reason>` for lost points and convert into `agent`-tagged issues.
- Report readiness (0-100), standard name, area scores, manifest gate result, and lost checks.

## Other agentic projects
Order: repo's own eval suite -> framework harness (e.g., `claude plugin eval`, SDK eval runner) -> small scripted scenario set against real entry point. State harness used; if unrunnable, score by inspection ("by inspection, not measured").

Set `audit_run_dir` to the absolute, project-local `<audit_dir>/<YYYY-MM-DD>/` path and `plugin_dir` to the plugin directory. Verify the audit directory is git-excluded before creating `"$audit_run_dir/plugin-eval"` for the private run.

```sh
claude plugin eval "$plugin_dir" --no-publish \
  --output-dir "$audit_run_dir/plugin-eval" \
  --report "$audit_run_dir/plugin-eval/report.html"
```

For cases that need gated tools, pass the operator's grants through `--allow-tools`. The `audit-output-path` case needs `--allow-tools Bash Write` to run preflight and create the audit artifacts. If the required grants or private output options are unavailable, score by inspection.

Always inspect: tool descriptions/schemas (typed, described params, safety hints); error honesty (cause + retryability); context cost (catalog/response size, pagination); prompt/instruction hygiene & output injection exposure; multi-step determinism and recoverability.

## Agent score (0-10)
- MCP measured: `0.7 * readiness / 10 + 0.3 * design` (manifest gate failure caps at 6).
- Other measured: harness pass rate (0-10) blended identically.
- Inspection only: `design` score, capped at 7.
