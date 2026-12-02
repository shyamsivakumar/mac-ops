# MO-1460 Empirical Proof Runs

## 1. Red on `origin/main` (`e9240292` / `e1aa8442`)

### Proof command red signature
Command:
```sh
python3 -m unittest tests.test_invariant_check_cli
```

Output (exit 1):
```text
E
======================================================================
ERROR: test_invariant_check_cli (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_invariant_check_cli
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_invariant_check_cli'

----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

### Deeply nested JSON line crash on `origin/main`
Command:
```sh
python3 -c '
import subprocess, sys, tempfile
with tempfile.NamedTemporaryFile("w", suffix=".jsonl") as f:
    f.write("[" * 2000 + "]" * 2000 + "\n")
    f.flush()
    r = subprocess.run([sys.executable, "coordinator/bin/invariant_check", f.name], capture_output=True, text=True)
    print("rc:", r.returncode)
    print(r.stderr.splitlines()[-1])
'
```

Output on `origin/main` (exit 1, crash):
```text
rc: 1
RecursionError: maximum recursion depth exceeded while decoding a JSON array from a unicode string
```

## 2. Green CLI proof on branch

Command:
```sh
python3 -m unittest -v tests.test_invariant_check_cli
```

Output (exit 0):
```text
test_clean_attempt_ended_and_individual_invariants (tests.test_invariant_check_cli.InvariantCheckCliTests) ... ok
test_missing_dir_partial_failure_and_replay_zeroes (tests.test_invariant_check_cli.InvariantCheckCliTests) ... ok
test_seeded_exact_counts_and_two_month_dir (tests.test_invariant_check_cli.InvariantCheckCliTests) ... ok
test_unreadable_and_deeply_nested_lines_skipped_readonly (tests.test_invariant_check_cli.InvariantCheckCliTests) ... ok

----------------------------------------------------------------------
Ran 4 tests in 0.786s

OK
```

## 3. Real journal run (`~/.local/state/coordinator/journal/events-2026-1[12].jsonl`)

Command:
```sh
coordinator/bin/invariant_check
```

Output (exit 0):
```text
events: 42786  skipped: 0  violations: 1145
I0    395  merge outside the state machine
    e.g. 2026-11-21T16:08Z shyamsivakumar/mac-ops pr#801 acb06d87
    e.g. 2026-11-21T16:08Z shyamsivakumar/mac-ops pr#799 a17a7ce0
I1      1  merge without a PASS verdict on the merged head
    e.g. 2026-11-29T22:25Z shyamsivakumar/alpha-agent pr#362 0bc003c8
I2    108  verdict lands on a stale head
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
events: 43547  skipped: 0  violations: 415
I0      0  merge outside the state machine
I1    292  merge without a PASS verdict on the merged head
    e.g. 2026-11-21T16:08Z shyamsivakumar/mac-ops pr#801 acb06d87
    e.g. 2026-11-21T16:08Z shyamsivakumar/mac-ops pr#799 a17a7ce0
I2    108  verdict lands on a stale head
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
