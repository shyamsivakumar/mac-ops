import json
import os
import re
import subprocess
import time
from datetime import datetime as local_datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from lane_driver import (
        ApiBudgetExhausted, CFG, COORDQ, DRY, LANE_CALLER, LANE_REPOS, MERGE_REPOS, PATHS,
        _check_cancelled, gate_policy, gh_gateway, item_boundary, journal, last_reply, model_list, orb_bridge, orb_dispatch, pr_action_skip, read_json,
        require_api_budget, run, stall_receipts, t3,
    )
    from lane_driver import DECISIONS_PATH, LIVE_THREAD_STATUSES, alarms, journal_event


def settle_dead_run(thread_id, ledger=None):
    if DRY:
        return False
    runner = orb_dispatch.live_runner(t3, require_explicit_flag=True)
    try:
        receipt = (runner.settle(thread_id) if runner is not None
                   else t3("t3_thread_organize", {"threadId": thread_id, "action": "settle"}))
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        parts = [getattr(exc, "output", None), getattr(exc, "stderr", None)]
        reason = " ".join(part.decode(errors="replace") if isinstance(part, bytes) else part
                          for part in parts if part) or str(exc)
        print(f"DEAD {thread_id}: settle failed: {' '.join(reason.split())}; left for the next pass")
        return False
    if ledger is not None:
        confirmed = isinstance(receipt, dict) and type(receipt.get("sequence")) is int
        if not confirmed and not (orb_bridge.on() and orb_bridge.is_amp_thread(thread_id)):
            return False
        ledger[f"ticket-settled:{thread_id}"] = "settled"
    return True


IDLE_SETTLE_AFTER_SECS = 900
IDLE_SETTLE_UNTIL_SECS = 3600
IDLE_SETTLE_PER_PASS = 25


def idle_completed_threads(immediate=(), statuses=("completed",)):
    now = time.time()
    found = []
    cursor = None
    while True:
        args = {"allProjects": True, "statuses": list(statuses), "settled": False, "limit": 100}
        if cursor is not None:
            args["cursor"] = cursor
        page = t3("t3_thread_list", args)
        if not isinstance(page, dict) or not isinstance(page.get("threads"), list):
            print("IDLE-SETTLE refused: invalid thread list")
            return []
        for thread in page["threads"]:
            if not isinstance(thread, dict):
                continue
            held = thread.get("pinned") or thread.get("blockedOnThreadWait") or thread.get("pendingBackgroundTasks")
            if held or re.search(r"ascend|herdr|coordinator", str(thread.get("title") or ""), re.I):
                continue
            if thread.get("threadId") in immediate:
                found.append(thread)
            elif statuses == ("completed",) and isinstance(thread.get("updatedAt"), str):
                idle = now - local_datetime.fromisoformat(thread["updatedAt"].replace("Z", "+00:00")).timestamp()
                if IDLE_SETTLE_AFTER_SECS <= idle <= IDLE_SETTLE_UNTIL_SECS:
                    found.append(thread)
        cursor = page.get("nextCursor")
        if cursor is None:
            return found


def settle_idle_completed(ledger):
    runner = orb_dispatch.live_runner(lambda tool, args, **_: t3(tool, args), require_explicit_flag=True)
    receipts = stall_receipts()
    owned = {}
    for key, thread in receipts.items():
        match = re.fullmatch(r"(ticket|gate|vote|regate|review|prereview|fix|check|continue|prereview-fix):([^#:\s]+)#\d+(?::[^:\s]+)*", key)
        if match and isinstance(thread, str) and (orb_bridge.is_amp_thread(thread) or receipts.get(f"model:{thread}")):
            kind, repo = match.groups()
            if repo in CFG and gate_policy.merge_mode(repo, {"ascend": CFG[repo].get("ascend")}) != "ascend":
                owned[thread] = (kind, key)
    amp_on = orb_bridge.on() and not DRY
    saved_gates = {thread for thread, row in (orb_bridge.registry()[1] if amp_on else {}).items()
                   if isinstance(row, dict) and row.get("gateReport")}
    native = idle_completed_threads(owned)
    if owned and not DRY:
        native += idle_completed_threads(owned, ("failed", "interrupted"))
    terminal = ("completed", "failed", "interrupted")
    orbs = orb_bridge.registry()[1] if amp_on else {}
    amp = [{"threadId": thread} for thread, info in orbs.items()
           if thread in owned and isinstance(info, dict) and info.get("state") in terminal]
    verdicts = {key.split(":")[1] for key in ledger if key.startswith("journal-verdict:")}
    builder_ids = {v for k, v in receipts.items() if k.startswith("ticket:") and isinstance(v, str)}
    archive = []
    settled_count = 0
    for thread in native + amp:
        _check_cancelled()
        thread_id = thread.get("threadId")
        is_amp = orb_bridge.is_amp_thread(thread_id)
        if thread_id in builder_ids and not is_amp and not thread.get("pullRequests"):
            print(f"IDLE-SETTLE {thread_id}: skip, builder ended without PR")
            continue
        if thread_id in builder_ids and not is_amp and any(
            isinstance(pr, dict) and pr.get("repository") in PATHS for pr in thread.get("pullRequests") or []
        ):
            continue
        if DRY or not thread_id or thread.get("settled") or f"thread_archived:{thread_id}" in ledger:
            continue
        if thread_id in owned:
            kind, key = owned[thread_id]
            head = orb_bridge.gate_head("gate:" + key.split(":", 1)[1]) if kind in {"gate", "vote", "regate"} else ""
            if head is None:
                continue
            try:
                if runner is not None:
                    result = runner.read_for_settlement(thread_id, head)
                else:
                    result = orb_bridge.read_thread(thread_id, head, timeout=10) if is_amp else t3("t3_thread_read", {"threadId": thread_id, "limit": 1})
                run = result.get("thread") if isinstance(result, dict) else None
                if (not isinstance(run, dict) or run.get("status") not in terminal or run.get("activeRunId")
                        or run.get("pendingRequestCount") or run.get("pinned") or run.get("pendingBackgroundTasks")
                        or run.get("blockedOnThreadWait") or run.get("settled") or str(run.get("branch") or "").startswith("herdr/")):
                    continue
                run_id = run.get("latestRunId") or run["status"]
                report = next((item["text"] for item in (result.get("items") or []) if isinstance(item, dict)
                               and item.get("type") == "assistant_message" and isinstance(item.get("text"), str)
                               and item.get("runId", run_id) == run_id), "")
                receipt = f"finished-thread:{thread_id}"
                if head and thread_id not in saved_gates:
                    valid = orb_bridge.verdict_checks_head(report, head)
                    if valid and is_amp:
                        info = orbs[thread_id]
                        orb_bridge.remember(thread_id, info.get("projectId"), info.get("title"), "completed", gate_report=report, wait=1)
                    if thread_id not in verdicts and ledger.get(receipt) != run_id:
                        if valid or run["status"] != "completed":
                            ledger[receipt] = run_id
                        continue
                if not head and not (report or run.get("error") or run.get("pullRequests") or run["status"] != "completed"):
                    continue
            except (subprocess.SubprocessError, OSError, orb_bridge.orb.OrbError) as exc:
                print(f"IDLE-SETTLE {thread_id}: {exc}; left for the next pass")
                continue
            if is_amp:
                archive.append(thread_id)
                continue
        else:
            if settled_count >= IDLE_SETTLE_PER_PASS:
                continue
            settled_count += 1
        print(f"IDLE-SETTLE {thread_id}: completed and idle, settle")
        with item_boundary("t3", thread_id, ledger):
            reply = (runner.settle(thread_id) if runner is not None
                     else t3("t3_thread_organize", {"threadId": thread_id, "action": "settle"}))
            if not (isinstance(reply, dict) and "sequence" in reply):
                print(f"IDLE-SETTLE {thread_id}: refused ({str(reply)[:160]}); left for the next pass")
    _check_cancelled()
    if archive:
        archived = (runner.archive_idle_threads(archive) if runner is not None
                    else orb_bridge.archive_amp_thread(archive))
        for thread_id in archived:
            if journal.emit("thread_archived", "lane", thread=thread_id):
                ledger[f"thread_archived:{thread_id}"] = "archived"


def dead_run_model(thread, limit_failure):
    """The build entry a dead run relaunches on, or None when every builder is blocked.

    The configured build order decides, whatever the thread ran on. A run
    that died on a usage limit names its own builder as out, so the
    relaunch skips it."""
    blocked = model_list.blocked_identities()
    if limit_failure:
        own = {"instanceId": thread.get("providerInstanceId"), "model": thread.get("model")}
        blocked = blocked | model_list.selection_identities(own)
    allow = (
        (lambda e: orb_bridge.supports_selection(model_list.selection_for(e, "worker"), list_name="build"))
        if orb_bridge.on() else None
    )
    chosen = model_list.first_available("build", None, blocked, allow=allow)
    return model_list.selection_for(chosen, "worker") if chosen else None


def dead_reference(repo, number):
    """Return the issue or pull request one number names, or none.

    A number that names nothing returns none, so a stale `#12` in a title
    does not stop the pass. A read that fails raises: a thread is never
    settled or flagged on a state the driver could not see."""
    require_api_budget()
    result = gh_gateway.run(["gh", "api", f"repos/{repo}/issues/{number}"],
                            timeout=120, caller_name=LANE_CALLER)
    if result.returncode:
        output = result.stdout + result.stderr
        if "HTTP 404" in output or "Not Found" in output:
            return None
        first = output.strip().splitlines()
        raise RuntimeError(
            f"{repo}#{number}: {first[0] if first else result.returncode}")
    data = json.loads(result.stdout)
    pull = data.get("pull_request") if isinstance(data, dict) else None
    return {"kind": "pr" if isinstance(pull, dict) else "issue",
            "state": str((data or {}).get("state") or "").lower(),
            "merged": bool(isinstance(pull, dict) and pull.get("merged_at"))}


DEAD_PR_PAGE = 50


def dead_ticket_prs(repo, number):
    """Return the pull requests whose body names one ticket, and whether that list was cut short.

    A ticket key names an issue, and the pull requests that name it say
    whether the work landed. A full page is not a complete list: a ticket
    with more than a page of pull requests has an open one the read did not
    return, so the caller cannot settle on it."""
    require_api_budget()
    result = gh_gateway.run(["gh", "pr", "list", "-R", repo, "--state", "all",
                             "--limit", str(DEAD_PR_PAGE), "--search", f"#{number} in:body",
                             "--json", "number,state,mergedAt,body"], timeout=120,
                            fresh=True, caller_name=LANE_CALLER)
    if result.returncode:
        first = (result.stdout + result.stderr).strip().splitlines()
        raise RuntimeError(
            f"{repo}#{number} pull requests: {first[0] if first else result.returncode}")
    rows = [row for row in json.loads(result.stdout or "[]") if isinstance(row, dict)]
    return ([row for row in rows if re.search(rf"#{number}\b", row.get("body") or "")],
            len(rows) >= DEAD_PR_PAGE)


def dead_ticket_numbers(repo, token):
    """Return the issues whose title names one ticket key.

    A ticket key (`MO-1058`) is the ticket tool's name for an issue, not the
    issue number, so the issue is found by its key in the title. Closed
    issues count: finished work is what settles a thread."""
    require_api_budget()
    result = gh_gateway.run(["gh", "issue", "list", "-R", repo, "--state", "all",
                             "--limit", "10", "--search", f"{token} in:title",
                             "--json", "number,title"], timeout=120,
                            fresh=True, caller_name=LANE_CALLER)
    if result.returncode:
        first = (result.stdout + result.stderr).strip().splitlines()
        raise RuntimeError(f"{repo} {token}: {first[0] if first else result.returncode}")
    rows = json.loads(result.stdout or "[]")
    return [int(row["number"]) for row in rows if isinstance(row, dict)
            and re.search(rf"\b{re.escape(token)}\b", row.get("title") or "", re.I)]


def dead_reference_outcome(repo, number):
    """Return (settle, note) for one number a dead thread names.

    A pull request that is merged or closed settles the thread, and an open
    pull request is unfinished work that keeps it. An issue is settled only
    after the pull requests that name it are read: an issue can close before
    its pull request lands, and an open pull request is unfinished work even
    then. A list that was cut short settles nothing: the unseen pull request
    could be the open one."""
    found = dead_reference(repo, number)
    if not found:
        return False, ""
    if found["kind"] == "pr":
        if found["state"] == "closed":
            return True, f"PR {repo}#{number} {'merged' if found['merged'] else 'closed'}"
        return False, f"PR {repo}#{number} is open"
    linked, truncated = dead_ticket_prs(repo, number)
    open_note, landed_note = "", ""
    for pr in linked:
        state = str(pr.get("state") or "").upper()
        if state == "OPEN":
            open_note = open_note or f"PR {repo}#{pr.get('number')} is open"
        elif state in {"MERGED", "CLOSED"}:
            landed_note = landed_note or (
                f"PR {repo}#{pr.get('number')} {'merged' if state == 'MERGED' or pr.get('mergedAt') else 'closed'}")
    if open_note:
        return False, open_note
    if truncated:
        return False, (f"issue {repo}#{number} names more pull requests than one read returns, "
                       "so an unseen open one cannot be ruled out")
    if found["state"] == "closed":
        return True, f"issue {repo}#{number} closed"
    if landed_note:
        return True, landed_note
    return False, f"issue {repo}#{number} is open"


def dead_run_outcome(repo, title, thread):
    """Return (settle, note) for a dead thread that has no ticket receipt.

    The thread's work is named by its linked pull requests and its title: a
    pull request number (`#12`) or a ticket key (`MO-1058`, which maps to a
    repository through the ticket config). The thread settles only when all
    of that work has finished."""
    references = [(repo, pr.get("number")) for pr in thread.get("pullRequests") or []
                  if pr.get("repository") == repo and pr.get("number")]
    references += [(repo, int(number)) for number in re.findall(r"#(\d+)\b", title)]
    keys = {str(cfg.get("key") or "").lower(): name for name, cfg in CFG.items()
            if isinstance(cfg, dict) and cfg.get("key")}
    for key, number in re.findall(r"\b([A-Za-z][A-Za-z0-9]{1,7})-(\d+)\b", title):
        if key.lower() in keys:
            references += [(keys[key.lower()], found)
                           for found in dead_ticket_numbers(keys[key.lower()], f"{key.upper()}-{number}")]
    settled_note, open_note = "", ""
    for ref_repo, number in dict.fromkeys(references):
        settle, note = dead_reference_outcome(ref_repo, number)
        if settle:
            settled_note = settled_note or note
        else:
            open_note = open_note or note
    if open_note:
        return False, open_note
    if settled_note:
        return True, settled_note
    return False, "no pull request or ticket in the title"


DEAD_REVIEW_TITLE = re.compile(r"\b[A-Za-z][A-Za-z0-9]{1,7}-\d+ review #(\d+) ([0-9a-f]{8})\b")
DEAD_TICKET_TITLE = re.compile(r"^([A-Za-z][A-Za-z0-9]{1,7}-\d+) \u00b7")


def dead_pr_head(repo, number):
    require_api_budget()
    result = gh_gateway.run(["gh", "api", f"repos/{repo}/pulls/{number}", "--jq", ".head.sha"],
                            timeout=120, caller_name=LANE_CALLER)
    if result.returncode:
        first = (result.stdout + result.stderr).strip().splitlines()
        raise RuntimeError(f"{repo}#{number}: {first[0] if first else result.returncode}")
    return result.stdout.strip()


def project_threads(project_id):
    threads, cursor = [], None
    while True:
        args = {"projectId": project_id, "limit": 100}
        if cursor is not None:
            args["cursor"] = cursor
        page = t3("t3_thread_list", args)
        threads.extend(page.get("threads") or [])
        cursor = page.get("nextCursor")
        if cursor is None:
            return threads


def dead_superseded(repo, thread, siblings):
    """Return why a dead thread was overtaken (head moved, newer thread), or an empty string."""
    title = thread.get("title") or ""
    review = DEAD_REVIEW_TITLE.search(title)
    if review:
        number, sha = review.groups()
        head = dead_pr_head(repo, number)
        if not head.startswith(sha):
            return f"PR {repo}#{number} head moved to {head[:8]}"
        covers = lambda other: f"review #{number} {sha}" in other
    else:
        ticket = DEAD_TICKET_TITLE.match(title)
        if not ticket:
            return ""
        covers = lambda other: other.startswith(ticket.group(1) + " ")
    for other in siblings:
        if (other.get("threadId") != thread.get("threadId")
                and (other.get("createdAt") or "") > (thread.get("createdAt") or "")
                and covers(other.get("title") or "")):
            return "a newer thread covers it"
    return ""


FAILING_REPLY_RE = re.compile(r"\b(builder check:\s*fail|check failed|tests? failed|selftest failed|failing check)\b", re.I)


def _proof_matches_head(path, head):
    ev_root = os.path.join(path, "evidence")
    if not os.path.isdir(ev_root):
        return False
    targets = [head.lower()]
    try:
        changed = [p.strip() for p in run(["git", "-C", path, "diff", "--name-only", "HEAD^..HEAD"]).splitlines() if p.strip()]
        if len(changed) == 1 and changed[0].startswith("evidence/") and changed[0].endswith("/check-proof.md"):
            parent = run(["git", "-C", path, "rev-parse", "HEAD^"]).strip().lower()
            if parent:
                targets.append(parent)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        pass
    for root, _, files in os.walk(ev_root):
        if "check-proof.md" not in files:
            continue
        try:
            text = open(os.path.join(root, "check-proof.md"), encoding="utf-8", errors="ignore").read().lower()
        except OSError:
            continue
        if (re.search(r"^run result:\s*pass(?:ed)?\b", text, re.I | re.M)
                and any(re.search(rf"^checked commit:\s*`?{re.escape(t[:8])}", text, re.I | re.M) for t in targets if len(t) >= 7)):
            return True
    return False


def passing_local_commit(path, reply):
    try:
        if int(run(["git", "-C", path, "rev-list", "--count", "origin/main..HEAD"]).strip()) <= 0:
            return False
        head = run(["git", "-C", path, "rev-parse", "HEAD"]).strip().lower()
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError, ValueError):
        return False
    if not head:
        return False
    text = reply if isinstance(reply, str) else ""
    checks = re.findall(r"builder check:\s*(pass|fail)(?:\s+([0-9a-f]{7,40}))?", text, re.I)
    if checks:
        verdict, sha = checks[-1][0].lower(), (checks[-1][1] or "").lower()
        if verdict != "pass":
            return False
        if sha and head.startswith(sha):
            return True
    elif FAILING_REPLY_RE.search(text):
        return False
    if _proof_matches_head(path, head):
        return True
    return not text.strip()


def strip_continue_prefix(title):
    cleaned = (title or "").strip()
    while True:
        updated = re.sub(r"^Continue\s+\S+#\d+(?:\s*:\s*|\s*$)", "", cleaned, count=1, flags=re.I)
        if updated == cleaned:
            return cleaned
        cleaned = updated.strip()


def recover_dead_runs(ledger, repos=None):
    owner_board = alarms.board_for(DECISIONS_PATH, "dead-run-MO-0")
    def report_pr_problem(repo, thread_id, reason, now=None):
        key = f"dead-pr:{thread_id}"
        report = ledger.get(key, {})
        at = report.get("at") or now
        if not report:
            print(f"DEAD {thread_id}: coordinator needed, {reason}")
            journal_event("dead_run_reported", repo, None, None, thread=thread_id, reason=reason)
        if not DRY:
            item = {"id": f"dead-run-{thread_id}", "owner": alarms.OWNER_SESSION, "group": "Coordinator",
                    "kind": "action", "title": f"Dead run {thread_id}: {reason}"}
            published = report.get("published") or alarms.board_update(
                owner_board, item["id"], "raise", item, create=True,
            ) == "wrote"
            ledger[key] = {"repo": repo, "at": at, "published": published}
        return at

    if repos is None: settle_idle_completed(ledger)
    receipts = stall_receipts()
    relaunched_paths = set()
    repos = [r for r in (dict.fromkeys(list(LANE_REPOS) + list(MERGE_REPOS)) if repos is None else repos) if r in CFG and r in PATHS]
    for repo in repos:
        project_id = CFG[repo]["projectId"]
        threads = []
        cursor = None
        while True:
            args = {"projectId": project_id, "statuses": ["failed", "interrupted"], "settled": False, "limit": 100}
            if cursor is not None:
                args["cursor"] = cursor
            page = t3("t3_thread_list", args)
            if not isinstance(page, dict) or not isinstance(page.get("threads"), list):
                print(f"DEAD {repo}: refused, invalid thread list")
                threads = None
                break
            threads.extend(page["threads"])
            cursor = page.get("nextCursor")
            if cursor is None:
                break
        if threads is None:
            continue
        completed_ids = set()
        repo_receipts = {v: k for k, v in receipts.items() if isinstance(k, str) and k.startswith(f"ticket:{repo}#")}
        if repo_receipts:
            seen_ids = {t.get("threadId") for t in threads if isinstance(t, dict)}
            cursor = None
            while True:
                args = {"projectId": project_id, "statuses": ["completed"], "settled": False, "limit": 100}
                if cursor is not None:
                    args["cursor"] = cursor
                page = t3("t3_thread_list", args)
                if not isinstance(page, dict) or not isinstance(page.get("threads"), list):
                    print(f"NO-PR {repo}: refused, invalid completed thread list")
                    break
                for item in page["threads"]:
                    tid = item.get("threadId") if isinstance(item, dict) else None
                    if tid and tid in repo_receipts and tid not in seen_ids:
                        threads.append(item); completed_ids.add(tid); seen_ids.add(tid)
                cursor = page.get("nextCursor")
                if cursor is None:
                    break
        siblings = project_threads(project_id) if threads else []
        for thread in threads:
            if not isinstance(thread, dict):
                print(f"DEAD {repo}: refused, invalid thread record")
                continue
            thread_id = thread.get("threadId")
            if not thread_id or thread.get("settled") or ledger.get(f"ticket-settled:{thread_id}"):
                continue
            is_completed = thread_id in completed_ids
            title = thread.get("title") or ""
            if "ascend" in title.lower():
                print(f"DEAD {thread_id}: coordinator needed, Ascend excluded")
                continue
            receipt_key = next((key for key, value in receipts.items() if value == thread_id and key.startswith(f"ticket:{repo}#")), "")
            if not receipt_key:
                # A thread with no receipt is settled once its work has
                # finished, and otherwise flagged for the coordinator once.
                # The ledger note is the driver's record of that one report.
                previous = ledger.get(f"dead-run:{thread_id}")
                if previous and not any(pr.get("state") in {"closed", "merged"} for pr in thread.get("pullRequests") or []):
                    continue
                try:
                    note = dead_superseded(repo, thread, siblings)
                    settle = bool(note)
                    if not settle:
                        settle, note = dead_run_outcome(repo, title, thread)
                except ApiBudgetExhausted:
                    raise
                except (RuntimeError, ValueError, subprocess.TimeoutExpired):
                    report_pr_problem(repo, thread_id, f"state unread for {repo}")
                    continue
                if previous or f"dead-pr:{thread_id}" in ledger:
                    if settle:
                        settle_dead_run(thread_id, ledger)
                    continue
                day = time.strftime("%Y-%m-%d")
                if not settle:
                    print(f"DEAD {thread_id}: coordinator needed, {note}; flagged once (model {thread.get('model')})")
                    ledger[f"dead-run:{thread_id}"] = f"flagged {day}: {note}"
                    continue
                print(f"DEAD {thread_id}: settle, {note} (model {thread.get('model')})")
                if DRY or settle_dead_run(thread_id):
                    ledger[f"dead-run:{thread_id}"] = f"settled {day}: {note}"
                continue
            work_match = re.match(rf"ticket:{re.escape(repo)}#(\d+)(?::a\d+)?$", receipt_key)
            if not work_match:
                print(f"DEAD {thread_id}: coordinator needed, invalid ticket receipt")
                continue
            ticket = int(work_match.group(1))
            work_key = receipt_key.rsplit(":a", 1)[0]
            full_thread = t3("t3_thread_read", {"threadId": thread_id, "limit": 1}).get("thread") or thread
            if full_thread.get("settled") or full_thread.get("status") in LIVE_THREAD_STATUSES:
                continue
            attached = {}
            for info in (thread, full_thread):
                for pr in [info.get("linkedPullRequest"), *(info.get("pullRequests") or [])]:
                    if isinstance(pr, dict):
                        key = (pr.get("repository"), pr.get("number"))
                        attached[key] = {**pr, **attached.get(key, {})}
            if any(target != repo or not number for target, number in attached):
                continue
            reply = last_reply(thread_id)
            moved = False
            if not attached:
                issue = read_json(["gh", "issue", "view", str(ticket), "-R", repo, "--json", "state"])
                if is_completed and (not isinstance(issue, dict) or not issue.get("state")):
                    print(f"NO-PR {thread_id}: skip, issue state unreadable"); continue
                moved = issue.get("state") == "CLOSED"
            if is_completed and not attached:
                try:
                    linked, truncated = dead_ticket_prs(repo, ticket)
                except ApiBudgetExhausted:
                    raise
                except (RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
                    print(f"NO-PR {thread_id}: skip, PR lookup failed ({exc})"); continue
                if truncated or any(str(p.get("state") or "").upper() == "OPEN" for p in linked):
                    continue
                if any(str(p.get("state") or "").upper() == "MERGED" or p.get("mergedAt") for p in linked):
                    moved = True
            comparable_open = False
            unknown_open_pr = False
            protected_pr = False
            for pr in attached.values():
                current_pr, skip = pr_action_skip(repo, pr["number"])
                state = current_pr.get("state")
                if state in ("CLOSED", "MERGED"):
                    continue
                if state != "OPEN" or skip:
                    if state == "OPEN" and all(isinstance(current_pr.get(f), str) and current_pr[f]
                                                   for f in ("headRefName", "baseRefName")):
                        print(skip)
                    else:
                        report_pr_problem(repo, thread_id, f"state unread for PR {repo}#{pr['number']}")
                    protected_pr = True
                    break
                recorded_head = pr.get("headRefOid") or pr.get("headSha")
                if not recorded_head:
                    heads = re.findall(r"\b(?:head|commit)(?:\s+sha)?\s*[:= ]\s*([0-9a-f]{7,40})\b", reply, re.I)
                    recorded_head = heads[-1] if heads else None
                current_head = current_pr.get("headRefOid")
                if (re.fullmatch(r"[0-9a-fA-F]{7,40}", str(recorded_head))
                        and re.fullmatch(r"[0-9a-fA-F]{40}", str(current_head))):
                    comparable_open = True
                    moved |= not current_head.lower().startswith(recorded_head.lower())
                else:
                    unknown_open_pr = True
            if protected_pr:
                continue
            if attached and not (unknown_open_pr or comparable_open):
                settle_dead_run(thread_id, ledger)
                continue
            if attached and is_completed:
                continue
            if unknown_open_pr:
                at = report_pr_problem(repo, thread_id, "open PR head cannot be compared", time.time())
                if not comparable_open and time.time() - at >= 24 * 3600:
                    settle_dead_run(thread_id, ledger)
                continue
            if not DRY and comparable_open and f"dead-pr:{thread_id}" in ledger:
                alarms.board_update(owner_board, f"dead-run-{thread_id}", "remove", create=True)
            attempt = re.search(r":a(\d+)$", receipt_key)
            attempt_num = int(attempt.group(1)) if attempt else 0
            live = []
            cursor = None
            while True:
                args = {"projectId": project_id, "statuses": ["preparing", "queued", "starting", "running", "waiting"], "limit": 100}
                if cursor is not None:
                    args["cursor"] = cursor
                page = t3("t3_thread_list", args)
                if not isinstance(page, dict) or not isinstance(page.get("threads"), list):
                    live = None
                    break
                live.extend(page["threads"])
                cursor = page.get("nextCursor")
                if cursor is None:
                    break
            if live is None:
                print(f"DEAD {thread_id}: coordinator needed, invalid live-thread list")
                continue
            newer_threads = {value for key, value in receipts.items() if key.startswith(work_key + ":a") and (m := re.search(r":a(\d+)$", key)) and int(m.group(1)) > attempt_num}
            same_ticket_threads = {v for k, v in receipts.items() if k == work_key or k.startswith(work_key + ":a")}
            if any(t.get("threadId") in newer_threads for t in live if isinstance(t, dict)) or (is_completed and newer_threads):
                moved = True
            if moved:
                print(f"DEAD {thread_id}: settle, work moved on")
                if not DRY:
                    settle_dead_run(thread_id)
                continue
            if CFG.get(repo, {}).get("builtBy") == "harness":
                if not ledger.get(f"dead-relaunch-harness:{thread_id}"):
                    print(f"{'NO-PR' if is_completed else 'DEAD'} {thread_id}: skip, {repo} is built only by the Harness tab")
                    if not DRY:
                        ledger[f"dead-relaunch-harness:{thread_id}"] = "harness-only"
                continue
            if ledger.get(f"dead-relaunch-refused:{thread_id}"):
                continue
            if is_completed and any(t.get("threadId") in same_ticket_threads for t in live if isinstance(t, dict)):
                print(f"NO-PR {thread_id}: skip, builder already live for {work_key}"); continue
            failure = reply.lower()
            own_identities = model_list.selection_identities(
                {"instanceId": full_thread.get("providerInstanceId"), "model": full_thread.get("model")}, "build"
            )
            limit_failure = any(
                term in failure for term in (
                    "rate limit", "spend limit", "quota", "individual spend",
                    "overloaded", "service_overloaded", "rate_limit",
                )
            ) or bool(own_identities & model_list.blocked_identities())
            day = time.strftime("%Y-%m-%d")
            count_key = f"dead-relaunch:{day}:{work_key}"
            count = int(ledger.get(count_key, 0))
            if ledger.get(f"dead-relaunch-thread:{thread_id}"):
                print(f"DEAD {thread_id}: settle, relaunch already queued")
                if not DRY:
                    settle_dead_run(thread_id)
                continue
            model = dead_run_model(full_thread, limit_failure)
            if model is None:
                print(f"DEAD {thread_id}: coordinator needed, every builder is blocked")
                continue
            if count >= 2:
                print(f"DEAD {thread_id}: coordinator needed, daily relaunch limit reached")
                continue
            path = full_thread.get("worktreePath")
            if not path:
                print(f"DEAD {thread_id}: coordinator needed, no worktree")
                continue
            worktrees = run(["git", "-C", "/Users/shyamsivakumar/Code/" + PATHS[repo],
                             "worktree", "list", "--porcelain"])
            if not any(line == f"worktree {path}" for line in worktrees.splitlines()):
                print(f"DEAD {thread_id}: coordinator needed, worktree is unavailable")
                continue
            norm_path = os.path.realpath(path)
            live_paths = {os.path.realpath(t["worktreePath"]) for t in live if isinstance(t, dict) and t.get("worktreePath")}
            if norm_path in live_paths or norm_path in relaunched_paths:
                print(f"{'NO-PR' if is_completed else 'DEAD'} {thread_id}: coordinator needed, worktree busy ({path})"); continue
            if is_completed and not passing_local_commit(path, reply):
                print(f"NO-PR {thread_id}: skip, no passing local commit"); continue
            ticket_url = f"https://github.com/{repo}/issues/{ticket}"
            message = (
                f"Finish and open the PR for {repo}#{ticket} ({ticket_url}) in this existing worktree. The prior builder thread {thread_id} ended with a passing local commit and no PR. "
                "Verify `git status`, `git log -n 3`, and that the repo check and proof pass on HEAD (never open a PR whose repo check failed), then push the branch and open the READY PR "
                f"(`Refs #{ticket}`, `Builder check: PASS <full sha>`). If self-review cannot finish, record `Self-review: UNVERIFIED` in the PR body. Do not create a new ticket or move the work to another checkout."
                if is_completed else
                f"Continue {repo}#{ticket} ({ticket_url}) in this existing worktree. The prior thread {thread_id} stopped. "
                "Read the ticket and current diff, preserve completed work, finish the acceptance checks, and report the exact remaining blocker. "
                "Do not create a new ticket or move the work to another checkout.")
            next_attempt = max((int(match.group(1)) for key in receipts
                                if key.startswith(work_key + ":a")
                                and (match := re.search(r":a(\d+)$", key))), default=0) + 1
            base_title = strip_continue_prefix(title)
            relaunch_title = f"Continue {repo}#{ticket}: {base_title}" if base_title else f"Continue {repo}#{ticket}"
            args = {"projectId": project_id, "clientRequestId": f"{work_key}:a{next_attempt}",
                    "title": relaunch_title, "taskType": "worker", "modelSelection": model,
                    "runtimeMode": "full-access", "workspaceStrategy": {"type": "existing_worktree", "worktreePath": path}, "message": message}
            print(f"NO-PR {thread_id}: relaunch {model['model']} on {path}" if is_completed else f"DEAD {thread_id}: relaunch {model['model']}")
            relaunched_paths.add(norm_path)
            if not DRY:
                tag = "NO-PR" if is_completed else "DEAD"
                try:
                    result = run([COORDQ, "start", json.dumps(args), "--priority", "800"]).strip()
                except subprocess.CalledProcessError as exc:
                    detail = ((exc.stderr or "") + "\n" + (exc.stdout or "")).strip()
                    reason = next((ln.strip() for ln in reversed(detail.splitlines()) if ln.strip()), str(exc))
                    low = detail.lower()
                    permanent = "refused:" in low and any(
                        p in low for p in ("built only by the harness tab", "is held for shyam", "not on the board")
                    )
                    if permanent:
                        relaunched_paths.discard(norm_path)
                        print(f"{tag} {thread_id}: relaunch refused ({reason}); marked so it is not retried")
                        ledger[f"dead-relaunch-refused:{thread_id}"] = reason
                    else:
                        print(f"{tag} {thread_id}: relaunch failed ({reason}); left for next pass")
                    continue
                except (subprocess.TimeoutExpired, OSError) as exc:
                    print(f"{tag} {thread_id}: relaunch error ({exc}); left for next pass")
                    continue
                if not result:
                    print(f"{tag} {thread_id}: empty dead-run dispatch receipt; left for next pass")
                    continue
                ledger[count_key] = count + 1
                ledger[f"dead-relaunch-thread:{thread_id}"] = result.splitlines()[-1]
                settle_dead_run(thread_id)
    pending = [key for key, report in ledger.items()
               if not DRY and key.startswith("dead-pr:") and report["repo"] in repos]
    for key in pending:
        thread_id = key.removeprefix("dead-pr:")
        if ledger.get(f"ticket-settled:{thread_id}") and alarms.board_update(
            owner_board, f"dead-run-{thread_id}", "remove", create=True,
        ) == "wrote":
            del ledger[key]
