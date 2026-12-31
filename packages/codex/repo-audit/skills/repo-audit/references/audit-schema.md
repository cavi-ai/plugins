# audit.json

`scripts/render_report.py` renders this schema deterministically (unknown keys ignored; missing optional sections omitted).

```json
{
  "schema": "repo-audit/v1",
  "repo": {"name": "owner/name", "path": "/abs/path", "head": "sha", "branch": "main",
           "owned": true, "date": "YYYY-MM-DD"},
  "method": {"graph": "code-review-graph 2.3.7, 938 nodes, built at HEAD",
             "partial": false, "notes": ["..."]},
  "summary": "2-4 sentences: purpose, state, main risk.",
  "project": {"purpose": "What it is for and who uses it.",
              "journeys": [{"name": "Export inventory as CSV", "entry": "src/tools/export.ts:12",
                            "status": "works | partial | broken | unverified",
                            "evidence": "Traced to file write; no stub on path.",
                            "issues": ["RA-001"]}]},
  "score": {"overall": 7.2, "cap": null,
            "dimensions": [{"key": "architecture", "name": "Architecture and design",
                            "score": 8, "weight": 15, "basis": "inspected",
                            "rationale": "...", "issues": ["RA-003"],
                            "to_ten": "Close RA-003, RA-011."}]},
  "strengths": [{"title": "...", "evidence": "src/x.rs:10", "detail": "..."}],
  "key_findings": [{"title": "...", "detail": "...", "issues": ["RA-001"]}],
  "issues": [{"...": "see issues.md, each with task contract"}],
  "architecture": {"top": "AR-001", "why": "One sentence.",
                   "candidates": [{"...": "see architecture.md, each with task contract"}]},
  "product": {"gaps": [{"...": "see features.md"}],
              "features": [{"...": "see features.md"}]},
  "agent": {"surface": "MCP server (src/server.rs)", "harness": "mcpeval <version>",
            "standard": "mcpeval-standard/2", "readiness": 91, "gate": "25/25",
            "areas": [{"name": "protocol", "score": 100}], "score": 8.4,
            "basis": "measured", "notes": ["..."]},
  "research": {"competitors": [{"name": "...", "url": "...", "summary": "..."}],
               "they_have": [{"feature": "...", "who": ["..."], "note": "..."}],
               "we_have": [{"feature": "...", "note": "..."}],
               "gaps": ["..."], "moats": ["..."], "sources": [{"title": "...", "url": "..."}]},
  "roadmap": {"target": 10,
              "phases": [{"id": "phase-1", "title": "Stop the bleeding", "goal": "...",
                          "expected_score": 6.5,
                          "prs": [{"id": "PR-1.1", "title": "...", "closes": ["RA-001", "AR-002", "FT-001"],
                                   "scope": ["src/run.py"], "acceptance": ["..."],
                                   "model": "deep", "effort": "S", "depends_on": []}]}],
              "ceiling": null}
}
```

- `project.journeys`: 3-8 core journeys (`lenses.md`); use `unverified` if not read end to end. Dimension keys match `scoring.md`, including `cicd`.
- `key_findings`: 3-6 findings explaining the score. Omit `agent` and `research` when inapplicable. `roadmap.ceiling`: reason string if any dimension cannot reach 10, else `null`.
- `architecture`: 2-6 candidates + `top`. `product.gaps` / `product.features` (3-8). Every item in `issues`, `architecture.candidates`, `product.gaps`, `product.features` carries a `task` contract (`issues.md`); PR `closes` may reference any of their IDs.
