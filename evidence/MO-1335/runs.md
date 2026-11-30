# MO-1443 (#1335) — Per-ticket `merge:shyam-review` hold proof

## Verification
- `coordinator/overnight/selftest.py` (`merge-pass`):
  - Normal `MERGE_REPOS` PR without `merge:shyam-review`: merges, closes, fast-forwards (`actions=["merge", "close", "ff"]`).
  - `merge:shyam-review` on linked issue (`issue_labels=("merge:shyam-review",)`): zero `gh pr merge` calls, raises `manual-merge-TNR-20`, settles ledger (`held by merge:shyam-review`).
  - `merge:shyam-review` on PR (`pr_labels=("merge:shyam-review",)`): zero `gh pr merge` calls, raises `manual-merge-TNR-20`, settles ledger (`held by merge:shyam-review`).
  - Unreadable issue labels (`issue_labels=None` raising `RuntimeError`): fails closed (`no merge until it is`, zero merges, ledger unsettled for retry).
  - `gate_policy.build_gate_brief(..., manual=True)` emits `"Shyam merges passed PRs himself"` with no `gh pr merge`.
  - `coordq.HOLD_REASONS` includes `"shyam review hold"`.
- Runtime size: `94` code lines across `3` code files (`gate_policy.py`, `lane_driver.py`, `coordq`); `22` lines in `selftest.py`.
