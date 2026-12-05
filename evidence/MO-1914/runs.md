# MO-1914 Proof Runs

## 1. Red baseline on `origin/main` (`ada4e0e05efa252bff14caad110be7f93e0fd429`)

Command:
```sh
python3 -m unittest tests.test_incident_filer
```

Output:
```text
E
======================================================================
ERROR: test_incident_filer (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_incident_filer
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_incident_filer'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## 2. Green on branch head

Command:
```sh
python3 -m unittest -v tests.test_incident_filer
```

Output:
```text
test_recorded_payload_dedupes_opens_valid_tickets_and_starts_neon (tests.test_incident_filer.IncidentFilerTests) ... ok
test_unreachable_mid_wait_partial_and_bad_input_failure_paths (tests.test_incident_filer.IncidentFilerTests) ... ok

----------------------------------------------------------------------
Ran 2 tests in 0.023s

OK
```

## 3. Recorded `/internal/incidents` payload replay

Fixture: `evidence/MO-1914/incidents-payload.json` (3 incident rows: 2 unique IDs — one `parsed_allowed_no_order` duplicated twice, plus one `canary_failed`).

Output:
```text
input_rows= 3 polled_unique= ['parsed_allowed_no_order:discord:1578436280394448942', 'canary_failed:2026-12-04:alpaca-paper']
pass1_filed= [{"id": "parsed_allowed_no_order:discord:1578436280394448942", "issue": 901, "url": "https://github.com/shyamsivakumar/alpha-agent/issues/901", "started": true}, {"id": "canary_failed:2026-12-04:alpaca-paper", "issue": 902, "url": "https://github.com/shyamsivakumar/alpha-agent/issues/902", "started": true}]
pass2_filed= []
runner_calls= [["open", "stage:todo,priority:1,type:standard,builder:neon"], ["start", "shyamsivakumar/alpha-agent#901"], ["open", "stage:todo,priority:1,type:standard,builder:neon"], ["start", "shyamsivakumar/alpha-agent#902"]]
journal_events= ['incident_filed', 'incident_started', 'incident_filed', 'incident_started']
```
