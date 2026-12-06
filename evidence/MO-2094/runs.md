# Proof runs for MO-2094

## Proof run: red origin/main (589f16892e9ecff697a23a88e3e5faaf9d08b3c2)

```sh
python3 -m unittest tests.test_gate_truncated_verdict_proof
```

```
E
======================================================================
ERROR: test_gate_truncated_verdict_proof (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_gate_truncated_verdict_proof
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_gate_truncated_verdict_proof'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

Exit code: `1` (matches expected red signature `(No module named|ModuleNotFoundError|AttributeError|AssertionError|ImportError)`).

## Proof run: green (branch head)

```sh
python3 -m unittest tests.test_gate_truncated_verdict_proof
```

```
..........
----------------------------------------------------------------------
Ran 10 tests in 0.036s

OK
```

Exit code: `0`.
