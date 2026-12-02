# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Checked commit: `2c1ae5ff1feb037462ecba28c1b169fc75586762`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 72

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 5857 -> 5887; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 1271 tests ran (unittest exited 0, selftest exited 0) | 71.5 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.1 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 37.4 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 72 findings, all in the baseline | 0.2 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 1.2 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.1 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-gf4z1zdn -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-gf4z1zdn/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.6 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.3 |
| python syntax: scripts/design_matrix.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' scripts/design_matrix.py` | passed |  | 0.0 |
| python syntax: tests/test_design_matrix.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_design_matrix.py` | passed |  | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.

## MO-1506 focused proof

`python3 -m unittest tests.test_design_matrix` exited 1 on `origin/main` at
`77042890cf28455c5bf3d41162b94815fd9f6294` with
`ModuleNotFoundError: No module named 'tests.test_design_matrix'`. It ran 1
test and exited 0 on the branch. The scan of the same main commit matched all
36 baseline entries, including 9 decisions board writers and 5 T3 launch paths.

I ran the same command in a disposable checkout after adding an import and a
subprocess call to `lane_driver` in `journal.py`, plus a new module that wrote
`decisions.json` with `Path.write_text` and `queue.json` with `open(mode="w")`.
It exited 1 with these new violations:

```text
import coordinator/bin/journal.py -> coordinator/overnight/lane_driver.py
subprocess coordinator/bin/journal.py -> coordinator/overnight/lane_driver.py
writer coordinator/bin/matrix_probe.py -> decisions.json
writer coordinator/bin/matrix_probe.py -> queue.json
```

The same command also exited 1 for `SyntaxError` in
`coordinator/bin/matrix_probe.py`, for `Baseline grew` when the new edge and its
exception were both added, and for a stale exception after its edge disappeared.
It exited 0 after the stale exception was removed.
