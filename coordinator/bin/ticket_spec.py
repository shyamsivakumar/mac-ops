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
        "gate_verdict:PASS": (("queued",), "verdict_pass"),
        "gate_verdict:FAIL": (("queued",), "verdict_fail"),
        "merged": (("verdict_pass",), "merged"),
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

def _sort_key(e):
    ts = e.get("ts")
    return (0, float(ts)) if isinstance(ts, (int, float)) and not isinstance(ts, bool) and math.isfinite(ts) else (1, 0.0)

def _rec(code, e, **extra):
    vals = {**{k: e.get(k) for k in ("ticket", "pr", "head")}, **extra}
    return {"invariant": code, "ts": e.get("ts"), "repo": e.get("repo"), **{k: v for k, v in vals.items() if v is not None}}

def check(events):
    """Pure invariant check over an iterable of journal event dicts."""
    valid = [e for e in events if isinstance(e, dict) and isinstance(e.get("event"), str)]
    violations, head_state, latest_head, tstate, merged = [], {}, {}, {}, set()
    t_rules, p_rules = TRANSITIONS["ticket"], TRANSITIONS["pr"]
    for e in sorted(valid, key=_sort_key):
        ev, repo, pr, head, tk = e["event"], e.get("repo"), e.get("pr"), e.get("head"), e.get("ticket")
        data = e.get("data") if isinstance(e.get("data"), dict) else {}
        if repo and pr:
            pk = (repo, pr)
            if ev in ("gate_queued", "fix_sent") and head:
                latest_head[pk] = head
                head_state.setdefault((repo, pr, head), p_rules[ev][1])
            elif ev == "gate_verdict":
                if head and pk in latest_head and latest_head[pk] != head:
                    violations.append(_rec("I2", e, latest_head=latest_head[pk]))
                head_state[(repo, pr, head)] = p_rules.get(f"gate_verdict:{data.get('verdict')}", ((), "verdict_fail"))[1]
            elif ev == "merged":
                merged.add(pk)
                if head_state.get((repo, pr, head)) not in p_rules["merged"][0]:
                    violations.append(_rec("I1", e, state=head_state.get((repo, pr, head))))
                head_state[(repo, pr, head)] = p_rules["merged"][1]
        if ev == "merged_outside_lane":
            violations.append(_rec("I0", e))
        if repo and tk is not None and ev in t_rules:
            key, (allowed, nxt) = (repo, str(tk)), t_rules[ev]
            cur = tstate.get(key)
            if ev == "ticket_started" and cur not in allowed:
                violations.append(_rec("I3" if cur in ("closed", "abandoned") else "I4", e, state=cur))
                tstate[key] = nxt
            elif ev == "ticket_closed":
                if pr and (repo, pr) not in merged:
                    violations.append(_rec("I6", e))
                tstate[key] = nxt
            elif ev == "ticket_abandoned" or cur in allowed:
                tstate[key] = nxt
    return violations
