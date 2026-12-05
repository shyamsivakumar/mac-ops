# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `f28fcf5c4f31b829be315c78eee3eeb1359302da`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 63

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 5022 -> 5179; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 224 tests ran (unittest exited 0, selftest exited 0) | 62.3 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.2 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 10.8 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 66 findings, all in the baseline | 0.2 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 1.8 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.3 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/Users/shyamsivakumar/.t3/userdata/antigravity-tmp/ac0a3dfd6ddd/run-GDR4Cj/mac-ops-test/heavy-queue-tlc-zqt5b77q -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /Users/shyamsivakumar/.t3/userdata/antigravity-tmp/ac0a3dfd6ddd/run-GDR4Cj/mac-ops-test/heavy-queue-tlc-zqt5b77q/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 1.4 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.3 |
| python syntax: coordinator/bin/learner.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/bin/learner.py` | passed |  | 0.0 |
| python syntax: coordinator/evals/hillclimb/daily3.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/evals/hillclimb/daily3.py` | passed |  | 0.0 |
| python syntax: evidence/MO-1911/replay-2026-12-04-v3.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' evidence/MO-1911/replay-2026-12-04-v3.py` | passed |  | 0.0 |
| python syntax: tests/test_daily_trace_learner.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_daily_trace_learner.py` | passed |  | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.
