from __future__ import annotations

if __package__:
    from . import core_policy
else:
    import core_policy

GATE_ROUND_CAP = core_policy.GATE_ROUND_CAP

_round_key = core_policy._round_key
_merge_fail_heads = core_policy._merge_fail_heads
_tagged_heads = core_policy._tagged_heads
_failed_heads = core_policy._failed_heads
failed_reviews = core_policy.failed_reviews
rounds = core_policy.rounds


def used(repo, number, ledger, extra=0):
    return core_policy.used(repo, number, ledger, extra, cap=GATE_ROUND_CAP)


def record_failed(repo, number, head, ledger) -> tuple[int | None, bool]:
    return core_policy.record_failed(repo, number, head, ledger, cap=GATE_ROUND_CAP)


__all__ = [
    "GATE_ROUND_CAP",
    "failed_reviews",
    "record_failed",
    "rounds",
    "used",
]
