# MO-1408 Empirical Proof Runs

## 1. Unit, seeded, and CLI proof

Command:
```sh
python3 -m unittest -v tests.test_ticket_spec_proof
```

Output (exit 0):
```text
test_partial_failure_missing_file_and_replay_zeroes (tests.test_ticket_spec_proof.InvariantCheckCliProofTests) ... ok
test_two_month_utc_boundaries (tests.test_ticket_spec_proof.InvariantCheckCliProofTests) ... ok
test_unreadable_lines_skipped_strict_json_and_readonly (tests.test_ticket_spec_proof.InvariantCheckCliProofTests) ... ok
test_clean_attempt_ended_purity_and_edge_cases (tests.test_ticket_spec_proof.TicketSpecProofTests) ... ok
test_each_invariant_fires_individually (tests.test_ticket_spec_proof.TicketSpecProofTests) ... ok
test_seeded_violations_exact_counts (tests.test_ticket_spec_proof.TicketSpecProofTests) ... ok

----------------------------------------------------------------------
Ran 6 tests in 0.40s

OK
```

## 2. Real journal run (`~/.local/state/coordinator/journal/events-2026-1[12].jsonl`)

Command:
```sh
coordinator/bin/invariant_check
```

Output (exit 0):
```text
events: 41923  skipped: 0  violations: 1129
I0    386  merge outside the state machine
    e.g. 2026-11-21T16:08Z shyamsivakumar/mac-ops pr#801 acb06d87
    e.g. 2026-11-21T16:08Z shyamsivakumar/mac-ops pr#799 a17a7ce0
I1      1  merge without a PASS verdict on the merged head
    e.g. 2026-11-29T22:25Z shyamsivakumar/alpha-agent pr#362 0bc003c8
I2    101  verdict lands on a stale head
    e.g. 2026-11-21T18:44Z shyamsivakumar/strategy-replay-workbench pr#1601 5c27ca0e
    e.g. 2026-11-23T23:52Z shyamsivakumar/strategy-replay-workbench pr#2301 42b59eb8
I3      1  ticket restarted after close or abandon
    e.g. 2026-11-25T14:18Z shyamsivakumar/tunerise #114
I4    507  ticket started twice without attempt_ended
    e.g. 2026-11-22T00:11Z shyamsivakumar/strategy-replay-workbench #1415
    e.g. 2026-11-22T00:13Z shyamsivakumar/strategy-replay-workbench #1632
I6    133  ticket closed before the lane saw its merge
    e.g. 2026-11-22T16:23Z shyamsivakumar/mac-ops #855 pr#857 78d5494d
    e.g. 2026-11-23T04:06Z shyamsivakumar/mac-ops #854 pr#856 41890f0e
```

## 3. Post-ATTEMPT-END replay run (`evidence/MO-1404/replay.py`)

Command:
```sh
python3 -c '
import glob, json, os, subprocess, sys, tempfile
sys.path.insert(0, "evidence/MO-1404")
import replay
files = sorted(glob.glob(os.path.expanduser("~/.local/state/coordinator/journal/events-2026-1[12].jsonl")))
after = replay.replay(replay.load(files))
with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as tf:
    for r in after:
        tf.write(json.dumps(r) + "\n")
    p = tf.name
try:
    subprocess.run(["coordinator/bin/invariant_check", p], check=True)
finally:
    os.unlink(p)
'
```

Output (exit 0):
```text
events: 42684  skipped: 0  violations: 405
I0      0  merge outside the state machine
I1    289  merge without a PASS verdict on the merged head
    e.g. 2026-11-21T16:08Z shyamsivakumar/mac-ops pr#801 acb06d87
    e.g. 2026-11-21T16:08Z shyamsivakumar/mac-ops pr#799 a17a7ce0
I2    101  verdict lands on a stale head
    e.g. 2026-11-21T18:44Z shyamsivakumar/strategy-replay-workbench pr#1601 5c27ca0e
    e.g. 2026-11-23T23:52Z shyamsivakumar/strategy-replay-workbench pr#2301 42b59eb8
I3      1  ticket restarted after close or abandon
    e.g. 2026-11-25T14:18Z shyamsivakumar/tunerise #114
I4      0  ticket started twice without attempt_ended
I6     14  ticket closed before the lane saw its merge
    e.g. 2026-11-25T22:39Z shyamsivakumar/mac-ops #524 pr#12 bbbbbbbb
    e.g. 2026-11-30T16:33Z shyamsivakumar/mac-ops #10 pr#20 aaaaaaaa
```

Post-ATTEMPT-END replay invariants: `I0 = 0` (merges outside the state machine), `I4 = 0` (leaked / double attempts), and `I6` drops from 133 to 14.
