# MO-1642 queue migration proof

On origin/main at `5e95504b00562d0ea488bb221d1d4cf121385815`, with only the new probe present, run:

```sh
python3 -m unittest discover -s evidence/MO-1642 -p callers_proof.py
```

The base printed `Ran 5 tests` and `FAILED (failures=2, errors=2)`. In the mixed-item case, `AssertionError: 'invalid item' not found in ''` showed that overnight treated a partially malformed snapshot as usable. The new code printed `Ran 5 tests` and `OK`.

`python3 -m unittest tests.test_queue_file_callers_proof` printed `Ran 6 tests` and `OK` on the base because #1740 had already merged the supervisor tests. The six tests also passed in the focused run with `tests.test_queue_file_proof`, `tests.test_queue_file_callers_ticket_lane`, `tests.test_coordq_capacity`, `tests.test_scope_fail_board_proof`, `tests.test_archive_failed_proof` and `tests.test_board_pr_actions`. The combined run printed `Ran 65 tests` and `OK`.

`rg -n 'queue\.json' coordinator/bin coordinator/overnight --glob '!*.md' --glob '!*selftest*' --glob '!queue_file.py'` counted 25 matching lines on the base and 14 after the patch. The count includes the unrelated decision queue basename. There are zero literal references in the migrated functions and 13 exact queue basename lines in the rest of the scanned runtime. They include the dispatch alarm, failed item archive, the supervisor call site, and readers in ticket, coord-watch and lane_driver.

`python3 scripts/design_matrix.py --frdp origin/main` and `python3 scripts/design_matrix.py --frdp` both printed `coupled cells above the diagonal: 24`. The first evidence for Drive to Dispatch stayed at `coordinator/overnight/lane_driver.py:33`. The Gate to Dispatch and Recover to Dispatch evidence sites shifted with the diff in coordq. `python3 -m unittest tests.test_design_matrix` printed `Ran 1 test` and `OK`.

The ticket's planning baseline is 6 PRs, with 1 touching coordq and 0 touching both. Running `scripts/locality.py` on the range in `policy/locality_baseline.json` with `--squash-only --seam read_queue_state,pass_once,queue_items,read_queue,gate_live,load_for_dispatch --pair coordinator/bin/coordq::load,coordinator/overnight/overnight::read_queue_state` returned 6 PRs, 2 touching coordq, 5 touching at least two FRs and zero touching the selected pair. The meter includes other functions named `read_queue` and asks whether a selected PR touched any part of coordq. Its coordq count therefore measures a broader set than the plan's count. The next 20 merged seam PRs are UNVERIFIED.
