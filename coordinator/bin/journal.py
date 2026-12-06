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

import fcntl
import functools
import os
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

VERSION, COMMON = core_store.JOURNAL_VERSION, core_store.JOURNAL_COMMON
INBOX_WAIT, LEGACY_DIR, DEFAULT_DIR, SIDE_EFFECT_WINDOW = (
    core_store.JOURNAL_INBOX_WAIT, core_store.JOURNAL_LEGACY_DIR,
    core_store.JOURNAL_DEFAULT_DIR, core_store.JOURNAL_SIDE_EFFECT_WINDOW,
)
_MIGRATED, _NOTED = set(), set()

JOB_KEY = core_store.JOB_KEY
PROMOTION_DAYS, HOLDBACK_PERCENT, SETTLE_DAYS = core_store.PROMOTION_DAYS, core_store.HOLDBACK_PERCENT, core_store.SETTLE_DAYS
_factors, has_promotion, promotion_open = core_store.experiment_factors, core_store.has_promotion, core_store.promotion_open
_bucket, parse_request_id = core_store.experiment_bucket, core_store.parse_request_id
_nonempty_text, _valid_subject, _valid_ts = core_store.nonempty_text, core_store.valid_subject, core_store.valid_ts
_merge_file, _migrate_legacy = core_store.merge_journal_file, core_store.migrate_legacy_journal


def runner_port_enabled():
    return core_store.runner_port_enabled()
def journal_dir():
    return core_store.resolve_journal_dir(DEFAULT_DIR, LEGACY_DIR, _MIGRATED, _migrate_legacy)
def journal_path(now):
    return os.path.join(journal_dir(), core_store.journal_month_filename(now))
@functools.lru_cache(maxsize=1)
def installation_receipt():
    return core_store.read_installation_receipt()
def installed_sha():
    return installation_receipt().get("source_sha")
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
    kept, notes = core_store.load_factory_experiments(__file__)
    for message in notes:
        _note(message)
    return kept
def factory_state_dir():
    return core_store.factory_state_dir()
def factory_state(state_dir=None):
    state, note = core_store.load_factory_state(state_dir or factory_state_dir())
    if note:
        _note(note)
    return state
def arm_for(cluster_root, experiment, state_dir=None, now=None):
    if not experiment:
        return "control"
    return core_store.resolve_arm(cluster_root, experiment, factory_state(state_dir), now or time.time())
def treatment_names(arm, side, name):
    return arm == "treatment" and core_store.treatment_matches(factory_experiments(), arm, side, name)
def arms_for(cluster_root):
    return core_store.stamp_experiment_arms(factory_experiments(), lambda e: arm_for(cluster_root, e))
def assigned_arm(repo, ticket, gate=False):
    if not factory_experiments() or (number := core_store.parse_ticket_number(ticket)) is None:
        return None
    for path in core_store.journal_event_files(journal_dir(), reverse=True):
        lines, _ = core_store.read_journal_lines(path)
        if lines is not None:
            found, arm = core_store.find_assigned_arm(lines, repo, number, gate=gate)
            if found:
                return arm
    return None
def emit(event, actor, **fields):
    row, line = core_store.build_journal_row(
        event, actor, time.time(), fields, runner_port=runner_port_enabled, sha=installed_sha(),
        manifest=installation_receipt().get("manifest"), via_tick=bool(os.environ.get("COORD_TICK_RUN")), version=VERSION,
    )
    def append(row, line, write=None, lock=fcntl.LOCK_EX):
        return core_store.append_journal_row(
            row, line, journal_dir(), journal_path, write=write, lock=lock,
            has_merged=lambda lines, repo, pr: core_store.has_merged_row(lines, repo, pr),
        )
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
    spool = core_store.journal_spool_path(DEFAULT_DIR)
    if row["event"] != "job_ended" and not os.path.isfile(spool):
        return append(row, line)
    storage = __import__(f"{__package__}.inbox" if __package__ else "inbox", fromlist=["write_journal_row"])
    return storage.write_journal_row(row, line, append, _record_inbox, spool)
def _decision_months(now=None):
    return core_store.journal_month_paths(journal_path, time.time() if now is None else now, newest_first=True)
def record_decision(subject, answer, by, source):
    values, bad = core_store.validate_decision(subject, answer, by, source)
    if bad:
        print(f"journal: decision not written: invalid {', '.join(bad)}", file=sys.stderr)
        return None
    row = emit("decision", values["source"], **values)
    return {**values, "time": row["ts"], "ts": row["ts"]} if row else None
def latest_decision(subject, now=None):
    if not _valid_subject(subject):
        return None
    for path in _decision_months(now):
        lines, err = core_store.read_journal_lines(path, encoding="utf-8", errors="replace")
        if err is not None:
            print(f"journal: decision not read ({path}): {err}", file=sys.stderr)
            return None
        if lines is not None and (decision := core_store.latest_decision_in_lines(lines, subject)) is not None:
            return decision
    return None
def recent_rows(now=None):
    """Rows from this month's and last month's journal, oldest first."""
    for path in core_store.journal_month_paths(journal_path, time.time() if now is None else now):
        if not os.path.exists(path):
            continue
        try:
            with open(path) as handle:
                yield from core_store.parse_jsonl_rows(handle)
        except OSError:
            continue
def open_attempt(repo, ticket, now=None):
    """The last started attempt of a ticket that has no attempt_ended row, or None."""
    return core_store.fold_open_attempt(recent_rows(now), repo, ticket)
def end_attempt(repo, ticket, status, **fields):
    """Write attempt_ended{completed|failed|cut|superseded} once for an open attempt."""
    if (row := open_attempt(repo, ticket)) is None:
        return False
    emit("attempt_ended", fields.pop("actor", "ticket"), repo=repo, ticket=ticket, status=status,
         attempt=row.get("attempt"), started=row.get("ts"), **fields)
    return True
def emit_gap(actor, card, missing, looked, topic=None):
    emit("gap", actor, **core_store.gap_fields(card, missing, looked, topic))
def _record_inbox(row):
    try:
        import inbox
        inbox.record_journal(row, wait=INBOX_WAIT)
    except Exception as exc:
        print(f"journal: {row['event']} not queued: {exc}", file=sys.stderr)
