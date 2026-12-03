# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `595df785d4206652a6d2b2c3191a5cd2147233cd`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 164

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 9496 -> 10313; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 1750 tests ran (unittest exited 0, selftest exited 0) | 163.8 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.1 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 39.1 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 70 findings, all in the baseline | 0.2 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 1.0 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.1 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-qfr64wye -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-qfr64wye/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.6 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.3 |
| python syntax: coordinator/overnight/lane_watch.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/overnight/lane_watch.py` | passed |  | 0.0 |
| python syntax: tests/test_lane_watch_runner.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_lane_watch_runner.py` | passed |  | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.

## MO-1670 canary read proof

- On base `9572962107cb549adaef5b49ff3fabfb58d56dd0`, `python3 -m unittest tests.test_lane_watch_runner` exits 1 with `ModuleNotFoundError`. With the new test present in a detached checkout of that base, flag off passes and the switched case fails with `checked=6 skipped=0` instead of `checked=5 skipped=1`.
- On the checked source the test command reports `Ran 2 tests` and `OK`. The two tests drive the CLI in separate processes. They verify 24 legacy reads with the flag off and six completion rows with zero lost or duplicated rows with the flag on.
- The metadata-only `t3mcp call t3_thread_read -` on the archived canary linked in `evidence/MO-1563/canary-run.md` returned `clientRequestIdPresent=false`, `status=completed`, a matching thread and assistant run, and zero pending requests. The fixture failed on the initial reader with `canary completion unavailable (ValueError)`. Replaying that native reply through the fixed CLI into a temporary journal returned `state=ended, final=None (text limited to one character), job_ended=1`.
- With one transient transport failure and one changed run, the reader with no retry reported `checked=4 skipped=2`. The fixed test reports `checked=5 skipped=1` on the first pass. With the journal locked, the sixth completion is spooled and then replayed. A malformed head is refused and repeated reads leave exactly six rows.
- `python3 scripts/design_matrix.py --frdp <ref>` reports 24 coupled cells above the diagonal on base and head. Stall → Dispatch evidence moves from `lane_watch.py:483` to `:489`. The shared config loader adds a below-diagonal Stall → Intake edge at `:458`.
- The backend-name grep from #1694 drops from 469 to 468 sites in 21 core files. At historical commit `40f59c51` it yields 451 sites in 21 files. The original pattern behind the ticket's 453-site number is UNVERIFIED. One direct watch read remains in the flag-off branch.
- M0 with `--squash-only --seam lane_watch.py` counts 3 historical seam PRs at both refs, with 2 of 3 (66.67%) touching multiple FRs and 0 touching coordq. Live cutover and the next 20 merged seam PRs are UNVERIFIED.
