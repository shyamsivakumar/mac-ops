# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `4992c366db3c145c68a4aff7ed927e0930560405`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 60

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest, no live gh call or log row | `python3 -m unittest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 573 -> 578; unittest installed the fake `gh` and `t3mcp` itself; no call the fake `gh` refused; the isolation tests passed; 237 tests ran (unittest exited 0) | 59.5 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.1 |
| installed v2 smoke | `installed_v2_smoke(ROOT)` | passed | exit 0, 5 v2 smoke checks PASS | 2.0 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/tools/ticket` | passed | 24 findings, all in the baseline | 0.3 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py coordinator/tools/core_gh.py coordinator/tools/core_gh_cli.py coordinator/tools/core_policy.py coordinator/tools/core_runner.py coordinator/tools/core_scheduler.py coordinator/tools/core_store.py` | passed | 7 modules, no issues | 0.7 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.1 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-y18oe7f4 -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-y18oe7f4/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.9 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.3 |
| python syntax: coordinator/v2/launch.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/v2/launch.py` | passed |  | 0.1 |
| python syntax: coordinator/v2/start.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/v2/start.py` | passed |  | 0.1 |
| python syntax: tests/test_enforce_wasted_runs.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_enforce_wasted_runs.py` | passed |  | 0.1 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.
