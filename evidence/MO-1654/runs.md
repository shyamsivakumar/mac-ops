# MO-1654 proof runs

## Red and green

- Run `python3 -m unittest tests.test_route_runner_evidence`. With the same test and proof fixture copied into detached base `977294e1744c5de0d6f3885b4cc7e5ce223be837`, it printed `AssertionError: legacy read`, `Ran 2 tests` and `FAILED (failures=1)`.
- The source commit `a57eb6a9bf8a3fdd51d50685df154c7b403623f5` passed the same test. It printed `4 attempts, 3 persisted job_ended rows, 0 lost or duplicated by Route reads`.
- `python3 -m unittest tests.test_route_runner_evidence tests.test_early_end_signal_proof tests.test_router_shadow_default_proof tests.test_runner_t3_adapter tests.test_runner_port_shadow_gate tests.test_coordq_runner_reads tests.test_part_map` printed `Ran 40 tests`, `OK`, and `2 matching job_ended rows, 0 lost, 0 duplicates after retry and flag rollback`.
- A local merge simulation against `0a7507088dd40e764a6247a038154a7017564101` ran `python3 -m unittest tests.test_route_runner_evidence tests.test_ios_m1_orb_setup tests.test_gate_no_merge_access tests.test_part_map`. It printed `Ran 16 tests` and `OK`.

## Review regression

- Astra reproduced a crash on reviewed head `7f7b36e072477e3222c92636b1683544314e1d68`. Isolated `case.pick("early")` with the flag on raised `KeyError 'data'` when a completion omitted data and `AttributeError 'NoneType' object has no attribute 'get'` when data was null.
- Astra also found that a 181-second run with valid checkpoints and a recorded model returned two null heads and the requested model. The expanded `python3 -m unittest tests.test_route_runner_evidence` checks the recorded heads and model for a 181-second run and a verified 30-second run. Both retain the completed score. It reports `6 attempts, 2 malformed completion inputs ignored, 3 persisted job_ended rows, 0 lost or duplicated`.

## Locality

- `python3 scripts/locality.py 9f6f73a1ec12969d0feec29287ad4edd633d8ce2..<tip> --squash-only --seam route.py,runner.py` measured 3 of 5 PRs touching multiple functional requirements on the base (60%). A local squash projection of this change adds one such PR for 4 of 6 (66.67%). Including the live adapter in the seam gives 5 of 10 on the base and 6 of 11 in the projection. The next 20 merged seam PRs are UNVERIFIED.
- `python3 scripts/design_matrix.py --frdp <ref>` reported 24 coupled cells on the base and source commit. Route to Dispatch stayed at `coordinator/bin/orb_bridge.py:193`. Dispatch to Route stayed at `coordinator/bin/coordq:83`. Route to Journal moved from `route.py:16` to `route.py:14`. The generated part map also records Route's direct read through the Dispatch adapter.
- `git grep -nE -e 'statev2[.]sqlite|--no-replace-objects' <ref> -- coordinator/bin/route.py` counted two direct backend access sites on the base and zero on the source commit.
- `git grep -noIE <pattern> <ref> -- coordinator/bin coordinator/overnight` used the pattern `t3_thread_|t3mcp|threadId|ORB_DISPATCH|['"]T-|codex exec|claude -p|pi -p` and excluded `t3_runner.py`, `amp_runner.py`, `cli_runner.py` and `orb_dispatch.py`. It measured 460 sites in 21 files on both the base and source commit. It measured 451 sites in 21 files at `40f59c51`. The recipe for the ticket's historical 453 is UNVERIFIED.
