# MO-1446 Proof Runs (Red then Green)

Proof command:
```
python3 -m unittest tests.test_sol_gates_neon_chain_proof -v
```

## Red run on `origin/main` (`1730e1c7`)

Running `tests.test_sol_gates_neon_chain_proof` against unmodified `origin/main` runtime files:
```
test_amp_gemini_selections_and_bad_inputs ... FAIL
  AssertionError: "caller model '/gemini-4-neon' is not available on Amp" is not None
test_first_available_review_falls_back_sol_opus_gemini_then_waits ... FAIL
  AssertionError: 'astra-api' != 'sol-api'
test_morph_router_chains_include_antigravity_neon_locally_and_on_amp ... FAIL
  AssertionError: Lists differ: ['morph/morph-dsv41flash', 'morph/morph-dsv41flash-1017', 'morph/morph-kimik31'] != [..., 'antigravity-acp/gemini-4-neon']
test_orb_dispatch_and_bridge_gate_default_is_sol ... FAIL
  AssertionError: 'openai/gpt-6.2-astra' != 'openai/gpt-6.2-sol'
test_partial_failure_malformed_blocked_store_fails_closed ... ok
test_review_list_order_and_no_astra ... FAIL
  AssertionError: Lists differ: ['astra-api', 'astra-sub', 'opus-api', 'opus-sub'] != ['sol-api', 'sol-sub', 'opus-api', 'opus-sub', 'neon', 'carbon']
test_vendor_distinct_reviewers_and_multi_vendor_builds ... FAIL
  AssertionError: Lists differ: ['astra-api', 'astra-sub', 'opus-api', 'opus-sub'] != ['sol-api', 'sol-sub', 'opus-api', 'opus-sub']

Ran 7 tests in 0.198s
FAILED (failures=6)
```

## Green run on branch `mo1446-sol-gates-neon-chain` (after merging `origin/main` `83d6dee7`)

```
test_amp_gemini_selections_and_bad_inputs (tests.test_sol_gates_neon_chain_proof.SolGatesNeonChainProofTests) ... ok
test_coordq_gate_model_enforces_builder_vendor_exclusion (tests.test_sol_gates_neon_chain_proof.SolGatesNeonChainProofTests) ... ok
test_first_available_review_falls_back_sol_opus_gemini_then_waits (tests.test_sol_gates_neon_chain_proof.SolGatesNeonChainProofTests) ... ok
test_morph_router_chains_include_antigravity_neon_locally_and_on_amp (tests.test_sol_gates_neon_chain_proof.SolGatesNeonChainProofTests) ... ok
test_orb_dispatch_and_bridge_gate_default_is_sol (tests.test_sol_gates_neon_chain_proof.SolGatesNeonChainProofTests) ... ok
test_partial_failure_malformed_blocked_store_fails_closed (tests.test_sol_gates_neon_chain_proof.SolGatesNeonChainProofTests) ... ok
test_review_list_order_and_no_astra (tests.test_sol_gates_neon_chain_proof.SolGatesNeonChainProofTests) ... ok
test_vendor_distinct_reviewers_and_multi_vendor_builds (tests.test_sol_gates_neon_chain_proof.SolGatesNeonChainProofTests) ... ok

Ran 8 tests in 0.322s

OK
```

## Amp model catalog check

Command: `amp plugin show-agent-options | grep -E "google-vertex/gemini-4-(neon|carbon)|openai/gpt-6\.2-sol|morph/morph-"`
```
  google-vertex/gemini-4-carbon (Gemini 4 Carbon)
  google-vertex/gemini-4-neon (Gemini 4 Neon)
  morph/morph-dsv41flash (DeepSeek V4.1 Flash)
  morph/morph-dsv41flash-1017 (DeepSeek V4.1 Flash 1017)
  morph/morph-kimik31 (Kimi K3.1 Pro)
  openai/gpt-6.2-sol (GPT-6.2 Sol)
```

