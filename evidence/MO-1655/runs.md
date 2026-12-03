# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `d1abc4833d13daf38afa79f164fb4ccd08c28e70`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 184

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 7926 -> 8724; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 1900 tests ran (unittest exited 0, selftest exited 0) | 183.3 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.2 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 40.6 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 70 findings, all in the baseline | 0.1 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 0.6 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.1 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-eo1z7ye4 -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-eo1z7ye4/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.7 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.3 |
| python syntax: coordinator/bin/orb_dispatch.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/bin/orb_dispatch.py` | passed |  | 0.0 |
| python syntax: evidence/MO-1655/fixer_workspace_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' evidence/MO-1655/fixer_workspace_proof.py` | passed |  | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.

## Regression proof

The red and green runs use the same `fixer_workspace_proof.py` fixture. To
reproduce red, run the fixture by absolute path with `PYTHONPATH=.` from a
detached worktree at `11480e246273d8c1eee3cfe905fc4601e549f5ce`. It exits 1
with `AssertionError: flag-on bypassed the runner port`.

Run `PYTHONPATH=. python3 evidence/MO-1655/fixer_workspace_proof.py` from
the checked source above. It exits 0 with:

> fixer workspace: both routes reuse exact linked checkout; moved HEAD or branch, unsafe workspace, and bad read use fresh checkout

The ticket's workspace test is red at the historical base `b9f5988c` with
`ModuleNotFoundError: No module named 'tests.test_runner_workspace'`.
On the checked source, `python3 -m unittest tests.test_runner_workspace`
passes and reports `workspace journal: 4 admitted, 4 ended, 0 lost, 0 duplicate`.
The previous receipt at `check-proof.md` is from the already merged PR #1731.
