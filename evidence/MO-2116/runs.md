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
## 4. Redo Audit & Cross-Vendor Self-Review Run (`mo2116-route-audit-and-receipt`, PR #2140)

- **Baseline `origin/main`:** `622d41f455005ca5d858cb8c592fdd779bd702a5`
- **Changes audited & fixed in `coordinator/v2/route.py` (`450` lines, zero I/O, stdlib-only):**
  1. `vendor_of` (`provider:model` identities + `cursor:grok-4.7` -> `xai`, preserving reviewer vendor independence).
  2. `_record_limit` (preserve `active.kind` and `active.reason` whenever `active.until > until`).
  3. `_parse_refusal` / `learn_refusal` (`MappingProxyType` / non-JSON values, bounded `0.0 <= now <= _MAX_TS`, honor positive reported retry delays `<= 180s`).
  4. `pick` / `_normalize_models` / `_freeze_entry` (guard `None`/non-iterable `only`/`leads`, deeply snapshot and freeze catalog dicts/lists, relax soft `exclude_vendors` after availability check while preserving hard `builder_vendors` independence).
  5. `_check_shape` / `_find_run` / `attempt_started` (reject unhashable `limit_learned.kind` without raising `TypeError`, support integer and string `attempt` IDs consistently on start and end).

### 4.1 Red baseline on `origin/main` (`622d41f455005ca5d858cb8c592fdd779bd702a5`)
Command:
```
python3 -m unittest -v tests.test_v2_route_proof
```
Output against unpatched `origin/main` `coordinator/v2/route.py` (exit 1):
```
FAIL: test_audit_fixes_identity_vendor_limit_kind_and_refusal_edge_cases (tests.test_v2_route_proof.V2RoutePolicyTests)
AssertionError: None != 'openai'
Ran 13 tests in 0.977s
FAILED (failures=1)
```

### 4.2 Green focused proof suite on post-review head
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
test_audit_fixes_identity_vendor_limit_kind_and_refusal_edge_cases (tests.test_v2_route_proof.V2RoutePolicyTests) ... ok
test_hard_exclusions_reviewer_independence_allow_and_no_openai_api_builders (tests.test_v2_route_proof.V2RoutePolicyTests) ... ok
test_learn_refusal_and_observe_event_validation (tests.test_v2_route_proof.V2RoutePolicyTests) ... ok
test_no_hard_caps_and_fallback_orders_finite_expiry_ahead_of_indefinite (tests.test_v2_route_proof.V2RoutePolicyTests) ... ok
test_route_result_and_below_saturation_load_ranking_change_winner (tests.test_v2_route_proof.V2RoutePolicyTests) ... ok
test_self_review_fixes_unhashable_kind_int_attempt_soft_exclude_and_immutable_catalog (tests.test_v2_route_proof.V2RoutePolicyTests) ... ok
test_task_types_leads_only_and_preferred (tests.test_v2_route_proof.V2RoutePolicyTests) ... ok
test_replay_2026_12_01_rate_limit_windows_reroute_and_recover (tests.test_v2_route_proof.V2RouteReplayTests) ... ok
test_replay_2026_12_05_routes_every_task_and_skips_refusing_providers (tests.test_v2_route_proof.V2RouteReplayTests) ... ok

----------------------------------------------------------------------
Ran 14 tests in 1.049s

OK
```

### 4.3 Verbatim 2026-12-05 replay witness output
Command:
```
python3 -c 'import json; from tests.test_v2_route_proof import replay_day, resolve_journal_path; s = replay_day(resolve_journal_path(), "2026-12-05"); print(json.dumps({k: v for k, v in s.items() if k not in ("census_attempts", "replayed_attempts")}, indent=2, sort_keys=True)); print("attempt_parity:", s["census_attempts"] == s["replayed_attempts"])'
```
Output (exit 0):
```json
{
  "capacity": {
    "antigravity": 10.0,
    "claudeAgent": 12.0,
    "codex": 14.0,
    "cursor": 2.0,
    "router": 8.0
  },
  "census_count": 217,
  "day": "2026-12-05",
  "day_rows": 4071,
  "exact_identity_agree": 137,
  "fallbacks": 0,
  "homomorphic": true,
  "in_catalog": 217,
  "pre_rows": 32369,
  "refusing_hits": [],
  "refusing_seen": [
    "anthropic-api:claude-opus-5-5",
    "openai-api:gpt-6.2-astra",
    "router:design",
    "router:rca",
    "router:risky",
    "router:standard"
  ],
  "routed": 217,
  "routed_to_refusing": 0,
  "unknown_shapes": 0,
  "vendor_agree": 148
}
attempt_parity: True
```

### 4.4 Syntax, core check, and detached `origin/main` baseline receipt parity
- `python3 scripts/mac_ops_fast_check.py --core` (exit 0, 3.0s):
```
fast-check core: passed     0.1s ruff F,B 43 findings, all in the baseline
fast-check core: passed     0.5s mypy 9 modules, no issues
fast-check core: passed     0.1s finding rules
fast-check core: passed     0.2s lane selection
fast-check core: passed     0.2s heavy help
fast-check core: passed     0.0s python syntax: coordinator/v2/route.py
fast-check core: passed     0.0s python syntax: tests/test_v2_route_proof.py
fast-check core: passed     1.1s tests shard 1/1 14 tests passed
fast-check core: passed in 3.0s; not a full proof run
```
- `python3 -c "import ast,sys;[ast.parse(open(f,'rb').read(),f) for f in sys.argv[1:]]" coordinator/v2/route.py tests/test_v2_route_proof.py` -> `AST_PARSE_OK` (exit 0).
- **Detached `origin/main` (`622d41f455005ca5d858cb8c592fdd779bd702a5`) full `mac_ops_fast_check.py` (169s):**
  - `lane selection`, `installed selftest` (`exit 0, 38 PASS`), `ruff F,B` (`43 findings, all in the baseline`), `mypy` (`9 modules, no issues`), `finding rules`, `TLC heavy queue model`, `heavy help`: **7/7 passed**.
  - `test isolation`: failed **solely** on the 4 pre-existing `tests.test_v2_land_replay_proof.V2LandPolicyTests` tests (`test_loose_merge_requeue_cannot_start_cap_and_corrected_pass_precedence`, `test_mid_wait_state_changes_intent_hold_round_cap_and_split`, `test_multi_value_interleaved_prs_heads_and_repos`, `test_unplaceable_events_cannot_poison_ticket_and_conflict_holds`); `test_10_frdp_grid_proof` and `test_item_failure_proof_runs_all_cases` both passed.
  - The branch full check receipt (`evidence/MO-2116/check-proof.md`) reproduces those exact 4 baseline failures with 7/7 other checks passing.
