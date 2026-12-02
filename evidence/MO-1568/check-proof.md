# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `0b04f5bf263b3474237cbc532a2afecc790171ff`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 108

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 10216 -> 10380; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 1508 tests ran (unittest exited 0, selftest exited 0) | 107.7 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.2 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 40.1 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 71 findings, all in the baseline | 0.1 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 20.6 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.0 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-k27w7fzp -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-k27w7fzp/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.7 |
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
| Added the baseline on unchanged main sources | 0 | `Ran 4 tests`, `OK` |
| Added `stall.STALL_CAP = 3` inside `board_snapshot` in `coordinator/overnight/lane_driver.py` | 1 | `26 measured coupled cells, 25 in the baseline`, `New coupled cell: Cards -> Stall at coordinator/overnight/lane_driver.py:301` |
| Also added `Cards -> Stall` to the baseline | 1 | `26 measured coupled cells, 26 in the baseline`, `Baseline added a cell since origin/main: Cards -> Stall` |
| Kept the assignment and replaced the two `inbox` lines in `journal._record_inbox` with `return` | 1 | `25 measured coupled cells, 25 in the baseline`, `New coupled cell: Cards -> Stall`, `Stale coupled cell: Inbox -> Journal` |
| Kept both source changes and updated the baseline to match | 1 | `25 measured coupled cells, 25 in the baseline`, `Baseline added a cell since origin/main: Cards -> Stall` |
| Reverted the assignment and kept only the journal change with the original baseline | 1 | `24 measured coupled cells, 25 in the baseline`, `Stale coupled cell: Inbox -> Journal` |
| Also removed `Inbox -> Journal` from the baseline | 0 | `Ran 4 tests`, `OK` |
| Added `def broken(` in `coordinator/overnight/zz_frdp_bad.py` after the valid files | 1 | `frdp_baseline: unexpected EOF while parsing (zz_frdp_bad.py, line 1)` |
| Set `Route.units` to an empty array in `policy/fr_dp.json` | 1 | `frdp_baseline: Route: no code units` |
| Repeated the first pair in the baseline array | 1 | `frdp_baseline: policy/fr_dp_baseline.json contains duplicate cells` |

## Gate finding proof

The replay used the real 92-edge graph, then removed only `Close -> Drive`
from the working graph before ordering the jobs. It wrote the 24 measured pairs
to the fixture baseline and ran
`tests.test_frdp_baseline.FrdpBaselineTests.test_baseline_can_only_shrink` in
detached worktrees with `python3`. The committed main policy and source were
still scanned normally.

- Reviewed head `1cde42f5` exited 1. It printed
  `24 measured coupled cells, 24 in the baseline` and rejected
  `Gate -> Drive` and `Stall -> Drive` as additions since origin/main.
- Checked commit `0b04f5bf` exited 0 on the same replay. The count fell from
  25 to 24, and both pairs were already in the raw graph on main.

The following sweep starts with the scanner output and checks each single-edge
removal with the proposed baseline set to the resulting measured cells.

```python
from tests.test_frdp_baseline import above_diagonal, baseline_findings, measured_graph

jobs, raw = measured_graph()
before = set(above_diagonal(jobs, raw))
rotated = 0
shrunk_and_rotated = []
for removed in sorted(raw):
    branch_edges = raw.copy()
    del branch_edges[removed]
    measured = above_diagonal(jobs, branch_edges)
    updated = set(measured)
    problems = baseline_findings(updated, measured, before, raw)
    assert not problems, (removed, problems)
    if updated - before:
        rotated += 1
        if len(updated) < len(before):
            shrunk_and_rotated.append(" -> ".join(removed))

print(f"Accepted {len(raw)} of {len(raw)} single-edge removals with a matching baseline.")
print(f"{rotated} removals moved existing edges above the diagonal.")
print(f"{len(shrunk_and_rotated)} moved existing edges above the diagonal and reduced the count.")
print(", ".join(shrunk_and_rotated))
```

The sweep accepted all 92 removals. In 23 cases an existing edge moved above the
diagonal, including all 7 cases the gate named that also lowered the count.
`python3 -m unittest -v tests.test_frdp_baseline` passed all 4 tests, including
the three new cases for a valid shrink, a higher count formed from an existing
edge, and a genuinely new coupled edge at the same count.
