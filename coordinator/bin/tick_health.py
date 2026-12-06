import fcntl
from itertools import chain
import json
import os
from pathlib import Path
from signal import SIGKILL
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from typing import TYPE_CHECKING

_BIN = str(Path(__file__).resolve().parent)
if _BIN not in sys.path:
    sys.path.insert(0, _BIN)
if TYPE_CHECKING:
    import core_stall
    import core_status
elif __package__:
    from . import core_stall, core_status
else:
    import core_stall
    import core_status

import hourly_selftest
import incident_filer
import journal
import learner
import tickets_config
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
HOLD_REASONS = core_status.HOLD_REASONS
MERGED = core_status.MERGED
STOP_DAYS = core_status.STOP_DAYS
TICK_RUN_S = core_status.TICK_RUN_S
READ_LIMIT = core_stall.READ_LIMIT
READ_TIMEOUT = core_stall.READ_TIMEOUT
READ_DEADLINE = core_stall.READ_DEADLINE
TICK_LINE = core_status.TICK_LINE

job_exit_alarms = core_status.job_exit_alarms
limit = core_status.limit
rows_by_pr = core_status.rows_by_pr
held_alarm = core_status.held_alarm
idle_alarm = core_status.idle_alarm
finished_ticks = core_status.finished_ticks
merge_health_signals = core_status.merge_health_signals
redact = core_status.redact


def tick_hold_reason():
    try:
        holds = json.loads((Path.home() / ".coordinator/job-holds.json").read_text())
    except (OSError, ValueError):
        return None
    return core_stall.extract_hold_reason(holds, TICK_JOB)


def stale_log_alarm():
    log = Path.home() / "Library/Logs/coordinator/tick.log"
    try:
        age = max(0, time.time() - log.stat().st_mtime)
    except OSError:
        age = None
    reason = tick_hold_reason()
    if reason is not None or (age is not None and age <= core_stall.STALE_LOG_WINDOW_S):
        return core_status.format_stale_log_alarm(age, hold_reason=reason, job=TICK_JOB)
    launchctl = None
    try:
        result = subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/{TICK_JOB}"],
            capture_output=True, text=True, errors="replace", timeout=5,
        )
        launchctl = (result.returncode, result.stdout, result.stderr)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return core_status.format_stale_log_alarm(age, launchctl=launchctl, job=TICK_JOB)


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
        if now - report["checked"] >= core_stall.DRIFT_CACHE_TTL_S:
            result = subprocess.run(
                [sys.executable, str(checkout / "install_coordinator.py"), "status", "--no-smoke"],
                cwd=checkout, capture_output=True, text=True, timeout=30,
            )
            report = core_stall.build_drift_report(json.loads(result.stdout), now)
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(report))
        if report["in_sync"] and not report.get("config_key_drift", []):
            marker.unlink(missing_ok=True)
            return ""
        if not marker.exists():
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(str(now))
        return core_status.format_drift_alarm(report, checkout, float(marker.read_text()), now)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return ""


def pr_state_reader():
    try:
        import gh_gateway
    except (ImportError, OSError, ValueError):
        return lambda repo, pr, head: "unknown"
    answers = {}
    started = time.monotonic()
    refused = object()

    def read(repo, pr):
        timeout = core_stall.pr_read_timeout(len(answers), time.monotonic() - started, read_limit=READ_LIMIT, read_timeout=READ_TIMEOUT, read_deadline=READ_DEADLINE)
        if timeout is None:
            return refused
        try:
            result = gh_gateway.run(
                ["gh", "api", f"repos/{repo}/pulls/{pr}"],
                timeout=timeout,
                limit=gh_gateway.floor(),
            )
            return core_status.parse_pr_state_response(result.stdout) if result.returncode == 0 else None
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
        if not core_status.valid_pr_key(repo, pr):
            return "unknown"
        key = (repo, pr)
        if key not in answers:
            answer = read(repo, pr)
            if answer is refused:
                return "unknown"
            answers[key] = answer
        return core_status.classify_pr_state(answers[key], head)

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


REFUSAL_WINDOW = core_status.REFUSAL_WINDOW
REFUSAL_HISTORY = core_status.REFUSAL_HISTORY
DRIVE_LOG = Path(".local/state/harness-loop/drive.log")
DRIVE_HEADER = core_status.DRIVE_HEADER
DRIVE_START = core_status.DRIVE_START
DRIVE_LOAD = core_status.DRIVE_LOAD
DRIVE_PR = core_status.DRIVE_PR
DISPATCH_REFUSAL = core_status.DISPATCH_REFUSAL
REFUSAL_REF = core_status.REFUSAL_REF
REFUSAL_EVENTS = core_status.REFUSAL_EVENTS

drive_refusals = core_status.drive_refusals
dispatch_refusals = core_status.dispatch_refusals
refusal_spikes = core_status.refusal_spikes


def learner_record(rows, now, directory):
    boundary = int(now // learner.TICK) * learner.TICK
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".learner.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        recorded, _ = read_journal(directory, boundary, max(now, time.time()))
        if core_stall.learner_tick_recorded(recorded, boundary):
            return
        findings = learner.tick(rows, now=now)
        if journal.emit("learner_tick", "tick_health", boundary=boundary, findings=findings) is None:
            raise OSError("learner tick journal append failed")
        return findings


def learner_notification(findings):
    notice = learner_notice({"learner_lever": core_stall.top_unchecked_lever(findings)})
    args = [sys.executable, str(Path(__file__).with_name("board.py")), *core_stall.learner_board_args(notice)]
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
            if findings is not None and core_stall.should_notify_learner(findings, rows):
                if notification := learner_notification(findings):
                    warnings.append(notification)
        except OSError:
            warnings.append("ALARM: learner tick could not be recorded")
    alerts = core_status.format_refusal_alerts(refusal_spikes(chain(log_rows, rows), now=now)) if enabled else []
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
    signals = merge_health_signals(rows, selftest=selftest, journal_write=journal_write, pending=pending, load=load, cpu_count=os.cpu_count() or 1)
    unreadable = [signal for signal, value in signals.items() if value is None and signal not in reported]
    if unreadable:
        row = journal.emit("merge_health_unreadable", "tick_health", head=head, signals=unreadable)
        if row and isinstance(reported, list):
            reported.extend(unreadable)
    return {"event": "merge_health_tick", "ts": time.time(), "head": head, "data": signals}


def attribute_selftest_failure(checkout, baseline, head, failure, *, run_journal_probe=False):
    check_name = core_stall.parse_selftest_failure(baseline, head, failure)
    if check_name is None or not isinstance(checkout, (str, os.PathLike)):
        return None
    checkout = Path(checkout)
    if not checkout.is_absolute() or not checkout.is_dir():
        return None
    with TemporaryDirectory(prefix="mac-ops-selftest-replay-") as directory:
        scratch = Path(directory).resolve()
        source = scratch / "checkout"
        env, profile = core_stall.selftest_replay_sandbox(Path.home().resolve(), scratch, source, devnull=os.devnull)
        deadline = time.monotonic() + core_stall.SELFTEST_REPLAY_BUDGET_S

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
                        output, _ = replay.communicate(timeout=min(remaining, core_stall.SELFTEST_REPLAY_STEP_S))
                    except subprocess.TimeoutExpired:
                        os.killpg(replay.pid, SIGKILL)
                        raise
                verdict = core_stall.classify_selftest_replay(output, replay.returncode, check_name, failure)
                if verdict == "pass":
                    return culprit
                if verdict != "fail":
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
    return core_status.parse_selftest_output(result.returncode, result.stdout, hourly_selftest.EXPECTED)


def scheduled_merge_health(post_merge_watch, revert_merge, publish_card):
    if os.environ.get("XPC_SERVICE_NAME") != TICK_JOB:
        return
    try:
        if not core_stall.heal_merges_enabled(tickets_config.load(), HEAL_REPO):
            return
        path = Path.home() / ".local/state/mac-ops/merge-health.json"
        _scheduled_merge_health(path, time.time(), post_merge_watch, revert_merge, publish_card)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        print(f"ALARM: merge health observation unavailable ({type(exc).__name__})", file=sys.stderr)


def _scheduled_merge_health(path, now, post_merge_watch, revert_merge, publish_card):
    journal.installation_receipt.cache_clear()
    receipt = journal.installation_receipt()
    head, checkout, installed = core_stall.validate_install_receipt(receipt, now)
    try:
        state = json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        state = {}
    ctx = core_stall.prepare_merge_health(state, head, installed, now)
    if ctx is None:
        return
    selftest, failure = _merge_selftest() if ctx["need_selftest"] else (ctx["cached_selftest"], None)
    journal.installation_receipt.cache_clear()
    if journal.installation_receipt() != receipt:
        return
    rows, unreadable = read_journal(journal.journal_dir(), min(ctx["cutoff"], now - core_stall.MERGE_HEALTH_LOOKBACK_S), now)
    pending = core_status.merge_health_pending(rows, unreadable=bool(unreadable))
    probe = journal.emit("merge_health_probe", "tick_health", repo=HEAL_REPO, head=head)
    try:
        load = os.getloadavg()[2]
    except OSError:
        load = None
    sample = merge_health_tick([row for row in rows if row["ts"] >= ctx["cutoff"]], head=head, selftest=selftest,
                               journal_write=bool(probe) and not probe.get("spooled"),
                               pending=pending, load=load, reported=ctx["reported"])
    sample["ts"] = now
    step = core_stall.advance_merge_health(ctx, sample, head=head, selftest=selftest, failure=failure)
    updated, reconciling, regressions = step["updated"], step["reconciling"], []
    repair = updated["repair"]
    if step["watch"] is not None:
        before, window = step["watch"]
        regressions = post_merge_watch([before, *ctx["samples"]], window)
        if repair is None:
            for regression in regressions:
                target = core_stall.merge_health_attribution_args(regression, baseline_head=ctx["baseline"]["head"], window_green=updated["window_green"], failure=failure, probe=probe)
                if target and (culprit := attribute_selftest_failure(checkout, target[0], head, target[1], run_journal_probe=target[2])):
                    repair = updated["repair"] = {"merge": culprit, "observed_head": head, "signal": regression["signal"]}
                    break
    if repair:
        if not reconciling:
            hourly_selftest.save(path, updated)
        reverted = bool(revert_merge(HEAL_REPO, repair["merge"], signal=repair.get("signal", "selftest"), before=True, after=False, observed_head=repair["observed_head"]))
        remove_id, regressions = core_stall.apply_merge_health_repair(updated, repair, head=head, reconciling=reconciling, reverted=reverted, regressions=regressions)
        if remove_id and publish_card(remove_id, "remove") == "wrote" and repair["observed_head"] == head:
            updated["alarm"] = False
    if regressions and updated["healed"] != head and not updated["alarm"]:
        ident, signals, item = core_stall.merge_health_review_card(head, regressions)
        if publish_card(ident, "raise", item) == "wrote":
            updated["alarm"] = True
            journal.emit("merge_health_needs_review", "tick_health", repo=HEAL_REPO, head=head, signals=signals)
    hourly_selftest.save(path, updated)
