# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `c1995c4964f509c9b353d4e29b79ea98e2aaa0af`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 162

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 10384 -> 10691; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 2029 tests ran (unittest exited 0, selftest exited 0) | 161.3 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.3 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 43.8 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 70 findings, all in the baseline | 1.5 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 2.7 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 1.3 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-vq05sm94 -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-vq05sm94/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 1.6 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.5 |
| python syntax: coordinator/bin/learner.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/bin/learner.py` | passed |  | 0.0 |
| python syntax: coordinator/bin/status_line.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/bin/status_line.py` | passed |  | 0.0 |
| python syntax: coordinator/bin/tick_health.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/bin/tick_health.py` | passed |  | 0.0 |
| python syntax: evidence/MO-1709/check-lever-tick.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' evidence/MO-1709/check-lever-tick.py` | passed |  | 0.0 |
| python syntax: evidence/MO-1709/check-notification.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' evidence/MO-1709/check-notification.py` | passed |  | 0.0 |
| python syntax: evidence/MO-1709/check-tick-receipt.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' evidence/MO-1709/check-tick-receipt.py` | passed |  | 0.0 |
| python syntax: evidence/MO-1709/claim-rollback-probe.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' evidence/MO-1709/claim-rollback-probe.py` | passed |  | 0.0 |
| python syntax: evidence/MO-1709/learner-lever-cases.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' evidence/MO-1709/learner-lever-cases.py` | passed |  | 0.0 |
| python syntax: evidence/MO-1709/lever-replay.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' evidence/MO-1709/lever-replay.py` | passed |  | 0.0 |
| python syntax: evidence/MO-1709/replay-receipts.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' evidence/MO-1709/replay-receipts.py` | passed |  | 0.0 |
| python syntax: evidence/MO-1709/test_learner_tick.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' evidence/MO-1709/test_learner_tick.py` | passed |  | 0.0 |
| python syntax: tests/test_learner_levers.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_learner_levers.py` | passed |  | 0.0 |
| python syntax: tests/test_learner_tick.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_learner_tick.py` | passed |  | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.
