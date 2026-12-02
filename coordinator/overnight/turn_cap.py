import argparse
import json
import os
import re
import subprocess
import sys
import time
from contextlib import suppress
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if SCRIPT_DIR.name == "overnight":
    sys.path.insert(0, str(SCRIPT_DIR.parent / "bin"))

from policy_gym import item_kind

COORDINATOR_DIR = os.path.expanduser(
    os.environ.get("MAC_OPS_COORDINATOR_DIR") or "~/Code/coordinator"
)
LOOP_DIR = os.path.join(COORDINATOR_DIR, "loop")
STATE = os.path.join(LOOP_DIR, ".turn_cap.json")
# The daemon runs for days; it restarts itself between passes when installed code changes.
LOADED_MTIME = os.path.getmtime(__file__)
TICKS = os.path.join(LOOP_DIR, "ticks.log")
NOTES = os.path.join(LOOP_DIR, "caps.log")
MODEL_SILENCE_SECONDS = 600
TOOL_SILENCE_SECONDS = 3000
BACKSTOP_SECONDS = 8100
WARN_SECONDS = 600
RESUME_GAP_SECONDS = 60
POLL_SECONDS = 60
CALL_TIMEOUT = 30
ACTIVITY_TAIL_LIMIT = 20
ACTIVITY_END_POSITION = 2147483647
TOOL_ITEM_TYPES = frozenset((
    "command_execution", "dynamic_tool", "mcp_tool_call",
    "web_search", "subagent", "file_change", "file_search",
))
IN_PROGRESS_STATUSES = frozenset(("pending", "running", "waiting", "in_progress"))
IGNORED_ITEM_TYPES = frozenset(("run_interrupt_request", "run_interrupt_result", "checkpoint"))
T3_FALLBACK_PROJECTS = [
    "mcp:a187512a-ba4d-430a-826c-e305adc8f72e",
    "mcp:a55b7217-1c6b-462c-806f-81c1b9604f33",
]


@lru_cache(maxsize=32)
def log_policy_fallback(reason):
    print(f"turn-cap: using incumbent policy ({reason})", file=sys.stderr)


def load_learned(policy_dir=None):
    checkout = Path(os.environ.get("MAC_OPS_CHECKOUT") or Path.home() / "Code/mac-ops")
    source = SCRIPT_DIR.parents[1] if SCRIPT_DIR.name == "overnight" else checkout
    policy_dir = policy_dir or source / "policy"
    try:
        policy = json.loads((policy_dir / "turn_cap.json").read_text(encoding="utf-8"))
        limits = policy.get("learned") if isinstance(policy, dict) else None
        if not limits or not isinstance(limits, dict) or not all(
            type(value) is int and value > 0 for value in limits.values()):
            raise ValueError("learned limits missing or invalid")
        encoded = json.dumps(limits, sort_keys=True)
        with (policy_dir / "history.jsonl").open(encoding="utf-8") as history:
            for line in history:
                with suppress(ValueError):
                    row = json.loads(line)
                    if isinstance(row, dict) and row.get("accepted") is True and json.dumps(
                        row.get("learned"), sort_keys=True) == encoded:
                        return limits
        raise ValueError("no gym ACCEPT for the learned limits")
    except (OSError, ValueError) as exc:
        log_policy_fallback(str(exc) if type(exc) is ValueError else type(exc).__name__)
    return {}


def local_progress(worktree, sample_cpu):
    try:
        tracked = subprocess.check_output(["git", "-C", worktree, "ls-files", "-z", "-co", "--exclude-standard"],
                                          stderr=subprocess.DEVNULL, timeout=5)
        changed = Path(worktree).stat().st_mtime_ns
        for name in tracked.split(b"\0")[:-1]:
            path = Path(worktree) / os.fsdecode(name)
            with suppress(FileNotFoundError):
                stat = path.lstat() if path.exists() else path.parent.stat()
                changed = max(changed, stat.st_mtime_ns, stat.st_ctime_ns)
        if not sample_cpu:
            return changed, {}
        listing = subprocess.check_output(["/usr/sbin/lsof", "-w", "-d", "cwd", "-Fpn"],
                                          text=True, errors="replace", stderr=subprocess.DEVNULL, timeout=5)
        rows = re.findall(r"(?m)^p(\d+)\nfcwd\nn(.+)$", listing)
        pids = [pid for pid, path in rows if path == worktree or path.startswith(worktree + "/")]
        if not pids:
            return changed, {}
        cpu = subprocess.check_output(["/bin/ps", "-p", ",".join(pids), "-o", "pid=,time="],
                                      text=True, timeout=5)
        return changed, dict(line.split() for line in cpu.splitlines())
    except (OSError, subprocess.SubprocessError, ValueError):
        return None, {}


def call(cli, tool, args):
    proc = subprocess.run(
        [cli, "call", tool, json.dumps(args)],
        capture_output=True,
        text=True,
        timeout=CALL_TIMEOUT,
        check=True,
    )
    return json.loads(proc.stdout, strict=False)


def parse_time(text):
    if not isinstance(text, str) or not text:
        raise ValueError("timestamp must be a non-empty string")
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def load_state():
    if os.path.exists(STATE):
        with open(STATE) as f:
            state = json.load(f)
    else:
        state = {"handled": [], "wrapped": {}}
    state.setdefault("wrapped_at", {})
    state.setdefault("finalized", [])
    return state


def save_state(state):
    with open(STATE, "w") as f:
        json.dump(state, f)


def t3_project_ids():
    result = subprocess.run(
        ["t3mcp", "tools"],
        capture_output=True,
        text=True,
        timeout=CALL_TIMEOUT,
        check=False,
    )
    names = result.stdout.split()
    if "t3_project_list" in names:
        ids, seen = [], set()
        cursor = None
        while True:
            args = {"limit": 100}
            if cursor is not None:
                args["cursor"] = cursor
            page = call("t3mcp", "t3_project_list", args)
            batch = page.get("projects") if isinstance(page, dict) else None
            if not isinstance(batch, list) or not batch:
                break
            ids.extend(p["id"] for p in batch if isinstance(p, dict) and p.get("id"))
            next_cursor = page.get("nextCursor")
            if next_cursor is None or next_cursor == "" or next_cursor in seen:
                break
            seen.add(next_cursor)
            cursor = next_cursor
        return ids
    return T3_FALLBACK_PROJECTS


def running_threads(harness):
    for project_id in t3_project_ids():
        listing = call("t3mcp", "t3_thread_list", {"projectId": project_id})
        for thread in listing.get("threads", []):
            if thread.get("status") == "running":
                yield thread


def ticket_start(runs):
    timed = sorted(
        (r for r in runs if r.get("startedAt")), key=lambda r: r.get("ordinal", 0)
    )
    if not timed:
        return None
    start = parse_time(timed[-1]["startedAt"])
    for prev in reversed(timed[:-1]):
        ended = prev.get("completedAt")
        if (
            not ended
            or (start - parse_time(ended)).total_seconds() > RESUME_GAP_SECONDS
        ):
            break
        start = parse_time(prev["startedAt"])
    return start


def latest_item_state(items, run_id, started):
    if not isinstance(items, list):
        return None, False, None
    relevant = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            return None, False, None
        if item.get("type") in IGNORED_ITEM_TYPES:
            continue
        item_run = item.get("runId")
        if item_run is not None and item_run != run_id:
            continue
        pos = item.get("position")
        has_pos = isinstance(pos, int) and not isinstance(pos, bool)
        try:
            ts = parse_time(item.get("updatedAt"))
        except ValueError:
            ts = None
        if item_run is None and ts is not None and ts < started:
            continue
        relevant.append((has_pos, pos if has_pos else idx, ts, item))
    if not relevant:
        return None, False, None
    latest = max(relevant, key=lambda row: (row[0], row[1], row[2] or started))
    if latest[2] is None:
        return None, False, None
    last_activity = max(started, max(row[2] for row in relevant if row[2] is not None))
    active = [row for row in relevant if row[3].get("type") in TOOL_ITEM_TYPES
              and row[3].get("status") in IN_PROGRESS_STATUSES]
    current = max(active, key=lambda row: (row[0], row[1]), default=latest)
    return last_activity, latest in active, current[3]


def cut_decision(age, silence, tool_in_progress, *, kind=None, limits=None):
    if silence is None:
        return age > BACKSTOP_SECONDS, "backstop", BACKSTOP_SECONDS, age
    limit = TOOL_SILENCE_SECONDS if tool_in_progress else MODEL_SILENCE_SECONDS
    reason = "tool-silence" if tool_in_progress else "model-silence"
    if limits and kind in limits:
        limit, reason = limits[kind], f"learned-{kind}"
    return silence > limit, reason, limit, silence


def current_run(cli, read_tool, thread, observe=False):
    data = call(cli, read_tool, {
        "threadId": thread["threadId"], "view": "activity",
        "beforePosition": ACTIVITY_END_POSITION, "limit": ACTIVITY_TAIL_LIMIT,
        "runLimit": 5, "maxCharsPerItem": 4096 if observe else 1,
    })
    if not isinstance(data, dict) or not isinstance(data.get("recentRuns"), list):
        raise ValueError("thread read missing recentRuns list")
    running = [r for r in data["recentRuns"] if isinstance(r, dict) and r.get("status") == "running"]
    run = max(running, key=lambda r: r.get("ordinal") or 0, default=None)
    if run is None:
        return None
    if not run.get("startedAt"):
        raise ValueError("running run missing startedAt")
    started = parse_time(run["startedAt"])
    last_item_at, tool_in_progress, item = latest_item_state(data.get("items"), run["runId"], started)
    result = run["runId"], run.get("ordinal") or 0, started, last_item_at, tool_in_progress
    if not observe:
        return result
    item = item or {}
    description = item.get("text") if isinstance(item.get("text"), str) else ""
    command = description[2:].partition("\n")[0].rstrip("'\"") if description.startswith("$ ") else ""
    kind = None if last_item_at is None else "model_turn"
    if item.get("status") in IN_PROGRESS_STATUSES:
        kind = item_kind(item.get("type"), command)
    worktree = (data.get("thread") or {}).get("worktreePath")
    return (*result, kind, item, worktree)


def output_sample(thread_id, item, previous):
    item_id, offset = item.get("itemId"), 0
    if item.get("nextTextOffset") and item_id:
        offset = previous[2] if previous and previous[0] == item_id else item["nextTextOffset"]
        item, = call("t3mcp", "t3_thread_read", {
            "threadId": thread_id, "view": "activity", "itemId": item_id,
            "textOffset": offset, "maxCharsPerItem": 4096,
        })["items"]
    digest = sha256(json.dumps(item.get("text")).encode()).hexdigest()
    return [item_id, digest, item.get("nextTextOffset") or offset], item.get("textTruncated") is True


def log_hit(harness, thread, run_id, minutes, dry_run, kind="hit", detail=None):
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    suffix = f" | {detail}" if detail else ""
    line = f"- cap {kind} {now} | {harness} | {thread.get('title', '')} | {run_id} | {minutes:.1f} min{suffix}"
    if dry_run:
        print(f"DRY-RUN would log: {line}")
        return
    for path in (NOTES, TICKS):
        with open(path, "a") as f:
            f.write(line + "\n")
    print(line)


def handle_thread(harness, thread, state, dry_run, limits=None):
    active = current_run("t3mcp", "t3_thread_read", thread, bool(limits))
    if active is None:
        return
    run_id, _, started, last_item_at, tool_in_progress, *observation = active
    now = datetime.now(timezone.utc)
    tid = thread["threadId"]
    if "staging test and promote" in (thread.get("title") or "").lower():
        return
    clock = state.setdefault("clocks", {}).setdefault(
        f"{tid}:{run_id}", {"paused": 0, "waiting_since": None}
    )
    item_ts = last_item_at.timestamp() if last_item_at is not None else None
    if item_ts is not None and clock.get("item_ts") != item_ts:
        clock["item_ts"], clock["item_paused"] = item_ts, 0
    if "WAITING: heavy busy" in thread.get("message", ""):
        if clock["waiting_since"] is None:
            clock["waiting_since"] = now.timestamp()
        if not dry_run:
            save_state(state)
        return
    if clock["waiting_since"] is not None:
        wait_start = clock["waiting_since"]
        clock["paused"] += max(0, now.timestamp() - wait_start)
        if item_ts is not None:
            clock["item_paused"] = clock.get("item_paused", 0) + max(0, now.timestamp() - max(wait_start, item_ts))
        clock["waiting_since"] = None
    age = max(0, (now - started).total_seconds() - clock["paused"])
    silence = None if last_item_at is None else max(0, (now - last_item_at).total_seconds() - clock.get("item_paused", 0))
    if run_id in state["handled"]:
        return
    warning_key = f"{tid}:{run_id}"
    if age > WARN_SECONDS and warning_key not in state.setdefault("warned", []):
        log_hit(harness, thread, run_id, age / 60, dry_run, kind="mis-sized")
        if not dry_run:
            state["warned"].append(warning_key)
    kind = None
    if observation:
        kind, item, worktree = observation
        if kind in limits:
            previous = clock.get("output")
            fingerprint, truncated = output_sample(tid, item, previous)
            clock["output"] = fingerprint
            if previous and previous[0] == fingerprint[0] and previous[1] != fingerprint[1]:
                clock["progress_age"] = age
            if worktree and (silence >= limits[kind] - POLL_SECONDS or "cpu" in clock):
                changed, cpu = local_progress(os.path.realpath(worktree), kind != "model_turn")
                if any(clock.get("cpu", {}).get(pid) != value for pid, value in cpu.items()):
                    clock["progress_age"] = age
                clock["cpu"] = cpu
                file_silence = 0 if changed is None else max(0, now.timestamp() - changed / 1e9)
                silence = min(silence, file_silence)
            silence = 0 if truncated else min(silence, age - clock.get("progress_age", 0))
        else:
            log_policy_fallback(f"no learned limit for {kind if isinstance(kind, str) else 'current activity'}")
    should_cut, reason, _, observed = cut_decision(age, silence, tool_in_progress, kind=kind, limits=limits)
    if should_cut and reason.startswith("learned-"):
        should_cut = current_run("t3mcp", "t3_thread_read", thread, True) == active
        if should_cut and item.get("textTruncated"):
            should_cut = output_sample(tid, item, fingerprint) == (fingerprint, False)
    if should_cut:
        if dry_run:
            print(f"DRY-RUN would interrupt and park: {harness} {tid} {run_id} ({reason})")
            return
        call("t3mcp", "t3_thread_interrupt", {"threadId": tid, "runId": run_id})
        log_hit(harness, thread, run_id, age / 60, dry_run, detail=f"{reason} {observed / 60:.1f} min")
        state["handled"].append(run_id)
        if tid not in state.setdefault("parked", []):
            state["parked"].append(tid)
    if not dry_run:
        save_state(state)


def load_handler():
    return sys.modules[__name__]


def one_pass(dry_run):
    state = load_state()
    limits = load_learned()
    for harness in ["t3"]:
        try:
            threads = list(running_threads(harness))
        except (subprocess.SubprocessError, json.JSONDecodeError, OSError) as e:
            print(f"{harness} thread list failed: {e}", file=sys.stderr)
            continue
        print(f"{harness}: {len(threads)} running thread(s)")
        for thread in threads:
            try:
                handle_thread(harness, thread, state, dry_run, limits)
            except (subprocess.SubprocessError, json.JSONDecodeError, OSError, KeyError, ValueError, TypeError) as e:
                print(
                    f"{harness} {thread.get('threadId')} failed: {e}", file=sys.stderr
                )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    while True:
        one_pass(args.dry_run)
        if args.once:
            return
        time.sleep(POLL_SECONDS)
        if os.path.getmtime(__file__) != LOADED_MTIME:
            os.execv(sys.executable, [sys.executable, __file__] + sys.argv[1:])


if __name__ == "__main__":
    main()
