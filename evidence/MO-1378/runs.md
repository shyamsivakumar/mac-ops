# MO-1378 Empirical Runs (Harness Speed Rules Slice 2/2)

Refs #1378.

## What changed
1. `coordinator/bin/gate_bar.py`: Added `Size guidance (Shyam, 2026-12-01)` to `_MERGE_BAR` (150-line/3-file PR cap is guidance for product repos; builder may exceed when splitting would only create a dependent chain of PRs; judge on findings, not size alone; new files under `web/` changing no existing behavior are never re-cut for size; keep paper-only, review holds, `mac-ops`, and landing rules intact) and clarified in `SEVERITY_BAR` that a gate round with only minor findings passes.
2. `coordinator/bin/coordq`:
   - Added `strict=True` parameter to `size_class()` and `size_class_counts()`; in `pr_size()`, set `strict = repo in SIZE_STATUS_REPOS` (`shyamsivakumar/mac-ops`). Product repos exempt `is_new_web_only(files)` as `"ok"` and classify oversized non-web PRs as `"over_cap"` (never `"recut"`), while `shyamsivakumar/mac-ops` keeps strict `recut` and `mac-ops/size` enforcement unchanged.
   - Passed `guidance=(repo not in SIZE_STATUS_REPOS)` to `gate_policy.size_text()` in `gate_sizes()`.
   - Scoped `recutHeads` skipping to `repo in SIZE_STATUS_REPOS` so already-open product PRs previously flagged for recut immediately route to the gate.
   - Updated `cmd_fix()` to refuse minor-only gate rounds and instruct fixers to push fixes in a single round (skip minors).
3. `coordinator/bin/ticket`:
   - Passed `guidance=(repo not in STRICT_SIZE_REPOS)` to `size_text()` in `cmd_gate()`.
   - Updated `check_body(..., repo=None)` and `cmd_open()` so product repos treat 150-line/3-file limits as guidance while `shyamsivakumar/mac-ops` (and default `repo=None`) stays strict.
   - Updated `cmd_size()` to print `new-web-only exemption` or advisory `size guidance:` for product repos instead of failing on size alone, while keeping `shyamsivakumar/mac-ops` strict and keeping `edited_proof_or_test` strict everywhere.

## Failure paths checked
- **Oversized `web/` addition on `shyamsivakumar/mac-ops`**: `coordq.pr_size` returns `"recut"`, `post_size_status` posts `"failure"`, `gate_sizes` omits `web/` exemption, `ticket.cmd_size` exits 1 (`test_coordq_pr_size_and_gate_sizes_product_guidance_vs_mac_ops_strict`, `test_ticket_check_body_and_cmd_size_product_guidance_vs_mac_ops_strict`).
- **Edited existing test on product repo**: `ticket.cmd_size` still exits 1 (`test_ticket_check_body_and_cmd_size_product_guidance_vs_mac_ops_strict`).
- **Minor-only gate round passed to `coordq fix`**: `cmd_fix` refuses to spin up an unnecessary fixer thread (`test_coordq_cmd_fix_skips_minor_only_and_uses_single_round_prompt`).
- **Multi-file oversized backend PR on product repo**: `coordq.pr_size` returns `"over_cap"` (never `"recut"`), `ticket.check_body` and `ticket.cmd_size` allow it with advisory guidance.
