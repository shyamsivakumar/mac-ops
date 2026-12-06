"""Typed Tier-0 stall state-machine core primitives."""
from __future__ import annotations

import json, re
from collections.abc import Collection, Iterable, Iterator, Mapping, MutableMapping, Sequence
from pathlib import Path
from typing import Any, TypeVar

STALL_CAP: int = 3
ALERT_ID: str = "factory-overnight-stall"

_StateT = TypeVar("_StateT", bound=MutableMapping[str, Any])


def new_state() -> dict[str, Any]:
    """Return an empty stall state."""
    return {"items": {}, "board_idle": 0}


def state_path(root: str | Path) -> Path:
    """Return the path of the file that holds the stall state."""
    return Path(root) / "run" / "stall-state.json"


def marker(head: object, receipt: object) -> str:
    """Return the marker of one item: its commit and its receipt."""
    return f"{head or ''}|{receipt or ''}"


def moved(state: Mapping[str, Any], key: str, item_marker: str) -> bool:
    """Return True when the item's marker changed since the last tick."""
    entry = (state.get("items") or {}).get(key)
    if not isinstance(entry, dict):
        return False
    previous = entry.get("marker")
    return previous is not None and bool(previous != item_marker)


def pending(state: Mapping[str, Any], key: str, item_marker: str, cap: int = STALL_CAP) -> bool:
    """Return True when this tick could report the item as stalled."""
    entry = (state.get("items") or {}).get(key)
    if not isinstance(entry, dict):
        return False
    previous = entry.get("marker")
    if previous is None or previous != item_marker:
        return False
    return int(entry.get("idle") or 0) + 1 >= cap


def board_pending(state: Mapping[str, Any], cap: int = STALL_CAP) -> bool:
    """Return True when this tick could stall the board."""
    return int(state.get("board_idle") or 0) + 1 >= cap


def observe(state: MutableMapping[str, Any], key: str, item_marker: str,
            cap: int = STALL_CAP) -> dict[str, Any] | None:
    """Record one tick of one item and return the stall event, or None."""
    items = state.setdefault("items", {})
    raw_entry = items.get(key)
    entry: dict[str, Any] = dict(raw_entry) if isinstance(raw_entry, dict) else {}
    previous = entry.get("marker")
    if previous is None:
        entry = {"marker": item_marker, "idle": 1, "stalled": False}
    elif item_marker != previous:
        entry = {"marker": item_marker, "idle": 0, "stalled": False}
    else:
        entry["idle"] = min(int(entry.get("idle") or 0) + 1, cap)
    items[key] = entry
    if entry["idle"] >= cap and not entry.get("stalled"):
        entry["stalled"] = True
        items[key] = entry
        return {"kind": "item", "item": key, "idle": entry["idle"], "cap": cap}
    return None


def prune(state: _StateT, keys: Collection[str]) -> _StateT:
    """Return the state with the items that left the board dropped."""
    items = state.get("items")
    if not isinstance(items, dict):
        return state
    state["items"] = {key: entry for key, entry in items.items() if key in keys}
    return state


def arrived(state: MutableMapping[str, Any], keys: Iterable[str]) -> set[str]:
    """Record the board's items and return the ones that just arrived."""
    seen = state.get("board")
    if not isinstance(seen, dict):
        seen = {}
    current = tuple(keys)
    fresh = {key for key in current if key not in seen}
    state["board"] = {key: True for key in current}
    return fresh


def board(state: MutableMapping[str, Any], progressed: bool, items: int = 0,
          cap: int = STALL_CAP) -> dict[str, Any] | None:
    """Record one tick of the board and return the board stall event, or None."""
    if not items:
        state["board_idle"] = 0
        state.pop("board_alerted", None)
        return None
    if not state.get("board_seen"):
        state["board_seen"] = True
        progressed = False
    if progressed:
        state["board_idle"] = 0
        state.pop("board_alerted", None)
        return None
    idle = min(int(state.get("board_idle") or 0) + 1, cap)
    state["board_idle"] = idle
    if idle >= cap and not state.get("board_alerted"):
        return {"kind": "board", "idle": idle, "cap": cap}
    return None


def delivered(state: _StateT) -> _StateT:
    """Record that the board alert reached the operator."""
    state["board_alerted"] = True
    return state


def continues(state: object, cap: int = STALL_CAP) -> bool:
    """Return True when the board stall is still on."""
    if not isinstance(state, dict) or not state.get("board_alerted"):
        return False
    return int(state.get("board_idle") or 0) >= cap


def alarm_cause(reason: str, state: object) -> str:
    """Return the cause of the board stall: the reason and the stalled repos."""
    items = state.get("items") if isinstance(state, dict) else None
    stalled: list[str] = sorted(
        key for key, entry in (items or {}).items()
        if isinstance(entry, dict) and entry.get("stalled")
    )
    return reason + " | stalled: " + (", ".join(stalled) if stalled else "none")


READ_LIMIT, READ_TIMEOUT, READ_DEADLINE = 10, 10, 30
STALE_LOG_WINDOW_S, DRIFT_CACHE_TTL_S = 65 * 60, 600
MERGE_HEALTH_WINDOW_S, MERGE_HEALTH_LOOKBACK_S, MERGE_HEALTH_SAMPLES = 1800, 5400, 2
SELFTEST_REPLAY_BUDGET_S, SELFTEST_REPLAY_STEP_S = 240, 90
_SHA40, _SELFTEST_FAILURE = re.compile(r"[0-9a-f]{40}"), re.compile(r"FAIL ([a-z][a-z0-9-]*): [^\r\n]+")
def extract_hold_reason(holds: object, job: str) -> str | None:
    tick = holds.get(job) if isinstance(holds, Mapping) else None
    reason = tick.get("reason") if isinstance(tick, Mapping) else None
    return " ".join(reason.splitlines()) if isinstance(reason, str) else None
def build_drift_report(status: Mapping[str, Any], now: float) -> dict[str, Any]:
    return {"checked": now, "in_sync": status["in_sync"], "differs": status["differs"], "config_key_drift": status["config_key_drift"], "unsourced_code": status["unsourced_code"]}
def pr_read_timeout(read_count: int, elapsed: float, *, read_limit: int = READ_LIMIT, read_timeout: float = READ_TIMEOUT, read_deadline: float = READ_DEADLINE) -> float | None:
    return None if read_count >= read_limit or elapsed >= read_deadline else max(1, min(read_timeout, read_deadline - elapsed))
def learner_tick_recorded(rows: Iterable[Mapping[str, Any]], boundary: float) -> bool:
    return any(r.get("event") == "learner_tick" and (r.get("data") or {}).get("boundary") == boundary for r in rows if isinstance(r.get("data"), Mapping))
def top_unchecked_lever(findings: Iterable[Any]) -> dict[str, Any] | None:
    return next((dict(f) for f in findings if isinstance(f, Mapping) and f.get("query") == "top_lever" and f.get("checked") is None), None)
def should_notify_learner(findings: Iterable[Any], rows: Sequence[Mapping[str, Any]]) -> bool:
    last: Any = next((r["data"].get("findings", []) for r in reversed(rows) if r.get("event") == "learner_tick" and isinstance(r.get("data"), Mapping)), [])
    return top_unchecked_lever([*findings, *(last if isinstance(last, list) else [])]) is not None
def learner_board_args(notice: str | None, *, card_id: str = "learner-fast-speed") -> tuple[str, ...]:
    return ("raise", json.dumps({"id": card_id, "owner": "shyam", "group": "Coordinator", "kind": "info", "title": notice})) if notice else ("remove", card_id)
def parse_selftest_failure(baseline: object, head: object, failure: object) -> str | None:
    if not (isinstance(baseline, str) and isinstance(head, str) and baseline != head and _SHA40.fullmatch(baseline) and _SHA40.fullmatch(head) and isinstance(failure, str)):
        return None
    observed = _SELFTEST_FAILURE.fullmatch(failure)
    return observed[1] if observed is not None else None
def selftest_replay_sandbox(home_dir: str | Path, scratch: str | Path, source: str | Path, *, devnull: str = "/dev/null") -> tuple[dict[str, str], str]:
    env = {"PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(scratch), "TMPDIR": str(scratch), "LANG": "C", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": devnull, "GIT_TERMINAL_PROMPT": "0"}
    profile = f'(version 1)(allow default)(deny network*)\n(deny file-read-data (subpath {json.dumps(str(home_dir))})\n  (subpath "/private/tmp") (subpath "/private/var/folders"))\n(allow file-read-data (subpath {json.dumps(str(scratch))}))\n(deny file-read-data (regex #"/[.]env([./]|$)"))\n(deny file-write*)(allow file-write* (subpath {json.dumps(str(scratch))}))\n(deny file-write* (subpath {json.dumps(str(source))}))'
    return env, profile
def classify_selftest_replay(output: str, returncode: int, check_name: str, failure: str) -> str:
    expected_pass, expected_fail = f"PASS {check_name}", f"FAIL {check_name}:"
    rows = [line for line in output.splitlines() if line == expected_pass or line.startswith(expected_fail)]
    if len(rows) != 1 or returncode not in (0, 1): return "invalid"
    if rows[0] == expected_pass: return "pass"
    return "fail" if returncode == 1 and rows[0] == failure else "invalid"
def heal_merges_enabled(config: Mapping[str, Any], repo: str) -> bool:
    enabled = config.get("repos", {}).get(repo, {}).get("healMerges", True)
    if enabled is False: return False
    if enabled is not True: raise ValueError("healMerges must be a boolean")
    return True
def validate_install_receipt(receipt: object, now: float) -> tuple[str, str, float]:
    if not isinstance(receipt, Mapping): raise ValueError("invalid installation receipt")
    head, checkout, installed = receipt.get("source_sha"), receipt.get("checkout"), receipt.get("installed_at")
    if not (isinstance(head, str) and _SHA40.fullmatch(head) and isinstance(checkout, str) and Path(checkout).is_absolute() and isinstance(installed, (int, float)) and type(installed) in (int, float) and 0 < installed <= now):
        raise ValueError("invalid installation receipt")
    return head, checkout, float(installed)
def prepare_merge_health(state: object, head: str, installed: float, now: float) -> dict[str, Any] | None:
    st: dict[str, Any] = dict(state) if isinstance(state, Mapping) else {}
    last: Any = st.get("last")
    if last and last["ts"] >= now: return None
    same_head = bool(last and last["head"] == head)
    samples: list[Any] = list(st.get("samples", [])) if same_head else []
    need_selftest = len(samples) < MERGE_HEALTH_SAMPLES or last["data"]["selftest"] is None
    return {"state": st, "same_head": same_head, "baseline": st.get("baseline") if same_head else last, "samples": samples, "reported": list(st.get("reported", [])) if same_head else [], "need_selftest": need_selftest, "cached_selftest": None if need_selftest else {True: "PASS", False: "FAIL"}.get(last["data"]["selftest"]), "cutoff": max(installed, last["ts"] if last else now - MERGE_HEALTH_WINDOW_S)}
def advance_merge_health(ctx: Mapping[str, Any], sample: dict[str, Any], *, head: str, selftest: Any, failure: Any) -> dict[str, Any]:
    st, same_head, baseline, samples = ctx["state"], bool(ctx["same_head"]), ctx["baseline"], ctx["samples"]
    observing = len(samples) < MERGE_HEALTH_SAMPLES
    if observing: samples.append(sample)
    green = st.get("green")
    window_green = st.get("window_green") if same_head else green
    if selftest == "PASS": green = head
    elif green == head and selftest == "FAIL": green = window_green
    settled, repair = st.get("healed"), st.get("repair")
    watch: tuple[dict[str, Any], dict[str, Any]] | None = None
    if observing and baseline and settled != head:
        before = {**baseline, "data": {**baseline["data"], "selftest": True}} if window_green and failure else baseline
        watch = (before, {"sha": head, "parent": baseline["head"], "ts": samples[0]["ts"]})
    updated = {"last": sample, "baseline": baseline, "samples": samples, "green": green, "window_green": window_green, "reported": ctx["reported"], "repair": repair, "alarm": st.get("alarm") if same_head else None, "healed": settled}
    return {"updated": updated, "reconciling": repair is not None, "watch": watch}
def merge_health_attribution_args(regression: Mapping[str, Any], *, baseline_head: Any, window_green: Any, failure: Any, probe: Any) -> tuple[Any, str, bool] | None:
    signal = regression["signal"]
    if signal == "selftest" and failure: return (window_green, str(failure), False)
    if signal == "journal_writes": return (baseline_head, f"FAIL journal-write: {'missing receipt' if probe is None else 'spooled receipt'}", True)
    return None
def merge_health_card_id(head: str) -> str: return f"merge-health-{head[:12]}-MO-1741"
def merge_health_review_card(head: str, regressions: Sequence[Mapping[str, Any]]) -> tuple[str, str, dict[str, str]]:
    ident, signals = merge_health_card_id(head), ", ".join(str(r["signal"]) for r in regressions)
    return ident, signals, {"id": ident, "group": "Coordinator", "kind": "action", "title": f"Merge health needs review for {head[:12]}", "why": signals}
def apply_merge_health_repair(updated: dict[str, Any], repair: Mapping[str, Any], *, head: str, reconciling: bool, reverted: bool, regressions: list[dict[str, Any]]) -> tuple[str | None, list[dict[str, Any]]]:
    observed, signal = str(repair["observed_head"]), str(repair.get("signal", "selftest"))
    if reverted:
        updated.update(repair=None, healed=observed)
        return (merge_health_card_id(observed) if reconciling else None, regressions)
    if reconciling:
        updated["repair"] = None
        if observed == head and not regressions: return (None, [{"signal": signal}])
    return (None, regressions)


TICK_JOB, HEAL_REPO, DRIVE_LOG = "dev.coordinator.tick", "shyamsivakumar/mac-ops", Path(".local/state/harness-loop/drive.log")
TICK_LOG_TAIL_BYTES, REFUSAL_LOG_TAIL_BYTES, SELFTEST_REPLAY_MAX_COMMITS = 262144, 2 << 20, 5
LEARNER_NOTIFY_ALARM = "ALARM: learner notification could not be written"
REFUSAL_JOURNAL_ALARM, LEARNER_RECORD_ALARM = "ALARM: refusal journal unreadable", "ALARM: learner tick could not be recorded"
HEALTH_REL_PATHS: dict[str, str] = {
    "holds": ".coordinator/job-holds.json", "tick_log": "Library/Logs/coordinator/tick.log", "receipt": ".local/state/mac-ops/coordinator-installation.json",
    "drift_marker": "Library/Logs/coordinator/install-drift.first-seen", "drift_cache": "Library/Logs/coordinator/install-drift.status.json",
    "merge_health": ".local/state/mac-ops/merge-health.json", "queue_dir": "Code/coordinator/queue",
}
def health_path(home: str | Path, key: str) -> Path:
    return Path(home) / HEALTH_REL_PATHS[key]
def build_journal_probe(repo: str = HEAL_REPO) -> str:
    return (
        "import json, sys, time\nfrom pathlib import Path\nsys.path.insert(0, 'coordinator/bin')\nimport journal\nhead = sys.argv[1]\n"
        "receipt = Path.home() / '.local/state/mac-ops/coordinator-installation.json'\nreceipt.parent.mkdir(parents=True)\n"
        'receipt.write_text(json.dumps({"source_sha": head, "checkout": str(Path.cwd()), "installed_at": time.time(), "manifest": {}}))\n'
        f"row = journal.emit('merge_health_probe', 'tick_health', repo={repo!r}, head=head)\n"
        'durable = isinstance(row, dict) and not row.get("spooled") and row in journal.recent_rows()\n'
        'reason = "missing receipt" if row is None else "spooled receipt" if isinstance(row, dict) and row.get("spooled") else "unreadable receipt"\n'
        'print("PASS journal-write" if durable else "FAIL journal-write: " + reason)\nraise SystemExit(0 if durable else 1)\n'
    )
JOURNAL_PROBE: str = build_journal_probe()
def stale_log_probe_cmd(age: float | None, hold_reason: str | None, uid: int, *, job: str = TICK_JOB, window_s: float = STALE_LOG_WINDOW_S) -> list[str] | None:
    return None if hold_reason is not None or (age is not None and age <= window_s) else ["launchctl", "print", f"gui/{uid}/{job}"]
def drift_status_plan(raw_cache: str | None, python_exe: str, checkout: str | Path, now: float, *, ttl_s: float = DRIFT_CACHE_TTL_S) -> tuple[dict[str, Any], list[str] | None]:
    try:
        loaded: Any = json.loads(raw_cache) if raw_cache is not None else {}
    except ValueError:
        loaded = {}
    report: dict[str, Any] = loaded if isinstance(loaded, dict) and "checked" in loaded else {"checked": 0}
    cmd = [python_exe, str(Path(checkout) / "install_coordinator.py"), "status", "--no-smoke"] if now - report["checked"] >= ttl_s else None
    return report, cmd
def drift_report_in_sync(report: Mapping[str, Any]) -> bool:
    return bool(report["in_sync"] and not report.get("config_key_drift", []))
def stop_rules_journal_moments(now: float, stop_days_s: float) -> tuple[float, float]:
    return (now, now - stop_days_s - 86400)
def parse_stop_rules_journal_lines(lines: Iterable[str]) -> Iterator[Any]:
    for line in lines:
        if '"pr":null' in line and '"via_tick"' not in line:
            continue
        try:
            yield json.loads(line)
        except ValueError:
            continue
def tail_offset(file_size: int, max_bytes: int) -> int:
    return max(0, file_size - max_bytes)
def decode_tail_lines(raw: bytes, *, offset: int = 0) -> list[str]:
    return raw.decode("utf-8", "replace").split("\n")[bool(offset):-1]
def refusal_alarm_modes(env: Mapping[str, str], *, scheduled: bool) -> tuple[bool, bool]:
    return (env.get("COORD_REFUSAL_SPIKES") != "off", scheduled and env.get("COORD_LEARNER") != "off")
def refusal_log_sources(home: str | Path, env: Mapping[str, str], *, drive_log: Path = DRIVE_LOG) -> tuple[tuple[str, Path], tuple[str, Path]]:
    queue_dir = Path(env["COORDQ_DIR"]) if "COORDQ_DIR" in env else health_path(home, "queue_dir")
    return (("drive", Path(home) / drive_log), ("dispatch", queue_dir / "dispatch.log"))
def board_command(python_exe: str, module_file: str | Path, board_args: Sequence[str]) -> list[str]:
    return [python_exe, str(Path(module_file).with_name("board.py")), *board_args]
def join_alarms(parts: Iterable[str | None]) -> str:
    return "\n".join(part for part in parts if part)
def unreadable_health_signals(signals: Mapping[str, Any], reported: Collection[str] = ()) -> list[str]:
    return [signal for signal, value in signals.items() if value is None and signal not in reported]
def replay_revision_window(chain: Sequence[str], baseline: str) -> list[str] | None:
    return list(chain[:chain.index(baseline) + 1]) if baseline in chain else None
def selftest_replay_step_spec(python_exe: str, source: str | Path, revision: str, profile: str, base_env: Mapping[str, str], home: str | Path, *, run_journal_probe: bool = False, journal_probe: str = JOURNAL_PROBE) -> tuple[list[str], dict[str, str]]:
    cmd = [python_exe, "-B", "-c", journal_probe, revision] if run_journal_probe else [python_exe, str(Path(source) / "coordinator/overnight/overnight"), "selftest"]
    return ["/usr/bin/sandbox-exec", "-p", profile, *cmd], {**base_env, "HOME": str(home), "TMPDIR": str(home), "COORDINATOR_TEST_ISOLATION_DIR": str(Path(home) / "isolation")}
def selftest_replay_step_timeout(deadline: float, now: float, *, step_s: float = SELFTEST_REPLAY_STEP_S) -> float | None:
    return None if (remaining := deadline - now) <= 0 else min(remaining, step_s)
def step_selftest_attribution(verdict: str, revision: str, culprit: str | None) -> tuple[bool, str | None]:
    return (True, culprit) if verdict == "pass" else (False, revision) if verdict == "fail" else (True, None)
def probe_journal_durable(probe: object) -> bool:
    return bool(probe) and not (isinstance(probe, Mapping) and probe.get("spooled"))
def merge_health_revert_kwargs(repair: Mapping[str, Any]) -> dict[str, Any]:
    return {"signal": repair.get("signal", "selftest"), "before": True, "after": False, "observed_head": repair["observed_head"]}
def should_raise_merge_health_review(updated: Mapping[str, Any], regressions: Sequence[Any], head: str) -> bool:
    return bool(regressions) and updated["healed"] != head and not updated["alarm"]

