# MO-1648 Amp runner proof

Base `3002f210156f7e58ca460233472d43f24c289a06`. The proof uses the real queue and journal with fake provider commands.

- On the base, `python3 -m unittest tests.test_runner_amp_adapter` exited 1 with `ModuleNotFoundError: No module named 'tests.test_runner_amp_adapter'`. Running the initial ten-case fixture against the detached base with `python3 -m unittest discover -s <branch>/evidence/MO-1648 -p amp_adapter_proof.py` also failed. It ran 10 tests and reported 5 failures and 3 errors. The base exposed a native receipt, retried a missing acknowledgement, and lacked whole-job stop.
- At reverted commit `0cdb2c4e3679ab40fd8c9bc7dc3e14fbd47a42d3`, `python3 -m unittest tests.test_route_place_one_place tests.test_lane_watch_runner` failed the placement proof. The launch fixture received `runner:…` in place of `T-overflow-builder`.
- On the rebuild, `python3 -m unittest tests.test_runner_amp_adapter tests.test_route_place_one_place tests.test_lane_watch_runner` covers the default, explicit rollback, and the unchanged placement and canary proofs. Amp completion output reads `2 expected job_ended rows, 2 recorded after journal failure and rollback, 0 lost, 0 duplicates`. The placement output reads `2 jobs, 2 job_ended rows, 0 lost, 0 duplicates`.
- The Amp proof exercises one real CLI error parser with fake subprocess replies. It reports `Confirmed CLI 429: one refusal, one retry, one accepted launch.` An ambiguous acknowledgement leaves the request reserved. A failed registry write after acceptance recovers the native ID from a separate receipt without a second launch.

- The same proof confirms that a throttled transcript after archive defers settlement until the final transcript can be read. It also checks that a malformed registry stays intact and sends zero launches with the flag on and off.

## Locality and backend names

- `python3 scripts/locality.py --squash-only --seam orb_bridge.py,orb_dispatch.py,amp_runner.py 40f59c51..<ref>` reports 12 merged seam PRs at both the base and rebuild tip. Four touched multiple FRs (33.33%). Median FRs per PR is 1. The local commit and the next 20 merged seam PRs are outside the historical sample.
- `python3 scripts/design_matrix.py --frdp <ref>` reports 24 above-diagonal cells and 93 directed evidence sites at both refs. Comparing the printed FR and DP edges and their source paths gives an empty difference after stripping line offsets.
- `git grep -noIE '<pattern>' <ref> -- coordinator/bin coordinator/overnight <adapter exclusions>` used the pattern `t3_thread_|t3mcp|threadId|ORB_DISPATCH|['"]T-|codex exec|claude -p|pi -p`. Excluding `t3_runner.py`, `amp_runner.py`, `cli_runner.py`, and `orb_dispatch.py` gave 21 files and 471 sites on the base and 21 files and 474 sites on the rebuild. Also excluding `orb_bridge.py`, which this ticket names as an adapter, gave 20 files and 457 core sites at both refs. The older filter gives 21 files and 451 sites at `40f59c51`. The recipe behind the ticket's historical 453 is UNVERIFIED.
- `git grep -n -F 'orb.launch(' <ref> -- coordinator/bin/orb_bridge.py` reports one site at base and one on the rebuild. Both paths use the same launch function.

Provider-live completion counts and the next 20 merged seam PRs are UNVERIFIED.
