# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `4c9ddc0b7e72a302e040be11d90bbcd5da8a49e6`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 95

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 7862 -> 7976; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 1505 tests ran (unittest exited 0, selftest exited 0) | 95.0 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.2 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 40.0 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 71 findings, all in the baseline | 0.1 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 1.4 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.0 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-llgstpj1 -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-llgstpj1/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.7 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.2 |
| python syntax: tests/test_frdp_baseline.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_frdp_baseline.py` | passed |  | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.

## FR/DP baseline proof

The base was `f4333fea8a9354e115436918815edd95b6d2e975`. On unmodified main,
`python3 scripts/design_matrix.py --frdp` reported 25 coupled cells above the
diagonal, and `python3 -m unittest tests.test_frdp_grid_proof` ran 5 tests and
returned `OK`. The new proof command on that commit exited 1 with
`ModuleNotFoundError: No module named 'tests.test_frdp_baseline'`.

I copied the new test and baseline from the checked commit into a detached
worktree at the base and ran `python3 -m unittest tests.test_frdp_baseline` for
each case. I tried the missing baseline case before copying the JSON file.

| Fixture change | Exit | Output |
| --- | ---: | --- |
| Added the test alone | 1 | `frdp_baseline: [Errno 2] No such file or directory` for `policy/fr_dp_baseline.json` |
| Added the baseline on unchanged main sources | 0 | `Ran 1 test`, `OK` |
| Added `stall.STALL_CAP = 3` inside `board_snapshot` in `coordinator/overnight/lane_driver.py` | 1 | `26 measured coupled cells, 25 in the baseline`, `New coupled cell: Cards -> Stall at coordinator/overnight/lane_driver.py:301` |
| Also added `Cards -> Stall` to the baseline | 1 | `26 measured coupled cells, 26 in the baseline`, `Baseline added a cell since origin/main: Cards -> Stall` |
| Kept the assignment and replaced the two `inbox` lines in `journal._record_inbox` with `return` | 1 | `25 measured coupled cells, 25 in the baseline`, `New coupled cell: Cards -> Stall`, `Stale coupled cell: Inbox -> Journal` |
| Kept both source changes and updated the baseline to match | 1 | `25 measured coupled cells, 25 in the baseline`, `Baseline added a cell since origin/main: Cards -> Stall` |
| Reverted the assignment and kept only the journal change with the original baseline | 1 | `24 measured coupled cells, 25 in the baseline`, `Stale coupled cell: Inbox -> Journal` |
| Also removed `Inbox -> Journal` from the baseline | 0 | `Ran 1 test`, `OK` |
| Added `def broken(` in `coordinator/overnight/zz_frdp_bad.py` after the valid files | 1 | `frdp_baseline: unexpected EOF while parsing (zz_frdp_bad.py, line 1)` |
| Set `Route.units` to an empty array in `policy/fr_dp.json` | 1 | `frdp_baseline: Route: no code units` |
| Repeated the first pair in the baseline array | 1 | `frdp_baseline: policy/fr_dp_baseline.json contains duplicate cells` |
