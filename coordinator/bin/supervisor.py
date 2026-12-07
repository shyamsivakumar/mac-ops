#!/usr/bin/env python3
import argparse, fcntl, json, math, os, re, runpy, sys, time
from datetime import datetime
from functools import partial
from pathlib import Path
_BIN = os.path.dirname(os.path.realpath(__file__))
if _BIN not in sys.path: sys.path.insert(0, _BIN)
import claims as claim_board
import decision_queue, journal, queue_file, route
import wait_graph
from pr_refs import pr_ticket_refs
from orb_dispatch import live_runner
DEFAULT_CURSOR = "~/.local/state/coordinator/supervisor-cursor.json"
REPEAT_STUCK, TS_MAX = 3, 10 ** 18
MERGED = frozenset(("merged", "merged_outside_lane", "partial_merged"))
CLOSED, ASK = frozenset(("ticket_closed",)), frozenset(("merge_held", "approval_wait_started"))
PROGRESS = frozenset(("attempt_started", "ticket_started", "fix_sent", "launched", "gate_verdict", "pr_new_head", "attempt_ended"))
READY, START = frozenset(("ticket_opened", "assigned", "attempt_ended")), frozenset(("ticket_started", "attempt_started"))
MONTH = re.compile(r"^events-\d{4}-\d{2}\.jsonl$")
def cursor_path(path=None):
    return str(path) if path is not None else (os.environ.get("COORD_SUPERVISOR_CURSOR") or os.path.expanduser(DEFAULT_CURSOR))
def _finite(v):
    try: return (not isinstance(v, bool)) and isinstance(v, (int, float)) and abs(v) <= TS_MAX and math.isfinite(float(v))
    except (OverflowError, ValueError): return False
def _valid(row): return isinstance(row, dict) and _finite(row.get("ts")) and isinstance(row.get("event"), str) and bool(row["event"]) and isinstance(row.get("data", {}), dict)
def subject(row):
    repo = row.get("repo") if isinstance(row.get("repo"), str) and row.get("repo") else None
    pr, ticket = row.get("pr"), row.get("ticket")
    if repo is not None and pr is not None and not isinstance(pr, bool): return f"pr:{repo}#{pr}"
    if repo is not None and ticket is not None and not isinstance(ticket, bool): return f"ticket:{repo}#{ticket}"
    wait = (row.get("data") if isinstance(row.get("data"), dict) else {}).get("wait_id") or row.get("item")
    return f"item:{wait.strip()}" if isinstance(wait, str) and wait.strip() else None
def learned_stuck_limit(rows, kind=None):
    gaps = []
    for row in rows:
        if row["event"] == "attempt_ended" and (data := row.get("data") or {}).get("outcome") == "completed":
            task = row.get("kind") or journal.parse_request_id(row.get("attempt"))["kind"]
            gap = data.get("seconds")
            if _finite(gap) and gap > 0 and (kind is None or task == kind):
                gaps.append(gap)
    return sorted(gaps)[math.ceil(len(gaps) * 0.95) - 1] if gaps else math.inf

def _attempt(row):
    attempt = row.get("attempt")
    return attempt if isinstance(attempt, str) else f"ticket:{row.get('repo')}#{row.get('ticket')}:a{attempt}"
def learned_claim_limit(rows):
    history = sorted((r for r in rows if r["event"] in PROGRESS), key=lambda r: r["ts"])
    types, gaps = {}, {}
    for index, row in enumerate(history[:-1]):
        key, event, data = _attempt(row), row["event"], row.get("data", {})
        if event in START:
            types[key] = data.get("taskType") or types.get(key) or row.get("kind")
        elif event == "attempt_ended" and data.get("status") != "superseded":
            if (gap := history[index + 1]["ts"] - row["ts"]) > 0:
                kind = types.get(key) or row.get("kind") or journal.parse_request_id(key)["kind"]
                gaps.setdefault(kind, []).append(gap)
    def p95(values):
        return sorted(values)[math.ceil(len(values) * 95 / 100) - 1]
    limits = {kind: p95(values) for kind, values in gaps.items() if len(values) >= 100 // (100 - 95)}
    if gaps:
        limits[""] = p95([gap for values in gaps.values() for gap in values])
    return limits
def _open_refs(repo, prs):
    return {int(n) for pr in prs for n in pr_ticket_refs(pr.get("title"), pr.get("body"), repo)}
def _is_ticket_claim(claim):
    return claim["data"]["owner"].lower().startswith(f"ticket:{claim['repo']}#{claim['ticket']}:a")
def claim_actions(rows, claims, prs, *, now=None, inactive=None, limits=None):
    now = time.time() if now is None else now
    latest, closed, merged, ended_threads, types, running = {}, {}, {}, {}, {}, {}
    rows = sorted((r for r in rows if r["ts"] <= now), key=lambda r: r["ts"])
    limits = learned_claim_limit(rows) if limits is None else limits
    for row in rows:
        ids = journal.parse_request_id(row.get("attempt"))
        repo_l = (row.get("repo") or ids["repo"] or "").lower()
        key = (repo_l, row.get("ticket") or ids["ticket"])
        event = row["event"]
        if event in MERGED | CLOSED | {"ticket_abandoned"}:
            closed[key] = row["ts"]
        if event in MERGED:
            if event != "partial_merged":
                merged[key] = row["ts"]
            if type(row.get("pr")) is int:
                closed[(repo_l, row["pr"])] = merged[(repo_l, row["pr"])] = row["ts"]
        if event in ("thread_ended", "attempt_ended") and isinstance(row.get("thread"), str):
            d = row.get("data") or {}
            if (d.get("status") or d.get("outcome")) in claim_board.TERMINAL_STATUSES:
                ended_threads[row["thread"]] = row["ts"]
        if event in PROGRESS | {"dropped"}:
            latest[key] = row["ts"]
        if event in START | {"attempt_ended", "dropped"}:
            running[key] = event in START
            if task := row.get("data", {}).get("taskType"):
                types[key] = task
    actions = []
    for claim in claims:
        repo, ticket = key = claim["repo"], claim["ticket"]
        since = claim["data"].get("held_since", claim["ts"])
        if not _is_ticket_claim(claim):
            data = claim["data"]
            pr_num = data.get("pr") if type(data.get("pr")) is int else claim_board._owner_pr(data["owner"], repo)
            cid, holder = data.get("claim_id"), data.get("thread")
            done = (cid in inactive or (holder is not None and inactive.get(key) == holder)) if inactive is not None else ended_threads.get(holder, -math.inf) > since
            if (pr_num is not None and merged.get((repo, pr_num), -math.inf) > since) or merged.get(key, -math.inf) > since or done:
                actions.append({"action": "release", "key": data["owner"], "claim": claim})
            continue
        if ticket in _open_refs(repo, prs[repo]) or (
                merged.get(key, -math.inf) <= since and (running.get(key) if inactive is None else key not in inactive)):
            continue
        if closed.get(key, -math.inf) >= since:
            action = "release"
        elif now - max(since, latest.get(key, 0)) > limits.get(types.get(key), limits.get("", math.inf)):
            action = "release_relaunch"
        else:
            continue
        actions.append({"action": action, "key": claim["data"]["owner"], "claim": claim})
    return actions
def _claim_pass(q, pulls, rows, queue, now, held):
    limits = learned_claim_limit(rows)
    prior = next((r["data"].get("limits") for r in reversed(rows) if r["event"] == "claim_lease_learned"), None)
    if limits and limits != prior:
        journal.emit("claim_lease_learned", "supervisor", limits=limits)
    if not held or (receipts := q.read_receipts()) is None:
        return []
    with open(q.TICKETS_CONFIG, encoding="utf-8") as handle:
        repos = {repo.lower(): (repo, cfg) for repo, cfg in json.load(handle)["repos"].items()}
    held = [r for r in held if r["repo"] in repos and
            q.merge_mode(r["repo"], {"ascend": repos[r["repo"]][1].get("ascend")}) != "ascend"]
    runner = live_runner(q.t3_call, status=q.thread_status_or_none)
    read_status = partial(runner.read, status_only=True) if runner else q.thread_status_or_none
    inactive, inflight, observed = {}, set(), list(rows)
    drops = {_attempt(r): r["ts"] for r in rows if (r["event"], r.get("kind")) == ("dropped", "build")}
    for claim in held:
        repo, number = key = claim["repo"], claim["ticket"]
        canonical = repos[repo][0]
        owner = claim["data"]["owner"]
        if not _is_ticket_claim(claim):
            cid = claim["data"]["claim_id"]
            if (any(isinstance(r, dict) and r.get("claim") == cid and not r.get("outcome") for r in (queue.get("launchAttempts") or {}).values())
                    or any(isinstance(i, dict) and isinstance(i.get("claim"), list) and len(i["claim"]) >= 4 and i["claim"][3] == owner for i in queue.get("items") or [])):
                inflight.add(cid)
                continue
            thread = claim["data"].get("thread") or receipts.get(owner.partition(" (coordq #")[0])
            if thread and read_status(thread) in q.TERMINAL_STATUSES:
                inactive[cid] = thread
            continue
        prefix = f"ticket:{canonical}#{number}:a"
        thread = q.recorded_builder(receipts, canonical, number) or q.builder_thread_for_issue(canonical, number)
        if (any(rid.startswith(prefix) and not r.get("outcome") for rid, r in queue.get("launchAttempts", {}).items())
                or any((thread and item["args"].get("threadId") == thread) or
                       str(item["args"].get("clientRequestId", "")).startswith(prefix) for item in queue["items"])):
            continue
        since = claim["data"].get("held_since", claim["ts"])
        if thread and read_status(thread) not in q.TERMINAL_STATUSES or not thread and drops.get(owner, 0) < since:
            continue
        inactive[key] = thread
        issue, = q.gh_json(f"repos/{repo}/issues/{number}", fresh=True)
        if issue["state"] == "closed":
            observed.append({"repo": repo, "ticket": number, "ts": now, "event": "ticket_closed", "data": {}})
    for repo in {r["repo"] for r in held}:
        prs = q.gh_json(f"repos/{repo}/pulls?state=open&per_page=100", fresh=True)
        if not isinstance(prs, list) or any(not isinstance(pr, dict) or
                not isinstance(pr.get("title") or pr.get("body"), str) for pr in prs):
            raise ValueError("open PR list unreadable")
        pulls[repo] = pulls[repos[repo][0]] = prs
        open_nums = {p["number"] for p in prs if type(p.get("number")) is int}
        for c in held:
            if c["repo"] == repo and not _is_ticket_claim(c) and c["data"]["claim_id"] not in inflight and c["data"]["claim_id"] not in inactive:
                pr_num = c["data"].get("pr") if type(c["data"].get("pr")) is int else claim_board._owner_pr(c["data"]["owner"], repo)
                if pr_num is not None and pr_num not in open_nums and isinstance(pr := next(iter(q.gh_json(f"repos/{repo}/pulls/{pr_num}", fresh=True) or ()), None), dict) and pr.get("merged_at"):
                    observed.append({"repo": repo, "pr": pr_num, "ts": now, "event": "merged", "data": {}})
    planned = {r["claim"]["data"]["claim_id"]: r["action"] for r in claim_actions(
        observed, [c for c in held if c["data"]["claim_id"] not in inflight], pulls, now=now, inactive=inactive, limits=limits)}
    actions = []
    for claim in held:
        data, repo, ticket = claim["data"], claim["repo"], claim["ticket"]
        key, action = data["owner"], planned.get(data["claim_id"])
        try:
            if action == "release_relaunch":
                if _recover(q, pulls, "relaunch", key, {**claim, "repo": repos[repo][0]}, queue) != "relaunch":
                    continue
            elif action and (thread := inactive.get(data["claim_id"] if not _is_ticket_claim(claim) else (repo, ticket))) and read_status(thread) not in q.TERMINAL_STATUSES:
                continue
            if not action:
                if not _is_ticket_claim(claim):
                    continue
                span = max(data["expires_at"] - claim["ts"], limits.get("", 0))
                if data["expires_at"] - now <= span / 2:
                    claim_board._change("handover", data["claim_id"], expires_at=now + span,
                                        held_since=data.get("held_since", claim["ts"]))
                continue
            try:
                claim_board.release(data["claim_id"], reason=action)
            except claim_board.Refused as exc:
                if not str(exc).startswith("no live claim with ID "):
                    raise
            actions.append({"action": action, "key": key})
        except (RuntimeError, OSError, ValueError, TypeError, KeyError, SystemExit) as exc:
            q.log(f"supervisor {action or 'renew'} {key} deferred: {exc}")
    return actions
BACKGROUND_ID = r"[A-Za-z0-9:_-]{1,160}"
BACKGROUND_START = re.compile(r"^Command running in background with ID: (" + BACKGROUND_ID + r")(?:[.\s]|$)", re.M)
BACKGROUND_FINISHED = re.compile(r'^Command (?:"([^"\n]+)"|(' + BACKGROUND_ID + r')) finished(?:[.\s]|$)')
BACKGROUND_WAIT = "mcp__t3-code__t3_background_wait"
BACKGROUND_RESEND = "background_wake_resend"
ACTIVITY_END = 2**53 - 1


def early_end_signature(items, run):
    activity = sorted((i for i in items if i["runId"] == run and i["visibility"] == "local"
                       and i["type"] not in ("checkpoint", "reasoning")), key=lambda i: i["position"])
    if not activity or activity[-1]["type"] != "assistant_message":
        return None
    text = activity[-1]["text"]
    if len(text) > 1000 or re.search(r"(?im)^(?:\s*[-*#] |\s*\d+[.)] |\s*(?:CHECK|VERDICT|PROVIDES):|DONE\b)", text):
        return None
    if not re.search(r"(?i)\b(couldn['’]t complete|could not complete|didn['’]t finish|did not finish|"
                     r"no PR (?:was )?opened|not yet finished|in progress|still running|now running|waiting for|underway|I['’]ll continue)\b", text):
        return None
    tools = [i for i in activity if i["type"] in ("dynamic_tool", "command_execution", "tool_call")]
    if tools and tools[-1]["status"] == "failed":
        return "tool_error"
    if tools and BACKGROUND_WAIT in (tools[-1]["text"] or ""):
        return ("background_command_then_wait" if any(BACKGROUND_START.search(i["text"] or "") for i in tools[:-1])
                else "wait_without_notification")
    return "status_line"

def on_thread_ended(transport, log, seen, active, event, can_send):
    thread, run, model, repo, kind, request, seconds, *checkpoints = event
    if (not isinstance(run, str) or not run or run in seen or seconds is None or not 0 < seconds < 180
            or not route._same_checkpoint_head(*checkpoints, 0.25)):
        return True
    runner = live_runner(transport)
    options = dict(view="activity", limit=100, maxCharsPerItem=2048, beforePosition=ACTIVITY_END, runLimit=1)
    try:
        code, raw = (runner.read(thread, timeout=1, **options) if runner else
                     transport("t3_thread_read", dict(threadId=thread, **options), timeout=1))
        report = json.loads(raw) if code == 0 else {}
        current = report["thread"] if report["thread"]["threadId"] == thread else {}
        if current["latestRunId"] != run:
            return True
        signature = early_end_signature(report["items"], run)
        resume = current["status"] == "completed" and not any(
            current[k] for k in ("activeRunId", "pendingRequestCount", "archived", "settled", "snoozed",
                                 "parentThreadId", "blockedOnThreadWait", "pendingBackgroundTasks"))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        signature, resume = "unreadable", False
    if signature is None:
        return True
    resume = resume and can_send()
    if not journal.emit("run_early_end", "supervisor", thread=thread, run=run, model=model, repo=repo,
                        kind=kind, signature=signature, seconds=seconds, resume=resume,
                        key=request if resume or signature == "unreadable" else ""):
        return False
    seen.add(run)
    if not resume or not can_send():
        return True
    try:
        request_id = f"supervisor:early:{run}"
        message = "Continue the previous run. Check the current state and resume the original brief."
        code, raw = (runner.send(thread, message, request_id=request_id, timeout=1) if runner else
                     transport("t3_thread_send", dict(threadId=thread, mode="queue", clientRequestId=request_id,
                                                      message=message), timeout=1))
        reply = json.loads(raw) if code == 0 else {}
        if reply.get("delivery") == "queued":
            code, _ = (runner.stop(thread, reply["runId"], queued=True, timeout=1) if runner else
                       transport("t3_queue", dict(threadId=thread, action="cancel", queuedRunId=reply["runId"]), timeout=1))
        if reply.get("delivery") == "started":
            active.add(thread)
        elif code or reply.get("delivery") != "queued":
            raise ValueError("continuation not confirmed")
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        log(f"early end {run}: continuation not confirmed")
    return True

def _background_tasks(report, run_id, now):
    run = report["recentRuns"][0]
    if run["runId"] != run_id or run["status"] != "completed":
        return []
    ended = datetime.fromisoformat(run["completedAt"].replace("Z", "+00:00"))
    if ended.tzinfo is None or now - ended.timestamp() < 60:
        return []
    items = report["items"]
    if not isinstance(items, list) or any(type(item["position"]) is not int for item in items):
        raise ValueError("invalid activity")
    pending = {}
    for item in sorted(items, key=lambda item: item["position"]):
        if item.get("visibility") != "local" or item["runId"] not in (run_id, None):
            continue
        kind, body = item["type"], item["text"]
        if kind == "notification" and (finished := BACKGROUND_FINISHED.match(body)):
            task = finished.group(1) or finished.group(2)
            if task in pending:
                pending.pop(task)
            else:
                pending.clear()
        if item["runId"] != run_id or not isinstance(body, str):
            continue
        if kind == "command_execution" and (started := BACKGROUND_START.search(body)):
            pending[started[1]] = None
        elif kind == "dynamic_tool" and BACKGROUND_WAIT in body:
            wait = json.loads(body)
            if wait.get("toolName") != BACKGROUND_WAIT or item["status"] != "completed":
                continue
            waiting = wait["input"].get("waiting") is not False
            ids = wait["output"]["structuredContent"]["matched"] if waiting else wait["input"]["taskIds"]
            if not isinstance(ids, list) or any(not re.fullmatch(BACKGROUND_ID, task) for task in ids):
                raise ValueError("invalid background task IDs")
            for task in ids:
                if waiting:
                    pending[task] = None
                else:
                    pending.pop(task, None)
    return list(pending)


def _background_pass(q, rows, now):
    deadline = time.monotonic() + 5
    actions = []
    failures = (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, IndexError)

    def call(tool, args, *, timeout=None):
        remaining = deadline - time.monotonic() if timeout is None else timeout
        if remaining <= 0:
            raise TimeoutError("background wake budget exhausted")
        code, out = q.t3_call(tool, args, timeout=min(remaining, 2))
        if code:
            raise RuntimeError(f"{tool} unavailable")
        result = json.loads(out)
        if not isinstance(result, dict):
            raise ValueError(f"invalid {tool} reply")
        return result

    runner = live_runner(call)
    try:
        with open(q.TICKETS_CONFIG, encoding="utf-8") as handle:
            projects = {cfg["projectId"] for repo, cfg in json.load(handle)["repos"].items()
                        if cfg.get("projectId") and q.merge_mode(repo.lower(), {"ascend": cfg.get("ascend")}) != "ascend"}
        if not projects:
            return actions
        options = dict(allProjects=True, statuses=["completed"], limit=100, settled=False,
                       snoozed=False, includeSubagents=False)
        candidates = (runner.read(**options) if runner else call("t3_thread_list", options))["threads"]
        holds = q.live_holds(rows)
        receipts = q.read_receipts() if holds else {}
        if receipts is None or not isinstance(candidates, list):
            raise ValueError("unreadable receipts or candidate list")
    except failures as exc:
        q.log(f"supervisor background wake scan deferred ({type(exc).__name__})")
        return actions
    sent = {str(row["data"].get("key")) for row in rows if row["event"] == BACKGROUND_RESEND}
    sent.update(f"supervisor:background:{r['data'].get('run')}" for r in rows if r["event"] == "run_early_end"
                and (r["data"].get("resume") or r["data"].get("signature") == "unreadable"))
    with q.Lock(False, "drain.lock") as lock:
        if not lock:
            return actions
        for candidate in candidates:
            if time.monotonic() >= deadline:
                break
            if not isinstance(candidate, dict) or candidate.get("providerInstanceId") != "claudeAgent":
                continue
            project = candidate.get("projectId")
            if candidate.get("status") != "completed" or not isinstance(project, str) or project not in projects:
                continue
            thread, run = candidate.get("threadId"), candidate.get("latestRunId")
            if not (isinstance(thread, str) and thread and isinstance(run, str) and run):
                continue
            key = f"supervisor:background:{run}"
            try:
                if key in sent or (holds and q.held_gate_thread(thread, receipts, holds)):
                    continue
                if any(item["args"].get("threadId") == thread for item in q.load()["items"]):
                    continue
                options = dict(view="activity", limit=100, maxCharsPerItem=2048, runLimit=1, beforePosition=ACTIVITY_END)
                report = runner.read(thread, **options) if runner else call("t3_thread_read", dict(threadId=thread, **options))
                if report["hasMore"] is not False:
                    raise ValueError("incomplete activity")
                current = report["thread"]
                if (current["threadId"] != thread or current["projectId"] != project
                        or current["status"] != "completed" or current["latestRunId"] != run
                        or current["activeRunId"] is not None or current["pendingRequestCount"] != 0
                        or current["archived"] or current["settled"] or current["snoozed"]):
                    continue
                tasks = _background_tasks(report, run, now)
                if not tasks:
                    continue
                if q.kill_switch_on() or q.dispatch_stopped():
                    break
                message = (f"Continue the previous run. Check the output file for background work ({', '.join(tasks)}). "
                           "If it is still running, wait for the result before carrying on with the current brief.")
                result = (runner.send(thread, message, request_id=key) if runner else
                          call("t3_thread_send", dict(threadId=thread, mode="queue", clientRequestId=key, message=message)))
                delivery, continuation = result["delivery"], result["runId"]
                if delivery not in ("started", "queued") or not isinstance(continuation, str) or not continuation:
                    raise ValueError("invalid continuation reply")
                sent.add(key)
                try:
                    if delivery == "queued":
                        if runner:
                            runner.stop(thread, continuation, queued=True, timeout=1)
                        else:
                            call("t3_queue", dict(threadId=thread, action="cancel", queuedRunId=continuation), timeout=1)
                    else:
                        actions.append({"action": BACKGROUND_RESEND, "key": key})
                        journal.emit("backstop_catch", "supervisor_backstop", thread=thread, run=run, action=BACKGROUND_RESEND)
                finally:
                    journal.emit(BACKGROUND_RESEND, "supervisor", thread=thread, key=key, delivery=delivery)
            except failures as exc:
                q.log(f"supervisor background wake for {thread} deferred ({type(exc).__name__})")
    return actions


def pass_once(queue_path, recover, *, log, now=None, handle_claims=None, handle_background=None, handle_waits=None,
              step=lambda _: None):
    step("supervisor read")
    now = time.time() if now is None else now
    try:
        path = Path(queue_path)
        if path.name != queue_file._QUEUE_FILE:
            raise queue_file.Unreadable("unexpected queue filename")
        with path.open("rb") as primary:
            snapshot = queue_file.load(path.parent)
            if isinstance(snapshot, queue_file.Unreadable):
                raise snapshot
            queue = snapshot.data
            if queue == {"items": []} and (
                not os.path.samestat(os.fstat(primary.fileno()), path.stat()) or json.load(primary) != queue
            ):
                raise queue_file.Unreadable("queue changed during read")
        if any(not isinstance(queue.get(section, {}), dict) for section in ("gatedHeads", "scopeHeads")
        ) or any(not isinstance(row, dict) for row in queue.get("scopeHeads", {}).values()):
            raise ValueError("invalid queue shape")
        rows, unreadable, state = read_since(now=now)
        if unreadable or os.path.basename(journal.journal_path(now)) not in state["files"]:
            rows = None
    except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
        log(f"supervisor skipped: {exc}")
        return []
    if rows is not None:
        rows = sorted((r for r in rows if r["ts"] <= now), key=lambda r: r["ts"])
    actions, managed = [], set()
    if handle_claims and rows is not None:
        step("supervisor claims")
        try:
            held = claim_board.live([r for r in rows if r["event"] == "claim"])
            managed = {subject(r).lower() for r in held if _is_ticket_claim(r)}
            actions = handle_claims(rows, queue, now, held)
        except (OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
            log(f"supervisor skipped claim hold actions: {exc}")
    if handle_waits:
        step("supervisor waits")
        try:
            actions.extend(handle_waits(rows))
        except wait_graph.READ_ERRORS as exc:
            log(f"supervisor skipped wait graph actions: {type(exc).__name__}")
    if rows is None:
        log("supervisor skipped: journal missing or unreadable")
        return []
    latest, finished, verdicts, acted = {}, {}, set(), set()
    delivered = {str(r["item"]) for r in rows if r["event"] == "launched" and r.get("item") is not None}
    for row in rows:
        event, ident = row["event"], subject(row)
        if row.get("actor") == "supervisor":
            acted.add((event, str(row.get("data", {}).get("key"))))
        elif event == "claim" and (data := row.get("data", {})).get("reason") in {"release", "release_relaunch", "wait_cycle"}:
            acted.add(("relaunch", data.get("owner")))
        elif event in MERGED | CLOSED:
            finished[ident] = finished[f"ticket:{row.get('repo')}#{row.get('ticket')}"] = row["ts"]
        elif event == "gate_verdict":
            verdicts.add((ident, str(row.get("head"))))
        elif ident and (event in {"ticket_started", "gate_queued", "scope_checked", "fix_sent", "fix_resent"}
                        or (event, row.get("kind")) in (("dropped", "build"), ("launched", "fix"))):
            latest[ident] = row
    build_limit = learned_stuck_limit(rows, "build")
    for ident, row in latest.items():
        if ident.lower() in managed or finished.get(ident, -math.inf) >= row["ts"]:
            continue
        event, head = row["event"], str(row.get("head") or "")
        if row.get("pr"):
            key = f"gate:{row['repo']}#{row['pr']}:{head}"
            if (queue.get("scopeHeads", {}).get(key) or {}).get("refused"):
                action = "scope_to_builder"
            elif key in queue.get("gatedHeads", {}) and (ident, head) not in verdicts:
                action = "regate"
            elif head and (event == "launched" or
                           (event in {"fix_sent", "fix_resent"} and str(row.get("item")) in delivered)):
                key, action = key.replace("gate:", "fix:", 1), "resend"
            else:
                continue
        else:
            key, action = f"{ident}:a{row.get('attempt') or 0}", "relaunch" if event == "dropped" else "resend"
        recorded_events = (action, "resend_no_thread") if row.get("pr") else ("resend", "relaunch", "issue_already_closed")
        recorded_events += ("run_early_end",) if action == "resend" else ()
        if any((kind, key) in acted for kind in recorded_events):
            continue
        step(f"supervisor {action}")
        try:
            if result := recover(action, key, {**row, "stale": now - row["ts"] >= build_limit}, queue):
                journal.emit(result, "supervisor", key=key, **journal.parse_request_id(key))
                if result in ("resend", "regate", "relaunch"):
                    journal.emit("backstop_catch", "supervisor_backstop", action=result, key=key, **journal.parse_request_id(key))
                actions.append({"action": result, "key": key})
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, SystemExit) as exc:
            log(f"supervisor {action} {key} deferred: {exc}")
    if handle_background:
        step("supervisor background")
        actions.extend(handle_background(rows, now))
    return actions
def _recover(q, pulls, action, key, row, snapshot):
    repo, pr, issue = row["repo"], row.get("pr"), row.get("ticket")
    with open(q.TICKETS_CONFIG, encoding="utf-8") as handle:
        settings = json.load(handle)["repos"].get(repo)
    if (not settings or q.kill_switch_on() or q.dispatch_stopped()
            or q.merge_mode(repo.lower(), {"ascend": settings.get("ascend")}) == "ascend"):
        return
    if action == "regate":
        item = q.gate_state(snapshot["gatedHeads"][key])["id"]
        if item in q.queue_live_ids(snapshot) or not q.gate_thread_to_judge(snapshot, key, q.load_receipts()):
            return
        request = argparse.Namespace(pr=f"{repo}#{pr}", config=q.TICKETS_CONFIG, dry_run=False, recovery=(key, item))
        return action if q.cmd_gatekeep(request) else None
    if pr:
        pull, = q.gh_json(f"repos/{repo}/pulls/{pr}", fresh=True)
        if pull["state"] != "open" or pull.get("draft") or pull["head"]["sha"] != row["head"]:
            return
        issue, = q.pr_ticket_refs(pull.get("title"), pull.get("body"), repo)
    current, = q.gh_json(f"repos/{repo}/issues/{issue}")
    stages = {label["name"] for label in current["labels"] if label["name"].startswith("stage:")}
    if current["state"] != "open" or "stage:hold" in stages or (not pr and stages != {"stage:started"}):
        return "issue_already_closed" if not pr and current["state"] == "closed" else None
    if (receipts := q.read_receipts()) is None: raise RuntimeError("dispatch receipts unreadable")
    thread = row.get("thread") if pr and action == "resend" else q.recorded_builder(receipts, repo, issue)
    queued = q.load()
    if pr and action == "resend" and row.get("item") in q.queue_live_ids(queued):
        return
    if not pr:
        prefix = f"ticket:{repo}#{issue}:a"
        attempts = [int(k[len(prefix):]) for k in receipts if k.startswith(prefix) and k[len(prefix):].isdigit()]
        pending = (str(item["args"].get("clientRequestId", "")) for item in queued["items"])
        if max(attempts, default=0) > int(key[len(prefix):]) or any(rid.startswith(prefix) for rid in pending):
            return
        if repo not in pulls:
            pulls[repo] = q.gh_json(f"repos/{repo}/pulls?state=open&per_page=100")
        if any(str(issue) in q.pr_ticket_refs(p.get("title"), p.get("body"), repo) for p in pulls[repo]):
            return
        if not receipts.get(key):
            if action != "relaunch" and not row["stale"]:
                return
            action = "relaunch"
            thread = thread or q.builder_thread_for_issue(repo, issue)
    if not thread and action == "relaunch":
        retry = next((i for i in reversed(queued.get("failed", []))
                      if i["args"].get("clientRequestId") == key and i["tool"] == "t3_thread_launch"), None)
        if retry:
            q.cmd_start(argparse.Namespace(args=json.dumps(retry["args"]), title=retry["title"], priority=retry["priority"],
                                           tool=retry["tool"], action_key=f"supervisor:{key}"), sync_drain=False)
            return action
    if not thread:
        if pr and action == "resend":
            # The PR's fixer thread is gone (archived or reaped). Retrying every pass changed nothing for hours
            # (2026-12-06 CineJar #85, #88); record it once and leave the lane's idle card as the signal.
            return "resend_no_thread"
        raise RuntimeError("no builder thread to resume")
    def enqueue(tool, args):
        q.cmd_start(argparse.Namespace(args=json.dumps(args), title=f"{action} {key}", priority=800, tool=tool,
                                       action_key=f"supervisor:{action + ':' if pr else ''}{key}"), sync_drain=False)

    runner = live_runner(enqueue, status=q.thread_status_or_none)
    if action != "scope_to_builder":
        status = runner.read(thread, status_only=True) if runner else q.thread_status_or_none(thread)
        if status not in q.TERMINAL_STATUSES:
            return
    message = f"Resume ticket {repo}#{issue} using its original brief. Check the current state first."
    if action == "scope_to_builder":
        if not (refused := queued.get("scopeHeads", {}).get(key, {}).get("refused")):
            return
        message = f"Scope check refused {key}. Review the ticket scope. Refusal details: {json.dumps(refused)}"
    if runner:
        runner.send(thread, message)
    else:
        enqueue("t3_thread_send", {"threadId": thread, "message": message})
    return action
def dispatch(q):
    with q.Lock(False, "supervisor.lock") as lock:
        if lock:
            pulls = {}
            def handle_claims(*args):
                with q.Lock(False, "drain.lock") as drained:
                    if not drained:
                        raise RuntimeError("dispatch draining")
                    return _claim_pass(q, pulls, *args)
            args = argparse.Namespace(dry_run=False, thread_ended=on_thread_ended)
            return q.cmd_dispatch(args, supervise=lambda: pass_once(
                q.path("queue.json"), lambda *args: _recover(q, pulls, *args), log=q.log,
                handle_claims=handle_claims, handle_background=lambda rows, now: _background_pass(q, rows, now),
                handle_waits=partial(wait_graph.tick, q, pulls), step=partial(setattr, args, "dispatch_step")))
def _ask_item(row, now):
    data, ev = (row.get("data") if isinstance(row.get("data"), dict) else {}), row["event"]
    if ev == "merge_held":
        repo, pr = row.get("repo"), row.get("pr")
        return {"subject": f"merge_hold:{repo}#{pr}", "category": "merge_hold", "title": f"Merge hold for {repo}#{pr}: {data.get('reason') or 'held'}",
                "default": "hold", "deadline": now + 86400, "options": ["merge", "hold", "close"]}
    if ev != "approval_wait_started" or str(data.get("owner") or "").lower() != "shyam": return None
    wait = data.get("wait_id") or row.get("item") or "approval"
    return {"subject": str(wait), "category": "merge_hold", "title": f"Approval wait {wait}", "default": "hold",
            "deadline": now + 86400, "options": ["approve", "hold", "close"]}
def _blank(): return {"merged": False, "closed": False, "ready": False, "fix_head": None, "fix_count": 0, "last_progress": None, "stuck_reported": False}
def _apply(mem, row):
    ev = row["event"]
    if ev in MERGED: mem["merged"] = True
    if ev in CLOSED: mem["closed"] = True
    if ev in READY: mem["ready"] = True
    if ev in START: mem["ready"] = False
    if ev in PROGRESS: mem["last_progress"] = float(row["ts"])
    if ev == "fix_sent":
        head = row.get("head") if isinstance(row.get("head"), str) else None
        if head and head == mem.get("fix_head"): mem["fix_count"] = int(mem.get("fix_count") or 0) + 1
        else: mem["fix_head"], mem["fix_count"] = head, (1 if head else 0); mem["stuck_reported"] = False
    elif ev in PROGRESS: mem["fix_head"], mem["fix_count"] = None, 0; mem["stuck_reported"] = False
def next_steps(rows, *, now=None, enqueue=None, stuck_limit=None, free_capacity=0, history=None, memory=None):
    now = time.time() if now is None else float(now)
    enqueue = decision_queue.enqueue if enqueue is None else enqueue
    limit = learned_stuck_limit(history or rows) if stuck_limit is None else float(stuck_limit)
    mem, by, order = (memory if isinstance(memory, dict) else {}), {}, []
    for row in rows:
        if not _valid(row): continue
        key = subject(row)
        if key is None: continue
        if key not in by: by[key] = []; order.append(key)
        by[key].append(row)
    for key in order:
        cur = mem.setdefault(key, _blank())
        for r in by[key]: _apply(cur, r)
    for key, cur in list(mem.items()):
        if key in by or cur.get("last_progress") is None or cur.get("stuck_reported"): continue
        if now - float(cur["last_progress"]) >= limit and not (cur.get("merged") or cur.get("closed")): order.append(key)
    out = []
    for key in order:
        cur, decision = mem[key], "nothing"
        if cur.get("merged") and cur.get("closed"): decision = "done"
        else:
            for r in by.get(key, []):
                if r["event"] in ASK and (ask := _ask_item(r, now)) and enqueue(ask, now=now).get("status") != "duplicate":
                    decision = "blocked_on_shyam"
            if decision != "blocked_on_shyam" and (not cur.get("stuck_reported")) and (int(cur.get("fix_count") or 0) >= REPEAT_STUCK or (
                cur.get("last_progress") is not None and now - float(cur["last_progress"]) >= limit
                and not (cur.get("merged") or cur.get("closed")))):
                decision = "stuck"; cur["stuck_reported"] = True
            elif decision != "blocked_on_shyam" and free_capacity > 0 and cur.get("ready"): decision = "next"
        out.append({"subject": key, "decision": decision})
        if decision == "done": mem.pop(key, None)
    return out
def read_since(state=None, now=None):
    state, files = dict(state or {}), dict((state or {}).get("files") or {})
    now = time.time() if now is None else float(now)
    rows, unreadable = [], 0
    for path in sorted({journal.journal_path(now - time.gmtime(now).tm_mday * 86400), journal.journal_path(now)}):
        name = os.path.basename(path)
        if not MONTH.match(name): continue
        offset = int(files.get(name) or 0)
        try:
            with open(path, "rb") as fh: fh.seek(offset); data = fh.read()
        except FileNotFoundError: continue
        except OSError: unreadable += 1; continue
        cut = data.rfind(b"\n") + 1
        for line in data[:cut].split(b"\n")[:-1]:
            if not line.strip(): continue
            try: row = json.loads(line.decode("utf-8"))
            except (ValueError, UnicodeDecodeError): unreadable += 1; continue
            if not _valid(row): unreadable += 1; continue
            rows.append(row)
        files[name] = offset + cut
    subjects = {str(k): dict(v) for k, v in (state.get("subjects") or {}).items() if isinstance(v, dict)}
    return rows, unreadable, {"files": files, "unreadable": int(state.get("unreadable") or 0) + unreadable, "subjects": subjects}
def load_state(path=None):
    path, empty = cursor_path(path), {"files": {}, "unreadable": 0, "subjects": {}}
    if not os.path.exists(path): return empty
    try:
        with open(path, encoding="utf-8") as fh: data = json.load(fh)
        if not isinstance(data, dict): raise ValueError("not an object")
    except (OSError, ValueError) as exc: raise RuntimeError(f"supervisor: cursor unreadable: {exc}") from None
    files = data.get("files") if isinstance(data.get("files"), dict) else {}
    subjects = {str(k): dict(v) for k, v in (data.get("subjects") or {}).items() if isinstance(v, dict)}
    return {"files": {str(k): int(v) for k, v in files.items() if _finite(v) and int(v) >= 0},
            "unreadable": int(data["unreadable"]) if _finite(data.get("unreadable")) else 0, "subjects": subjects}
def save_state(state, path=None):
    path = cursor_path(path)
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, sort_keys=True, indent=2); fh.write("\n"); fh.flush(); os.fsync(fh.fileno())
    os.replace(tmp, path)
def run_once(*, path=None, now=None, free_capacity=0, stuck_limit=None):
    cpath = cursor_path(path)
    os.makedirs(os.path.dirname(os.path.abspath(cpath)) or ".", exist_ok=True)
    fd = os.open(cpath + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX); state = load_state(cpath)
        rows, unreadable, new_state = read_since(state, now=now)
        decisions = next_steps(rows, now=now, stuck_limit=stuck_limit, free_capacity=free_capacity,
                               history=list(journal.recent_rows(now)), memory=new_state["subjects"]); save_state(new_state, cpath)
    finally: os.close(fd)
    return decisions, unreadable
def main(argv=None):
    p = argparse.ArgumentParser(); p.add_argument("--once", action="store_true"); p.add_argument("--cursor", default=None)
    p.add_argument("--dispatch", action="store_true"); p.add_argument("--now", type=float, default=None); p.add_argument("--capacity", type=int, default=0); p.add_argument("--stuck-limit", type=float, default=None); a = p.parse_args(argv)
    if a.dispatch:
        if os.getpgrp() != os.getpid():
            os.setpgid(0, 0)
        return dispatch(argparse.Namespace(**runpy.run_path(os.path.join(_BIN, "coordq")))) or 0
    if not a.once: p.error("choose --once or --dispatch")
    if a.capacity < 0 or (a.now is not None and not _finite(a.now)) or (a.stuck_limit is not None and (not _finite(a.stuck_limit) or a.stuck_limit < 0)):
        print("supervisor: invalid numeric option", file=sys.stderr); return 2
    try: decisions, unreadable = run_once(path=a.cursor, now=a.now, free_capacity=a.capacity, stuck_limit=a.stuck_limit)
    except RuntimeError as exc: print(exc, file=sys.stderr); return 1
    if not (actionable := [d for d in decisions if d["decision"] != "nothing"]): return 0
    print(json.dumps({"decisions": actionable, "unreadable": unreadable}, sort_keys=True)); return 0
if __name__ == "__main__": sys.exit(main())
