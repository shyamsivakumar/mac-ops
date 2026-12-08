# MO-2128 / #2190 Empirical Runs

## 1. Red run on `origin/main` (`490af0764`)

Command:
```sh
python3 -m unittest tests.test_auto_release_ssh_health_proof
```

Output (exit 1):
```text
E
======================================================================
ERROR: test_auto_release_ssh_health_proof (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_auto_release_ssh_health_proof
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_auto_release_ssh_health_proof'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## 2. Green run on branch `mo2190-auto-release-ssh-health`

Command:
```sh
python3 -m unittest -v tests.test_auto_release_ssh_health_proof
```

Output (exit 0):
```text
test_configured_auto_release_health_url_wins_over_railway_ssh (tests.test_auto_release_ssh_health_proof.AutoReleaseSshHealthProofTests) ... ok
test_fake_railway_cli_failure_names_preflight_live_and_stderr_reason_without_deploy (tests.test_auto_release_ssh_health_proof.AutoReleaseSshHealthProofTests) ... ok
test_fake_railway_cli_healthy_json_passes_preflight_and_watch (tests.test_auto_release_ssh_health_proof.AutoReleaseSshHealthProofTests) ... ok
test_live_true_over_railway_ssh_names_exact_reason_and_blocks_deploy (tests.test_auto_release_ssh_health_proof.AutoReleaseSshHealthProofTests) ... ok
test_one_row_per_attempt_across_retries_recovery_mid_wait_disable_and_multi_batch (tests.test_auto_release_ssh_health_proof.AutoReleaseSshHealthProofTests) ... ok
test_partial_ssh_failure_bad_json_timeout_allowlist_and_reconcile (tests.test_auto_release_ssh_health_proof.AutoReleaseSshHealthProofTests) ... ok

----------------------------------------------------------------------
Ran 6 tests in 4.488s

OK
```

No-network sandbox check:
```sh
/usr/bin/sandbox-exec -p '(version 1)(allow default)(deny network*)' python3 -m unittest tests.test_auto_release_ssh_health_proof
```
Result: `Ran 6 tests in 3.988s — OK` (exit 0).

## 3. Real read-only `railway ssh` health read (production `alpha-trader`)

Note on container tooling: `railway ssh --project b00a19ea-e989-4c5b-a385-fa3e6daf0b95 --service d609e19a-70bb-4ce9-8d0e-a0fe876d16ab --environment production -- curl -s 'localhost:$PORT/health' < /dev/null` returned `/usr/bin/bash: line 1: curl: command not found` (exit 127) because the Node 22 (`v22.23.4`) container omits `curl`. `auto_release._ssh_probe` therefore uses `curl -sfS` when `curl` is present and falls back to `node -e fetch(...)` when `curl` is absent.

Command (read-only):
```sh
python3 -c '
import json, sys; sys.path.insert(0, "coordinator/bin")
import auto_release as ar
h, lv, err = ar._read_health_ssh()
summary = {k: h.get(k) for k in ("ok", "ready", "sourceSha", "paperMode", "realMoneyTrading", "liveApprovalSwitch")} if isinstance(h, dict) else None
print("err:", err)
print("health_summary:", json.dumps(summary, sort_keys=True))
print("live:", json.dumps(lv, sort_keys=True))
'
```

Output (exit 0):
```text
err: None
health_summary: {"liveApprovalSwitch": "off", "ok": true, "paperMode": "alpaca_simulated_only", "ready": true, "realMoneyTrading": false, "sourceSha": "323893e73ad903cb0bbdcb31d0ba8eff2dfeb7a3"}
live: {"live": true}
```
