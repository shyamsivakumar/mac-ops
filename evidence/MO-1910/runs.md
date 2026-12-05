# MO-1910 Empirical Proof Runs

## 1. Red proof on `origin/main` (`2a69bd5ee8067243a66958a306baed3b5a951844`)

Command:
```
python3 -m unittest tests.test_amp_launch_failures
```

Output (exit 1):
```
E
======================================================================
ERROR: test_amp_launch_failures (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_amp_launch_failures
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_amp_launch_failures'

----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## 2. Stderr of a real failing Amp launch

Command:
```
amp --executor orb --model openai/gpt-6.2-sol -x "say ok"
```

Observed binary and output (exit 1):
```
/Users/shyamsivakumar/.local/bin/amp
0.0.1794888033-g050c23 (released 2026-11-17T04:00:33.000Z, 18d ago)
Warning: No Amp project matches the Git remotes in the current directory; running the orb without a repository
Error: Your included Megawatt usage is at its monthly limit, and you need at least $2 in credits to start or resume an orb. To work without an orb, use a runner or the Amp CLI on your own machine.
```

Captured through updated `orb_dispatch.launch("say ok", model="openai/gpt-6.2-sol")`:
```
LaunchRefused 'amp --executor exited 1: Error: Your included Megawatt usage is at its monthly limit, and you need at least $2 in credits to start or resume an orb. To work without an orb, use a runner' no_thread= True ambiguous= False
```

Observed live coordinator drop rows before this fix (`coordq logs dispatch`):
```
2026-12-05 09:32:25 FAILED #21207 attempt 1: amp --executor exited 1
2026-12-05 09:32:30 FAILED #21207 attempt 2: runner job has no registered thread
2026-12-05 09:32:35 FAILED #21207 attempt 3: runner job has no registered thread
2026-12-05 09:32:35 DROPPED #21207 after 3 attempts: runner job has no registered thread
2026-12-05 11:14:42 DROPPED #21241 after 3 attempts: amp --executor exited 1
2026-12-05 11:16:10 DROPPED #21243 after 3 attempts: amp --executor exited 1
2026-12-05 19:37:38 DROPPED #21246 after 3 attempts: amp --executor exited 1
```

## 3. Green proof on branch head

Command:
```
python3 -m unittest -v tests.test_amp_launch_failures
```

Output (exit 0):
```
test_bad_inputs_redaction_brief_scrubbing_and_flag_rollback (tests.test_amp_launch_failures.AmpLaunchFailureTests) ... ok
test_executor_failure_falls_back_to_next_model_for_fix_and_review (tests.test_amp_launch_failures.AmpLaunchFailureTests) ... ok
test_fake_executor_exit_1_records_every_stderr_in_drop_row (tests.test_amp_launch_failures.AmpLaunchFailureTests) ... ok
test_good_launch_is_unchanged_and_idempotent (tests.test_amp_launch_failures.AmpLaunchFailureTests) ... ok
test_missing_thread_registration_retries_once_then_falls_back (tests.test_amp_launch_failures.AmpLaunchFailureTests) ... ok
test_no_duplicate_launch_on_inflight_receipt_or_ambiguous_failure (tests.test_amp_launch_failures.AmpLaunchFailureTests) ... ok
test_real_megawatt_warning_and_error_stderr_fits_in_drop_row (tests.test_amp_launch_failures.AmpLaunchFailureTests) ... ok

----------------------------------------------------------------------
Ran 7 tests in 1.491s

OK
```
