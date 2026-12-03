# MO-1620 verification

## Reviewer permissions

`t3mcp schema t3_thread_launch` on T3 Code 0.1.11 lists
`approval-required`, `auto-accept-edits`, `auto`, and `full-access`. A
local schema probe refused `runtimeMode: read-only` and found no
`toolDenyList`, `approvalPolicy`, or `sandboxPolicy` launch argument.
The installed merge handler checks MCP client access independently of a
thread's runtime mode. Codex's approval-required mode uses a read-only
filesystem sandbox with approvals. Claude's approval-required mode maps
to its default permission mode when there is no separate sandbox policy.

A mocked launch probe on main returned `full-access` for both gate and
prereview. The generated brief for a personal repository outside the
configured merge set included `gh pr merge`. Reviewer permission
denial remains unverified. No gate was launched for either probe.

## Trusted launcher verdicts

The fixture calls the existing trusted lane's verdict reader with local
receipts. It also passes three fixture ballots through the gate's vote
aggregator. The fixture makes no GitHub calls.

`python3 -m unittest -v tests.test_gate_no_merge_access` in a detached
worktree at `bd1ab338143f36f8f627d77f491b9f9cfe3b1439` with only the new
fixture present returned `FAILED (failures=5)`. The lane accepted both
contradictory replies, minor-only normalization lost an indented CHECK
failure, and a contradictory ballot supplied the second vote for PASS
with each of the two verdict labels.

On the branch the command returned `Ran 4 tests` and `OK`. A clean
PASS is still accepted for its own head. An older head and a verdict
missing both evidence lines are refused. The lane reports `SPLIT`
when a PASS contradicts a FAIL marker. Minor-only normalization keeps
an explicit failure from becoming a PASS. The vote aggregator excludes
contradictory ballots and accepts two clean ballots under the existing
quorum rule.

## Unverified

Live merge, actual reviewer tool denials, and green GitHub checks at
merge time remain unverified. The remaining ticket work requires an
enforceable T3 reviewer policy and the non-lane launcher handoff.
