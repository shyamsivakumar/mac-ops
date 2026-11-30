# Item F delete-test feed (from Item H UPSTREAM)

Report-only. Candidates to try deleting **after** a topology loader exists and
the spec covers the behavior. Do **not** delete these in this PR.

## May become data (delete/shrink candidates)

1. `coordq` taskType→model branches duplicating `models.json` routes
2. `gate_policy.merge_mode` / `MERGE_REPOS` once `roles.gate.on_pass` loads
3. `lane_driver.GATE_ROUND_CAP` and waive branching → `policies.round_cap`
4. Size-cap constants in `coordq` / `lane_driver` / briefs → `policies.size`
5. Orb-vs-local dispatch special cases once `roles.*.runtime` is authoritative
6. Reviewer pool order hardcoded outside `models.json` review list
7. Future CRS wiring copy-pasted instead of `topologies.finding_crs`

## Must remain hard (exclude from Item F deletes)

1. `runtime/agents/deny-rules.json` + installer (permissions / Ascend / secrets)
2. Spend-cap and stall enforcement in `coordq spend` / block store
3. Model allowlists as ceilings (spec selects within; cannot invent providers)
4. `git push` to main/master denials
5. `gh pr merge` denials outside `github.com/shyamsivakumar/*`
6. Machine guard that enforces deny-rules before tools run

## Suggested Item F probe order

1. Dry-run: resolve topology for 10 ticket types; assert matches today.
2. Delete one leaf (e.g. a size constant) behind the loader; replay selftests.
3. Only then attempt larger router-branch deletions.
