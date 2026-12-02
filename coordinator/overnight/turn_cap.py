import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone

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
        return None, False
    relevant = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            return None, False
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
        return None, False
    latest = max(relevant, key=lambda row: (row[0], row[1], row[2] or started))
    if latest[2] is None:
        return None, False
    last_activity = max(started, max(row[2] for row in relevant if row[2] is not None))
    tool_in_progress = (
        latest[3].get("type") in TOOL_ITEM_TYPES
        and latest[3].get("status") in IN_PROGRESS_STATUSES
    )
    return last_activity, tool_in_progress


def cut_decision(age, silence, tool_in_progress):
    if silence is None:
        return age > BACKSTOP_SECONDS, "backstop", BACKSTOP_SECONDS, age
    limit = TOOL_SILENCE_SECONDS if tool_in_progress else MODEL_SILENCE_SECONDS
    reason = "tool-silence" if tool_in_progress else "model-silence"
    return silence > limit, reason, limit, silence


def current_run(cli, read_tool, thread):
    data = call(cli, read_tool, {
        "threadId": thread["threadId"], "view": "activity",
        "beforePosition": ACTIVITY_END_POSITION, "limit": ACTIVITY_TAIL_LIMIT,
        "runLimit": 5, "maxCharsPerItem": 1,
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
    last_item_at, tool_in_progress = latest_item_state(data.get("items"), run["runId"], started)
    return run["runId"], run.get("ordinal") or 0, started, last_item_at, tool_in_progress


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


def handle_thread(harness, thread, state, dry_run):
    active = current_run("t3mcp", "t3_thread_read", thread)
    if active is None:
        return
    run_id, _, started, last_item_at, tool_in_progress = active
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
    should_cut, reason, _, observed = cut_decision(age, silence, tool_in_progress)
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
    for harness in ["t3"]:
        try:
            threads = list(running_threads(harness))
        except (subprocess.SubprocessError, json.JSONDecodeError, OSError) as e:
            print(f"{harness} thread list failed: {e}", file=sys.stderr)
            continue
        print(f"{harness}: {len(threads)} running thread(s)")
        for thread in threads:
            try:
                handle_thread(harness, thread, state, dry_run)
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
