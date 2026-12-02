# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Checked commit: `e8dc04e42bd44e14c989797eadd9cc3fc1080044`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 79

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 7922 -> 7952; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 1288 tests ran (unittest exited 0, selftest exited 0) | 78.6 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.1 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 37.6 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 72 findings, all in the baseline | 0.4 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 1.0 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.0 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-bjho_nct -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-bjho_nct/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.6 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.2 |
| python syntax: scripts/design_matrix.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' scripts/design_matrix.py` | passed |  | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.

## Correction proof

I ran `python3 -m unittest tests.test_design_matrix` in disposable worktrees
based on `origin/main` at `260061a91997f7cc088e46885ff79d24dc0e9fc1` and
the checked correction commit above. The clean check exited 0 on both.
`python3 scripts/design_matrix.py` printed `36 violations` on both. Its
subprocess rows included `lane_driver.py -> coordinator/bin/verify_fix.py`
on the correction.

| Planted source | Exit on main | Exit on correction |
| --- | --- | --- |
| `journal.py` defines `DRIVER = Path("lane_driver.py")` and runs `subprocess.run([sys.executable, str(DRIVER)])` | 0 | 1 |
| `journal.py` runs `subprocess.run([sys.executable, "-c", "pass", "lane_driver.py"])` | 1 | 0 |
| `matrix_writer_probe.py` imports `DECISIONS_PATH as board_path` from `alarms` and opens `board_path` in write mode | 0 | 1 |

In the two planted cases that should fail, the correction named the source
files in the unittest output:

```text
subprocess coordinator/bin/journal.py -> coordinator/overnight/lane_driver.py
writer coordinator/bin/matrix_writer_probe.py -> decisions.json
```
