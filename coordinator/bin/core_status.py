"""Typed Tier-0 status-line core primitives."""
from __future__ import annotations

import datetime, glob, json, math, os, re, statistics, sys, time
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
