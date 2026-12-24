# Model routing

Offer a tier recommendation with rationale; the user's choice wins. This plugin pins **no model IDs**—roles name host-neutral tiers resolved by the host or user config.

## Tiers
| Tier | Used for |
| --- | --- |
| `deep` | plan author/executor, verification, delivery, cross-cutting or judgment-heavy tasks |
| `adversarial` | plan validator; strongest available model, distinct from plan author when host supports it |
| `standard` | well-specified code, tests from clear spec, mechanical refactors, docs, review-log transcription |
| `light` | read-only lookups & verbatim transcription only; never edits, designs, reviews, or decides |

## Roles & worker tier
| Role | Tier | Notes |
| --- | --- | --- |
| Plan author & executor | `deep` | plans, briefs workers, monitors, integrates |
| Plan validator | `adversarial` | validates plan vs spec; writes no code |
| Workers | per task below | |
| Final reviewer | user's choice of `adversarial`, `deep`, or a reviewer supplied by an adapter | must differ from diff author |

- **`deep` worker:** cross-cutting (>~5 files with shared state), concurrency, security fix, design judgment, unclear root cause, ambiguous acceptance, or after 1 `standard` failure.
- **`standard` worker:** clear design in plan, few files, tests from spec, mechanical refactor, docs.
- **`light` worker:** lookups and verbatim transcription ONLY—never design, code/edit, review, decide, or summarize findings for decisions.

## Spend
Name the tier on every call. Use the selected host or reviewer adapter to resolve it. Run adversarial review or an external review only when explicitly requested. Quote full slice chain cost before starting.
