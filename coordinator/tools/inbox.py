from datetime import datetime
import contextlib
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import uuid

KINDS = frozenset(
    "pr_opened pr_new_head pr_merged pr_review gate_verdict gate_queued ci_main human_signal "
    "timer_due alarm round_cap merge_held close_failed launch_failed recut".split()
)
WAKE = "alarm,round_cap,merge_held,close_failed,launch_failed,recut,human_signal,timer_due"
STATUSES = ("pending", "claimed", "done", "failed")
CLEAR = "run_id=NULL, claimed_by=NULL, claimed_pid=NULL, lease_until=NULL"
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS inbox(
        id INTEGER PRIMARY KEY, ts REAL, source TEXT, kind TEXT, dedupe_key TEXT UNIQUE,
        session TEXT, repo TEXT, pr INTEGER, head TEXT, payload TEXT,
        status TEXT DEFAULT 'pending', attempts INTEGER DEFAULT 0, claimed_by TEXT,
        claimed_pid INTEGER, lease_until REAL, run_id TEXT, tier TEXT, done_ts REAL,
        error TEXT)""",
    """CREATE TABLE IF NOT EXISTS seen(
        key TEXT PRIMARY KEY, ts REAL)""",
    """CREATE TABLE IF NOT EXISTS meta(
        k TEXT PRIMARY KEY, v TEXT)""",
    """CREATE TABLE IF NOT EXISTS timers(
        id TEXT PRIMARY KEY, due_ts REAL, period REAL, payload TEXT)""",
    """CREATE TABLE IF NOT EXISTS outbox(
        id INTEGER PRIMARY KEY, ts REAL, run_id TEXT, kind TEXT, target TEXT, body TEXT,
        reason TEXT, dedupe_key TEXT UNIQUE, status TEXT DEFAULT 'pending',
        attempts INTEGER DEFAULT 0, lease_until REAL, sent_ts REAL)""",
)
DB_NAME = "inbox.db"
JOURNAL_KINDS = {
    "gate_queued": "gate_queued",
    "gate_verdict": "gate_verdict",
    "merged": "pr_merged",
    "merged_outside_lane": "pr_merged",
    "alarm_raised": "alarm",
    "round_cap": "round_cap",
    "merge_held": "merge_held",
    "close_failed": "close_failed",
    "launch_failed": "launch_failed",
    "recut": "recut",
}


def _db_path():
    path = os.environ.get("COORD_INBOX_DIR") or os.path.expanduser("~/.local/state/coordinator")
    os.makedirs(path, exist_ok=True)
    return os.path.join(path, DB_NAME)


def _read_version(conn):
    return conn.execute("PRAGMA user_version").fetchone()[0]


def _remaining_ms(deadline):
    return max(0, int((deadline - time.monotonic()) * 1000))


def _lock_wait(lock, deadline):
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise TimeoutError(lock.name) from None
            time.sleep(0.01)


def _begin(conn, deadline):
    if deadline is not None:
        conn.execute("PRAGMA busy_timeout = %d" % _remaining_ms(deadline))
    conn.execute("BEGIN IMMEDIATE")


def _init(conn, deadline=None):
    _begin(conn, deadline)
    try:
        if _read_version(conn) == 0:
            for statement in SCHEMA:
                conn.execute(statement)
            conn.execute("PRAGMA user_version=1")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def connect(deadline=None):
    path = _db_path()
    timeout = 30 if deadline is None else _remaining_ms(deadline) / 1000
    conn = sqlite3.connect(path, isolation_level=None, timeout=timeout)
    conn.row_factory = sqlite3.Row
    try:
        if _read_version(conn) == 0:
            with open(path + ".init", "w") as lock:
                if deadline is None:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                else:
                    _lock_wait(lock, deadline)
                conn.execute("PRAGMA journal_mode=WAL")
                _init(conn, deadline)
        version = _read_version(conn)
        if version != 1:
            raise RuntimeError("unsupported inbox user_version: %r" % (version,))
    except BaseException:
        conn.close()
        raise
    return conn


@contextlib.contextmanager
def txn(deadline=None):
    conn = connect(deadline)
    _begin(conn, deadline)
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def enqueue(kind, key, *, source, ts, session="coordinator", repo=None, pr=None, head=None,
            payload=None, tier=None):
    with txn() as conn:
        return _insert(conn, kind, key, source=source, ts=ts, session=session, repo=repo, pr=pr,
                       head=head, payload=payload, tier=tier)


def _insert(conn, kind, key, *, source, ts, session="coordinator", repo=None, pr=None, head=None,
            payload=None, tier=None):
    if kind not in KINDS:
        raise ValueError(kind)
    wake = frozenset((os.environ.get("COORD_INBOX_WAKE_KINDS") or WAKE).split(","))
    tier = tier or ("wake" if kind in wake else "batch")
    seen = conn.execute("INSERT OR IGNORE INTO seen(key, ts) VALUES (?, ?)", (key, ts))
    if seen.rowcount == 0:
        return False
    conn.execute(
        "INSERT INTO inbox (ts, source, kind, dedupe_key, session, repo, pr, head, payload, tier)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)",
        (ts, source, kind, key, session, repo, pr, head,
         None if payload is None else json.dumps(payload), tier),
    )
    return True


def _alarm_gen(conn, name):
    row = conn.execute("SELECT v FROM meta WHERE k=?", ("alarm_gen:" + str(name),)).fetchone()
    return 0 if row is None else int(row[0])


def from_journal(conn, row):
    data = row.get("data") or {}
    event = row["event"]
    if event == "alarm_withdrawn":
        conn.execute(
            "INSERT INTO meta (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
            ("alarm_gen:" + str(data.get("alarm")), str(_alarm_gen(conn, data.get("alarm")) + 1)),
        )
        return None
    kind = JOURNAL_KINDS.get(event)
    if kind is None:
        return None
    pr, ticket = row.get("pr"), row.get("ticket")
    num = pr if pr is not None else ticket if ticket is not None else ""
    payload = None
    if kind == "alarm":
        name = data.get("alarm")
        gen = _alarm_gen(conn, name)
        key = f"alarm:{name}:{gen}"
        payload = {"alarm": name, "generation": gen}
    else:
        key = f"{kind}:{row.get('repo') or ''}#{num}:{row.get('head') or ''}"
    return dict(
        kind=kind,
        key=key,
        source="journal",
        ts=row["ts"],
        repo=row.get("repo"),
        pr=pr if pr is not None else ticket,
        head=row.get("head"),
        payload=payload,
    )


def apply_journal(conn, row, *, since=None):
    canonical = json.dumps(
        json.loads(json.dumps(row, default=str)), sort_keys=True, separators=(",", ":")
    )
    key = "line:" + hashlib.sha256(canonical.encode()).hexdigest()
    line = conn.execute("INSERT OR IGNORE INTO seen(key, ts) VALUES (?, ?)", (key, row["ts"]))
    if line.rowcount == 0:
        return "skipped"
    event = from_journal(conn, row)
    if event is None:
        return "skipped"
    if since is not None and row["ts"] < since:
        conn.execute(
            "INSERT OR IGNORE INTO seen(key, ts) VALUES (?, ?)", (event["key"], event["ts"])
        )
        return "seen_only"
    queued = _insert(conn, event.pop("kind"), event.pop("key"), **event)
    return "enqueued" if queued else "skipped"


def record_journal(row, *, wait):
    deadline = time.monotonic() + wait
    with txn(deadline) as conn:
        apply_journal(conn, row)


def _durable_append(fd, line):
    offset = os.lseek(fd, 0, os.SEEK_CUR)
    if offset and os.pread(fd, 1, offset - 1) != b"\n":
        line = b"\n" + line
    if os.write(fd, line) != len(line):
        os.ftruncate(fd, offset)
        raise OSError("short journal write")
    os.fsync(fd)


def _replay_job_spool(row, line, append, delivered, spool):
    os.makedirs(os.path.dirname(spool), exist_ok=True)
    job_ended = row["event"] == "job_ended"
    lock = fcntl.LOCK_EX | fcntl.LOCK_NB
    with open(spool + ".lock", "a") as owner, \
            contextlib.closing(sqlite3.connect(spool, timeout=30 if job_ended else 0)) as db, db:
        fcntl.flock(owner, fcntl.LOCK_EX if job_ended else lock)
        _begin(db, None)
        db.execute("CREATE TABLE IF NOT EXISTS pending (seq INTEGER PRIMARY KEY, line TEXT NOT NULL)")
        try:
            for seq, pending in db.execute("SELECT seq, line FROM pending ORDER BY seq").fetchall():
                outcome = json.loads(pending)
                append(outcome, pending, _durable_append, lock)
                db.execute("DELETE FROM pending WHERE seq = ?", (seq,))
                delivered.append(outcome)
            if job_ended:
                return append(row, line, _durable_append, lock)
        except OSError as exc:
            if not job_ended:
                print(f"journal: spool replay deferred: {exc}", file=sys.stderr)
                return None
            db.execute("INSERT INTO pending (line) VALUES (?)", (line,))
            db.commit()
            print(f"journal: job_ended spooled: {exc}", file=sys.stderr)
            return {**row, "spooled": True}


def write_journal_row(row, line, append, notify, spool):
    job_ended = row["event"] == "job_ended"
    config = os.environ.get("COORDQ_TICKETS_CONFIG") or os.path.expanduser("~/.coordinator/tickets.json")
    try:
        with open(config, encoding="utf-8") as handle:
            enabled = json.load(handle)["RUNNER_PORT"] is True
    except (OSError, ValueError, KeyError, TypeError):
        enabled = False
    if not enabled:
        return append(row, line)

    delivered = []
    try:
        result = _replay_job_spool(row, line, append, delivered, spool)
    except (OSError, sqlite3.Error, ValueError) as exc:
        if job_ended and os.path.isfile(spool):
            raise OSError(f"spool operation failed: {exc}") from exc
        print(f"journal: spool operation failed: {exc}", file=sys.stderr)
        if job_ended:
            return append(row, line, _durable_append, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return append(row, line)
    finally:
        if os.environ.get("COORD_INBOX_HOOK") == "on":
            for written in delivered:
                notify(written)
    return result if job_ended else append(row, line)


FALLBACK_ID = "fallback"


def _fallback_seconds():
    return float(os.environ.get("COORD_INBOX_FALLBACK_SECONDS") or 7200)


def _set_meta(conn, k, v):
    conn.execute(
        "INSERT INTO meta (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
        (k, v),
    )


def _last_run(conn):
    row = conn.execute("SELECT v FROM meta WHERE k=?", ("last_run",)).fetchone()
    return None if row is None else float(row[0])


def add_timer(id, *, due_ts, period=None, payload=None):
    if period is not None and period <= 0:
        raise ValueError(period)
    if payload is not None and not isinstance(payload, dict):
        raise TypeError("timer payload must be a dict")
    with txn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO timers (id, due_ts, period, payload) VALUES (?,?,?,?)",
            (id, due_ts, period, None if payload is None else json.dumps(payload)),
        )


def cancel_timer(id):
    with txn() as conn:
        conn.execute("DELETE FROM timers WHERE id=?", (id,))


def set_last_run(*, now):
    with txn() as conn:
        _set_meta(conn, "last_run", now)


def ensure_fallback(*, now):
    with txn() as conn:
        last = _last_run(conn)
        secs = _fallback_seconds()
        conn.execute(
            "INSERT OR IGNORE INTO timers (id, due_ts, period, payload) VALUES (?,?,?,?)",
            (FALLBACK_ID, (last if last is not None else now) + secs, secs, None),
        )


def enqueue_due_timers(*, now):
    count = 0
    with txn() as conn:
        last, secs = _last_run(conn), _fallback_seconds()
        rows = conn.execute(
            "SELECT id, due_ts, period, payload FROM timers WHERE due_ts <= ? ORDER BY due_ts",
            (now,),
        ).fetchall()
        for row in rows:
            timer, due_ts, period, payload = row[0], row[1], row[2], row[3]
            if timer == FALLBACK_ID and last is not None and now - last < secs:
                conn.execute(
                    "UPDATE timers SET due_ts=? WHERE id=?", (last + secs, timer)
                )
                continue
            extra = json.loads(payload) if payload else {}
            if _insert(
                conn,
                "timer_due",
                f"timer_due:{timer}:{due_ts}",
                source="timer",
                ts=now,
                payload={**extra, "timer": timer},
            ):
                count += 1
            if period:
                conn.execute(
                    "UPDATE timers SET due_ts=? WHERE id=?",
                    (due_ts + ((now - due_ts) // period + 1) * period, timer),
                )
            else:
                conn.execute("DELETE FROM timers WHERE id=?", (timer,))
    return count


def _payload(raw):
    try:
        return None if raw is None else json.loads(raw)
    except ValueError:
        return raw


def claim(session, *, worker, now, lease=900, limit=50, pid=None):
    with txn() as conn:
        ids = [
            row[0]
            for row in conn.execute(
                "SELECT id FROM inbox WHERE status='pending' AND session=? ORDER BY id LIMIT ?",
                (session, limit),
            )
        ]
        token = uuid.uuid4().hex
        for row_id in ids:
            conn.execute(
                "UPDATE inbox SET status='claimed', claimed_by=?, claimed_pid=?, lease_until=?,"
                " attempts=attempts+1, run_id=? WHERE id=? AND status='pending'",
                (worker, pid, now + lease, token, row_id),
            )
        rows = conn.execute("SELECT * FROM inbox WHERE run_id=? ORDER BY id", (token,)).fetchall()
    return [dict(row, payload=_payload(row["payload"])) for row in rows]


def _apply(conn, rows, sql, extra=()):
    return sum(
        conn.execute(sql, tuple(extra) + (row["id"], row["run_id"])).rowcount for row in rows
    )


def _update(rows, sql, extra=()):
    with txn() as conn:
        return _apply(conn, rows, sql, extra)


def _ack(conn, rows, now):
    return _apply(
        conn,
        rows,
        "UPDATE inbox SET status='done', done_ts=?, lease_until=NULL"
        " WHERE id=? AND run_id=? AND status='claimed'",
        (now,),
    )


def ack(rows, *, now):
    with txn() as conn:
        return _ack(conn, rows, now)


def release(rows, *, count_attempt):
    sql = "UPDATE inbox SET status='pending', " + CLEAR
    sql += "" if count_attempt else ", attempts=attempts-1"
    return _update(rows, sql + " WHERE id=? AND run_id=? AND status='claimed'")


def _alive(pid):
    if pid is None:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def reap(*, now):
    with txn() as conn:
        n = 0
        rows = conn.execute(
            "SELECT id, claimed_pid, lease_until, attempts FROM inbox"
            " WHERE status='claimed' AND lease_until < ?",
            (now,),
        ).fetchall()
        for row in rows:
            if not (now - row["lease_until"] > 3600 or not _alive(row["claimed_pid"])):
                continue
            if row["attempts"] >= 3:
                conn.execute(
                    "UPDATE inbox SET status='failed', error='attempts', done_ts=?, " + CLEAR
                    + " WHERE id=?",
                    (now, row["id"]),
                )
            else:
                conn.execute(
                    "UPDATE inbox SET status='pending', " + CLEAR + " WHERE id=?",
                    (row["id"],),
                )
            n += 1
        return n


def counts():
    with contextlib.closing(connect()) as conn:
        rows = conn.execute("SELECT status, COUNT(*) FROM inbox GROUP BY status").fetchall()
    return {**dict.fromkeys(STATUSES, 0), **dict(rows)}


NOTICE_PREFIX = "notice-"
OWN_NOTICE = "kind='request_notice' AND dedupe_key LIKE 'notice-%'"
CLOSED_NOTICE = "(" + OWN_NOTICE + " AND COALESCE(reason,'')='closed')"
OUTBOX_KINDS = ("hc_send", "coordq_send", "request_notice", "none")
REISSUE_AFTER = 86400

def outbox_shadow_on():
    return os.environ.get("COORD_INBOX_SHADOW") != "0"

def _outbox_insert(conn, run_id, index, kind, target, body, reason, now, *, kinds=None, notice_prefix=None):
    valid = OUTBOX_KINDS if kinds is None else kinds
    prefix = NOTICE_PREFIX if notice_prefix is None else notice_prefix
    if kind not in valid or run_id.startswith(prefix) or (kind == "none" and not (reason or "").strip()):
        raise ValueError(kind)
    return conn.execute(
        "INSERT OR IGNORE INTO outbox (ts, run_id, kind, target, body, reason, dedupe_key) VALUES (?,?,?,?,?,?,?)",
        (now, run_id, kind, target, body, reason, f"{run_id}:{index}"),
    ).rowcount == 1

def outbox_add(run_id, index, kind, target, body, *, reason=None, now, txn_fn=None, insert_fn=None):
    with (txn_fn or txn)() as conn:
        return (insert_fn or _outbox_insert)(conn, run_id, index, kind, target, body, reason, now)

def _outbox_claim(skip, clock, lease, *, txn_fn=None, closed_notice=None):
    closed, marks = CLOSED_NOTICE if closed_notice is None else closed_notice, ",".join("?" * len(skip))
    with (txn_fn or txn)() as conn:
        row = conn.execute(
            "SELECT * FROM outbox WHERE status='pending' AND NOT %s AND id NOT IN (%s) ORDER BY id LIMIT 1" % (closed, marks),
            tuple(skip),
        ).fetchone()
        if row is None:
            return None
        now = clock()
        if row["kind"] == "none":
            conn.execute("UPDATE outbox SET status='sent', sent_ts=? WHERE id=?", (now, row["id"]))
            return dict(row), None
        attempts, lease_until = row["attempts"] + 1, now + lease
        conn.execute("UPDATE outbox SET status='sending', attempts=?, lease_until=? WHERE id=?", (attempts, lease_until, row["id"]))
        return dict(row, attempts=attempts, lease_until=lease_until), (attempts, lease_until)

def outbox_drain(sender, *, now, shadow=None, lease=600, limit=50, clock=None, txn_fn=None, shadow_fn=None, claim_fn=None, closed_notice=None):
    tx, closed = txn_fn or txn, CLOSED_NOTICE if closed_notice is None else closed_notice
    if shadow is None:
        shadow = (shadow_fn or outbox_shadow_on)()
    if shadow:
        with tx() as conn:
            return {"would_send": conn.execute("SELECT COUNT(*) FROM outbox WHERE status='pending' AND kind!='none' AND NOT " + closed).fetchone()[0]}
    clock, sent, errors, skip = clock or (lambda: now), 0, 0, [-1]
    claim_one = claim_fn or (lambda s, c, le: _outbox_claim(s, c, le, txn_fn=tx, closed_notice=closed))
    for _ in range(limit):
        claimed = claim_one(skip, clock, lease)
        if claimed is None:
            break
        row, token = claimed
        if token is None:
            sent += 1
            continue
        try:
            sender(row)
        except Exception:
            errors += 1
            skip.append(row["id"])
            continue
        with tx() as conn:
            sent += conn.execute(
                "UPDATE outbox SET status='sent', sent_ts=? WHERE id=? AND status='sending' AND attempts=? AND lease_until=?",
                (clock(), row["id"], *token),
            ).rowcount
    return {"sent": sent, "errors": errors}

def outbox_reap(*, now, txn_fn=None):
    unknown, extra = 0, {}
    with (txn_fn or txn)() as conn:
        for row in conn.execute("SELECT id, kind, attempts FROM outbox WHERE status='sending' AND lease_until < ?", (now,)).fetchall():
            if row["kind"] == "hc_send":
                conn.execute("UPDATE outbox SET status='unknown' WHERE id=?", (row["id"],))
                unknown += 1
                continue
            key = "requeued" if row["attempts"] < 3 else "failed"
            conn.execute("UPDATE outbox SET status=?, lease_until=NULL WHERE id=?", ("pending" if key == "requeued" else "failed", row["id"]))
            extra[key] = extra.get(key, 0) + 1
    return {"unknown": unknown, **extra}

def _outbox_notice_key(repo, pr, head, action, again=False, *, notice_prefix=None):
    prefix = NOTICE_PREFIX if notice_prefix is None else notice_prefix
    return prefix + hashlib.sha256(json.dumps([repo, pr, head, action]).encode()).hexdigest() + ("-again" if again else "")

def _outbox_insert_notice(conn, run_id, repo, pr, head, action, ts, again, *, notice_key_fn=None):
    key_fn = notice_key_fn or _outbox_notice_key
    return conn.execute(
        "INSERT OR IGNORE INTO outbox (ts, run_id, kind, target, body, dedupe_key) VALUES (?,?,?,?,?,?)",
        (ts, run_id, "request_notice", "%s#%s" % (repo, pr), json.dumps({"repo": repo, "pr": pr, "head": head, "action": action}), key_fn(repo, pr, head, action, again)),
    ).rowcount == 1

def outbox_request_notice(run_id, index, repo, pr, head, action, *, now, txn_fn=None, insert_notice_fn=None):
    with (txn_fn or txn)() as conn:
        return (insert_notice_fn or _outbox_insert_notice)(conn, run_id, repo, pr, head, action, now, False)

def outbox_close_requests(*, now, txn_fn=None, own_notice=None):
    own, closed = OWN_NOTICE if own_notice is None else own_notice, 0
    with (txn_fn or txn)() as conn:
        for row in conn.execute("SELECT id, ts, body FROM outbox WHERE " + own + " AND reason IS NOT 'closed'").fetchall():
            notice = json.loads(row["body"])
            if conn.execute("SELECT 1 FROM inbox WHERE kind='pr_merged' AND repo=? AND pr=? AND ts>=? LIMIT 1", (notice["repo"], notice["pr"], row["ts"])).fetchone():
                closed += conn.execute("UPDATE outbox SET reason='closed' WHERE id=?", (row["id"],)).rowcount
    return closed

def outbox_reissue_due(*, now, txn_fn=None, own_notice=None, reissue_after=None, insert_notice_fn=None):
    own, after, insert_notice, raised = OWN_NOTICE if own_notice is None else own_notice, REISSUE_AFTER if reissue_after is None else reissue_after, insert_notice_fn or _outbox_insert_notice, 0
    with (txn_fn or txn)() as conn:
        rows = conn.execute(
            "SELECT run_id, ts, body, dedupe_key FROM outbox WHERE " + own + " AND reason IS NOT 'closed' AND dedupe_key NOT LIKE '%-again' AND ts < ?",
            (now - after,),
        ).fetchall()
        for row in rows:
            n = json.loads(row["body"])
            raised += insert_notice(conn, row["run_id"], n["repo"], n["pr"], n["head"], n["action"], row["ts"], True)
    return raised


POLL_LIMIT, POLL_FIELDS = 100, "number,headRefOid,isDraft,createdAt,labels,reviews"
POLL_HUMAN_LABEL, POLL_CI_CONTEXTS = "merge:human-ok", "srw/agent-check"

def poll_configured_repos():
    return [repo.strip() for repo in (os.environ.get("COORD_INBOX_REPOS") or "").split(",") if repo.strip()]
def poll_ci_contexts(*, default=None):
    return frozenset(part.strip() for part in (os.environ.get("COORD_INBOX_CI_CONTEXTS") or (POLL_CI_CONTEXTS if default is None else default)).split(",") if part.strip())

def _poll_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and abs(value) < 2 ** 63
def _poll_valid(pr, *, int_fn=None):
    return isinstance(pr, dict) and (int_fn or _poll_int)(pr.get("number")) and isinstance(pr.get("headRefOid"), str) and isinstance(pr.get("createdAt"), str)
def _poll_mark(conn, key, ts):
    conn.execute("INSERT OR IGNORE INTO seen(key, ts) VALUES (?,?)", (key, ts))
def _poll_epoch(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()

def _poll_gh_json(argv, label, run_fn, floor_fn):
    result = run_fn(argv, timeout=120, limit=floor_fn(), caller_name="inbox_poll")
    if result.returncode:
        raise RuntimeError(f"{label} exit {result.returncode}")
    return json.loads(result.stdout)

def poll_fetch(repo, run_fn, floor_fn, *, limit=None, fields=None):
    lim, flds = POLL_LIMIT if limit is None else limit, POLL_FIELDS if fields is None else fields
    prs = _poll_gh_json(["gh", "pr", "list", "-R", repo, "--state", "open", "--limit", str(lim), "--json", flds], "gh pr list", run_fn, floor_fn)
    if isinstance(prs, list) and len(prs) == lim:
        print(f"{repo}: {lim} open pull requests returned; any beyond the newest {lim} are not polled this pass", file=sys.stderr)
    return prs

def poll_fetch_status(repo, run_fn, floor_fn):
    data = _poll_gh_json(["gh", "api", f"repos/{repo}/commits/HEAD/status?per_page=100"], "gh api", run_fn, floor_fn)
    return {key: data.get(key) for key in ("sha", "statuses", "total_count")} if isinstance(data, dict) else data

def _poll_fetch_each(repos, fetch_fn, expected_type, label, budget_error):
    catch_budget = budget_error or ()
    for repo in repos:
        try:
            data = fetch_fn(repo)
        except catch_budget:
            raise
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
            print(f"{repo}: fetch failed: {type(exc).__name__}", file=sys.stderr)
            continue
        if not isinstance(data, expected_type):
            print(f"{repo}: fetch returned {type(data).__name__}, not a {label}", file=sys.stderr)
            continue
        yield repo, data

def poll_prs(repos, fetch, *, now, budget_error=(), valid_fn=None, poll_pr_fn=None):
    is_valid, handle_pr, total = valid_fn or _poll_valid, poll_pr_fn or _poll_pr, 0
    for repo, prs in _poll_fetch_each(repos, fetch, list, "list", budget_error):
        for pr in prs:
            if not is_valid(pr):
                print(f"{repo}: skipped a malformed pull request", file=sys.stderr)
                continue
            try:
                total += handle_pr(repo, pr, now)
            except (KeyError, TypeError, ValueError, AttributeError) as exc:
                print(f"{repo}#{pr['number']}: skipped: {type(exc).__name__}", file=sys.stderr)
    return total

def poll_ci(repos, fetch_status, *, now, budget_error=(), int_fn=None, contexts_fn=None, txn_fn=None, insert_fn=None):
    is_int, get_contexts, tx, ins, total = int_fn or _poll_int, contexts_fn or poll_ci_contexts, txn_fn or txn, insert_fn or _insert, 0
    for repo, data in _poll_fetch_each(repos, fetch_status, dict, "dict", budget_error):
        sha, statuses, total_count = data.get("sha"), data.get("statuses"), data.get("total_count")
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha) or not isinstance(statuses, list):
            print(f"{repo}: skipped a malformed status reply", file=sys.stderr)
            continue
        if is_int(total_count) and total_count > len(statuses):
            print(f"{repo}: {total_count} statuses, {len(statuses)} returned; the rest are not polled", file=sys.stderr)
        contexts, found = get_contexts(), False
        with tx() as conn:
            for status in (s for s in statuses if isinstance(s, dict) and isinstance(s.get("context"), str) and s["context"] in contexts):
                found, context, state = True, status["context"], status.get("state")
                if state in ("failure", "error", "success"):
                    total += ins(conn, "ci_main", f"ci_main:{repo}:{sha}:{context}:{state}", source="poll", ts=now, repo=repo, head=sha, payload={"context": context, "state": state}, tier="wake" if state in ("failure", "error") else "batch")
        if not found:
            print(f"{repo}: no Mac-published status", file=sys.stderr)
    return total

def _poll_pr(repo, pr, now, *, txn_fn=None, insert_fn=None, mark_fn=None, epoch_fn=None, human_label=None):
    tx, ins, mark, epoch = txn_fn or txn, insert_fn or _insert, mark_fn or _poll_mark, epoch_fn or _poll_epoch
    label_name, number, head, created, count = POLL_HUMAN_LABEL if human_label is None else human_label, pr["number"], pr["headRefOid"], epoch(pr["createdAt"]), 0
    with tx() as conn:
        stored = conn.execute("SELECT v FROM meta WHERE k=?", ("activated_at",)).fetchone()
        activated = None if stored is None else float(stored["v"])
        opened, new_head = f"pr_opened:{repo}#{number}:", f"pr_new_head:{repo}#{number}:{head}"
        first = conn.execute("SELECT 1 FROM seen WHERE key=?", (opened,)).fetchone() is None
        old = activated is not None and created < activated
        def emit(skip, kind, key, ts, payload=None):
            if skip:
                mark(conn, key, ts)
                return 0
            return ins(conn, kind, key, source="poll", ts=ts, repo=repo, pr=number, head=head, payload=payload)
        if first:
            count += emit(old, "pr_opened", opened, created, {"draft": bool(pr.get("isDraft"))})
            mark(conn, new_head, now)
        else:
            count += emit(False, "pr_new_head", new_head, now)
        if label_name in {label["name"] for label in pr.get("labels") or []}:
            count += emit(first and old, "human_signal", f"human_signal:{repo}#{number}:{label_name}", created if first and old else now, {"verified": False, "label": label_name})
        for review in (r for r in pr.get("reviews") or [] if isinstance(r, dict)):
            rid, state, submitted = review.get("id"), review.get("state"), review.get("submittedAt")
            if not isinstance(rid, str) or not rid or state == "PENDING" or not isinstance(submitted, str):
                continue
            reviewed = epoch(submitted)
            skip_rev = activated is not None and reviewed < activated
            count += emit(skip_rev, "pr_review", f"pr_review:{repo}#{number}:{rid}", reviewed, {"review": rid, "state": state})
            count += emit(skip_rev, "human_signal", f"human_signal:{repo}#{number}:{rid}", reviewed, {"verified": False, "review": rid})
    return count
