# Orb queue smoke (2026-11-29)

Ref #1240 / PR #1243. Real `coordq` dispatcher from the worktree, real Amp session, isolated `COORDQ_DIR` and stub `t3mcp`. Production queue never selected. Actual temporary directory is held for this proof; all call arguments incidentally included model, repo and instruction context.

1. T-01a22820-9cac-739b-857b-4f1bedff76f0 and T-01a22820-aff7-715c-9a71-71847d21aec2: queue drained two jobs in about five seconds. Created `reservedThreads`, `started`, and two `dispatch-receipts.json` records, one per request id. These two also exposed the parent-stdin contamination; their replies were not accepted as proof.
2. After installing stdin=DEVNULL via #1241 (merged and installed): T-01a22826-6c0a-7725-a325-8f06d6f37928 launched through `python3 coordinator/bin/coordq start ...` in the isolated queue. Git-independent payload review request to the SRW project. Orb response: `{"state": "done", "text": "ORB_QUEUE_STDIN_OK"}`. Astra orb title `orb smoke: stdin proof` reports the completed final assistant response without accepting parent harness text.
3. Amp with fake HOME performed an interactive login and timed out; no auth copies or key reads. Normal Amp-owned session is used. Queue, rules and ticket-config paths stay isolated.

This proves the route launch, account-backed project selection, queue receipt and final-message translation. It is not a deployment proof: the live coordinator remains ORB_DISPATCH off until PR gate and installation, and the fallback chain is not yet wired.
