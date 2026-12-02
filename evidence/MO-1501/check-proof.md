# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Checked commit: `315becdaf69db2e5478e1b9b926873144a69c2a2`
Working tree clean when the checks ran: yes
Run result: failed

Wall seconds: 73

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | failed | the unittest suite is red (exited 1): ERROR: test_orb_bridge_router_chain_skips_cooled_exhausts_cleanly_and_uses_fix_list (tests.test_orb_amp_model_resolution_proof.OrbAmpModelResolutionTests) | FAIL: test_amp_and_t3_launch_kinds (tests.test_attempt_every_launch_proof.AttemptEveryLaunchProof) | FAIL: test_cooling_all_amp_models_still_queues_at_enqueue_and_defers_at_drain (tests.test_orb_amp_model_resolution_proof.OrbAmpModelResolutionTests) | FAIL: test_handle_build_launch_failure_picks_amp_model_on_orb_repo (tests.test_orb_amp_model_resolution_proof.OrbAmpModelResolutionTests) | FAIL: test_orb_fix_rebalance_skips_cursor_and_carbon (tests.test_orb_amp_model_resolution_proof.OrbAmpModelResolutionTests) | FAIL: test_orb_risky_rebalance_skips_neon_and_cursor (tests.test_orb_amp_model_resolution_proof.OrbAmpModelResolutionTests) | FAIL: test_orb_standard_with_model_and_rebalance_skip_non_amp_and_reroute_explicit_cursor (tests.test_orb_amp_model_resolution_proof.OrbAmpModelResolutionTests) | FAIL: test_renamed_repo_uses_live_project_identity_and_lookup_failure_defers (tests.test_orb_amp_model_resolution_proof.OrbAmpModelResolutionTests) | FAIL: test_running_orb_threads_count_toward_model_capacity_across_drains (tests.test_orb_amp_model_resolution_proof.OrbAmpModelResolutionTests) | FAIL: test_orb_repository_does_not_consult_local_live_threads (tests.test_orb_parallel_dispatch.OrbParallelDispatchTests) | 73.1 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.2 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 37.2 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 72 findings, all in the baseline | 0.1 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 1.1 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.1 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-6e49msaa -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-6e49msaa/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.5 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.3 |
| python syntax: coordinator/bin/claims.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/bin/claims.py` | not run | an earlier check failed | 0.0 |
| python syntax: tests/test_lease_stuck_failover_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_lease_stuck_failover_proof.py` | not run | an earlier check failed | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.
