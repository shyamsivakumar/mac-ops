# MO-2145 / #2214 Slice 1 Proof Runs (`gh` role guard & ACP runners registry)

## 1. Red on `origin/main` (`9b1fd039768d647b692dbf114c62cc7fb310d7c8`)

```text
$ python3 -m unittest -v tests.test_v2_runner_port_proof
test_acp_runners_registry_config_validates_runners_and_manifests (tests.test_v2_runner_port_proof.V2RunnerPortProofTests) ... FAIL
test_adapter_error_marks_job_failed_in_journal_and_tick_keeps_running (tests.test_v2_runner_port_proof.V2RunnerPortProofTests) ... ok
test_fake_runner_receives_start_send_stop_and_job_ended_reaches_journal (tests.test_v2_runner_port_proof.V2RunnerPortProofTests) ... ok
test_gh_shim_refuses_mutations_under_gate_role_and_allows_reads (tests.test_v2_runner_port_proof.V2RunnerPortProofTests) ... FAIL
test_models_json_runner_field_and_default_t3 (tests.test_v2_runner_port_proof.V2RunnerPortProofTests) ... ok
test_t3_adapter_wraps_five_calls_and_fail_closed_list (tests.test_v2_runner_port_proof.V2RunnerPortProofTests) ... ok
test_t3_send_and_settle_failures_preserve_journal_parity (tests.test_v2_runner_port_proof.V2RunnerPortProofTests) ... ok
test_tick_has_no_direct_t3_thread_calls_and_port_is_pure (tests.test_v2_runner_port_proof.V2RunnerPortProofTests) ... ok

======================================================================
FAIL: test_acp_runners_registry_config_validates_runners_and_manifests (tests.test_v2_runner_port_proof.V2RunnerPortProofTests)
----------------------------------------------------------------------
Traceback (most recent call last):
  File ".../tests/test_v2_runner_port_proof.py", line 494, in test_acp_runners_registry_config_validates_runners_and_manifests
    self.assertTrue(ACP_RUNNERS_PATH.is_file(), f"missing {ACP_RUNNERS_PATH}")
AssertionError: False is not true : missing .../coordinator/config/acp_runners.json

======================================================================
FAIL: test_gh_shim_refuses_mutations_under_gate_role_and_allows_reads (tests.test_v2_runner_port_proof.V2RunnerPortProofTests)
----------------------------------------------------------------------
Traceback (most recent call last):
  File ".../tests/test_v2_runner_port_proof.py", line 465, in test_gh_shim_refuses_mutations_under_gate_role_and_allows_reads
    self.assertNotEqual(res.returncode, 0, f"expected refusal for {argv}")
AssertionError: 0 == 0 : expected refusal for ['pr', 'merge', '123']

----------------------------------------------------------------------
Ran 8 tests in 0.336s

FAILED (failures=2)
```

## 2. Green on branch (`mo2214-acp-gh-guard`)

```text
$ sh -n coordinator/shim/gh
(exit 0)

$ python3 -m unittest -v tests.test_v2_runner_port_proof
test_acp_runners_registry_config_validates_runners_and_manifests (tests.test_v2_runner_port_proof.V2RunnerPortProofTests) ... ok
test_adapter_error_marks_job_failed_in_journal_and_tick_keeps_running (tests.test_v2_runner_port_proof.V2RunnerPortProofTests) ... ok
test_fake_runner_receives_start_send_stop_and_job_ended_reaches_journal (tests.test_v2_runner_port_proof.V2RunnerPortProofTests) ... ok
test_gh_shim_refuses_mutations_under_gate_role_and_allows_reads (tests.test_v2_runner_port_proof.V2RunnerPortProofTests) ... ok
test_models_json_runner_field_and_default_t3 (tests.test_v2_runner_port_proof.V2RunnerPortProofTests) ... ok
test_t3_adapter_wraps_five_calls_and_fail_closed_list (tests.test_v2_runner_port_proof.V2RunnerPortProofTests) ... ok
test_t3_send_and_settle_failures_preserve_journal_parity (tests.test_v2_runner_port_proof.V2RunnerPortProofTests) ... ok
test_tick_has_no_direct_t3_thread_calls_and_port_is_pure (tests.test_v2_runner_port_proof.V2RunnerPortProofTests) ... ok

----------------------------------------------------------------------
Ran 8 tests in 0.829s

OK
```
