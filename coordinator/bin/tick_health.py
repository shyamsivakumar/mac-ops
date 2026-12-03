import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

import gh_gateway
import journal

TICK_JOB = "dev.coordinator.tick"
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
        _, status, label = fields
        if not label.startswith(("dev.coordinator.", "com.shyam.")):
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


def tick_alarm():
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
        )
        if part
    )


def merge_health_tick(rows, *, head, selftest, journal_write, pending, load):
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
    unreadable = [signal for signal, value in signals.items() if value is None]
    if unreadable:
        journal.emit("merge_health_unreadable", "tick_health", head=head, signals=unreadable)
    return {"event": "merge_health_tick", "ts": time.time(), "head": head, "data": signals}


def revert_merge(repo, sha, *, signal=None, before=None, after=None):
    if repo != "shyamsivakumar/mac-ops" or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        return False
    branch = f"auto-revert-{sha}"
    ref = f"refs/heads/{branch}"

    def gh(*args):
        result = gh_gateway.run(["gh", *args], timeout=30, fresh=True, caller_name="merge_watch")
        if result.returncode:
            raise RuntimeError(f"gh {' '.join(args[:2])} exited {result.returncode}")
        return result.stdout.strip()

    def receive(number):
        fields = "number,state,baseRefName,baseRefOid,headRefName,headRefOid,isCrossRepository,mergeCommit"
        pr = json.loads(gh("pr", "view", str(number), "-R", repo, "--json", fields))
        if (pr["number"] != number or pr["baseRefName"] != "main" or pr["headRefName"] != branch
                or pr["isCrossRepository"] is not False or pr["state"] not in ("OPEN", "MERGED")):
            raise RuntimeError("revert pull request identity changed")
        return pr

    try:
        if any(row.get("event") == "auto_revert" and row.get("repo") == repo and row["data"].get("merge") == sha
               for row in journal.recent_rows() if isinstance(row, dict) and isinstance(row.get("data"), dict)):
            return True
        installer = Path(journal.installation_receipt()["checkout"]) / "install_coordinator.py"
        if not installer.is_absolute() or not installer.is_file():
            raise RuntimeError("canonical installer unavailable")
        pulls = json.loads(gh("api", f"repos/{repo}/commits/{sha}/pulls"))
        matches = [pr["number"] for pr in pulls if pr["merge_commit_sha"] == sha
                   and pr["merged_at"] and pr["base"]["ref"] == "main"]
        if len(matches) != 1 or type(matches[0]) is not int or matches[0] < 1:
            raise RuntimeError("no unique pull request merged at that SHA")
        existing = json.loads(gh("pr", "list", "-R", repo, "--state", "all", "--head", branch, "--json", "number"))
        if not isinstance(existing, list) or len(existing) > 1:
            raise RuntimeError("ambiguous revert pull request")
        number = existing[0]["number"] if existing else None
        if existing and (type(number) is not int or number < 1):
            raise RuntimeError("invalid revert pull request number")
        pr = receive(number) if number else None
        with TemporaryDirectory(prefix="mac-ops-revert-") as checkout:
            def git(*args):
                return subprocess.check_output(["git", *args], cwd=checkout, stderr=subprocess.PIPE,
                                               timeout=60).removesuffix(b"\n")

            def delta(old, new):
                return git("diff-tree", "--no-commit-id", "-r", "--raw", "--no-abbrev", "--no-renames", "-z", old, new)

            git("clone", "--quiet", "--no-tags", "--single-branch", "--branch", "main",
                f"https://github.com/{repo}.git", ".")
            base = git("rev-parse", "HEAD").decode("ascii")
            if sha.encode() not in git("rev-list", "--first-parent", base).splitlines():
                raise RuntimeError("target is outside main's first-parent history")
            inverse = delta(sha, f"{sha}^1")
            if not inverse:
                raise RuntimeError("target merge has no changes")
            if not pr or pr["state"] == "OPEN":
                pushed = bool(git("ls-remote", "--refs", "origin", ref))
                if pushed:
                    git("fetch", "--no-tags", "origin", ref)
                    head = git("rev-parse", "FETCH_HEAD").decode("ascii")
                elif pr:
                    raise RuntimeError("revert branch is missing")
                else:
                    parents = git("show", "-s", "--format=%P", sha).split()
                    git("revert", "--no-edit", *(["-m", "1"] if len(parents) > 1 else []), sha)
                    head = git("rev-parse", "HEAD").decode("ascii")
                if delta(base, git("merge-tree", "--write-tree", base, head).decode("ascii")) != inverse:
                    raise RuntimeError("revert would change more than the target merge")
                if not pushed:
                    git("-c", "remote.origin.mirror=false", "push", "--no-follow-tags", "--recurse-submodules=no",
                        "origin", f"{head}:{ref}")
                if not number:
                    url = gh("pr", "create", "-R", repo, "--base", "main", "--head", branch,
                             "--title", f"Revert #{matches[0]}", "--body", f"Reverts {sha}.")
                    match = re.fullmatch(rf"https://github\.com/{re.escape(repo)}/pull/([1-9][0-9]*)", url)
                    if not match:
                        raise RuntimeError("revert pull request URL unreadable")
                    number = int(match[1])
                pr = receive(number)
                if pr["headRefOid"] != head or (pr["state"] == "OPEN" and pr["baseRefOid"] != base):
                    raise RuntimeError("revert pull request head or base moved")
                if pr["state"] == "OPEN":
                    gh("pr", "merge", str(number), "-R", repo, "--squash", "--match-head-commit", head)
                    pr = receive(number)
            landed = (pr["mergeCommit"] or {}).get("oid", "")
            if pr["state"] != "MERGED" or not re.fullmatch(r"[0-9a-f]{40}", landed):
                raise RuntimeError("revert merge unconfirmed")
            git("fetch", "--no-tags", "origin", "refs/heads/main")
            if (landed.encode() not in git("rev-list", "--first-parent", "FETCH_HEAD").splitlines()
                    or delta(f"{landed}^1", landed) != inverse):
                raise RuntimeError("landed pull request is not the exact inverse on main")
        subprocess.run([sys.executable, "-I", str(installer), "install"], cwd=installer.parent,
                       capture_output=True, timeout=300, check=True)
        journal.installation_receipt.cache_clear()
        receipt = journal.emit("auto_revert", "merge_watch", repo=repo, pr=number, merge=sha,
                               signal=signal, before=before, after=after, revert=landed)
        if receipt is None or receipt.get("spooled"):
            raise RuntimeError("auto_revert journal write unconfirmed")
        return True
    except (OSError, subprocess.SubprocessError, RuntimeError, AttributeError, KeyError, TypeError, ValueError) as exc:
        reason = str(exc) if type(exc) is RuntimeError else type(exc).__name__
        print(f"merge_watch: revert {sha} incomplete: {reason}", file=sys.stderr)
        return False
