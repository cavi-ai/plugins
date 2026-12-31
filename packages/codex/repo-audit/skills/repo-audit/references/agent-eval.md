# Agent evaluation

## Detection
Project is agentic if it has an MCP server (SDK import, `tools/list`, `mcpServers` launch entry), agent SDK usage, model tool/function definitions, a plugin/skill/hook package, or an agent loop. Check graph and manifests, not just README. Record surface and path; if none, omit the `agent` dimension.

## MCP server (`mcpeval`)
Find the launch command in the repo (`package.json` bin, `Cargo.toml` bin, README, `mcp-eval.manifest.json`). If the server is unbuilt, score by inspection and state so.

For an already-built server, check the installed `mcpeval` against the npm `latest` tag. Set `REPO_AUDIT_SKIP_VERSION_CHECK=1` to skip the registry lookup.
```sh
python3 "$skill_dir/scripts/preflight.py" --mcpeval
```
If `installed` is false or `update_available` is true, stop and ask user approval to install or update (`npm install --global @cavi-ai/mcp-eval@latest`, `cargo install mcpeval --locked`, or `brew install cavi-ai/tap/mcpeval`). If the registry lookup fails, rerun preflight before scoring. Run the evaluation when `ok` is true. Record `active.version` in `audit.json` and report any `stale_copies`.

Use the absolute `audit_run_dir` from the verified Stage 0 preflight for both outputs.
```sh
mcpeval score --server <name> --format json -- <server cmd> > "$audit_run_dir/mcpeval.score.json"
# If mcp-eval.manifest.json exists, also run the gate:
mcpeval probe --server <name> --manifest mcp-eval.manifest.json --format json -- <server cmd> > "$audit_run_dir/mcpeval.report.json"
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
Use the project's eval suite, then an available evaluation runner, then a small scenario set against the real entry point. Name the runner used. Store outputs in the verified Stage 0 `audit_run_dir` and use only tools the operator has granted. If private output or required grants are unavailable, score by inspection ("by inspection, not measured").

Always inspect: tool descriptions/schemas (typed, described params, safety hints); error honesty (cause + retryability); context cost (catalog/response size, pagination); prompt/instruction hygiene & output injection exposure; multi-step determinism and recoverability.

## Agent score (0-10)
- MCP measured: `0.7 * readiness / 10 + 0.3 * design` (manifest gate failure caps at 6).
- Other measured: harness pass rate (0-10) blended identically.
- Inspection only: `design` score, capped at 7.
