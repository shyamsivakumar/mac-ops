from __future__ import annotations

GATE_ROUND_CAP = 3


def _round_key(repo, number):
    return f"rounds:{repo}#{number}"


def _merge_fail_heads(repo, number, ledger):
    prefix = f"merge-pass:{repo}#{number}:"
    heads = set()
    for key, value in ledger.items():
        if value != "FAIL" or not key.startswith(prefix):
            continue
        head = key[len(prefix):].split(":", 1)[0]
        if head:
            heads.add(head)
    return heads


def _tagged_heads(repo, number, ledger, *tags):
    heads = set()
    for tag in tags:
        prefix = f"{tag}:{repo}#{number}:"
        heads.update(key[len(prefix):] for key in ledger if key.startswith(prefix) and key[len(prefix):])
    return heads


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
    recorded = _tagged_heads(repo, number, ledger, "fix", "failed")
    merge_fails = _merge_fail_heads(repo, number, ledger)
    seen = recorded | merge_fails
    if state.get("head") == head or head in recorded:
        return max(raw_count, len(seen)), False
    recorded_count = max(raw_count, len(recorded)) + 1
    if merge_fails:
        ledger[f"failed:{repo}#{number}:{head}"] = True
    ledger[_round_key(repo, number)] = {"count": recorded_count, "head": head}
    return max(recorded_count, len(seen | {head})), True
