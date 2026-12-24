# Issues

## Priority
| P | Meaning | Examples |
| --- | --- | --- |
| P0 | Fix now: active/imminent harm, exploit, data loss, secret leak, broken core journey, main-path crash | Unsanitized shell RCE; migration drops live column |
| P1 | Urgent: serious defect/risk on core journey, or claimed feature broken | Missing auth on route; state-corrupting race; command returns OK doing nothing |
| P2 | Should fix: real contained cost | Second-platform failure; list N+1; duplicated parser |
| P3 | Worth fixing: low impact/likelihood | Dead code; quadratic on small bounded input; opaque error |
| P4 | Optional polish | Naming, minor style |

Priority = impact x likelihood x reach (not effort).

## Tags & record
Primary tag: `security`, `bug`, `gap` (unmet/partial claimed capability), `perf`, `tests`, `arch`, `debt`, `agent`, `cicd`. Add `urgent` to P0/P1 `bug` issues.

```json
{
  "id": "RA-007",
  "priority": "P1",
  "tag": "security",
  "title": "Shell command built from request field",
  "dimension": "security",
  "evidence": [{"file": "src/run.py", "line": 88, "note": "f-string into subprocess, shell=True"}],
  "impact": "Any caller of POST /run can execute commands as the service user.",
  "verified": "Traced request.body.cmd to line 88 through run_job(); no validation.",
  "fix": "Pass argv list, drop shell=True, validate against allowed command set.",
  "effort": "S",
  "confidence": "high",
  "task": {
    "goal": "POST /run executes only allowed commands, without a shell.",
    "scope": ["src/run.py", "tests/test_run.py"],
    "do_not_touch": ["src/api/", "migrations/"],
    "steps": ["Replace f-string with argv list", "Validate cmd against ALLOWED_COMMANDS before run_job()"],
    "failing_test": "tests/test_run.py: POST /run with cmd 'ls; id' returns 400 and runs nothing",
    "acceptance": ["pytest tests/test_run.py exits 0", "new test fails on current HEAD"],
    "decisions": []
  }
}
```
- `id`: `RA-NNN`, stable across re-audits. Unconfirmed -> `confidence: "low"` (max P2) + how to verify. `effort`: S (<1h), M (~1d), L (days). Order by priority, then tag order above.

## Task contract
Required on every issue (`RA-`), deepening candidate (`AR-`), gap (`GP-`), and feature (`FT-`) so an agent can implement without opening the audit:

| Field | Content |
| --- | --- |
| `goal` | One sentence: observable behaviour when done |
| `scope` | Allowed files/dirs from graph impact radius (existing, or marked new under existing dir) |
| `do_not_touch` | Protected paths/behaviours (strengths, public interfaces, data) |
| `steps` | 2-6 ordered concrete steps naming functions and files |
| `failing_test` | Test written first (file, input, real-owner assertion, never mock args); fails on HEAD |
| `acceptance` | Commands + expected exit status on changed code only |
| `decisions` | User-only product/threshold choices; non-empty blocks auto-execution until resolved |

Refactor tasks state "no behaviour change" in `goal`, pin behaviour at the new interface in `failing_test`, and include the touched package's unchanged suite in `acceptance`.

## Not issues
Omit: style preferences without consequence, hypothetical scale without growth evidence, vendored/generated code, hosting account settings, UI branch protection, live CI dashboards, dependency bookkeeping unrelated to CI, and doc housekeeping. CI/CD waste is in scope (`cicd.md`).
