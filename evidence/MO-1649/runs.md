# MO-1649 placement proof

The baseline is `11480e246273d8c1eee3cfe905fc4601e549f5ce`. The journal recorded earlier deferrals while #1745 held `route.py`. That PR has merged, and the claim preview passed for the two source paths and ticket evidence.

## Red and green

- `python3 -m unittest tests.test_route_place_one_place` in a detached baseline worktree returned `ModuleNotFoundError: No module named 'tests.test_route_place_one_place'`.
- With only the proof copied outside that worktree as `test_route_place_one_place.py`, `PYTHONPATH=<proof-directory> python3 -m unittest test_route_place_one_place` ran six tests. It reported `AttributeError: module 'route' has no attribute 'place'` and returned Amp for local configuration inputs (`AssertionError: 'amp' != 'local'`). The configured local handoff and the iOS alias exposed the eligibility and dispatch mismatch.
- `python3 -m unittest tests.test_route_place_one_place` on the branch ran six tests. The queue fixture used production dispatch and reconciliation with fake launches and reads. It reported `Placement queue: 2 jobs, 2 job_ended rows, 0 lost, 0 duplicates.` The flag-off inputs retained the existing local and overflow decisions. A simulated write failure left one completion pending, and the next drain recorded it once.

## Review regression

- `python3 -m unittest tests.test_route_place_one_place.RoutePlacementTests.test_bridge_placement_does_not_change_across_provider_reset` on the first PR head with the new test returned `AssertionError: Tuples differ: (False, True) != (True, True)`. A reset could expire between admission and launch at fixed host load.
- The same test passes with `OK` after removing the bridge's provider mapping. The bridge uses Route for local pins and load. Route still ranks learned pressure for callers supplying manifests and active counts. The current bridge does not supply them.
- The gate scope checker rejects `coordinator/bin/coordq`, `coordinator/config/tickets.json`, and `coordinator/bin/cli_runner.py`. Carrying one placement through live admission and dispatch and wiring live manifests and learned capacity needs a coordinator re-cut.

## Locality

- `python3 scripts/locality.py 9f6f73a1ec12969d0feec29287ad4edd633d8ce2..<tip> --squash-only --seam place,eligible,choose --pair coordinator/bin/orb_bridge.py::place,coordinator/bin/route.py::choose` returned six merged seam PRs at both the base and branch tip. Five touched at least two FRs (83.33%). Zero touched both paired functions. The next 20 merged seam PRs are UNVERIFIED.
- `python3 scripts/design_matrix.py --frdp <ref>` returned 24 coupled cells at each ref. The Route-to-Dispatch evidence site moved from `orb_bridge.py:186` to `orb_bridge.py:209`. Dispatch-to-Route stayed at `coordq:85`.
- `git grep -n -E "^def (place|eligible)\(|live_local < slots and load < limit" <ref> -- coordinator/bin/route.py coordinator/bin/orb_bridge.py` found one legacy threshold branch on each ref and zero then one `route.place` definition. The flag-off branch is retained for rollback.
- The grep used by #1654 counted matches for `t3_thread_|t3mcp|threadId|ORB_DISPATCH|['"]T-|codex exec|claude -p|pi -p` with `git grep -noIE` in `coordinator/bin` and `coordinator/overnight`, excluding `t3_runner.py`, `amp_runner.py`, `cli_runner.py`, and `orb_dispatch.py`. It returned 464 sites in 21 core files for both the base and branch. It returned 451 sites in 21 files at `40f59c51`. The recipe behind the issue's historical 453 is UNVERIFIED.
