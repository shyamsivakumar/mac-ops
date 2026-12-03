# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `3a2eedebc665fec978271c6c904e25ef11ffcf25`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 203

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 5575 -> 6158; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 1777 tests ran (unittest exited 0, selftest exited 0) | 203.2 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.2 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 42.7 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 70 findings, all in the baseline | 0.2 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 2.6 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.1 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-8a7x16lk -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-8a7x16lk/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.7 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.3 |
| python syntax: tests/test_coordq_runner_reads.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_coordq_runner_reads.py` | passed |  | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.

## MO-1652 proof

- `python3 -m unittest tests.test_coordq_runner_reads` with the same test file on detached `origin/main` at `b9f5988c9be0a7eef39c7cf8de20d6d8300dce05` exited 1. It reported `AssertionError: 0 != 3` for runner reads and `AssertionError: {'partial': 'one'} != {}` for a failed page. The retry regression also reported `AssertionError: 'follow-up' not found` because the refused send had closed.
- The command on the checked source exited 0 with `Ran 3 tests`, `OK`, and `2 matching job_ended rows, 0 lost, 0 duplicates after retry and flag rollback`.
- `python3 scripts/design_matrix.py --frdp <ref>` reported 24 coupled cells above the diagonal at both refs. The Recover to Dispatch evidence moved from `coordq:272` to `coordq:273`, and Dispatch to Recover moved from `coordq:1454` to `coordq:1498`. Dispatch to Journal remains at `coordq:30`.
- The #1651 `git grep -noIE` pattern over `coordinator/bin` and `coordinator/overnight` excludes the four named adapters and counts `t3_thread_|t3mcp|threadId|ORB_DISPATCH|['"]T-|codex exec|claude -p|pi -p`. It measured 465 to 460 matches in 21 files. The same pattern gives 451 at `40f59c51`. The recipe for the ticket's historical 453 is UNVERIFIED. `git grep -nIE '(call|t3_call)\("t3_thread_(list|read)"' <ref> -- coordinator/bin/coordq` measured 14 to 10 direct calls.
- `python3 scripts/locality.py --squash-only --seam thread_status,active_thread_ids,live,launch_statuses,reconcile_launch_attempts 9f6f73a1ec12969d0feec29287ad4edd633d8ce2..<ref>` measured 5 of 7 merged PRs across multiple FRs at both refs. Filtering those rows to the five functions in `coordinator/bin/coordq` via the meter's `changed_files` measured 4 of 5 at both refs. The next 20 merged seam PRs are UNVERIFIED.
- Astra found a stale receipt could close a running resend. The isolated drain replay on `141c143006a38fc7f82643e41a06b89aecc4acf0` failed with `AssertionError: expected 1 status read, got 0`. The same replay on the checked source reported `2 sends, 1 status read while retry ran, 0 premature completions, 1 finished receipt`. Three consecutive refusals still produced one failed receipt at the retry cap.
