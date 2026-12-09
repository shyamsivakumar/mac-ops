# MO-2145 / #2214 Slice 2 (ACP Adapter) Proof Runs

## 1. Red on `origin/main` (`9b1fd039768d647b692dbf114c62cc7fb310d7c8`)

```
$ python3 -m unittest tests.test_v2_acp_runner_proof
E
======================================================================
ERROR: test_v2_acp_runner_proof (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_v2_acp_runner_proof
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_v2_acp_runner_proof'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## 2. Green on branch (`mo2214-acp-adapter`)

```
$ python3 -m unittest -v tests.test_v2_acp_runner_proof
test_agent_crash_maps_to_failed (tests.test_v2_acp_runner_proof.V2ACPRunnerProofTests) ... ok
test_child_env_strips_secrets_and_sets_gate_role (tests.test_v2_acp_runner_proof.V2ACPRunnerProofTests) ... ok
test_config_file_loading_and_validation (tests.test_v2_acp_runner_proof.V2ACPRunnerProofTests) ... ok
test_ios_job_ssh_m1_command_construction_no_injection (tests.test_v2_acp_runner_proof.V2ACPRunnerProofTests) ... ok
test_session_load_reattach_and_unsupported_rejection (tests.test_v2_acp_runner_proof.V2ACPRunnerProofTests) ... ok
test_start_streams_updates_allows_permissions_and_ends_finished (tests.test_v2_acp_runner_proof.V2ACPRunnerProofTests) ... ok
test_stop_cancels_session_and_leaves_no_orphan_processes (tests.test_v2_acp_runner_proof.V2ACPRunnerProofTests) ... ok

----------------------------------------------------------------------
Ran 7 tests in 1.661s

OK
```
