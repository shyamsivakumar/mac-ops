#!/usr/bin/env python3
"""Print one factory status line from the last 24 h of journal and provider blocks."""

import argparse, datetime, glob, json, math, os, re, sys, time

MONTH_FILE = re.compile(r"^events-(\d{4}-\d{2})\.jsonl$")
FRACTION = re.compile(r"\.(\d+)")
GATE_CLEARS = frozenset(("merged", "merged_outside_lane", "partial_merged", "round_cap", "recut", "fix_sent", "gate_skipped"))
CAP_CLEARS = frozenset(("merged", "merged_outside_lane", "partial_merged", "gate_cap_waived", "recut"))
ATTEMPT_ENDS = frozenset(("ticket_closed", "ticket_abandoned", "merged", "merged_outside_lane", "partial_merged"))

def _finite(val):
    return float(val) if not isinstance(val, bool) and isinstance(val, (int, float)) and abs(val) <= sys.float_info.max else None

def _scalar(val):
    return None if isinstance(val, bool) or not isinstance(val, (int, str)) else (str(val).strip() or None)

def _expiry(entry):
    if not isinstance(entry, dict):
        return math.inf
    if "expires_at" in entry:
        num = _finite(entry["expires_at"])
        return math.inf if num is None else num
    raw = entry.get("until")
    if not isinstance(raw, str) or not raw:
        return math.inf
    text = FRACTION.sub(lambda m: "." + (m.group(1) + "000000")[:6], raw[:-1] + "+00:00" if raw.endswith("Z") else raw, count=1)
    try:
        stamp = datetime.datetime.fromisoformat(text)
    except ValueError:
        return math.inf
    return (stamp if stamp.tzinfo else stamp.replace(tzinfo=datetime.timezone.utc)).timestamp()

def count_blocked_providers(blocked_file, now):
    if not blocked_file or not os.path.exists(blocked_file):
        return 0
    try:
        with open(blocked_file) as fh:
            data = json.load(fh, parse_constant=lambda tok: (_ for _ in ()).throw(ValueError(tok)))
    except (OSError, ValueError, RecursionError) as exc:
        print(f"status_line: provider block file unreadable: {exc}", file=sys.stderr)
        return 0
    blocked = data.get("blocked") if isinstance(data, dict) else None
    if not isinstance(blocked, dict):
        print("status_line: provider block file missing blocked object", file=sys.stderr)
        return 0
    return sum(1 for e in blocked.values() if not (isinstance(e, dict) and bool(e.get("cooldown")) and _expiry(e) <= now))

def read_journal(journal_dir, cutoff, now):
    if not journal_dir or not os.path.isdir(journal_dir):
        return [], 0
    ym0, ym1 = time.strftime("%Y-%m", time.gmtime(cutoff)), time.strftime("%Y-%m", time.gmtime(now))
    rows, unreadable = [], 0
    for path in sorted(glob.glob(os.path.join(journal_dir, "events-*.jsonl"))):
        match = MONTH_FILE.match(os.path.basename(path))
        if match and not (ym0 <= match.group(1) <= ym1):
            continue
        try:
            with open(path, "rb") as fh:
                for number, raw in enumerate(fh, 1):
                    if not raw.strip():
                        continue
                    try:
                        row = json.loads(raw.decode("utf-8"))
                    except (UnicodeDecodeError, ValueError, RecursionError):
                        unreadable += 1; continue
                    ts = _finite(row.get("ts")) if isinstance(row, dict) else None
                    if ts is None or not isinstance(row.get("event"), str) or not row["event"]:
                        unreadable += 1
                    elif cutoff <= ts <= now:
                        row["row_id"] = f"{os.path.basename(path)}:{number}"
                        rows.append((ts, row))
        except OSError:
            unreadable += 1
    rows.sort(key=lambda pair: pair[0])
    return [row for _, row in rows], unreadable

def summarize(journal_dir, blocked_file, now=None, hours=24.0, stall_minutes=120.0):
    now = time.time() if now is None else now
    rows, unreadable = read_journal(journal_dir, now - hours * 3600.0, now)
    merges, at_gate, round_cap, open_att, stalled, app_w, dec_w = set(), {}, {}, {}, set(), {}, {}
    for idx, row in enumerate(rows):
        ev, ts = row["event"], float(row["ts"])
        data = row.get("data") if isinstance(row.get("data"), dict) else {}
        repo = row.get("repo") if isinstance(row.get("repo"), str) and row.get("repo") else None
        pr, tk = _scalar(row.get("pr")), _scalar(row.get("ticket"))
        pr_key, tk_key = ((repo, pr) if repo and pr else None), ((repo, tk) if repo and tk else None)
        if ev in ("merged", "merged_outside_lane", "partial_merged"):
            merges.add(pr_key if pr_key is not None else ("row", idx))
        if pr_key:
            head = _scalar(row.get("head"))
            if ev == "gate_queued": at_gate[pr_key] = head
            elif ev == "gate_verdict":
                qhead, rhead = at_gate.get(pr_key), round_cap.get(pr_key)
                if pr_key in at_gate and (not head or not qhead or head == qhead): at_gate.pop(pr_key, None)
                if str(data.get("verdict") or "").upper() == "PASS" and pr_key in round_cap and (not head or not rhead or head == rhead):
                    round_cap.pop(pr_key, None)
            elif ev in GATE_CLEARS: at_gate.pop(pr_key, None)
            if ev == "round_cap": round_cap[pr_key] = head
            elif ev in CAP_CLEARS: round_cap.pop(pr_key, None)
        if tk_key:
            if ev == "ticket_started": open_att[tk_key] = ts; stalled.discard(tk_key)
            elif ev in ("attempt_ended", "card_stopped"):
                open_att.pop(tk_key, None)
                st, reason = str(data.get("status") or "").lower(), str(data.get("reason") or "").lower()
                if (ev == "attempt_ended" and st in ("cut", "stalled")) or "stall" in reason: stalled.add(tk_key)
                elif ev == "attempt_ended": stalled.discard(tk_key)
            elif ev in ATTEMPT_ENDS: open_att.pop(tk_key, None); stalled.discard(tk_key)
        wid, item = _scalar(data.get("wait_id")) or _scalar(row.get("item")), _scalar(row.get("item"))
        if ev == "approval_wait_started" and wid and str(data.get("owner") or "shyam").lower() == "shyam": app_w.setdefault(wid, ts)
        elif ev == "approval_wait_ended" and wid: app_w.pop(wid, None)
        elif ev == "decision_shown" and item: dec_w.setdefault(item, ts)
        elif ev in ("decision_answered", "decision_expired", "decision_cleared") and item: dec_w.pop(item, None)
    aged = {k for k, started in open_att.items() if now - started >= stall_minutes * 60.0}
    waiting = {k: min(v for v in (app_w.get(k), dec_w.get(k)) if v is not None) for k in set(app_w) | set(dec_w)}
    oldest = None
    if waiting:
        item_id, since = min(waiting.items(), key=lambda kv: (kv[1], kv[0]))
        oldest = {"id": " ".join(item_id.split()), "age_minutes": max(0, int((now - since) // 60))}
    result = {"merges": len(merges), "open_prs_at_gate": len(at_gate), "round_cap_prs": len(round_cap),
            "stalled_attempts": len(stalled | aged), "blocked_providers": count_blocked_providers(blocked_file, now),
            "oldest_waiting_on_shyam": oldest, "unreadable_lines": unreadable}


    if os.environ.get("COORD_LEARNER") != "off":
        receipt = next((r["data"] for r in reversed(rows) if r["event"] == "learner_tick"
                        and now - r["ts"] < 1800 and isinstance(r.get("data"), dict)), {})
        findings = receipt.get("findings")
        if isinstance(findings, list):
            for finding in findings:
                if not isinstance(finding, dict):
                    continue
                if finding.get("query") == "top_lever":
                    result["learner_score" if finding.get("checked") else "learner_lever"] = finding
                if finding.get("query") == "liveness":
                    result["learner_liveness"] = finding.get("predicted", {})
    return result


def learner_notice(status):
    finding = status.get("learner_lever") or {}
    lever, refs = finding.get("lever"), finding.get("frees")
    if not isinstance(lever, str) or not isinstance(refs, list):
        return ""
    tickets = ", ".join(ref for ref in refs if isinstance(ref, str))
    text = f"{lever} could free {tickets}" if tickets else ""
    predicted = finding.get("predicted")
    if text and isinstance(predicted, dict) and type(predicted.get("change")) is int and predicted["change"] < 0:
        text += f". Expected {abs(predicted['change'])} fewer idle builders while tickets are blocked"
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())

def format_line(s):
    o = s["oldest_waiting_on_shyam"]
    hrs, rem = divmod(o["age_minutes"], 60) if o else (0, 0)
    age = f"{rem}m" if not hrs else (f"{hrs}h{rem}m" if rem else f"{hrs}h")
    wait = "none" if o is None else f"{o['id']}({age})"
    line = (f"merges={s['merges']} gate={s['open_prs_at_gate']} round_cap={s['round_cap_prs']} "
            f"stalled={s['stalled_attempts']} blocked={s['blocked_providers']} waiting_shyam={wait} unreadable={s['unreadable_lines']}")
    if notice := learner_notice(s):
        line += f" learner={notice}"
    if overdue := s.get("learner_liveness"):
        line += f" liveness_violations={overdue.get('violations', 0)}"
    return line

def main(argv=None):
    p = argparse.ArgumentParser(description="One-line factory status from the last 24 h of journal.")
    p.add_argument("--json", action="store_true", dest="as_json")
    p.add_argument("--journal-dir", default=os.environ.get("COORD_JOURNAL_DIR") or os.path.expanduser("~/.local/state/coordinator/journal"))
    p.add_argument("--blocked-file", default=os.path.join(os.environ.get("COORDQ_DIR", os.path.expanduser("~/Code/coordinator/queue")), "providers-blocked.json"))
    p.add_argument("--hours", type=float, default=24.0)
    p.add_argument("--stall-minutes", type=float, default=120.0)
    p.add_argument("--now", type=float, default=None)
    a = p.parse_args(argv)
    if _finite(a.hours) is None or a.hours <= 0 or _finite(a.stall_minutes) is None or a.stall_minutes < 0 or (a.now is not None and _finite(a.now) is None):
        print("status_line: invalid numeric option", file=sys.stderr); return 2
    s = summarize(a.journal_dir, a.blocked_file, now=a.now, hours=a.hours, stall_minutes=a.stall_minutes)
    print(json.dumps(s, sort_keys=True) if a.as_json else format_line(s))
    return 0

if __name__ == "__main__": sys.exit(main())
