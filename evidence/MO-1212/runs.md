# Proof runs for #1212

Proof command:

```
python3 -m unittest tests.test_session_traces_daily
```

## Before: origin/main

```
ModuleNotFoundError: No module named 'tests.test_session_traces_daily'
```

## Before: unpatched scripts/session-traces/daily.sh with new test

```
FAIL: test_finds_t3mcp_in_home_local_bin (tests.test_session_traces_daily.SessionTracesDailyPathTests)
FileNotFoundError: [Errno 2] No such file or directory: 't3mcp'
Ran 2 tests in 0.608s
FAILED (failures=1)
```

## After: branch head

```
test_finds_t3mcp_in_home_local_bin (tests.test_session_traces_daily.SessionTracesDailyPathTests) ... ok
test_missing_t3mcp_fails_nonzero_and_logs (tests.test_session_traces_daily.SessionTracesDailyPathTests) ... ok
Ran 2 tests in 0.887s
OK
```
