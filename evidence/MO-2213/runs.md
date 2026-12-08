# MO-2144 / #2213 Proof Runs & Offline Replay Parity

## 1. Red on `origin/main` (`f95de90c99b455214b94821d7904f6903851e638`)

### Proof command on `origin/main`
```
$ python3 -m unittest tests.test_v2_runner_port_proof
ModuleNotFoundError: No module named 'tests.test_v2_runner_port_proof'
Ran 1 test in 0.000s
FAILED (errors=1)
```

### Offline replay baseline on `origin/main` (2026-12-07 journal, frozen `--until 1796687600 --now 1796687600`)
```
$ python3 coordinator/v2/tick.py --dry-run --offline-replay --journal ~/.local/state/coordinator/journal/events-2026-12.jsonl --since 1796601600 --until 1796687600 --now 1796687600 --json
rc=0 actions=81 counts={'t3_settle': 7, 'journal_event': 14, 't3_launch': 29, 'gh_label': 29, 'board_sync': 2} unknown=34
actions_sha256=cfe15812b3decdd631e7af80705862c6f93b5ada7b7c5ad4ea772d3fc61c4d51

$ python3 coordinator/v2/tick.py --dry-run --offline-replay --journal ~/.local/state/coordinator/journal/events-2026-12.jsonl --until 1796687600 --now 1796687600 --json
rc=0 actions=1274 counts={'journal_event': 277, 'gh_merge': 21, 'gh_comment': 4, 'gh_close': 38, 't3_settle': 689, 'claim_release': 40, 't3_launch': 114, 'gh_label': 89, 'board_sync': 2} unknown=1
actions_sha256=a9572a7a7a60373b38fd87b2543f1221e986af74714cf5e2853508fa7ece096b
```

## 2. Green on branch (`mo2213-v2-runner-port`)

### Proof command
```
$ python3 -m unittest -v tests.test_v2_runner_port_proof
test_adapter_error_marks_job_failed_in_journal_and_tick_keeps_running (tests.test_v2_runner_port_proof.V2RunnerPortProofTests) ... ok
test_fake_runner_receives_start_send_stop_and_job_ended_reaches_journal (tests.test_v2_runner_port_proof.V2RunnerPortProofTests) ... ok
test_models_json_runner_field_and_default_t3 (tests.test_v2_runner_port_proof.V2RunnerPortProofTests) ... ok
test_t3_adapter_wraps_five_calls_and_fail_closed_list (tests.test_v2_runner_port_proof.V2RunnerPortProofTests) ... ok
test_tick_has_no_direct_t3_thread_calls_and_port_is_pure (tests.test_v2_runner_port_proof.V2RunnerPortProofTests) ... ok

----------------------------------------------------------------------
Ran 5 tests in 0.234s

OK
```

### Byte-identical offline replay comparison (before vs after)
```
2026-12-07 window: byte_identical=True len=81 counts_match=True sha256=cfe15812b3decdd631e7af80705862c6f93b5ada7b7c5ad4ea772d3fc61c4d51
full Dec through 12-07: byte_identical=True len=1274 counts_match=True sha256=a9572a7a7a60373b38fd87b2543f1221e986af74714cf5e2853508fa7ece096b
```

### Live dry-run ticks through T3Runner (two consecutive runs)
```
RUN1: elapsed=12.3191s failed=0 unknown=1 error=None counts={'t3_settle': 3}
RUN2: elapsed=11.7909s failed=0 unknown=1 error=None counts={'t3_settle': 3}
IDEMPOTENT: True len=3
```
(The 1 unknown is the pre-existing `owner_grace_expired` row at `events-2026-12.jsonl:45121`.)

### Direct `t3_thread_*` check
```
$ grep -n "t3_thread_" coordinator/v2/tick.py
(0 matches)
```
