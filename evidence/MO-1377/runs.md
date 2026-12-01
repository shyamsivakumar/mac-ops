# MO-1377 Verification Runs

## Scope
Harness speed rules (1/2) per Shyam (2026-12-01):
1. Raise builder turn cap from 20m (`1200s`) to 45m (`2700s`) in `coordinator/overnight/turn_cap.py`, `coordinator/overnight/lane_driver.py`, `coordinator/config/AGENT-RULES.md`, and `coordinator/overnight/selftest.py` (`turncap` test updated from `1200s` to `2700s` to match the intentional rule change).
2. Gate rounds with only minor findings pass immediately via `gate_policy.minor_only_pass()` wired into `complete_pass()`, `pass_lines()`, and `lane_driver.gate_verdict()` (rejecting majors, empty findings, missing/failing `CHECK` or `PROVIDES`, and JSON/prose verdict conflicts).
3. Fixer prompts in `lane_driver.py` push fixes in one round (skip minors, no extra self-gate loop, 45m turn cap).
4. Add `gate_policy.is_new_web_only()` + `size_text(..., guidance=True)` and exempt new-only `web/` files in `lane_driver.fail_size()` so new files under `web/` are never re-cut for size.

## Green Proof
Command:
```bash
python3 -m unittest \
  tests/test_harness_speed_rules_proof.py \
  tests/test_deletion_only_wire_proof.py \
  tests/test_deletion_only_proof.py \
  tests/test_merge_repo_pr_pass_proof.py -v
```
Result:
```
Ran 19 tests in 0.191s
OK
```

Selftest:
```bash
python3 coordinator/overnight/selftest.py
```
Result: `PASS turncap`, `PASS gate-round-cap`, `PASS gate-pipeline`, `PASS merge-pass`, `PASS held-merge`, `PASS stop-rules`.

## Runtime Size
`3` code files (`coordinator/bin/gate_policy.py`, `coordinator/overnight/lane_driver.py`, `coordinator/overnight/turn_cap.py`), `68` runtime lines (`48+ / 20-`).
Note: `coordinator/overnight/selftest.py` updates only the `turncap` threshold (`1200 -> 2700`) because this ticket intentionally raises `turn_cap.CAP_SECONDS` from 20m to 45m.

## Fast Check
Recorded in `evidence/MO-1377/check-proof.md`.
