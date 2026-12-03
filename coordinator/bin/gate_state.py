from __future__ import annotations

GATE_ROUND_CAP = 3


def _round_key(repo, number):
    return f"rounds:{repo}#{number}"


def failed_reviews(repo, number, ledger):
    state = ledger.get(_round_key(repo, number), {"count": 0})
    count = state.get("count") if isinstance(state, dict) else None
    if type(count) is not int or count < 0:
        return None, None
    prefix = f"fix:{repo}#{number}:"
    return max(count, sum(1 for key in ledger if key.startswith(prefix))), state.get("head")


def rounds(repo, number, ledger) -> int | None:
    return failed_reviews(repo, number, ledger)[0]


def used(repo, number, ledger, extra=0):
    count = rounds(repo, number, ledger)
    return count is None or count >= GATE_ROUND_CAP + (extra if type(extra) is int and extra > 0 else 0)


def record_failed(repo, number, head, ledger) -> tuple[int | None, bool]:
    count, last_head = failed_reviews(repo, number, ledger)
    if count is None or last_head == head or f"fix:{repo}#{number}:{head}" in ledger:
        return count, False
    count += 1
    ledger[_round_key(repo, number)] = {"count": count, "head": head}
    return count, True
