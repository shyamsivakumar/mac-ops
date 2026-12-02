#!/usr/bin/env python3
"""Batched decision queue for irreversible asks with defaults and deadlines."""
import contextlib, datetime as dt, fcntl, json, math, os, re, sys, time
from functools import lru_cache
from pathlib import Path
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
def _log(msg): print(f"decision_queue: {msg}", file=sys.stderr)
def _finite_pos(v): return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0
def _fmt_utc(ts): return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if _finite_pos(ts) else "unknown"
def _is_fresh(rec, entry): return rec is not None and isinstance(entry, dict) and (entry.get("prior_ts") is None or rec["ts"] > entry["prior_ts"])
def _now(val): return time.time() if val is None else _parse_ts(val)
def _emit_cleared(subj, entry, rec): journal.emit("decision_queue_cleared", "decision_queue", item=subj, kind=entry.get("category"), answer=rec["answer"], by=rec["by"], source=rec["source"])
def _parse_ts(val):
    if isinstance(val, bool) or val is None: raise ValueError(f"invalid timestamp: {val!r}")
    try: ts = float(val)
    except (TypeError, ValueError, OverflowError):
        if not (raw := _nonempty(val)): raise ValueError(f"invalid timestamp: {val!r}") from None
        p = dt.datetime.fromisoformat(raw[:-1] + "+00:00" if raw.endswith("Z") else raw)
        ts = (p if p.tzinfo else p.replace(tzinfo=dt.timezone.utc)).timestamp()
    if not math.isfinite(ts) or ts <= 0: raise ValueError(f"invalid timestamp: {val!r}")
    return ts
def _validate(item, now_ts):
    if not isinstance(item, dict): raise ValueError("decision item must be a dict")
    subj = item["subject"] if "subject" in item else item.get("id")
    if not isinstance(subj, str) or not subj.strip() or "\x00" in subj: raise ValueError("decision subject must be a non-empty string")
    raw_cat = None if ("irreversible" in item and item["irreversible"] is not True) else _nonempty(item["category"] if "category" in item else item.get("kind"))
    cat, dval = _ALIASES.get(n := (re.sub(r"[\s-]+", "_", raw_cat.lower()) if raw_cat else ""), n), _nonempty(item.get("default"))
    if cat not in IRREVERSIBLE or dval is None: raise ValueError(f"refused decision {subj!r}: irreversible category and default required")
    deadline, raw_title, raw_opts = _parse_ts(item.get("deadline")), item.get("title"), item.get("options")
    if (raw_title is not None and not isinstance(raw_title, str)) or (raw_opts is not None and (not isinstance(raw_opts, (list, tuple)) or any(_nonempty(o) is None for o in raw_opts))):
        raise ValueError("invalid decision title or options")
    return {"subject": subj, "category": cat, "title": _nonempty(raw_title) or subj, "default": dval, "deadline": deadline,
            "enqueued_at": now_ts, "prior_ts": None, "group": _nonempty(item.get("group")) or cat, "options": [o.strip() for o in (raw_opts or [])]}
@contextlib.contextmanager
def _locked(qpath):
    os.makedirs(os.path.dirname(os.path.abspath(qpath)), exist_ok=True); fd = os.open(qpath + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    try: fcntl.flock(fd, fcntl.LOCK_EX); yield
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
    subj, e = pair; dl, enq = (e.get("deadline"), e.get("enqueued_at")) if isinstance(e, dict) else (None, None)
    return (dl if _finite_pos(dl) else math.inf, enq if _finite_pos(enq) else 0.0, subj)
def _fallback(rec, exc, fallback=None):
    card = {"id": rec["subject"], "group": rec.get("group") or rec["category"], "kind": "action", "title": _clean(rec["title"]),
            "why": f"decision_queue write failed; default={rec['default']} deadline={_fmt_utc(rec['deadline'])}",
            **({"options": [{"label": o} for o in rec["options"]]} if rec.get("options") else {})}
    try: res = fallback(card) if fallback is not None else alarms.route_update(os.environ.get("COORDINATOR_DECISIONS", alarms.DECISIONS_PATH), card["id"], "raise", card)
    except OSError as fb_exc: res = f"failed: {fb_exc}"
    if res in ("wrote", True):
        _log(f"write failed for {rec['subject']}, raised legacy card: {exc}")
        journal.emit("decision_queue_fallback", "decision_queue", item=rec["subject"], kind=rec["category"], error=str(exc), card="wrote")
        return {"status": "fallback", "item": rec, "card": res, "error": str(exc)}
    _log(f"write and legacy card failed for {rec['subject']} (card={res}): {exc}")
    journal.emit("decision_queue_fallback_failed", "decision_queue", item=rec["subject"], kind=rec["category"], error=str(exc), card=str(res))
    raise RuntimeError(f"decision_queue: delivery failed for {rec['subject']} (queue={exc}; card={res})")
def _record_default(subj, dval, entry, now_ts):
    fd, w_ts = None, journal.time.time(); jpath = journal.journal_path(w_ts)
    try:
        os.makedirs(journal.journal_dir(), exist_ok=True); fd = os.open(jpath, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX); w_ts = max(w_ts, journal.time.time())
        if journal.journal_path(w_ts) != jpath: return "failed", None
        if _is_fresh(existing := journal.latest_decision(subj, now=max(now_ts, w_ts)), entry): return "answered", existing
        row = {"v": journal.VERSION, "ts": w_ts, "event": "decision", "actor": "decision_queue", **{k: None for k in journal.COMMON},
               "data": {"subject": subj, "answer": dval, "by": "default", "source": "decision_queue", "sha": journal.installed_sha(),
                        "manifest": journal.installation_receipt().get("manifest", {}).get("control"), **({"via_tick": True} if os.environ.get("COORD_TICK_RUN") else {})}}
        os.write(fd, (json.dumps(row, default=str, separators=(",", ":")) + "\n").encode())
    except OSError as exc: _log(f"default not written for {subj}: {exc}"); return "failed", None
    finally:
        if fd is not None: os.close(fd)
    if os.environ.get("COORD_INBOX_HOOK") == "on": journal._record_inbox(row)
    return "default", {"subject": subj, "answer": dval, "by": "default", "source": "decision_queue", "time": w_ts, "ts": w_ts}
@lru_cache(maxsize=32)
def _archived_answers(path, version):
    subjects = set()
    with path.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            if '"decision"' not in line and '"decision_answered"' not in line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            if row.get("event") == "decision_answered" and row.get("actor") == "coordq":
                subject = row.get("item")
            elif row.get("event") == "decision" and isinstance(data := row.get("data"), dict) and all(
                    _nonempty(data.get(field)) for field in ("answer", "by", "source")):
                subject = data.get("subject")
            else:
                continue
            if _nonempty(subject):
                subjects.add(subject)
    return subjects


def was_answered(subject, now=None):
    if journal.latest_decision(subject, now=now) is not None:
        return True
    return any(subject in _archived_answers(path, path.stat())
               for path in Path(journal.journal_dir()).glob("events-*.jsonl"))


def withdraw(subject, *, path=None):
    qpath = queue_path(path)
    if not os.path.exists(qpath):
        return
    with _locked(qpath):
        state = _load(qpath)
        if subject in state["items"]:
            del state["items"][subject]
            _save(qpath, state)


def pending(*, path=None):
    try:
        return _load(queue_path(path))["items"]
    except (OSError, ValueError) as exc:
        _log(f"pending decisions could not be read: {exc}")
        return {}


def enqueue(item, *, path=None, now=None, fallback=None, once=False):
    now_ts, qpath = _now(now), queue_path(path); rec = _validate(item, now_ts)
    try:
        with _locked(qpath):
            state = _load(qpath)
            if once and was_answered(rec["subject"], now_ts):
                return {"status": "answered", "item": rec}
            if rec["subject"] in state["items"]:
                if not isinstance(existing := state["items"][rec["subject"]], dict): raise ValueError(f"corrupt entry for {rec['subject']}")
                if once and existing.get("title") != rec["title"]:
                    existing["title"] = rec["title"]
                    _save(qpath, state)
                return {"status": "duplicate", "item": dict(existing)}
            if not once and (prior := journal.latest_decision(rec["subject"], now=now_ts)) is not None:
                rec["prior_ts"] = prior["ts"]
            state["items"][rec["subject"]] = rec; _save(qpath, state)
    except (OSError, ValueError) as exc:
        if once and was_answered(rec["subject"], now_ts):
            return {"status": "answered", "item": rec}
        return _fallback(rec, exc, fallback=fallback)
    journal.emit("decision_queued", "decision_queue", item=rec["subject"], kind=rec["category"], default=rec["default"], deadline=rec["deadline"])
    return {"status": "queued", "item": dict(rec)}
def answer(subject, *, path=None, now=None, choice=None):
    if not isinstance(subject, str) or not subject.strip(): return None
    now_ts, qpath = _now(now), queue_path(path); rec = journal.latest_decision(subject, now=now_ts)
    if (rec is None and choice is None) or not os.path.exists(qpath):
        return rec if choice is None else None
    try:
        with _locked(qpath):
            state = _load(qpath)
            if (entry := state["items"].get(subject)) is None:
                return rec if choice is None else None
            if choice is not None and isinstance(entry, dict):
                rec = journal.latest_decision(subject, now=now_ts)
                if not _is_fresh(rec, entry):
                    options, deadline = entry.get("options"), entry.get("deadline")
                    if not _nonempty(choice) or (options and choice not in options) or not _finite_pos(deadline) or _now(now) >= deadline:
                        return None
                    rec = journal.record_decision(subject, choice, "shyam", "decision_queue")
            if not _is_fresh(rec, entry): return None
            state["items"].pop(subject)
            try: _save(qpath, state)
            except OSError as exc: _log(f"answer could not save queue for {subject}: {exc}"); return rec
    except (OSError, ValueError) as exc: _log(f"answer could not read queue for {subject}: {exc}"); return None
    _emit_cleared(subject, entry, rec); return rec
def expire(now=None, *, path=None):
    now_ts, qpath, expired = _now(now), queue_path(path), []
    if not os.path.exists(qpath): return expired
    try:
        with _locked(qpath):
            state = _load(qpath); items, changed = state["items"], False
            for subj, entry in sorted(items.items(), key=_sort_key):
                if not isinstance(entry, dict): continue
                if _is_fresh(existing := journal.latest_decision(subj, now=now_ts), entry):
                    items.pop(subj, None); changed = True; _emit_cleared(subj, entry, existing); continue
                dl, dval = entry.get("deadline"), _nonempty(entry.get("default"))
                if not (_finite_pos(dl) and now_ts >= dl) or dval is None: continue
                outcome, rec = _record_default(subj, dval, entry, now_ts)
                if outcome == "failed": _log(f"expire kept {subj} pending because decision write failed"); continue
                items.pop(subj, None); changed = True
                if outcome == "answered": _emit_cleared(subj, entry, rec)
                else: expired.append({**rec, "category": entry.get("category"), "default_applied": True})
            if changed:
                try: _save(qpath, state)
                except OSError as exc: _log(f"expire could not save queue: {exc}")
    except (OSError, ValueError) as exc: _log(f"expire could not read queue: {exc}"); return []
    return expired
def batch_message(*, path=None, now=None):
    now_ts, qpath = _now(now), queue_path(path)
    if not os.path.exists(qpath): return ""
    try: state = _load(qpath)
    except (OSError, ValueError) as exc: _log(f"batch_message could not read queue: {exc}"); return ""
    rows = [e for s, e in sorted(state["items"].items(), key=_sort_key) if isinstance(e, dict) and not _is_fresh(journal.latest_decision(s, now=now_ts), e)]
    return "" if not rows else "\n".join([f"Pending irreversible decisions ({len(rows)}):"] + [
        f"{i}. [{_clean(e.get('category', ''))}] {_clean(e.get('subject', ''))} — {_clean(e.get('title') or e.get('subject', ''))} "
        f"(default: {_clean(e.get('default', ''))}, deadline: {_fmt_utc(e.get('deadline'))}"
        + (f", options: {' / '.join(_clean(o) for o in (e.get('options') or []))})" if e.get("options") else ")") for i, e in enumerate(rows, 1)])


if __name__ == "__main__":
    if len(sys.argv) != 4 or sys.argv[1] != "answer":
        sys.exit("Usage: decision_queue.py answer SUBJECT CHOICE")
    subject, choice = sys.argv[2:]
    record = answer(subject, choice=choice)
    if record is None or record["answer"] != choice.strip():
        sys.exit("Decision not recorded. Check the subject, choices, and deadline.")
    print(f"Decision recorded for {record['subject']}.")
