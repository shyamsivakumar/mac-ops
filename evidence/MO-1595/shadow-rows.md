# Router shadow evidence for #1595

The December 2 live journal records launches for #1502, #1500, and #1507 with
`model=default` and `model_source=requested`. Each matching enqueue record
identifies the task type as `standard`.

The first attempt replayed the three launch receipts by calling `route.shadow_default`
once for each ticket. It used the repository
model catalog and journal rows timestamped before that launch. It wrote the
following three JSONL rows under a temporary home and returned `default` all three
times. The replay used an empty provider block and active thread snapshot because
the journal did not record those values for each launch. The chooser selected the
`router` provider's `task/standard` route with zero matching outcome observations.

```jsonl
{"ts": 1796195008.162573, "ticket": "shyamsivakumar/mac-ops#1502", "task_type": "standard", "chosen": "default", "would_pick": "task/standard", "why": {"provider": "router", "observations": 0, "verified": 0, "completed": 0, "cost_usd": 0, "seconds": 0, "capacity": null, "provider_pressure": 0, "active_on_route": 0}}
{"ts": 1796196919.8720481, "ticket": "shyamsivakumar/mac-ops#1500", "task_type": "standard", "chosen": "default", "would_pick": "task/standard", "why": {"provider": "router", "observations": 0, "verified": 0, "completed": 0, "cost_usd": 0, "seconds": 0, "capacity": null, "provider_pressure": 0, "active_on_route": 0}}
{"ts": 1796198682.5652611, "ticket": "shyamsivakumar/mac-ops#1507", "task_type": "standard", "chosen": "default", "would_pick": "task/standard", "why": {"provider": "router", "observations": 0, "verified": 0, "completed": 0, "cost_usd": 0, "seconds": 0, "capacity": null, "provider_pressure": 0, "active_on_route": 0}}
```

## Launch boundary proof

`python3 -m unittest tests.test_router_shadow_default_proof` runs the final
`coordq.call` path with a stubbed launcher. On origin/main
`c434b2662987fdf451c44499baa17d7409fca9b9`, it reached the transport with
`default` and failed to find `router-shadow.jsonl`. On the branch, all 15
tests pass. They check one row each for explicit and automatic selection,
ticket attribution, the learned alternative and its active load, and the
exact model sent to the transport. They also cover local refusal before
transport, provider refusal after an outbound attempt, a fresh start missing
from the active census, and a full disk that rejects both output writes.

## Live collection

Three live dispatch rows are UNVERIFIED. The rows above are from a replay of
live launch receipts in a temporary state directory. The seven-day first-try
pass rate with sample size for each model is UNVERIFIED.
