# Proof runs for #1266 (MO-1425)

## Red (origin/main `81f5e626`)
`AssertionError: confirmed missing gate thread was not requeued`

## Green (branch)
`PROOF OK` from the ticket proof command.

Also: `python3 -m unittest tests.test_gatekeep_retry_limit tests.test_coordq_rate_limit` — 34 OK.

## Astra round 1 (head `33736e1d`)
FAIL: substring `thread_not_found` matched truncated errors; missing-thread
retry ignored receipt `builder_models:<thread>`. Fixed: require structured
`code == thread_not_found`; load builder_models from the receipt like the
dead-gate path.

## Green after structured-code + builder_models fix
`PROOF OK` including truncated-error rejection.

## Astra round 2 (head `3a1badec`)
FAIL: missing-thread with no eligible reviewer set givenUp; empty-items
gate_model fallback also applied to real failed threads. Fixed: missing
path uses gate_model only and continues without givenUp when blocked;
real dead path unchanged.

