#!/usr/bin/env python3
"""Batched decision queue for irreversible asks with defaults and deadlines."""
import contextlib, datetime as dt, fcntl, json, math, os, re, sys, time
_BIN = os.path.dirname(os.path.realpath(__file__))
for _d in (_BIN, os.path.join(_BIN, "..", "overnight")):
    if _d not in sys.path: sys.path.insert(0, _d)
import alarms, journal

DEFAULT_QUEUE_PATH = "~/.local/state/coordinator/decision-queue.json"
IRREVERSIBLE = frozenset(("merge_hold", "spend", "permissions", "delete_data", "merge_authority", "deny_rules", "force_push", "ascend"))
_ALIASES = {"merge_holds": "merge_hold", "deleting_data": "delete_data", "permission": "permissions", "deny_rule": "deny_rules"}
def queue_path(path=None): return str(path) if path is not None else (os.environ.get("COORD_DECISION_QUEUE") or os.path.expanduser(DEFAULT_QUEUE_PATH))
def _nonempty(v): return v.strip() if isinstance(v, str) and v.strip() else None
def _clean(t): return " ".join(str(t).split())
def _finite_pos(v): return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0
def _fmt_utc(ts): return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if _finite_pos(ts) else "unknown"
def _is_fresh(rec, entry): return rec is not None and isinstance(entry, dict) and (entry.get("prior_ts") is None or rec["ts"] > entry["prior_ts"])
def _now(val): return time.time() if val is None else _parse_ts(val)
def _parse_ts(val):
    if isinstance(val, bool) or val is None: raise ValueError(f"invalid timestamp: {val!r}")
    try: ts = float(val)
    except (TypeError, ValueError, OverflowError):
        raw = _nonempty(val)
        if not raw: raise ValueError(f"invalid timestamp: {val!r}") from None
        p = dt.datetime.fromisoformat(raw[:-1] + "+00:00" if raw.endswith("Z") else raw)
        ts = (p if p.tzinfo else p.replace(tzinfo=dt.timezone.utc)).timestamp()
    if not math.isfinite(ts) or ts <= 0: raise ValueError(f"invalid timestamp: {val!r}")
    return ts
def _category(item):
    if "irreversible" in item and item["irreversible"] is not True: return None
    raw = _nonempty(item["category"] if "category" in item else item.get("kind"))
    norm = re.sub(r"[\s-]+", "_", raw.lower()) if raw else ""
    norm = _ALIASES.get(norm, norm)
    return norm if norm in IRREVERSIBLE else None
def _validate(item, now_ts):
    if not isinstance(item, dict): raise ValueError("decision item must be a dict")
    subj = item["subject"] if "subject" in item else item.get("id")
    if not isinstance(subj, str) or not subj.strip() or "\x00" in subj: raise ValueError("decision subject must be a non-empty string")
    cat, dval = _category(item), _nonempty(item.get("default"))
    if cat is None: raise ValueError(f"refused non-irreversible decision: {subj!r}")
    if dval is None: raise ValueError(f"decision default is required: {subj!r}")
    deadline, raw_title, raw_opts = _parse_ts(item.get("deadline")), item.get("title"), item.get("options")
    if raw_title is not None and not isinstance(raw_title, str): raise ValueError("decision title must be a string")
    if raw_opts is not None and (not isinstance(raw_opts, (list, tuple)) or any(_nonempty(o) is None for o in raw_opts)):
        raise ValueError("decision options must be non-empty strings")
    return {"subject": subj, "category": cat, "title": _nonempty(raw_title) or subj, "default": dval, "deadline": deadline,
            "enqueued_at": now_ts, "prior_ts": None, "group": _nonempty(item.get("group")) or cat, "options": [o.strip() for o in (raw_opts or [])]}
@contextlib.contextmanager
def _locked(qpath):
    os.makedirs(os.path.dirname(os.path.abspath(qpath)), exist_ok=True)
    fd = os.open(qpath + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    try: fcntl.flock(fd, fcntl.LOCK_EX); yield
    finally:
        try: fcntl.flock(fd, fcntl.LOCK_UN)
        finally: os.close(fd)
def _load(qpath):
    if not os.path.exists(qpath): return {"items": {}}
    with open(qpath, encoding="utf-8") as fh: data = json.load(fh, parse_constant=lambda tok: (_ for _ in ()).throw(ValueError(tok)))
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict): raise ValueError("corrupt decision queue")
    return data
def _save(qpath, state):
    tmp = f"{qpath}.tmp.{os.getpid()}"
    try:
        with open(tmp, "w", encoding="utf-8") as fh: json.dump(state, fh, sort_keys=True, indent=2); fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp, qpath)
    except OSError:
        with contextlib.suppress(OSError): os.unlink(tmp)
        raise
def _sort_key(pair):
    subj, e = pair
    dl, enq = (e.get("deadline"), e.get("enqueued_at")) if isinstance(e, dict) else (None, None)
    return (dl if _finite_pos(dl) else math.inf, enq if _finite_pos(enq) else 0.0, subj)
def _fallback(rec, exc, fallback=None):
    card = {"id": rec["subject"], "group": rec.get("group") or rec["category"], "kind": "action", "title": _clean(rec["title"]),
            "why": f"decision_queue write failed; default={rec['default']} deadline={_fmt_utc(rec['deadline'])}"}
    if rec.get("options"): card["options"] = [{"label": o} for o in rec["options"]]
    res = fallback(card) if fallback is not None else alarms.route_update(os.environ.get("COORDINATOR_DECISIONS", alarms.DECISIONS_PATH), card["id"], "raise", card)
    print(f"decision_queue: write failed for {rec['subject']}, raised legacy card ({res}): {exc}", file=sys.stderr)
    journal.emit("decision_queue_fallback", "decision_queue", item=rec["subject"], kind=rec["category"], error=str(exc), card=str(res))
    return {"status": "fallback", "item": rec, "card": res, "error": str(exc)}
def enqueue(item, *, path=None, now=None, fallback=None):
    now_ts, qpath = _now(now), queue_path(path); rec = _validate(item, now_ts)
    try:
        with _locked(qpath):
            state = _load(qpath)
            if rec["subject"] in state["items"]:
                existing = state["items"][rec["subject"]]
                if not isinstance(existing, dict): raise ValueError(f"corrupt entry for {rec['subject']}")
                return {"status": "duplicate", "item": dict(existing)}
            prior = journal.latest_decision(rec["subject"], now=now_ts)
            if prior is not None: rec["prior_ts"] = prior["ts"]
            state["items"][rec["subject"]] = rec; _save(qpath, state)
    except (OSError, ValueError) as exc: return _fallback(rec, exc, fallback=fallback)
    journal.emit("decision_queued", "decision_queue", item=rec["subject"], kind=rec["category"], default=rec["default"], deadline=rec["deadline"])
    return {"status": "queued", "item": dict(rec)}
def answer(subject, *, path=None, now=None):
    if not isinstance(subject, str) or not subject.strip(): return None
    now_ts, qpath = _now(now), queue_path(path); rec = journal.latest_decision(subject, now=now_ts)
    if rec is None or not os.path.exists(qpath): return rec
    try:
        with _locked(qpath):
            state = _load(qpath); entry = state["items"].get(subject)
            if entry is None: return rec
            if not _is_fresh(rec, entry): return None
            state["items"].pop(subject)
            try: _save(qpath, state)
            except OSError as exc: print(f"decision_queue: answer could not save queue for {subject}: {exc}", file=sys.stderr); return rec
    except (OSError, ValueError) as exc: print(f"decision_queue: answer could not read queue for {subject}: {exc}", file=sys.stderr); return None
    journal.emit("decision_queue_cleared", "decision_queue", item=subject, kind=entry.get("category"), answer=rec["answer"], by=rec["by"], source=rec["source"])
    return rec
def expire(now=None, *, path=None):
    now_ts, qpath, expired = _now(now), queue_path(path), []
    if not os.path.exists(qpath): return expired
    try:
        with _locked(qpath):
            state = _load(qpath); items, changed = state["items"], False
            for subj, entry in sorted(items.items(), key=_sort_key):
                if not isinstance(entry, dict): continue
                existing = journal.latest_decision(subj, now=now_ts)
                if _is_fresh(existing, entry):
                    items.pop(subj, None); changed = True
                    journal.emit("decision_queue_cleared", "decision_queue", item=subj, kind=entry.get("category"), answer=existing["answer"], by=existing["by"], source=existing["source"])
                    continue
                dl, dval = entry.get("deadline"), _nonempty(entry.get("default"))
                if not (_finite_pos(dl) and now_ts >= dl): continue
                if dval is None: print(f"decision_queue: skipping expire for {subj}: missing default", file=sys.stderr); continue
                rec = journal.record_decision(subj, dval, "default", "decision_queue")
                if rec is None: print(f"decision_queue: expire kept {subj} pending because decision write failed", file=sys.stderr); continue
                items.pop(subj, None); changed = True; expired.append({**rec, "category": entry.get("category"), "default_applied": True})
            if changed:
                try: _save(qpath, state)
                except OSError as exc: print(f"decision_queue: expire could not save queue: {exc}", file=sys.stderr)
    except (OSError, ValueError) as exc: print(f"decision_queue: expire could not read queue: {exc}", file=sys.stderr); return []
    return expired
def batch_message(*, path=None, now=None):
    now_ts, qpath = _now(now), queue_path(path)
    if not os.path.exists(qpath): return ""
    try: state = _load(qpath)
    except (OSError, ValueError) as exc: print(f"decision_queue: batch_message could not read queue: {exc}", file=sys.stderr); return ""
    rows = [e for s, e in sorted(state["items"].items(), key=_sort_key) if isinstance(e, dict) and not _is_fresh(journal.latest_decision(s, now=now_ts), e)]
    if not rows: return ""
    return "\n".join([f"Pending irreversible decisions ({len(rows)}):"] + [
        f"{i}. [{_clean(e.get('category', ''))}] {_clean(e.get('subject', ''))} — {_clean(e.get('title') or e.get('subject', ''))} "
        f"(default: {_clean(e.get('default', ''))}, deadline: {_fmt_utc(e.get('deadline'))}"
        + (f", options: {' / '.join(_clean(o) for o in (e.get('options') or []))})" if e.get("options") else ")")
        for i, e in enumerate(rows, 1)])
