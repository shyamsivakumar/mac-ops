# MO-2148 / #2229 Empirical Runs

## 1. Red run on `origin/main` (`9b1fd0397`)

Command:
```sh
python3 -m unittest tests.test_heavy_laptop_ios_proof
```

Output (exit 1):
```text
E
======================================================================
ERROR: test_heavy_laptop_ios_proof (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_heavy_laptop_ios_proof
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_heavy_laptop_ios_proof'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## 2. Green run on branch `mo2229-laptop-ios-override`

Command:
```sh
/usr/bin/python3 -m unittest -v tests.test_heavy_laptop_ios_proof tests.test_ios_m1_only_proof
```

Output (exit 0):
```text
test_arrival_order_lock_contention_a_b_c_a2 (tests.test_heavy_laptop_ios_proof.HeavyLaptopIosProof) ... ok
test_booted_sim_blocks_second_boot_and_foreign_udid (tests.test_heavy_laptop_ios_proof.HeavyLaptopIosProof) ... ok
test_extra_booted_simulators_shut_down_after_taking_lock (tests.test_heavy_laptop_ios_proof.HeavyLaptopIosProof) ... ok
test_launcher_prefix_stripping_and_npm_test_no_lock (tests.test_heavy_laptop_ios_proof.HeavyLaptopIosProof) ... ok
test_m1_down_connection_refused_allows (tests.test_heavy_laptop_ios_proof.HeavyLaptopIosProof) ... ok
test_m1_max_tvos_capture_holds_lock_while_tunerise_waits_and_npm_skips (tests.test_heavy_laptop_ios_proof.HeavyLaptopIosProof) ... ok
test_m1_port_reopen_refuses_again (tests.test_heavy_laptop_ios_proof.HeavyLaptopIosProof) ... ok
test_m1_up_no_switch_refuses (tests.test_heavy_laptop_ios_proof.HeavyLaptopIosProof) ... ok
test_nested_heavy_reuses_parent_lock (tests.test_heavy_laptop_ios_proof.HeavyLaptopIosProof) ... ok
test_ps_failure_refuses_without_switch_and_allows_with_switch (tests.test_heavy_laptop_ios_proof.HeavyLaptopIosProof) ... ok
test_script_body_and_booted_sim_detection_vs_npm_run_check (tests.test_heavy_laptop_ios_proof.HeavyLaptopIosProof) ... ok
test_socket_timeout_and_no_route_refuse_without_switch (tests.test_heavy_laptop_ios_proof.HeavyLaptopIosProof) ... ok
test_switch_allows_even_when_m1_up (tests.test_heavy_laptop_ios_proof.HeavyLaptopIosProof) ... ok
test_tvos_watchos_visionos_detected_as_ios (tests.test_heavy_laptop_ios_proof.HeavyLaptopIosProof) ... ok
test_explicit_xcode_workspace_is_checked_from_another_repo (tests.test_ios_m1_only_proof.IosM1Only) ... ok
test_m1_non_ios_and_simulator_reads_reach_admission (tests.test_ios_m1_only_proof.IosM1Only) ... ok
test_m1_runs_the_same_ios_work (tests.test_ios_m1_only_proof.IosM1Only) ... ok
test_m4_refuses_ios_commands_before_admission (tests.test_ios_m1_only_proof.IosM1Only) ... ok
test_m4_refuses_ios_work_in_any_folder (tests.test_ios_m1_only_proof.IosM1Only) ... ok
test_m4_still_runs_macos_builds_and_simulator_reads (tests.test_ios_m1_only_proof.IosM1Only) ... ok
test_malformed_config_falls_back_to_the_checkout (tests.test_ios_m1_only_proof.IosM1Only) ... ok

----------------------------------------------------------------------
Ran 21 tests in 12.382s

OK
```

Note: `runtime/agents/deny-merge-guard.py` (`ios_allowed_here()`) is split into companion PR on branch `mo2229-deny-guard-ios-switch` (also `Refs #2229`) to keep each PR within the ~150 changed code lines limit.
