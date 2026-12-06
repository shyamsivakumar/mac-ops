"""The factory event journal: one append-only JSON line per lifecycle event.

The file is `events-YYYY-MM.jsonl` (UTC month) in
`~/.local/state/coordinator/journal`, or in `COORD_JOURNAL_DIR` when that is
set. Every writer appends one line with
one `write()` on an `O_APPEND` descriptor under `flock`, so processes that
share no other lock (coordq, the lane, ticket, alarms) never interleave a
line. The file is never rewritten and never rotated by deletion.

A failed write prints one line to stderr and returns: the factory keeps
running when the journal cannot be written, and the scorecard's reconcile
against GitHub catches the missing line.
"""

import calendar
import fcntl
import functools
import glob
import json
import math
import os
import re
import sys
import time

from typing import TYPE_CHECKING

_BIN_DIR = os.path.dirname(os.path.realpath(__file__))
if TYPE_CHECKING:
    import core_store
elif __package__:
    from . import core_store
else:
    if _BIN_DIR not in sys.path:
        sys.path.insert(0, _BIN_DIR)
    import core_store

VERSION = 1
INBOX_WAIT = 2
LEGACY_DIR = "~/Library/Logs/coordinator"
DEFAULT_DIR = "~/.local/state/coordinator/journal"
_MIGRATED = set()
COMMON = (
    "repo",
    "ticket",
    "pr",
    "head",
    "thread",
    "item",
    "attempt",
    "kind",
    "model",
    "arm",
)

JOB_KEY = core_store.JOB_KEY
PROMOTION_DAYS, HOLDBACK_PERCENT, SETTLE_DAYS = core_store.PROMOTION_DAYS, core_store.HOLDBACK_PERCENT, core_store.SETTLE_DAYS
_factors, has_promotion, promotion_open = core_store.experiment_factors, core_store.has_promotion, core_store.promotion_open
_bucket, parse_request_id = core_store.experiment_bucket, core_store.parse_request_id


def runner_port_enabled():
    config = os.environ.get("COORDQ_TICKETS_CONFIG") or os.path.expanduser("~/.coordinator/tickets.json")
    try:
        with open(config, encoding="utf-8") as handle:
            return json.load(handle)["RUNNER_PORT"] is True
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return False


def _merge_file(src, dest):
    with open(src) as fh:
        lines = fh.readlines()
    if os.path.exists(dest):
        seen = set(lines)
        with open(dest) as fh:
            lines += [line for line in fh.readlines() if line not in seen]
    tmp = dest + ".tmp"
    with open(tmp, "w") as fh:
        fh.writelines(lines)
    os.replace(tmp, dest)


def _migrate_legacy(new, old):
    if not os.path.isdir(old):
        return
    marker = os.path.join(new, ".migrated")
    if os.path.exists(marker):
        return
    os.makedirs(new, exist_ok=True)
    with open(os.path.join(new, ".migrate.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if os.path.exists(marker):
            return
        for path in glob.glob(os.path.join(old, "events-*.jsonl")):
            _merge_file(path, os.path.join(new, os.path.basename(path)))
        open(marker, "w").close()


def journal_dir():
    override = os.environ.get("COORD_JOURNAL_DIR")
    if override:
        return override
    new = os.path.expanduser(DEFAULT_DIR)
    if new not in _MIGRATED:
        _MIGRATED.add(new)
        _migrate_legacy(new, os.path.expanduser(LEGACY_DIR))
    return new


def journal_path(now):
    return os.path.join(
        journal_dir(), time.strftime("events-%Y-%m.jsonl", time.gmtime(now))
    )


@functools.lru_cache(maxsize=1)
def installation_receipt():
    path = os.path.expanduser("~/.local/state/mac-ops/coordinator-installation.json")
    if not os.path.exists(path):
        return {}
    with open(path) as fh:
        return json.load(fh)


def installed_sha():
    return installation_receipt().get("source_sha")


_NOTED = set()


def _note(message):
    if message not in _NOTED:
        _NOTED.add(message)
        print(f"journal: {message}", file=sys.stderr)


def _valid_experiments(entries):
    kept, notes = core_store.valid_experiments(entries)
    for message in notes:
        _note(message)
    return kept


def factory_experiments():
    here = os.path.dirname(os.path.realpath(__file__))
    for candidate in (os.path.join(here, "..", "config", "factory.json"), os.path.expanduser("~/.coordinator/factory.json")):
        if os.path.exists(candidate):
            try:
                with open(candidate) as fh:
                    return _valid_experiments(json.load(fh).get("experiments", []))
            except (OSError, ValueError, AttributeError) as exc:
                _note(f"{candidate} unreadable, no experiment registered: {exc}")
                return []
    return []


def factory_state_dir():
    return os.environ.get("COORD_FACTORY_DIR") or os.path.expanduser("~/Code/coordinator/factory")


def factory_state(state_dir=None):
    path = os.path.join(state_dir or factory_state_dir(), "state.json")
    if not os.path.exists(path):
        return {}
    try:
        with open(path) as fh:
            state = json.load(fh)
    except (OSError, ValueError) as exc:
        _note(f"{path} unreadable, no promotion applies: {exc}")
        return None
    if not isinstance(state, dict):
        _note(f"{path} is not an object, no promotion applies")
        return None
    return state


def arm_for(cluster_root, experiment, state_dir=None, now=None):
    if not experiment:
        return "control"
    return core_store.resolve_arm(cluster_root, experiment, factory_state(state_dir), now or time.time())


def treatment_names(arm, side, name):
    return arm == "treatment" and any(
        e["side"] == side and name in (e.get("names") if isinstance(e.get("names"), list) else [])
        for e in factory_experiments())


def arms_for(cluster_root):
    sides = {"builder": ("arm", "experiment"), "gate": ("gate_arm", "gate_experiment")}
    stamp = {}
    for e in factory_experiments():
        arm_key, name_key = sides[e["side"]]
        stamp.update({arm_key: arm_for(cluster_root, e), name_key: e["name"]})
    return stamp


def assigned_arm(repo, ticket, gate=False):
    if not factory_experiments():
        return None
    try:
        number = int(ticket)
    except (TypeError, ValueError):
        return None
    for path in sorted(glob.glob(os.path.join(journal_dir(), "events-*.jsonl")), reverse=True):
        try:
            with open(path) as fh:
                lines = fh.readlines()
        except (OSError, ValueError):
            continue
        for line in reversed(lines):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("event") == "assigned" and row.get("repo") == repo and row.get("ticket") == number:
                return (row.get("data") or {}).get("gate_arm") if gate else row.get("arm")
    return None


def emit(event, actor, **fields):
    now = time.time()
    row = {"v": VERSION, "ts": now, "event": event, "actor": actor}
    for key in COMMON:
        row[key] = fields.pop(key, None)
    row["data"] = {**(fields.pop("data", None) or {}), **fields}
    job_id = row["data"].get("job_id")
    if event == "job_ended" and isinstance(job_id, str) and JOB_KEY.fullmatch(job_id) and runner_port_enabled():
        row["job"] = job_id
        row["thread"] = None
    row["data"]["sha"] = installed_sha()
    row["data"]["manifest"] = installation_receipt().get("manifest", {}).get(row["arm"] or "control")
    if os.environ.get("COORD_TICK_RUN"):
        row["data"]["via_tick"] = True
    line = json.dumps(row, default=str, separators=(",", ":")) + "\n"
    def append(row, line, write=os.write, lock=fcntl.LOCK_EX):
        now, event = row["ts"], row["event"]
        os.makedirs(journal_dir(), exist_ok=True)
        y, m = time.gmtime(now)[:2]; curr = journal_path(now)
        paths = sorted({journal_path(calendar.timegm((y, m, 1, 0, 0, 0)) - 86400), curr}) if event == "merged" else [curr]
        fds = []
        try:
            for p in paths:
                fd = os.open(p, os.O_RDWR | os.O_CREAT, 0o644); fds.append((p, fd)); fcntl.flock(fd, lock)
            if event == "merged":
                repo, pr = row.get("repo"), row.get("pr")
                for _, fd in fds:
                    os.lseek(fd, 0, os.SEEK_SET)
                    for raw in os.read(fd, 1 << 28).splitlines():
                        try: existing = json.loads(raw)
                        except ValueError: continue
                        if isinstance(existing, dict) and existing.get("event") == "merged" and existing.get("repo") == repo and existing.get("pr") == pr: return None
            wfd = next(fd for p, fd in fds if p == curr); os.lseek(wfd, 0, os.SEEK_END); write(wfd, line.encode())
        finally:
            for _, fd in fds: os.close(fd)
        return row
    try:
        row = replay_spool(row, line, append)
    except OSError as exc:
        print(f"journal: {event} not written: {exc}", file=sys.stderr)
        return None
    else:
        if row is not None and not row.get("spooled") and os.environ.get("COORD_INBOX_HOOK") == "on":
            _record_inbox(row)
        return row

def replay_spool(row, line, append):
    spool = os.path.abspath(os.environ.get("COORD_JOURNAL_DIR") or os.path.expanduser(DEFAULT_DIR)) + ".spool"
    if row["event"] != "job_ended" and not os.path.isfile(spool):
        return append(row, line)
    storage = __import__(f"{__package__}.inbox" if __package__ else "inbox", fromlist=["write_journal_row"])
    return storage.write_journal_row(row, line, append, _record_inbox, spool)


def _nonempty_text(value):
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text if text else None


def _valid_subject(value):
    return isinstance(value, str) and bool(value.strip())


def _valid_ts(value):
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return abs(value) <= 10**18
    return isinstance(value, float) and math.isfinite(value)


def _decision_months(now=None):
    at = time.time() if now is None else now
    prev = at - time.gmtime(at).tm_mday * 86400
    return (journal_path(at), journal_path(prev))


def record_decision(subject, answer, by, source):
    values = {
        "subject": subject if _valid_subject(subject) else None,
        "answer": _nonempty_text(answer),
        "by": _nonempty_text(by),
        "source": _nonempty_text(source),
    }
    bad = [key for key, val in values.items() if val is None]
    if bad:
        print(f"journal: decision not written: invalid {', '.join(bad)}", file=sys.stderr)
        return None
    row = emit("decision", values["source"], **values)
    if not row:
        return None
    return {**values, "time": row["ts"], "ts": row["ts"]}


def latest_decision(subject, now=None):
    if not _valid_subject(subject):
        return None
    for path in _decision_months(now):
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()
        except FileNotFoundError:
            continue
        except OSError as exc:
            print(f"journal: decision not read ({path}): {exc}", file=sys.stderr)
            return None
        for line in reversed(lines):
            if '"decision"' not in line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or row.get("event") != "decision":
                continue
            ts = row.get("ts")
            data = row.get("data")
            if not _valid_ts(ts) or not isinstance(data, dict):
                continue
            if data.get("subject") != subject:
                continue
            answer = _nonempty_text(data.get("answer"))
            by = _nonempty_text(data.get("by"))
            source = _nonempty_text(data.get("source"))
            if answer is None or by is None or source is None:
                continue
            return {
                "subject": subject,
                "answer": answer,
                "by": by,
                "source": source,
                "time": ts,
                "ts": ts,
            }
    return None


def recent_rows(now=None):
    """Rows from this month's and last month's journal, oldest first."""
    now = time.time() if now is None else now
    # The previous calendar month (UTC, as journal_path names files): the day before the first.
    year, month = time.gmtime(now)[:2]
    first = calendar.timegm((year, month, 1, 0, 0, 0))
    for path in sorted({journal_path(first - 86400), journal_path(now)}):
        if not os.path.exists(path):
            continue
        try:
            with open(path) as handle:
                for line in handle:
                    try:
                        yield json.loads(line)
                    except ValueError:
                        continue
        except OSError:
            continue


def open_attempt(repo, ticket, now=None):
    """The last started attempt of a ticket that has no attempt_ended row, or None."""
    last = None
    for row in recent_rows(now):
        if row.get("repo") != repo or str(row.get("ticket")) != str(ticket):
            continue
        if row.get("event") == "ticket_started":
            last = row
        elif row.get("event") == "attempt_ended":
            last = None
    return last


def end_attempt(repo, ticket, status, **fields):
    """Write attempt_ended{completed|failed|cut|superseded} once for an open attempt."""
    row = open_attempt(repo, ticket)
    if row is None:
        return False
    emit("attempt_ended", fields.pop("actor", "ticket"), repo=repo, ticket=ticket, status=status,
         attempt=row.get("attempt"), started=row.get("ts"), **fields)
    return True


SIDE_EFFECT_WINDOW = 600


def emit_gap(actor, card, missing, looked, topic=None):
    ticket = int(card) if str(card).isdigit() else None
    emit("gap", actor, ticket=ticket, card=str(card), missing=missing, looked=looked,
         topic=topic or " ".join(re.findall(r"[a-z0-9]+", missing.lower())))


def _record_inbox(row):
    try:
        import inbox
        inbox.record_journal(row, wait=INBOX_WAIT)
    except Exception as exc:
        print(f"journal: {row['event']} not queued: {exc}", file=sys.stderr)
