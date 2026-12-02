from contextlib import contextmanager
import argparse
from collections import Counter
import contextlib
import io
import math, threading
import runpy
import shlex
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
from datetime import datetime as local_datetime, timedelta
from zoneinfo import ZoneInfo

for _dir in (Path(__file__).resolve().parent, Path(__file__).resolve().parent.parent / "bin"):
    if (_dir / "models.py").is_file() and str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

import alarms
import models as model_list
import stall
import orb_bridge

# The GitHub call path and the prompt paths live next to the coordq and ticket
# binaries: one cache, one floor and one usage log for every caller, and the
# lane reads the same prompt list the gate brief does (Refs #543).
_BIN_DIR = str(Path(__file__).resolve().parents[1] / "bin")
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)
import gh_gateway
import close_check
import gate_policy
import gate_score
import gate_vote
import journal
import verify_fix
from gate_policy import (LANE_REPOS, MERGE_REPOS, complete_pass, merge_mode, parse_verdict,
                         read_verdict, report_for_builder)
import prompt_paths
from lane_briefs import OPEN_FINDINGS_NONE, UNSTICK_BRIEF

# The lane driver loads inside the overnight command, so it names itself on
# its own calls. A process-wide name would charge every later overnight call
# to the lane driver and spoil the per-caller ranking.
LANE_CALLER = "lane_driver"

COORDQ = "/Users/shyamsivakumar/.local/bin/coordq"
SCORECARD = "/Users/shyamsivakumar/.local/bin/scorecard"
SCORECARD_DIR = os.environ.get("SCORECARD_DIR", "/Users/shyamsivakumar/Code/coordinator/scorecard")
SCORECARD_LOG = "/Users/shyamsivakumar/Library/Logs/coordinator/scorecard.log"
SCORECARD_MAX_SECONDS = 600
SCORECARD_TRIES = 3
LEDGER = "/Users/shyamsivakumar/Code/coordinator/loop/lanes-ledger.json"
CFG = {}
LANE_FLOOR = 10
QUEUE_DIR = os.environ.get("COORDQ_DIR", "/Users/shyamsivakumar/Code/coordinator/queue")
RECEIPTS = os.path.join(QUEUE_DIR, "dispatch-receipts.json")
QUEUE = os.path.join(QUEUE_DIR, "queue.json")
# The decisions board the lane raises one item on. The path comes from the
# environment, so a test or a dry run writes its item to a scratch file
# and never to the board Shyam reads.
DECISIONS_PATH = alarms.DECISIONS_PATH
# The failed gate reviews one pull request gets before it goes to Shyam.
# The convergence rule (Shyam, 2026-11-18): after 3 review rounds without
# PASS the pull request is re-cut into smaller pull requests or brought to
# Shyam, and it is not reviewed a 4th time as it is. So the 3rd failed
# review raises one decisions item instead of a fix round.
GATE_ROUND_CAP = 3
KEEP_FIXING_LABEL = "gate:keep-fixing"
DRY = False
SNAPSHOT = {}
# Where each lane repository is checked out. The path is the shared root
# of the repository: work there moves the branch everyone installs from.
PATHS = {"shyamsivakumar/mac-ops": "mac-ops", "shyamsivakumar/strategy-replay-workbench": "strategy-replay-workbench",
         "shyamsivakumar/fantasy-football-toolkit": "fantasy-football-toolkit", "shyamsivakumar/catalouge": "catalogue",
         "shyamsivakumar/tunerise": "tunerise", "shyamsivakumar/openscan": "openscan", "shyamsivakumar/CineJar": "CineJar",
         "digitized/Concerning": "concerning", "shyamsivakumar/sams-llm-wiki": "llmwiki",
         "shyamsivakumar/scripture-scroll": "scripture-scroll", "shyamsivakumar/scrapers": "scrapers",
         "shyamsivakumar/recoup": "recoup", "shyamsivakumar/alpha-agent": "alpha-trader"}
MERGE_WAIT_PASSES = 5
# The calls left in reserve before an optional read is skipped. The lane
# driver, gatekeep and the overnight shift share this one floor.
API_FLOOR = gh_gateway.floor()
BOARD_REFRESH_PASSES = 5
# The stall events of the last pass: an item that was reported as stalled
# and a board that stopped moving. The shift writes the records for them.
STALL_EVENTS = []
# The stall state of the shift: how long every item has been idle. The
# shift loads it before the pass and saves it after the pass, so the pass
# itself keeps no file of its own.
STALL_STATE = {}


# The quota, its floor and its refusal are the shared helper's, so the
# lane driver stops on the same number as every other caller.
ApiBudgetExhausted = gh_gateway.ApiBudgetExhausted


def api_remaining():
    return gh_gateway.api_remaining()


def require_api_budget():
    """Stop an optional read below the shared floor.

    The quota read is this module's `api_remaining`, so a caller that
    already read the quota in this pass is not made to read it again."""
    remaining = api_remaining()
    if min(remaining.values()) < API_FLOOR:
        raise ApiBudgetExhausted(
            f"optional reads stopped: remaining={remaining}, floor={API_FLOOR}")
    return remaining


def read_json(cmd, fresh=False):
    _check_cancelled()
    require_api_budget()
    result = gh_gateway.run(cmd, timeout=300, caller_name=LANE_CALLER, fresh=fresh)
    if result.returncode:
        raise RuntimeError(f"snapshot read failed: {cmd[:3]} (exit {result.returncode})")
    return json.loads(result.stdout)


LOOP_RELEASE_LABEL = "merge:human-ok"
LOOP_REPO = "shyamsivakumar/mac-ops"
PR_FIELDS = "number,createdAt,state,headRefOid,headRefName,baseRefName,body,mergeable,isDraft,statusCheckRollup,changedFiles,labels,additions,deletions"
OPEN_PR_LIMIT = 200
PASS_PRS = {}
PASS_WORKTREES = set()


def open_prs(repo):
    """The open pull requests of one repository, read once per pass."""
    if repo not in PASS_PRS:
        rows = read_json(["gh", "pr", "list", "-R", repo, "--state", "open", "--limit", str(OPEN_PR_LIMIT),
                          "--json", PR_FIELDS], fresh=True)
        PASS_PRS[repo] = {row["number"]: row for row in rows}
    return PASS_PRS[repo]


def board_snapshot(ledger, force=False, _pipeline=None):
    cached = ledger.get("_board_snapshot")
    current_pass = ledger.get("_pass", 0) + 1
    ledger["_pass"] = current_pass
    cached_repos = cached.get("repos") if isinstance(cached, dict) else None
    refreshed_pass = cached.get("refreshed_pass") if isinstance(cached, dict) else None
    if (
        not isinstance(cached_repos, dict)
        or not isinstance(refreshed_pass, int) or isinstance(refreshed_pass, bool)
        or any(
            not isinstance(cached_repos.get(repo), dict)
            or not isinstance(cached_repos[repo].get("prs"), list)
            or not isinstance(cached_repos[repo].get("issues"), list)
            for repo in LANE_REPOS
        )
        or any(
            not isinstance(pr, dict) or "headRefName" not in pr or "baseRefName" not in pr
            for data in cached_repos.values() if isinstance(data, dict)
            for pr in (data.get("prs") if isinstance(data.get("prs"), list) else ())
        )
    ):
        force = True
    if not force and isinstance(cached, dict) and 0 <= current_pass - refreshed_pass < BOARD_REFRESH_PASSES:
        return cached
    read_backoff(ledger)
    snapshot = {"tickets": read_json(["ticket", "list", "--json", "--fresh"]).get("issues", []), "repos": {}}
    PASS_PRS.clear()
    failed = []
    previous = cached_repos if isinstance(cached_repos, dict) else {}
    fresh_done, (after, extra, busy_out) = set(), _pipeline or (None, (), None)
    if after: global SNAPSHOT; SNAPSHOT = snapshot
    def _read_repo(repo, wl):
        if repo in LANE_REPOS:
            try:
                data = {"prs": list(open_prs(repo).values()), "issues": read_json(["gh", "issue", "list", "-R", repo, "--state", "open", "--limit", "200", "--json", "number,title,labels,state"])}
                _check_cancelled(); snapshot["repos"][repo] = data; fresh_done.add(repo)
            except (RuntimeError, ValueError, subprocess.SubprocessError):
                if isinstance(k := previous.get(repo), dict) and isinstance(k.get("prs"), list) and isinstance(k.get("issues"), list): snapshot["repos"][repo] = {**k, "stale": True}
        return after(repo, wl) if after else None
    if (res := run_repo_workers(list(LANE_REPOS) + list(extra), "lane" if after else "snapshot", _read_repo, ledger)) is not None and busy_out is not None: busy_out.update(res, _ran=True)
    for repo in LANE_REPOS:
        if repo not in fresh_done:
            # One unreadable repository never stops the pass. Its last good
            # entry is kept and marked stale, so nothing reads it as "nothing
            # open"; a stale PR is still re-read before any merge.
            failed.append(repo)
            kept = previous.get(repo)
            if isinstance(kept, dict) and isinstance(kept.get("prs"), list) and isinstance(kept.get("issues"), list):
                snapshot["repos"][repo] = {**kept, "stale": True}
    if failed:
        ledger["_read_failures"] = ledger.get("_read_failures", 0) + 1
        print(f"BOARD READ FAILED for {', '.join(failed)}: kept the last good snapshot; "
              f"{len(LANE_REPOS) - len(failed)} repositories read fresh")
    else:
        ledger.pop("_read_failures", None)
    snapshot["refreshed_at"] = time.time()
    snapshot["refreshed_pass"] = current_pass
    ledger["_board_snapshot"] = snapshot
    return snapshot


READ_BACKOFF_SECONDS = 60


def read_backoff(ledger):
    """Sleep before a refresh that follows a failed one, so a failing GitHub is
    not asked again at once. Two or more failures in a row back off; the first
    failure does not, so a single blip costs no delay."""
    if ledger.get("_read_failures", 0) >= 2:
        print(f"BOARD READ backing off {READ_BACKOFF_SECONDS}s after {ledger['_read_failures']} failed refreshes")
        time.sleep(READ_BACKOFF_SECONDS)

ORDER = {
    "shyamsivakumar/mac-ops": [],
    "shyamsivakumar/strategy-replay-workbench": [1082, 1089, 1090, 1071, 1072],
    "shyamsivakumar/fantasy-football-toolkit": [423, 444],
    "shyamsivakumar/catalouge": [117, 121],
}


def run(cmd, timeout=150):
    _check_cancelled()
    if cmd[0] == "gh" or (cmd[0] == "ticket" and cmd[1] in ("start", "gate", "list")):
        require_api_budget()
    p = gh_gateway.run(cmd, timeout=timeout, caller_name=LANE_CALLER)
    output = (p.stdout + p.stderr).strip()
    refusal = ("--dry-run" in cmd and cmd[:2] == ["ticket", "start"]
               and p.returncode == 2 and output.startswith("refused: ")
               and len(output.splitlines()) == 1)
    already_closed = (cmd[:2] == ["ticket", "close"] and p.returncode == 1
                      and len(cmd) > 2 and re.fullmatch(
                          rf"(?:gh failed \(error\): )?(?:[!✓] )?Issue {re.escape(cmd[2])} is already closed\.?",
                          output) is not None)
    if p.returncode and not (refusal or already_closed):
        raise subprocess.CalledProcessError(p.returncode, cmd, output=p.stdout, stderr=p.stderr)
    return p.stdout.strip() if cmd[:2] == [COORDQ, "start"] and not p.returncode else output



@contextmanager
def item_boundary(repo, item, ledger):
    try:
        yield
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        ledger["_item_failures"] = ledger.get("_item_failures", 0) + 1
        output = (exc.output or b"")
        stderr = (exc.stderr or b"")
        if isinstance(output, bytes):
            output = output.decode(errors="replace")
        if isinstance(stderr, bytes):
            stderr = stderr.decode(errors="replace")
        first = output.splitlines() + stderr.splitlines()
        code = getattr(exc, "returncode", "timeout")
        command = shlex.join(exc.cmd) if isinstance(exc.cmd, (list, tuple)) else str(exc.cmd)
        print(f"ITEM ERROR repo={repo} item={item} command={command!r} exit={code} output={(first[0] if first else '')!r}")


class _WorkerCancelled(Exception): pass
_WORKER_CANCEL, DEFAULT_REPO_DEADLINE = threading.local(), 180.0
def _check_cancelled():
    if (ev := getattr(_WORKER_CANCEL, "event", None)) is not None and ev.is_set(): raise _WorkerCancelled()
def _parse_deadline(value):
    try: parsed = float("nan") if isinstance(value, bool) else float(value)
    except (TypeError, ValueError): return DEFAULT_REPO_DEADLINE
    return parsed if math.isfinite(parsed) and parsed > 0 else DEFAULT_REPO_DEADLINE
REPO_WORKER_DEADLINE = _parse_deadline(os.environ.get("LANE_REPO_DEADLINE"))
def run_repo_workers(repos, phase, worker, ledger, deadline=None):
    if not (repos := list(dict.fromkeys(repos))): return {}
    limit, base = _parse_deadline(REPO_WORKER_DEADLINE if deadline is None else deadline), {k: v for k, v in ledger.items() if k != "_item_failures"}
    wls, cancels, results, errors = {r: dict(base) for r in repos}, {r: threading.Event() for r in repos}, {}, {}
    def target(repo):
        _WORKER_CANCEL.event = cancels[repo]
        try: results[repo] = worker(repo, wls[repo])
        except _WorkerCancelled: pass
        except BaseException as exc: errors[repo] = exc
        finally: _WORKER_CANCEL.event = None
    end, threads, completed, raised = time.monotonic() + limit, [(r, threading.Thread(target=target, args=(r,), name=f"lane-{phase}-{r}", daemon=True)) for r in repos], {}, None
    [t.start() for _, t in threads]; [t.join(max(0.0, end - time.monotonic())) for _, t in threads]
    for repo, t in threads:
        if t.is_alive():
            cancels[repo].set(); ledger["_item_failures"] = ledger.get("_item_failures", 0) + 1; print(f"ITEM ERROR repo={repo} item={phase} command='worker' exit=timeout output='worker exceeded {limit:g}s deadline; abandoned for this pass'"); (not DRY and journal.emit("worker_timeout", "lane", repo=repo, item=phase, deadline=limit))
        else:
            wl = wls[repo]; ledger.update({k: v for k, v in wl.items() if k != "_item_failures" and (k not in base or (v is not base[k] and base[k] != v))}); [ledger.pop(k, None) for k in set(base) - set(wl)]
            if f := wl.get("_item_failures", 0): ledger["_item_failures"] = ledger.get("_item_failures", 0) + f
            if repo in errors: raised = errors[repo] if (raised is None or isinstance(errors[repo], ApiBudgetExhausted)) else raised
            elif repo in results: completed[repo] = results[repo]
    if raised is not None: raise raised
    return completed
def t3(tool, args):
    _check_cancelled()
    if orb_bridge.on():
        if tool == "t3_thread_launch":
            project = t3("t3_project_read", {"projectId": args.get("projectId")}) or {}
            routed = orb_bridge.call(tool, args, project, PATHS.get(str((project.get("repositoryIdentity") or {}).get("displayName", ""))))
        else:
            routed = orb_bridge.call(tool, args)
        if routed is not None:
            return routed if isinstance(routed, dict) else {}
    try:
        text = run(["t3mcp", "call", tool, json.dumps(args)]) or "{}"
        return json.loads(orb_bridge.with_orbs(text, orb_bridge.receipts(), args)) if tool == "t3_thread_list" and orb_bridge.on() else json.loads(text)
    except ValueError:
        return {}


def settle_dead_run(thread_id):
    try:
        t3("t3_thread_organize", {"threadId": thread_id, "action": "settle"})
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        parts = [getattr(exc, "output", None), getattr(exc, "stderr", None)]
        reason = " ".join(part.decode(errors="replace") if isinstance(part, bytes) else part
                          for part in parts if part) or str(exc)
        print(f"DEAD {thread_id}: settle failed: {' '.join(reason.split())}; left for the next pass")
        return False
    return True


IDLE_SETTLE_AFTER_SECS = 900
IDLE_SETTLE_UNTIL_SECS = 3600
IDLE_SETTLE_PER_PASS = 25


def idle_completed_threads():
    now = time.time()
    found = []
    cursor = None
    while True:
        args = {"allProjects": True, "statuses": ["completed"], "settled": False, "limit": 100}
        if cursor is not None:
            args["cursor"] = cursor
        page = t3("t3_thread_list", args)
        if not isinstance(page, dict) or not isinstance(page.get("threads"), list):
            print("IDLE-SETTLE refused: invalid thread list")
            return []
        for thread in page["threads"]:
            idle = now - local_datetime.fromisoformat(thread["updatedAt"].replace("Z", "+00:00")).timestamp()
            held = thread.get("pinned") or thread.get("blockedOnThreadWait") or thread.get("pendingBackgroundTasks")
            if IDLE_SETTLE_AFTER_SECS <= idle <= IDLE_SETTLE_UNTIL_SECS and not held and "ascend" not in thread["title"].lower():
                found.append(thread)
        cursor = page.get("nextCursor")
        if cursor is None or page["threads"] and idle > IDLE_SETTLE_UNTIL_SECS:
            return found


def settle_idle_completed(ledger):
    """Settle a completed T3 thread 15 minutes after its run, so Codex unloads it and closes its MCP servers.

    Codex unloads a thread only when no client is subscribed, and T3 stays subscribed to a completed
    thread until it is settled. Codex idle-evicts a thread after about 30 minutes, so threads idle
    over an hour are already unloaded and are left as they are."""
    builder_ids = {v for k, v in stall_receipts().items()
                   if isinstance(k, str) and k.startswith("ticket:")}
    settled_count = 0
    for thread in idle_completed_threads():
        if settled_count >= IDLE_SETTLE_PER_PASS:
            break
        thread_id = thread["threadId"]
        if thread_id in builder_ids and not (thread.get("pullRequests") or []):
            print(f"IDLE-SETTLE {thread_id}: skip, builder ended without PR")
            continue
        settled_count += 1
        print(f"IDLE-SETTLE {thread_id}: completed and idle, settle")
        if DRY:
            continue
        with item_boundary("t3", thread_id, ledger):
            reply = t3("t3_thread_organize", {"threadId": thread_id, "action": "settle"})
            if not (isinstance(reply, dict) and "sequence" in reply):
                print(f"IDLE-SETTLE {thread_id}: refused ({str(reply)[:160]}); left for the next pass")


def thread_gone(exc):
    parts = [getattr(exc, "output", "") or "", getattr(exc, "stderr", "") or ""]
    return any("thread_not_found" in part for part in parts if isinstance(part, str))


def read_thread(params, fallback):
    """A thread read, or `fallback` when the thread no longer exists."""
    try:
        return t3("t3_thread_read", params)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        if not thread_gone(exc):
            raise
        return fallback


def thread_missing(thread_id):
    return read_thread({"threadId": thread_id, "limit": 1}, None) is None


def last_reply(thread_id):
    items = read_thread({"threadId": thread_id, "view": "messages", "limit": 80, "maxCharsPerItem": 12000}, {}).get("items") or []
    msgs = [i.get("text") or i.get("message") or "" for i in items
            if i.get("type") in {"assistant_message", "error", "run_error", "provider_error"}]
    return (msgs[-1] if msgs else "").rstrip()


def reply_updated_at(thread_id):
    items = read_thread({"threadId": thread_id, "view": "messages", "limit": 80, "maxCharsPerItem": 1}, {}).get("items") or []
    stamps = [i.get("updatedAt") for i in items if i.get("type") == "assistant_message"]
    return stamps[-1] if stamps else None


def busy(repo):
    pid = CFG[repo]["projectId"]
    if orb_bridge.on() and orb_bridge.eligible({"id": pid, "repositoryIdentity": {"displayName": repo}}):
        return ""
    live = t3("t3_thread_list", {"projectId": pid, "statuses": LIVE_THREAD_STATUSES, "limit": 20}).get("threads") or []
    if live:
        return f"live: {live[0].get('title', '')[:60]}"
    return ""


def pr_item(repo, pr):
    """Return the stall key of one pull request and the ticket it names.

    A pull request that names a ticket is that ticket's work, so the key is
    the ticket's. A pull request that names none is a record of its own, so
    its key says so."""
    body = pr.get("body") or ""
    refs = re.findall(r"\bRefs #(\d+)", body)
    if refs:
        return f"{repo}#{refs[0]}", refs[0]
    return f"{repo}!pr{pr.get('number')}", ""


def issue_record(snapshot, repo, number):
    issues = ((snapshot.get("repos") or {}).get(repo) or {}).get("issues") or []
    return next((i for i in issues if i["number"] == int(number)), None)


def issue_held(record):
    return any(label["name"] in ("stage:backlog", "stage:hold") for label in record["labels"])


def ticket_held(snapshot, repo, number):
    record = issue_record(snapshot, repo, number) if number else None
    return record is not None and issue_held(record)


def stall_receipts():
    """Return the queue's dispatch receipts, or none when they cannot be read.

    A receipt is a new attempt on an item, so the receipt count is part of
    the item's marker."""
    try:
        with open(RECEIPTS) as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def receipt_attempt(repo, number, receipts):
    """Return the newest dispatch receipt of one ticket, or an empty string.

    The attempts are compared as numbers: `a10` is newer than `a9`."""
    if not number:
        return ""
    prefix = f"ticket:{repo}#{number}:a"
    best = 0
    for key in receipts:
        if key.startswith(prefix) and key[len(prefix):].isdigit():
            best = max(best, int(key[len(prefix):]))
    return str(best) if best else ""


def stall_markers(snapshot, receipts):
    """Return the marker of every item the shift works.

    An item's marker is its commit and its newest dispatch receipt, so a
    new commit or a new receipt is progress and nothing else is.

    An item is measured when it has a commit or a receipt: an item the
    shift never started has neither, so it is not a stalled item, it is an
    item the shift still has to start."""
    markers = {}
    for repo in LANE_REPOS:
        data = (snapshot.get("repos") or {}).get(repo) or {}
        for pr in data.get("prs") or []:
            if pr.get("isDraft"):
                # The shift does not work a draft, so it does not measure
                # one either.
                continue
            key, issue = pr_item(repo, pr)
            if ticket_held(snapshot, repo, issue):
                continue
            attempt = receipt_attempt(repo, issue, receipts)
            if not pr.get("headRefOid") and not attempt:
                continue
            markers[key] = {
                "marker": stall.marker(pr.get("headRefOid"), attempt),
                "repo": repo,
                "number": issue or pr.get("number"),
                "key": "",
                "title": "",
                "url": "",
            }
    for ticket in snapshot.get("tickets") or []:
        repo = ticket.get("repo") or ""
        number = ticket.get("number")
        if repo not in LANE_REPOS or not number:
            continue
        if (ticket.get("stage") or "") not in ("todo", "started"):
            continue
        if ticket_held(snapshot, repo, number):
            continue
        key = f"{repo}#{number}"
        entry = markers.get(key)
        attempt = receipt_attempt(repo, number, receipts)
        if entry is None:
            if not attempt:
                continue
            markers[key] = {
                "marker": stall.marker("", attempt),
                "repo": repo,
                "number": number,
                "key": ticket.get("key") or "",
                "title": ticket.get("title") or "",
                "url": ticket.get("url") or "",
            }
            continue
        entry["key"] = ticket.get("key") or entry.get("key") or ""
        entry["title"] = ticket.get("title") or entry.get("title") or ""
        entry["url"] = ticket.get("url") or entry.get("url") or ""
    return markers


def board_items(snapshot):
    """Return how many items the board holds.

    The board counts every item the shift may work, measured or not: a
    board with work in it and nothing moving is a stalled board."""
    return len(board_keys(snapshot))


def board_keys(snapshot):
    """Return the keys of the items the board holds.

    A pull request and the ticket it names are the same item, so a pull
    request is keyed by its ticket. A ticket the shift has not started is
    on the board too: the board is the list, and the shift does not keep
    a list of its own. A draft is not on the board for the shift: the
    shift does not work a draft, so it does not count one either."""
    keys = set()
    for repo in LANE_REPOS:
        data = (snapshot.get("repos") or {}).get(repo) or {}
        for pr in data.get("prs") or []:
            if pr.get("isDraft"):
                continue
            key, issue = pr_item(repo, pr)
            if not ticket_held(snapshot, repo, issue):
                keys.add(key)
    for ticket in snapshot.get("tickets") or []:
        repo = ticket.get("repo") or ""
        number = ticket.get("number")
        if repo not in LANE_REPOS or not number:
            continue
        if (ticket.get("stage") or "") not in ("todo", "started"):
            continue
        if ticket_held(snapshot, repo, number):
            continue
        keys.add(f"{repo}#{number}")
    return keys


def builder_thread(repo, body):
    refs = re.findall(r"\bRefs #(\d+)", body)
    # A PR that also refs an open ticket is that ticket's: refs to closed (folded) issues are ignored.
    refs = [ref for ref in refs if issue_record(SNAPSHOT, repo, ref) is not None] or refs
    receipts = json.load(open(RECEIPTS))
    for ref in refs:
        prefix = f"ticket:{repo}#{ref}:a"
        best = max(((int(k[len(prefix):]), v) for k, v in receipts.items()
                    if k.startswith(prefix) and k[len(prefix):].isdigit()), default=None)
        if best:
            return ref, best[1]
    return (refs[0] if refs else None), None


_NON_BUILDER_TITLE = re.compile(r"\b(?:review|gate|prereview|pre-review|self-review)\b", re.I)
_NON_BUILDER_TYPES = frozenset({"review", "gate", "prereview", "pre-review", "self-review", "panel", "vote", "audit"})


def is_builder_thread_candidate(thread):
    if not isinstance(thread, dict): return False
    tid = str(thread.get("threadId") or "")
    if not tid or tid.startswith(("thread:subagent:", "thread:delegated-task:")): return False
    if str(thread.get("taskType") or "").strip().lower() in _NON_BUILDER_TYPES: return False
    return not _NON_BUILDER_TITLE.search(str(thread.get("title") or ""))


def worktree_branch(path):
    """Return the checked-out branch name for a git worktree/repo directory, or ''."""
    if not isinstance(path, str) or not path or not os.path.isdir(path):
        return ""
    dotgit = os.path.join(path, ".git")
    try:
        if os.path.isfile(dotgit):
            with open(dotgit, encoding="utf-8", errors="replace") as fh: first = fh.readline().strip()
            if not first.startswith("gitdir:"): return ""
            gd = first[7:].strip()
            head_path = os.path.join(gd if os.path.isabs(gd) else os.path.normpath(os.path.join(path, gd)), "HEAD")
        elif os.path.isdir(dotgit): head_path = os.path.join(dotgit, "HEAD")
        else: return ""
        with open(head_path, encoding="utf-8", errors="replace") as fh: head = fh.readline().strip()
    except OSError: return ""
    return head[16:].strip() if head.startswith("ref: refs/heads/") else ""


def _thread_matches_pr(info, repo, number, head_ref, *, allow_branch=True):
    if not isinstance(info, dict): return False
    if allow_branch and head_ref and ((isinstance(info.get("branch"), str) and info["branch"].strip() == head_ref)
                                      or worktree_branch(info.get("worktreePath")) == head_ref):
        return True
    refs = list(info.get("pullRequests") or []) + ([info["linkedPullRequest"]] if isinstance(info.get("linkedPullRequest"), dict) else [])
    return bool(repo and number is not None and any(isinstance(r, dict) and r.get("repository") == repo and r.get("number") == number for r in refs))


def find_builder_by_branch(repo, pr, threads, read_thread_fn=None, *, project_id=None, live_ids=(), exclude_ids=(), max_reads=20):
    """Match a builder thread for a PR by its branch, worktree branch, or linked PR."""
    head_ref = (pr.get("headRefName") or "").strip() if isinstance(pr, dict) else ""
    head_ref = "" if head_ref in ("main", "master") else head_ref
    number = pr.get("number") if isinstance(pr, dict) else None
    if not head_ref and not (repo and number is not None): return ""
    live_set, excl = set(live_ids or ()), set(exclude_ids or ())
    cands = sorted(
        [t for t in (threads or []) if is_builder_thread_candidate(t)
         and str(t["threadId"]) not in excl
         and not (project_id and t.get("projectId") and t["projectId"] != project_id)],
        key=lambda t: (str(t["threadId"]) in live_set, str(t.get("updatedAt") or "")), reverse=True,
    )
    direct = ""
    for t in cands:
        tid = str(t["threadId"])
        if _thread_matches_pr(t, repo, number, head_ref, allow_branch=bool(project_id and t.get("projectId") == project_id)):
            if tid in live_set: return tid
            direct = direct or tid
    if read_thread_fn and (head_ref or (repo and number is not None)):
        reads = 0
        for t in cands:
            tid = str(t["threadId"])
            if (direct and tid not in live_set) or "worktreePath" in t or "branch" in t: continue
            if reads >= max_reads: break
            reads += 1
            info = read_thread_fn(tid)
            merged = {**t, **(info if isinstance(info, dict) else {})}
            if is_builder_thread_candidate(merged) and _thread_matches_pr(
                merged, repo, number, head_ref, allow_branch=bool(project_id and merged.get("projectId") == project_id)
            ):
                return tid
    return direct


def publisher_status(repo, pr):
    settings = CFG.get(repo, {})
    checks = [c for c in pr.get("statusCheckRollup") or []
              if "agent-check" in (c.get("context") or c.get("name") or "")]
    if settings.get("build") == "here" or not (settings.get("macPublisher", repo == SRW_REPO) or checks):
        return None
    if not checks:
        return "missing"
    newest = max(checks, key=lambda c: c.get("completedAt") or c.get("startedAt") or "")
    state = (newest.get("state") or newest.get("conclusion") or "").upper()
    if state == "SUCCESS":
        return "success"
    if state in {"FAIL", "FAILURE"}:
        return "failure"
    return "error" if state in {"ERROR", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED"} else "pending"


def pr_action(pr, builder, verdict="absent", gate_live=False, builder_live=False, repo=None, scope_failed=False):
    head = pr.get("headRefOid") or ""
    body = pr.get("body") or ""
    checks = pr.get("statusCheckRollup") or []
    failed = any((c.get("conclusion") or c.get("state") or "").upper()
                 in {"FAIL", "FAILURE", "ERROR", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED"} for c in checks)
    status = publisher_status(repo, pr)
    check_ok = (status == "success" if status
                else bool(head and re.search(rf"(?m)^Builder check: PASS {re.escape(head)}\s*$", body)))
    if pr.get("isDraft"):
        state, action = "draft", "finish"
    elif pr.get("mergeable") == "CONFLICTING":
        state, action = "conflict", "rebase"
    elif not re.search(r"\bRefs #\d+", body):
        state, action = "no-ticket-link", "link"
    elif status in ("missing", "pending", "error"):
        return f"check-{status}", "none"
    elif failed or not check_ok:
        state, action = ("check-failed" if failed else "check-missing"), "check"
    elif gate_live or verdict == "running":
        return "gate-running", "none"
    elif verdict == "none":
        return "gate-no-verdict", "regate"
    elif verdict == "PASS":
        return "gate-pass-unmerged", "merge"
    elif verdict == "FAIL":
        state, action = "gate-fail", "fix"
    elif scope_failed:
        state, action = "scope-fail", "fix"
    else:
        return "ready-for-gate", "gate"
    if builder_live:
        return state, "none"
    if repo and CFG.get(repo, {}).get("build") == "here":
        return state, "none"
    return (state, action) if builder else ("needs-you", "needs-you")


def scope_refused(repo, number, head, queue=None):
    if not repo or not head:
        return False
    if queue is None:
        try:
            with open(QUEUE) as handle:
                queue = json.load(handle)
        except (OSError, ValueError):
            return False
    if not isinstance(queue, dict):
        return False
    heads = queue.get("scopeHeads")
    state = heads.get(f"gate:{repo}#{number}:{head}") if isinstance(heads, dict) else None
    refused = state.get("refused") if isinstance(state, dict) else None
    return isinstance(refused, list) and len(refused) > 0


def gatekeep_gave_up(repo, number, head):
    queue = json.load(open(QUEUE)) if os.path.exists(QUEUE) else {}
    state = (queue.get("gatedHeads") or {}).get(f"gate:{repo}#{number}:{head}")
    return isinstance(state, dict) and bool(state.get("givenUp"))


def gate_in_flight(thread_id):
    status = (read_thread({"threadId": thread_id, "limit": 1}, {}).get("thread") or {}).get("status")
    return status in ("running", "queued", "starting", "preparing")


def journal_event(event, repo, number, head, **fields):
    if not DRY:
        journal.emit(event, "lane", repo=repo, pr=number, head=head, **fields)


def journal_once(event, repo, number, head, ledger, key, **fields):
    if not DRY and key not in ledger:
        ledger[key] = event
        journal_event(event, repo, number, head, **fields)


def journal_has_merged(repo, number):
    return any(row.get("event") in ("merged", "merged_outside_lane") and row.get("repo") == repo
               and row.get("pr") == number for row in journal.recent_rows())


def journal_merged(repo, number, head, ledger, **fields):
    event = fields.pop("event", "merged")
    key = f"journal-merged:{repo}#{number}"
    if DRY or key in ledger or journal_has_merged(repo, number):
        return
    ledger[key] = event
    journal_event(event, repo, number, head, **fields)


def classify_failure(report, size, prev_lines):
    if size == "recut":
        return "size"
    if "fails the same on origin/main" in report.lower():
        return "environment"
    findings = read_verdict(report)[1]
    if not findings:
        return "logic"
    blocking = [(f["path"], f.get("line")) for f in findings if f["severity"] in ("critical", "major")]
    if not blocking:
        return "minor_only"
    if all(line in prev_lines.get(path, ()) for path, line in blocking):
        return "moved_bar"
    return "logic"


FINDING_CLASSES = (
    ("scope", re.compile(r"(?i)\bedits?\b[^.\n]{0,30}\b(?:proofs?|tests?)\b|\boutside (?:the |this )?(?:ticket|scope)|\bscope drift\b|\bbelongs? in (?:its own|another|a separate)\b")),
    ("size", re.compile(r"(?i)\b\d+[- ](?:counted[- ]|changed[- ]|code[- ])*lines?\b[^.\n]{0,60}\b(?:cap|limit|aggregate)\b|\b(?:size|line|file) cap\b|\bover the cap\b|\b150[- ]line\b|\bcode files? (?:against|over)\b")),
    ("proof", re.compile(r"(?i)\bunproved\b|\bnot proved\b|\bproofs? (?:does not|doesn't|never|only|starts|hashes|calls)\b|\bnever exercised\b|\bis (?:still )?missing\b|\bno (?:owed|demonstrated|valid)\b|\bcase is missing\b|\breceipt\b")),
)


def finding_class(report):
    findings = read_verdict(report)[1]
    texts = [f["text"] for f in findings if f["severity"] in ("critical", "major")]
    if not findings:
        texts = [part for part in report.split("\n\n") if re.search(r"(?i)\b(?:critical|major)\b", part)]
    if not texts:
        return None
    return next((name for name, pattern in FINDING_CLASSES if pattern.search(texts[0].split(". ")[0])), "logic")


OVER_CAP_LINES = 150
OVER_CAP_FILES = 3


SIZE_BLOCKER = re.compile(r"(?i)\b150[- ](?:counted[- ])?(?:code[- ])?lines?\b|\b(?:stop|stops|stopping)\b[^.\n]{0,40}\b150\b|\bsize cap\b|\bline cap\b")


def size_exempt(repo, pr):
    refs = re.findall(r"\bRefs #(\d+)", pr.get("body") or "")
    labels = [label["name"] for label in pr.get("labels") or []]
    labels += [label["name"] for ref in refs for label in (issue_record(SNAPSHOT, repo, ref) or {"labels": []})["labels"]]
    return "gate:whole" in labels or "type:large" in labels


def fail_size(repo, number, head, ledger, report):
    lead = next((part for part in report.split("\n\n") if part.strip()), "")
    pr = next((p for p in SNAPSHOT.get("repos", {}).get(repo, {}).get("prs", []) if p["number"] == number), {})
    if not SIZE_BLOCKER.search(lead) or size_exempt(repo, pr):
        return "ok"
    key = f"size:{repo}#{number}:{head}"
    if key not in ledger:
        try:
            raw_files = api_json_pages(f"repos/{repo}/pulls/{number}/files?per_page=100")
            files = [
                ({**f, "binary": True} if f.get("status") == "modified" and not f.get("patch")
                 and f.get("additions", 0) == 0 and f.get("deletions", 0) == 0 else f)
                for f in raw_files
            ]
            if gate_policy.is_deletion_only(files, OVER_CAP_LINES) or (
                    repo not in gate_policy.STRICT_SIZE_REPOS and gate_policy.is_new_web_only(files)):
                ledger[key] = "ok"
            else:
                lines, count = gate_policy.code_size(files)
                ledger[key] = "recut" if lines > OVER_CAP_LINES or count > OVER_CAP_FILES else "ok"
        except (subprocess.CalledProcessError, ValueError):
            return "ok"
    return ledger[key]


def route_for(cls):
    return "recut" if cls == "size" else "today"


def failure_class(report, size, prev_lines):
    cls = classify_failure(report, size, prev_lines)
    return (finding_class(report) or cls) if cls == "logic" else cls


def verdict_builder_models(thread_id):
    try:
        with open(RECEIPTS) as handle:
            receipts = json.load(handle)
    except (OSError, ValueError):
        return None, None
    if not isinstance(receipts, dict):
        return None, None
    raw_models = receipts.get(f"builder_models:{thread_id}")
    cleaned = [m.strip() for m in raw_models if isinstance(m, str) and m.strip()] if isinstance(raw_models, list) else []
    primary = receipts.get(f"builder_model:{thread_id}")
    primary = primary.strip() if isinstance(primary, str) and primary.strip() else (cleaned[0] if cleaned else None)
    return primary, cleaned or None


def journal_verdict(repo, number, head, verdict, gate, ledger, report="", size="ok", prev_lines=None, base=None):
    if verdict in ("PASS", "FAIL", "SPLIT"):
        extra = {"class": failure_class(report, size, prev_lines or {})} if verdict == "FAIL" else {}
        if verdict == "PASS":
            # The gate thread can be gone before the merge and the close land,
            # so the close step reads these lines back instead of the thread.
            extra["lines"] = gate_policy.pass_lines(report, head)
            extra["base"] = base
        model, models = verdict_builder_models(gate["threadId"])
        if model:
            extra["builder_model"] = model
        if models:
            extra["builder_models"] = models
        journal_once("gate_verdict", repo, number, head, ledger,
                     f"journal-verdict:{gate['threadId']}:{head}:{verdict}",
                     thread=gate["threadId"], kind="gate", verdict=verdict, **extra)
    if verdict in ("PASS", "FAIL"):
        settle_read_gate(gate["threadId"], ledger)


def settle_read_gate(thread, ledger):
    key = f"gate-settled:{thread}"
    if not DRY and key not in ledger and settle_dead_run(thread):
        ledger[key] = "settled"


def gate_score_on(repo, number):
    if not journal.factory_experiments():
        return False
    pr = open_prs(repo).get(number) or read_json(["gh", "pr", "view", str(number), "-R", repo, "--json", "body"])
    found = re.search(r"\bRefs #(\d+)", pr.get("body") or "")
    return bool(found) and journal.assigned_arm(repo, found[1], gate=True) == "treatment" \
        and journal.treatment_names("treatment", "gate", "score2")


def second_pass(reply, repo, number, head, thread, ledger):
    key = f"score2:{thread}"

    def call(prompt):
        if key in ledger:
            return ledger[key]
        try:
            answer = gate_score.pi_call(prompt)
        except (OSError, subprocess.SubprocessError):
            answer = ""
        if not DRY:
            ledger[key] = answer or "failed"
        return answer

    if gate_score.findings_of(reply) is None:
        journal_once(gate_score.MISSING, repo, number, head, ledger, f"journal-{gate_score.MISSING}:{thread}", thread=thread)
    scored, dropped = gate_score.score_findings(reply, call)
    if dropped:
        journal_once("gate_score_dropped", repo, number, head, ledger, f"journal-{key}", thread=thread, dropped=dropped)
    return scored


def vote_wait_start(finished, key, ledger):
    stamps = [e for e in (gate_vote.replied_epoch(reply_updated_at(t)) for t in finished) if e is not None]
    if stamps:
        return min(stamps)
    if f"vote-wait:{key}" not in ledger and not DRY:
        ledger[f"vote-wait:{key}"] = time.time()
    return ledger.get(f"vote-wait:{key}", time.time())


def gate_verdict(repo, number, head, base, ledger):
    receipts = json.load(open(RECEIPTS)) if os.path.exists(RECEIPTS) else {}
    key = f"gate:{repo}#{number}:{head}"
    launched = receipts.get(key)
    voters = gate_vote.vote_threads(receipts, key)
    current = launched or next(iter(voters), None)
    if not current:
        return "absent", None, ""
    gate = {"threadId": current}
    ballots = [current, *[thread for thread in voters if thread != current]]
    waiting = not launched or len(ballots) < receipts.get(f"voters:{current}", 1)
    unfinished = [thread for thread in ballots if gate_in_flight(thread)]
    finished = [thread for thread in ballots if thread not in unfinished]
    voted = len(ballots) > 1 or waiting
    if (unfinished or waiting) and not (voted and finished and gate_vote.overdue(vote_wait_start(finished, key, ledger))):
        return "running", gate, ""

    def passes(text):
        # A prompt change merges on its verdict like any other change
        # (Refs #1296), so it needs the same complete PASS: a reply that
        # skips the PROVIDES line authorizes no merge here.
        return complete_pass(text, head)

    def recorded(gate):
        row = gate_policy.recorded_pass(repo, number, head, base)
        return row if row and (row["thread"] or gate) == gate and passes(row["reply"]) else None

    reports = list(map(last_reply, finished)) if voted else [last_reply(current)]
    valid_reports = [r if gate_policy.verdict(r) in ("PASS", "FAIL") else "" for r in reports] if voted else reports
    reply = gate_vote.merge_reports(valid_reports, head) if voted else reports[0]
    primary = read_verdict(reply)[0]
    if primary == "FAIL" and gate_score_on(repo, number):
        reply = second_pass(reply, repo, number, head, current, ledger)
        primary = read_verdict(reply)[0]
    others = sorted({v for k, v in receipts.items() if k.startswith(key + ":") and v != current
                     and receipts.get(f"base:{v}") == base})
    if primary == "FAIL" and not passes(reply):
        # Voters that went away are not a FAIL: the record this lane wrote
        # for this exact head and base is what it merged on.
        row = recorded(current) if voted and not any(reports) and thread_missing(current) else None
        if not row:
            return "FAIL", gate, reply
        gate, reply = {"threadId": row["thread"] or current}, row["reply"]
    elif primary == "CONFLICT":
        return "SPLIT", gate, reply

    if not passes(reply):
        finished = next((t for t in others if not gate_in_flight(t) and passes(last_reply(t))), None)
        if finished is None:
            # The thread died after it passed: the journal row for this head
            # is the verdict the lane itself read and merged on.
            row = recorded(current) if thread_missing(current) else None
            if not row:
                return "none", gate, reply
            gate, reply = {"threadId": row["thread"] or current}, row["reply"]
        else:
            others.append(current)
            others.remove(finished)
            current, gate, reply = finished, {"threadId": finished}, last_reply(finished)
    if receipts.get(f"base:{current}") != base:
        return "absent", None, ""
    for thread in others:
        if gate_in_flight(thread):
            return "running", {"threadId": thread}, ""
    if any(read_verdict(last_reply(thread))[0] in ("FAIL", "CONFLICT") and not passes(last_reply(thread)) for thread in others):
        return "SPLIT", gate, reply
    return "PASS", gate, reply


def gate_split_decision(repo, number, head):
    key = CFG[repo]["key"]
    item = {"id": f"lane-gate-split-{key}-{number}", "group": "Coordinator", "kind": "action",
            "title": (f"{key}-{number} has a gate PASS and a gate FAIL on head {head[:8]}. "
                      "Nothing merged: read both reports and merge it or send it back."),
            "why": ("Two gates reviewed the same head and disagreed, so the lane does not merge on the "
                    "PASS. If the FAIL is wrong, merge it yourself pinned to this head.")}
    if DRY:
        return f"DRY #{number}: gate PASS and FAIL on one head, one decisions item"
    publish_decision(item)
    return f"#{number}: gate PASS and FAIL on head {head[:8]}, no merge, decisions item raised"


def duplicate_refusal(exc):
    """True when coordq refused a start because the queue already holds it.

    The queue is the record of what it holds: an item waiting there, or a
    message a thread is still working, is the same message. A refusal is a
    skip, not a failure: the pass tried to say something twice.
    """
    parts = [getattr(exc, "output", "") or "", getattr(exc, "stderr", "") or ""]
    return any("refused: duplicate message" in part for part in parts if isinstance(part, str))


def start(args, prio, ledger, lkey):
    if lkey in ledger:
        return f"already done {lkey}"
    if DRY:
        return f"DRY {lkey}"
    try:
        out = run([COORDQ, "start", json.dumps(args), "--priority", str(prio)]).splitlines()[-1]
    except subprocess.CalledProcessError as exc:
        if duplicate_refusal(exc):
            return f"skip {lkey}: the queue already holds this message"
        raise
    ledger[lkey] = out
    return out


def pr_action_skip(repo, number):
    pr = open_prs(repo).get(number) or read_json(
        ["gh", "pr", "view", str(number), "-R", repo, "--json", PR_FIELDS])
    branches = [pr.get(field) for field in ("headRefName", "baseRefName")]
    if any(not isinstance(branch, str) or not branch for branch in branches):
        return pr, f"skip #{number}: missing PR branch names"
    if any(branch.startswith("herdr/") for branch in branches):
        return pr, f"skip #{number}: herdr branch, Shyam merges"
    if pr.get("state") in ("MERGED", "CLOSED"):
        return pr, f"skip #{number}: PR is merged or closed"
    if pr.get("state") != "OPEN":
        return pr, f"skip #{number}: PR state could not be read"
    return pr, None


def repo_root(repo):
    """Return the shared checkout of a repository, or none when unknown."""
    folder = PATHS.get(repo)
    return "/Users/shyamsivakumar/Code/" + folder if folder else None


def root_workspace(thread):
    """Say whether a thread works in the root checkout of a repository.

    A thread without a worktree works in the project root. A worktree
    that is the root checkout of a repository is that repository's shared
    checkout: the root checkout keeps the common git directory of the
    repository, while a linked worktree keeps its own. Pull request work
    in a shared checkout moves the branch everyone installs from, so it
    never belongs there.
    """
    path = thread.get("worktreePath")
    if not path:
        return True
    try:
        listing = run(["git", "-C", path, "rev-parse", "--git-dir", "--git-common-dir"], timeout=60)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        # A path that cannot be read cannot be shown to be a worktree of
        # its own, so pull request work does not go there.
        return True
    lines = listing.splitlines()
    if len(lines) != 2:
        return True
    return os.path.realpath(os.path.join(path, lines[0])) == os.path.realpath(os.path.join(path, lines[1]))


def reusable_worktree(thread, pr):
    """Say whether a send may reuse the worktree of an idle thread.

    The worktree must be on the head branch of the pull request, never on
    a herdr branch, and no other send of this pass may hold it.
    """
    path = thread.get("worktreePath")
    if not path or not (pr or {}).get("headRefOid") or path in PASS_WORKTREES:
        return False
    try:
        sha, branch = run(["git", "-C", path, "rev-parse", "HEAD", "--abbrev-ref", "HEAD"], timeout=60).splitlines()
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError, ValueError):
        return False
    return sha.strip() == pr["headRefOid"] and branch.strip() == pr["headRefName"] and not branch.strip().startswith("herdr/")


def dropped_ledger_item(entry):
    m = re.search(r"#(\d+)", str(entry or ""))
    try:
        failed = json.loads(Path(QUEUE).read_text()).get("failed") or [] if m else []
    except (OSError, ValueError):
        failed = []
    return int(m.group(1)) if m and any(isinstance(i, dict) and i.get("id") == int(m.group(1)) for i in failed) else None


def branch_on_origin(repo, branch):
    """Say whether a branch is on origin, so a worktree can start there.

    A worktree that cannot start at its base ref would fall back to the
    shared root of the repository, so a branch that is not on origin is
    not a safe base for pull request work.
    """
    root = repo_root(repo)
    if not root or not os.path.isdir(root):
        return False
    try:
        listing = run(["git", "-C", root, "ls-remote", "--heads", "origin", branch], timeout=60)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        return False
    return bool(listing.strip())


def send(thread_id, message, title, ledger, lkey, repo=None, priority=800, pr_number=None,
         worktree_only=False, force_fresh=False, excluded_models=(), expected_head=None, active_counts=None):
    """Send work to a thread, or start a fresh one when it cannot take it.

    With `worktree_only` the work belongs in a worktree of its own: a
    thread that works in a shared checkout of a repository never takes
    it, and the work starts a fresh worktree instead. That is the
    fix-check path's rule; the other paths keep their own routing.
    """
    repo = repo or next((r for r in CFG if r in lkey), None)
    pr = None
    if pr_number is not None:
        pr, skip = pr_action_skip(repo, pr_number)
        if skip:
            return skip
        if expected_head and (pr.get("headRefOid") != expected_head or pr.get("isDraft")):
            return f"skip {lkey}: PR head or draft status changed"
        if expected_head and lkey.startswith("check:") and pr.get("mergeable") != "CONFLICTING":
            status = publisher_status(repo, pr)
            if status == "success" or status is None and f"Builder check: PASS {expected_head}" in (pr.get("body") or ""):
                return f"skip {lkey}: PR check already passed"
        if expected_head and (issue := builder_thread(repo, pr.get("body") or "")[0]):
            ticket = read_json(["gh", "issue", "view", issue, "-R", repo, "--json", "state,labels"], fresh=True)
            if ticket.get("state") != "OPEN" or issue_held(ticket):
                return f"skip {lkey}: ticket already held or closed"
    dropped_id = dropped_ledger_item(ledger[lkey]) if lkey in ledger else None
    if lkey in ledger and not dropped_id:
        return f"already done {lkey}"
    if dropped_id:
        force_fresh = True
    fixes = getattr(_WORKER_CANCEL, "floor_fixes", None)
    if fixes is not None and pr and lkey.startswith(("fix:", "check:")):
        fixes[repo, pr_number] = (pr.get("createdAt", ""), pr["headRefOid"], lkey, thread_id, message, title, worktree_only)
        return f"deferred {lkey} for the floor"
    thread = t3("t3_thread_read", {"threadId": thread_id, "limit": 1}).get("thread") or {} if thread_id else {}
    def eligible(entry):
        selection = entry["selection"]
        model = selection["model"]
        effective = orb_bridge.amp_model(selection, explicit=True, list_name="fix")[0] if excluded_models and orb_bridge.is_amp_thread(thread_id) else model
        return (effective and model.split("/")[-1] not in excluded_models and effective.split("/")[-1] not in excluded_models
                and model_list.load_of(entry, active_counts) < entry.get("maxConcurrent", math.inf))
    if excluded_models or active_counts is not None:
        fixer = model_list.first_available("fix", active_counts=active_counts, allow=eligible)
    else:
        fixer = model_list.first_available("fix")
    if fixer is None:
        return f"skip {lkey}: no eligible fix model available"
    for attached in thread.get("pullRequests") or []:
        if attached.get("repository") == repo and attached.get("number"):
            _, skip = pr_action_skip(repo, attached["number"])
            if skip:
                return skip
    sendable = (not force_fresh and bool(thread_id) and thread.get("status") in {"completed", "interrupted", "failed", "running", "waiting", "queued", "starting", "preparing"}
                and not thread.get("archived") and not thread.get("settled")
                and thread.get("sendable") is not False and thread.get("canSend") is not False)
    reroute = ("dropped retry" if dropped_id else "fresh fixer") if force_fresh else ("settled" if thread.get("settled") else "unreachable")
    thread_model = {"instanceId": thread.get("providerInstanceId"), "model": thread.get("model")}
    if sendable and not model_list.same_selection(thread_model, fixer["selection"]):
        if thread.get("status") in {"running", "waiting", "queued", "starting", "preparing"}:
            return (f"skip {lkey}: thread is {thread.get('status')} on "
                    f"{model_list.identity(thread_model) or 'an unknown model'}, "
                    f"not the first available fix model; held until it is idle")
        if thread.get("status") in {"completed", "interrupted", "failed"}:
            sendable = False
            reroute = "model is not first available"
    if sendable and worktree_only and root_workspace(thread):
        # Pull request work in a shared checkout of the repository moves
        # the branch everyone installs from, so it starts a fresh
        # worktree instead of the thread that works there.
        sendable = False
        reroute = "root workspace"
    if sendable:
        workspace = None
        args = {"threadId": thread_id, "message": message}
        options = ["--tool", "t3_thread_send", "--priority", str(priority), "--title", title]
    else:
        repo = repo or next((r for r in CFG if r in lkey), None)
        if not repo:
            raise ValueError(f"No repository for {lkey}")
        if reroute in {"model is not first available", "fresh fixer", "dropped retry", "settled"} and thread.get("status") in {"completed", "interrupted", "failed"} and not root_workspace(thread) and reusable_worktree(thread, pr):
            workspace = {"type": "existing_worktree", "worktreePath": thread["worktreePath"]}
        else:
            if pr is None:
                return f"skip {lkey}: no verified PR branch for relaunch"
            if worktree_only and not branch_on_origin(repo, pr["headRefName"]):
                return f"skip {lkey}: branch {pr['headRefName']} is not on origin, no safe worktree"
            workspace = {"type": "worktree", "baseRef": "origin/" + pr["headRefName"], "startFromOrigin": True}
        # The client request names the work this launch starts, so the queue
        # refuses a second launch for the same work while this one runs.
        args = {"projectId": CFG[repo]["projectId"], "title": title,
                "taskType": "fix", "modelSelection": fixer["selection"], "runtimeMode": "full-access",
                "workspaceStrategy": workspace, "message": message,
                "clientRequestId": f"{lkey}:retry{dropped_id}" if dropped_id else lkey}
        options = ["--priority", str(priority)]
    if DRY:
        return f"DRY {lkey}: {json.dumps(workspace) if workspace else 'send existing thread'}"
    try:
        receipt = run([COORDQ, "start", json.dumps(args), *options]).strip()
    except subprocess.CalledProcessError as exc:
        if duplicate_refusal(exc):
            return f"skip {lkey}: the queue already holds this message"
        raise
    if not receipt:
        raise RuntimeError(f"Empty dispatch receipt for {lkey}")
    out = receipt.splitlines()[-1]
    ledger[lkey] = out
    if active_counts is not None:
        active_counts[model_list.identity(fixer["selection"])] += 1
    if workspace and workspace["type"] == "existing_worktree":
        PASS_WORKTREES.add(workspace["worktreePath"])
    if lkey.startswith("fix:") or excluded_models:
        queued_item = re.search(r"#(\d+)", out)
        journal.emit("fix_resent" if excluded_models else "fix_sent", "lane", thread=thread_id if sendable else None,
                     item=int(queued_item[1]) if queued_item else None,
                     rerouted_from=None if sendable else thread_id,
                     model=fixer["selection"]["model"], **journal.parse_request_id(lkey))
    if not sendable:
        print(f"SEND REROUTE {thread_id or 'none'}: {out}")
        return f"fresh ({thread_id or 'none'} {reroute}): {out}"
    return out


NEVER_START = {("shyamsivakumar/strategy-replay-workbench", 468)}


def park(repo, number, issue, head, reply, ledger, why="failed its gate after two fix rounds"):
    lkey = f"park:{repo}#{number}"
    if lkey in ledger:
        return f"#{number}: parked, re-cut on the way"
    if DRY:
        return f"DRY park #{number}"
    recutter = model_list.first_available("build")
    if recutter is None:
        return f"#{number}: park waits, every builder is blocked"
    if issue:
        run(["gh", "issue", "edit", str(issue), "-R", repo, "--remove-label", "stage:todo", "--add-label", "stage:backlog"])
        run(["gh", "issue", "comment", str(issue), "-R", repo, "--body",
             f"Parked by the lane (specs/lane.md section 6): PR #{number} {why} (head {head[:8]}). A builder re-cuts it into smaller tickets."])
    msg = (f"Type: design · {recutter['id']} (re-cut a parked ticket; coordinator specs/lane.md is at /Users/shyamsivakumar/Code/coordinator/specs/lane.md)\n\n"
           f"Ticket {repo}#{issue} with PR #{number} {why}. Read the issue, the PR diff (`gh pr diff {number} -R {repo}`) and the last gate report below. "
           "Re-cut the remaining work into at most 2 ordered tickets that each fit a 5-minute builder turn. Consolidate any further work into those tickets; never create a third ticket. Use the 12-section template in ~/.coordinator/tickets.json, "
           "with Requires/Provides lines, chained with --add-blocked-by, labels stage:todo,type:<type>,priority:<same>; reuse the PR branch as the base if most of it is right and say so in the first ticket. "
           f"Then comment on #{issue} with the new tickets and close it as not planned. Open every new ticket with `ticket open --repo {repo} --title \"<title>\" --body-file <file> --label stage:todo,type:<type>,priority:<n>`; the tool mints the key, so never type the key yourself and never use `gh issue create`. Device and live testing are waived. Start nothing, change no code, 10 minutes.\n\nLast gate report:\n" + reply[-5000:])
    args = {"projectId": CFG[repo]["projectId"], "title": f"{CFG[repo]['key']} re-cut #{issue} (PR #{number})", "taskType": "design", "modelSelection": recutter["selection"],
            "runtimeMode": "full-access", "workspaceStrategy": {"type": "worktree"}, "message": msg}
    out = run([COORDQ, "start", json.dumps(args), "--priority", "900"]).splitlines()[-1]
    ledger[lkey] = out
    return f"#{number}: parked, re-cut {out}"


MAC_OPS_REPO = "shyamsivakumar/mac-ops"
SRW_REPO = "shyamsivakumar/strategy-replay-workbench"


def fix_rounds_sent(repo, number, ledger):
    """The fix rounds the ledger already holds for one pull request.

    A fix round is the answer to one failed review, so the fix rounds
    the ledger holds are the failed reviews the pull request already
    had. The count starts from them, so a pull request that two earlier
    lane sessions already sent two fix rounds to is not answered with a
    third one: that would be the 4th review the rule refuses.
    """
    prefix = f"fix:{repo}#{number}:"
    return sum(1 for key in ledger if key.startswith(prefix))


def failed_reviews(repo, number, ledger):
    """The failed gate reviews of one pull request, and the head of the last.

    The count is per pull request, not per head: a pull request that
    failed its gate, was fixed and failed again has had two reviews. The
    head is kept with the count, so one failed review is never counted
    twice when a later pass sees it again.
    """
    state = ledger.get(f"rounds:{repo}#{number}") or {}
    count = max(int(state.get("count", 0)), fix_rounds_sent(repo, number, ledger))
    return count, state.get("head")


def record_failed_review(repo, number, head, ledger):
    """Count the failed gate review in hand, and return the count."""
    count, last = failed_reviews(repo, number, ledger)
    if last == head or f"fix:{repo}#{number}:{head}" in ledger:
        return count
    count += 1
    ledger[f"rounds:{repo}#{number}"] = {"count": count, "head": head}
    if count >= GATE_ROUND_CAP:
        journal_event("round_cap", repo, number, head, reviews=count)
    return count


def no_open_findings(reply, head):
    """True when a FAIL report fails only for the round cap.

    The report needs `CHECK: PASS <head>` and no `CHECK: FAIL` line, the none
    line as the last non-blank line before `VERDICT: FAIL`, and nothing but
    trailing whitespace stripped from any line.
    """
    lines = [line.rstrip() for line in reply.splitlines() if line.strip()]
    data = parse_verdict(reply)
    none_listed = (data["verdict"] == "FAIL" and data["findings"] == []) if data else (
        len(lines) >= 2 and lines[-1] == "VERDICT: FAIL" and lines[-2] == OPEN_FINDINGS_NONE)
    return (none_listed and f"CHECK: PASS {head}" in lines
            and not any(line.startswith("CHECK: FAIL") for line in lines))


def gate_round_item(repo, number, head):
    """The one decisions item a pull request with no review rounds left raises."""
    return {
        "id": f"lane-gate-rounds-{repo.replace('/', '-')}-{number}",
        "group": "Coordinator",
        "kind": "ask",
        "title": (f"Shyam, PR #{number} in {repo} failed {GATE_ROUND_CAP} gate rounds without PASS. "
                  "Re-cut it into smaller pull requests, or take it over yourself."),
        "cause": f"{repo}#{number} head {head[:8]}: {GATE_ROUND_CAP} review rounds without PASS",
        "why": ("The gate failed three review rounds without PASS, so the lane stopped sending fix "
                "rounds: this pull request is not reviewed a 4th time as it is. It is re-cut into "
                "smaller pull requests, or Shyam takes it over."),
        "options": [
            {"label": "Re-cut it into smaller pull requests",
             "detail": "The coordinator re-cuts the remaining work into at most two ordered tickets.",
             "recommended": True},
            {"label": "Take it over",
             "detail": "Shyam reads the pull request and the last gate report and decides what happens to it.",
             "recommended": False},
            {"label": f"Keep fixing (adds the {KEEP_FIXING_LABEL} label)",
             "detail": "The lane keeps sending fix rounds for this pull request past the cap and drops this card.",
             "recommended": False},
        ],
    }


def cap_waived(pr):
    """True when the pull request carries the owner's keep-fixing label."""
    return any(label["name"] == KEEP_FIXING_LABEL for label in pr.get("labels") or [])


def waive_round_cap(repo, number, head, pr, ledger):
    """Lift the round cap for a labelled pull request and drop its card.

    The waiver is journaled once per head. A card that could not be
    withdrawn stays in the ledger, so the next pass retries it.
    """
    if not cap_waived(pr):
        return False
    journal_once("gate_cap_waived", repo, number, head, ledger,
                 f"journal-cap-waived:{repo}#{number}:{head}")
    clear_gate_round_decision(repo, number, ledger)
    return True


def card_on_board(alarm_id):
    """True when the decisions item is on the board it belongs to.

    The item id is fixed per pull request, so the board is the only place
    that says whether the card is still there. A board that cannot be read
    reads as no card, so a missing card is raised again instead of being
    trusted to a ledger key.
    """
    _, board = alarms.read_board(alarms.board_for(DECISIONS_PATH, alarm_id))
    return any(isinstance(entry, dict) and entry.get("id") == alarm_id
               for entry in (board or {"items": []})["items"])


def round_cap_to_board(repo):
    return CFG[repo].get("build") == "here"


def record_round_cap(repo, number, head, ledger, gate):
    """The clear runs first because it pops the key this write puts back."""
    key = f"roundcap:{repo}#{number}"
    prior = ledger.get(key) if isinstance(ledger.get(key), dict) else {}
    same = prior.get("head") == head
    if DRY:
        return f"DRY #{number}: no fix round, the round cap goes to coordq status"
    removed = clear_gate_round_decision(repo, number, ledger)
    pr = next((p for p in SNAPSHOT["repos"][repo]["prs"] if p["number"] == number), {})
    lines = pr["additions"] + pr["deletions"] if "additions" in pr and "deletions" in pr else None
    ledger[key] = {"repo": repo, "pr": number, "head": head,
                   "rounds": failed_reviews(repo, number, ledger)[0],
                   "gate": (gate or {}).get("threadId") or (prior.get("gate") if same else None),
                   "lines": lines, "at": prior["at"] if same else time.time()}
    if not removed:
        return (f"#{number}: no fix round, the round cap is on coordq status, "
                "the old decisions item could not be taken off the board")
    return (f"#{number}: no fix round after {GATE_ROUND_CAP} failed reviews, "
            "the round cap is on coordq status")


def gate_round_decision(repo, number, head, ledger, gate=None):
    """Raise the one decisions item for a pull request that used its rounds.

    The board holds one item per pull request: the item has a fixed id,
    so a later pass over the same pull request finds it already raised
    instead of raising a second one. The ledger key alone is not proof
    that the card is there: a card that was withdrawn or never written is
    raised again, so the ledger and the board cannot disagree.
    """
    if not round_cap_to_board(repo):
        return record_round_cap(repo, number, head, ledger, gate)
    lkey = f"rounds-decision:{repo}#{number}"
    item = gate_round_item(repo, number, head)
    if lkey in ledger:
        if DRY:
            return f"DRY #{number}: no fix round, the decisions item is on the board"
        if alarms.migrate_stale(DECISIONS_PATH, item["id"]) != "wrote":
            return f"#{number}: the decisions item could not be published"
        if card_on_board(item["id"]):
            return f"#{number}: no fix round, the decisions item is on the board"
        if alarms.route_update(DECISIONS_PATH, item["id"], "raise", item) != "wrote":
            return f"#{number}: the decisions item could not be published"
        return f"#{number}: no fix round, the decisions item was raised again"
    if DRY:
        return f"DRY #{number}: no fix round, one decisions item"
    if alarms.route_update(DECISIONS_PATH, item["id"], "raise", item) != "wrote":
        return f"#{number}: the decisions item could not be published"
    ledger[lkey] = item["id"]
    return (f"#{number}: no fix round after {GATE_ROUND_CAP} failed reviews, "
            "one decisions item is on the board")


def gate_rounds_used(repo, number, ledger):
    """True when a pull request has used the reviews the rule gives it.

    A pull request that used them is re-cut into smaller pull requests
    or taken over by Shyam, so the lane sends it no 4th review of it as
    it is. The check is asked before every review, not only after a
    failed one: a new head with no verdict yet would otherwise be
    reviewed again.
    """
    count, _ = failed_reviews(repo, number, ledger)
    return count >= GATE_ROUND_CAP


def clear_gate_round_decision(repo, number, ledger):
    """Take the decisions item of a pull request off the board when it passes.

    Returns False when the item is still on the board. The ledger key
    stays, so the next pass retries the removal.
    """
    ledger.pop(f"roundcap:{repo}#{number}", None)
    lkey = f"rounds-decision:{repo}#{number}"
    if lkey not in ledger:
        return True
    item = gate_round_item(repo, number, "")
    if not DRY and alarms.route_update(DECISIONS_PATH, item["id"], "remove") != "wrote":
        return False
    ledger.pop(lkey, None)
    return True


def prune_round_caps(snapshot, ledger):
    """Drop the round cap keys of pull requests that are no longer open.

    A repository that is whole in the snapshot and short of the read
    limit is read whole, so a pull request missing from it is closed. A
    repository that is missing, stale or at the limit is unread or
    truncated, and keeps its keys.
    """
    repos = snapshot.get("repos") or {}
    for key in list(ledger):
        if not key.startswith("roundcap:"):
            continue
        value = ledger[key]
        if not isinstance(value, dict):
            del ledger[key]
            continue
        repo = value.get("repo")
        if repo not in repos or repos[repo].get("stale") is True \
                or len(repos[repo]["prs"]) >= OPEN_PR_LIMIT:
            continue
        if value.get("pr") not in [pr["number"] for pr in repos[repo]["prs"]]:
            del ledger[key]


def check_step(repo, proof_path):
    """The step a builder takes to put a passing check on its head.

    Only mac-ops writes a proof file, so only mac-ops is told to commit
    one. The other repositories publish their own check.
    """
    if repo == MAC_OPS_REPO:
        return (f"run the repo check (`python3 scripts/mac_ops_fast_check.py --proof {proof_path}`), "
                f"commit the proof file `{proof_path}` it writes")
    if repo == SRW_REPO:
        return "rely on srw/agent-check (do not run scripts/check.sh)"
    if repo == "shyamsivakumar/alpha-agent":
        return "run the repo's full local check (`timeout 900 bash scripts/check.sh`)"
    return "run the repo's full local check (up to `timeout 900`)"


def pr_paths(repo, number, changed_files=None):
    """The paths a pull request changed, or None when GitHub cannot say.

    Both names of a renamed file count. Moving `prompts/reviewer.md` to
    `archive/reviewer.md` removed prompt text, so a read that looked at the
    new name alone would let that pull request merge. A list shorter than
    the pull request's own changed-file count may have left the one prompt
    file out (the files endpoint stops at 3,000), so it is no list at all.
    """
    output = run(["gh", "api", "--paginate", "--slurp",
                  f"repos/{repo}/pulls/{number}/files?per_page=100"])
    try:
        pages = json.loads(output or "[]")
    except ValueError:
        return None
    entries = prompt_paths.page_entries(pages)
    if entries is None:
        return None
    if not prompt_paths.list_is_complete(entries, changed_files):
        return None
    return prompt_paths.entries_paths(entries)


def pr_changed_count(repo, number):
    """The pull request's own changed-file count, or None when unreadable.

    The count is what tells a complete file list from a capped one, so a list
    read without it is deferred rather than trusted.
    """
    output = run(["gh", "api", f"repos/{repo}/pulls/{number}"])
    try:
        pull = json.loads(output or "{}")
    except ValueError:
        return None
    count = pull.get("changed_files") if isinstance(pull, dict) else None
    return count if isinstance(count, int) else None


def api_json(endpoint):
    """One `gh api` read of an endpoint, parsed as JSON."""
    return json.loads(run(["gh", "api", endpoint]) or "{}")


def api_json_pages(endpoint):
    """Paginated `gh api --paginate --slurp` read, flattened into a validated list of dicts."""
    pages = json.loads(run(["gh", "api", "--paginate", "--slurp", endpoint]) or "[]")
    if not isinstance(pages, list):
        raise ValueError("expected paginated list")
    rows = []
    for page in pages:
        items = page if isinstance(page, list) else [page]
        for row in items:
            if not isinstance(row, dict):
                raise ValueError("expected dict entry in paginated reply")
            rows.append(row)
    return rows


def prompt_pull(repo, number, changed_files=None, base=None, head=None, attempts=2):
    """HOLD, CLEAR or UNKNOWN for the paths a pull request changed.

    The merge base and the head are pinned by the caller, so their trees are
    read first: a file list is read by pull-request number and describes
    whatever head GitHub holds at that moment, so a code-only revision could
    clear a prompt-changing head that is restored before the merge. An
    unreadable tree diff is retried, then UNKNOWN: the lane defers a passing
    pull request it cannot read instead of merging it blind.

    A caller with no pinned pair has only the file list, and a list that is
    unreadable or short is UNKNOWN.
    """
    if base and head:
        return prompt_paths.scan_diff(api_json, repo, base, head, attempts)
    try:
        count = changed_files if isinstance(changed_files, int) else pr_changed_count(repo, number)
    except (RuntimeError, ValueError, subprocess.SubprocessError):
        return prompt_paths.UNKNOWN
    for _ in range(max(1, attempts)):
        try:
            paths = pr_paths(repo, number, count)
        except (RuntimeError, ValueError, subprocess.SubprocessError):
            # A `gh` read that failed is retried, never guessed at.
            continue
        state = prompt_paths.prompt_scan(paths)
        if state != prompt_paths.UNKNOWN:
            return state
    return prompt_paths.UNKNOWN


def publish_decision(item):
    """Put one item on Shyam's decisions board, under the board's lock."""
    _check_cancelled()
    return alarms.route_update(DECISIONS_PATH, item["id"], "raise", item)


def loop_merge_item(repo, number, head):
    """The one item Shyam answers to merge loop code that passed its gate.

    The id keeps its `prompt-merge` prefix: a card already on the board is
    withdrawn by the key it was raised under.
    """
    key = CFG[repo]["key"]
    return {"id": f"prompt-merge-{key}-{number}", "group": "Coordinator", "kind": "action",
            "title": (f"{key}-{number} passed its gate in {repo}. It changes the loop's own code, "
                      "so it waits for the `merge:human-ok` label or your merge: merge it or close it."),
            "why": (f"Loop code never auto-merges without the label, so the lane stopped at the verdict on "
                    f"head {head[:8]} and merged nothing. Merge with "
                    f"`gh pr merge {number} -R {repo} --squash --match-head-commit {head}`.")}


OWNER_GRACE_HOURS = 6


def herdr_build_card(repo, number, head, need, detail=""):
    key = CFG[repo]["key"]
    item = {"id": f"herdr-build-{key}-{number}", "group": "Coordinator", "kind": "action",
            "title": f"{key}-{number} needs work on head {head[:8]}: {need}. The Herdr session builds {repo}, so no builder thread was sent it.",
            "why": f"{repo} has build set to here. Build the fix in the Herdr session and push to the pull request branch." + detail}
    if not DRY:
        publish_decision(item)
    return f"#{number}: {repo} is built in the Herdr session, board card raised"


def live_builder_thread(builder):
    if not builder:
        return False
    status = (t3("t3_thread_read", {"threadId": builder, "limit": 1}).get("thread") or {}).get("status")
    return status in ("running", "queued", "starting", "preparing", "waiting")


def owned_by_live_builder(repo, number, head, body, builder, ledger):
    marked = re.search(r"(?m)^Owner: ([A-Za-z0-9_.-]+)\s*$", body)
    if live_builder_thread(builder):
        owner = builder
    elif marked:
        owner = marked.group(1)
        key = f"owned-since:{repo}#{number}:{head}"
        if key not in ledger and not DRY:
            ledger[key] = time.time()
        if time.time() - ledger.get(key, time.time()) >= OWNER_GRACE_HOURS * 3600:
            journal_once("owner_grace_expired", repo, number, head, ledger,
                         f"owner-grace-expired:{repo}#{number}:{head}", owner=owner)
            return None
    else:
        return None
    journal_once("fix_skipped_owned", repo, number, head, ledger,
                 f"fix-skipped-owned:{repo}#{number}:{head}", owner=owner)
    return f"skip #{number}: {owner} owns the branch, no board card"


def withdraw_decision(item_id):
    """Take one item off Shyam's board, once the pull request is settled."""
    return alarms.route_update(DECISIONS_PATH, item_id, "remove", None)


def pull_settled(repo, number):
    """True only when the pull request itself says it is merged or closed.

    The open list the snapshot holds stops at 200 pull requests, so an older
    open request can fall outside it; absence from that list is not proof
    that Shyam settled it. Only the pull request's own state answers that,
    and a read that fails answers nothing: the card stays until the state is
    known rather than disappearing while its pull request is still open.
    """
    try:
        state = json.loads(run(["gh", "pr", "view", str(number), "-R", repo,
                                "--json", "state,mergedAt"]))
    except (subprocess.SubprocessError, RuntimeError, ValueError):
        return False
    if not isinstance(state, dict):
        return False
    return state.get("state") in ("MERGED", "CLOSED") or bool(state.get("mergedAt"))


def ticket_closed(repo, number):
    """True only when the ticket itself says it is closed.

    A close-failed card is settled by the ticket, not by the pull request
    that merged: the merge is what raised the card. A read that fails
    answers nothing, so the card stays until the state is known.
    """
    try:
        state = json.loads(run(["gh", "issue", "view", str(number), "-R", repo,
                                "--json", "state"]))
    except (subprocess.SubprocessError, RuntimeError, ValueError):
        return False
    return isinstance(state, dict) and state.get("state") == "CLOSED"


def close_failed_ticket(item, key):
    """The ticket a close-failed card names, or None when its title names none.

    The card's id carries the pull request whose close failed, not the
    ticket, and a pull request body can reference more than one ticket. The
    title `close_failed_item` writes names the one ticket the close was for,
    so that is the identity read here. A title that names none answers None
    and the card stays.
    """
    match = re.search(rf"closing {re.escape(key)}-(\d+) failed", str(item.get("title") or ""))
    return int(match.group(1)) if match else None


def unreviewed_ticket(item, key):
    match = re.search(rf"\(ticket {re.escape(key)}-(\d+)\)", str(item.get("title") or ""))
    return int(match.group(1)) if match else None


def card_candidate(item, lane_by_key, all_by_key, repos_by_dashed, open_prs):
    """What one board card is about, or None when this cleanup does not own it.

    A prompt-merge or gate-rounds card names a pull request, so a pull
    request still in the open list settles the question without a read. A
    re-cut, proof or herdr-build card names its pull request the same way,
    for any configured repository: a repository outside the snapshot has no
    open list, so its pull request is never assumed settled and
    `pull_settled` reads it. A close-failed card names the pull request whose close failed and is
    settled by the ticket its own title records. The close-failed lookup
    covers every configured repository, because the merge pass that raises
    those cards is not limited to the lane's repositories.
    """
    item_id = str(item.get("id") or "")
    match = re.fullmatch(r"prompt-merge-([A-Za-z0-9]+)-(\d+)", item_id)
    if match and match.group(1) in lane_by_key:
        repo, number = lane_by_key[match.group(1)], int(match.group(2))
        return None if (repo, number) in open_prs else ("pull", repo, number)
    match = re.fullmatch(r"lane-gate-rounds-(.+)-(\d+)", item_id)
    if match and match.group(1) in repos_by_dashed:
        repo, number = repos_by_dashed[match.group(1)], int(match.group(2))
        return None if (repo, number) in open_prs else ("pull", repo, number)
    match = re.fullmatch(r"(?:recut|proof|herdr-build)-([A-Za-z0-9]+)-(\d+)", item_id)
    if match and match.group(1) in all_by_key:
        repo, number = all_by_key[match.group(1)], int(match.group(2))
        return None if (repo, number) in open_prs else ("pull", repo, number)
    match = re.fullmatch(r"lane-close-failed-([A-Za-z0-9]+)-(\d+)", item_id)
    if match and match.group(1) in all_by_key:
        ticket = close_failed_ticket(item, match.group(1))
        return None if ticket is None else ("ticket", all_by_key[match.group(1)], ticket)
    match = re.fullmatch(r"lane-merged-unreviewed-([A-Za-z0-9]+)-(\d+)", item_id)
    if match and match.group(1) in all_by_key:
        ticket = unreviewed_ticket(item, match.group(1))
        return None if ticket is None else ("ticket", all_by_key[match.group(1)], ticket)
    return None


def reconcile_prompt_items(snapshot):
    """Take settled asks off the board.

    This is the one place a card is withdrawn, and it owns these kinds: a
    prompt merge ask whose pull request Shyam merged or closed, a gate-rounds
    ask whose pull request is settled, a re-cut, proof or herdr-build card
    whose pull request is merged or closed, and a close-failed or merged-unreviewed
    card whose ticket is closed. A pull request Shyam settled between two passes is not in the
    snapshot any more, so no per-pull-request action ever reaches its item:
    the board would keep asking for work that is done. The items are read
    once here and the stale ones are removed by the key and number their id
    carries. A request that left the capped open list without being settled
    is still open, so each candidate's own state is read before its card
    goes. Return how many were removed.
    """
    boards = []
    for path in (Path(DECISIONS_PATH), alarms.board_for(DECISIONS_PATH, "prompt-merge-MO-0")):
        try:
            boards.append(alarms.read_board(path)[1])
        except OSError:
            continue
    items = {str(i.get("id")): i for b in boards if isinstance(b, dict)
             for i in b.get("items") or [] if isinstance(i, dict)}.values()
    repos_by_key = {CFG[repo]["key"]: repo for repo in CFG if repo in LANE_REPOS}
    all_by_key = {CFG[repo]["key"]: repo for repo in CFG}
    repos_by_dashed = {repo.replace("/", "-"): repo for repo in CFG if repo in LANE_REPOS}
    open_prs = {(repo, pull["number"]) for repo, data in snapshot["repos"].items()
                for pull in data["prs"]}
    removed = 0
    for item in items:
        item_id = str(item.get("id") or "")
        candidate = card_candidate(item, repos_by_key, all_by_key, repos_by_dashed, open_prs)
        if candidate is None:
            continue
        if DRY:
            continue
        kind, repo, number = candidate
        # Absent from the capped list is not settled: confirm it on the pull
        # request or the ticket, and leave the card when the state cannot be
        # read.
        if kind == "pull":
            if not pull_settled(repo, number):
                continue
        elif not ticket_closed(repo, number):
            continue
        if withdraw_decision(item_id) == "wrote":
            removed += 1
    return removed


def prompt_pass(repo, number, head, prompt, labels=()):
    """What the lane does with a passing pull request's path state.

    Loop code waits for the release label or Shyam's merge (Refs #543).
    Prompt, skill and playbook text merges on its verdict like any other
    change (Refs #1296). A dry run writes nothing at all, and an unknown list
    defers to the next run rather than merging blind. None means the merge
    may go ahead.
    """
    if prompt == prompt_paths.UNKNOWN:
        return (f"skip #{number}: gate PASS, the changed-file list could not be read on "
                f"head {head[:8]}, next run retries")
    if prompt != prompt_paths.LOOP_HOLD or repo != LOOP_REPO:
        return None
    if any(label.get("name") == LOOP_RELEASE_LABEL for label in labels):
        return None
    if DRY:
        return f"DRY hold #{number} {head}"
    if publish_decision(loop_merge_item(repo, number, head)) != "wrote":
        return f"skip #{number}: loop code change, the decisions item could not be written"
    return f"skip #{number}: gate PASS, loop code change, Shyam merges"


def base_moved_item(repo, number, head, landed, base):
    """The item Shyam answers when a merge landed on a base nobody reviewed.

    The merge API pins no base, so the guard reads the base again after the
    merge; a merge that landed elsewhere is not silently reported as a merge
    on the reviewed base. The item is what makes that reach Shyam instead of
    a log line nobody reads.
    """
    key = CFG[repo]["key"]
    return {"id": f"base-moved-{key}-{number}", "group": "Coordinator", "kind": "action",
            "title": (f"{key}-{number} merged into `{landed}`, not the reviewed `{base}`: "
                      f"read head {head[:8]} and decide whether to keep it."),
            "why": ("The merge call pins the head only, so a retarget inside the last moment before "
                    "it cannot be refused by the merge. Nothing was closed and main was not "
                    "fast-forwarded. Inspect the merged diff for prompt files before keeping it.")}


LANDED_ELSEWHERE = {}


def merge_on_reviewed_base(repo, number, head, base):
    """Merge one pull request only when its base is still the reviewed one.

    `--match-head-commit` pins the head, and nothing in the merge call pins
    the base: a retarget leaves the head where it is. Two things guard the
    interval around the merge. The base and head are read once immediately
    before it, and a pull request that moved merges nothing. The base is read
    once more after it: a merge cannot pin its base, so a retarget that slipped
    into that interval would otherwise be reported as a merge on the reviewed
    base. A merge that landed on another base is reported as one that is not
    the reviewed review's, and the caller closes nothing and fast-forwards
    nothing, so the outcome Shyam reads is never "merged as reviewed" for a
    base nobody reviewed.
    Return (merged, note): merged means the merge was issued onto the reviewed
    base; note is the line the pass prints.

    The residue this cannot remove, and why it is accepted:

    The merge call pins the head and squashes, and the pull request carries the
    base. So a retarget landing between the read above and the merge below is
    merged into the new base, and the read after it reports that instead of
    claiming a merge on the reviewed base. No GitHub merge call pins a base and
    a head together: the `merges` endpoint names the base but cannot squash and
    takes a head commit, and pushing the squash by hand bypasses the pull
    request merge and is refused where direct pushes are restricted. Six
    designs along those lines were built, each losing one of the properties
    this rule needs, which is why the ticket's own merge is the one kept.

    Who reaches the window: retargeting a pull request needs write access to
    the repository, so on a private repository it is the owner racing his own
    two calls, not an outsider. The prompt rule itself is unaffected: the
    classification decides on the pull request's own diff, and anything the
    pull request introduces against the base this review read still holds.
    """
    current = json.loads(run(["gh", "pr", "view", str(number), "-R", repo,
                              "--json", "baseRefName,headRefOid,mergeable"])) or {}
    held = (f"#{number}: gate PASS, but it conflicts with {base}; the rebase lane "
            f"owns it, no merge until it is")
    if current.get("baseRefName") != base or current.get("headRefOid") != head:
        journal_event("merge_held", repo, number, head,
                      reason="base moved" if current.get("baseRefName") != base else "head moved")
        return False, (f"skip #{number}: gate PASS, but the pull request moved (base {base} -> "
                       f"{current.get('baseRefName')}, head {head[:8]} -> "
                       f"{str(current.get('headRefOid'))[:8]}); nothing merged, the next pass reviews it")
    if current.get("mergeable") == "CONFLICTING":
        return False, held
    try:
        run(["gh", "pr", "merge", str(number), "-R", repo, "--squash", "--match-head-commit", head])
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        after = json.loads(run(["gh", "pr", "view", str(number), "-R", repo,
                                "--json", "state,mergeable"])) or {}
        if after.get("mergeable") == "CONFLICTING" and after.get("state") != "MERGED":
            return False, held
        if after.get("state") != "MERGED":
            raise
    landed = json.loads(run(["gh", "pr", "view", str(number), "-R", repo,
                             "--json", "baseRefName"])) or {}
    if landed.get("baseRefName") != base:
        # The pull request cannot be retargeted once it is merged, so the base
        # it names now is the base the merge landed on. The item puts that in
        # front of Shyam; the pass itself claims no merge.
        LANDED_ELSEWHERE[(repo, number, head)] = landed.get("baseRefName")
        published = publish_decision(base_moved_item(repo, number, head,
                                                     landed.get("baseRefName"), base))
        return False, (f"critical #{number}: the merge landed on base "
                       f"{landed.get('baseRefName')}, not the reviewed {base}; nothing closed, "
                       f"nothing fast-forwarded, Shyam has the item ({published})")
    return True, f"#{number}: merged {head}"
def message_title(repo, number, action, head):
    """The title of one message about one head of one pull request.

    The queue names a message by its title and its target, so the head is in
    the title: two heads of one pull request are two messages to the same
    builder thread, and the second must not be read as a copy of the first.
    The whole head is in the title, because two heads can share a short
    prefix and their messages are still two messages. Two passes over one
    head keep one title, so they still queue once.
    """
    return f"{CFG[repo]['key']}#{number} {action} {head}"


def superseded_by(repo, number, issue):
    """True when a newer open pull request names the same ticket.

    A pull request the board replaced with a newer one for the same ticket
    is superseded: its findings belong to the newer work, and a message to
    it is a message nobody reads.
    """
    for other in SNAPSHOT["repos"][repo]["prs"]:
        if other["number"] <= number or other.get("isDraft"):
            continue
        if re.search(rf"\bRefs #{issue}\b", other.get("body") or ""):
            return True
    return False


def shyam_review_hold(repo, pr, issue):
    """True when merge:shyam-review holds PR or any referenced issue, False when clear, None when unreadable."""
    if gate_policy.has_shyam_review_label(pr.get("labels")):
        return True
    targets = list(dict.fromkeys(([str(issue)] if issue else []) + re.findall(r"\bRefs #(\d+)", pr.get("body") or "")))
    if not targets:
        return False
    unknown = False
    for target in targets:
        record = issue_record(SNAPSHOT, repo, target)
        if record is not None and isinstance(record.get("labels"), list):
            if gate_policy.has_shyam_review_label(record["labels"]):
                return True
            continue
        try:
            row = read_json(["gh", "issue", "view", str(target), "-R", repo, "--json", "labels"])
        except (RuntimeError, ValueError):
            unknown = True
            continue
        if not isinstance(row, dict) or not isinstance(row.get("labels"), list):
            unknown = True
            continue
        if gate_policy.has_shyam_review_label(row["labels"]):
            return True
    return None if unknown else False


def merge_passed_pr(repo, number, head, pr, issue, gate, ledger):
    status = publisher_status(repo, pr)
    if status not in (None, "success"):
        return f"#{number}: gate PASS, srw/agent-check is {status}, no merge until it is"
    # Loop code waits for its release label (Refs #543). Prompt, skill and
    # playbook text merges on its verdict like any other change (Refs #1296),
    # so its merge is journaled as a prompt merge on the board.
    prompt = prompt_pull(repo, number, pr.get("changedFiles"), pr.get("baseRefName") or "main", head)
    held = prompt_pass(repo, number, head, prompt, pr.get("labels") or [])
    if held:
        if prompt == prompt_paths.LOOP_HOLD:
            journal_once("merge_held", repo, number, head, ledger,
                         f"journal-held:{repo}#{number}:{head}:loop code hold", reason="loop code hold")
        return held
    # Main's gate-round bookkeeping: the round's decisions item must leave
    # the board before the merge, or the merge waits.
    if not clear_gate_round_decision(repo, number, ledger):
        return f"#{number}: gate PASS, the decisions item could not be taken off the board, no merge until it is"
    if merge_mode(repo, CFG[repo]) in ("manual", "ascend"):
        journal_once("merge_held", repo, number, head, ledger,
                     f"journal-held:{repo}#{number}:{head}:manual repo", reason="manual repo")
        return manual_merge_ask(repo, number, head)
    shyam_hold = shyam_review_hold(repo, pr, issue)
    if shyam_hold is None:
        return f"#{number}: gate PASS, {gate_policy.SHYAM_REVIEW_LABEL} check could not read issue labels, no merge until it is"
    if shyam_hold:
        journal_once("merge_held", repo, number, head, ledger,
                     f"journal-held:{repo}#{number}:{head}:{gate_policy.SHYAM_REVIEW_HOLD}",
                     reason=gate_policy.SHYAM_REVIEW_HOLD)
        return manual_merge_ask(repo, number, head, label=gate_policy.SHYAM_REVIEW_LABEL)
    base = pr.get("baseRefName") or "main"
    if DRY:
        return f"DRY merge #{number} {head}"
    # A retarget moves the pull request onto another base without moving
    # its head, and the same head can then introduce prompt text it did
    # not introduce against the base this pass classified. The base and
    # head are read again inside the merge step, as close to the merge as
    # the merge can be guarded: a pull request that moved merges nothing.
    merged, note = merge_on_reviewed_base(repo, number, head, base)
    landed = LANDED_ELSEWHERE.pop((repo, number, head), None)
    if merged or landed:
        journal_merged(repo, number, head, ledger,
                       thread=gate["threadId"], base=base, landed_base=landed or base,
                       **({"prompt": True} if prompt == prompt_paths.HOLD else {}))
    if not merged:
        return note
    close_after_merge(repo, number, head, issue, gate, ledger)
    return note


def manual_merge_ask(repo, number, head, label=None):
    key = CFG[repo]["key"]
    detail = f"Held by `{label}`: review and merge it or send it back." if label else "This repository merges by hand: merge it or send it back."
    item = {"id": f"manual-merge-{key}-{number}", "group": "Coordinator", "kind": "action",
            "title": f"{key}-{number} passed its gate in {repo}. {detail}",
            "why": f"Nothing merged. Merge with `gh pr merge {number} -R {repo} --squash --match-head-commit {head}`."}
    if not DRY:
        publish_decision(item)
    return f"#{number}: gate PASS, {'held by ' + label if label else 'manual merge'}, decisions item raised"


def after_merge(repo, number, head, issue, gate):
    if issue:
        ref = f"{repo}#{issue}"
        output = run(["ticket", "close", ref, "--pr", str(number), "--head", head,
                      "--gate-thread", gate["threadId"]])
        if "is already closed" in output:
            print(f"already-closed:{ref}: {output}")


def failed_checklist_lines(repo, number, issue, exc):
    try:
        stopped = close_check.blocking(close_check.run_check(repo, number, int(issue))["items"])
    except RuntimeError as err:
        return [f"the checklist could not be read: {err}"]
    if stopped:
        return [f"{item['item']}: {item['status']} - {item['detail']}" for item in stopped]
    return [line.strip() for line in f"{exc.output or ''}\n{exc.stderr or ''}".splitlines() if line.strip()]


def close_failed_item(repo, number, head, issue, failed):
    key = CFG[repo]["key"]
    why = "The lane tried the close once and does not retry it every pass."
    if failed:
        why += f" The close checklist said: {'; '.join(failed)}"
    return {"id": f"lane-close-failed-{key}-{number}", "group": "Coordinator", "kind": "action",
            "title": (f"{key}-{number} is merged at head {head[:8]} but closing {key}-{issue} failed: "
                      "check why and close the ticket yourself."),
            "why": why}


def settle_ticket_threads(repo, number, issue, ledger):
    owned = re.compile(rf"(?:fix|check|continue|gate|vote|regate):{re.escape(repo)}#{number}:|ticket:{re.escape(repo)}#{re.escape(str(issue))}(?::a\d+)?$")
    for key, thread in sorted(stall_receipts().items()):
        lkey = f"ticket-settled:{thread}"
        if DRY or lkey in ledger or not isinstance(thread, str) or not owned.match(key):
            continue
        try:
            status = (t3("t3_thread_read", {"threadId": thread, "limit": 1}).get("thread") or {}).get("status")
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
            print(f"CLOSE {thread}: thread unread ({exc}); left for the next pass")
            continue
        if status not in LIVE_THREAD_STATUSES and settle_dead_run(thread):
            ledger[lkey] = "settled"


CLOSE_TRANSIENT_RETRIES = 3


def close_after_merge(repo, number, head, issue, gate, ledger, merged_at=None):
    lkey = f"after-merge:{repo}#{number}:{head}"
    tkey = f"close-retries:{repo}#{number}:{head}"
    try:
        after_merge(repo, number, head, issue, gate)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        err_text = f"{getattr(exc, 'output', '') or ''}\n{getattr(exc, 'stderr', '') or ''}".lower()
        permanent = (isinstance(exc, subprocess.CalledProcessError)
                     and (exc.returncode == 2 or "refused:" in err_text)
                     and "timed out" not in err_text
                     and "t3 call " not in err_text)
        transient = isinstance(exc, subprocess.TimeoutExpired) or not permanent
        tries = int(ledger.get(tkey, 0) or 0) + 1
        if transient and tries < CLOSE_TRANSIENT_RETRIES:
            ledger[tkey] = tries
            print(f"{CFG.get(repo, {}).get('key', repo):5} #{number}: transient close failure ({tries}/{CLOSE_TRANSIENT_RETRIES}), will retry")
            return False
        ledger.pop(tkey, None)
        ledger[lkey] = "close failed"
        failed = (failed_checklist_lines(repo, number, issue, exc)
                  if isinstance(exc, subprocess.CalledProcessError)
                  else [f"ticket close timed out: {exc}"])
        publish_decision(close_failed_item(repo, number, head, issue, failed))
        return False
    ledger.pop(tkey, None)
    ledger[lkey] = "closed"
    record_verify_fix(repo, number, head, issue, ledger, merged_at=merged_at)
    settle_ticket_threads(repo, number, issue, ledger)
    try:
        fast_forward_main(repo)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, RuntimeError) as exc:
        print(f"{CFG[repo]['key']:5} #{number}: ticket closed, main not fast-forwarded: {exc}")
    return True


UNREVIEWED_REASONS = {
    "absent": "no gate attempt for this head has a recorded base, so the merge cannot be tied to a reviewed base",
    "none": "the gate reply on this head is not a complete PASS (it needs PROVIDES, CHECK and VERDICT lines)",
    "FAIL": "the gate on this head said FAIL",
    "SPLIT": "two gates on this head disagreed",
    "running": "a gate on this head is still running",
}


def merged_without_gate_item(repo, number, head, issue, verdict):
    key = CFG[repo]["key"]
    return {"id": f"lane-merged-unreviewed-{key}-{number}", "group": "Coordinator", "kind": "action",
            "title": (f"{key}-{number} is merged at head {head[:8]} without a gate PASS the lane can tie to the merge, "
                      f"so its ticket stays open (ticket {key}-{issue}): check the merge and close the ticket yourself."),
            "why": ("The lane closes a ticket only after a merge whose head the recorded gate attempt passed. "
                    f"Here {UNREVIEWED_REASONS[verdict]}.")}


SETTLE_LOOKBACK_DAYS = 3
SETTLE_PR_LIMIT = 300


def settle_merged_prs(repo, ledger):
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - SETTLE_LOOKBACK_DAYS * 86400))
    merged = json.loads(run(["gh", "pr", "list", "-R", repo, "--state", "merged",
                             "--search", f"merged:>={since[:10]}", "--limit", str(SETTLE_PR_LIMIT),
                             "--json", "number,headRefOid,body,mergedAt,baseRefName"]) or "[]")
    if len(merged) == SETTLE_PR_LIMIT:
        print(f"SETTLE TRUNCATED {repo}: {SETTLE_PR_LIMIT} merged PRs since {since[:10]}, "
              "older merges in the window are not settled")
    for pr in merged:
        if (pr.get("mergedAt") or "") < since:
            continue
        number, head = pr["number"], pr["headRefOid"]
        lkey = f"after-merge:{repo}#{number}:{head}"
        found = re.search(r"\bRefs #(\d+)", pr.get("body") or "")
        ticketed = found and issue_record(SNAPSHOT, repo, found.group(1)) is not None
        if not ticketed:
            journal_merged(repo, number, head, ledger, event="merged_outside_lane", ticket=None)
            continue
        if lkey in ledger:
            if ledger[lkey] == "closed":
                settle_ticket_threads(repo, number, found[1], ledger)
            continue
        if DRY:
            print(f"DRY after-merge #{number}")
            continue
        verdict, gate, _ = gate_verdict(repo, number, head, pr["baseRefName"], ledger)
        if verdict == "running":
            continue
        journal_merged(repo, number, head, ledger, event="merged_outside_lane",
                       thread=gate["threadId"] if gate else None, verdict=verdict,
                       ticket=found.group(1))
        if verdict == "PASS":
            if close_after_merge(repo, number, head, found.group(1), gate, ledger, merged_at=pr.get("mergedAt")):
                print(f"{CFG[repo]['key']:5} #{number}: merged earlier, ticket closed and main fast-forwarded")
            else:
                print(f"{CFG[repo]['key']:5} #{number}: merged earlier, close failed, board item raised")
        else:
            publish_decision(merged_without_gate_item(repo, number, head, found.group(1), verdict))
            ledger[lkey] = "item raised"


def merge_wait_item(repo, number, head, passes):
    key = CFG[repo]["key"]
    return {"id": f"merge-pass-stuck-{key}-{number}", "group": "Coordinator", "kind": "action",
            "title": f"{key}-{number} has a gate PASS on head {head[:8]} and is still unmerged after {passes} passes: check why and merge it.",
            "why": "The merge pass tried each pass and the merge was refused or failed."}


def merge_candidates(repo, ledger):
    receipts = stall_receipts()
    for key, thread in sorted(receipts.items()):
        found = re.fullmatch(r"gate:(.+)#(\d+):([0-9a-f]{40})", key)
        if (found and found[1] == repo and receipts.get(f"brief:{thread}") == "lane-merges"
                and f"merge-pass:{key[5:]}:{thread}" not in ledger):
            yield int(found[2]), found[3], thread, receipts.get(f"base:{thread}")


def merge_pass(repo, ledger):
    for number, head, thread, base in merge_candidates(repo, ledger):
        _check_cancelled()
        verdict, gate, reply = gate_verdict(repo, number, head, base, ledger)
        settled = f"merge-pass:{repo}#{number}:{head}:{thread}"
        if verdict in ("running", "none", "absent"):
            continue
        size = fail_size(repo, number, head, ledger, reply) if verdict == "FAIL" else "ok"
        journal_verdict(repo, number, head, verdict, gate, ledger, report=reply, size=size, base=base)
        if verdict == "SPLIT":
            journal_once("merge_held", repo, number, head, ledger,
                         f"journal-held:{repo}#{number}:{head}:split", reason="split")
            print(f"{CFG[repo]['key']:5} {gate_split_decision(repo, number, head)}")
        if verdict in ("FAIL", "SPLIT"):
            ledger[settled] = verdict
            continue
        pr, skip = pr_action_skip(repo, number)
        if skip:
            ledger[settled] = skip
            continue
        if gate_verdict(repo, number, head, pr["baseRefName"], ledger)[0] != "PASS":
            continue
        found = re.search(r"\bRefs #(\d+)", pr.get("body") or "")
        wait = f"merge-wait:{repo}#{number}:{head}"
        ledger[wait] = ledger.get(wait, 0) + 1
        if ledger[wait] >= MERGE_WAIT_PASSES:
            publish_decision(merge_wait_item(repo, number, head, ledger[wait]))
        note = merge_passed_pr(repo, number, head, pr, found[1] if found else None, gate, ledger)
        print(f"{CFG[repo]['key']:5} {note}")
        if not note.endswith("no merge until it is"):
            ledger[settled] = note
            PASS_PRS.pop(repo, None)
            if ledger.pop(wait) >= MERGE_WAIT_PASSES:
                withdraw_decision(merge_wait_item(repo, number, head, 0)["id"])


def restrict_merge_repos(allowed):
    global MERGE_REPOS
    MERGE_REPOS = [repo for repo in MERGE_REPOS if allowed is None or repo in allowed]


def merge_passes(ledger):
    for repo in MERGE_REPOS:
        if repo not in gate_policy.LANE_REPOS:
            with item_boundary(repo, "merge-pass", ledger):
                merge_pass(repo, ledger)


def pr_pass(repo, ledger):
    if repo not in CFG or not isinstance(CFG.get(repo), dict) or not CFG[repo].get("key"):
        return
    try:
        prs = open_prs(repo)
    except (RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f"{CFG[repo]['key']:5} pr-pass skipped: open PR list unreadable ({exc})")
        return
    if not isinstance(prs, dict):
        return
    numbers = sorted(
        n for n, p in prs.items()
        if isinstance(n, int) and isinstance(p, dict)
        and p.get("isDraft") is False
        and isinstance(p.get("body"), str)
        and isinstance(p.get("headRefOid"), str) and p["headRefOid"]
    )
    if not numbers:
        return
    try:
        issues = read_json(["gh", "issue", "list", "-R", repo, "--state", "open", "--limit", "200",
                            "--json", "number,title,labels,state"])
    except (RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(f"{CFG[repo]['key']:5} pr-pass skipped: open issue list unreadable ({exc})")
        return
    if not isinstance(issues, list) or any(
        not isinstance(item, dict) or not isinstance(item.get("number"), int)
        or not isinstance(item.get("labels", []), list)
        or any(not isinstance(lbl, dict) or not isinstance(lbl.get("name"), str)
               for lbl in item.get("labels", []))
        for item in issues
    ):
        print(f"{CFG[repo]['key']:5} pr-pass skipped: open issue list malformed")
        return
    SNAPSHOT.setdefault("repos", {})[repo] = {"prs": list(prs.values()), "issues": issues}
    for number in numbers:
        _check_cancelled()
        with item_boundary(repo, number, ledger):
            result = act_on_pr(repo, number, ledger, allow_merge_repo=True)
            if result is not None:
                print(f"{CFG[repo]['key']:5} {result}")


def pr_passes(ledger):
    for repo in MERGE_REPOS:
        if repo not in LANE_REPOS and repo not in gate_policy.LANE_REPOS:
            with item_boundary(repo, "pr-pass", ledger):
                pr_pass(repo, ledger)


def closed_ticket_reason(repo, issue):
    try:
        row = read_json(["gh", "issue", "view", issue, "-R", repo, "--json", "state,stateReason"])
    except RuntimeError:
        return None
    if (row.get("state") or "").upper() != "CLOSED":
        return ""
    return (row.get("stateReason") or "").lower()


def prereview_findings(repo, number, head, body, builder, proof_path, ledger):
    """Send the findings of a head's pre-review to its builder, once, before the gate.

    A pre-review that is clean, unreadable or malformed holds nothing back:
    it is journaled and the gate goes on. A pull request owned by a live
    builder or an `Owner:` session gets the findings in the journal and no card.
    """
    sent = f"prereview-fix:{repo}#{number}:{head}"
    thread = (json.load(open(RECEIPTS)) if os.path.exists(RECEIPTS) else {}).get(f"prereview:{repo}#{number}:{head}")
    if not thread or sent in ledger:
        return None
    try:
        if gate_in_flight(thread):
            return None
        reply = last_reply(thread)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        journal_once("prereview_skipped", repo, number, head, ledger, sent, reason="the pre-review could not be read")
        return None
    lines = [line.strip() for line in reply.splitlines()]
    if "PREREVIEW: CLEAN" in lines:
        if not DRY:
            ledger[sent] = "clean"
        return None
    if "PREREVIEW: FINDINGS" not in lines:
        journal_once("prereview_skipped", repo, number, head, ledger, sent, reason="the reply has no PREREVIEW line")
        return None
    findings = "\n".join(line for line in reply.splitlines() if line.strip() != "PREREVIEW: FINDINGS")[-6000:]
    journal_event("prereview_findings", repo, number, head, findings=findings)
    if CFG[repo].get("build") == "here":
        owned = owned_by_live_builder(repo, number, head, body, builder, ledger)
        if owned:
            if not DRY:
                ledger[sent] = "journaled"
            return owned
        card = herdr_build_card(repo, number, head, "the pre-review listed failure paths", "\n\n" + findings)
        if not DRY:
            ledger[sent] = "card"
        return card
    if not builder:
        journal_once("prereview_skipped", repo, number, head, ledger, sent, reason="the findings have no builder thread to go to")
        return None
    msg = (f"The independent pre-review of PR #{number} at {head} listed failure paths. Push fixes in this single round: change only the lines a finding names to fix each real issue, "
           f"{check_step(repo, proof_path)}, push, set "
           "`Builder check: PASS <full new head sha>` on its own line in the PR body, and report the new head. Do not run an extra self-gate loop. 45 minutes at most.\n\n" + findings)
    return f"#{number} prereview fix: " + send(builder, msg, message_title(repo, number, "pre-review findings", head), ledger, sent, pr_number=number)


def latest_fixer(receipts, key):
    retries = [k for k in receipts if k.startswith(key + ":retry") and k[len(key) + 6:].isdigit()]
    return receipts.get(max(retries, key=lambda k: int(k[len(key) + 6:]), default=key))


def read_queue():
    try:
        return json.loads(Path(QUEUE).read_text())
    except FileNotFoundError:
        return {"items": []}


def retry_idle_fixer(repo, number, head, message, ledger, fix_key, receipts):
    key = f"continue:{repo}#{number}:{head}"
    retry = f"{key}:resend"
    second, dropped = receipts.get(retry), dropped_ledger_item(ledger.get(retry))
    thread_id = second or (None if dropped else latest_fixer(receipts, key) or latest_fixer(receipts, fix_key))
    if not dropped and (not thread_id or (retry in ledger and not second)):
        return f"skip #{number}: fixer is queued or has no dispatch receipt"
    legacy_id = re.search(r"#(\d+)", str(ledger.get(key, "")))
    if legacy_id and not (second or dropped) and any(row["id"] == int(legacy_id[1]) for row in read_queue()["items"]):
        return f"skip #{number}: continuation is still queued"
    thread = t3("t3_thread_read", {"threadId": thread_id, "limit": 1}).get("thread") or {} if thread_id else {}
    status = thread.get("status")
    if not dropped and status not in ("completed", "interrupted", "failed"):
        return f"skip #{number}: gate findings for this head are already with the fixer ({status})"
    if second or dropped:
        card = f"fix-idle:{repo}#{number}"
        if not DRY and ledger.get(card) != head:
            item = {"id": f"lane-fix-idle-{CFG[repo]['key']}-{number}", "group": "Coordinator", "kind": "action",
                    "title": f"{repo}#{number} needs its owner to finish the fixes on {head[:8]}",
                    "why": "The replacement fixer ended or failed to launch before the PR head changed."}
            if publish_decision(item) == "wrote":
                ledger[card] = head
                journal_event("fix_idle", repo, number, head, thread=thread_id)
        return f"#{number}: replacement fixer ended without a new head"
    recorded_model = (receipts.get(f"model:{thread_id}") or {}).get("model")
    models = {model.split("/")[-1] for model in (thread.get("model"), recorded_model) if model}
    if not models:
        return f"skip #{number}: the last fixer's model is unknown"
    return f"#{number} resend: " + send(thread_id, message, message_title(repo, number, "continue", head), ledger,
                                        retry, repo=repo, pr_number=number, force_fresh=True, worktree_only=True,
                                        excluded_models=models, expected_head=head)


def act_on_pr(repo, number, ledger, allow_merge_repo=False):
    if repo not in LANE_REPOS and not (allow_merge_repo and repo in MERGE_REPOS):
        return None
    pr = next((p for p in SNAPSHOT.get("repos", {}).get(repo, {}).get("prs", []) if p["number"] == number), {})
    if pr.get("state") != "OPEN":
        return None
    current_pr, skip = pr_action_skip(repo, number)
    if skip:
        if current_pr.get("state") in ("MERGED", "CLOSED") and not DRY:
            # The pull request says it is settled, so its merge ask is
            # answered by whoever settled it. A state that did not come back
            # says nothing, so the card stays: an unread state is not a
            # closed pull request.
            withdraw_decision(f"prompt-merge-{CFG[repo]['key']}-{number}")
        return skip
    pr = {**pr, **current_pr}
    head, body = pr["headRefOid"], pr.get("body") or ""
    issue, builder = builder_thread(repo, body)
    closed = False
    if (issue and superseded_by(repo, number, int(issue))
            and gate_verdict(repo, number, head, pr.get("baseRefName") or "main", ledger)[0] != "PASS"):
        return f"skip #{number}: superseded by a newer pull request for #{issue}"
    proof_path = f"evidence/{CFG[repo]['key']}-{issue}/check-proof.md" if issue else "evidence/check-proof.md"
    if issue:
        record = issue_record(SNAPSHOT, repo, issue)
        if record is not None and issue_held(record):
            return None
        if record is None:
            reason = closed_ticket_reason(repo, issue)
            if reason is None:
                return f"skip #{number}: ticket #{issue} is not in the open snapshot and its state could not be read"
            if reason == "not_planned":
                key = f"closed-not-planned:{repo}#{number}:{head}"
                if not DRY and key not in ledger:
                    ledger[key] = "item raised"
                    publish_decision({"id": f"closed-not-planned-{CFG[repo]['key']}-{number}", "group": "Coordinator", "kind": "action",
                        "title": f"{CFG[repo]['key']}-{number} at head {head[:8]} refers to ticket #{issue}, which was closed as not planned: merge it or close it.",
                        "why": "The lane merges a pull request whose ticket closed as completed, and holds one whose ticket closed as not planned."})
                return f"#{number}: ticket #{issue} closed as not planned, no merge, decisions item raised"
            if reason != "completed":
                return None
            closed = True
    status = publisher_status(repo, pr)
    check_ok = status == "success" if status else f"Builder check: PASS {head}" in body
    if closed and (pr.get("mergeable") == "CONFLICTING" or not check_ok):
        return None
    if (status in ("missing", "pending", "error") and pr.get("mergeable") != "CONFLICTING"
            and getattr(_WORKER_CANCEL, "floor_fixes", None) is None):
        return f"#{number}: srw/agent-check is {status} on head {head}, waiting, no merge until it is success"
    if pr.get("mergeable") == "CONFLICTING" or not check_ok:
        why = "it conflicts with main" if pr.get("mergeable") == "CONFLICTING" else f"it has no passing check on head {head}"
        if CFG[repo].get("build") == "here":
            return owned_by_live_builder(repo, number, head, body, builder, ledger) or herdr_build_card(repo, number, head, why)
        msg = (f"Coordinator: PR #{number} cannot be gated because {why}. Update the branch from origin/main if needed, "
               f"{check_step(repo, proof_path)}, push, set "
               "`Builder check: PASS <full new head sha>` on its own line in the PR body, and report the head. 45 minutes at most; every command under `timeout 300` (full repo check up to `timeout 900`).")
        return f"#{number} fix-check: " + send(builder or "", msg, message_title(repo, number, "check", head), ledger, f"check:{repo}#{number}:{head}", pr_number=number, worktree_only=True)
    findings = prereview_findings(repo, number, head, body, builder, proof_path, ledger)
    if findings:
        return findings
    base = pr.get("baseRefName") or "main"
    verdict, gate, reply = gate_verdict(repo, number, head, base, ledger)
    if closed and verdict != "PASS":
        return None
    if verdict == "running":
        return f"#{number}: gate running"
    size = fail_size(repo, number, head, ledger, reply) if verdict == "FAIL" else "ok"
    if gate:
        journal_verdict(repo, number, head, verdict, gate, ledger, report=reply, size=size, base=base)
    if verdict == "SPLIT":
        journal_once("merge_held", repo, number, head, ledger,
                     f"journal-held:{repo}#{number}:{head}:split", reason="split")
        return gate_split_decision(repo, number, head)
    if verdict == "PASS":
        return merge_passed_pr(repo, number, head, pr, "" if closed else issue, gate, ledger)
    if verdict == "FAIL":
        # The failed review in hand is one after the reviews the pull
        # request already had. The convergence rule gives it three
        # reviews: the first review and the two fix rounds it can answer.
        # The cap is asked before the same-head retry, so a pull request
        # at the cap is never sent "Continue fixing".
        reviews = record_failed_review(repo, number, head, ledger)
        if reviews >= GATE_ROUND_CAP and not waive_round_cap(repo, number, head, pr, ledger):
            if no_open_findings(reply, head):
                prompt = prompt_pull(repo, number, pr.get("changedFiles"), base, head)
                if prompt == prompt_paths.UNKNOWN:
                    return (f"skip #{number}: gate FAIL at round cap, the changed-file list could not be read on "
                            f"head {head[:8]}, next run retries")
                if prompt != prompt_paths.HOLD:
                    return merge_passed_pr(repo, number, head, pr, issue, gate, ledger)
            return gate_round_decision(repo, number, head, ledger, gate)
        if (issue and route_for(classify_failure(reply, size, {})) == "recut" and CFG[repo].get("build") != "here"
                and gate_policy.partial_claim(body) is None):
            return park(repo, number, issue, head, reply, ledger, f"is over the {OVER_CAP_LINES} code line cap")
    if verdict == "FAIL" and CFG[repo].get("build") == "here":
        return (owned_by_live_builder(repo, number, head, body, builder, ledger)
                or herdr_build_card(repo, number, head, "the gate returned FAIL findings"))
    fix_key = f"fix:{repo}#{number}:{head}"
    if verdict == "FAIL" and fix_key in ledger and not re.search(r"#\d+", str(ledger[fix_key])):
        rc = stall_receipts()
        rk = sorted((k for k in rc if k.startswith(fix_key + ":retry")), key=lambda k: int(k.rsplit(":retry", 1)[1]) if k.rsplit(":retry", 1)[1].isdigit() else 0)
        fixer_id = rc.get(rk[-1]) if rk else rc.get(fix_key)
        if not fixer_id:
            return f"skip #{number}: gate findings for this head are already queued"
        status = (t3("t3_thread_read", {"threadId": fixer_id, "limit": 1}).get("thread") or {}).get("status")
        if status in ("completed", "interrupted", "failed"):
            return f"#{number} continue: " + send(
                fixer_id, "Continue fixing the gate findings for this head. Push the fixes and report the new head.",
                message_title(repo, number, "continue", head), ledger, f"continue:{repo}#{number}:{head}", pr_number=number)
        # The findings for this head are already with the builder, which is
        # still working them. A second copy is the padding the queue had.
        return f"skip #{number}: gate findings for this head are already with the fixer ({status})"
    if verdict == "FAIL":
        msg = (f"The gate on PR #{number} at {head} returned VERDICT: FAIL. Push fixes in this single round: change only the lines a finding names to fix every critical and major finding below (skip minors), "
               f"{check_step(repo, proof_path)}, push, set "
               "`Builder check: PASS <full new head sha>` on its own line in the PR body, and report the new head. Do not run an extra self-gate loop. 45 minutes at most.\n\n"
               + ("Device, handset and live-service testing is waived (Shyam 2026-11-14: \"no testing is needed lets just finish backlog building everything\"). Do not run device or live cases; state in the receipt that they were waived, not failed. Findings that only ask for device or live results are resolved by that statement.\n\n") + report_for_builder(reply)[-6000:])
        receipts = stall_receipts()
        recorded = latest_fixer(receipts, fix_key)
        if ((fix_key in ledger or receipts.get(f"model:{recorded}")) and not dropped_ledger_item(ledger.get(fix_key))
                or receipts.get(f"continue:{repo}#{number}:{head}:resend")):
            return retry_idle_fixer(repo, number, head, msg, ledger, fix_key, receipts)
        return f"#{number} fix: " + send(builder or "", msg, message_title(repo, number, "gate findings", head), ledger, fix_key, pr_number=number, force_fresh=True)
    if gate_rounds_used(repo, number, ledger) and not waive_round_cap(repo, number, head, pr, ledger):
        # The pull request has used the three reviews the rule gives it.
        # It is re-cut into smaller pull requests, or Shyam takes it
        # over, and it is not reviewed a 4th time as it is.
        return gate_round_decision(repo, number, head, ledger, gate)
    if verdict == "none" and gatekeep_gave_up(repo, number, head):
        ledger[f"needs-you:{repo}#{number}:{head}"] = "gate ended without verdict after gatekeep retries"
        return f"#{number}: needs-you, gate ended without verdict after gatekeep retries"
    if scope_refused(repo, number, head):
        return f"#{number}: scope-fail on head {head[:8]} (gatekeep refused scope)"
    return f"#{number}: waiting for gatekeep to gate head {head[:8]}"


def fast_forward_main(repo):
    if repo not in PATHS or not os.path.isdir("/Users/shyamsivakumar/Code/" + PATHS[repo]):
        print(f"{CFG[repo]['key']:5} no local checkout for {repo}; main not fast-forwarded")
        return
    canonical = "/Users/shyamsivakumar/Code/" + PATHS[repo]
    listing = run(["git", "-C", canonical, "worktree", "list", "--porcelain", "-z"])
    records = [record.split("\0") for record in listing.split("\0\0") if record]
    if not records or any(not record[0].startswith("worktree ") for record in records):
        raise RuntimeError("invalid worktree listing; main update refused")
    main_paths = [record[0][len("worktree "):] for record in records if "branch refs/heads/main" in record]
    if len(main_paths) > 1:
        raise RuntimeError("multiple main worktrees; main update refused")
    if main_paths:
        path = main_paths[0]
        if run(["git", "-C", path, "symbolic-ref", "--quiet", "HEAD"]) != "refs/heads/main":
            raise RuntimeError("main worktree branch changed; main update refused")
        run(["git", "-C", path, "pull", "--ff-only", "origin", "main"])
    else:
        run(["git", "-C", canonical, "fetch", "origin", "main:main"])


def drift_ff(ledger):
    for repo, name in PATHS.items():
        with item_boundary(repo, "main-refresh", ledger):
            if repo not in LANE_REPOS:
                continue
            d = "/Users/shyamsivakumar/Code/" + name
            if not os.path.isdir(d):
                print(f"{CFG[repo]['key']:5} checkout absent: {d}; skipping")
                continue
            run(["git", "-C", d, "fetch", "origin", "main"], timeout=120)
            out = run(["git", "-C", d, "rev-parse", "main", "origin/main"], timeout=60)
            ids = out.split()
            if len(ids) != 2 or ids[0] == ids[1]:
                continue
            try:
                run(["git", "-C", d, "merge-base", "--is-ancestor", ids[0], ids[1]], timeout=60)
            except subprocess.CalledProcessError as exc:
                if exc.returncode != 1:
                    raise
                print(f"{CFG[repo]['key']:5} left alone, not fast-forwardable ({ids[0]} vs {ids[1]})")
                continue
            if DRY:
                print(f"{CFG[repo]['key']:5} main behind ({ids[0][:8]} vs {ids[1][:8]}) DRY")
                continue
            fast_forward_main(repo)
            print(f"{CFG[repo]['key']:5} main fast-forwarded ({ids[0][:8]} -> {ids[1][:8]})")


def group_of(title):
    title = title.lower()
    if "census" in title:
        return "census"
    if any(word in title for word in ("dashboard", "design", "document", "critique", "mock")):
        return "docs"
    return "bot"


def start_next(repo, tickets, ledger, excl=frozenset()):
    ready = sorted((t for t in tickets if t["repo"] == repo and t.get("stage") == "todo" and not t.get("problems")
                    and group_of(t.get("title") or "") not in excl),
                   key=lambda t: (t.get("priority") or 9, t["number"]))
    import datetime as _dt
    now = _dt.datetime.now(_dt.timezone.utc)
    tries = 0
    for t in ready:
        with item_boundary(repo, t["number"], ledger):
            if (repo, t["number"]) in NEVER_START:
                continue
            ref = f"{repo}#{t['number']}"
            r = ledger.get(f"refused:{ref}")
            if isinstance(r, str) and (now - _dt.datetime.fromisoformat(r)).total_seconds() < 1800:
                continue
            if tries >= 3:
                break
            tries += 1
            dry = run(["ticket", "start", ref, "--dry-run"], timeout=200)
            if dry.startswith("refused: "):
                ledger[f"refused:{ref}"] = now.isoformat()
                print(f"refused:{ref}: {dry}")
                continue
            if DRY:
                return f"DRY start {t['key']} #{t['number']}"
            out = run(["ticket", "start", ref], timeout=200).splitlines()[-1]
            ledger[f"start:{ref}:{len(ledger)}"] = out
            return f"start {t['key']} #{t['number']}: {out[:60]}"
    return unstick(repo, ledger, excl)


def ticket_started_at(repo, number):
    """Return the epoch of the newest ticket_started row for a ticket across every journal file, or None when no row is readable."""
    for path in sorted(Path(journal.journal_dir()).glob("events-*.jsonl"), reverse=True):
        try:
            lines = path.read_text().splitlines()
        except (OSError, ValueError):
            continue
        stamps = []
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("event") == "ticket_started" and row.get("repo") == repo \
                    and row.get("ticket") == number and isinstance(row.get("ts"), (int, float)):
                stamps.append(row["ts"])
        if stamps:
            return max(stamps)
    return None


LIVE_THREAD_STATUSES = ["preparing", "queued", "starting", "running", "waiting"]


def unstick(repo, ledger, excl=frozenset()):
    issues = SNAPSHOT["repos"][repo]["issues"]
    referenced = {int(x) for pr in SNAPSHOT["repos"][repo]["prs"]
                  for x in re.findall(r"\bRefs #(\d+)", pr.get("body") or "")}
    held = {i["number"] for i in issues if any(l["name"] == "stage:started" for l in i["labels"])}
    orphans = [i["number"] for i in issues if (i["number"] in held or not any(l["name"].startswith("stage:") for l in i["labels"]))
               and i["number"] not in referenced
               and (repo, i["number"]) not in NEVER_START
               and (not excl or (isinstance(i.get("title"), str) and i["title"]
                                 and group_of(i["title"]) not in excl))]
    if not orphans:
        return "nothing ready"
    receipts = json.load(open(RECEIPTS))
    failures_before = ledger.get("_item_failures", 0)
    started = set()
    released = []
    live_titles = ""
    if held.intersection(orphans):
        live_titles = " ".join(t.get("title", "") for t in t3("t3_thread_list", {"projectId": CFG[repo]["projectId"], "statuses": LIVE_THREAD_STATUSES, "limit": 20}).get("threads") or [])
    for n in orphans:
        with item_boundary(repo, n, ledger):
            prefix = f"ticket:{repo}#{n}:a"
            best = max(((int(k[len(prefix):]), v) for k, v in receipts.items()
                        if k.startswith(prefix) and k[len(prefix):].isdigit()), default=None)
            if n in held:
                thread = best and t3("t3_thread_read", {"threadId": best[1], "limit": 1}).get("thread")
                if (thread or {}).get("status") in LIVE_THREAD_STATUSES or re.search(rf"#{n}\b", live_titles):
                    continue
                started_at = ticket_started_at(repo, n)
                if started_at is None or time.time() - started_at < 1800:
                    continue
                if not DRY:
                    run(["gh", "issue", "edit", str(n), "-R", repo, "--remove-label", "stage:started", "--add-label", "stage:todo"])
                    run(["gh", "issue", "comment", str(n), "-R", repo, "--body", "Back to stage:todo: no live builder thread and no open pull request."])
                released.append(n)
                continue
            if not best:
                continue
            started.add(n)
            v = ledger.get(f"cont:{best[1]}")
            if isinstance(v, list) and (__import__("datetime").datetime.now(__import__("datetime").timezone.utc) - __import__("datetime").datetime.fromisoformat(v[0])).total_seconds() < 1800:
                continue
            if not t3("t3_thread_read", {"threadId": best[1], "limit": 1}).get("thread"):
                if DRY:
                    return f"DRY start #{n}"
                out = run(["ticket", "start", f"{repo}#{n}"], timeout=200)
                ledger[f"relaunch:{repo}#{n}"] = out
                print(f"SEND REROUTE {best[1]}: {out}")
                return f"start #{n}: {out}"
            if DRY:
                return f"DRY continue #{n}"
            msg = open("/Users/shyamsivakumar/Code/coordinator/loop/continue-brief.md").read().replace("{issue}", str(n))
            out = send(best[1], msg, f"{CFG[repo]['key']}#{n} continue",
                       {}, f"continue:{repo}#{n}:{best[1]}", repo=repo, priority=900)
            ledger[f"cont:{best[1]}"] = [__import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(), out]
            return f"continue #{n}: {out}"
    if ledger.get("_item_failures", 0) > failures_before:
        return "continue failed"
    if released:
        return f"{'DRY ' if DRY else ''}release {released}"
    now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
    def marked(k):
        v = ledger.get(k)
        if isinstance(v, list) and (now - __import__("datetime").datetime.fromisoformat(v[0])).total_seconds() < 1800:
            return True
        return False
    # A receipt is the proof a builder was started. A ticket with no receipt
    # was never started, so nothing finished and there is nothing to re-cut:
    # the batch takes only the started tickets.
    orphans = [n for n in orphans if n in started and not marked(f"unstick:{repo}#{n}")]
    if not orphans:
        return "nothing ready"
    batch = orphans[:7]
    if DRY:
        return f"DRY unstick {batch}"
    lst = ", ".join(f"#{n}" for n in batch)
    unsticker = model_list.first_available("build")
    if unsticker is None:
        return "unstick waits, every builder is blocked"
    msg = UNSTICK_BRIEF.replace("{repo}", repo).replace("{list}", lst)
    args = {"projectId": CFG[repo]["projectId"], "title": f"{CFG[repo]['key']} unstick {lst}"[:80], "taskType": "chore", "modelSelection": unsticker["selection"],
            "runtimeMode": "full-access", "workspaceStrategy": {"type": "worktree"}, "message": msg}
    out = run([COORDQ, "start", json.dumps(args), "--priority", "950"]).splitlines()[-1]
    stamp = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()
    for n in batch:
        ledger[f"unstick:{repo}#{n}"] = [stamp, out]
    return f"unstick {lst}: {out}"


# Every watched job: its log, the silence limit in minutes and its launchd
# label. The label names the plist under coordinator/launchd, which stays the
# source of truth for which jobs exist.
WATCH = {"tick": ("/Users/shyamsivakumar/Library/Logs/coordinator/tick.log", 65, "dev.coordinator.tick"),
         "gatekeep": ("/Users/shyamsivakumar/Code/coordinator/queue/gatekeep.log", 120, "dev.coordinator.gatekeep"),
         "dispatch": ("/Users/shyamsivakumar/Code/coordinator/queue/dispatch.log", 10, "dev.coordinator.dispatch"),
         "lanes": ("/Users/shyamsivakumar/Library/Logs/coordinator/lanes.log", 10, "dev.coordinator.lanes")}


def exit_status(text):
    """Return the exit status of the last run: a code, or None when unknown.

    launchd prints a plain code (`0`), a code with its name
    (`78: EX_CONFIG`) and, for a job that never ran, `(never exited)`.
    Anything that is not a number keeps the status unknown.
    """
    if text is None:
        return None
    match = re.match(r"\s*(-?\d+)", text)
    return int(match.group(1)) if match else None


def signal_status(text):
    """Return the signal that ended the last run, or 0 when there was none.

    launchd prints the number (`9`) and often the name with it
    (`Killed: 9`). The number is the signal, so the name is read past. A
    field without a number says nothing, and that is not a signal.
    """
    if text is None:
        return 0
    numbers = re.findall(r"\d+", text)
    return int(numbers[-1]) if numbers else 0


def launchd_state(label):
    """Return the launchd state of one job, or None when launchd cannot say.

    A job that launchd no longer holds has no state: `launchctl print` fails
    for it with "Could not find service". That is the difference between a
    stopped job and a job that is loaded and idle, which is the difference
    the watchdog has to see. Any other failure of launchctl is a failure to
    read, not evidence that the job stopped, so it returns None.
    """
    try:
        result = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{label}"],
                                capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        said = result.stdout + result.stderr
        if "Could not find service" in said:
            return {"loaded": False}
        return None
    text = result.stdout

    def field(pattern):
        match = re.search(pattern, text, re.MULTILINE)
        return match.group(1) if match else None

    return {"loaded": True,
            "runs": int(field(r"^\truns = (\d+)$") or 0),
            "exit_code": exit_status(field(r"^\tlast exit code = (.+)$")),
            "signal": signal_status(field(r"^\tlast terminating signal = (.+)$")),
            "running": field(r"^\tstate = (.+)$") == "running",
            "pid": int(field(r"^\tpid = (\d+)$") or 0)}


def process_seconds(pid):
    """Return how long a process has been running, or None when it cannot say.

    macOS ps has no `etimes`, so the elapsed time is read as `etime`, which
    prints `[[dd-]hh:]mm:ss`.
    """
    try:
        result = subprocess.run(["ps", "-o", "etime=", "-p", str(pid)],
                                capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    text = result.stdout.strip()
    days = 0
    if "-" in text:
        head, _, text = text.partition("-")
        try:
            days = int(head)
        except ValueError:
            return None
    parts = text.split(":")
    try:
        numbers = [int(part) for part in parts]
    except ValueError:
        return None
    if len(numbers) == 3:
        hours, minutes, seconds = numbers
    elif len(numbers) == 2:
        hours, minutes, seconds = 0, numbers[0], numbers[1]
    else:
        return None
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def log_age(path):
    """Return the age of a log in minutes, or None when the log is missing."""
    try:
        return (time.time() - os.path.getmtime(path)) / 60
    except OSError:
        return None


def silence_alarm(name, minutes, age):
    """Return the alarm for a job whose only evidence is the age of its log."""
    if age is None or age > minutes:
        silence = "no log" if age is None else f"{age:.0f} min"
        return f"{name} silent {silence} (limit {minutes})"
    return None


def watchdog_signal(name, minutes, label, age, state):
    """Return the signal and the alarm for one watched job.

    The signal names the evidence used. The alarm is None when the job is
    healthy. A job that launchd holds and that ends clean is alive even when
    its log is quiet, because a job with nothing to write writes nothing. A
    job that launchd no longer holds, or that fails, or that runs past its
    limit, is not alive. When launchd cannot say how the job ended, the age
    of the log is the only evidence left, so the old silence rule applies and
    a real alarm is never silenced.

    A job that is running now is judged by the run in flight alone. A job
    that is idle now is judged by what its last run left behind.
    """
    if state is None:
        return "log-age", silence_alarm(name, minutes, age)
    if not state["loaded"]:
        return "launchd", f"{name} stopped (launchd job {label} is not loaded)"
    if state["running"]:
        # The run in flight decides. What an earlier run left behind, an
        # exit code or a signal, says nothing about the run that is going
        # on now, so a job that started a moment ago after a failure does
        # not raise an alarm. Only a run that overruns its limit is a
        # problem now.
        elapsed = process_seconds(state["pid"]) if state["pid"] else None
        if elapsed is None:
            # The job is running but nobody can say for how long, so the
            # log age is the only evidence left.
            return "log-age", silence_alarm(name, minutes, age)
        if elapsed > minutes * 60:
            return "launchd", f"{name} stuck (running {elapsed // 60} min, limit {minutes})"
        return "launchd", None
    # The job is idle now, so what its last run left behind is the evidence.
    if state["signal"]:
        return "launchd", f"{name} killed (last terminating signal {state['signal']})"
    if state["exit_code"]:
        return "launchd", f"{name} failing (last exit code {state['exit_code']})"
    if state["exit_code"] is None:
        # launchd does not say how the last run ended, so the log age is
        # the only evidence left.
        return "log-age", silence_alarm(name, minutes, age)
    return "launchd", None


def inbox_liveness():
    try:
        import inbox_worker
        return inbox_worker.watch(now=time.time())
    except Exception as exc:
        return f"inbox liveness check failed ({type(exc).__name__})"


def watchdog():
    import datetime as dt
    stale = []
    for name, (path, minutes, label) in WATCH.items():
        age = log_age(path)
        state = launchd_state(label)
        signal, alarm = watchdog_signal(name, minutes, label, age, state)
        detail = "log_age=missing" if age is None else f"log_age={age:.0f} min"
        if state is None:
            detail += " launchd=unavailable"
        elif not state["loaded"]:
            detail += " launchd=not-loaded runs=0 exit=0"
        else:
            detail += (f" launchd=loaded runs={state['runs']} exit={state['exit_code']}"
                       f" signal={state['signal']}"
                       f" running={'yes' if state['running'] else 'no'}")
        print(f"WATCH {name}: signal={signal} limit={minutes} min {detail}"
              + (f" alarm={alarm}" if alarm else ""))
        if alarm:
            stale.append(alarm)
    inbox_alarm = inbox_liveness()
    if inbox_alarm:
        print(f"WATCH inbox-worker: alarm={inbox_alarm}")
        stale.append(inbox_alarm)
    p = DECISIONS_PATH
    if stale:
        cause = "; ".join(stale)

        def publish(action):
            """Read the board, change it, and write it, under the board lock.

            The board lock is taken first; when it cannot be taken the
            write falls back to a compare-and-swap, so the alarm is still
            published and two publishers still cannot erase one another's
            alarm. A board that cannot be read or written returns
            "failed", so the tick says the alarm is nowhere."""
            item = None
            if action in ("raise", "unchecked"):
                item = {"id": "factory-watchdog", "group": "Coordinator", "kind": "action",
                        "title": "Factory job stopped or failing: " + cause,
                        "cause": alarms.cause_of(cause),
                        "why": "A coordinator job is stopped or failing. The coordinator is routing a fix; nothing for you unless this stays up."}
            if alarms.board_update(p, "factory-watchdog",
                                   "raise" if item else "remove", item) != "wrote":
                return "failed"
            if action == "quiet":
                # The alarm was acknowledged, so the same cause stays
                # quiet for four hours. The tick still says what it did
                # not raise, and the board holds no item for it.
                print("WATCHDOG quiet: " + cause)
            else:
                print("WATCHDOG " + cause)
                if action == "unchecked":
                    # The key could not be written, so the answer to this
                    # alarm cannot be recorded. The alarm is published
                    # anyway: a storage failure must not hide a real
                    # failure from Shyam.
                    print("WATCHDOG the alarm key could not be written; the answer to this alarm cannot be recorded")

        # The decision and the publication happen under the state lock, so
        # an answer that lands between them cannot be missed.
        action = alarms.decide_and_publish("factory-watchdog", cause, publish)
        if action == "failed":
            # The board could not be written, so the alarm is nowhere.
            print("WATCHDOG the alarm could not be published; the board file could not be written")
        return

    def publish_healthy():
        """Take the watchdog's item off the board.

        The board lock is taken first, and a lock that cannot be taken
        falls back to a compare-and-swap, so a stale alarm does not stay
        on the board because a lock file cannot be opened."""
        if alarms.board_update(p, "factory-watchdog", "remove") != "wrote":
            print("WATCHDOG could not take the alarm off the board; the board file could not be written")

    # The alarm is not true any more, so the same cause can alarm again
    # the next time it is true. An acknowledgement that is still running
    # keeps the key quiet. The board is cleaned under the board lock,
    # even when the mute state cannot be locked or read, so a broken
    # mute storage does not leave a stale alarm on the board.
    if not alarms.forget_and_save("factory-watchdog", publish_healthy):
        print("WATCHDOG could not write the mute state; the alarm is not muted")


def zero_merge(snapshot):
    import datetime as dt
    now = dt.datetime.now(dt.timezone.utc)
    cutoff = now - dt.timedelta(minutes=60)
    recent = False
    open_prs = any(data["prs"] for data in snapshot["repos"].values())
    if open_prs:
        for repo in snapshot["repos"]:
            rows = read_json(["gh", "pr", "list", "-R", repo, "--state", "merged",
                              "--search", "merged:>=" + cutoff.strftime("%Y-%m-%dT%H:%M:%SZ"),
                              "--limit", "1", "--json", "mergedAt"])
            if not isinstance(rows, list):
                raise ValueError("invalid merged PR response")
            for row in rows:
                stamp = dt.datetime.fromisoformat(row["mergedAt"].replace("Z", "+00:00"))
                if cutoff <= stamp <= now:
                    recent = True
    path = DECISIONS_PATH
    # The key names the repos that have open pull requests and no merge:
    # that is the cause. A stall on one repo and a stall on another are
    # different causes, so answering the first does not silence the
    # second. The title stays one title, for the board.
    waiting = sorted(repo for repo, data in snapshot["repos"].items() if data["prs"])
    title = "No merge in 60 minutes with open PRs"
    cause = title + ": " + (", ".join(waiting) if waiting else "none")
    item = None
    if open_prs and not recent:
        item = {"id": "factory-zero-merge", "group": "Coordinator",
                "kind": "action", "title": title,
                "cause": alarms.cause_of(cause),
                "why": "The coordinator must inspect blocked PRs and restore merge progress: "
                       + ", ".join(waiting)}
    # The alarm is muted for four hours once it is acknowledged, like the
    # watchdog's and the stall's (Refs #496): one place decides, and the
    # board is written under its lock.
    action = alarms.decide_and_publish(
        "factory-zero-merge", cause or "",
        lambda decided: None if alarms.route_update(
            path, "factory-zero-merge",
            "raise" if decided in ("raise", "unchecked") and item else "remove",
            item) == "wrote" else "failed")
    if action == "failed":
        # The board could not be written, so the alarm is nowhere. The
        # tick has to say so, or a real failure reaches nobody.
        raise RuntimeError("the merge alert could not be published: the board file could not be written")
    # A healthy tick has no alarm, so it says nothing about one: the log
    # names an alarm only when there is an alarm to name.
    if item is None:
        return
    if action == "quiet":
        print("ZERO-MERGE quiet: " + cause)
    elif action in ("raise", "unchecked"):
        print("ZERO-MERGE " + cause)


def item_failure_summary(ledger):
    failures = ledger.get("_item_failures", 0)
    print(f"ITEM SUMMARY failures={failures}")
    return failures


def dead_run_model(thread, limit_failure):
    """The build entry a dead run relaunches on, or None when every builder is blocked.

    The configured build order decides, whatever the thread ran on. A run
    that died on a usage limit names its own builder as out, so the
    relaunch skips it."""
    blocked = model_list.blocked_identities()
    if limit_failure:
        own = {"instanceId": thread.get("providerInstanceId"), "model": thread.get("model")}
        blocked = blocked | model_list.selection_identities(own)
    chosen = model_list.first_available("build", None, blocked)
    return chosen["selection"] if chosen else None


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
                    if tid and tid in repo_receipts and tid not in seen_ids and not (item.get("pullRequests") or []):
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
            if not thread_id or thread.get("settled"):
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
                if ledger.get(f"dead-run:{thread_id}"):
                    continue
                try:
                    note = dead_superseded(repo, thread, siblings)
                    settle = bool(note)
                    if not settle:
                        settle, note = dead_run_outcome(repo, title, thread)
                except ApiBudgetExhausted:
                    raise
                except (RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
                    print(f"DEAD {thread_id}: coordinator needed, state unread ({exc}); left for the next pass")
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
            reply = last_reply(thread_id)
            moved = False
            if ticket:
                issue = read_json(["gh", "issue", "view", str(ticket), "-R", repo, "--json", "state"])
                if is_completed and (not isinstance(issue, dict) or not issue.get("state")):
                    print(f"NO-PR {thread_id}: skip, issue state unreadable"); continue
                moved = issue.get("state") == "CLOSED"
            if is_completed:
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
            unknown_open_pr = False
            protected_pr = False
            for pr in thread.get("pullRequests") or []:
                if pr.get("repository") != repo or not pr.get("number"):
                    continue
                current_pr, skip = pr_action_skip(repo, pr["number"])
                if skip:
                    print(skip)
                    protected_pr = True
                if current_pr.get("state") in {"CLOSED", "MERGED"}:
                    moved = True
                recorded_head = pr.get("headRefOid") or pr.get("headSha")
                if not recorded_head:
                    heads = re.findall(r"\b(?:head|commit)(?:\s+sha)?\s*[:= ]\s*([0-9a-f]{7,40})\b", reply, re.I)
                    recorded_head = heads[-1] if heads else None
                current_head = current_pr.get("headRefOid")
                if recorded_head and current_head and not current_head.startswith(recorded_head):
                    moved = True
                if current_pr.get("state") == "OPEN" and not recorded_head:
                    unknown_open_pr = True
            if protected_pr:
                continue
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
            if unknown_open_pr:
                print(f"DEAD {thread_id}: coordinator needed, open PR head cannot be compared")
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
_BOARD_SNAPSHOT, _RECOVER_DEAD_RUNS = board_snapshot, recover_dead_runs


def write_factory_state(state, state_dir):
    os.makedirs(state_dir, exist_ok=True)
    temporary = os.path.join(state_dir, f"state.json.{os.getpid()}.tmp")
    with open(temporary, "w") as handle:
        json.dump(state, handle, indent=1)
    os.replace(temporary, os.path.join(state_dir, "state.json"))


def undo_command(name):
    return f"python3 {Path(__file__).resolve()} undo {shlex.quote(name)}"


def promotion_card(name):
    return {"id": f"promoted-{name}", "group": "Coordinator", "kind": "info",
            "title": f"{name} won and is now the default for new launches. {journal.HOLDBACK_PERCENT} percent of clusters stay on the old default for {journal.PROMOTION_DAYS} days.",
            "why": f"Undo with `{undo_command(name)}`. Launches already running finish on their stamped arm."}


def promote_experiment(name, state_dir=None, now=None, publish=None):
    now = now or time.time()
    state = journal.factory_state(state_dir)
    if state is None:
        return False
    maturing = next((other for other, entry in state.items() if other != name and journal.promotion_open(entry, now)), None)
    if maturing:
        print(f"PROMOTION {name} refused, {maturing} is still inside its {journal.PROMOTION_DAYS} days")
        if not DRY:
            journal.emit("experiment_promotion_refused", "lane", experiment=name, maturing=maturing)
        return False
    if publish and publish(promotion_card(name)) != "wrote":
        print(f"PROMOTION {name} not promoted, the undo card could not be raised")
        return False
    state[name] = {"state": "promoted", "promoted_at": now, "holdback_percent": journal.HOLDBACK_PERCENT}
    write_factory_state(state, state_dir or journal.factory_state_dir())
    if not DRY:
        journal.emit("experiment_promoted", "lane", experiment=name)
    return True


def undo_experiment(name, state_dir=None, now=None):
    state = journal.factory_state(state_dir)
    if not state or not isinstance(state.get(name), dict) or state[name].get("state") != "promoted":
        return None
    state[name] = {**state[name], "state": "undone", "undone_at": now or time.time()}
    write_factory_state(state, state_dir or journal.factory_state_dir())
    if not DRY:
        journal.emit("experiment_undone", "lane", experiment=name)
    return f"promoted-{name}"


def compare_decision(name, since=None, until=None):
    arguments = argparse.Namespace(experiment=name, journal_dir=None, target=None, since=since, until=until, now=None)
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            runpy.run_path(os.path.join(_BIN_DIR, "scorecard"))["cmd_compare"](arguments)
    except SystemExit:
        return None
    except Exception as exc:
        print(f"PROMOTION {name} compare failed: {exc}")
        return None
    lines = out.getvalue().strip().splitlines()
    return lines[-1] if lines else None


def settle_promotion(name, entry, now, state_dir, ledger):
    if DRY:
        return
    if journal.promotion_open(entry, now) and not card_on_board(f"promoted-{name}"):
        publish_decision(promotion_card(name))
    start = entry["promoted_at"]
    end = start + journal.PROMOTION_DAYS * 86400
    day = time.strftime("%Y-%m-%d")
    if entry.get("breach_checked") or now < end + journal.SETTLE_DAYS * 86400 or ledger.get(f"experiment-check:{name}") == day:
        return
    ledger[f"experiment-check:{name}"] = day
    decision = compare_decision(name, start, end)
    state = journal.factory_state(state_dir)
    if decision is None or state is None:
        return
    state[name] = {**entry, "breach_checked": True}
    write_factory_state(state, state_dir or journal.factory_state_dir())
    if decision == "control wins" and undo_experiment(name, state_dir):
        print(f"PROMOTION {name} undone, control wins on the holdback")
        alarms.route_update(DECISIONS_PATH, f"promoted-{name}", "remove")


def raise_click_once(name, state_dir):
    state = journal.factory_state(state_dir)
    card = {"id": f"promote-click-{name}", "group": "Coordinator", "kind": "action",
            "title": f"Gate experiment {name} won. It changes the gate, so it waits for your click.",
            "why": "The lane promotes builder-side wins only. Promote it yourself or leave it."}
    if state is None or publish_decision(card) != "wrote":
        return
    state[name] = {"state": "click_raised", "at": time.time()}
    write_factory_state(state, state_dir or journal.factory_state_dir())
    journal.emit("experiment_needs_click", "lane", experiment=name)
    print(f"PROMOTION {name} is gate-side, board card raised")


def check_experiments(ledger, state_dir=None):
    now = time.time()
    day = time.strftime("%Y-%m-%d")
    for experiment in journal.factory_experiments():
        name = experiment["name"]
        entry = (journal.factory_state(state_dir) or {}).get(name)
        if journal.has_promotion(entry):
            settle_promotion(name, entry, now, state_dir, ledger)
            continue
        if entry is not None or ledger.get(f"experiment-check:{name}") == day:
            continue
        ledger[f"experiment-check:{name}"] = day
        if compare_decision(name) != "treatment wins":
            continue
        if DRY:
            print(f"PROMOTION {name} would be promoted or raised as a click card")
        elif experiment["side"] == "gate":
            raise_click_once(name, state_dir)
        elif promote_experiment(name, state_dir, publish=publish_decision):
            print(f"PROMOTION {name} promoted, undo card raised")


VERIFY_FIX_WINDOW_HOURS = 72.0
VERIFY_FAULT_RE = re.compile(r"(?im)^[ \t]*fault(?:[ \t]+signature)?[ \t]*:[ \t]*([^\r\n]*)\r?$")
_VERIFY_FIELDS = ("before_count", "before_rate", "after_count", "after_rate", "after_hours", "window_hours", "reason")


def parse_fault_signature(body):
    m = VERIFY_FAULT_RE.search(body or "")
    if not m:
        return None
    sig = m.group(1).strip()
    return (sig[1:-1].strip() if len(sig) >= 2 and sig[0] == sig[-1] == "`" else sig) or None


def record_verify_fix(repo, number, head, issue, ledger, merged_at=None):
    if DRY or not isinstance(head, str) or not head:
        return
    try:
        ticket = verify_fix.parse_ticket(issue)
    except ValueError:
        return
    if ticket is None:
        return
    key = f"verify-fix:{repo}#{ticket}:{head}"
    if key in ledger:
        return
    try:
        ts = time.time() if merged_at is None else verify_fix.parse_ts(merged_at)
    except ValueError:
        ts = time.time()
    ledger[key] = {"repo": repo, "pr": number, "head": head, "ticket": ticket, "merged_at": ts, "status": "pending"}


def _verify_journal_state(repo, ticket, head):
    done, reopened = None, False
    try:
        rows = list(journal.recent_rows())
    except (OSError, UnicodeDecodeError):
        rows = []
    for row in rows:
        if not isinstance(row, dict) or row.get("event") != "verify_fix_result" or row.get("repo") != repo or row.get("ticket") != ticket:
            continue
        data = row.get("data")
        if not isinstance(data, dict):
            continue
        reopened = reopened or data.get("reopened") is True
        if row.get("head") == head and data.get("verdict") in (verify_fix.FIXED, verify_fix.NOT_FIXED):
            done = data["verdict"]
    return done, reopened


def _run_verify_fix(repo, ticket, merged_at, fault, allow_reopen, now_ts, window_hours, sources=None):
    cmd = [sys.executable, os.path.realpath(verify_fix.__file__), "--repo", repo, "--ticket", str(ticket),
           "--merged-at", str(merged_at), "--signature", fault, "--window-hours", str(window_hours),
           "--now", str(now_ts), "--json", *[a for s in (sources or ()) for a in ("--source", str(s))]]
    if allow_reopen:
        cmd.append("--reopen")
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        lines = (proc.stderr or proc.stdout or f"verify_fix exited {proc.returncode}").strip().splitlines()
        raise RuntimeError(lines[0] if lines else f"verify_fix exited {proc.returncode}")
    data = json.loads(proc.stdout)
    if not isinstance(data, dict) or data.get("verdict") not in (verify_fix.FIXED, verify_fix.NOT_FIXED, verify_fix.TOO_EARLY):
        raise ValueError(f"invalid verify_fix output: {proc.stdout[:120]!r}")
    return data


def check_verify_fixes(ledger, now=None, window_hours=None, sources=None):
    now_ts = time.time() if now is None else verify_fix.parse_ts(now)
    win_h = VERIFY_FIX_WINDOW_HOURS if window_hours is None else window_hours
    if isinstance(win_h, bool) or not isinstance(win_h, (int, float)) or not math.isfinite(win_h) or win_h <= 0:
        raise ValueError(f"invalid verify_fix window_hours: {win_h!r}")
    active_repos = {r for r in (*LANE_REPOS, *MERGE_REPOS) if merge_mode(r, CFG.get(r) or {}) != "ascend"}
    for key in sorted(k for k in ledger if isinstance(k, str) and k.startswith("verify-fix:")):
        entry = ledger.get(key)
        if not isinstance(entry, dict) or entry.get("status") != "pending":
            continue
        repo, raw_ticket, pr, head = entry.get("repo"), entry.get("ticket"), entry.get("pr"), entry.get("head")
        try:
            ticket = verify_fix.parse_ticket(raw_ticket)
            if not isinstance(repo, str) or not verify_fix.REPO_RE.match(repo) or ticket is None or not isinstance(head, str) or not head:
                raise ValueError(f"invalid verify-fix entry: {repo!r} #{raw_ticket!r}")
            if key != f"verify-fix:{repo}#{ticket}:{head}":
                raise ValueError(f"mismatched verify-fix key: {key!r}")
            merged_at = verify_fix.parse_ts(entry.get("merged_at"))
        except ValueError as exc:
            if not DRY:
                journal.emit("verify_fix_result", "lane", repo=repo if isinstance(repo, str) else None,
                             ticket=raw_ticket if isinstance(raw_ticket, int) and not isinstance(raw_ticket, bool) else None,
                             pr=pr, head=head, verdict="error", reopened=False, error=str(exc))
                ledger[key] = {**entry, "status": "error", "error": str(exc)}
            continue
        if repo not in active_repos:
            continue
        if now_ts - merged_at < win_h * 3600.0:
            continue
        if DRY:
            print(f"DRY verify-fix {repo}#{ticket}")
            continue
        fault = None
        try:
            done, journal_reopened = _verify_journal_state(repo, ticket, head)
            if done:
                ledger[key] = {**entry, "status": done, "reopened": journal_reopened}
                continue
            issue_data = read_json(["gh", "issue", "view", str(ticket), "-R", repo, "--json", "body,state"], fresh=True)
            if not isinstance(issue_data, dict):
                raise ValueError("invalid issue response")
            fault = parse_fault_signature(issue_data.get("body") or "")
            if not fault:
                ledger[key] = {**entry, "status": "skipped"}
                continue
            reopen_key = f"verify-fix-reopened:{repo}#{ticket}"
            is_open = isinstance(issue_data.get("state"), str) and issue_data["state"].upper() == "OPEN"
            allow_reopen = not (journal_reopened or reopen_key in ledger or is_open)
            res = _run_verify_fix(repo, ticket, merged_at, fault, allow_reopen, now_ts, win_h, sources=sources)
        except ApiBudgetExhausted:
            raise
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
            err = str(exc).splitlines()[0] if str(exc) else exc.__class__.__name__
            journal.emit("verify_fix_result", "lane", repo=repo, ticket=ticket, pr=pr, head=head, verdict="error", reopened=False, fault=fault, error=err)
            ledger[key] = {**entry, "status": "error", "error": err}
            print(f"VERIFY-FIX {repo}#{ticket}: error ({err}); ticket left as is")
            continue
        verdict, reopened = res["verdict"], bool(res.get("reopened"))
        fields = {k: res.get(k) for k in _VERIFY_FIELDS}
        if verdict != verify_fix.TOO_EARLY or entry.get("last_verdict") != verify_fix.TOO_EARLY or entry.get("last_reason") != res.get("reason"):
            journal.emit("verify_fix_result", "lane", repo=repo, ticket=ticket, pr=pr, head=head, verdict=verdict, reopened=reopened, fault=fault, **fields)
        if verdict == verify_fix.TOO_EARLY:
            ledger[key] = {**entry, "fault": fault, "last_verdict": verify_fix.TOO_EARLY, "last_reason": res.get("reason")}
            print(f"VERIFY-FIX {repo}#{ticket}: too early ({res.get('reason')}); will retry")
            continue
        ledger[key] = {**entry, "fault": fault, "status": verdict, "reopened": reopened}
        if reopened:
            ledger[reopen_key] = head
        print(f"VERIFY-FIX {repo}#{ticket}: {verdict} reopened={reopened} before={res.get('before_count')} after={res.get('after_count')}")


def top_up_fixes(ledger, fixes):
    if not fixes:
        return
    room = dispatched = 0
    try:
        page = t3("t3_thread_list", {"allProjects": True, "includeSubagents": False, "limit": 100,
                                    "statuses": ["running", "starting", "preparing", "queued"]})
        threads, total = page["threads"], page["total"]
        if not isinstance(threads, list) or type(total) is not int or total != len(threads):
            raise ValueError("malformed thread list")
        receipts = stall_receipts()
        reviews = {tid for key, tid in receipts.items() if key.startswith(("gate:", "prereview:", "vote:"))}
        builders = {tid for key, tid in receipts.items() if key.startswith(("ticket:", "fix:", "check:", "continue:"))}
        active = {thread["threadId"] for thread in threads}
        live = sum(t["threadId"] in builders or (t["threadId"] not in reviews and is_builder_thread_candidate(t)) for t in threads)
        queue = read_queue()
        pending = {str(i["id"]): i["args"] for i in queue["items"] if i["tool"] == "t3_thread_launch" and i["args"].get("taskType") not in _NON_BUILDER_TYPES}
        classes, owners = queue.get("reservedClass", {}), queue.get("reservedThreads", {})
        occupied = {k for k in queue.get("reserved", {}) if classes.get(k) != "review"
                    and (not (owner := owners.get(k)) or owner.startswith("launch:") and owner[7:] not in active)}
        queued = len(pending.keys() | occupied)
        counts = Counter(model_list.identity({"instanceId": t.get("providerInstanceId"), "model": t.get("model")}) for t in threads)
        counts.update(model_list.identity(args.get("modelSelection")) for args in pending.values())
        room = max(0, LANE_FLOOR - live - queued)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f"FLOOR TOPUP skipped: cannot read live counts or queued launches ({type(exc).__name__})")
    for (repo, number), (_, head, key, thread, message, title, isolated) in sorted(
            fixes.items(), key=lambda row: (row[1][0], row[0][1], row[0][0])):
        if room and dispatched >= room:
            break
        with item_boundary(repo, number, ledger):
            PASS_PRS.pop(repo, None)
            pr, skip = pr_action_skip(repo, number)
            if skip or (not room and key.startswith("check:") and pr.get("mergeable") != "CONFLICTING"
                        and publisher_status(repo, pr) in ("missing", "pending", "error")):
                continue
            previous = ledger.get(key)
            result = send(thread, message, title, ledger, key, repo=repo, pr_number=number, force_fresh=bool(room) or not isolated,
                          worktree_only=isolated, expected_head=head, active_counts=counts if room else None)
            dispatched += ledger.get(key) != previous
            print(f"{CFG[repo]['key']:5} #{number} floor: {result}")
    if room and dispatched:
        journal.emit("floor_topup", "lane", live=live, queued=queued, dispatched=dispatched, floor=LANE_FLOOR)


def run_pass(ledger):
    global SNAPSHOT, STALL_STATE
    ledger.pop("_item_failures", None)
    PASS_PRS.clear()
    PASS_WORKTREES.clear()
    watchdog()
    drift_ff(ledger)
    if not isinstance(STALL_STATE, dict):
        STALL_STATE = {}
    state = STALL_STATE
    swept, floor_fixes = False, {}
    if recover_dead_runs is not _RECOVER_DEAD_RUNS: recover_dead_runs(ledger)
    def _lane_repo(repo, b, ledger):
        with item_boundary(repo, "lane", ledger):
            tickets = SNAPSHOT["tickets"]
            prs = list(ORDER.get(repo, []))
            others = SNAPSHOT["repos"][repo]["prs"]
            prs += sorted(p["number"] for p in others if p["number"] not in prs and not p["isDraft"])
            with item_boundary(repo, "after-merge", ledger):
                settle_merged_prs(repo, ledger)
            if b:
                print(f"{CFG[repo]['key']:5} busy ({b}); PR actions still run")
            done = False
            for number in prs:
                with item_boundary(repo, number, ledger):
                    result = act_on_pr(repo, number, ledger)
                    _check_cancelled()
                    if result is None:
                        continue
                    print(f"{CFG[repo]['key']:5} {result}")
                    if result.startswith("skip "):
                        continue
                    done = True
            _check_cancelled()
            if CFG[repo].get("build") == "here":
                return
            if repo != "shyamsivakumar/strategy-replay-workbench" and done and not DRY and not b:
                u = unstick(repo, ledger)
                if not u.startswith("nothing ready"):
                    print(f"{CFG[repo]['key']:5} {u}")
            if repo == "shyamsivakumar/strategy-replay-workbench":
                response = t3("t3_thread_list", {"projectId": CFG[repo]["projectId"],
                              "statuses": ["preparing", "queued", "starting", "running", "waiting"], "limit": 20})
                live = response.get("threads") if isinstance(response, dict) else None
                if not isinstance(live, list) or any(not isinstance(t, dict) or not isinstance(t.get("title"), str) for t in live):
                    print(f"{CFG[repo]['key']:5} refused: invalid thread-list response")
                    return
                excluded = {group_of(t.get("title") or "") for t in live}
                if len(live) < 3:
                    if done:
                        if not DRY:
                            print(f"{CFG[repo]['key']:5} " + unstick(repo, ledger, excluded))
                    else:
                        print(f"{CFG[repo]['key']:5} " + start_next(repo, tickets, ledger, excluded))
            elif not done and not b:
                print(f"{CFG[repo]['key']:5} " + start_next(repo, tickets, ledger))

    lane_set, merge_set, busy_results, extra = set(LANE_REPOS), {r for r in MERGE_REPOS if r not in gate_policy.LANE_REPOS}, {}, [r for r in MERGE_REPOS if r not in LANE_REPOS]
    def _run_one_repo(repo, wl):
        _WORKER_CANCEL.floor_fixes = floor_fixes if LANE_FLOOR and not DRY else None
        if recover_dead_runs is _RECOVER_DEAD_RUNS: recover_dead_runs(wl, [repo])
        got = []
        if repo in lane_set:
            with item_boundary(repo, "busy", wl): got.append(busy(repo))
            _check_cancelled(); got and repo in SNAPSHOT["repos"] and _lane_repo(repo, got[0], wl)
        if repo in merge_set:
            with item_boundary(repo, "merge-pass", wl): _check_cancelled(); merge_pass(repo, wl)
            if repo not in lane_set:
                with item_boundary(repo, "pr-pass", wl): _check_cancelled(); pr_pass(repo, wl)
        return got[0] if got else ""
    pending = lambda s: isinstance(s, dict) and (stall.board_pending(state) or any(stall.pending(state, k, it["marker"]) for k, it in stall_markers(s, stall_receipts()).items()))
    if board_snapshot is _BOARD_SNAPSHOT: swept = pending(ledger.get("_board_snapshot")); SNAPSHOT = board_snapshot(ledger, force=swept, _pipeline=(_run_one_repo, extra, busy_results))
    else: SNAPSHOT = board_snapshot(ledger)
    if board_snapshot is not _BOARD_SNAPSHOT and pending(SNAPSHOT): SNAPSHOT = board_snapshot(ledger, force=True); swept = True
    if not busy_results.pop("_ran", False): SNAPSHOT.setdefault("repos", {}); busy_results = run_repo_workers(list(LANE_REPOS) + extra, "lane", _run_one_repo, ledger)
    if recover_dead_runs is _RECOVER_DEAD_RUNS: run_repo_workers(["t3"], "idle-settle", lambda _, wl: settle_idle_completed(wl), ledger)
    markers = stall_markers(SNAPSHOT, stall_receipts()); progressed = any(stall.moved(state, k, it["marker"]) for k, it in markers.items()) or bool(stall.arrived(state, board_keys(SNAPSHOT)))
    [STALL_EVENTS.append({**it, **ev}) or print(f"STALL {k}: no new commit or receipt for {ev['idle']} ticks; reported, the shift keeps working it") for k, it in sorted(markers.items()) if (ev := stall.observe(state, k, it["marker"]))]; stall.prune(state, set(markers))
    if ev := stall.board(state, progressed or any(busy_results.values()), board_items(SNAPSHOT)): print(f"STALL board: no board progress for {ev['idle']} ticks; the board is swept again"); STALL_EVENTS.append(ev); SNAPSHOT = SNAPSHOT if swept else board_snapshot(ledger, force=True)
    check_experiments(ledger)
    check_verify_fixes(ledger)
    top_up_fixes(ledger, {key: args for key, args in floor_fixes.copy().items() if key[0] in busy_results})

    if item_failure_summary(ledger):
        raise RuntimeError(f"lane pass completed with {ledger['_item_failures']} item failures")


def load_ledger():
    try:
        with open(LEDGER) as handle:
            return json.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        sys.exit(f"lane: REFUSED: the ledger {LEDGER} is unreadable ({exc}); it was left as is")


def save_ledger(ledger):
    temporary = f"{LEDGER}.{os.getpid()}.tmp"
    try:
        with open(temporary, "w") as handle:
            json.dump(ledger, handle, indent=1)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, LEDGER)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def scorecard_running(pid):
    result = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True)
    return "scorecard" in result.stdout


def daily_scorecard(ledger):
    now = local_datetime.now(ZoneInfo("America/Los_Angeles"))
    if (now.hour, now.minute) < (0, 10):
        return
    day = str(now.date() - timedelta(days=1))
    state = ledger.get(f"scorecard:{day}") or {"tries": 0, "done": False, "pid": None, "started": None}
    ledger[f"scorecard:{day}"] = state
    if state["done"]:
        return
    if os.path.exists(os.path.join(SCORECARD_DIR, f"{day}.json")):
        state.update(done=True, pid=None)
        print(f"SCORECARD {day} written")
        return
    if state["pid"]:
        if scorecard_running(state["pid"]):
            if time.time() - state["started"] > SCORECARD_MAX_SECONDS:
                os.kill(state["pid"], signal.SIGTERM)
                print(f"SCORECARD {day} try {state['tries']} killed after {SCORECARD_MAX_SECONDS}s")
                state["pid"] = None
            return
        print(f"SCORECARD {day} try {state['tries']} ended without a report, see {SCORECARD_LOG}")
        state["pid"] = None
    if state["tries"] >= SCORECARD_TRIES:
        return
    state["tries"] += 1
    try:
        with open(SCORECARD_LOG, "a") as log:
            process = subprocess.Popen([SCORECARD, "--date", day], stdout=log, stderr=subprocess.STDOUT,
                                       start_new_session=True)
    except OSError as exc:
        print(f"SCORECARD {day} try {state['tries']} not started: {exc}")
        return
    state.update(pid=process.pid, started=time.time())
    print(f"SCORECARD {day} try {state['tries']} started as pid {process.pid}")


def main():
    global CFG, LANE_FLOOR
    STALL_EVENTS.clear()
    ledger = load_ledger()
    with open("/Users/shyamsivakumar/.coordinator/tickets.json") as handle:
        config = json.load(handle)
    CFG = config["repos"]
    LANE_FLOOR = floor if type(floor := (config.get("lanes") or {}).get("floor", 10)) is int and floor >= 0 else 10
    before = None
    try:
        before = api_remaining()
        run_pass(ledger)
        if not DRY:
            zero_merge(SNAPSHOT)
            prune_round_caps(SNAPSHOT, ledger)
            stale = reconcile_prompt_items(SNAPSHOT)
            if stale:
                print(f"BOARD removed {stale} settled merge ask(s)")
            daily_scorecard(ledger)
    except ApiBudgetExhausted as exc:
        print(f"API BUDGET {exc}")
        if ledger.get("_item_failures", 0):
            item_failure_summary(ledger)
            raise RuntimeError(f"lane pass completed with {ledger['_item_failures']} item failures") from exc
    finally:
        try:
            after = api_remaining()
            used = {name: max(0, before[name] - after[name]) for name in after} if before else None
            print(f"API USAGE used={used} remaining={after} floor={API_FLOOR}")
        except ApiBudgetExhausted as exc:
            print(f"API USAGE unavailable: {exc}")
        if not DRY:
            save_ledger(ledger)


if __name__ == "__main__" and sys.argv[1:2] == ["undo"] and len(sys.argv) == 3:
    undone = undo_experiment(sys.argv[2])
    print(f"undone {sys.argv[2]}" if undone else f"{sys.argv[2]} is not promoted")
    if undone:
        alarms.route_update(DECISIONS_PATH, undone, "remove")
