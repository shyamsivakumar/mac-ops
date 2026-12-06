# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `e016969e8d9efff204735c0ac8f1628f94162e5c`
Working tree clean when the checks ran: yes
Run result: failed

Wall seconds: 279

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | failed | the unittest suite is red (exited 1): FAIL: test_10_frdp_grid_proof (tests._support.MiscDomainTests) (case='tests.case_frdp_grid_proof.FrdpGridProof.test_frdp_repository_grid_is_reproducible') | FAIL: test_item_failure_proof_runs_all_cases (tests.test_overnight_proofs_relocated_proof.TestOvernightProofsRelocated) | FAIL: test_loose_merge_requeue_cannot_start_cap_and_corrected_pass_precedence (tests.test_v2_land_replay_proof.V2LandPolicyTests) | FAIL: test_mid_wait_state_changes_intent_hold_round_cap_and_split (tests.test_v2_land_replay_proof.V2LandPolicyTests) | FAIL: test_multi_value_interleaved_prs_heads_and_repos (tests.test_v2_land_replay_proof.V2LandPolicyTests) | FAIL: test_unplaceable_events_cannot_poison_ticket_and_conflict_holds (tests.test_v2_land_replay_proof.V2LandPolicyTests) | 279.1 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.3 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 10.2 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 43 findings, all in the baseline | 0.2 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py coordinator/bin/core_gh.py coordinator/bin/core_gh_cli.py coordinator/bin/core_policy.py coordinator/bin/core_runner.py coordinator/bin/core_scheduler.py coordinator/bin/core_stall.py coordinator/bin/core_status.py coordinator/bin/core_store.py` | passed | 9 modules, no issues | 1.9 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.1 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/Users/shyamsivakumar/.t3/userdata/antigravity-tmp/ac0a3dfd6ddd/run-OGITyb/mac-ops-test/heavy-queue-tlc-9sjmlwia -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /Users/shyamsivakumar/.t3/userdata/antigravity-tmp/ac0a3dfd6ddd/run-OGITyb/mac-ops-test/heavy-queue-tlc-9sjmlwia/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.8 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.4 |
| python syntax: coordinator/v2/route.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/v2/route.py` | not run | an earlier check failed | 0.0 |
| python syntax: tests/test_v2_route_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_v2_route_proof.py` | not run | an earlier check failed | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.
