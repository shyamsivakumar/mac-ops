# MO-1415 Real Journal Sample & Empirical Proof

## Real journal run

Executed against the live journal (`~/.local/state/coordinator/journal`) and provider block file (`~/Code/coordinator/queue/providers-blocked.json`) with no `gh` or model calls:

Command:
```sh
python3 coordinator/bin/status_line.py
```

Output (wall time: `0.188s`, well under the 2 s bar):
```text
merges=77 gate=1 round_cap=14 stalled=31 blocked=5 waiting_shyam=closed-not-planned-AT-637(37m) unreadable=0
```

Command (`--json`):
```sh
python3 coordinator/bin/status_line.py --json
```

Output (wall time: `0.187s`):
```json
{"blocked_providers": 5, "merges": 77, "oldest_waiting_on_shyam": {"age_minutes": 37, "id": "closed-not-planned-AT-637"}, "open_prs_at_gate": 1, "round_cap_prs": 14, "stalled_attempts": 31, "unreadable_lines": 0}
```

## Red / Green proof (`python3 -m unittest tests.test_status_line_proof`)

### Red on `origin/main` (`02310d6a898863b20cbc2f3c127b4e3588c30bc6`)
```text
ERROR: test_status_line_proof (unittest.loader._FailedTest)
ModuleNotFoundError: No module named 'tests.test_status_line_proof'
Ran 1 test in 0.000s
FAILED (errors=1)
```

### Green on branch `mo1415-status-line`
```text
test_bad_inputs_counted_never_fatal_and_bad_cli_exits_nonzero (tests.test_status_line_proof.StatusLineProofTest) ... ok
test_empty_and_missing_journal_print_zeros (tests.test_status_line_proof.StatusLineProofTest) ... ok
test_hand_built_journal_all_fields_and_json_parity (tests.test_status_line_proof.StatusLineProofTest) ... ok
test_mid_wait_state_changes (tests.test_status_line_proof.StatusLineProofTest) ... ok
test_no_writes_no_gh_no_model_and_fast_on_large_journal (tests.test_status_line_proof.StatusLineProofTest) ... ok
test_partial_failure_unreadable_file_and_multi_month_span (tests.test_status_line_proof.StatusLineProofTest) ... ok

Ran 6 tests in 0.278s
OK
```
