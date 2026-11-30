# Proof runs for #1265 (MO-1424)

## Red (origin/main `265b758f`)

`AssertionError: receiptless stranded head was not queued`

## Green (branch)

`PROOF OK` from the ticket proof command.

Also: `python3 -m unittest tests.test_gatekeep_retry_limit` — 27 OK.

## Astra round 3 (head `ce079c5e`)

FAIL: receipts were read before acquiring the queue lock, so a concurrent
dispatch that writes a launch receipt and retires its item could be pruned
as receiptless. Fix: read receipts under the same lock as the queue load.

## Green after lock-order fix

`PROOF OK` + `LOCK ORDER OK` (receipts = read_receipts() under Lock).

## Astra round 1 on re-cut #1271 (head `a7b8a4a3`)
FAIL: expired cooldown marker and malformed `retries` (e.g. `"1"`) were
eligible for prune after gate_state normalized them. Fix: inspect the raw
row for any cooldown/retry/given-up marker before pruning.

## Green after raw-marker fix
`PROOF OK` including expired cooldown and malformed retries preservation.
