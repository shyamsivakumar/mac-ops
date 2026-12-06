# MO-2116 (MO-2107) Empirical Proof Runs

## 1. Red baseline on `origin/main` (`0304adf145de7dcb7ae675873d29810e46fa4eaf`)

Command:
```
python3 -m unittest tests.test_v2_route_proof
```

Output (exit 1):
```
E
======================================================================
ERROR: test_v2_route_proof (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_v2_route_proof
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_v2_route_proof'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## 2. Green run on branch `mo2116-v2-route` (post cross-vendor self-review fixes)

Command:
```
python3 -m unittest -v tests.test_v2_route_proof
```

Output (exit 0):
```
test_default_models_match_models_json (tests.test_v2_route_proof.V2RouteConstraintsTests) ... ok
test_pure_stdlib_no_io_and_size (tests.test_v2_route_proof.V2RouteConstraintsTests) ... ok
test_bad_input_unknown_shapes_unhashable_ids_and_malformed_caller_args (tests.test_v2_route_proof.V2RouteFailurePathsTests) ... ok
test_mid_wait_state_changes_attempt_authority_and_chunked_homomorphism (tests.test_v2_route_proof.V2RouteFailurePathsTests) ... ok
test_partial_failure_and_multi_value_inputs (tests.test_v2_route_proof.V2RouteFailurePathsTests) ... ok
test_hard_exclusions_reviewer_independence_allow_and_no_openai_api_builders (tests.test_v2_route_proof.V2RoutePolicyTests) ... ok
test_learn_refusal_and_observe_event_validation (tests.test_v2_route_proof.V2RoutePolicyTests) ... ok
test_no_hard_caps_and_fallback_orders_finite_expiry_ahead_of_indefinite (tests.test_v2_route_proof.V2RoutePolicyTests) ... ok
test_route_result_and_below_saturation_load_ranking_change_winner (tests.test_v2_route_proof.V2RoutePolicyTests) ... ok
test_task_types_leads_only_and_preferred (tests.test_v2_route_proof.V2RoutePolicyTests) ... ok
test_replay_2026_12_01_rate_limit_windows_reroute_and_recover (tests.test_v2_route_proof.V2RouteReplayTests) ... ok
test_replay_2026_12_05_routes_every_task_and_skips_refusing_providers (tests.test_v2_route_proof.V2RouteReplayTests) ... ok

----------------------------------------------------------------------
Ran 12 tests in 0.929s

OK
```

## 3. Non-Circular 2026-12-05 and 2026-12-01 Journal Replay Metrics

Source: `~/.local/state/coordinator/journal/events-2026-12.jsonl` (`32,369` prior rows Dec 1-4 + `4,071` rows on `2026-12-05`).

- **Full 2026-12-05 census**: `217 / 217` (`100.0%`) model-bearing `attempt_started` rows replayed with exact attempt-ID parity (`census_attempts == replayed_attempts`), all routed to a valid model in `coordinator/models.json`; `0` dropped, `0` fallbacks.
- **Independent raw-journal refusal oracle on 2026-12-05**: `0 / 217` routed to any provider refusing at that timestamp (`anthropic-api:claude-opus-5-5`, `openai-api:gpt-6.2-astra`, `router:*`).
- **Unknown event shapes across all 36,440 Dec 1-5 rows**: `0`.
- **Full-state incremental homomorphism** (`fold(pre + day05) == step-by-step fold([r], base=state)` including `open_runs`, `stats`, `unknown`, `events_seen`): `true`.
- **Old-harness comparison on 2026-12-05**: `137 / 217` (`63.1%`) exact `provider:model` identity match and `148 / 217` (`68.2%`) vendor match (differences reflect below-saturation load balancing across healthy providers, an intraday `fix` catalog order change, and manual label overrides).
- **Learned provider capacities from `route_observed`**: `codex: 14.0`, `antigravity: 10.0`, `claudeAgent: 12.0`, `cursor: 2.0`, `router: 8.0`.
- **2026-12-01 rate-limit replay**: across all `4` real `provider_rate_limited` events on `codex:gpt-6.2-sol` (`180s` cooldown), `route.pick` re-routes past `codex:gpt-6.2-sol` during the window and returns to it once `now > ts + 180`.
