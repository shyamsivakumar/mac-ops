# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `3c9edcf95bfb1c1e1271e7f99fa1b9d6fbd353c9`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 99

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest, no live gh call or log row | `python3 -m unittest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 6, unchanged after the run; gh-usage lines in total 4415 -> 4421; unittest installed the fake `gh` and `t3mcp` itself; no call the fake `gh` refused; the isolation tests passed; 313 tests ran (unittest exited 0) | 98.6 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.1 |
| installed v2 smoke | `installed_v2_smoke(ROOT)` | passed | exit 0, 6 v2 smoke checks PASS | 3.1 |
| ruff F,B,S102,S105,S106,S107,S301,S307,S506,S602,S608 | `uvx ruff@0.14.0 check --select F,B,S102,S105,S106,S107,S301,S307,S506,S602,S608 --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/tools/ticket` | passed | 50 findings, all in the baseline | 0.3 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py coordinator/tools/core_gh.py coordinator/tools/core_gh_cli.py coordinator/tools/core_policy.py coordinator/tools/core_runner.py coordinator/tools/core_scheduler.py coordinator/tools/core_store.py` | passed | 7 modules, no issues | 3.0 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.5 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-fg9q0_m9 -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-fg9q0_m9/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 1.5 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.4 |
| python syntax: coordinator/v2/runners/acp_supervisor.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/v2/runners/acp_supervisor.py` | passed |  | 0.0 |
| python syntax: install_coordinator.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' install_coordinator.py` | passed |  | 0.0 |
| python syntax: tests/test_v2_acp_runner_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_v2_acp_runner_proof.py` | passed |  | 0.0 |
| python syntax: tests/test_v2_cutover_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_v2_cutover_proof.py` | passed |  | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.
