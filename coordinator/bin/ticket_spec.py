"""Explicit-state spec and invariant checker for ticket -> attempt -> PR -> merge -> close."""
import math

STATES = {"ticket": ("open", "started", "idle", "closed", "abandoned"),
          "pr": ("queued", "verdict_pass", "verdict_fail", "merged")}
_T_OPEN, _P_OPEN = (None, "open", "started", "idle"), (None, "queued", "verdict_pass", "verdict_fail")
TRANSITIONS = {
    "ticket": {
        "ticket_opened": ((None, "open"), "open"),
        "ticket_started": ((None, "open", "idle"), "started"),
        "attempt_ended": (_T_OPEN, "idle"),
        "ticket_closed": (_T_OPEN, "closed"),
        "ticket_abandoned": (_T_OPEN, "abandoned"),
    },
    "pr": {
        "gate_queued": (_P_OPEN, "queued"), "fix_sent": (_P_OPEN, "queued"),
        "gate_verdict:PASS": (_P_OPEN, "verdict_pass"),
        "gate_verdict:FAIL": (_P_OPEN, "verdict_fail"),
        "merged": (("verdict_pass", "merged"), "merged"),
    },
}
INVARIANTS = {
    "I0": "merge outside the state machine",
    "I1": "merge without a PASS verdict on the merged head",
    "I2": "verdict lands on a stale head",
    "I3": "ticket restarted after close or abandon",
    "I4": "ticket started twice without attempt_ended",
    "I6": "ticket closed before the lane saw its merge",
}

def _finite_ts(ts):
    if not isinstance(ts, (int, float)) or isinstance(ts, bool): return None
    try: val = float(ts)
    except OverflowError: return None
    return val if math.isfinite(val) else None
def _id(val):
    return str(val) if isinstance(val, int) and not isinstance(val, bool) else (val if isinstance(val, str) and val else None)
def valid_row(row):
    if not isinstance(row, dict) or not isinstance(row.get("event"), str): return False
    if row.get("ts") is not None and _finite_ts(row.get("ts")) is None: return False
    if any(row.get(k) is not None and not isinstance(row.get(k), str) for k in ("repo", "head")): return False
    return not any(row.get(k) is not None and (isinstance(row.get(k), bool) or not isinstance(row.get(k), (int, str))) for k in ("pr", "ticket"))
def _rec(code, e, **extra):
    vals = {**{k: e.get(k) for k in ("ticket", "pr", "head")}, **extra}
    return {"invariant": code, "ts": _finite_ts(e.get("ts")), "repo": e.get("repo"), **{k: v for k, v in vals.items() if v is not None}}

def check(events):
    """Pure invariant check over an iterable of journal event dicts."""
    valid = [e for e in events if valid_row(e)]
    violations, head_state, latest_head, tstate, merged = [], {}, {}, {}, set()
    t_rules, p_rules = TRANSITIONS["ticket"], TRANSITIONS["pr"]
    for e in sorted(valid, key=lambda r: (0, _finite_ts(r.get("ts"))) if _finite_ts(r.get("ts")) is not None else (1, 0.0)):
        ev, repo, pr, head, tk = e["event"], e.get("repo"), _id(e.get("pr")), e.get("head"), _id(e.get("ticket"))
        data = e.get("data") if isinstance(e.get("data"), dict) else {}
        if repo and pr:
            pk, hk = (repo, pr), (repo, pr, head)
            if ev in ("gate_queued", "fix_sent") and head:
                latest_head[pk] = head
                head_state.setdefault(hk, p_rules[ev][1])
            elif ev == "gate_verdict":
                if head and pk in latest_head and latest_head[pk] != head:
                    violations.append(_rec("I2", e, latest_head=latest_head[pk]))
                allowed, nxt = p_rules.get(f"gate_verdict:{data.get('verdict')}", (_P_OPEN, "verdict_fail"))
                if head_state.get(hk) in allowed: head_state[hk] = nxt
            elif ev == "merged":
                merged.add(pk)
                if head_state.get(hk) not in p_rules["merged"][0]: violations.append(_rec("I1", e, state=head_state.get(hk)))
                else: head_state[hk] = p_rules["merged"][1]
        if ev == "merged_outside_lane": violations.append(_rec("I0", e))
        if repo and tk is not None and ev in t_rules:
            key, (allowed, nxt) = (repo, tk), t_rules[ev]
            cur = tstate.get(key)
            if ev == "ticket_started" and cur not in allowed:
                violations.append(_rec("I3" if cur in ("closed", "abandoned") else "I4", e, state=cur))
                tstate[key] = nxt
            elif ev == "ticket_closed":
                if pr and (repo, pr) not in merged: violations.append(_rec("I6", e))
                tstate[key] = nxt
            elif ev == "ticket_abandoned" or cur in allowed: tstate[key] = nxt
    return violations
