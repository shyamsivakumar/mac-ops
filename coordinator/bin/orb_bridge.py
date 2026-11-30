"""Translate existing launch/read calls to Amp orb jobs (Refs #1240)."""
import fcntl, json, os, re, threading
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import orb_dispatch as orb
from coord_logs import redact

WRITE_LOCK = threading.Lock(); LOCAL = {"CineJar", "catalouge", "openscan", "recoup", "tunerise", "mac-ops"}


def read_rows(filename):
    path = Path(os.environ.get("COORDQ_DIR", os.path.expanduser("~/Code/coordinator/queue")), filename)
    try:
        rows = json.loads(path.read_text())
        return path, rows if isinstance(rows, dict) else {}
    except (OSError, ValueError):
        return path, {}


def receipts(): return read_rows("dispatch-receipts.json")[1]
def registry(): return read_rows("orb-projects.json")


class BuilderReadDeferred(RuntimeError):
    pass


_ABSENT_TRANSCRIPT = {
    "amp threads exited 1",
    "orb transcript unavailable",
    "no mirror",
    "no transcript",
    "no such transcript",
    "unknown thread",
    "thread not found",
    "mirror not found",
    "transcript not found",
}


def require_transcript_absence(diagnostic):
    if (diagnostic or "").strip() not in _ABSENT_TRANSCRIPT:
        raise BuilderReadDeferred("orb builder read deferred") from None


def recorded_model(thread):
    row = registry()[1].get(thread)
    model = row.get("model") if isinstance(row, dict) else None
    return model.strip() or None if isinstance(model, str) else None


def read_builder_model(thread):
    try:
        orb.transcript(thread)
    except orb.RateLimited:
        raise BuilderReadDeferred("orb builder read deferred (rate limited)") from None
    except orb.OrbError as error:
        require_transcript_absence(str(error))
    except (AttributeError, TypeError):
        raise BuilderReadDeferred("orb builder read deferred (invalid transcript)") from None
    return recorded_model(thread)


def remember(thread, project_id, title=None, state=None, model=None, gate_report=None, instance=None):
    with WRITE_LOCK:
        path, _ = registry()
        with open(str(path) + ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            path, rows = registry()
            prior = rows.get(thread)
            prior = prior if isinstance(prior, dict) else {}
            if prior.get("gateReport") or (gate_report is None and prior.get("state") in {"completed", "failed"}):
                return
            row = {"projectId": project_id, "title": title, "state": state or "running"}
            if gate_report is not None:
                row["gateReport"] = redact(gate_report)
            # The launch selection is kept so a provider failure can name the
            # reviewer it came from, and a later write never drops it.
            for field, value in (("model", model), ("providerInstanceId", instance)):
                kept = value.strip() if isinstance(value, str) and value.strip() else prior.get(field)
                if isinstance(kept, str) and kept.strip():
                    row[field] = kept.strip()
            rows[thread] = row
            temp = Path(f"{path}.{os.getpid()}.tmp")
            with temp.open("w") as handle:
                json.dump(rows, handle)
                if gate_report is not None:
                    handle.flush()
                    os.fsync(handle.fileno())
            os.replace(temp, path)


def on():
    return os.environ.get("ORB_DISPATCH", "").lower() in {"1", "true", "yes"}


def eligible(project):
    repos = {x.strip() for x in os.environ.get("ORB_REPOS", "").split(",") if x.strip()}
    name = ((project.get("repositoryIdentity") or {}).get("displayName") or project.get("title") or "").split("/")[-1]
    return project.get("id") not in LOCAL and name not in LOCAL and (not repos or project.get("id") in repos or name in repos)


def is_amp_thread(thread):
    return re.fullmatch(r"T-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", thread, re.I) is not None

def gate_head(key):
    match = re.match(r"gate:[^:]+:([a-f0-9]{40})(?::|$)", key)
    return match[1] if match else None


def verdict_checks_head(report, head):
    """The report's CHECK names this head and its last line is a verdict that
    CHECK supports. A last-round report puts its open-findings count between
    the two, so the CHECK is looked for above the verdict."""
    lines = [line.strip() for line in report.splitlines() if line.strip()][-3:]
    check = next((line for line in lines if line.startswith("CHECK: ")), "")
    verdict = lines[-1] if lines else ""
    return (check == f"CHECK: FAIL {head}" and verdict == "VERDICT: FAIL"
            or check == f"CHECK: PASS {head}" and verdict in {"VERDICT: PASS", "VERDICT: FAIL"})


def thread_result(thread, status, text="", **fields):
    return {"thread": {"threadId": thread, "status": status, **fields},
            "items": [{"type": "assistant_message", "text": text}] if text else []}


def read_thread(thread, *, timeout=120):
    info = registry()[1].get(thread)
    info = info if isinstance(info, dict) else {}
    saved = info.get("gateReport")
    if isinstance(saved, str) and saved:
        return thread_result(thread, "completed", saved)
    known = {key: info[key] for key in ("model", "providerInstanceId") if info.get(key)}
    try:
        result = orb.transcript(thread, timeout=timeout)
        status = {"done": "completed", "running": "running", "failed": "failed"}[result["state"]]
        return thread_result(thread, status, result["text"], **known)
    except orb.RateLimited as error:
        # coordq reads a provider failure from `thread.error`, so a rate limit
        # names this reviewer for the cooldown instead of exhausting the chain.
        failure = {"code": "rate_limited", "message": str(error)}
        return thread_result(thread, "failed", "", error=failure, **known)
    except orb.OrbError as error:
        return thread_result(thread, "preparing", str(error), **known)
    except (AttributeError, KeyError, TypeError):
        return thread_result(thread, "preparing", "invalid Amp transcript", **known)


def read_gate(thread, head, *, persist=False, timeout=120):
    """A gate thread's read. A report that ends in a verdict is exposed only
    when its CHECK names `head`, whatever the transcript state: a run that
    mentions the word `Error` still carries the gate's own verdict, and a
    report for another head is never exposed as this head's."""
    result = read_thread(thread, timeout=timeout)
    items = result.get("items") or []
    text = (items[-1].get("text") or "") if items else ""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if head and any(line.startswith("VERDICT: ") for line in lines[-3:]):
        if not verdict_checks_head(text, head):
            return thread_result(thread, "preparing", "Amp gate verdict does not identify the requested head")
        if persist:
            info = registry()[1].get(thread)
            info = info if isinstance(info, dict) else {}
            remember(thread, info.get("projectId"), info.get("title"), "completed", gate_report=text)
    return result


def thread_rows(receipts, project_id=None, all_projects=False, statuses=None):
    rows, projects, seen, jobs = [], registry()[1], set(), []
    for title, thread in sorted(receipts.items(), key=lambda row: len(row[0]), reverse=True):
        if not isinstance(thread, str) or not thread.startswith("T-") or thread in seen:
            continue
        seen.add(thread)
        info = projects.get(thread) or {}
        if isinstance(info, dict) and info.get("state") in {"completed", "failed"}:
            continue
        jobs.append((title, thread, info))
    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = pool.map(lambda job: (job, read_gate(job[1], gate_head(job[0]), persist=True)), jobs)
    live = {"running", "starting", "preparing", "queued", "waiting"}
    for (title, thread, info), result in responses:
        project = info.get("projectId") if isinstance(info, dict) else info
        shown = info.get("title") or title if isinstance(info, dict) else title
        if isinstance(result, dict) and result["thread"]["status"] in {"completed", "failed"}:
            remember(thread, project, shown, result["thread"]["status"])
        if not isinstance(result, dict) or result["thread"]["status"] not in live or result["thread"]["status"] not in (statuses or live):
            continue
        row = {"threadId": thread, "title": shown, "clientRequestId": title, "projectId": project}
        if not project_id and all_projects or project_id and project == project_id:
            rows.append(row)
    return rows


def with_orbs(text, receipts, args):
    data = json.loads(text)
    rows = [] if args.get("cursor") else thread_rows(receipts, args.get("projectId"), args.get("allProjects", False), args.get("statuses"))
    needle = args.get("titleContains", "").lower()
    rows = [row for row in rows if needle in row["title"].lower()]
    data["total"] = data.get("total", len(data.get("threads", []))) + len(rows)
    data["threads"] = rows + data.get("threads", [])
    return json.dumps(data)


def call(tool, args, project=None, cwd=None):
    if tool == "t3_thread_read" and is_amp_thread(str(args.get("threadId", ""))):
        head = str(args.get("head") or "")
        return (read_gate(args["threadId"], head, persist=not args.get("dryRun")) if head
                else read_thread(args["threadId"]))
    if not on():
        return None
    if tool == "t3_thread_organize" and args.get("action") == "settle" and is_amp_thread(str(args.get("threadId", ""))):
        return {}
    if tool != "t3_thread_launch" or args.get("scratch") is True:
        return None
    project = project or {}
    values = [project.get(key) for key in ("id", "title", "workspaceRoot")] + [(project.get("repositoryIdentity") or {}).get("displayName")]
    if project.get("id") != "mac-ops" and not any(values[1:]):
        return 1, "orb dispatch cannot resolve the project identity; local start refused"
    if any(str(value).lower().split("/")[-1] in {name.lower() for name in LOCAL - {"mac-ops"}} for value in values if value):
        return 1, "blocked by M1 assignment: iOS work must not use a local T3 builder"
    if not eligible(project or {}):
        return None if any(str(value).lower().split("/")[-1] == "mac-ops" for value in values if value) else (1, "project is not orb-enabled; local start refused")
    root = os.path.expanduser((project or {}).get("workspaceRoot") or cwd or "")
    if not root:
        return 1, "the orb project has no workspace root"
    gate = str(args.get("title", "")).lower().startswith(("gate:", "prereview:"))
    model = str((args.get("modelSelection") or {}).get("model") or "").strip()
    if "modelSelection" in args and not model: return 1, "an explicit modelSelection must contain a usable Amp model"
    # Router aliases (task/standard etc.) are not Amp models; map to Morph/Astra.
    if model.startswith("task/"):
        model = os.environ.get("ORB_GATE_MODEL" if gate else "ORB_BUILDER_MODEL",
                               "openai/gpt-6.2-astra" if gate else "morph/morph-dsv41flash")
    model = model or os.environ.get("ORB_GATE_MODEL" if gate else "ORB_BUILDER_MODEL", "openai/gpt-6.2-astra" if gate else "morph/morph-dsv41flash")
    model = model if "/" in model else {"gpt": "openai", "claude": "anthropic", "morph": "morph", "grok": "xai"}.get(model.split("-", 1)[0], "") + "/" + model
    if not model.startswith(("openai/", "anthropic/", "morph/", "xai/")) or model in {"openai/gpt-6.1-terra", "openai/gpt-6.2-terra"}:
        return 1, f"caller model {model!r} is not available on Amp"
    try:
        result = orb.launch(str(args.get("message", "")), model, root)
        thread = result["threadId"]
        remember(thread, args.get("projectId"), args.get("title"), model=result.get("model") or model,
                 instance=(args.get("modelSelection") or {}).get("instanceId"))
    except orb.OrbError as error:
        return 1, str(error)
    return {"thread": {"threadId": thread, "projectId": args.get("projectId"), "status": "running"}}
