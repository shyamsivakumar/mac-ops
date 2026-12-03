# MO-1620 verification

## Reviewer launch

At origin/main `b9f5988c9be0a7eef39c7cf8de20d6d8300dce05`, a mock T3 launch received
`runtimeMode: full-access` for both gate and prereview. The non-lane personal repository
brief assigned the merge to the reviewer. The launch guard refused an unreadable base SHA
and mode. An unreadable PR author reached the mocked endpoint.

T3 Code 0.1.11 publishes four launch modes in `t3mcp schema t3_thread_launch`. Local schema
validation refused `read-only`, `toolDenyList`, `sandboxPolicy`, and `approvalPolicy`.
The published T3 merge handler checks MCP client access separately from provider runtime mode.
The existing Claude and pi guards do not supply a thread-specific boundary across both surfaces.
The gate found that supervised mode could park gates on shell approvals. The fix preserves the
existing `full-access` mode at gate and prereview dispatch. The local fixture covers the lane
payload. The non-lane brief puts the merge and landing checklist outside the reviewer role.
T3 merge and push rights still require a separate enforced reviewer policy.

- [T3 Code 0.1.11 merge tool](https://github.com/pingdotgg/t3code/blob/v0.1.11/apps/server/src/mcp/toolkits/pullRequests/handlers.ts#L1128)
- [T3 Code 0.1.11 MCP write access](https://github.com/pingdotgg/t3code/blob/v0.1.11/apps/server/src/mcp/McpToolAccess.ts#L113)

## Trusted launcher

`python3 -m unittest tests.test_reviewer_cannot_merge` was red against origin/main with the new
test present. The initial fixture saw `'full-access' != 'approval-required'` and no
`launcher_merge` entry point. The revised proof checks the preserved lane runtime and the new
merge owner. It exercises one accepted write and five refused cases. It covers a
stale verdict, a changed PR head, a pending check among multiple checks, absent checks, and
unreadable verdict evidence.

The launcher uses a fresh PR check rollup and the GitHub merge endpoint's `sha` parameter.
The successful fixture records one squash request with `sha` equal to the reviewed head.
GitHub documents HTTP 409 for a mismatched head. [Merge endpoint](https://docs.github.com/en/rest/pulls/pulls#merge-a-pull-request)

## Unverified

The command and MCP write denials inside a live T3 reviewer remain unverified. A real non-lane
merge after a pinned PASS and a live stale-head refusal remain unverified. The proof used
mock endpoints and changed no GitHub resources or T3 threads.
