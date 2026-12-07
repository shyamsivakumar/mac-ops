# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `13f69e3410a4788e3d7c5ff4a8a157703f562c12`
Working tree clean when the checks ran: yes
Run result: failed

Wall seconds: 339

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | failed | the unittest suite is red (exited 1): FAIL: test_12_floor_wake_proof_and_lane_close_product_scope_proof (tests._support.LaneDomainTests) (case='tests.case_floor_wake_proof.CoordinatorFloorWakeProof.test_idle_below_floor_ticks_once_cooldown_above_floor_and_mid_turn') | FAIL: test_flag_off_sets_recursion_guard_propagates_status_and_preserves_proofs (<run_path>.FastCoreHardeningTests) | FAIL: test_real_cli_core_finishes_under_120s_skips_heavy_and_fails_without_uvx (<run_path>.FastCoreTests) | 339.2 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.5 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 42.8 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 43 findings, all in the baseline | 1.2 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py coordinator/bin/core_gh.py coordinator/bin/core_gh_cli.py coordinator/bin/core_policy.py coordinator/bin/core_runner.py coordinator/bin/core_scheduler.py coordinator/bin/core_stall.py coordinator/bin/core_status.py coordinator/bin/core_store.py` | passed | 9 modules, no issues | 7.3 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.4 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-xy99mwwb -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-xy99mwwb/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 2.5 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.6 |
| python syntax: scripts/mac_ops_fast_check.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' scripts/mac_ops_fast_check.py` | not run | an earlier check failed | 0.0 |
| python syntax: tests/test_no_time_caps_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_no_time_caps_proof.py` | not run | an earlier check failed | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.
