# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `61fd277ccd311c59e8cb1d87521e3f33d48c38f1`
Working tree clean when the checks ran: yes
Run result: failed

Wall seconds: 300

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | failed | the command timed out | 300.1 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.6 |
| installed selftest | `installed_selftest(ROOT)` | failed | FAIL gate-round-cap: expected 'parked', got '#40 fix: sent' | 53.4 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | failed | 1 Ruff findings are not in the baseline; first: tests/case_harness_speed_rules_slice2_proof.py F401 `subprocess` imported but unused | 0.4 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py coordinator/bin/core_gh.py coordinator/bin/core_gh_cli.py coordinator/bin/core_policy.py coordinator/bin/core_runner.py coordinator/bin/core_scheduler.py coordinator/bin/core_stall.py coordinator/bin/core_status.py coordinator/bin/core_store.py` | failed | 1 mypy errors; first: coordinator/bin/core_policy.py:563: error: Need type annotation for "STRICT_SIZE_REPOS"  [var-annotated] | 5.0 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.2 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/Users/shyamsivakumar/.t3/userdata/antigravity-tmp/ac0a3dfd6ddd/run-JUhBXM/mac-ops-test/heavy-queue-tlc-zn3e0iyh -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /Users/shyamsivakumar/.t3/userdata/antigravity-tmp/ac0a3dfd6ddd/run-JUhBXM/mac-ops-test/heavy-queue-tlc-zn3e0iyh/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 1.9 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.6 |
| python syntax: coordinator/v2/journal.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/v2/journal.py` | not run | an earlier check failed | 0.0 |
| python syntax: tests/test_v2_journal_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_v2_journal_proof.py` | not run | an earlier check failed | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.
