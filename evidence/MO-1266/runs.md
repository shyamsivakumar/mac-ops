# Proof runs for #1266 (MO-1425)

## Red (origin/main `81f5e626`)
`AssertionError: confirmed missing gate thread was not requeued`

## Green (branch)
`PROOF OK` from the ticket proof command.

Also: `python3 -m unittest tests.test_gatekeep_retry_limit tests.test_coordq_rate_limit` — 34 OK.
