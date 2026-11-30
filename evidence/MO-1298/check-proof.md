# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Checked commit: `9e84509d083ba81e6a38d7b046a2c3d822263445`
Working tree clean when the checks ran: yes
Run result: failed

| Check | Command | Result | Detail |
| --- | --- | --- | --- |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  |
| overnight selftest | `python3 coordinator/overnight/overnight selftest` | passed |  |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS |
| test isolation: no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | failed | the unittest suite is red (exited 1): ERROR: test_launch_and_read_keep_the_existing_thread_shape (tests.test_orb_bridge.OrbBridgeTests) | FAIL: test_orb_read_never_calls_t3 (tests.test_coordq_t3_board.BoardT3Tests) | FAIL: test_lane_lists_are_dicts_and_respect_completed_only (tests.test_orb_bridge.OrbBridgeTests) (state='running') | FAIL: test_lane_lists_are_dicts_and_respect_completed_only (tests.test_orb_bridge.OrbBridgeTests) (state='completed') | FAIL: test_lane_lists_are_dicts_and_respect_completed_only (tests.test_orb_bridge.OrbBridgeTests) | FAIL: test_live_orbs_merge_into_thread_count_and_project (tests.test_orb_bridge.OrbBridgeTests) |
| python syntax: coordinator/bin/orb_bridge.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/bin/orb_bridge.py` | not run | an earlier check failed |
| python syntax: coordinator/overnight/lane_driver.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/overnight/lane_driver.py` | not run | an earlier check failed |
| python syntax: coordinator/overnight/overnight | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/overnight/overnight` | not run | an earlier check failed |
| python syntax: evidence/MO-1298/proof_orb_gate.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' evidence/MO-1298/proof_orb_gate.py` | not run | an earlier check failed |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | not run | an earlier check failed |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | not run | an earlier check failed |
| finding rules | `check_finding_rules(changed files)` | not run | an earlier check failed |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-9xt56qlf -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-9xt56qlf/states -config HeavyQueue.cfg HeavyQueue.tla` | not run | an earlier check failed |
| heavy help | `python3 heavy.py --help` | not run | an earlier check failed |
| tests: tests.test_answer_format | `python3 -m unittest tests.test_answer_format` | not run | an earlier check failed |
| tests: tests.test_coordq_action_key | `python3 -m unittest tests.test_coordq_action_key` | not run | an earlier check failed |
| tests: tests.test_coordq_capacity | `python3 -m unittest tests.test_coordq_capacity` | not run | an earlier check failed |
| tests: tests.test_coordq_message_dedupe | `python3 -m unittest tests.test_coordq_message_dedupe` | not run | an earlier check failed |
| tests: tests.test_coordq_rate_limit | `python3 -m unittest tests.test_coordq_rate_limit` | not run | an earlier check failed |
| tests: tests.test_coordq_t3_board | `python3 -m unittest tests.test_coordq_t3_board` | not run | an earlier check failed |
| tests: tests.test_gate_fast_forward | `python3 -m unittest tests.test_gate_fast_forward` | not run | an earlier check failed |
| tests: tests.test_gatekeep_backstop_reviewer | `python3 -m unittest tests.test_gatekeep_backstop_reviewer` | not run | an earlier check failed |
| tests: tests.test_gatekeep_retry_limit | `python3 -m unittest tests.test_gatekeep_retry_limit` | not run | an earlier check failed |
| tests: tests.test_lane_decisions_board | `python3 -m unittest tests.test_lane_decisions_board` | not run | an earlier check failed |
| tests: tests.test_lane_duplicate_suppression | `python3 -m unittest tests.test_lane_duplicate_suppression` | not run | an earlier check failed |
| tests: tests.test_orb_bridge | `python3 -m unittest tests.test_orb_bridge` | not run | an earlier check failed |
| tests: tests.test_orb_parallel_dispatch | `python3 -m unittest tests.test_orb_parallel_dispatch` | not run | an earlier check failed |
| tests: tests.test_prompt_paths | `python3 -m unittest tests.test_prompt_paths` | not run | an earlier check failed |
| tests: tests.test_reviewer_vendor_split | `python3 -m unittest tests.test_reviewer_vendor_split` | not run | an earlier check failed |
| tests: tests.test_tick_external_call_bounds | `python3 -m unittest tests.test_tick_external_call_bounds` | not run | an earlier check failed |
| tests: tests.test_ticket_gate_live | `python3 -m unittest tests.test_ticket_gate_live` | not run | an earlier check failed |

A result is `passed`, `failed` or `not run`. A failed check stopped the run,
so every check after it is `not run`. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.
