# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `74f6ad01e89bea33a0b7b7ae3925aa2bde8b4a92`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 64

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 12883 -> 12987; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 1803 tests ran (unittest exited 0, selftest exited 0) | 63.7 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.2 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 8.2 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 70 findings, all in the baseline | 0.2 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 1.0 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.1 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-bb1g17ko -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-bb1g17ko/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.6 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.3 |
| python syntax: coordinator/bin/learner.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/bin/learner.py` | passed |  | 0.0 |
| python syntax: evidence/MO-1709/check-closure-carry.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' evidence/MO-1709/check-closure-carry.py` | passed |  | 0.0 |
| python syntax: tests/test_learner_tick.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_learner_tick.py` | passed |  | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.

## Closure receipt rollover

With the new cases overlaid on `abfe3afa4b04834b6e0efdc9db18d4c692476148`, the two new tests in `tests.test_learner_tick` reported `FAILED (failures=2)`. The scheduled proof reproduced a stale card at tick 50. On the fix, `python3 -m unittest tests.test_learner_tick tests.test_learner_levers tests.test_learner_deep` reported `Ran 23 tests` and `OK`.

`TZ=Europe/Istanbul python3 evidence/MO-1709/check-closure-carry.py` printed `The card stayed withdrawn after the closure aged out of the raw journal window and returned after a validated start.` All writes in this proof target a temporary journal and board. The replay case seeds from a prior receipt and checks both a restart and a missing restart. The liveness case closes a ticket using a different repository casing.

## Closed dependency regression from #1868

With the new test overlaid on base `837fc15dceb9b07f7d8b6942355fd4d25e2dac47`, `python3 -m unittest tests.test_learner_tick` reported `Ran 17 tests` and `FAILED (failures=4)`. The latest recommendation still targeted the dependency after a close, abandonment, closed-issue refusal, or same-timestamp close that followed a start. With the fix the learner suites reported `Ran 21 tests` and `OK`.

`TZ=Europe/Istanbul python3 evidence/MO-1709/check-closed-target.py` ran the scheduled tick with a temporary journal, drive log, and board. It printed `One tick left the board empty. Two ticks published #9 for #42. Closing #9 withdrew the card despite a later refusal.`

`TZ=Europe/Istanbul python3 evidence/MO-1709/check-tick-receipt.py` printed `Unknown wait survives one unreadable row. Idle is 4 (6 minus 2).` It also printed `A failed journal append returns a learner alarm.`

## Historical replay

`TZ=Europe/Istanbul python3 evidence/MO-1709/replay.py 2026-12-03T12:00 2026-12-03T19:30` reported zero unreadable rows. Counts are unique tickets within each reason. A ticket may appear under more than one reason.

| Tick | Idle (max minus live) | Waiting by reason |
| --- | --- | --- |
| 12:00 | unknown | coupled_cell (2); dependency (22); unknown (8) |
| 12:30 | 2 (6 - 4) | coupled_cell (3); dependency (33); unknown (16) |
| 13:00 | 1 (6 - 5) | coupled_cell (8); dependency (30); unknown (5) |
| 13:30 | 2 (6 - 4) | coupled_cell (7); dependency (29); function_claim (1); unknown (4) |
| 14:00 | unknown | coupled_cell (8); dependency (29); file_claim (1); function_claim (1); unknown (4) |
| 14:30 | 4 (6 - 2) | coupled_cell (10); dependency (24); file_claim (2); unknown (4) |
| 15:00 | unknown | coupled_cell (17); dependency (16); file_claim (1); function_claim (1); unknown (5) |
| 15:30 | 4 (6 - 2) | coupled_cell (20); dependency (12); file_claim (3); function_claim (1); unknown (2) |
| 16:00 | unknown | coupled_cell (17); dependency (12); file_claim (3); function_claim (2); unknown (2) |
| 16:30 | unknown | coupled_cell (18); dependency (12); unknown (3) |
| 17:00 | unknown | coupled_cell (15); dependency (15); file_claim (1); unknown (3) |
| 17:30 | unknown | coupled_cell (13); dependency (15); file_claim (2); unknown (2) |
| 18:00 | unknown | coupled_cell (14); dependency (15); file_claim (1); review_queue (1); unknown (2) |
| 18:30 | unknown | coupled_cell (11); dependency (15); file_claim (2); review_queue (1); unknown (2) |
| 19:00 | unknown | dependency (14); file_claim (6); function_claim (1); review_queue (1); unknown (2) |
| 19:30 | 1 (6 - 5) | dependency (12); file_claim (6); function_claim (1); review_queue (1); unknown (13) |

`TZ=Europe/Istanbul python3 evidence/MO-1709/lever-replay.py` reported the same top lever before and after the fix at 13:00 and 13:30. Both entries named #1650 and the same eight tickets. Six intervals had capacity samples totaling 14 observed idle builder-ticks while work was blocked. The other ten have unknown capacity. The #1620 dependency and the coupled cell first appeared at 12:00. The runner.py whole-file claim first appeared at 14:30. Top recommendations for those examples remain UNVERIFIED in this window.

## Automatic actions

`python3 evidence/MO-1709/claim-rollback-probe.py` printed `The current rollback API restored runner.py while another live claim held runner.py::two.` The exact #1709 scope check passed for learner.py and failed for claims.py, coordq and ticket. The 24-hour journal sample ending at 19:10 Istanbul time on December 4 contained six learner ticks, zero actions, zero rollbacks and zero unreadable rows. Action replay, rollback within two ticks, and overnight gain remain UNVERIFIED.
