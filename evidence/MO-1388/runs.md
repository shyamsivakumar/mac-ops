# MO-1388 · Lane close step leaves product-repo issues open after PR merges on PASS

## Baseline red (empirical evidence on live merged `alpha-agent` issues before fix)
- Six merged `alpha-agent` issues passed Astra gate and merged, then failed `ticket close` via `close_check.run_check` with `scope: fail - outside the ticket's stated scope: ...` on legitimate non-excluded companion/evidence files:
  - `#530` (PR `#602`, still open): `evidence/AT-94/channel-learning-proof.cjs`
  - `#555` (PR `#596`), `#550` (PR `#595`), `#566` (PR `#601`), `#567` (PR `#599`), `#591` (PR `#597`): `web/package.json`, `web/src/pages/home.css`, `web/src/fixtures/home/*.json`, `bot1/scripts/w12_admin_proof.cjs`, deleted `.agents/`.
- `coordinator/bin/ticket` `main()` did not catch `Refuse`, so permanent refusals exited `1` identically to transient `GhError`.
- `lane_driver.close_after_merge` permanently locked `ledger[after-merge:...] = "close failed"` on any `CalledProcessError` without retrying transient GitHub / T3 / timeout failures.

## Change
1. `coordinator/bin/close_check.py`: added `strict=True` to `item_scope` and `strict_scope=True` to `checklist`; `run_check` passes `strict_scope=(repo == MAC_OPS_REPO)` and skips the `mac-ops`-only MO-1068 cost-report GitHub lookup outside `MAC_OPS_REPO`. Outside `mac-ops`, unreadable diffs (`error`) and explicit `Out:` / `## Out of scope` exclusions still fail closed, while non-excluded companion/evidence files reviewed by the gate pass. `mac-ops` stays 100% strict.
2. `coordinator/bin/ticket`: caught `Refuse` in `main()` -> exit code `2` (distinguishing permanent refusals from exit `1` transient `GhError`).
3. `coordinator/overnight/lane_driver.py`: added `CLOSE_TRANSIENT_RETRIES = 3`; `close_after_merge` catches `(CalledProcessError, TimeoutExpired)` and retries transient errors (timeouts, non-2 exits, `"timed out"`, `"t3 call "`) up to 3 times before locking `close failed` and raising an owner card; permanent exit-2 refusals still lock immediately.

## Verification
- `python3 -m unittest -v tests.test_lane_close_product_scope_proof tests.test_close_check tests.test_ticket_preflight` -> PASS
- `python3 scripts/mac_ops_fast_check.py --proof evidence/MO-1388/check-proof.md` -> see `evidence/MO-1388/check-proof.md`.
