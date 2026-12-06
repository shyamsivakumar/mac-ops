# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `6be4abbef60d1b6127fc4ab06d663719745bde28`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 174

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 11908 -> 12117; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 1048 tests ran (unittest exited 0, selftest exited 0) | 173.9 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.5 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 11.0 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 43 findings, all in the baseline | 0.4 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py coordinator/bin/core_gh.py coordinator/bin/core_gh_cli.py coordinator/bin/core_policy.py coordinator/bin/core_runner.py coordinator/bin/core_scheduler.py coordinator/bin/core_stall.py coordinator/bin/core_status.py coordinator/bin/core_store.py` | passed | 9 modules, no issues | 3.0 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.1 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-zn_i58jn -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-zn_i58jn/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.9 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.5 |
| python syntax: coordinator/v2/land.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/v2/land.py` | passed |  | 0.0 |
| python syntax: tests/test_v2_land_replay_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_v2_land_replay_proof.py` | passed |  | 0.1 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.
