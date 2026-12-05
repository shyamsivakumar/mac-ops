from __future__ import annotations

GATE_ROUND_CAP = 3


def _round_key(repo, number):
    return f"rounds:{repo}#{number}"


def _merge_fail_heads(repo, number, ledger):
    prefix = f"merge-pass:{repo}#{number}:"
    return {h for k, v in ledger.items() if v == "FAIL" and k.startswith(prefix) and (h := k[len(prefix):].split(":", 1)[0])}

def _tagged_heads(repo, number, ledger, *tags):
    return {k[len(p):] for t in tags for p in (f"{t}:{repo}#{number}:",) for k in ledger if k.startswith(p) and k[len(p):]}

def _failed_heads(repo, number, ledger):
    return _tagged_heads(repo, number, ledger, "fix", "failed") | _merge_fail_heads(repo, number, ledger)

def failed_reviews(repo, number, ledger):
    state = ledger.get(_round_key(repo, number), {"count": 0})
    count = state.get("count") if isinstance(state, dict) else None
    if type(count) is not int or count < 0:
        return None, None
    return max(count, len(_failed_heads(repo, number, ledger))), state.get("head")


def rounds(repo, number, ledger) -> int | None:
    return failed_reviews(repo, number, ledger)[0]


def used(repo, number, ledger, extra=0):
    count = rounds(repo, number, ledger)
    return count is None or count >= GATE_ROUND_CAP + (extra if type(extra) is int and extra > 0 else 0)


def record_failed(repo, number, head, ledger) -> tuple[int | None, bool]:
    state = ledger.get(_round_key(repo, number), {"count": 0})
    raw_count = state.get("count") if isinstance(state, dict) else None
    if type(raw_count) is not int or raw_count < 0:
        return None, False
    recorded, merge_fails = _tagged_heads(repo, number, ledger, "fix", "failed"), _merge_fail_heads(repo, number, ledger)
    seen = recorded | merge_fails
    before = max(raw_count, len(seen))
    if state.get("head") == head or head in recorded:
        return before, False
    recorded_count = max(raw_count, len(recorded)) + 1
    if merge_fails:
        ledger[f"failed:{repo}#{number}:{head}"] = True
    ledger[_round_key(repo, number)] = {"count": recorded_count, "head": head}
    after = max(recorded_count, len(seen | {head}))
    return after, after > before or (raw_count == 0 and after >= GATE_ROUND_CAP)
