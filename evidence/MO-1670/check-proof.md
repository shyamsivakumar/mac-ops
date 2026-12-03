# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `c3a412fb43341e1286b1babaf4037d527ad9839f`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 159

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 7762 -> 8066; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 1750 tests ran (unittest exited 0, selftest exited 0) | 159.0 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.1 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 38.6 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 70 findings, all in the baseline | 0.2 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 0.9 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.1 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-zxr192vo -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-zxr192vo/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.5 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.3 |
| python syntax: coordinator/overnight/lane_watch.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/overnight/lane_watch.py` | passed |  | 0.0 |
| python syntax: tests/test_lane_watch_runner.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_lane_watch_runner.py` | passed |  | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.

## MO-1670 canary read proof

- On base `9572962107cb549adaef5b49ff3fabfb58d56dd0`, `python3 -m unittest tests.test_lane_watch_runner` exits 1 with `ModuleNotFoundError`. With the new test copied into a detached checkout of the base, the flag-off case passes and the switched case fails with `checked=6 skipped=0` instead of `checked=5 skipped=1`.
- On the checked source, the same test command reports `Ran 2 tests` and `OK`. The tests drive the queue runner in separate processes with a fake provider. They verify 24 legacy reads with the flag off, and six completion rows with zero lost or duplicated rows with the flag on. They exercise a changed run, a malformed head, a locked journal with spool recovery, and repeat reads.
- `python3 scripts/design_matrix.py --frdp <ref>` reports 24 coupled cells above the diagonal at base and head. Stall → Dispatch evidence moves from `lane_watch.py:483` to `:489`. The shared config loader adds a below-diagonal Stall → Intake edge at `:458`.
- The backend-name grep from #1694 over core files drops from 469 to 468 sites in 21 files. At historical commit `40f59c51` it gives 451 sites in 21 files. The original pattern for the ticket's 453-site number is UNVERIFIED. The only direct read left in `lane_watch.py` is the flag-off call.
- The M0 locality meter with `--squash-only --seam lane_watch.py` counts 3 historical seam PRs at both refs, with 2 of 3 (66.67%) touching multiple FRs and 0 touching coordq. Live cutover and the next 20 merged seam PRs are UNVERIFIED.
