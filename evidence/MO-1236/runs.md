# Gate cooldown replay

Run `python3 evidence/MO-1236/proof_gate_cooldown.py` from the repository root. The replay uses a temporary queue, a fixed clock, and a failed thread response. Every reviewer except Astra is already blocked. The head has used its ordinary retry.

- Before the fix, rebased commit `2a7cb86ff5ed7255dceb8a77f9834388d97305ab` exited 1 with `AssertionError: rate limit permanently gave up the head`.
- With the fix, two failures from the same reviewer each left the head queued only after cooldown. Extra candidates and an intervening pass did not queue early or renew the old cooldown. The two attempts used distinct launch IDs.
