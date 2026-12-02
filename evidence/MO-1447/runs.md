# MO-1447 Proof Runs (Red then Green)

Proof command:
```
python3 -m unittest tests.test_coordinator_picks_model_proof -v
```

## Red on `origin/main` (`6371ed6a`) with `tests/test_coordinator_picks_model_proof.py`

Method: exported clean `origin/main` (`6371ed6aa982c9d18dfff806a3a6302765baab30`) to a temporary directory via `git archive origin/main | tar -x`, copied `tests/test_coordinator_picks_model_proof.py` into `tests/`, and ran `python3 -m unittest tests.test_coordinator_picks_model_proof -v`.

Exit code: `1` (`FAILED (failures=4, errors=4)`)
Expected red signature `(explicit|expir|test_coordinator_picks_model_proof)`: matched

Summary of base behavioral failures:
- **Provides 1 (explicit model kept & builder reuse)**:
  - `test_explicit_model_kept_for_all_task_types_and_guards_held`: `AssertionError` — base `coordq` refuses explicit `morph-dsv41flash` on `standard` (`taskType 'standard' runs on a model from the build list`).
  - `test_modelless_fix_and_check_reuse_pr_builder_model_and_fallback_when_blocked`: `AssertionError` — base `coordq` dispatches `fix` on `gpt-6.2-sol` instead of reusing PR builder `gemini-4-neon`.
  - `test_self_review_regressions_pi_block_router_route_legacy_mtime_and_nonfinite`: `AssertionError` — base `coordq` rewrites direct `pi` selection `morph/morph-dsv41flash` to `router:task/standard`.
- **Provides 2 (expiring blocks & refusal reason)**:
  - `test_block_failed_provider_sets_expiry_and_reason`: `KeyError: 'reason'` — base `block_failed_provider` records no refusal reason.
  - `test_blocked_explicit_model_refused_with_reason_and_unblocked_on_expiry`, `test_manual_block_defaults_to_6h_and_partial_expiry_keeps_active`, `test_corrupt_block_store_fails_closed_and_leaves_file_alone`: `TypeError: block_provider() got an unexpected keyword argument 'reason'` — base `models.block_provider` does not accept `reason` (or default `expires_at=None` to 6 h).
- **Provides 3 (`gate_model` excludes builder vendor)**:
  - `test_gate_model_excludes_builder_executed_vendor`: `AssertionError: 'openai' != 'anthropic'` — base `gate_model` picks OpenAI (`astra`) to gate a Sol/OpenAI-built PR.

```
test_block_failed_provider_sets_expiry_and_reason (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest) ... ERROR
test_blocked_explicit_model_refused_with_reason_and_unblocked_on_expiry (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest) ... ERROR
test_corrupt_block_store_fails_closed_and_leaves_file_alone (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest) ... ERROR
test_explicit_model_kept_for_all_task_types_and_guards_held (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest) ... FAIL
test_gate_model_excludes_builder_executed_vendor (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest) ... FAIL
test_manual_block_defaults_to_6h_and_partial_expiry_keeps_active (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest) ... ERROR
test_modelless_fix_and_check_reuse_pr_builder_model_and_fallback_when_blocked (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest) ... FAIL
test_self_review_regressions_pi_block_router_route_legacy_mtime_and_nonfinite (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest) ... FAIL

======================================================================
ERROR: test_block_failed_provider_sets_expiry_and_reason (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "tests/test_coordinator_picks_model_proof.py", line 171, in test_block_failed_provider_sets_expiry_and_reason
    self.assertEqual(stored["reason"], "quota exhausted")
KeyError: 'reason'

======================================================================
ERROR: test_blocked_explicit_model_refused_with_reason_and_unblocked_on_expiry (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "tests/test_coordinator_picks_model_proof.py", line 95, in test_blocked_explicit_model_refused_with_reason_and_unblocked_on_expiry
    models.block_provider(neon, now + 3600, now=now, reason="quota exhausted")
TypeError: block_provider() got an unexpected keyword argument 'reason'

======================================================================
ERROR: test_corrupt_block_store_fails_closed_and_leaves_file_alone (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "tests/test_coordinator_picks_model_proof.py", line 226, in test_corrupt_block_store_fails_closed_and_leaves_file_alone
    models.block_provider({"instanceId": "cursor", "model": "default"}, reason="quota")
TypeError: block_provider() got an unexpected keyword argument 'reason'

======================================================================
ERROR: test_manual_block_defaults_to_6h_and_partial_expiry_keeps_active (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "tests/test_coordinator_picks_model_proof.py", line 128, in test_manual_block_defaults_to_6h_and_partial_expiry_keeps_active
    models.block_provider(neon, now=now, reason="manual pause")
TypeError: block_provider() got an unexpected keyword argument 'reason'

======================================================================
FAIL: test_explicit_model_kept_for_all_task_types_and_guards_held (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "tests/test_coordinator_picks_model_proof.py", line 64, in test_explicit_model_kept_for_all_task_types_and_guards_held
    self.assertIsNone(refusal, f"{task_type} + {sel} unexpectedly refused: {refusal}")
AssertionError: "refused: taskType 'standard' runs on a model from the build list, but the payload names {'instanceId': 'morph', 'model': 'morph-dsv41flash'}" is not None : standard + {'instanceId': 'morph', 'model': 'morph-dsv41flash'} unexpectedly refused: refused: taskType 'standard' runs on a model from the build list, but the payload names {'instanceId': 'morph', 'model': 'morph-dsv41flash'}

======================================================================
FAIL: test_gate_model_excludes_builder_executed_vendor (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "tests/test_coordinator_picks_model_proof.py", line 320, in test_gate_model_excludes_builder_executed_vendor
    self.assertEqual(models.vendor_of(picked), "anthropic")
AssertionError: 'openai' != 'anthropic'
- openai
+ anthropic

======================================================================
FAIL: test_modelless_fix_and_check_reuse_pr_builder_model_and_fallback_when_blocked (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "tests/test_coordinator_picks_model_proof.py", line 192, in test_modelless_fix_and_check_reuse_pr_builder_model_and_fallback_when_blocked
    self.assertEqual(res_fix["modelSelection"], neon)
AssertionError: {'instanceId': 'codex', 'model': 'gpt-6.2-sol', 'options'[41 chars]x'}]} != {'instanceId': 'antigravity', 'model': 'gemini-4-neon'}
+ {'instanceId': 'antigravity', 'model': 'gemini-4-neon'}
- {'instanceId': 'codex',
-  'model': 'gpt-6.2-sol',
-  'options': [{'id': 'reasoningEffort', 'value': 'max'}]}

======================================================================
FAIL: test_self_review_regressions_pi_block_router_route_legacy_mtime_and_nonfinite (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "tests/test_coordinator_picks_model_proof.py", line 239, in test_self_review_regressions_pi_block_router_route_legacy_mtime_and_nonfinite
    self.assertEqual(kept_wm["modelSelection"], pi_sel)
AssertionError: {'instanceId': 'router', 'model': 'task/standard'} != {'instanceId': 'pi', 'model': 'morph/morph-dsv41flash'}
- {'instanceId': 'router', 'model': 'task/standard'}
+ {'instanceId': 'pi', 'model': 'morph/morph-dsv41flash'}

----------------------------------------------------------------------
Ran 8 tests in 0.015s

FAILED (failures=4, errors=4)
```

### Direct Provides 2 expiry probe on `origin/main` (`6371ed6a`)

Running `models.expiry(...)` and `models.blocked_identities()` directly against a block store containing a 7 h-old manual block (`{"blocked_at": now - 7 * 3600, "by": "manual"}`) and a lapsed `expires_at` block (`{"blocked_at": now - 120, "expires_at": now - 60, "by": "coordq"}`) on `origin/main`:

```
EXIT=1
manual expiry: inf
blocked_identities(): ['antigravity:gemini-4-neon', 'cursor:default']

Traceback (most recent call last):
  File "<string>", line 17, in <module>
AssertionError: expired blocks were not dropped on read: ['antigravity:gemini-4-neon', 'cursor:default']
```

## Green on branch `mo1447-coordinator-picks-model`

Command: `python3 -m unittest tests.test_coordinator_picks_model_proof -v`
Exit code: `0`

```
test_block_failed_provider_sets_expiry_and_reason (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest) ... ok
test_blocked_explicit_model_refused_with_reason_and_unblocked_on_expiry (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest) ... ok
test_corrupt_block_store_fails_closed_and_leaves_file_alone (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest) ... ok
test_explicit_model_kept_for_all_task_types_and_guards_held (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest) ... ok
test_gate_model_excludes_builder_executed_vendor (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest) ... ok
test_manual_block_defaults_to_6h_and_partial_expiry_keeps_active (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest) ... ok
test_modelless_fix_and_check_reuse_pr_builder_model_and_fallback_when_blocked (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest) ... ok
test_self_review_regressions_pi_block_router_route_legacy_mtime_and_nonfinite (tests.test_coordinator_picks_model_proof.CoordinatorPicksModelProofTest) ... ok

----------------------------------------------------------------------
Ran 8 tests in 0.037s

OK
```
