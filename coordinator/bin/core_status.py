"""Typed Tier-0 status-line core primitives."""
from __future__ import annotations

import collections, datetime, glob, hashlib, itertools, json, math, os, random, re, statistics, sys, time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from pathlib import PurePath
from typing import Any
from zoneinfo import ZoneInfo

MONTH_FILE: re.Pattern[str] = re.compile(r"^events-(\d{4}-\d{2})\.jsonl$")
FRACTION: re.Pattern[str] = re.compile(r"\.(\d+)")
GATE_CLEARS: frozenset[str] = frozenset(("merged", "merged_outside_lane", "partial_merged", "round_cap", "recut", "fix_sent", "gate_skipped"))
CAP_CLEARS: frozenset[str] = frozenset(("merged", "merged_outside_lane", "partial_merged", "gate_cap_waived", "recut"))
ATTEMPT_ENDS: frozenset[str] = frozenset(("ticket_closed", "ticket_abandoned", "merged", "merged_outside_lane", "partial_merged"))

def _finite(val: Any) -> float | None:
    return float(val) if not isinstance(val, bool) and isinstance(val, (int, float)) and abs(val) <= sys.float_info.max else None

def _scalar(val: Any) -> str | None:
    return None if isinstance(val, bool) or not isinstance(val, (int, str)) else (str(val).strip() or None)

def _reject_constant(tok: str) -> Any: raise ValueError(tok)

def _expiry(entry: Any) -> float:
    if not isinstance(entry, dict): return math.inf
    if "expires_at" in entry: return math.inf if (num := _finite(entry["expires_at"])) is None else num
    raw = entry.get("until")
    if not isinstance(raw, str) or not raw: return math.inf
    text = FRACTION.sub(lambda m: "." + (m.group(1) + "000000")[:6], raw[:-1] + "+00:00" if raw.endswith("Z") else raw, count=1)
    try: stamp = datetime.datetime.fromisoformat(text)
    except ValueError: return math.inf
    return (stamp if stamp.tzinfo else stamp.replace(tzinfo=datetime.timezone.utc)).timestamp()

def count_blocked_providers(blocked_file: str | os.PathLike[str] | None, now: float) -> int:
    if not blocked_file or not os.path.exists(blocked_file): return 0
    try:
        with open(blocked_file, encoding="utf-8") as fh: data = json.load(fh, parse_constant=_reject_constant)
    except (OSError, ValueError, RecursionError) as exc:
        print(f"status_line: provider block file unreadable: {exc}", file=sys.stderr); return 0
    blocked = data.get("blocked") if isinstance(data, dict) else None
    if not isinstance(blocked, dict):
        print("status_line: provider block file missing blocked object", file=sys.stderr); return 0
    return sum(1 for e in blocked.values() if not (isinstance(e, dict) and bool(e.get("cooldown")) and _expiry(e) <= now))

def read_journal(journal_dir: str | os.PathLike[str] | None, cutoff: float, now: float) -> tuple[list[dict[str, Any]], int]:
    if not journal_dir or not os.path.isdir(journal_dir): return [], 0
    ym0, ym1 = time.strftime("%Y-%m", time.gmtime(cutoff)), time.strftime("%Y-%m", time.gmtime(now))
    rows: list[tuple[float, dict[str, Any]]] = []; unreadable = 0
    for path in sorted(glob.glob(os.path.join(journal_dir, "events-*.jsonl"))):
        match = MONTH_FILE.match(os.path.basename(path))
        if match and not (ym0 <= match.group(1) <= ym1): continue
        try:
            with open(path, "rb") as fh:
                for number, raw in enumerate(fh, 1):
                    if not raw.strip(): continue
                    try: row = json.loads(raw.decode("utf-8"))
                    except (UnicodeDecodeError, ValueError, RecursionError): unreadable += 1; continue
                    ts = _finite(row.get("ts")) if isinstance(row, dict) else None
                    if not isinstance(row, dict) or ts is None or not isinstance(row.get("event"), str) or not row["event"]: unreadable += 1
                    elif cutoff <= ts <= now: row["row_id"] = f"{os.path.basename(path)}:{number}"; rows.append((ts, row))
        except OSError: unreadable += 1
    rows.sort(key=lambda pair: pair[0])
    return [row for _, row in rows], unreadable

def summarize(journal_dir: str | os.PathLike[str] | None, blocked_file: str | os.PathLike[str] | None,
              now: float | None = None, hours: float = 24.0, stall_minutes: float = 120.0) -> dict[str, Any]:
    now_ts = time.time() if now is None else now
    rows, unreadable = read_journal(journal_dir, now_ts - hours * 3600.0, now_ts)
    merges: set[tuple[str, str | int]] = set(); stalled: set[tuple[str, str]] = set()
    at_gate: dict[tuple[str, str], str | None] = {}; round_cap: dict[tuple[str, str], str | None] = {}
    open_att: dict[tuple[str, str], float] = {}; app_w: dict[str, float] = {}; dec_w: dict[str, float] = {}
    for idx, row in enumerate(rows):
        ev, ts = row["event"], float(row["ts"])
        data: dict[str, Any] = row["data"] if isinstance(row.get("data"), dict) else {}
        repo = row["repo"] if isinstance(row.get("repo"), str) and row["repo"] else None
        pr, tk = _scalar(row.get("pr")), _scalar(row.get("ticket"))
        pr_key, tk_key = ((repo, pr) if repo and pr else None), ((repo, tk) if repo and tk else None)
        if ev in ("merged", "merged_outside_lane", "partial_merged"): merges.add(pr_key if pr_key is not None else ("row", idx))
        if pr_key:
            head = _scalar(row.get("head"))
            if ev == "gate_queued": at_gate[pr_key] = head
            elif ev == "gate_verdict":
                qhead, rhead = at_gate.get(pr_key), round_cap.get(pr_key)
                if pr_key in at_gate and (not head or not qhead or head == qhead): at_gate.pop(pr_key, None)
                if str(data.get("verdict") or "").upper() == "PASS" and pr_key in round_cap and (not head or not rhead or head == rhead): round_cap.pop(pr_key, None)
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
    aged = {k for k, started in open_att.items() if now_ts - started >= stall_minutes * 60.0}
    waiting = {k: min(v for v in (app_w.get(k), dec_w.get(k)) if v is not None) for k in set(app_w) | set(dec_w)}
    oldest: dict[str, Any] | None = None
    if waiting:
        item_id, since = min(waiting.items(), key=lambda kv: (kv[1], kv[0]))
        oldest = {"id": " ".join(item_id.split()), "age_minutes": max(0, int((now_ts - since) // 60))}
    result: dict[str, Any] = {"merges": len(merges), "open_prs_at_gate": len(at_gate), "round_cap_prs": len(round_cap),
        "stalled_attempts": len(stalled | aged), "blocked_providers": count_blocked_providers(blocked_file, now_ts),
        "oldest_waiting_on_shyam": oldest, "unreadable_lines": unreadable}
    if os.environ.get("COORD_LEARNER") != "off":
        receipt: dict[str, Any] = next((r["data"] for r in reversed(rows) if r["event"] == "learner_tick" and now_ts - float(r["ts"]) < 1800 and isinstance(r.get("data"), dict)), {})
        findings = receipt.get("findings")
        for finding in (findings if isinstance(findings, list) else ()):
            if not isinstance(finding, dict): continue
            if finding.get("query") == "top_lever": result["learner_score" if finding.get("checked") else "learner_lever"] = finding
            if finding.get("query") == "liveness": result["learner_liveness"] = finding.get("predicted", {})
    return result

def learner_notice(status: Mapping[str, Any]) -> str:
    finding = status.get("learner_lever")
    if not isinstance(finding, Mapping): return ""
    lever, refs = finding.get("lever"), finding.get("frees")
    if not isinstance(lever, str) or not isinstance(refs, list): return ""
    tickets = ", ".join(ref for ref in refs if isinstance(ref, str))
    text = f"{lever} could free {tickets}" if tickets else ""
    predicted = finding.get("predicted")
    change = predicted.get("change") if isinstance(predicted, Mapping) else None
    if text and type(change) is int and isinstance(change, int) and change < 0: text += f". Expected {abs(change)} fewer idle builders while tickets are blocked"
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())

def format_line(s: Mapping[str, Any]) -> str:
    o = s["oldest_waiting_on_shyam"]
    hrs, rem = divmod(o["age_minutes"], 60) if o else (0, 0)
    age = f"{rem}m" if not hrs else (f"{hrs}h{rem}m" if rem else f"{hrs}h")
    wait = "none" if o is None else f"{o['id']}({age})"
    line = (f"merges={s['merges']} gate={s['open_prs_at_gate']} round_cap={s['round_cap_prs']} "
            f"stalled={s['stalled_attempts']} blocked={s['blocked_providers']} waiting_shyam={wait} unreadable={s['unreadable_lines']}")
    if notice := learner_notice(s): line += f" learner={notice}"
    if overdue := s.get("learner_liveness"): line += f" liveness_violations={overdue.get('violations', 0)}"
    return line

HOLD_REASONS: tuple[str, ...] = ("loop code hold", "prompt hold")
MERGED: tuple[str, ...] = ("merged", "merged_outside_lane")
STOP_DAYS: int = 7 * 86400
TICK_RUN_S: int = 600
TICK_LINE: re.Pattern[str] = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d) ([A-Z]{2,5}) \| tick \| exit=0\b", re.MULTILINE)

def job_exit_alarms(listing: str) -> str:
    alarms: list[str] = []
    for line in listing.splitlines():
        fields = line.split("\t")
        if len(fields) != 3: continue
        pid, status, label = fields
        if not label.startswith(("dev.coordinator.", "com.shyam.")) or re.fullmatch(r"[1-9][0-9]*", pid.strip()): continue
        try: code = int(status)
        except ValueError: continue
        if code not in (0, 78): alarms.append(f"ALARM: job {label} last exit {code}")
    return "\n".join(alarms)

def limit(value: Any, default: int | float, whole: bool = False) -> int | float:
    try: number = float(value)
    except (TypeError, ValueError): return default
    if not math.isfinite(number) or number <= 0 or (whole and number != int(number)): return default
    return int(number) if whole else number

def rows_by_pr(rows: Iterable[Any]) -> dict[tuple[str, int], list[tuple[float, dict[str, Any]]]]:
    grouped: dict[tuple[str, int], list[tuple[float, dict[str, Any]]]] = {}
    for row in rows:
        if not isinstance(row, dict): continue
        ts, repo, pr = row.get("ts"), row.get("repo"), row.get("pr")
        if isinstance(ts, bool) or not isinstance(ts, (int, float)) or not math.isfinite(ts): continue
        if not isinstance(repo, str) or isinstance(pr, bool) or not isinstance(pr, int): continue
        grouped.setdefault((repo, pr), []).append((ts, row))
    for seq in grouped.values(): seq.sort(key=lambda pair: pair[0])
    return grouped

def held_alarm(rows: Iterable[Any], *, now: float, hours: Any, state: Callable[[str, int, str | None], str] | None = None) -> str:
    hours_limit, alarms = limit(hours, 6), []
    for (repo, pr), seq in rows_by_pr(rows).items():
        head: str | None = next((r["head"] for _, r in reversed(seq) if isinstance(r.get("head"), str) and r["head"]), None)
        holds = [(ts, r["data"]["reason"]) for ts, r in seq
                 if r.get("event") == "merge_held" and r.get("head") == head and isinstance(r.get("data"), dict) and r["data"].get("reason") in HOLD_REASONS]
        if not holds: continue
        held, reason = holds[-1]
        age = now - held
        if age <= hours_limit * 3600 or age > STOP_DAYS or any(r.get("event") in MERGED and ts >= held for ts, r in seq): continue
        note = ""
        if state is not None:
            verdict = state(repo, pr, head)
            if verdict == "stale": continue
            if verdict == "unknown": note = " (state not read)"
        alarms.append(f"ALARM: {repo}#{pr} held {age / 3600:.1f} h ({reason}), no merge since{note}")
    return "\n".join(sorted(alarms))

def idle_alarm(rows: Iterable[Any], ticks: Collection[float], *, now: float, count: Any, state: Callable[[str, int, Any], str] | None = None) -> str:
    tick_count, row_list = int(limit(count, 8, whole=True)), list(rows)
    if len(ticks) < tick_count: return ""
    start = sorted(ticks)[-tick_count] - TICK_RUN_S
    for row in row_list:
        data = row.get("data") if isinstance(row, dict) else None
        ts = row.get("ts") if isinstance(data, dict) and data.get("via_tick") else None
        if isinstance(ts, (int, float)) and not isinstance(ts, bool) and ts >= start: return ""
    waiting: list[tuple[str, str]] = []
    for (repo, pr), seq in rows_by_pr(row_list).items():
        ts, last = seq[-1]
        data = last.get("data")
        if last.get("event") == "gate_verdict" and isinstance(data, dict) and data.get("verdict") == "FAIL" and ts < start and now - ts <= STOP_DAYS:
            note = ""
            if state is not None:
                verdict = state(repo, pr, last.get("head"))
                if verdict == "stale": continue
                if verdict == "unknown": note = " (state not read)"
            waiting.append((f"{repo}#{pr}", note))
    if not waiting: return ""
    return f"ALARM: {tick_count} finished ticks did nothing; gate FAIL waiting on {', '.join(name + note for name, note in sorted(waiting))}"

def finished_ticks(text: str) -> list[float]:
    ticks: list[float] = []
    for stamp, zone in TICK_LINE.findall(text):
        p = time.strptime(stamp, "%Y-%m-%d %H:%M")
        dst = 1 if time.daylight and zone == time.tzname[1] else (0 if zone == time.tzname[0] else -1)
        ticks.append(time.mktime((p[0], p[1], p[2], p[3], p[4], p[5], p[6], p[7], dst)))
    return ticks

def merge_health_signals(rows: Any, *, selftest: Any, journal_write: Any, pending: Any, load: Any, cpu_count: int = 1) -> dict[str, bool | str | None]:
    valid_rows = rows if isinstance(rows, (list, tuple)) else None
    activity: dict[str, bool] = {"gate_runs": False, "builder_starts": False}
    for row in valid_rows or ():
        if not isinstance(row, dict): continue
        if row.get("event") == "gate_verdict": activity["gate_runs"] = True
        if row.get("event") == "launched" and row.get("kind") == "build" and isinstance(row.get("thread"), str) and row["thread"]: activity["builder_starts"] = True
    selftest_status: dict[str, bool | str] = {"PASS": True, "FAIL": False, "not-due": "not-due"}
    signals: dict[str, bool | str | None] = {
        "selftest": selftest_status.get(selftest) if isinstance(selftest, str) else None,
        "journal_writes": journal_write if isinstance(journal_write, bool) else None,
        "load": (load < 0.75 * (cpu_count if cpu_count > 0 else 1)) if type(load) in (int, float) and 0 <= load < math.inf else None,
    }
    for signal, active in activity.items():
        demand = pending.get(signal) if isinstance(pending, dict) else None
        signals[signal] = None if valid_rows is None else (active if (active or demand is True) else ("idle" if demand is False else None))
    return signals

SECRET: re.Pattern[str] = re.compile(
    r"(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,}|AKIA[A-Z0-9]{16}"
    r"|(?i:bearer)\s+[A-Za-z0-9._~+/=-]{12,}|(?i:[\w-]*(?:token|secret|password|passwd|key)[\w-]*)[\"']?\s*[=:]\s*(?:\"[^\"]*\"|'[^']*'|[^\s,;\"']+))"
)
REFUSAL_WINDOW: int = 30 * 60
REFUSAL_HISTORY: int = 24 * 3600
DRIVE_HEADER: re.Pattern[str] = re.compile(r"=== ([01]\d|2[0-3]):([0-5]\d):([0-5]\d)")
DRIVE_START: re.Pattern[str] = re.compile(r"ticket #([1-9]\d*)[: ].*?\brefused: (.+)")
DRIVE_LOAD: re.Pattern[str] = re.compile(r"load .*: starting up to (\d+) live builders; (\d+) live")
DRIVE_PR: re.Pattern[str] = re.compile(r"#([1-9]\d*) [a-f0-9]{7,40}: (.*)")
DISPATCH_REFUSAL: re.Pattern[str] = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) refill refused ([^/\s:#]+/[^/\s:#]+)#([1-9]\d*): (?:.*?\s)?refused: (.+)")
REFUSAL_REF: re.Pattern[str] = re.compile(r"[\w.-]+/[\w.-]+#[1-9][0-9]*", re.ASCII)
REFUSAL_EVENTS: tuple[str, ...] = ("refused", "gate_skipped", "merge_held")
def redact(text: str) -> str: return SECRET.sub("[redacted]", text)
def drive_refusals(lines: Sequence[str], *, captured_at: float, cutoff: float) -> list[dict[str, Any]]:
    following = datetime.datetime.fromtimestamp(captured_at)
    rows: list[dict[str, Any]] = []; pending: list[dict[str, Any]] = []
    for line in reversed(lines):
        stripped = line.strip()
        if header := DRIVE_HEADER.fullmatch(stripped):
            stamp = following.replace(hour=int(header[1]), minute=int(header[2]), second=int(header[3]), microsecond=0)
            if stamp > following: stamp -= datetime.timedelta(days=1)
            following = stamp
            if stamp.timestamp() <= cutoff: break
            rows.extend(dict(row, ts=stamp.timestamp(), row_id=f"drive.log:{int(stamp.timestamp())}:{index}") for index, row in enumerate(pending))
            pending.clear(); continue
        if match := DRIVE_LOAD.search(line):
            pending.append({"event": "builder_capacity", "data": {"max": int(match[1]), "live": int(match[2])}}); continue
        if match := DRIVE_START.fullmatch(stripped):
            subject: dict[str, Any] = {"ticket": int(match[1])}; reason = match[2][:-1] if line.rstrip().endswith(")") and "(refused: " in line else match[2]
        elif match := DRIVE_PR.fullmatch(stripped):
            subject, outcome = {"pr": int(match[1])}, match[2]
            if outcome.startswith("PASS -> merge 1 "): reason = outcome.removeprefix("PASS -> merge 1 ").split(" is not mergeable: ")[-1]
            elif outcome == "no gate -> nothing queued": reason = "nothing queued"
            else: continue
        else: continue
        pending.append({"event": "refused", "repo": "shyamsivakumar/mac-ops", **subject, "data": {"reason": redact(reason)}})
    return rows[::-1]
def dispatch_refusals(lines: Iterable[str]) -> Iterator[dict[str, Any]]:
    for line in lines:
        if match := DISPATCH_REFUSAL.fullmatch(line):
            stamp, repo, number, reason = match[1], match[2], match[3], match[4]
            try: ts = datetime.datetime.fromisoformat(stamp).timestamp()
            except (ValueError, OverflowError, OSError): continue
            yield {"event": "refused", "ts": ts, "repo": repo, "ticket": number, "row_id": f"dispatch.log:{stamp}:{repo}#{number}", "data": {"reason": redact(reason)}}
def refusal_spikes(rows: Iterable[Any], *, now: float | None = None) -> list[dict[str, Any]]:
    now_ts = time.time() if now is None else now
    groups: dict[str, list[tuple[float, str]]] = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("event") not in REFUSAL_EVENTS: continue
        ts, data = row.get("ts"), row.get("data")
        if type(ts) not in (int, float) or not isinstance(ts, (int, float)) or not now_ts - REFUSAL_HISTORY < ts <= now_ts or not isinstance(data, dict): continue
        reason, ref = data.get("reason"), f"{row.get('repo')}#{row.get('ticket') or row.get('pr')}"
        if not isinstance(reason, str) or not REFUSAL_REF.fullmatch(ref): continue
        reason = " ".join(redact(reason).split()).rstrip(".")
        if re.fullmatch(r"needs exactly one stage label, found \d+", reason): reason = "needs exactly one stage label"
        if reason and reason.isprintable(): groups.setdefault(reason, []).append((float(ts), ref))
    alerts: list[dict[str, Any]] = []
    for reason, hits in sorted(groups.items()):
        end = now_ts; episode: list[str] = []; current: set[str] = set(); window_count = 0
        for ts_val, ref in sorted(hits, reverse=True):
            if end - ts_val >= REFUSAL_WINDOW: break
            if now_ts - ts_val < REFUSAL_WINDOW: current.add(ref); window_count += 1
            end = ts_val; episode.append(ref)
        if len(episode) > 20 or len(current) > 3:
            alerts.append({"reason": reason, "count": len(episode), "tickets": sorted(set(episode)), "window_count": window_count, "window_tickets": sorted(current)})
    return alerts
def format_refusal_alerts(alerts: Iterable[Mapping[str, Any]]) -> list[str]:
    return [f"ALARM: refusal spike: {hit['reason']} ({hit['window_count']} in 30 min, {hit['count']} in episode): {', '.join(hit['window_tickets'])}" for hit in alerts]
def format_stale_log_alarm(age: float | None, *, hold_reason: str | None = None, launchctl: tuple[int, str, str] | None = None, job: str = "dev.coordinator.tick") -> str:
    if hold_reason is not None: return f"held: {job} ({hold_reason})"
    if age is not None and age <= 65 * 60: return ""
    loaded = "launchd state unavailable"
    if launchctl is not None:
        match = re.search(r"^\s*(path = .+)$", launchctl[1], re.MULTILINE)
        if launchctl[0] == 0 and match: loaded = match.group(1).strip()
        elif launchctl[0] != 0 and "Could not find service" in launchctl[2]: loaded = "launchd job is unloaded"
    return f"ALARM: tick.log age {'unavailable (missing or unreadable)' if age is None else f'{age / 60:.1f} minutes'}; {loaded}"
def format_drift_alarm(report: Mapping[str, Any], checkout: Any, first_seen: float, now: float) -> str:
    if now - first_seen < 1800: return ""
    names = ", ".join([PurePath(path).name for path in report["differs"][:5]] + list(report.get("config_key_drift", [])[:5]) + list(report.get("unsourced_code", [])[:5]))
    return f"ALARM: installed coordinator differs from {checkout} for {int((now - first_seen) / 60)} minutes: {names}"
def parse_pr_state_response(stdout: Any) -> tuple[str, str] | None:
    if not isinstance(stdout, (str, bytes, bytearray)): return None
    try: body = json.loads(stdout)
    except ValueError: return None
    if not isinstance(body, dict) or body.get("state") not in ("open", "closed"): return None
    sha = body["head"].get("sha") if isinstance(body.get("head"), dict) else None
    return (sha, str(body["state"])) if isinstance(sha, str) and sha else None
def valid_pr_key(repo: Any, pr: Any) -> bool:
    return isinstance(repo, str) and not isinstance(pr, bool) and isinstance(pr, int) and bool(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo)) and not any(part in (".", "..") for part in repo.split("/"))
def classify_pr_state(answer: tuple[str, str] | None, head: Any) -> str:
    if answer is None: return "unknown"
    return "stale" if answer[1] == "closed" or (isinstance(head, str) and head and answer[0].lower() != head.lower()) else "live"
def parse_selftest_output(returncode: int, stdout: str, expected: Collection[str]) -> tuple[str | None, str | None]:
    lines = stdout.splitlines()
    if returncode == 0 and len(lines) == len(expected) and set(lines) == {f"PASS {name}" for name in expected}: return "PASS", None
    failures = [line for line in lines if line.startswith("FAIL ")]
    return ("FAIL", failures[0]) if returncode == 1 and failures else (None, None)
def merge_health_pending(rows: Iterable[Mapping[str, Any]], *, unreadable: bool = False) -> dict[str, bool]:
    if unreadable: return {}
    gate_waiting: dict[tuple[str, ...], bool] = {}; builder_waiting: dict[str, bool] = {}
    for row in rows:
        event = row["event"]
        if event in ("gate_queued", "gate_verdict", "merged", "merged_outside_lane") or (event == "dropped" and row.get("kind") == "gate"):
            gate_waiting[tuple(str(row.get(field)) for field in ("repo", "pr", "head"))] = event == "gate_queued"
        elif row.get("kind") == "build" and event in ("enqueued", "launched", "dropped"):
            builder_waiting[str(row.get("item"))] = event == "enqueued"
    return {"gate_runs": any(gate_waiting.values()), "builder_starts": any(builder_waiting.values())}

VERIFY_FAULT_RE: re.Pattern[str] = re.compile(r"(?im)^[ \t]*fault(?:[ \t]+signature)?[ \t]*:[ \t]*([^\r\n]*)\r?$")

def exit_status(text: str | None) -> int | None:
    if text is None: return None
    match = re.match(r"\s*(-?\d+)", text)
    return int(match.group(1)) if match else None

def signal_status(text: str | None) -> int:
    if text is None: return 0
    numbers = re.findall(r"\d+", text)
    return int(numbers[-1]) if numbers else 0

def parse_launchd_state(returncode: int, stdout: str, stderr: str = "") -> dict[str, Any] | None:
    if returncode: return {"loaded": False} if "Could not find service" in stdout + stderr else None
    def field(pattern: str) -> str | None:
        match = re.search(pattern, stdout, re.MULTILINE)
        return match.group(1) if match else None
    return {
        "loaded": True,
        "runs": int(field(r"^\truns = (\d+)$") or 0),
        "exit_code": exit_status(field(r"^\tlast exit code = (.+)$")),
        "signal": signal_status(field(r"^\tlast terminating signal = (.+)$")),
        "running": field(r"^\tstate = (.+)$") == "running",
        "pid": int(field(r"^\tpid = (\d+)$") or 0),
    }

def parse_etime(text: str) -> int | None:
    stripped, days = text.strip(), 0
    if "-" in stripped:
        head, _, stripped = stripped.partition("-")
        try: days = int(head)
        except ValueError: return None
    try: numbers = [int(part) for part in stripped.split(":")]
    except ValueError: return None
    if len(numbers) == 3: hours, minutes, seconds = numbers
    elif len(numbers) == 2: hours, minutes, seconds = 0, numbers[0], numbers[1]
    else: return None
    return days * 86400 + hours * 3600 + minutes * 60 + seconds

def silence_alarm(name: str, minutes: int | float, age: float | None) -> str | None:
    if age is None or age > minutes:
        return f"{name} silent {'no log' if age is None else f'{age:.0f} min'} (limit {minutes})"
    return None

def watchdog_signal(
    name: str,
    minutes: int | float,
    label: str,
    age: float | None,
    state: Mapping[str, Any] | None,
    *,
    elapsed_reader: Callable[[int], int | None] | None = None,
) -> tuple[str, str | None]:
    if state is None: return "log-age", silence_alarm(name, minutes, age)
    if not state["loaded"]: return "launchd", f"{name} stopped (launchd job {label} is not loaded)"
    if state["running"]:
        elapsed = elapsed_reader(state["pid"]) if state["pid"] and elapsed_reader is not None else None
        if elapsed is None: return "log-age", silence_alarm(name, minutes, age)
        if elapsed > minutes * 60: return "launchd", f"{name} stuck (running {elapsed // 60} min, limit {minutes})"
        return "launchd", None
    if state["signal"]: return "launchd", f"{name} killed (last terminating signal {state['signal']})"
    if state["exit_code"]: return "launchd", f"{name} failing (last exit code {state['exit_code']})"
    if state["exit_code"] is None: return "log-age", silence_alarm(name, minutes, age)
    return "launchd", None

def item_failure_summary(ledger: Mapping[str, Any]) -> Any:
    failures = ledger.get("_item_failures", 0)
    print(f"ITEM SUMMARY failures={failures}")
    return failures

def parse_fault_signature(body: str | None) -> str | None:
    match = VERIFY_FAULT_RE.search(body or "")
    if not match: return None
    sig = match.group(1).strip()
    return (sig[1:-1].strip() if len(sig) >= 2 and sig[0] == sig[-1] == "`" else sig) or None

TZ: ZoneInfo = ZoneInfo("America/Los_Angeles")
REVERT_DAYS: int = 7
def metric(value: Any, why: str = "", **extra: Any) -> dict[str, Any]: return {"value": value, "status": "ok", "why": why, **extra}
def unknown(why: str) -> dict[str, Any]: return {"value": None, "status": "unknown", "why": why}
def day_bounds(day: datetime.date) -> tuple[float, float]: return (datetime.datetime.combine(day, datetime.time.min, TZ).timestamp(), datetime.datetime.combine(day + datetime.timedelta(days=1), datetime.time.min, TZ).timestamp())
def local_hour(ts: float) -> str: return datetime.datetime.fromtimestamp(ts, TZ).strftime("%Y-%m-%d %H")
def ref(repo: Any, number: Any) -> str: return f"{repo}#{number}"
def clean_rows(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []; seen: set[tuple[Any, ...]] = set()
    for row in rows:
        head = row.get("head")
        if isinstance(head, str) and len(head) == 40 and len(set(head)) == 1: continue
        key = (row.get("event"), row.get("repo"), row.get("pr"), head if head else row.get("ts"))
        if key in seen: continue
        seen.add(key); kept.append(row)
    return kept
def data_of(row: Mapping[str, Any]) -> dict[str, Any]: return data if isinstance((data := row.get("data")), dict) else {}
def first_gate_verdicts(rows: Sequence[Mapping[str, Any]], start: float | None = None, end: float | None = None) -> tuple[dict[tuple[Any, Any], float], dict[tuple[Any, Any], Any]]:
    assigned: dict[tuple[Any, Any], float] = {}
    for row in rows:
        ts = row.get("ts", 0)
        if row["event"] == "assigned" and (start is None or (end is not None and start <= ts < end)): assigned.setdefault((row["repo"], row["ticket"]), ts)
    pr_ticket = {(row["repo"], row["pr"]): row["ticket"] for row in rows if row.get("ticket") is not None and row.get("pr") is not None}
    first: dict[tuple[Any, Any], Any] = {}
    for row in rows:
        if row["event"] != "gate_verdict": continue
        ticket = row.get("ticket")
        if ticket is None: ticket = pr_ticket.get((row["repo"], row.get("pr")))
        key = (row["repo"], ticket)
        if key in assigned and row.get("ts", 0) >= assigned[key]: first.setdefault(key, data_of(row).get("verdict"))
    return assigned, first
def first_gate_pass(rows: Sequence[Mapping[str, Any]], start: float | None = None, end: float | None = None) -> float | None:
    assigned, first = first_gate_verdicts(rows, start, end)
    return None if not assigned else sum(1 for key in assigned if first.get(key) == "PASS") / len(assigned)
def span(start: float, end: float) -> str: return "..".join(datetime.datetime.fromtimestamp(ts, TZ).isoformat() for ts in (start, end))
def iso_ts(text: str) -> float: return datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
def reverted_merges(merged: Mapping[str, Sequence[Mapping[str, Any]]], reverts: Mapping[str, Sequence[Mapping[str, Any]]]) -> list[str]:
    found: list[str] = []
    for repo, prs in merged.items():
        for pr in prs:
            quoted = f'Revert "{pr["title"]}"'
            for revert in reverts.get(repo, []):
                names_it = re.search(rf"Reverts\s+\S*#{pr['number']}\b", revert.get("body") or "")
                within = 0 <= iso_ts(revert["closedAt"]) - iso_ts(pr["closedAt"]) <= REVERT_DAYS * 86400
                if (revert["title"] == quoted or names_it) and within: found.append(ref(repo, pr["number"])); break
    return found
def escaped_merges(merged: Mapping[str, Sequence[Mapping[str, Any]]], reverts: Mapping[str, Sequence[Mapping[str, Any]]], fixes: Mapping[str, Sequence[Mapping[str, Any]]], reopened: Mapping[str, Sequence[Mapping[str, Any]]], closed_tickets: Mapping[str, Sequence[Mapping[str, Any]]] | None = None) -> dict[str, str]:
    found: dict[str, str] = {}
    for repo, prs in merged.items():
        for pr in prs:
            tickets = {int(n) for n in re.findall(r"(?:Refs|Fixes|Closes)\s+\S*#(\d+)", pr.get("body") or "")}
            closed = iso_ts(pr["closedAt"]); best_t: tuple[float, int, str] | None = None
            for revert in reverts.get(repo, []):
                names_it = re.search(rf"Reverts\s+\S*#{pr['number']}\b", revert.get("body") or "")
                at = iso_ts(revert["closedAt"])
                if (revert["title"] == f'Revert "{pr["title"]}"' or names_it) and 0 <= at - closed <= REVERT_DAYS * 86400 and (best_t is None or (at, 0) < best_t[:2]): best_t = (at, 0, "revert")
            ticket_closed = {row["number"]: iso_ts(row["closedAt"]) for row in (closed_tickets or {}).get(repo, [])}
            for fix in fixes.get(repo, []):
                if fix["number"] == pr["number"]: continue
                named = {int(n) for n in re.findall(r"(?:Fixes|Follow-up to|Follow up to)\s+\S*#(\d+)", fix.get("body") or "")}
                at = iso_ts(fix["closedAt"])
                after_close = any(ticket_closed.get(n, at + 1) <= iso_ts(fix["createdAt"]) for n in named & tickets)
                if (pr["number"] in named or after_close) and 0 <= at - closed <= REVERT_DAYS * 86400 and (best_t is None or (at, 1) < best_t[:2]): best_t = (at, 1, "fix")
            for row in reopened.get(repo, []):
                at = iso_ts(row["at"])
                if row["number"] in tickets and 0 <= at - closed <= REVERT_DAYS * 86400 and (best_t is None or (at, 2) < best_t[:2]): best_t = (at, 2, "reopen")
            if best_t: found[ref(repo, pr["number"])] = best_t[2]
    return found
def percentile(sorted_values: Sequence[float], fraction: float) -> float: return sorted_values[max(0, math.ceil(fraction * len(sorted_values)) - 1)]
def spread(values: Iterable[float], digits: int) -> dict[str, float | None]:
    ordered = sorted(values)
    if not ordered: return {"total": None, "median": None, "p90": None}
    return {"total": round(sum(ordered), digits), "median": round(statistics.median(ordered), digits), "p90": round(percentile(ordered, 0.9), digits)}
def slot_peak(rows: Iterable[Mapping[str, Any]]) -> tuple[int | None, list[str]]:
    peak: int | None = None; lines: list[str] = []
    for row in rows:
        data = data_of(row)
        occupied = data["occupied"] if "occupied" in data else (data["live"] or 0) + (data["reserved"] or 0)
        if peak is None or occupied > peak: peak, lines = occupied, []
        if occupied == peak and "line" in data and len(lines) < 5: lines.append(f"dispatch.log:{data['line']} ({data['reading']})")
    return peak, lines
def minutes_over_cap(history: Iterable[Mapping[str, Any]], start: float, end: float) -> float:
    held: Mapping[str, Any] | None = None; since, total = start, 0.0
    for row in history:
        ts = min(max(row["ts"], start), end)
        if held and held["data"].get("over_cap"): total += ts - since
        held, since = row, ts
    if held and held["data"].get("over_cap"): total += end - since
    return round(total / 60, 1)
def alarms_open(events: Iterable[Mapping[str, Any]], end: float) -> list[Any]:
    state: dict[Any, bool] = {}
    for row in events:
        if row["ts"] >= end: break
        if row["event"] in ("alarm_raised", "alarm_withdrawn"): state[data_of(row).get("alarm")] = row["event"] == "alarm_raised"
    return sorted(alarm for alarm, raised in state.items() if raised)
def pick(covered: bool, live_day: Iterable[dict[str, Any]], backfill_day: Iterable[dict[str, Any]], name: str) -> tuple[list[dict[str, Any]], str]:
    return ([row for row in live_day if row["event"] == name], "journal") if covered else ([row for row in backfill_day if row["event"] == name], "backfill")
def coverage_state(first: float | None, start: float, end: float, matched: int | None, total: int | None) -> str:
    if first is None or first >= end: return "none"
    if total is None or total == 0: return "full" if first <= start else "partial"
    if matched is None: raise TypeError("matched must not be None when total > 0")
    return "full" if matched / total >= 0.95 else "partial"
def iso_time(ts: float) -> str: return datetime.datetime.fromtimestamp(ts, TZ).isoformat(timespec="minutes")
def show(value: Any) -> str: return json.dumps(value, separators=(",", ":")) if isinstance(value, (dict, list)) else str(value)
def summary(report: Mapping[str, Any]) -> str:
    lines = [f"Factory scorecard {report['date']} ({report['timezone']}), journal coverage {report['coverage']['state']}, {report['github_calls']} GitHub calls"]
    for section in ("headline", "guardrails", "cost", "flow", "machine", "board"):
        lines.append(f"[{section}]")
        for name, item in report[section].items():
            base = report["baseline"].get(f"{section}.{name}")
            tail = f"  (baseline median {base['median']} over {base['days']} days)" if base else ""
            lines.append(f"  {name}: unknown ({item['why']})" if item["status"] == "unknown" else f"  {name}: {show(item['value'])}{tail}")
    rec = report["reconcile"]; lines.append("[reconcile]")
    if rec["status"] == "unknown": lines.append(f"  unknown ({rec['why']})")
    else:
        value = rec["value"]; ratio = value["ratio"]
        lines.append(f"  GitHub merges {value['github_merges']}, matched to a journal merge {value['matched']} (ratio {ratio if ratio is not None else 'n/a'})")
        lines.append(f"  on GitHub, not in journal: {len(value['on_github_not_in_journal'])}")
        lines.append(f"  in journal, not on GitHub: {len(value['in_journal_not_on_github'])}")
    lines.append(f"unknown metrics ({len(report['unknown_metrics'])}): " + ", ".join(report["unknown_metrics"]))
    return "\n".join(lines)
INTERIM_P: float = 0.005; FINAL_P: float = 0.048; SLOWER_LIMIT: float = 1.15; BOOTSTRAP_DRAWS: int = 4000
NAME_FIELD: dict[str, str] = {"builder": "experiment", "gate": "gate_experiment"}; DEFAULT_TARGET: int = 260; SETTLE_DAYS: int = 7
def experiment_side(rows: Sequence[Mapping[str, Any]], name: str) -> str:
    for side, field in NAME_FIELD.items():
        if any(row["event"] == "assigned" and data_of(row).get(field) == name for row in rows): return side
    return "builder"
def arm_outcomes(rows: Sequence[Mapping[str, Any]], name: str, side: str, *, verdicts_fn: Callable[..., tuple[dict[tuple[Any, Any], float], dict[tuple[Any, Any], Any]]] | None = None) -> list[tuple[float, str, str, bool, float | None, tuple[Any, Any]]]:
    assigned, first = (verdicts_fn or first_gate_verdicts)(rows)
    arms: dict[tuple[Any, Any], tuple[str, str]] = {}
    for row in rows:
        key = (row.get("repo"), row.get("ticket"))
        if row["event"] != "assigned" or key not in assigned or assigned[key] != row["ts"] or data_of(row).get(NAME_FIELD[side]) != name: continue
        arm = data_of(row).get("gate_arm") if side == "gate" else row.get("arm") or data_of(row).get("arm")
        if arm in ("control", "treatment"): arms[key] = (arm, data_of(row).get("cluster") or ref(*key))
    pr_ticket = {(row["repo"], row["pr"]): row["ticket"] for row in rows if row.get("ticket") is not None and row.get("pr") is not None}
    merged: dict[tuple[Any, Any], float] = {}
    for row in rows:
        if row["event"] == "merged": merged.setdefault((row["repo"], pr_ticket.get((row["repo"], row.get("pr")))), row["ts"])
    return [(assigned[key], arms[key][0], arms[key][1], first.get(key) == "PASS", merged[key] - assigned[key] if key in merged else None, key)
            for key in sorted(arms, key=lambda key: (assigned[key], str(key)))]
def cohort(tickets: Sequence[tuple[Any, ...]], size: int) -> dict[str, dict[Any, list[tuple[Any, Any]]]]:
    out: dict[str, dict[Any, list[tuple[Any, Any]]]] = {"control": {}, "treatment": {}}
    for _, arm, cluster, won, wait, _ in tickets[:size]: out[arm].setdefault(cluster, []).append((won, wait))
    return out
def pass_rate(clusters: Iterable[Sequence[tuple[bool, Any]]]) -> float: tickets = [won for items in clusters for won, _ in items]; return sum(tickets) / len(tickets)
def bootstrap_p(control: Sequence[Sequence[tuple[bool, Any]]], treatment: Sequence[Sequence[tuple[bool, Any]]], seed: int = 7) -> float:
    rng = random.Random(seed); below = above = 0
    for _ in range(BOOTSTRAP_DRAWS):
        draw = pass_rate(rng.choices(treatment, k=len(treatment))) - pass_rate(rng.choices(control, k=len(control)))
        below += draw <= 0; above += draw >= 0
    return min(1.0, 2 * (min(below, above) + 1) / (BOOTSTRAP_DRAWS + 1))
def decide(p: float, gap: float, merge_ok: bool | None, final: bool) -> str:
    stop = gap != 0 and p < (FINAL_P if final else INTERIM_P)
    if stop and gap < 0: return "control wins"
    if stop and merge_ok: return "treatment wins"
    return "no difference" if final else "continue"
def median_wait(clusters: Iterable[Sequence[tuple[Any, float | None]]]) -> float | None: waits = [w for items in clusters for _, w in items if w is not None]; return statistics.median(waits) if waits else None
def dominates(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool: better = ((left["quality"], right["quality"]), (right["cost"], left["cost"]), (right["latency"], left["latency"])); return False if any(v is None for p in better for v in p) else (all(a >= b for a, b in better) and any(a > b for a, b in better))
def format_pareto_report(axes: Mapping[str, Mapping[str, Any]], *, dominates_fn: Callable[[Mapping[str, Any], Mapping[str, Any]], bool] | None = None) -> list[str]:
    dom = dominates_fn or dominates; lines = ["cost is median tokens per ticket (recorded dollars are 0 on flat plans); latency is median hours from assignment to merge"]
    for arm, axis in axes.items():
        dominated_by = [other for other in axes if other != arm and dom(axes[other], axis)]
        unk = [name for name in ("cost", "latency") if axis[name] is None]
        state = f"dominated by {dominated_by[0]}" if dominated_by else (f"on the front, not comparable ({', '.join(unk)} unknown)" if unk else "on the front")
        cost = "unknown" if axis["cost"] is None else f"{axis['cost']:.0f} tokens"; latency = "unknown" if axis["latency"] is None else f"{axis['latency'] / 3600:.1f} h"
        lines.append(f"{arm}: {axis['tickets']} tickets, quality {axis['quality']:.1%}, cost {cost}, latency {latency}: {state}")
    return lines
def evaluate_look(live: Sequence[Mapping[str, Any]], tickets: Sequence[tuple[Any, ...]], experiment: str, side: str, name: str, size: int, now: float, cutoff: float | None = None, *, arm_outcomes_fn: Callable[..., list[tuple[Any, ...]]] | None = None, cohort_fn: Callable[..., dict[str, dict[Any, list[tuple[Any, Any]]]]] | None = None, pass_rate_fn: Callable[..., float] | None = None, bootstrap_p_fn: Callable[..., float] | None = None, median_wait_fn: Callable[..., float | None] | None = None, decide_fn: Callable[..., str] | None = None) -> tuple[list[str], str]:
    cutoff_ts: float = cutoff if cutoff else float(tickets[size - 1][0]) + SETTLE_DAYS * 86400
    lines = [f"{name} cohort is the first {size} tickets, read at {iso_time(cutoff_ts)}"]
    if now < cutoff_ts: return lines, f"continue ({name} cohort settles at {iso_time(cutoff_ts)})"
    arms = (cohort_fn or cohort)((arm_outcomes_fn or arm_outcomes)([row for row in live if row["ts"] <= cutoff_ts], experiment, side), size)
    if not arms["control"] or not arms["treatment"]: return lines, "continue"
    control, treatment = list(arms["control"].values()), list(arms["treatment"].values())
    pr_fn = pass_rate_fn or pass_rate; mw_fn = median_wait_fn or median_wait
    gap, p = pr_fn(treatment) - pr_fn(control), (bootstrap_p_fn or bootstrap_p)(control, treatment)
    slow, fast = mw_fn(treatment), mw_fn(control)
    merge_ok = None if slow is None or fast is None else slow <= fast * SLOWER_LIMIT
    for arm, group in (("control", control), ("treatment", treatment)):
        lines.append(f"{arm}: {sum(len(items) for items in group)} tickets in {len(group)} clusters, first-gate PASS {pr_fn(group):.1%}")
    lines.append(f"gap {gap * 100:+.1f} points, cluster-bootstrap p {p:.4f} ({BOOTSTRAP_DRAWS} draws, seed 7)")
    lines.append("time to merge: not enough merges" if merge_ok is None else f"time to merge median: control {fast}, treatment {slow}, " + ("non-inferior" if merge_ok else f"more than {SLOWER_LIMIT - 1:.0%} slower"))
    return lines, (decide_fn or decide)(p, gap, merge_ok, name == "final")
def _num(v: Any) -> float | None: return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None
def _eligible_build_ids(entries: Sequence[Mapping[str, Any]], ctype: str) -> list[Any]:
    ok = [e for e in entries if "only" not in e or ctype in e["only"]]
    return [e["id"] for e in ok if ctype in e.get("leads", ())] + [e["id"] for e in ok if ctype not in e.get("leads", ())]
def _mean_or_none(vals: Sequence[float | None]) -> float | None: clean = [v for v in vals if v is not None]; return statistics.mean(clean) if vals and len(clean) == len(vals) else None
def quota_report(runs: Iterable[Mapping[str, Any]], models_cfg: Mapping[str, Any], noise: float = 0.10, min_wins: int = 2) -> dict[str, Any]:
    if min_wins < 2: raise ValueError("min_wins must be >= 2")
    entries: Sequence[Mapping[str, Any]] = models_cfg.get("build") or []
    by_type: dict[str, dict[str, list[dict[str, float | None]]]] = collections.defaultdict(lambda: collections.defaultdict(list))
    wins: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    distinct = list({json.dumps({**r, "results": sorted((r.get("results") or []), key=lambda x: json.dumps(x, sort_keys=True))}, sort_keys=True): r for r in runs}.values())
    for run in distinct:
        per: dict[str, dict[str, dict[str, float | None]]] = collections.defaultdict(dict)
        for item in run.get("results") or []:
            ctype, mid = item.get("card_type") or "standard", item.get("model")
            if not mid: continue
            pr, cost, q = _num(item.get("pass_rate")), _num(item.get("cost_per_correct")), _num(item.get("quota_used"))
            rec: dict[str, float | None] = {"pass_rate": pr, "cost_per_correct": cost, "quota_used": q, "pass_rate_per_quota": (pr / q) if (pr is not None and q and q > 0) else None}
            by_type[ctype][mid].append(rec); per[ctype][mid] = rec
        for ctype, m_map in per.items():
            ordered = _eligible_build_ids(entries, ctype); leader = ordered[0] if ordered else None
            lr = m_map.get(leader) or {} if leader is not None else {}
            l_prq, l_pr = lr.get("pass_rate_per_quota"), lr.get("pass_rate")
            if l_prq is None or l_pr is None: continue
            for mid, r in m_map.items():
                r_prq, r_pr = r["pass_rate_per_quota"], r["pass_rate"]
                if mid != leader and mid in ordered and r_prq is not None and r_pr is not None and r_prq > l_prq * (1.0 + noise) and r_pr >= l_pr - noise: wins[ctype][mid] += 1
    rows: list[dict[str, Any]] = []; proposals: list[dict[str, Any]] = []
    for ctype in sorted(by_type):
        ordered = _eligible_build_ids(entries, ctype); leader = ordered[0] if ordered else None
        means = {m: (_mean_or_none([r["pass_rate_per_quota"] for r in rs]) or -1.0) for m, rs in by_type[ctype].items()}
        best: tuple[str | None, int] = max(wins[ctype].items(), key=lambda kv: (kv[1], means.get(kv[0], -1.0), kv[0]), default=(None, 0))
        if best[0] and best[1] >= min_wins: proposals.append({"card_type": ctype, "current_leader": leader, "proposed_leader": best[0], "clear_wins": best[1], "runs": len(distinct)})
        for mid in sorted(by_type[ctype]):
            rs, w = by_type[ctype][mid], wins[ctype][mid]
            st = "PROPOSE_REORDER" if best[0] == mid and w >= min_wins else ("LEADER" if mid == leader else "1_WIN_HOLD" if w == 1 else "HOLD")
            rows.append({"card_type": ctype, "model": mid, "runs": len(rs), "clear_wins": w, "status": st, **{k: _mean_or_none([r[k] for r in rs]) for k in ("pass_rate", "cost_per_correct", "pass_rate_per_quota")}})
    return {"rows": rows, "proposals": proposals, "noise": noise, "min_wins": min_wins, "distinct_runs": len(distinct)}
def propose_models_reorder(models_cfg: Mapping[str, Any], proposals: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    prop: dict[str, Any] = json.loads(json.dumps(models_cfg))
    for p in proposals:
        for e in prop.get("build", []):
            leads = [t for t in e.get("leads", []) if t != p["card_type"]] + ([p["card_type"]] if e["id"] == p["proposed_leader"] else [])
            if leads: e["leads"] = leads
            else: e.pop("leads", None)
    prop.update({"_proposed_for_shyam_review": True, "_proposals": list(proposals)})
    return prop
def format_quota_report(res: Mapping[str, Any]) -> str:
    def fmt(v: Any, pat: str) -> str: return "UNVERIFIED" if v is None else pat.format(v)
    lines = [f"{'card_type':<12}{'model':<16}{'runs':>5}{'pass_rate':>12}{'$/correct':>13}{'pass/quota':>13}  status"]
    for r in res["rows"]:
        lines.append(f"{r['card_type']:<12}{r['model']:<16}{r['runs']:>5}{fmt(r['pass_rate'], '{:.1%}'):>12}{fmt(r['cost_per_correct'], '${:.4f}'):>13}{fmt(r['pass_rate_per_quota'], '{:.4f}'):>13}  {r['status']} (wins={r['clear_wins']})")
    lines.append(f"decision: HOLD_ORDER (no challenger beat leader on >= {res['min_wins']} runs)" if not res["proposals"] else
                 "\n".join(f"decision: PROPOSE_REORDER {p['card_type']}: {p['current_leader']} -> {p['proposed_leader']} ({p['clear_wins']}/{p['runs']} clear wins)" for p in res["proposals"]))
    return "\n".join(lines)
REPORT_SECTIONS: tuple[str, ...] = ("headline", "guardrails", "cost", "flow", "machine", "board")
def ticket_receipt_threads(accepted: Sequence[tuple[Any, Any]], receipts: Mapping[str, Any], journal_rows: Iterable[Mapping[str, Any]]) -> dict[tuple[Any, Any], set[Any]]:
    prs: dict[tuple[Any, Any], set[Any]] = collections.defaultdict(set)
    for row in journal_rows:
        if row.get("ticket") is not None and row.get("pr") is not None:
            prs[(row.get("repo"), row["ticket"])].add(row["pr"])
    wanted, threads = set(accepted), collections.defaultdict(set)
    for key, thread in receipts.items():
        if match := re.match(r"^ticket:([^#]+)#(\d+):a\d+$", key):
            ticket = (match.group(1), int(match.group(2)))
            if ticket in wanted:
                threads[ticket].add(thread)
        elif match := re.match(r"^(?:gate|fix):([^#]+)#(\d+):[0-9a-f]+$", key):
            repo, pr = match.group(1), int(match.group(2))
            for ticket in wanted:
                if ticket[0] == repo and pr in prs.get(ticket, ()):
                    threads[ticket].add(thread)
    return dict(threads)
def summarize_ticket_costs(accepted: Sequence[tuple[Any, Any]], threads: Mapping[tuple[Any, Any], Collection[Any]], usage: Mapping[Any, Mapping[str, Any]]) -> dict[str, Any]:
    per_tokens, per_billed, unpriced, no_usage = [], [], 0, 0
    for ticket in accepted:
        found = threads.get(ticket, ())
        have = [usage[thread] for thread in found if thread in usage]
        unpriced += sum(1 for thread in found if thread not in usage or usage[thread]["billed"] <= 0)
        tokens, billed = sum(item["tokens"] for item in have), sum(item["billed"] for item in have)
        if tokens > 0:
            per_tokens.append(tokens)
        else:
            no_usage += 1
        if billed > 0:
            per_billed.append(billed)
    return {"tickets": len(accepted), "no_usage_tickets": no_usage, "tokens": spread(per_tokens, 0), "dollars": {**spread(per_billed, 2), "tickets": len(per_billed)}, "unpriced_threads": unpriced}
def baseline_medians(reports: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    values: dict[str, list[float]] = collections.defaultdict(list)
    for prior in reports:
        for section in REPORT_SECTIONS:
            for name, item in prior.get(section, {}).items():
                if item["status"] == "ok" and isinstance(item["value"], (int, float)):
                    values[f"{section}.{name}"].append(item["value"])
    return {key: {"median": statistics.median(found), "days": len(found)} for key, found in values.items()}
def build_report(
    day: datetime.date, live: Sequence[dict[str, Any]], backfill: Sequence[dict[str, Any]], bad_lines: int, github: Mapping[str, Any], window_closed: bool, repos: Collection[Any], *,
    now: float | None = None, now_fn: Callable[[], float] | None = None, per_ticket: dict[str, Any] | None = None, cost_fn: Callable[[list[tuple[Any, Any]]], dict[str, Any]] | None = None, reverted_merges_fn: Callable[..., list[str]] | None = None, escaped_merges_fn: Callable[..., dict[str, str]] | None = None, slot_peak_fn: Callable[..., tuple[int | None, list[str]]] | None = None, minutes_over_cap_fn: Callable[..., float] | None = None, alarms_open_fn: Callable[..., list[Any]] | None = None, first_gate_pass_fn: Callable[..., float | None] | None = None,
) -> dict[str, Any]:
    start, end = day_bounds(day)
    live_day, backfill_day = [r for r in live if start <= r["ts"] < end], [r for r in backfill if start <= r["ts"] < end]
    hours, first = len({local_hour(r["ts"]) for r in live_day}), min((r["ts"] for r in live), default=None)
    gh_ok, gh_why = "error" not in github, ("" if "error" not in github else github["error"])
    merged = github["merged"] if gh_ok else {}
    merged_refs = {ref(repo, pr["number"]) for repo, prs in merged.items() for pr in prs}
    lane_merged, outside = {ref(r["repo"], r["pr"]) for r in live if r["event"] == "merged"}, {ref(r["repo"], r["pr"]) for r in live if r["event"] == "merged_outside_lane"}
    matched_refs = (merged_refs & lane_merged) | (merged_refs & outside)
    state = coverage_state(first, start, end, len(matched_refs) if gh_ok else None, len(merged_refs) if gh_ok else None)
    covered, seen = state == "full", f"journal ran the whole day ({hours} of 24 hours had events)"
    no_journal = ("no journal" if first is None else (f"journal started {datetime.datetime.fromtimestamp(first, TZ).strftime('%H:%M')} into the day" if state == "partial" else f"no journal on {day} (it starts {datetime.datetime.fromtimestamp(first, TZ).date()})"))
    def counted(name: str) -> dict[str, Any]:
        return unknown(no_journal) if not covered else metric(sum(1 for row in live_day if row["event"] == name), seen)
    def with_backfill(name: str) -> dict[str, Any]:
        rows, source = pick(covered, live_day, backfill_day, name)
        return unknown(no_journal + " and no backfill") if source == "backfill" and not backfill_day else metric(len(rows), seen if source == "journal" else "from dispatch.log backfill")
    closes = {(r["repo"], r["ticket"]): r["ts"] for r in live_day if r["event"] == "ticket_closed"}
    restarted = {(r["repo"], r["ticket"]): r["ts"] for r in live if r["event"] == "ticket_started"}
    accepted = sorted(key for key, ts in closes.items() if not restarted.get(key, 0) > ts)
    first_start: dict[tuple[Any, Any], float] = {}
    for row in live:
        if row["event"] == "ticket_started":
            first_start.setdefault((row["repo"], row["ticket"]), row["ts"])
    lead = sorted((closes[key] - first_start[key]) / 60 for key in accepted if key in first_start)
    if not covered:
        headline = lead_metric = unknown(no_journal)
    else:
        headline = metric(len(accepted), seen + "; a ticket started again after its close is not counted", items=[ref(*key) for key in accepted])
        lead_metric = metric({"p50_minutes": round(percentile(lead, 0.5), 1), "p90_minutes": round(percentile(lead, 0.9), 1), "tickets": len(lead)}, f"{len(accepted) - len(lead)} accepted tickets had no ticket_started event") if lead else unknown("no accepted ticket with a ticket_started event")
    closed_refs = {ref(repo, issue["number"]) for repo, issues in (github["closed"] if gh_ok else {}).items() for issue in issues}
    if not window_closed or not gh_ok:
        change_failure = unknown("window open" if not window_closed else gh_why)
    else:
        reverted = (reverted_merges_fn or reverted_merges)(merged, github.get("reverts") or {})
        escaped = (escaped_merges_fn or escaped_merges)(merged, github.get("reverts") or {}, github.get("fixes") or {}, github.get("reopened") or {}, github.get("tickets") or {})
        change_failure = metric({"reverted": reverted, "merges": len(merged_refs), "escaped": len(escaped), "kinds": escaped}, f"a merged PR with a revert, a fix PR or a reopened ticket within {REVERT_DAYS} days")
    closed_in_journal = {ref(r["repo"], r["ticket"]) for r in live if r["event"] in ("ticket_closed", "ticket_abandoned")}
    if not covered or not gh_ok:
        touches = unknown(no_journal if not covered else gh_why)
    else:
        merge_touches, close_touches = sorted(merged_refs - lane_merged), sorted(closed_refs - closed_in_journal)
        touches = metric(len(merge_touches) + len(close_touches), "outside the lane (hand or reviewer): every agent uses the same GitHub login", merges=merge_touches, closes=close_touches)
    launches, _ = pick(covered, live_day, backfill_day, "launched")
    gate_launches = [r for r in live_day if r["event"] == "launched" and r["kind"] == "gate"]
    heads, merges_in_day = collections.Counter((r["repo"], r["pr"], r["head"]) for r in gate_launches), {ref(r["repo"], r["pr"]) for r in live_day if r["event"] == "merged"}
    if not covered:
        per_accepted = per_merge = gate_heads = duplicates = fix_rounds = capped = verdicts = unknown(no_journal)
    else:
        per_accepted = metric(round(len(launches) / len(accepted), 2), f"{len(launches)} launches, {len(accepted)} accepted tickets") if accepted else unknown("no accepted ticket")
        per_merge = metric(round(len(gate_launches) / len(merges_in_day), 2), f"{len(gate_launches)} gate launches, {len(merges_in_day)} lane merges") if merges_in_day else unknown("no lane merge")
        gate_heads, duplicates = metric(len(heads), seen), metric(sum(1 for count in heads.values() if count > 1), "gate heads with more than one gate launch; a new head after a fix is not one")
        fix_rounds, capped = metric(sum(1 for r in live_day if r["event"] == "fix_sent"), seen), metric(len({(r["repo"], r["pr"]) for r in live_day if r["event"] == "round_cap"}), seen)
        mix = collections.Counter(data_of(r).get("verdict") for r in live_day if r["event"] == "gate_verdict")
        verdicts = metric({name: mix.get(name, 0) for name in ("PASS", "FAIL", "SPLIT")}, "one verdict per gate thread and head; none and absent are not journaled")
    peak_fn, cap_fn = slot_peak_fn or slot_peak, minutes_over_cap_fn or minutes_over_cap
    if covered:
        history = [r for r in live if r["event"] == "slots" and r["ts"] < end]
        slot_rows = [r for r in history if r["ts"] < start][-1:] + [r for r in history if r["ts"] >= start]
        if not slot_rows:
            peak = over = unknown("no slots event in the journal yet")
        else:
            top, lines = peak_fn(slot_rows)
            cap_end = min(end, now if now is not None else (now_fn() if now_fn is not None else end))
            peak, over = metric(top, "from slots events, seeded with the state carried into the day", lines=lines, cap=max(data_of(r)["cap"] for r in slot_rows)), metric(cap_fn(slot_rows, start, cap_end), "from the slots state held between changes, seeded with the state carried into the day")
    else:
        slot_rows = [r for r in backfill_day if r["event"] == "slots"]
        if not slot_rows:
            peak = over = unknown(no_journal + " and no backfill")
        else:
            top, lines = peak_fn(slot_rows)
            above = sum(1 for r in slot_rows if data_of(r)["occupied"] > data_of(r)["cap"])
            peak, over = metric(top, "from drain `at cap n/m` lines and the `(was n/m)` on starts, not the refill's count", lines=lines, cap=max(data_of(r)["cap"] for r in slot_rows)), unknown(f"backfill readings are samples, not changes ({above} readings above the cap)")
    raised, withdrawn, still_open = (unknown(no_journal),) * 3 if not covered else (metric(sum(1 for r in live_day if r["event"] == "alarm_raised"), seen), metric(sum(1 for r in live_day if r["event"] == "alarm_withdrawn"), seen), metric((alarms_open_fn or alarms_open)(live, end), "alarms whose last journal event is a raise"))
    journal_merged_day = {ref(r["repo"], r["pr"]) for r in live_day if r["event"] in ("merged", "merged_outside_lane")}
    reconcile = unknown(gh_why) if not gh_ok else metric({"github_merges": len(merged_refs), "matched": len(matched_refs), "ratio": round(len(matched_refs) / len(merged_refs), 3) if merged_refs else None, "on_github_not_in_journal": sorted(merged_refs - lane_merged - outside), "in_journal_not_on_github": sorted(journal_merged_day - merged_refs)}, "every PR merged that day on GitHub across the configured repos, by repo and number")
    if per_ticket is None:
        per_ticket = unknown("cost sources unavailable") if cost_fn is None else metric(cost_fn(accepted), "tokens are input+output+cache; dollars are recorded cost, 0 on flat plans; unpriced_threads have zero or absent recorded cost or no pi session")
    fgp_val = (first_gate_pass_fn or first_gate_pass)(live, start, end) if covered and any(r["event"] == "assigned" for r in live_day) else None
    fgp = metric(round(fgp_val, 3), "tickets assigned that day whose first gate verdict is PASS, over all assigned tickets (blocked and abandoned included); a ticket counts once a closing row links its PR") if fgp_val is not None else unknown(no_journal if not covered else "no assigned event")
    report: dict[str, Any] = {
        "date": str(day), "timezone": "America/Los_Angeles", "repos": len(repos), "headline": {"accepted_tickets": headline}, "guardrails": {"change_failure": change_failure, "lead_time": lead_metric, "audit_disagreement": unknown("no audit yet")}, "cost": {"human_touches": touches, "per_ticket": per_ticket},
        "flow": {"merges_github": metric(len(merged_refs), "PRs merged that day on GitHub") if gh_ok else unknown(gh_why), "merges_journal": counted("merged"), "launches": with_backfill("launched"), "launches_per_accepted": per_accepted, "gate_launches_per_merge": per_merge, "gate_heads": gate_heads, "duplicate_gate_heads": duplicates, "fix_rounds": fix_rounds, "prs_at_round_cap": capped, "launch_failures": with_backfill("launch_failed"), "dropped": with_backfill("dropped"), "verdict_mix": verdicts, "assigned": counted("assigned"), "first_gate_pass": fgp},
        "machine": {"peak_concurrent_threads": peak, "minutes_over_cap": over}, "board": {"alarms_raised": raised, "alarms_withdrawn": withdrawn, "alarms_open_at_end": still_open}, "reconcile": reconcile, "coverage": {"state": state, "journal_first_event": datetime.datetime.fromtimestamp(first, TZ).isoformat() if first else None, "hours_with_journal_events": hours, "of": 24, "unreadable_lines": bad_lines}, "github_calls": github.get("calls", 0),
    }
    report["unknown_metrics"] = sorted(f"{s}.{n}" for s in REPORT_SECTIONS for n, item in report[s].items() if item["status"] == "unknown") + (["reconcile"] if reconcile["status"] == "unknown" else [])
    return report
VERSION: int = 1; DAY: int = 86400; SLOW: int = 600; TICK: int = 30 * 60
LEVER_NAMES: dict[str, str] = {"review_queue": "Fast-track review", "coupled_cell": "Review function-level locking for", "dependency": "Fast-track blocking ticket", "file_claim": "Split the whole-file claim on", "function_claim": "Review function claims on", "load": "Review overflow capacity for", "stacking": "Review stacking on", "hold": "Review Shyam's hold on", "review_slots": "Review available review slots for"}
def _dated(rows: Iterable[Any]) -> list[dict[str, Any]]:
    return sorted((row for row in rows if isinstance(row, dict) and isinstance(row.get("ts"), (int, float)) and -math.inf < row["ts"] < math.inf and isinstance(row.get("row_id"), str)), key=lambda row: (row["ts"], row["row_id"]))
def _signals(row: Mapping[str, Any], queued: dict[tuple[Any, Any, Any], Mapping[str, Any]]) -> Iterator[tuple[str, str, str, tuple[str, ...]]]:
    event, data = row.get("event"), row.get("data")
    if not isinstance(data, dict): return
    if event == "gate_finding":
        fingerprint, reason = data.get("fingerprint"), data.get("reason")
        if isinstance(fingerprint, str) and fingerprint: yield "repeat_findings", hashlib.sha256(fingerprint.encode()).hexdigest(), "Fix the recurring finding", ()
        if isinstance(reason, str) and reason in ("logic", "size", "scope", "check", "proof", "conflict"): yield "bug_classes", reason, f"Fix {reason} failures", ()
    elif event == "attempt_ended":
        status, started = data.get("status"), data.get("started")
        if isinstance(status, str) and status in ("failed", "cut", "superseded"): yield "wasted_builds", status, "Prevent wasted builds", ()
        if isinstance(started, (int, float)) and row["ts"] - started >= SLOW: yield "slow_steps", "build", "Shorten slow builds", ()
    elif event == "start_deferred" and isinstance(data.get("overlaps"), list):
        for overlap in data["overlaps"]:
            if not isinstance(overlap, dict) or type(overlap.get("ref")) is not int: continue
            blocker, path = str(overlap["ref"]), overlap.get("path")
            yield "slow_steps", f"blocked:{blocker}", f"Land #{blocker} first", ()
            if path == "coordinator/bin/runner.py": yield "slow_steps", "runner", "Split runner.py", ()
            elif isinstance(path, str) and path.startswith("coupled cell "): yield "slow_steps", "function_locks", "Review function locks for coupled-cell deferrals", ()
    elif event == "stack_base_unreadable": yield "slow_steps", "stacking", "Restore stacking on readable bases", ()
    elif event == "merged" and isinstance(data.get("files"), list):
        for left, right in itertools.combinations(sorted({p for p in data["files"] if isinstance(p, str) and p}), 2):
            yield "co_change_coupling", hashlib.sha256(repr((left, right)).encode()).hexdigest(), f"Review the co-change of {left} and {right}", ()
    elif event in ("gate_queued", "launched") and row.get("kind") == "gate" and row.get("head") and row.get("pr"):
        key = (row.get("repo"), row["pr"], row["head"])
        if event == "gate_queued": queued[key] = row
        elif (start := queued.pop(key, None)) and row["ts"] - start["ts"] >= 300: yield "slow_steps", "review_slots", "Reduce the wait for review slots", (str(start["row_id"]),)
def _groups(rows: Iterable[Mapping[str, Any]], *, signals_fn: Callable[[Mapping[str, Any], dict[tuple[Any, Any, Any], Mapping[str, Any]]], Iterator[tuple[str, str, str, tuple[str, ...]]]] | None = None) -> dict[tuple[Any, str, str], dict[str, tuple[Mapping[str, Any], str, tuple[str, ...]]]]:
    sig = signals_fn or _signals; queued: dict[tuple[Any, Any, Any], Mapping[str, Any]] = {}
    groups: dict[tuple[Any, str, str], dict[str, tuple[Mapping[str, Any], str, tuple[str, ...]]]] = collections.defaultdict(dict)
    for row in rows:
        for query, key, lever, evidence in sig(row, queued): groups[(row.get("repo"), query, key)][row["row_id"]] = (row, lever, evidence)
    return groups
def deep(rows: Iterable[Any], days: int | float = 7, *, end: float | None = None, dated_fn: Callable[[Iterable[Any]], list[dict[str, Any]]] | None = None, groups_fn: Callable[[Iterable[Mapping[str, Any]]], dict[tuple[Any, str, str], dict[str, tuple[Mapping[str, Any], str, tuple[str, ...]]]]] | None = None) -> list[dict[str, Any]]:
    dated_rows = (dated_fn or _dated)(rows)
    if not dated_rows: return []
    end_ts = dated_rows[-1]["ts"] if end is None else end
    groups = (groups_fn or _groups)(row for row in dated_rows if end_ts - days * DAY < row["ts"] <= end_ts)
    findings: list[dict[str, Any]] = []
    for key_metric, by_id in sorted(groups.items(), key=lambda item: (-len(item[1]), str(item[0]))):
        repo, query, _ = key_metric
        if query in ("repeat_findings", "co_change_coupling") and len(by_id) < 2: continue
        evidence: set[str] = set(); tickets: set[str] = set(); baseline = 0; lever = next(iter(by_id.values()))[1]
        for row, _, sources in by_id.values():
            evidence.update((row["row_id"], *sources)); baseline += row["ts"] > end_ts - DAY
            if repo and row.get("ticket"): tickets.add(f"{repo}#{row['ticket']}")
        findings.append({"version": VERSION, "query": query, "evidence": sorted(evidence), "lever": lever, "frees": sorted(tickets), "predicted": {"metric": list(key_metric), "change": -1 if baseline else 0, "baseline": baseline, "end": end_ts}, "checked": None})
    return findings
def idle_while_blocked(findings: Sequence[Mapping[str, Any]]) -> int | None:
    capacity: int | None = next((f["predicted"]["idle"] for f in findings if f["query"] == "idle_capacity"), None)
    return None if capacity is None else (max(0, capacity) if any(f["query"] == "wait" for f in findings) else 0)
def score(previous: dict[str, Any] | Iterable[Mapping[str, Any]], rows: Iterable[Any], *, idle_fn: Callable[[Sequence[Mapping[str, Any]]], int | None] | None = None, dated_fn: Callable[[Iterable[Any]], list[dict[str, Any]]] | None = None, groups_fn: Callable[[Iterable[Mapping[str, Any]]], dict[tuple[Any, str, str], dict[str, tuple[Mapping[str, Any], str, tuple[str, ...]]]]] | None = None) -> dict[str, Any] | list[dict[str, Any]]:
    if isinstance(previous, dict):
        predicted, checked, ticks = previous["predicted"], None, (rows if isinstance(rows, Sequence) else list(rows))
        if ticks and ticks[-1][0] - predicted["boundary"] == TICK and (observed := (idle_fn or idle_while_blocked)(ticks[-1][1])) is not None:
            change = observed - predicted["idle"]; checked = {"count": observed, "change": change, "met": change <= predicted["change"]}
        return {**previous, "checked": checked}
    dated_rows, grp_fn = (dated_fn or _dated)(rows), groups_fn or _groups
    scored: list[dict[str, Any]] = []; grouped: dict[Any, dict[tuple[Any, str, str], dict[str, tuple[Mapping[str, Any], str, tuple[str, ...]]]]] = {}
    for finding in previous:
        predicted = finding["predicted"]; end_ts = predicted["end"]; checked = None
        if dated_rows and dated_rows[-1]["ts"] >= end_ts + DAY:
            if end_ts not in grouped: grouped[end_ts] = grp_fn(row for row in dated_rows if row["ts"] <= end_ts + DAY)
            count = sum(row["ts"] > end_ts for row, _, _ in grouped[end_ts].get(tuple(predicted["metric"]), {}).values())
            change = count - predicted["baseline"]; checked = {"count": count, "change": change, "met": change <= predicted["change"]}
        scored.append({**finding, "checked": checked})
    return scored
def levers(ticks: Sequence[tuple[int, Sequence[Mapping[str, Any]]]], *, idle_fn: Callable[[Sequence[Mapping[str, Any]]], int | None] | None = None) -> dict[str, Any] | None:
    if len(ticks) < 2: return None
    (prior, before), (boundary, current) = ticks[-2:]; iwb = idle_fn or idle_while_blocked; idle = iwb(current)
    if boundary - prior != TICK or idle is None or idle <= 0 or not iwb(before): return None
    groups: dict[tuple[str, str, str, str, str], list[tuple[Mapping[str, Any], str]]] = collections.defaultdict(list)
    holds = {f["frees"][0].lower() for f in current if f["query"] == "wait" and any(r.get("hold") for r in f["predicted"]["reasons"])}
    for finding in current:
        if finding["query"] != "wait" or finding["predicted"].get("closed_dependencies"): continue
        tref = finding["frees"][0]; repo = tref.partition("#")[0].lower(); targets: dict[tuple[str, str, str, str, str], str] = {}
        for reason in finding["predicted"]["reasons"]:
            kind, is_hold = reason["reason"], bool(reason.get("hold"))
            blockers = {tref.lower(): tref} if is_hold else {(repo + name if name.startswith("#") else name.lower()): name for name in reason["blockers"]}
            if kind not in LEVER_NAMES or len(blockers) > 1: break
            blocker, label = next(iter(blockers.items()), ("", ""))
            if is_hold: kind = "hold"
            elif kind == "dependency":
                if not blocker or blocker in holds: break
                label = blocker
            elif kind == "review_queue" and not blocker: kind = "review_slots"
            scope = reason.get("cell") or reason.get("file") or ""
            if functions := reason.get("functions"): scope += "::" + ",".join(sorted(set(functions)))
            fallback = tref if not (scope or blocker) else ""
            targets[kind, "" if kind == "dependency" else repo, scope, blocker, fallback] = " ".join(filter(None, (scope, label))) or fallback
        else:
            if len(targets) == 1: key, label = next(iter(targets.items())); groups[key].append((finding, label))
    if not groups: return None
    (kind, *_), matches = min(groups.items(), key=lambda item: (-len(item[1]), item[0]))
    waits, subject = [finding for finding, _ in matches], min(label for _, label in matches)
    frees = sorted({t for row in waits for t in row["frees"]})
    samples = [next(f for f in before if f["query"] == "wait"), *(f for f in [*before, *current] if f["query"] == "idle_capacity")]
    return {"version": VERSION, "query": "top_lever", "evidence": sorted({rid for row in waits + samples for rid in row["evidence"]}), "lever": f"{LEVER_NAMES[kind]} {subject}", "frees": frees, "predicted": {"metric": "idle_while_blocked", "change": -min(idle, len(frees)), "idle": idle, "boundary": boundary, "kind": kind, "subject": subject}, "checked": None}
def liveness(ticks: Sequence[tuple[int, Sequence[Mapping[str, Any]]]]) -> dict[str, Any]:
    pending: dict[str, tuple[str, int]] = {}; late: list[dict[str, Any]] = []; current: Sequence[Mapping[str, Any]] = []; boundary = 0
    for boundary, current in ticks:
        for finding in current:
            if finding["query"] == "ready": tref = finding["frees"][0]; pending.setdefault(tref.lower(), (tref, boundary))
            elif finding["query"] in ("start", "queue_exit"): pending.pop(finding["frees"][0].lower(), None)
    waits = {f["frees"][0].lower(): f["predicted"]["reasons"] for f in current if f["query"] == "wait"}
    for key, (tref, since) in sorted(pending.items()):
        if boundary - since >= 2 * TICK: late.append({"ticket": tref, "reasons": waits.get(key, [])})
    return {"late": late, "violations": sum(not any(reason["reason"] != "unknown" for reason in entry["reasons"]) for entry in late)}
def _assess(ticks: Sequence[tuple[int, Sequence[dict[str, Any]]]], *, levers_fn: Callable[[Sequence[tuple[int, Sequence[Mapping[str, Any]]]]], dict[str, Any] | None] | None = None, score_fn: Callable[[dict[str, Any], Sequence[tuple[int, Sequence[Mapping[str, Any]]]]], dict[str, Any] | list[dict[str, Any]]] | None = None, liveness_fn: Callable[[Sequence[tuple[int, Sequence[Mapping[str, Any]]]]], dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    _, current = ticks[-1]; ranked = (levers_fn or levers)(ticks); results: list[dict[str, Any]] = list(current) + ([ranked] if ranked else [])
    previous = next((f for f in ticks[-2][1] if f["query"] == "top_lever" and f["checked"] is None and f["predicted"]["boundary"] == ticks[-2][0]), None) if len(ticks) > 1 else None
    if previous is not None and isinstance(observed := (score_fn or score)(previous, ticks), dict) and observed["checked"] is not None: results.append(observed)
    overdue = (liveness_fn or liveness)(ticks)
    if overdue["late"]: results.append({"version": VERSION, "query": "liveness", "evidence": [], "lever": None, "frees": [item["ticket"] for item in overdue["late"]], "predicted": {"metric": "liveness_violations", "change": 0, **overdue}, "checked": None})
    return results
def format_morning_report(day: str, lessons: Sequence[Mapping[str, Any]], metrics: Mapping[str, Any], *, unreadable: Iterable[str] = (), filed: Iterable[Any] = ()) -> str:
    inc = [x for x in lessons if x.get("category") in ("incident", "review_over_3_rounds")]
    mins = sorted((x["fix_ts"] - x["first_ts"]) / 60.0 for x in inc if x.get("fix_ts") is not None and x["fix_ts"] >= x["first_ts"])
    med = (mins[len(mins) // 2] if len(mins) % 2 else (mins[len(mins) // 2 - 1] + mins[len(mins) // 2]) / 2.0) if mins else None
    shyam, checks = sum(1 for x in inc if x.get("caught_by") == "shyam"), sum(1 for x in inc if x.get("caught_by") == "check")
    enf, pr_r = metrics["enforced"], metrics["pr_rounds"]
    enf_s = (", ".join(enf[:10]) + (f" (+{len(enf) - 10} more)" if len(enf) > 10 else "")) if enf else "none"
    return "\n".join([f"# Morning Harness Trace Report — {day}", "", "## Top 5 Lessons", *([f"{i}. [{x['category']}] {x['title']} (caught_by={x['caught_by']}, enforcement={x['enforcement'] or 'none'}, evidence={', '.join(x['evidence'][:3])})" for i, x in enumerate(lessons[:5], 1)] or ["- None"]), "", "## Enforced Yesterday", f"- Merged PRs: {enf_s}", f"- Tickets filed: {', '.join(str(x) for x in filed) or 'none'}", "", "## Trend", f"- Incidents found: Shyam={shyam} vs checks={checks} (unknown={len(inc) - shyam - checks})", f"- Miss-to-fix time: {f'{med:.1f} min (n={len(mins)})' if med is not None else 'n/a (n=0)'}", f"- Review rounds per PR: {f'{sum(pr_r.values()) / len(pr_r):.2f}' if pr_r else '0.00'}", f"- Wasted runs: {metrics['wasted']}", "", "## Unreadable Sources", *([f"- {s}" for s in unreadable] or ["- none"])]) + "\n"
