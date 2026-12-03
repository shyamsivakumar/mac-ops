# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `9cd02010b91ed014d885d2ad154863ae96410144`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 91

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 21062 -> 21421; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 1705 tests ran (unittest exited 0, selftest exited 0) | 90.8 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.2 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 39.2 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 70 findings, all in the baseline | 0.1 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 1.3 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.1 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-1flhzzsj -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-1flhzzsj/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.7 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.2 |
| python syntax: coordinator/bin/t3_runner.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/bin/t3_runner.py` | passed |  | 0.0 |
| python syntax: tests/runner_t3_adapter_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/runner_t3_adapter_proof.py` | passed |  | 0.0 |
| python syntax: tests/test_runner_t3_adapter.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_runner_t3_adapter.py` | passed |  | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.
## R2a adapter evidence

- Base `e40ab0932535d8e3f9f370acfcbd6c794177d89a` includes #1626 and the shared config loader from #1688. `python3 -m unittest tests.test_runner_t3_adapter` exited 1 in a detached base checkout with `ModuleNotFoundError: No module named 'tests.test_runner_t3_adapter'`. It exited 0 on the checked commit with `Ran 5 tests` and `OK`.
- `python3 -m unittest tests.test_runner_t3_adapter tests.test_runner_port_shadow_gate tests.test_journal_no_silent_drop tests.test_part_map` reported `Ran 14 tests`, `OK` and `part map: 15 parts, 75 files, 0 unowned, callers match the graph`.
- The adapter transport fixture exercised launch, send, interrupt, read and list with a real journal, file locks and the existing SQLite spool. Two terminal jobs produced two rows after replay, with zero lost rows and zero duplicates. The completion result and row contain the caller's key and head and the normalized outcome. A separate failed-write test proves delivery on retry from the captured completion.
- `git grep -nE 'import t3_runner|from .*t3_runner|T3Runner\('` over coordinator/bin and coordinator/overnight, excluding the new adapter, returned zero matches. `git diff --exit-code e40ab093 HEAD -- coordinator/config/tickets.json coordinator/bin/inbox.py coordinator/bin/coordq coordinator/overnight/lane_driver.py` exited 0. The flag-off test exercised missing, false, malformed and non-boolean config values, with zero native commands and one legacy row.
- `python3 scripts/design_matrix.py --frdp HEAD` in both pinned checkouts produced identical output. There were 25 above-diagonal cells, including the existing Dispatch to Journal site at `coordinator/bin/coordq:30` and Dispatch to Intake at `coordinator/bin/coordq:2156`.
- `git grep -noIE` over coordinator/bin and coordinator/overnight, excluding the four named adapters, counted occurrences of `t3_thread_|t3mcp|threadId|ORB_DISPATCH|['"]T-|codex exec|claude -p|pi -p`. Historical commit `40f59c51` yielded 21 files and 451 sites. The PR base and checked commit each yielded 21 files and 463 sites. The ticket quotes 453 historical sites. Its original grep pattern is unavailable, so that exact historical count is UNVERIFIED. The reproducible comparison shows no new core references.
- `python3 scripts/locality.py --squash-only --seam t3_runner.py,runner.py,cli_runner.py 9f6f73a1ec12969d0feec29287ad4edd633d8ce2..e40ab093` counted 1 merged runner PR, 0 multi-FR PRs and 0 coordq PRs. The pre-merge branch has the same merged counts. Using the frozen gate selectors `cmd_gatekeep,gate_candidates,build_gate_brief,gate_request,drain,gate_policy.py`, the M0 policy file records 72 of 85 (84.71%), and the actual base policy reports 71 of 85 (83.53%). The next 20 merged seam PRs, kill criteria, and live T3 cutover remain UNVERIFIED.
