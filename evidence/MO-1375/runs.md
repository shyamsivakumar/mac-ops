# MO-1450 / #1375 Verification Runs

## Why a dedicated `*_proof.py` test module
`coordinator/bin/ticket size --issue 1375` enforces a 3-code-file and 150-runtime-line cap and treats `tests/*_proof.py` as proof lines. Because the fix spans 3 runtime files (`coordinator/bin/orb_bridge.py`, `coordinator/bin/models.py`, `coordinator/bin/coordq`), adding regression coverage in `tests/test_orb_amp_model_resolution_proof.py` keeps the runtime diff within the 3-file / 150-line budget (`148/150` runtime lines, `3/3` code files).

## Red Proof (against `origin/main` `cd7d7a70`)
Before the fix, `rebalance_launch_args` selected `cursor` (`{"instanceId": "cursor", "model": "default"}`) and `neon` for orb-enabled repos when `sol` / `sol-max` reached `maxConcurrent`, causing Amp launches to fail with `caller model '/default' is not available on Amp` and dropping queued build/fix jobs (`#18610`, `#18618`, `#18619`, `#18621`), while `orb_bridge` hardcoded `morph/morph-dsv41flash` for `task/*` router aliases even when cooled.
- Initial red run of `tests/test_orb_amp_model_resolution_proof.py` against `origin/main`: **6/7 tests failed** reproducing the exact production regressions (`cursor`/`default`, `neon`, cooled `morph-dsv41flash`).

## Green Proof (Round 3 fixes)
Command:
```bash
python3 -m unittest \
  tests/test_orb_amp_model_resolution_proof.py \
  tests/test_orb_bridge.py \
  tests/test_coordq_dynamic_load_proof.py \
  tests/test_coordq_capacity.py \
  tests/test_coordq_action_key.py \
  tests/test_models_block_provider.py \
  tests/test_harness_only_builds.py -v
```
Result:
```
Ran 99 tests in 2.173s

OK
```

## Size Check
Command:
```bash
python3 coordinator/bin/ticket size --issue 1375
```
Result:
```
runtime lines: 148 (cap 150)
proof lines: 390
code files: 3 (cap 3)
proof file: evidence/MO-1375/check-proof.md present
```

## Fast Check
Recorded in `evidence/MO-1375/check-proof.md` via:
```bash
python3 scripts/mac_ops_fast_check.py --proof evidence/MO-1375/check-proof.md
```
