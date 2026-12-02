# MO-1449 · Proof Runs (`test_verify_fix_wired_proof`)

Proof command:
```
python3 -m unittest tests.test_verify_fix_wired_proof
```

## Red on `origin/main` (`431846e7dfee2044a7f76800f156e8897c1b14d6`)

```
E
======================================================================
ERROR: test_verify_fix_wired_proof (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_verify_fix_wired_proof
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_verify_fix_wired_proof'

----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
EXIT=1
```

## Green on branch (`mo1449-verify-fix-wiring`)

```
test_fixed_ticket_journaled_and_left_closed_once ... ok
test_not_fixed_reopened_once_with_numbers_no_reopen_loop ... ok
test_run_pass_multi_repo_tickets_and_dry_run_writes_nothing ... ok
test_self_review_guards_empty_fault_non_dict_journal_key_and_repo_scope ... ok
test_settle_merged_prs_records_merged_at_for_verify_fix ... ok
test_ticket_without_fault_line_is_skipped ... ok
test_too_early_never_reopens_and_retries_on_mid_wait_state_change ... ok
test_verify_fix_error_journaled_and_partial_failure_isolates_tickets ... ok

----------------------------------------------------------------------
Ran 8 tests in 3.149s

OK
```
