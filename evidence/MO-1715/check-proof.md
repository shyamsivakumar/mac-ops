# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `25f6e436a765b5685062161c2be2130029e9761a`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 197

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 16464 -> 17072; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 1910 tests ran (unittest exited 0, selftest exited 0) | 196.8 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.2 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 44.5 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 70 findings, all in the baseline | 0.2 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 1.8 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.3 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-_wytrqhj -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-_wytrqhj/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 1.6 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.3 |
| python syntax: coordinator/bin/learner.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/bin/learner.py` | passed |  | 0.1 |
| python syntax: evidence/MO-1715/replay.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' evidence/MO-1715/replay.py` | passed |  | 0.1 |
| python syntax: evidence/MO-1715/self-review-proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' evidence/MO-1715/self-review-proof.py` | passed |  | 0.1 |
| python syntax: tests/test_learner_deep.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_learner_deep.py` | passed |  | 0.1 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.


## Learner proof

- Red on `origin/main` at `abdad60d524c51b1cedd8a784196c899bc96dfb4`. `python3 -m unittest tests.test_learner_deep` exited 1 with `ModuleNotFoundError: No module named 'tests.test_learner_deep'`.
- Green on the code commit above. `python3 -m unittest -v tests.test_learner_deep tests.test_part_map tests.test_history_store tests.test_alarm_heal_proof.AlarmHealProofTest.test_unreadable_board_keeps_behavior_and_logs` ran 7 tests and printed `OK`. The part map reported 15 parts, 81 files and zero unowned files. The fixtures cover all five query families, boundary timestamps, gate queue evidence and both score outcomes.

### Replay

`env PYTHONPATH=. python3 evidence/MO-1715/replay.py` read from the configured history adapter.

```text
History store version 1 journal rows 28308 event types 73
Finding totals {'bug_classes': 2, 'slow_steps': 65, 'wasted_builds': 2}
Review slots evidence 6 ['events-2026-11.jsonl:30631', 'events-2026-11.jsonl:30636', 'events-2026-11.jsonl:30688'] tickets 0 []
Function locks evidence 824 ['events-2026-12.jsonl:12711', 'events-2026-12.jsonl:12714', 'events-2026-12.jsonl:12726'] tickets 33 ['shyamsivakumar/mac-ops#1581', 'shyamsivakumar/mac-ops#1617', 'shyamsivakumar/mac-ops#1619']
Stacking evidence 3 ['events-2026-12.jsonl:22002', 'events-2026-12.jsonl:22003', 'events-2026-12.jsonl:22004'] tickets 0 []
#1620 first evidence 115 ['events-2026-12.jsonl:18652', 'events-2026-12.jsonl:18653', 'events-2026-12.jsonl:18654'] tickets 24 ['shyamsivakumar/mac-ops#1627', 'shyamsivakumar/mac-ops#1630', 'shyamsivakumar/mac-ops#1632']
runner.py split no matching evidence
Repeat findings no matching evidence
Bug classes evidence 36 ['events-2026-12.jsonl:11513', 'events-2026-12.jsonl:11514', 'events-2026-12.jsonl:18523'] tickets 11 ['shyamsivakumar/mac-ops#1568', 'shyamsivakumar/mac-ops#1619', 'shyamsivakumar/mac-ops#1620']
Wasted builds evidence 69 ['events-2026-12.jsonl:10217', 'events-2026-12.jsonl:10225', 'events-2026-12.jsonl:10965'] tickets 52 ['shyamsivakumar/mac-ops#1446', 'shyamsivakumar/mac-ops#1456', 'shyamsivakumar/mac-ops#1469']
Co-change coupling no matching evidence
Previous predictions 23 scored 23 met 18
PR #1694 journal events {'attempt_started': 1, 'gate_queued': 1, 'gate_verdict': 1, 'launched': 1, 'merge_held': 1, 'merged': 1, 'proof_run': 1, 'scope_checked': 1}
Deferrals while the blocker held a whole runner.py claim 7 [('events-2026-12.jsonl:18323', ('1689', 'events-2026-12.jsonl:18321')), ('events-2026-12.jsonl:18327', ('1632', 'events-2026-12.jsonl:18321')), ('events-2026-12.jsonl:18328', ('1633', 'events-2026-12.jsonl:18321'))]
```

The gate timing measures queue-to-launch delay. It leaves the cause of the delay open. The runner.py join shows a live claim during seven deferrals. The deferral rows name a coupled cell, so the join leaves the effect of splitting the file unverified. The journal records no post-merge findings for #1694 and no landed file sets for the co-change query in this replay. The fixtures exercise repeated findings and landed file pairs.

### Failure paths tested

- Mid-wait change. `test_predicted_drop_stays_pending_until_next_window_closes` moves the same prediction from pending to scored when the journal covers the next 24 hours. It exercises a decrease and a count that stays flat.
- Bad input and partial input failure. `test_multiple_queries_and_window` mixes malformed rows and overlaps with valid rows and verifies that the valid rows still produce findings.
- Unreadable journal. `COORD_JOURNAL_DIR=/tmp/mo1715.xTa5Z5/missing-journal PYTHONPATH=. python3 evidence/MO-1715/replay.py` exited 1 and printed `learner replay: cannot read history store (FileNotFoundError)`.
- Multiple inputs. `test_multiple_queries_and_window` checks two findings, two file pairs and two linked gate rows in one replay. Daily 3 and issue creation are outside this slice.

### Baseline repair and scope

On a detached `origin/main` at `113bb27886bed130b7b07d2444d0a342e9deb461`, `python3 -m unittest -v tests.test_alarm_heal_proof.AlarmHealProofTest.test_unreadable_board_keeps_behavior_and_logs` exited 1. The same assertion at line 486 received an `alarm_raised` row for `factory-watchdog` where it expected `[]`. PR #1799 repaired the fixture on `origin/main` at `1a18cd750f969466b61fc725608b2ed5deb2fcc1`. The same alarm test passed on the rebased learner branch.

`python3 coordinator/bin/ticket preflight shyamsivakumar/mac-ops#1715` returned `proof: PASS - exit 0` and `merge: PASS - clean merge with origin/main (0cdb2c4e)`. Scope returned `FAIL - outside the ticket's stated scope: coordinator/PARTS.md, policy/fr_dp.json`. The module requires both companion files for the part map, and the task follow-up authorizes the two changes.


### Builder self-review

Astra found two major issues at `eb3912c3a76a0868f8690857b65be8d91d494ec1`. Zero-baseline forecasts stayed pending after the observation window closed. The function-lock query also treated a successful admission comparison as a wait. The fixes score closed windows and count actual coupled-cell deferrals.

`env PYTHONPATH=. python3 evidence/MO-1715/self-review-proof.py -v` reproduces both cases. The same proof script returned `FAILED (failures=2)` on the first PR head, then `Ran 2 tests` and `OK` on `25f6e436a765b5685062161c2be2130029e9761a`. The live replay after the fixes scored all 23 forecasts.

### Why the ownership files are required

The existing part-map check was run with each ownership file read from `origin/main` in turn while keeping the learner file present. Restoring the old policy returned `part map: no part owns: coordinator/bin/learner.py` and exit 1. Restoring only the old generated map returned `part map: coordinator/PARTS.md differs from source; regenerate with --print` and exit 1. With both companion edits present, the same check returned `81 files, 0 unowned` and exit 0.
