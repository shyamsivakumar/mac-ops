# MO-1408 Empirical Proof Runs

## 1. Red proof on base (`origin/mo-attempt-end`, `ddba6bf7`)

Command:
```sh
python3 -m unittest tests.test_ticket_spec_proof
```

Output (exit 1):
```text
E
======================================================================
ERROR: test_ticket_spec_proof (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_ticket_spec_proof
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_ticket_spec_proof'

Ran 1 test in 0.000s

FAILED (errors=1)
```

## 2. Green proof (unit, failure paths, seeded exact-count proof, replay proof)

Command:
```sh
python3 -m unittest -v tests.test_ticket_spec_proof
```

Output (exit 0):
```text
test_last_two_months_calendar_boundaries (tests.test_ticket_spec_proof.InvariantCheckCliTests) ... ok
test_partial_failure_missing_file_reports_error_and_checks_readable (tests.test_ticket_spec_proof.InvariantCheckCliTests) ... ok
test_unreadable_lines_counted_and_skipped_multi_file_and_readonly (tests.test_ticket_spec_proof.InvariantCheckCliTests) ... ok
test_clean_traces_and_attempt_ended_between_starts (tests.test_ticket_spec_proof.TicketSpecUnitTests) ... ok
test_each_invariant_fires_on_violation (tests.test_ticket_spec_proof.TicketSpecUnitTests) ... ok
test_malformed_shapes_and_huge_or_nonfinite_timestamps_never_crash (tests.test_ticket_spec_proof.TicketSpecUnitTests) ... ok
test_post_attempt_end_replay_clears_i0_and_i4 (tests.test_ticket_spec_proof.TicketSpecUnitTests) ... ok
test_pr_normalization_pass_before_queue_and_repeat_merge (tests.test_ticket_spec_proof.TicketSpecUnitTests) ... ok
test_seeded_violations_exact_counts (tests.test_ticket_spec_proof.TicketSpecUnitTests) ... ok
test_spec_data_and_purity (tests.test_ticket_spec_proof.TicketSpecUnitTests) ... ok

----------------------------------------------------------------------
Ran 10 tests in 0.160s

OK
```

## 3. Real journal run (`~/.local/state/coordinator/journal/events-2026-1[12].jsonl`)

Command:
```sh
coordinator/bin/invariant_check
```

Output (exit 0):
```text
events: 41085  skipped: 0  violations: 1115
I0    377  merge outside the state machine
    e.g. 2026-11-21T16:08Z shyamsivakumar/mac-ops pr#801 acb06d87
    e.g. 2026-11-21T16:08Z shyamsivakumar/mac-ops pr#799 a17a7ce0
I1      1  merge without a PASS verdict on the merged head
    e.g. 2026-11-29T22:25Z shyamsivakumar/alpha-agent pr#362 0bc003c8
I2     98  verdict lands on a stale head
    e.g. 2026-11-21T18:44Z shyamsivakumar/strategy-replay-workbench pr#1601 5c27ca0e
    e.g. 2026-11-23T23:52Z shyamsivakumar/strategy-replay-workbench pr#2301 42b59eb8
I3      1  ticket restarted after close or abandon
    e.g. 2026-11-25T14:18Z shyamsivakumar/tunerise #114
I4    505  ticket started twice without attempt_ended
    e.g. 2026-11-22T00:11Z shyamsivakumar/strategy-replay-workbench #1415
    e.g. 2026-11-22T00:13Z shyamsivakumar/strategy-replay-workbench #1632
I6    133  ticket closed before the lane saw its merge
    e.g. 2026-11-22T16:23Z shyamsivakumar/mac-ops #855 pr#857 78d5494d
    e.g. 2026-11-23T04:06Z shyamsivakumar/mac-ops #854 pr#856 41890f0e
```

## 4. Post-ATTEMPT-END replay run (`evidence/MO-1404/replay.py`)

Command:
```sh
python3 -c '
import glob, json, os, subprocess, sys, tempfile
sys.path.insert(0, "evidence/MO-1404")
import replay
files = sorted(glob.glob(os.path.expanduser("~/.local/state/coordinator/journal/events-2026-1[12].jsonl")))
after = replay.replay(replay.load(files))
with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as tf:
    for row in after:
        tf.write(json.dumps(row) + "\n")
    p = tf.name
try:
    subprocess.run(["coordinator/bin/invariant_check", p], check=True)
finally:
    os.unlink(p)
'
```

Output (exit 0):
```text
events: 41844  skipped: 0  violations: 394
I0      0  merge outside the state machine
I1    281  merge without a PASS verdict on the merged head
    e.g. 2026-11-21T16:08Z shyamsivakumar/mac-ops pr#801 acb06d87
    e.g. 2026-11-21T16:08Z shyamsivakumar/mac-ops pr#799 a17a7ce0
I2     98  verdict lands on a stale head
    e.g. 2026-11-21T18:44Z shyamsivakumar/strategy-replay-workbench pr#1601 5c27ca0e
    e.g. 2026-11-23T23:52Z shyamsivakumar/strategy-replay-workbench pr#2301 42b59eb8
I3      1  ticket restarted after close or abandon
    e.g. 2026-11-25T14:18Z shyamsivakumar/tunerise #114
I4      0  ticket started twice without attempt_ended
I6     14  ticket closed before the lane saw its merge
    e.g. 2026-11-25T22:39Z shyamsivakumar/mac-ops #524 pr#12 bbbbbbbb
    e.g. 2026-11-30T16:33Z shyamsivakumar/mac-ops #10 pr#20 aaaaaaaa
```

Post-ATTEMPT-END replay invariants: `I0 = 0` (merges outside the state machine), `I4 = 0` (leaked / double attempts), and `I6` drops from 133 to 14; `I1` becomes 281 because the 280 historical outside-lane merges that lacked a PASS verdict on the merged head are now recorded as `merged` (`via=outside_lane`) inside the state machine.
