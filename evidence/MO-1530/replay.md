# MO-1530 launch refusal proof

## Red and green

Command: `python3 -m unittest tests.test_route_never_breaks_proof`

Base `88bcad04b2dfc0cd9324c497ec561bae4e4aab10`, with the new test module copied into a detached checkout:

```text
AttributeError: module 'coordq_route_proof' has no attribute 'route'
AssertionError: Lists differ: ['router', 'cursor', 'terra'] != ['router', 'cursor', 'terra', 'sonnet', 'carbon']
AssertionError: Lists differ: ['router', 'router'] != ['router', 'cursor']
Ran 5 tests
FAILED (failures=3, errors=1)
```

On the branch, the same command returns `Ran 5 tests` and `OK`. The test takes the delay from a December 2 Morph refusal format and uses fake launch replies against the real queue and provider block store.

| Fixture | Result |
| --- | --- |
| Four refusals with a fifth route available | Morph router, Cursor, Terra and Sonnet refuse. Carbon starts. Zero dropped items. |
| Every route refused | The same item stays queued at 0 attempts. Zero launches before the reset. The Morph router starts at the reset. |
| A preceding launch refuses | The completed send runs once. The preceding launch moves from Morph router to Cursor. The final send runs once. |
| Invalid project ID | The failure still consumes the normal three attempts. |
| HTTP 429 header | An absolute reset is accepted. A malformed reset and a header attached to HTTP 400 are ignored. |

## December 2 records

`coordq logs dispatch --since 2d --grep 'FAILED #[0-9]+|DROPPED #[0-9]+|build retry #[0-9]+|429|daily (usage )?limit' --tail 1200` exposed two December 2 lines containing 429. Neither matched a dispatch item or recorded a destination. The redacted journal command exposes selected error events and omits gate selections and launch attempts. The row-by-row historical replay and gate simulation are unverified.

## Catalog check

`python3 -m unittest tests.test_capacity_15_agents tests.test_gate_reviewer_astra` passed all 13 tests on base. An in-memory copy of the catalog with all 12 `maxConcurrent` keys removed produced `FAILED (failures=1, errors=2)` in `tests.test_capacity_15_agents`. Two tests raised `KeyError: 'maxConcurrent'` and one compared a sum of 0 against a required 15. The current gate tests also require the Astra and Opus list and assert no alternate when those entries are blocked. Existing tests and the catalog were left as they were for this partial change.
