#!/usr/bin/env python3
"""Batched decision queue for irreversible asks with defaults and deadlines."""
import fcntl, os, sys, time
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING
_BIN = os.path.dirname(os.path.realpath(__file__))
for _d in (_BIN, os.path.join(_BIN, "..", "overnight")):
    if _d not in sys.path: sys.path.insert(0, _d)
import alarms, journal
if TYPE_CHECKING:
    import core_store
elif __package__:
    from . import core_store
else:
    import core_store
DEFAULT_QUEUE_PATH, IRREVERSIBLE, _ALIASES = core_store.DEFAULT_DECISION_QUEUE_PATH, core_store.DECISION_IRREVERSIBLE, core_store.DECISION_CATEGORY_ALIASES
queue_path, _nonempty, _clean = core_store.decision_queue_path, core_store.nonempty_text, core_store.clean_decision_text
_finite_pos, _fmt_utc, _is_fresh = core_store.is_positive_finite, core_store.format_decision_utc, core_store.decision_is_fresh
_parse_ts, _validate, _sort_key = core_store.parse_decision_ts, core_store.validate_decision_item, core_store.decision_sort_key
def _log(msg): print(f"decision_queue: {msg}", file=sys.stderr)
def _now(val): return time.time() if val is None else _parse_ts(val)
def _emit_cleared(subj, entry, rec): journal.emit("decision_queue_cleared", "decision_queue", item=subj, kind=entry.get("category"), answer=rec["answer"], by=rec["by"], source=rec["source"])
def _locked(qpath): return core_store.file_lock(f"{qpath}.lock", mode=0o600)
def _load(qpath):
    if not os.path.exists(qpath): return {"items": {}}
    with open(qpath, encoding="utf-8") as fh: return core_store.parse_decision_queue(fh.read())
def _save(qpath, state): core_store.atomic_write_json(qpath, state, indent=2, sort_keys=True)
def _fallback(rec, exc, fallback=None):
    card = core_store.build_decision_fallback_card(rec)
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
        row, raw = core_store.build_journal_row(
            "decision", "decision_queue", w_ts, {"subject": subj, "answer": dval, "by": "default", "source": "decision_queue"},
            sha=journal.installed_sha(), manifest=journal.installation_receipt().get("manifest"),
            via_tick=bool(os.environ.get("COORD_TICK_RUN")), version=journal.VERSION)
        os.write(fd, raw.encode())
    except OSError as exc: _log(f"default not written for {subj}: {exc}"); return "failed", None
    finally:
        if fd is not None: os.close(fd)
    if os.environ.get("COORD_INBOX_HOOK") == "on": journal._record_inbox(row)
    return "default", {"subject": subj, "answer": dval, "by": "default", "source": "decision_queue", "time": w_ts, "ts": w_ts}
@lru_cache(maxsize=32)
def _archived_answers(path, version):
    with path.open(encoding="utf-8", errors="replace") as lines:
        return core_store.archived_decision_subjects(lines)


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
            if (dup := core_store.dedup_decision_entry(state["items"], rec, once=once)) is not None:
                existing, updated = dup
                if updated: _save(qpath, state)
                return {"status": "duplicate", "item": existing}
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
                    if not core_store.decision_choice_allowed(entry, choice, _now(now)):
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
                if (dval := core_store.decision_due_default(entry, now_ts)) is None: continue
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
    return core_store.format_decision_batch(core_store.pending_decision_rows(state["items"], lambda s: journal.latest_decision(s, now=now_ts)))


if __name__ == "__main__":
    if len(sys.argv) != 4 or sys.argv[1] != "answer":
        sys.exit("Usage: decision_queue.py answer SUBJECT CHOICE")
    subject, choice = sys.argv[2:]
    record = answer(subject, choice=choice)
    if record is None or record["answer"] != choice.strip():
        sys.exit("Decision not recorded. Check the subject, choices, and deadline.")
    print(f"Decision recorded for {record['subject']}.")
