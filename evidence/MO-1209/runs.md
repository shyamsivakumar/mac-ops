# Proof runs for MO-1209 (#1209 / MO-1398)

## Red run (base `df08a7b1`)
- `python3 scripts/proof_local_only_code.py` -> `No such file` (verified on `ticket open`).
- Live `python3 install_coordinator.py status` exited `1` with `unsourced_code: ["set-alpha-staging-vars.sh"]`.

## Green run
- `python3 scripts/proof_local_only_code.py` -> `proof_local_only_code: ok ['rogue.sh', 'stray.py']` (exit 0).
- `set-posthog.sh`, `set-posthog-prod.sh`, and `set-alpha-staging-vars.sh` are exempted by `LOCAL_ONLY_CODE`; arbitrary unsourced `.sh`/`.py` files are still flagged.
