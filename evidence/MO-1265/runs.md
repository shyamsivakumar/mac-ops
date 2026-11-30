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
