from collections import defaultdict
from datetime import datetime, timedelta
import fcntl
from itertools import chain
import json
import math
import os
from pathlib import Path
import re
from signal import SIGKILL
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

import hourly_selftest
import incident_filer
import journal
import learner
import tickets_config
from coord_logs import redact
from status_line import learner_notice, read_journal

TICK_JOB = "dev.coordinator.tick"
HEAL_REPO = "shyamsivakumar/mac-ops"
JOURNAL_PROBE = f"""import json
from pathlib import Path
import sys
import time
sys.path.insert(0, "coordinator/bin")
import journal
head = sys.argv[1]
receipt = Path.home() / ".local/state/mac-ops/coordinator-installation.json"
receipt.parent.mkdir(parents=True)
receipt.write_text(json.dumps({{"source_sha": head, "checkout": str(Path.cwd()),
                               "installed_at": time.time(), "manifest": {{}}}}))
row = journal.emit("merge_health_probe", "tick_health", repo={HEAL_REPO!r}, head=head)
durable = isinstance(row, dict) and not row.get("spooled") and row in journal.recent_rows()
reason = ("missing receipt" if row is None
          else "spooled receipt" if isinstance(row, dict) and row.get("spooled") else "unreadable receipt")
print("PASS journal-write" if durable else "FAIL journal-write: " + reason)
raise SystemExit(0 if durable else 1)
"""
HOLD_REASONS = ("loop code hold", "prompt hold")
MERGED = ("merged", "merged_outside_lane")
STOP_DAYS = 7 * 86400
TICK_RUN_S = 600
READ_LIMIT = 10
READ_TIMEOUT = 10
READ_DEADLINE = 30
TICK_LINE = re.compile(
    r"^(\d{4}-\d\d-\d\d \d\d:\d\d) ([A-Z]{2,5}) \| tick \| exit=0\b", re.MULTILINE
)


def tick_hold_reason():
    try:
        holds = json.loads((Path.home() / ".coordinator/job-holds.json").read_text())
    except (OSError, ValueError):
        return None
    tick = holds.get(TICK_JOB) if isinstance(holds, dict) else None
    reason = tick.get("reason") if isinstance(tick, dict) else None
    return " ".join(reason.splitlines()) if isinstance(reason, str) else None


def stale_log_alarm():
    log = Path.home() / "Library/Logs/coordinator/tick.log"
    try:
        age = max(0, time.time() - log.stat().st_mtime)
    except OSError:
        age = None
    reason = tick_hold_reason()
    if reason is not None:
        return f"held: {TICK_JOB} ({reason})"
    if age is not None and age <= 65 * 60:
        return ""
    loaded = "launchd state unavailable"
    try:
        result = subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/{TICK_JOB}"],
            capture_output=True, text=True, errors="replace", timeout=5,
        )
        match = re.search(r"^\s*(path = .+)$", result.stdout, re.MULTILINE)
        if result.returncode == 0 and match:
            loaded = match.group(1).strip()
        elif result.returncode != 0 and "Could not find service" in result.stderr:
            loaded = "launchd job is unloaded"
    except (OSError, subprocess.TimeoutExpired):
        pass
    elapsed = "unavailable (missing or unreadable)" if age is None else f"{age / 60:.1f} minutes"
    return f"ALARM: tick.log age {elapsed}; {loaded}"


def job_exit_alarms(listing):
    alarms = []
    for line in listing.splitlines():
        fields = line.split("\t")
        if len(fields) != 3:
            continue
        pid, status, label = fields
        if not label.startswith(("dev.coordinator.", "com.shyam.")):
            continue
        if re.fullmatch(r"[1-9][0-9]*", pid.strip()):
            continue
        try:
            code = int(status)
        except ValueError:
            continue
        if code in (0, 78):
            continue
        alarms.append(f"ALARM: job {label} last exit {code}")
    return "\n".join(alarms)


def drift_alarm():
    receipt = Path.home() / ".local/state/mac-ops/coordinator-installation.json"
    marker = Path.home() / "Library/Logs/coordinator/install-drift.first-seen"
    cache = marker.with_name("install-drift.status.json")
    try:
        checkout = Path(json.loads(receipt.read_text())["checkout"])
        now = time.time()
        try:
            report = json.loads(cache.read_text())
        except (OSError, ValueError):
            report = {"checked": 0}
        if now - report["checked"] >= 600:
            result = subprocess.run(
                [sys.executable, str(checkout / "install_coordinator.py"), "status", "--no-smoke"],
                cwd=checkout, capture_output=True, text=True, timeout=30,
            )
            status = json.loads(result.stdout)
            report = {
                "checked": now,
                "in_sync": status["in_sync"],
                "differs": status["differs"],
                "config_key_drift": status["config_key_drift"],
                "unsourced_code": status["unsourced_code"],
            }
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(report))
        key_drift = report.get("config_key_drift", [])
        if report["in_sync"] and not key_drift:
            marker.unlink(missing_ok=True)
            return ""
        if not marker.exists():
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(str(now))
        first_seen = float(marker.read_text())
        if now - first_seen < 1800:
            return ""
        names = ", ".join(
            [Path(path).name for path in report["differs"][:5]]
            + key_drift[:5]
            + report.get("unsourced_code", [])[:5]
        )
        minutes = int((now - first_seen) / 60)
        return (
            f"ALARM: installed coordinator differs from {checkout} "
            f"for {minutes} minutes: {names}"
        )
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return ""


def limit(value, default, whole=False):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number) or number <= 0 or (whole and number != int(number)):
        return default
    return int(number) if whole else number


def rows_by_pr(rows):
    grouped = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        ts, repo, pr = row.get("ts"), row.get("repo"), row.get("pr")
        if (
            isinstance(ts, bool)
            or not isinstance(ts, (int, float))
            or not math.isfinite(ts)
        ):
            continue
        if not isinstance(repo, str) or isinstance(pr, bool) or not isinstance(pr, int):
            continue
        grouped.setdefault((repo, pr), []).append((ts, row))
    for seq in grouped.values():
        seq.sort(key=lambda pair: pair[0])
    return grouped


def held_alarm(rows, *, now, hours, state=None):
    hours = limit(hours, 6)
    alarms = []
    for (repo, pr), seq in rows_by_pr(rows).items():
        head = next(
            (
                r["head"]
                for _, r in reversed(seq)
                if isinstance(r.get("head"), str) and r["head"]
            ),
            None,
        )
        holds = [
            (ts, r["data"]["reason"])
            for ts, r in seq
            if r.get("event") == "merge_held"
            and r.get("head") == head
            and isinstance(r.get("data"), dict)
            and r["data"].get("reason") in HOLD_REASONS
        ]
        if not holds:
            continue
        held, reason = holds[-1]
        age = now - held
        if age <= hours * 3600 or age > STOP_DAYS:
            continue
        if any(r.get("event") in MERGED and ts >= held for ts, r in seq):
            continue
        note = ""
        if state is not None:
            verdict = state(repo, pr, head)
            if verdict == "stale":
                continue
            if verdict == "unknown":
                note = " (state not read)"
        alarms.append(
            f"ALARM: {repo}#{pr} held {age / 3600:.1f} h ({reason}), no merge since{note}"
        )
    return "\n".join(sorted(alarms))


def idle_alarm(rows, ticks, *, now, count, state=None):
    count = limit(count, 8, whole=True)
    rows = list(rows)
    if len(ticks) < count:
        return ""
    start = sorted(ticks)[-count] - TICK_RUN_S
    for row in rows:
        data = row.get("data") if isinstance(row, dict) else None
        ts = row.get("ts") if isinstance(data, dict) and data.get("via_tick") else None
        if isinstance(ts, (int, float)) and not isinstance(ts, bool) and ts >= start:
            return ""
    waiting = []
    for (repo, pr), seq in rows_by_pr(rows).items():
        ts, last = seq[-1]
        data = last.get("data")
        if (
            last.get("event") == "gate_verdict"
            and isinstance(data, dict)
            and data.get("verdict") == "FAIL"
            and ts < start
            and now - ts <= STOP_DAYS
        ):
            note = ""
            if state is not None:
                verdict = state(repo, pr, last.get("head"))
                if verdict == "stale":
                    continue
                if verdict == "unknown":
                    note = " (state not read)"
            waiting.append((f"{repo}#{pr}", note))
    if not waiting:
        return ""
    names = ", ".join(name + note for name, note in sorted(waiting))
    return f"ALARM: {count} finished ticks did nothing; gate FAIL waiting on {names}"


def finished_ticks(text):
    ticks = []
    for stamp, zone in TICK_LINE.findall(text):
        parsed = time.strptime(stamp, "%Y-%m-%d %H:%M")
        dst = (
            1
            if time.daylight and zone == time.tzname[1]
            else 0
            if zone == time.tzname[0]
            else -1
        )
        ticks.append(time.mktime(tuple(parsed)[:8] + (dst,)))
    return ticks


def pr_state_reader():
    try:
        import gh_gateway
    except (ImportError, OSError, ValueError):
        return lambda repo, pr, head: "unknown"
    answers = {}
    started = time.monotonic()
    refused = object()

    def read(repo, pr):
        if len(answers) >= READ_LIMIT:
            return refused
        elapsed = time.monotonic() - started
        if elapsed >= READ_DEADLINE:
            return refused
        timeout = max(1, min(READ_TIMEOUT, READ_DEADLINE - elapsed))
        try:
            result = gh_gateway.run(
                ["gh", "api", f"repos/{repo}/pulls/{pr}"],
                timeout=timeout,
                limit=gh_gateway.floor(),
            )
            if result.returncode != 0:
                return None
            body = json.loads(result.stdout)
            if not isinstance(body, dict):
                return None
            block = body.get("head")
            sha = block.get("sha") if isinstance(block, dict) else None
            if body.get("state") not in ("open", "closed"):
                return None
            if not isinstance(sha, str) or not sha:
                return None
            return sha, body["state"]
        except (
            subprocess.TimeoutExpired,
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            gh_gateway.ApiBudgetExhausted,
        ):
            return None

    def asked(repo, pr, head):
        if not isinstance(repo, str) or isinstance(pr, bool) or not isinstance(pr, int):
            return "unknown"
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
            return "unknown"
        if any(part in (".", "..") for part in repo.split("/")):
            return "unknown"
        key = (repo, pr)
        if key not in answers:
            answer = read(repo, pr)
            if answer is refused:
                return "unknown"
            answers[key] = answer
        answer = answers[key]
        if answer is None:
            return "unknown"
        sha, status = answer
        if status == "closed":
            return "stale"
        if isinstance(head, str) and head and sha.lower() != head.lower():
            return "stale"
        return "live"

    return asked


def journal_rows(now):
    paths = {journal.journal_path(moment) for moment in (now, now - STOP_DAYS - 86400)}
    for path in sorted(paths):
        try:
            with open(path) as handle:
                for line in handle:
                    if '"pr":null' in line and '"via_tick"' not in line:
                        continue
                    try:
                        yield json.loads(line)
                    except ValueError:
                        continue
        except OSError:
            continue


def stop_rules_alarm():
    if os.environ.get("COORD_STOP_RULES") != "on":
        return ""
    now = time.time()
    log = Path.home() / "Library/Logs/coordinator/tick.log"
    try:
        with open(log, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - 262144))
            ticks = finished_ticks(handle.read().decode("utf-8", "replace"))
    except OSError:
        ticks = []
    rows = list(journal_rows(now))
    state = pr_state_reader()
    return "\n".join(
        part
        for part in (
            held_alarm(
                rows, now=now, hours=os.environ.get("COORD_HELD_HOURS"), state=state
            ),
            idle_alarm(
                rows, ticks, now=now,
                count=os.environ.get("COORD_IDLE_TICKS"), state=state,
            ),
        )
        if part
    )


REFUSAL_WINDOW = 30 * 60
REFUSAL_HISTORY = 24 * 3600
DRIVE_LOG = Path(".local/state/harness-loop/drive.log")
DRIVE_HEADER = re.compile(r"=== ([01]\d|2[0-3]):([0-5]\d):([0-5]\d)")
DRIVE_START = re.compile(r"ticket #([1-9]\d*)[: ].*?\brefused: (.+)")
DRIVE_LOAD = re.compile(r"load .*: starting up to (\d+) live builders; (\d+) live")
DRIVE_PR = re.compile(r"#([1-9]\d*) [a-f0-9]{7,40}: (.*)")
DISPATCH_REFUSAL = re.compile(
    r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) refill refused "
    r"([^/\s:#]+/[^/\s:#]+)#([1-9]\d*): (?:.*?\s)?refused: (.+)"
)
REFUSAL_REF = re.compile(r"[\w.-]+/[\w.-]+#[1-9][0-9]*", re.ASCII)
REFUSAL_EVENTS = ("refused", "gate_skipped", "merge_held")


def drive_refusals(lines, *, captured_at, cutoff):
    following = datetime.fromtimestamp(captured_at)
    rows, pending = [], []
    for line in reversed(lines):
        header = DRIVE_HEADER.fullmatch(line.strip())
        if header:
            hour, minute, second = map(int, header.groups())
            stamp = following.replace(hour=hour, minute=minute, second=second, microsecond=0)
            if stamp > following:
                stamp -= timedelta(days=1)
            following = stamp
            if stamp.timestamp() <= cutoff:
                break
            rows.extend(dict(row, ts=stamp.timestamp(), row_id=f"drive.log:{int(stamp.timestamp())}:{index}")
                        for index, row in enumerate(pending))
            pending.clear()
            continue
        if match := DRIVE_LOAD.search(line):
            pending.append({"event": "builder_capacity", "data": {"max": int(match[1]), "live": int(match[2])}})
            continue
        if match := DRIVE_START.fullmatch(line.strip()):
            number, reason = match.groups()
            subject = {"ticket": int(number)}
            if line.rstrip().endswith(")") and "(refused: " in line:
                reason = reason[:-1]
        elif match := DRIVE_PR.fullmatch(line.strip()):
            number, outcome = match.groups()
            subject = {"pr": int(number)}
            if outcome.startswith("PASS -> merge 1 "):
                reason = outcome.removeprefix("PASS -> merge 1 ").split(" is not mergeable: ")[-1]
            elif outcome == "no gate -> nothing queued":
                reason = "nothing queued"
            else:
                continue
        else:
            continue
        pending.append({"event": "refused", "repo": "shyamsivakumar/mac-ops",
                        **subject, "data": {"reason": redact(reason)}})
    return rows[::-1]


def dispatch_refusals(lines):
    for line in lines:
        if match := DISPATCH_REFUSAL.fullmatch(line):
            stamp, repo, number, reason = match.groups()
            try:
                ts = datetime.fromisoformat(stamp).timestamp()
            except (ValueError, OverflowError, OSError):
                continue
            yield {"event": "refused", "ts": ts, "repo": repo, "ticket": number,
                   "row_id": f"dispatch.log:{stamp}:{repo}#{number}", "data": {"reason": redact(reason)}}


def refusal_spikes(rows, *, now=None):
    now = time.time() if now is None else now
    groups = defaultdict(list)
    for row in rows:
        if not isinstance(row, dict) or row.get("event") not in REFUSAL_EVENTS:
            continue
        ts, data = row.get("ts"), row.get("data")
        if type(ts) not in (int, float) or not now - REFUSAL_HISTORY < ts <= now or not isinstance(data, dict):
            continue
        reason = data.get("reason")
        ref = f"{row.get('repo')}#{row.get('ticket') or row.get('pr')}"
        if not isinstance(reason, str) or not REFUSAL_REF.fullmatch(ref):
            continue
        reason = " ".join(redact(reason).split()).rstrip(".")
        if re.fullmatch(r"needs exactly one stage label, found \d+", reason):
            reason = "needs exactly one stage label"
        if reason and reason.isprintable():
            groups[reason].append((ts, ref))
    alerts = []
    for reason, hits in sorted(groups.items()):
        end, episode, current, window_count = now, [], set(), 0
        for ts, ref in sorted(hits, reverse=True):
            if end - ts >= REFUSAL_WINDOW:
                break
            if now - ts < REFUSAL_WINDOW:
                current.add(ref)
                window_count += 1
            end = ts
            episode.append(ref)
        if len(episode) > 20 or len(current) > 3:
            alerts.append({"reason": reason, "count": len(episode), "tickets": sorted(set(episode)),
                           "window_count": window_count, "window_tickets": sorted(current)})
    return alerts


def learner_record(rows, now, directory):
    boundary = int(now // learner.TICK) * learner.TICK
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".learner.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        recorded, _ = read_journal(directory, boundary, max(now, time.time()))
        if any(r["event"] == "learner_tick" and (r.get("data") or {}).get("boundary") == boundary
               for r in recorded if isinstance(r.get("data"), dict)):
            return
        findings = learner.tick(rows, now=now)
        if journal.emit("learner_tick", "tick_health", boundary=boundary, findings=findings) is None:
            raise OSError("learner tick journal append failed")
        return findings


def learner_notification(findings):
    card_id = "learner-fast-speed"
    suggestion = next((f for f in findings if f["query"] == "top_lever" and f["checked"] is None), None)
    notice = learner_notice({"learner_lever": suggestion})
    args = [sys.executable, str(Path(__file__).with_name("board.py"))]
    if notice:
        card = {"id": card_id, "owner": "shyam", "group": "Coordinator", "kind": "info", "title": notice}
        args.extend(("raise", json.dumps(card)))
    else:
        args.extend(("remove", card_id))
    try:
        if subprocess.run(args, capture_output=True, timeout=5).returncode == 0:
            return ""
    except (OSError, subprocess.TimeoutExpired):
        pass
    return "ALARM: learner notification could not be written"


def refusal_alarm(now=None, *, scheduled=False):
    enabled = os.environ.get("COORD_REFUSAL_SPIKES") != "off"
    record = scheduled and os.environ.get("COORD_LEARNER") != "off"
    if not (enabled or record):
        return ""
    now = time.time() if now is None else now
    warnings, log_rows = [], []
    queue_dir = Path(os.environ.get("COORDQ_DIR", os.path.expanduser("~/Code/coordinator/queue")))
    for kind, path in (("drive", Path.home() / DRIVE_LOG), ("dispatch", queue_dir / "dispatch.log")):
        try:
            with path.open("rb") as log:
                source = os.fstat(log.fileno())
                offset = max(0, source.st_size - (2 << 20))
                log.seek(offset)
                lines = log.read(source.st_size - offset).decode("utf-8", "replace").split("\n")
                lines = lines[bool(offset):-1]
            if kind == "drive":
                log_rows.extend(drive_refusals(lines, captured_at=source.st_mtime, cutoff=now - REFUSAL_HISTORY))
            else:
                log_rows.extend(dispatch_refusals(lines))
        except FileNotFoundError:
            continue
        except OSError:
            warnings.append(f"ALARM: refusal {kind} log unreadable")
    directory = os.environ.get("COORD_JOURNAL_DIR") or os.path.expanduser(journal.DEFAULT_DIR)
    rows, unreadable = read_journal(directory, now - REFUSAL_HISTORY, now)
    if unreadable and enabled:
        warnings.append("ALARM: refusal journal unreadable")
    if record:
        try:
            findings = learner_record([*rows, *log_rows], now, directory)
            if findings is not None:
                last = next((r["data"].get("findings", []) for r in reversed(rows)
                             if r["event"] == "learner_tick" and isinstance(r.get("data"), dict)), [])
                if any(isinstance(f, dict) and f.get("query") == "top_lever" and f.get("checked") is None
                       for f in [*findings, *(last if isinstance(last, list) else [])]):
                    if notification := learner_notification(findings):
                        warnings.append(notification)
        except OSError:
            warnings.append("ALARM: learner tick could not be recorded")
    alerts = [
        f"ALARM: refusal spike: {hit['reason']} ({hit['window_count']} in 30 min, "
        f"{hit['count']} in episode): {', '.join(hit['window_tickets'])}"
        for hit in (refusal_spikes(chain(log_rows, rows), now=now) if enabled else [])
    ]
    return "\n".join(warnings + alerts)


def incident_pass(*, scheduled=True, **kwargs):
    if not scheduled:
        return []
    try:
        return incident_filer.incident_pass(**kwargs)
    except Exception as exc:
        journal.emit("incident_poll_failed", "tick_health", repo=incident_filer.TARGET_REPO, reason=type(exc).__name__)
        return []


def tick_alarm():
    scheduled = Path(sys.argv[0]).name == "coord-tick"
    if scheduled:
        incident_pass(scheduled=True)
    listing = ""
    try:
        listing = subprocess.run(
            ["launchctl", "list"], capture_output=True, text=True, timeout=5,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        pass
    return "\n".join(
        part
        for part in (
            stale_log_alarm(),
            job_exit_alarms(listing),
            drift_alarm(),
            stop_rules_alarm(),
            refusal_alarm(scheduled=scheduled),
        )
        if part
    )


def merge_health_tick(rows, *, head, selftest, journal_write, pending, load, reported=()):
    """Build a tick receipt from one window of journal rows and measured health."""
    rows = rows if isinstance(rows, (list, tuple)) else None
    activity = {"gate_runs": False, "builder_starts": False}
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        if row.get("event") == "gate_verdict":
            activity["gate_runs"] = True
        if (row.get("event") == "launched" and row.get("kind") == "build"
                and isinstance(row.get("thread"), str) and row["thread"]):
            activity["builder_starts"] = True
    selftest_status = {"PASS": True, "FAIL": False, "not-due": "not-due"}
    signals = {
        "selftest": selftest_status.get(selftest) if isinstance(selftest, str) else None,
        "journal_writes": journal_write if isinstance(journal_write, bool) else None,
        "load": None,
    }
    if type(load) in (int, float) and 0 <= load < math.inf:
        signals["load"] = load < 0.75 * (os.cpu_count() or 1)
    for signal, active in activity.items():
        demand = pending.get(signal) if isinstance(pending, dict) else None
        if rows is None:
            signals[signal] = None
        elif active or demand is True:
            signals[signal] = active
        else:
            signals[signal] = "idle" if demand is False else None
    unreadable = [signal for signal, value in signals.items() if value is None and signal not in reported]
    if unreadable:
        row = journal.emit("merge_health_unreadable", "tick_health", head=head, signals=unreadable)
        if row and isinstance(reported, list):
            reported.extend(unreadable)
    return {"event": "merge_health_tick", "ts": time.time(), "head": head, "data": signals}


def attribute_selftest_failure(checkout, baseline, head, failure, *, run_journal_probe=False):
    if not all(isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (baseline, head)):
        return None
    observed = re.fullmatch(r"FAIL ([a-z][a-z0-9-]*): [^\r\n]+", failure) if isinstance(failure, str) else None
    if observed is None or not isinstance(checkout, (str, os.PathLike)):
        return None
    checkout = Path(checkout)
    if not checkout.is_absolute() or not checkout.is_dir() or baseline == head:
        return None
    with TemporaryDirectory(prefix="mac-ops-selftest-replay-") as directory:
        scratch = Path(directory).resolve()
        source = scratch / "checkout"
        env = {
            "PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": str(scratch), "TMPDIR": str(scratch), "LANG": "C",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
        }
        profile = f"""(version 1)(allow default)(deny network*)
(deny file-read-data (subpath {json.dumps(str(Path.home().resolve()))})
  (subpath "/private/tmp") (subpath "/private/var/folders"))
(allow file-read-data (subpath {json.dumps(str(scratch))}))
(deny file-read-data (regex #"/[.]env([./]|$)"))
(deny file-write*)(allow file-write* (subpath {json.dumps(str(scratch))}))
(deny file-write* (subpath {json.dumps(str(source))}))"""
        expected_pass = f"PASS {observed[1]}"
        expected_fail = f"FAIL {observed[1]}:"
        deadline = time.monotonic() + 240

        def git(*args, cwd=source):
            return subprocess.check_output(["git", *args], cwd=cwd, env=env, stderr=subprocess.PIPE,
                                           text=True, timeout=20).splitlines()

        try:
            chain = git("rev-list", "--first-parent", "--max-count=5", head, cwd=checkout)
            if baseline not in chain:
                return None
            git("clone", "--quiet", "--local", "--no-checkout", "--no-hardlinks", "--no-tags",
                "--", str(checkout), str(source), cwd=scratch)
            culprit = None
            for revision in chain[:chain.index(baseline) + 1]:
                git("checkout", "--quiet", "--detach", revision)
                home = scratch / revision
                home.mkdir()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                command = ([sys.executable, "-B", "-c", JOURNAL_PROBE, revision] if run_journal_probe
                           else [sys.executable, str(source / "coordinator/overnight/overnight"), "selftest"])
                with subprocess.Popen(
                    ["/usr/bin/sandbox-exec", "-p", profile, *command],
                    cwd=source, env={**env, "HOME": str(home), "TMPDIR": str(home),
                                     "COORDINATOR_TEST_ISOLATION_DIR": str(home / "isolation")},
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, start_new_session=True,
                ) as replay:
                    try:
                        output, _ = replay.communicate(timeout=min(remaining, 90))
                    except subprocess.TimeoutExpired:
                        os.killpg(replay.pid, SIGKILL)
                        raise
                rows = [line for line in output.splitlines() if line == expected_pass or line.startswith(expected_fail)]
                if len(rows) != 1 or replay.returncode not in (0, 1):
                    return None
                if rows[0] == expected_pass:
                    return culprit
                if replay.returncode != 1 or rows[0] != failure:
                    return None
                culprit = revision
        except (OSError, subprocess.SubprocessError, UnicodeError):
            return None
    return None


def _merge_selftest():
    executable, _ = hourly_selftest.resolve_executable()
    if executable is None:
        return None, None
    try:
        result = subprocess.run([sys.executable, str(executable), "selftest"],
                                capture_output=True, text=True, timeout=240)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None, None
    lines = result.stdout.splitlines()
    if result.returncode == 0 and len(lines) == len(hourly_selftest.EXPECTED) and set(lines) == {
        f"PASS {name}" for name in hourly_selftest.EXPECTED
    }:
        return "PASS", None
    failures = [line for line in lines if line.startswith("FAIL ")]
    return ("FAIL", failures[0]) if result.returncode == 1 and failures else (None, None)


def scheduled_merge_health(post_merge_watch, revert_merge, publish_card):
    if os.environ.get("XPC_SERVICE_NAME") != TICK_JOB:
        return
    try:
        config = tickets_config.load().get("repos", {}).get(HEAL_REPO, {})
        enabled = config.get("healMerges", True)
        if enabled is False:
            return
        if enabled is not True:
            raise ValueError("healMerges must be a boolean")
        path = Path.home() / ".local/state/mac-ops/merge-health.json"
        _scheduled_merge_health(path, time.time(), post_merge_watch, revert_merge, publish_card)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        print(f"ALARM: merge health observation unavailable ({type(exc).__name__})", file=sys.stderr)


def _scheduled_merge_health(path, now, post_merge_watch, revert_merge, publish_card):
    journal.installation_receipt.cache_clear()
    receipt = journal.installation_receipt()
    if not isinstance(receipt, dict):
        raise ValueError("invalid installation receipt")
    head, checkout, installed = (receipt.get(k) for k in ("source_sha", "checkout", "installed_at"))
    if not (isinstance(head, str) and re.fullmatch(r"[0-9a-f]{40}", head)
            and isinstance(checkout, str) and Path(checkout).is_absolute()
            and type(installed) in (int, float) and 0 < installed <= now):
        raise ValueError("invalid installation receipt")
    try:
        state = json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    last = state.get("last")
    if last and last["ts"] >= now:
        return
    same_head = last and last["head"] == head
    baseline = state.get("baseline") if same_head else last
    samples = state.get("samples", []) if same_head else []
    reported = state.get("reported", []) if same_head else []
    if len(samples) < 2 or last["data"]["selftest"] is None:
        selftest, failure = _merge_selftest()
    else:
        selftest, failure = {True: "PASS", False: "FAIL"}.get(last["data"]["selftest"]), None
    journal.installation_receipt.cache_clear()
    if journal.installation_receipt() != receipt:
        return
    cutoff = max(installed, last["ts"] if last else now - 1800)
    rows, unreadable = read_journal(journal.journal_dir(), min(cutoff, now - 5400), now)
    gate_waiting, builder_waiting = {}, {}
    for row in rows:
        event = row["event"]
        if event in ("gate_queued", "gate_verdict", "merged", "merged_outside_lane") or (
            event == "dropped" and row.get("kind") == "gate"
        ):
            key = tuple(str(row.get(field)) for field in ("repo", "pr", "head"))
            gate_waiting[key] = event == "gate_queued"
        elif row.get("kind") == "build" and event in ("enqueued", "launched", "dropped"):
            builder_waiting[str(row.get("item"))] = event == "enqueued"
    pending = {} if unreadable else {"gate_runs": any(gate_waiting.values()),
                                      "builder_starts": any(builder_waiting.values())}
    probe = journal.emit("merge_health_probe", "tick_health", repo=HEAL_REPO, head=head)
    try:
        load = os.getloadavg()[2]
    except OSError:
        load = None
    sample = merge_health_tick([row for row in rows if row["ts"] >= cutoff], head=head, selftest=selftest,
                               journal_write=bool(probe) and not probe.get("spooled"),
                               pending=pending, load=load, reported=reported)
    sample["ts"] = now
    observing = len(samples) < 2
    if observing:
        samples.append(sample)
    green = state.get("green")
    window_green = state.get("window_green") if same_head else green
    if selftest == "PASS":
        green = head
    elif green == head and selftest == "FAIL":
        green = window_green
    settled = state.get("healed")
    repair = state.get("repair")
    reconciling = repair is not None
    regressions = []
    if observing and baseline and settled != head:
        window = {"sha": head, "parent": baseline["head"], "ts": samples[0]["ts"]}
        before = baseline
        if window_green and failure:
            before = {**baseline, "data": {**baseline["data"], "selftest": True}}
        regressions = post_merge_watch([before, *samples], window)
        if repair is None:
            for regression in regressions:
                signal = regression["signal"]
                if signal == "selftest" and failure:
                    culprit = attribute_selftest_failure(checkout, window_green, head, failure)
                elif signal == "journal_writes":
                    reason = "missing receipt" if probe is None else "spooled receipt"
                    culprit = attribute_selftest_failure(checkout, baseline["head"], head, f"FAIL journal-write: {reason}",
                                                         run_journal_probe=True)
                else:
                    continue
                if culprit:
                    repair = {"merge": culprit, "observed_head": head, "signal": signal}
                    break
    updated = dict(last=sample, baseline=baseline, samples=samples, green=green,
                   window_green=window_green, reported=reported, repair=repair,
                   alarm=state.get("alarm") if same_head else None, healed=settled)
    if repair:
        if not reconciling:
            hourly_selftest.save(path, updated)
        observed = repair["observed_head"]
        signal = repair.get("signal", "selftest")
        if revert_merge(HEAL_REPO, repair["merge"], signal=signal, before=True, after=False, observed_head=observed):
            updated.update(repair=None, healed=observed)
            if reconciling and publish_card(f"merge-health-{observed[:12]}-MO-1741", "remove") == "wrote" and observed == head:
                updated["alarm"] = False
        elif reconciling:
            updated["repair"] = None
            if observed == head and not regressions:
                regressions = [{"signal": signal}]
    if regressions and updated["healed"] != head and not updated["alarm"]:
        ident = f"merge-health-{head[:12]}-MO-1741"
        signals = ", ".join(r["signal"] for r in regressions)
        item = {"id": ident, "group": "Coordinator", "kind": "action",
                "title": f"Merge health needs review for {head[:12]}", "why": signals}
        if publish_card(ident, "raise", item) == "wrote":
            updated["alarm"] = True
            journal.emit("merge_health_needs_review", "tick_health", repo=HEAL_REPO, head=head, signals=signals)
    hourly_selftest.save(path, updated)
