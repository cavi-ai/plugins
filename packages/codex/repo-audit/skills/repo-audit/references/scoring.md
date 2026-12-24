# Scoring

Compute scores from verified findings, never chosen first and rationalized later.

## Dimensions & weights
| Key | Dimension | Weight |
| --- | --- | --- |
| `delivery` | Delivery: does what it claims | 20 |
| `correctness` | Correctness and reliability | 20 |
| `architecture` | Architecture and design | 15 |
| `security` | Security of the product | 10 |
| `performance` | Performance, memory, algorithms | 10 |
| `tests` | Tests of the core journeys | 10 |
| `maintainability` | Maintainability and duplication | 10 |
| `cicd` | CI/CD efficiency and correctness | 15 |
| `agent` | Agent readiness (agentic projects only) | 15 |

`overall = sum(score * weight) / sum(scored weights)` (1 decimal). Unassessed dimensions are `null` with a reason (excluded from sum; never guessed). Under `--quick`, set `method.partial: true`.

## Anchors (per dimension)
| Score | Meaning |
| --- | --- |
| 10 | No open P0-P3 in dimension; only taste remains |
| 8-9 | Solid; a few P2/P3, none on core journeys |
| 6-7 | Works with real gaps: P2s on core journeys or 1 contained P1 |
| 4-5 | Several P1s, or structural weakness slowing every change |
| 2-3 | Unreliable or unsafe in normal use |
| 0-1 | Absent or broken |

Each dimension records: `score`, one-line `rationale`, `issues` that lowered it, and `to_ten` (exact issues whose closure reaches 10).

## Overall caps (applied after weighted average; report binding cap)
| Condition | Overall cap |
| --- | --- |
| Any open P0 | 4.0 |
| A core journey does not work end to end | 5.0 |
| Any open P1 tagged `security` | 6.0 |
| Any open P1 tagged `cicd` | 6.0 |

## Honesty rules
- 10 is reachable, never withheld by habit, never granted with an open P0-P3 in that dimension.
- Never round up for effort or down for style.
- Mark each dimension `measured` or `inspected` (measured beats inspected).
- Barely read code -> `null`, not 9.
- When a previous audit exists, show deltas and what moved them.
