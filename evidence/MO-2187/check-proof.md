# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `4fbc7b3b868c981195f80d7c0f3cc742ebf014ab`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 75

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest, no live gh call or log row | `python3 -m unittest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 6, unchanged after the run; gh-usage lines in total 4346 -> 4351; unittest installed the fake `gh` and `t3mcp` itself; no call the fake `gh` refused; the isolation tests passed; 302 tests ran (unittest exited 0) | 74.8 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.1 |
| installed v2 smoke | `installed_v2_smoke(ROOT)` | passed | exit 0, 5 v2 smoke checks PASS | 2.6 |
| ruff F,B,S102,S105,S106,S107,S301,S307,S506,S602,S608 | `uvx ruff@0.14.0 check --select F,B,S102,S105,S106,S107,S301,S307,S506,S602,S608 --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/tools/ticket` | passed | 50 findings, all in the baseline | 0.3 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py coordinator/tools/core_gh.py coordinator/tools/core_gh_cli.py coordinator/tools/core_policy.py coordinator/tools/core_runner.py coordinator/tools/core_scheduler.py coordinator/tools/core_store.py` | passed | 7 modules, no issues | 3.1 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.6 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-tjwy4g99 -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-tjwy4g99/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 1.1 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.3 |
| python syntax: runtime/agents/deny-merge-guard.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' runtime/agents/deny-merge-guard.py` | passed |  | 0.0 |
| python syntax: tests/test_deny_ios_on_m4_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_deny_ios_on_m4_proof.py` | passed |  | 0.0 |
| python syntax: tests/test_enforce_rule_heavy_wrapper.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_enforce_rule_heavy_wrapper.py` | passed |  | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.
