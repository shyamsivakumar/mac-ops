"""Translate existing launch/read calls to Amp orb jobs (Refs #1240)."""
import fcntl
import json
import os
from pathlib import Path
import threading
from concurrent.futures import ThreadPoolExecutor
import orb_dispatch as orb

WRITE_LOCK = threading.Lock()

LOCAL = {"CineJar", "catalouge", "openscan", "recoup", "tunerise", "mac-ops"}


def receipts():
    try:
        rows = json.loads(Path(os.environ.get("COORDQ_DIR", os.path.expanduser("~/Code/coordinator/queue")), "dispatch-receipts.json").read_text())
        return rows if isinstance(rows, dict) else {}
    except (OSError, ValueError):
        return {}


def registry():
    path = os.path.join(os.environ.get("COORDQ_DIR", os.path.expanduser("~/Code/coordinator/queue")), "orb-projects.json")
    try:
        rows = json.loads(Path(path).read_text())
        return (path, rows) if isinstance(rows, dict) else (path, {})
    except (OSError, ValueError):
        return path, {}


def remember(thread, project_id, title=None, state=None):
    """Keep another launcher's project rows, and publish this one atomically."""
    with WRITE_LOCK:
        path, _ = registry()
        with open(path + ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            path, rows = registry()
            rows[thread] = {"projectId": project_id, "title": title}
            if state:
                rows[thread]["state"] = state
            temp = Path(path + f".{os.getpid()}.tmp")
            temp.write_text(json.dumps(rows))
            os.replace(temp, path)


def on():
    return os.environ.get("ORB_DISPATCH", "").lower() in {"1", "true", "yes"}


def eligible(project):
    repos = {x.strip() for x in os.environ.get("ORB_REPOS", "").split(",") if x.strip()}
    name = (project.get("repositoryIdentity", {}).get("displayName") or project.get("title") or "").split("/")[-1]
    return project.get("id") not in LOCAL and name not in LOCAL and (not repos or project.get("id") in repos or name in repos)


def thread_rows(receipts, project_id=None, all_projects=False, statuses=None):
    """The live subset of receipt-known orb threads; missing/read failures stay live."""
    rows = []
    projects = registry()[1]
    seen, jobs = set(), []
    for title, thread in sorted(receipts.items(), key=lambda row: len(row[0]), reverse=True):
        info = projects.get(thread) or {}
        if not isinstance(thread, str) or not thread.startswith("T-") or thread in seen or isinstance(info, dict) and info.get("state") in {"completed", "failed"}:
            continue
        seen.add(thread)
        jobs.append((title, thread, info))
    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = pool.map(lambda job: (job, call("t3_thread_read", {"threadId": job[1]})), jobs)
    live = {"running", "starting", "preparing", "queued", "waiting"}
    for (title, thread, info), result in responses:
        project = info.get("projectId") if isinstance(info, dict) else info
        shown = info.get("title") or title if isinstance(info, dict) else title
        if isinstance(info, dict) and isinstance(result, dict):
            remember(thread, project, shown, result["thread"]["status"])
        if not isinstance(result, dict) or result["thread"]["status"] not in live or result["thread"]["status"] not in (statuses or live):
            continue
        row = {"threadId": thread, "title": shown, "clientRequestId": title, "projectId": project}
        if not project_id and all_projects or project_id and project == project_id:
            rows.append(row)
    return rows


def with_orbs(text, receipts, args):
    """Merge real T3 thread pages with the live orb records from this queue."""
    data = json.loads(text)
    rows = [] if args.get("cursor") else thread_rows(receipts, args.get("projectId"), args.get("allProjects", False), args.get("statuses"))
    needle = args.get("titleContains", "").lower()
    rows = [row for row in rows if needle in row["title"].lower()]
    data["total"] = data.get("total", len(data.get("threads", []))) + len(rows)
    data["threads"] = rows + data.get("threads", [])
    return json.dumps(data)


def call(tool, args, project=None, cwd=None):
    """None means the normal T3 transport owns this call."""
    if not on():
        return None
    if tool == "t3_thread_read" and str(args.get("threadId", "")).startswith("T-"):
        try:
            result = orb.transcript(args["threadId"])
        except orb.OrbError as error:
            status, text = "preparing", str(error)
        else:
            status = {"done": "completed", "running": "running", "failed": "failed"}[result["state"]]
            text = result["text"]
        return {"thread": {"threadId": args["threadId"], "status": status},
                "items": [{"type": "assistant_message", "text": text}] if text else []}
    if tool != "t3_thread_launch":
        return None
    name = ((project or {}).get("repositoryIdentity", {}).get("displayName") or (project or {}).get("title", "")).split("/")[-1]
    if name in LOCAL - {"mac-ops"}:
        return 1, "blocked by M1 assignment: iOS work must not use a local T3 builder"
    if not eligible(project or {}):
        return None
    root = os.path.expanduser((project or {}).get("workspaceRoot") or cwd or "")
    if not root:
        return 1, "the orb project has no workspace root"
    gate = str(args.get("title", "")).lower().startswith(("gate:", "prereview:"))
    model = os.environ.get("ORB_GATE_MODEL" if gate else "ORB_BUILDER_MODEL",
                           "openai/gpt-6.2-astra" if gate else "morph/morph-dsv41flash")
    try:
        result = orb.launch(str(args.get("message", "")), model, root)
        thread = result["threadId"]
        remember(thread, args.get("projectId"), args.get("title"))
    except orb.OrbError as error:
        return 1, str(error)
    return {"thread": {"threadId": thread, "projectId": args.get("projectId"), "status": "running"}}
