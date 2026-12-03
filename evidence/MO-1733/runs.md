# Queue reader proof

Run `python3 -m unittest tests.test_queue_file_callers_ticket_lane`.

On `origin/main` at `dcc8a191676e2dd865db31d5d323cd77d7b782ad` with the new test module overlaid, the command exits 1. The gate reports no match, and the ticket and lane item readers raise `JSONDecodeError` when the primary is corrupt.

```text
AssertionError: None != 'a gate for this head is already recorded as coordq #8'
AssertionError: None != 'queued as coordq #13'
Ran 7 tests
FAILED (failures=7, errors=9)
```

With the caller changes, the command exits 0.

```text
Ran 7 tests
OK
```

The proof uses temporary queue files. It checks both recorded gate formats, queued gate precedence, ordered attempt filtering, an atomic replacement between reads, a valid empty backup, and refusal when the backup is missing or malformed.
