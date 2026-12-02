# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Checked commit: `d850cc1399991d0ead30fa7f0713a3931f8ad066`
Working tree clean when the checks ran: yes
Run result: failed

Wall seconds: 120

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | failed | the unittest suite is red (exited 1): FAIL: test_self_review_regressions_pi_block_router_route_legacy_mtime_and_nonfinite (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest) | 119.9 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.1 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 39.6 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 72 findings, all in the baseline | 0.1 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 1.2 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.0 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/Users/shyamsivakumar/.t3/userdata/antigravity-tmp/ac0a3dfd6ddd/run-Rxo7HK/mac-ops-test/heavy-queue-tlc-5s9h4jgl -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /Users/shyamsivakumar/.t3/userdata/antigravity-tmp/ac0a3dfd6ddd/run-Rxo7HK/mac-ops-test/heavy-queue-tlc-5s9h4jgl/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.5 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.3 |
| python syntax: tests/test_coordq_start_not_blocked_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_coordq_start_not_blocked_proof.py` | not run | an earlier check failed | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.
