from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from collections.abc import Callable, Collection, MutableMapping
from dataclasses import dataclass, field
import argparse  # noqa: F401
from collections import Counter  # noqa: F401
import contextlib  # noqa: F401
import io  # noqa: F401
import hashlib
import math, threading
import runpy  # noqa: F401
import shlex
import json
import os
from pathlib import Path, PurePosixPath
import re
import signal  # noqa: F401
import subprocess
import sys
import threading
import time
from datetime import datetime as local_datetime, timedelta  # noqa: F401
from types import FunctionType
from typing import Literal, NamedTuple, Optional
from zoneinfo import ZoneInfo  # noqa: F401

for _dir in (Path(__file__).resolve().parent, Path(__file__).resolve().parent.parent / "bin"):
    if (_dir / "models.py").is_file() and str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

import alarms
import models as model_list
import stall
import orb_bridge
import orb_dispatch
from orb_dispatch import worktree_branch as worktree_branch

# The GitHub call path and the prompt paths live next to the coordq and ticket
# binaries: one cache, one floor and one usage log for every caller, and the
# lane reads the same prompt list the gate brief does (Refs #543).
_BIN_DIR = str(Path(__file__).resolve().parents[1] / "bin")
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)
import gh_gateway
import close_check as close_check
import gate_policy
import gate_state as gate_rounds
from gate_state import GATE_ROUND_CAP, failed_reviews as failed_reviews
import gate_score  # noqa: F401
import gate_vote  # noqa: F401
import journal
import merge_watch
import verify_fix  # noqa: F401
from gate_policy import (LANE_REPOS, MERGE_REPOS, complete_pass, merge_mode, parse_verdict,  # noqa: F401
                         read_verdict, report_for_builder)
import prompt_paths
import proof_file
from lane_briefs import OPEN_FINDINGS_NONE, UNSTICK_BRIEF  # noqa: F401
from lane_dead import (
    DEAD_PR_PAGE as DEAD_PR_PAGE,
    DEAD_REVIEW_TITLE as DEAD_REVIEW_TITLE,
    DEAD_TICKET_TITLE as DEAD_TICKET_TITLE,
    FAILING_REPLY_RE as FAILING_REPLY_RE,
    IDLE_SETTLE_AFTER_SECS as IDLE_SETTLE_AFTER_SECS,
    IDLE_SETTLE_PER_PASS as IDLE_SETTLE_PER_PASS,
    IDLE_SETTLE_UNTIL_SECS as IDLE_SETTLE_UNTIL_SECS,
    _proof_matches_head as _proof_matches_head,
    dead_pr_head as dead_pr_head,
    dead_reference as dead_reference,
    dead_reference_outcome as dead_reference_outcome,
    dead_run_model as dead_run_model,
    dead_run_outcome as dead_run_outcome,
    dead_superseded as dead_superseded,
    dead_ticket_numbers as dead_ticket_numbers,
    dead_ticket_prs as dead_ticket_prs,
    idle_completed_threads as idle_completed_threads,
    passing_local_commit as passing_local_commit,
    project_threads as project_threads,
    recover_dead_runs as recover_dead_runs,
    settle_dead_run as settle_dead_run,
    settle_idle_completed as settle_idle_completed,
    strip_continue_prefix as strip_continue_prefix,
)
from lane_merge import (
    CLOSE_TRANSIENT_RETRIES as CLOSE_TRANSIENT_RETRIES,
    SETTLE_LOOKBACK_DAYS as SETTLE_LOOKBACK_DAYS,
    SETTLE_PR_LIMIT as SETTLE_PR_LIMIT,
    after_merge as after_merge,
    base_moved_item as base_moved_item,
    close_after_merge as close_after_merge,
    failed_checklist_lines as failed_checklist_lines,
    merge_candidates as merge_candidates,
    merge_pass as merge_pass,
    merge_passed_pr as merge_passed_pr,
    prompt_pass as prompt_pass,
    settle_merged_prs as settle_merged_prs,
    settle_ticket_threads as settle_ticket_threads,
    shyam_review_hold as shyam_review_hold,
    superseded_by as superseded_by,
)

from lane_fix import (  # noqa: E402
    repo_root as repo_root,
    root_workspace as root_workspace,
    dropped_ledger_item as dropped_ledger_item,
    branch_on_origin as branch_on_origin,
    send as send,
    resolve_conflict as resolve_conflict,
    park as park,
    record_failed_review as record_failed_review,
    no_open_findings as no_open_findings,
    gate_round_item as gate_round_item,
    cap_waived as cap_waived,
    waive_round_cap as waive_round_cap,
    extend_round_cap as extend_round_cap,
    bind_round_cap_head as bind_round_cap_head,
    record_round_cap as record_round_cap,
    prune_round_caps as prune_round_caps,
    prereview_findings as prereview_findings,
    latest_fixer as latest_fixer,
    read_queue as read_queue,
    retry_idle_fixer as retry_idle_fixer,
    top_up_fixes as top_up_fixes,
)
from lane_cards import (  # noqa: E402
    board_items as board_items,
    board_keys as board_keys,
    board_snapshot as board_snapshot,
    card_on_board as card_on_board,
    round_cap_to_board as round_cap_to_board,
    gate_round_decision as gate_round_decision,
    clear_gate_round_decision as clear_gate_round_decision,
    publish_decision as publish_decision,
    loop_merge_item as loop_merge_item,
    herdr_build_card as herdr_build_card,
    withdraw_decision as withdraw_decision,
    reconcile_prompt_items as reconcile_prompt_items,
    close_failed_ticket as close_failed_ticket,
    card_candidate as card_candidate,
    message_title as message_title,
    manual_merge_ask as manual_merge_ask,
    close_failed_item as close_failed_item,
    merged_without_gate_item as merged_without_gate_item,
    merge_wait_item as merge_wait_item,
    watchdog as watchdog,
    zero_merge as zero_merge,
    promotion_card as promotion_card,
    settle_promotion as settle_promotion,
    raise_click_once as raise_click_once,
)

from lane_verdict import (  # noqa: E402
    scope_refused as scope_refused,
    gatekeep_gave_up as gatekeep_gave_up,
    gate_in_flight as gate_in_flight,
    classify_failure as classify_failure,
    finding_class as finding_class,
    size_exempt as size_exempt,
    fail_size as fail_size,
    route_for as route_for,
    failure_class as failure_class,
    verdict_builder_models as verdict_builder_models,
    journal_verdict as journal_verdict,
    settle_read_gate as settle_read_gate,
    gate_score_on as gate_score_on,
    second_pass as second_pass,
    vote_wait_start as vote_wait_start,
    gate_verdict as gate_verdict,
    gate_split_decision as gate_split_decision,
)
from lane_watch import (  # noqa: E402
    exit_status as exit_status,
    signal_status as signal_status,
    launchd_state as launchd_state,
    process_seconds as process_seconds,
    log_age as log_age,
    silence_alarm as silence_alarm,
    watchdog_signal as watchdog_signal,
    inbox_liveness as inbox_liveness,
    item_failure_summary as item_failure_summary,
    write_factory_state as write_factory_state,
    undo_command as undo_command,
    promote_experiment as promote_experiment,
    undo_experiment as undo_experiment,
    compare_decision as compare_decision,
    check_experiments as check_experiments,
    parse_fault_signature as parse_fault_signature,
    record_verify_fix as record_verify_fix,
    _verify_journal_state as _verify_journal_state,
    _run_verify_fix as _run_verify_fix,
    check_verify_fixes as check_verify_fixes,
    scorecard_running as scorecard_running,
    daily_scorecard as daily_scorecard,
)


def _bind_lane_actions():
    """Keep the driver's live globals for callers that configure the lane at runtime."""
    namespace = globals()
    for name, action in namespace.copy().items():
        if isinstance(action, FunctionType) and action.__module__ in {"lane_dead", "lane_merge", "lane_fix", "lane_cards", "lane_verdict", "lane_watch"}:
            bound = FunctionType(action.__code__, namespace, name, action.__defaults__, action.__closure__)
            bound.__kwdefaults__ = action.__kwdefaults__
            bound.__annotations__ = action.__annotations__
            namespace[name] = bound


_bind_lane_actions()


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
_PASS_CFG = ContextVar("lane_repo_config")


class _LaneConfig(MutableMapping):
    def __init__(self):
        self._default = {}

    def _current(self):
        return _PASS_CFG.get(self._default)

    def __getitem__(self, repo):
        return self._current()[repo]

    def __setitem__(self, repo, settings):
        self._current()[repo] = settings

    def __delitem__(self, repo):
        del self._current()[repo]

    def __iter__(self):
        return iter(self._current())

    def __len__(self):
        return len(self._current())


CFG = _LaneConfig()


@contextmanager
def lane_config(cfg):
    token = _PASS_CFG.set(cfg)
    try:
        yield
    finally:
        _PASS_CFG.reset(token)


_read_gate_verdict = gate_verdict


def rollup_green(pr):
    rows = pr.get("statusCheckRollup")
    return bool(isinstance(rows, list) and rows and all(
        isinstance(row, dict) and (row.get("context") or row.get("name"))
        and (row.get("conclusion") or row.get("state")) in ("SUCCESS", "success") for row in rows
    ))


def gate_receipt_names(repo, number, head, settings):
    pr, _ = pr_action_skip(repo, number, fresh=True)
    if pr.get("headRefOid") != head or not rollup_green(pr):
        return set()
    path = proof_file.path_for(settings.get("key"), close_check.issue_of(pr.get("body")))
    state, receipt = proof_file.fetch(repo, path, head)
    checked, checks = close_check._revert_receipt(receipt if state == proof_file.FOUND else None)
    if not checks:
        return set()
    if checked != head:
        try:
            comparison = api_json(f"repos/{repo}/compare/{checked}...{head}")
            base, files = comparison["merge_base_commit"]["sha"], comparison["files"]
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            return set()
        if (base != checked or not isinstance(files, list) or len(files) != 1
                or not isinstance(files[0], dict) or files[0].get("filename") != path or files[0].get("status") not in ("added", "modified")):
            return set()
    return {name for name, _ in close_check.proof_rows(receipt, headers=close_check.REVERT_PROOF_HEADERS)}


def gate_verdict(repo, number, head, base, ledger):
    result = _read_gate_verdict(repo, number, head, base, ledger)
    verdict, gate, reply = result
    cfg = _PASS_CFG.get(None)
    settings = (cfg or {}).get(repo, {})
    if verdict == "PASS" and cfg is not None and gate_policy.check_records_required(repo, settings):
        cited = gate_policy.pass_lines(reply, head)
        if (gate_policy.verdict(cited, head) != "PASS"
                or gate_policy.verdict(cited, head, check_names=gate_receipt_names(repo, number, head, settings)) != "PASS"):
            return "none", gate, reply
    return result


LANE_FLOOR = 10
QUEUE_DIR = os.environ.get("COORDQ_DIR", "/Users/shyamsivakumar/Code/coordinator/queue")
RECEIPTS = os.path.join(QUEUE_DIR, "dispatch-receipts.json")
QUEUE = os.path.join(QUEUE_DIR, "queue.json")
# The decisions board the lane raises one item on. The path comes from the
# environment, so a test or a dry run writes its item to a scratch file
# and never to the board Shyam reads.
DECISIONS_PATH = alarms.DECISIONS_PATH
gate_rounds_used = gate_rounds.used
KEEP_FIXING_LABEL = "gate:keep-fixing"  # Read by lane_fix.cap_waived / waive_round_cap (bound into this namespace)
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


_ITEM_ERROR_LOCK = threading.Lock()


def item_error_line(text):
    """One whole ITEM ERROR line per call; worker threads print these concurrently (tick alert 2026-12-06)."""
    with _ITEM_ERROR_LOCK:
        print(text)
        sys.stdout.flush()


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
    if cmd[:2] == [COORDQ, "start"] and (scope := getattr(_WORKER_CANCEL, "launch_scope", None)):
        cmd = [*cmd, *claim_options(*scope)]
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
        item_error_line(f"ITEM ERROR repo={repo} item={item} command={command!r} exit={code} output={(first[0] if first else '')!r}")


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
    end = time.monotonic() + limit
    threads = [
        (repo, threading.Thread(target=copy_context().run, args=(target, repo),
                                name=f"lane-{phase}-{repo}", daemon=True))
        for repo in repos
    ]
    completed, raised = {}, None
    [t.start() for _, t in threads]; [t.join(max(0.0, end - time.monotonic())) for _, t in threads]
    for repo, t in threads:
        if t.is_alive():
            cancels[repo].set(); ledger["_item_failures"] = ledger.get("_item_failures", 0) + 1; item_error_line(f"ITEM ERROR repo={repo} item={phase} command='worker' exit=timeout output='worker exceeded {limit:g}s deadline; abandoned for this pass'"); (not DRY and journal.emit("worker_timeout", "lane", repo=repo, item=phase, deadline=limit))
        else:
            wl = wls[repo]; ledger.update({k: v for k, v in wl.items() if k != "_item_failures" and (k not in base or (v is not base[k] and base[k] != v))}); [ledger.pop(k, None) for k in set(base) - set(wl)]
            if f := wl.get("_item_failures", 0): ledger["_item_failures"] = ledger.get("_item_failures", 0) + f
            if repo in errors: raised = errors[repo] if (raised is None or isinstance(errors[repo], ApiBudgetExhausted)) else raised
            elif repo in results: completed[repo] = results[repo]
    if raised is not None: raise raised
    return completed
def t3(tool, args):
    from orb_dispatch import live_runner

    _check_cancelled()

    def transport(tool, args, *, timeout=None):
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


    operation = tool.removeprefix("t3_thread_")
    if operation != tool and operation in {"list", "read", "send"} and (runner := live_runner(transport)):
        if operation == "send":
            return runner.send(prepared=args)
        options = dict(args)
        if operation == "list":
            return runner.read(**options)
        handle = options.pop("threadId", None)
        if not isinstance(handle, str) or not handle:
            raise ValueError("a thread id is required")
        return runner.read(handle, **options)
    return transport(tool, args)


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


def _thread_matches_pr(info, repo, number, head_ref, *, allow_branch=True):
    if not isinstance(info, dict): return False
    if allow_branch and head_ref and ((isinstance(info.get("branch"), str) and info["branch"].strip() == head_ref)
                                      or orb_dispatch.thread_workspace_branch(info) == head_ref):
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
            if (direct and tid not in live_set) or orb_dispatch.has_workspace_branch(t): continue
            if reads >= max_reads: break
            reads += 1
            info = read_thread_fn(tid)
            merged = {**t, **(info if isinstance(info, dict) else {})}
            if is_builder_thread_candidate(merged) and _thread_matches_pr(
                merged, repo, number, head_ref, allow_branch=bool(project_id and merged.get("projectId") == project_id)
            ):
                return tid
    return direct


def publisher_status(repo, pr, *, cfg=None):
    settings = (CFG if cfg is None else cfg).get(repo, {})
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


def pr_action(pr, builder, verdict="absent", gate_live=False, builder_live=False, repo=None, scope_failed=False, *, cfg=None):
    head = pr.get("headRefOid") or ""
    body = pr.get("body") or ""
    configured = cfg if cfg is not None else _PASS_CFG.get(None)
    require_rollup = configured is not None and gate_policy.check_records_required(repo, configured.get(repo, {}))
    if require_rollup and not rollup_green(pr):
        pr = {**pr, "statusCheckRollup": []}
    checks = pr.get("statusCheckRollup") or []
    failed = any((c.get("conclusion") or c.get("state") or "").upper()
                 in {"FAIL", "FAILURE", "ERROR", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED"} for c in checks)
    status = publisher_status(repo, pr, cfg=cfg)
    check_ok = (status == "success" if status
                else bool(head and re.search(rf"(?m)^Builder check: PASS {re.escape(head)}\s*$", body)))
    if pr.get("isDraft"):
        state, action = "draft", "finish"
    elif pr.get("mergeable") == "CONFLICTING":
        state, action = "conflict", "rebase"
    elif not re.search(r"\bRefs #\d+", body):
        state, action = "no-ticket-link", "link"
    elif require_rollup and not checks:
        return "check-missing", "none"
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
    if repo and (CFG if cfg is None else cfg).get(repo, {}).get("build") == "here":
        return state, "none"
    return (state, action) if builder else ("needs-you", "needs-you")


def journal_event(event, repo, number, head, **fields):
    if not DRY:
        journal.emit(event, "lane", repo=repo, pr=number, head=head, **fields)


def journal_once(event, repo, number, head, ledger, key, **fields):
    if not DRY and key not in ledger:
        ledger[key] = event
        journal_event(event, repo, number, head, **fields)


FINDING_CLASSES = (
    ("scope", re.compile(r"(?i)\bedits?\b[^.\n]{0,30}\b(?:proofs?|tests?)\b|\boutside (?:the |this )?(?:ticket|scope)|\bscope drift\b|\bbelongs? in (?:its own|another|a separate)\b")),
    ("size", re.compile(r"(?i)\b\d+[- ](?:counted[- ]|changed[- ]|code[- ])*lines?\b[^.\n]{0,60}\b(?:cap|limit|aggregate)\b|\b(?:size|line|file) cap\b|\bover the cap\b|\b150[- ]line\b|\bcode files? (?:against|over)\b")),
    ("proof", re.compile(r"(?i)\bunproved\b|\bnot proved\b|\bproofs? (?:does not|doesn't|never|only|starts|hashes|calls)\b|\bnever exercised\b|\bis (?:still )?missing\b|\bno (?:owed|demonstrated|valid)\b|\bcase is missing\b|\breceipt\b")),
)


OVER_CAP_LINES = 150
OVER_CAP_FILES = 3


SIZE_BLOCKER = re.compile(r"(?i)\b150[- ](?:counted[- ])?(?:code[- ])?lines?\b|\b(?:stop|stops|stopping)\b[^.\n]{0,40}\b150\b|\bsize cap\b|\bline cap\b")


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


def pr_action_skip(repo, number, fresh=False):
    try:
        pr = (None if fresh else open_prs(repo).get(number)) or read_json(
            ["gh", "pr", "view", str(number), "-R", repo, "--json", PR_FIELDS], fresh=True)
    except ApiBudgetExhausted:
        raise
    except (RuntimeError, ValueError, subprocess.SubprocessError, OSError):
        pr = {}
    pr = pr if isinstance(pr, dict) else {}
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


def claim_options(repo, number, pr, owner):
    query = ["gh", "pr", "view", str(number), "-R", repo, "--json", "headRefOid,baseRefName,baseRefOid,state"]
    current = read_json(query, fresh=True)
    check_only = (owner.startswith("check:") and not owner.endswith(":conflict")
                  and pr.get("mergeable") != "CONFLICTING")
    entries = [] if check_only else prompt_paths.page_entries(
        read_json(["gh", "api", "--paginate", "--slurp", f"repos/{repo}/pulls/{number}/files?per_page=100"], fresh=True))
    head, base, base_sha = current["headRefOid"], current["baseRefName"], current["baseRefOid"]
    if (not head or not base_sha or current["state"] != "OPEN" or (head, base) != (pr["headRefOid"], pr["baseRefName"])
            or entries is None or (not check_only and not prompt_paths.list_is_complete(entries, pr.get("changedFiles")))
            or current != read_json(query, fresh=True)):
        raise ValueError("PR head, base or files could not be verified")
    files = [] if check_only else prompt_paths.entries_paths(entries)
    return ["--claim", json.dumps([repo, number, files, owner, head, base, base_sha])]


NEVER_START = {("shyamsivakumar/strategy-replay-workbench", 468)}


MAC_OPS_REPO = "shyamsivakumar/mac-ops"
SRW_REPO = "shyamsivakumar/strategy-replay-workbench"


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


OWNER_GRACE_HOURS = 6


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


def unreviewed_ticket(item, key):
    match = re.search(rf"\(ticket {re.escape(key)}-(\d+)\)", str(item.get("title") or ""))
    return int(match.group(1)) if match else None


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


UNREVIEWED_REASONS = {
    "absent": "no gate attempt for this head has a recorded base, so the merge cannot be tied to a reviewed base",
    "none": "the gate reply on this head is not a complete PASS (it needs PROVIDES, CHECK and VERDICT lines)",
    "FAIL": "the gate on this head said FAIL",
    "SPLIT": "two gates on this head disagreed",
    "running": "a gate on this head is still running",
}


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


Action = Literal["skip", "running", "split", "merge", "continue", "check_waiver", "check_prompt",
                 "retry_prompt", "extend_cap", "resume_fixer", "hold_cap"]


class PrActionState(NamedTuple):
    repo: str
    head: str
    base: str
    closed: bool
    conflict: bool
    settings: dict
    extension_key: str


class GateActionState(NamedTuple):
    verdict: str
    reply: str
    reviews: Optional[int] = None
    waived: Optional[bool] = None
    prompt: Optional[str] = None


def decide_pr_action(pr_state: PrActionState, gate_state: GateActionState, ledger: dict) -> Action:
    verdict = gate_state.verdict
    if pr_state.closed and verdict != "PASS":
        return "skip"
    if verdict == "running":
        return "running"
    if verdict == "SPLIT":
        return "split"
    if verdict == "PASS" and not pr_state.conflict:
        return "merge"
    reviews = gate_state.reviews
    if reviews is None or reviews < GATE_ROUND_CAP or gate_state.waived:
        return "continue"
    if gate_state.waived is None:
        return "check_waiver"
    if verdict != "FAIL" or pr_state.conflict:
        return "hold_cap"
    if gate_state.prompt == prompt_paths.UNKNOWN:
        return "retry_prompt"
    if gate_state.prompt is not None and gate_state.prompt != prompt_paths.HOLD:
        return "merge"
    if (gate_state.prompt is None and pr_state.extension_key not in ledger
            and no_open_findings(gate_state.reply, pr_state.head)):
        return "check_prompt"
    if (reviews == GATE_ROUND_CAP and pr_state.settings.get("builtBy") != "harness"
            and merge_mode(pr_state.repo, {**pr_state.settings, "merge": "lane"}) != "ascend"):
        grant = ledger.get(pr_state.extension_key)
        return "resume_fixer" if grant == {"from": pr_state.head, "base": pr_state.base} else "extend_cap"
    return "hold_cap"


def act_on_pr(repo, number, ledger, allow_merge_repo=False):
    if repo not in LANE_REPOS and not (allow_merge_repo and repo in MERGE_REPOS):
        return None
    pr = next((p for p in SNAPSHOT.get("repos", {}).get(repo, {}).get("prs", []) if p["number"] == number), {})
    if pr.get("state") != "OPEN":
        return None
    current_pr, skip = pr_action_skip(repo, number)
    if skip:
        if current_pr.get("state") in ("MERGED", "CLOSED"):
            if DRY:
                return None
            # The pull request says it is settled, so its merge ask is
            # answered by whoever settled it. A state that did not come back
            # says nothing, so the card stays: an unread state is not a
            # closed pull request.
            withdraw_decision(f"prompt-merge-{CFG[repo]['key']}-{number}")
            _, builder = builder_thread(repo, current_pr.get("body") or pr.get("body") or "")
            if not builder or f"ticket-settled:{builder}" in ledger:
                return None
            thread = (read_thread({"threadId": builder, "limit": 1}, {}) or {}).get("thread") or {}
            if (not thread.get("settled") and thread.get("status") in {"completed", "failed", "interrupted"}
                    and _thread_matches_pr(thread, repo, number, pr.get("headRefName"))
                    and all(p.get("repository") == repo and p.get("number") == number
                            for p in thread.get("pullRequests") or [])):
                settle_dead_run(builder, ledger)
            return None
        return skip
    pr = {**pr, **current_pr}
    head, body = pr.get("headRefOid"), pr.get("body") or ""
    if not isinstance(head, str) or not head:
        return f"skip #{number}: PR head could not be read"
    issue, builder = builder_thread(repo, body)
    conflict = (pr.get("mergeable") == "CONFLICTING" and not pr.get("isDraft") and pr.get("baseRefName") == "main"
                and CFG[repo].get("build") != "here"
                and merge_mode(repo, {**CFG[repo], "merge": "lane"}) != "ascend")
    closed = False
    if (issue and superseded_by(repo, number, int(issue))
            and (conflict or gate_verdict(repo, number, head, pr.get("baseRefName") or "main", ledger)[0] != "PASS")):
        if conflict and not DRY:
            key = f"check:{repo}#{number}:{head}:conflict"
            try:
                pending = next((item for item in read_queue()["items"] if item.get("actionKey") == key), None)
                if pending:
                    run([COORDQ, "drop", str(pending["id"])])
                    ledger.pop(key, None)
            except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                return f"skip #{number}: superseded by a newer PR for #{issue}, pending conflict item could not be cancelled"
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
    if not conflict and (pr.get("mergeable") == "CONFLICTING" or not check_ok):
        why = "it conflicts with main" if pr.get("mergeable") == "CONFLICTING" else f"it has no passing check on head {head}"
        if CFG[repo].get("build") == "here":
            return owned_by_live_builder(repo, number, head, body, builder, ledger) or herdr_build_card(repo, number, head, why)
        msg = (f"Coordinator: PR #{number} cannot be gated because {why}. Update the branch from origin/main if needed, "
               f"{check_step(repo, proof_path)}, push, set "
               "`Builder check: PASS <full new head sha>` on its own line in the PR body, and report the head. 45 minutes at most; every command under `timeout 300` (full repo check up to `timeout 900`).")
        return f"#{number} fix-check: " + send(builder or "", msg, message_title(repo, number, "check", head), ledger, f"check:{repo}#{number}:{head}", pr_number=number, worktree_only=True)
    if not conflict and (findings := prereview_findings(repo, number, head, body, builder, proof_path, ledger)):
        return findings
    base = pr.get("baseRefName") or "main"
    verdict, gate, reply = gate_verdict(repo, number, head, base, ledger)
    extension_key = f"round-cap-extension:{repo}#{number}"
    pr_state = PrActionState(repo, head, base, closed, conflict, CFG[repo], extension_key)
    gate_state = GateActionState(verdict, reply)
    action = decide_pr_action(pr_state, gate_state, ledger)
    if action == "skip":
        return None
    if action == "running":
        return f"#{number}: gate running"
    size = fail_size(repo, number, head, ledger, reply) if verdict == "FAIL" else "ok"
    if gate:
        journal_verdict(repo, number, head, verdict, gate, ledger, report=reply, size=size, base=base)
    if action == "split":
        journal_once("merge_held", repo, number, head, ledger,
                     f"journal-held:{repo}#{number}:{head}:split", reason="split")
        return gate_split_decision(repo, number, head)
    if action == "merge":
        clear_gate_round_decision(repo, number, ledger)
        return merge_passed_pr(repo, number, head, pr, "" if closed else issue, gate, ledger)
    extra_fixer = False
    if verdict == "FAIL":
        reviews = record_failed_review(repo, number, head, ledger)
        if reviews is None:
            if not waive_round_cap(repo, number, head, pr, ledger):
                return f"#{number}: at the gate round cap (round count unreadable)"
            gate_state = gate_state._replace(waived=True)
        else:
            gate_state = gate_state._replace(reviews=reviews)
        action = decide_pr_action(pr_state, gate_state, ledger)
        if action == "check_waiver":
            gate_state = gate_state._replace(waived=waive_round_cap(repo, number, head, pr, ledger))
            action = decide_pr_action(pr_state, gate_state, ledger)
        if action == "check_prompt":
            gate_state = gate_state._replace(prompt=prompt_pull(repo, number, pr.get("changedFiles"), base, head))
            action = decide_pr_action(pr_state, gate_state, ledger)
        if action == "retry_prompt":
            return (f"skip #{number}: gate FAIL at round cap, the changed-file list could not be read on "
                    f"head {head[:8]}, next run retries")
        if action == "merge":
            return merge_passed_pr(repo, number, head, pr, issue, gate, ledger)
        if action in ("extend_cap", "resume_fixer") and extend_round_cap(repo, number, head, base, ledger, extension_key, reply):
            return f"#{number}: round cap extended, fresh fixer pending"
        extra_fixer = action == "resume_fixer"
        if action in ("hold_cap", "extend_cap"):
            result = gate_round_decision(repo, number, head, ledger, gate)
            if any(f["severity"] in ("critical", "major")
                   and re.match(r"(?:the |this )?design is wrong\b", f["text"], re.I)
                   and not SIZE_BLOCKER.search(f["text"].split(". ", 1)[0]) for f in read_verdict(reply)[1]):
                return result + ". Re-cut proposal: at most two ordered tickets."
            return result
        if (reviews is not None and reviews < GATE_ROUND_CAP and repo in gate_policy.STRICT_SIZE_REPOS and issue
                and route_for(classify_failure(reply, size, {})) == "recut" and CFG[repo].get("build") != "here"
                and gate_policy.partial_claim(body) is None):
            return park(repo, number, issue, head, reply, ledger, f"is over the {OVER_CAP_LINES} code line cap")
    if conflict:
        return resolve_conflict(repo, pr, head, ledger, verdict_report=(verdict, reply))
    if verdict == "FAIL" and CFG[repo].get("build") == "here" and not extra_fixer:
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
        return f"#{number} fix: " + send("" if extra_fixer else builder or "", msg,
                                        message_title(repo, number, "gate findings", head), ledger, fix_key,
                                        pr_number=number, force_fresh=True, expected_head=head if extra_fixer else None)
    reviews = gate_rounds.rounds(repo, number, ledger)
    if reviews is None:
        if not waive_round_cap(repo, number, head, pr, ledger):
            return f"#{number}: at the gate round cap (round count unreadable)"
    else:
        gate_state = gate_state._replace(reviews=reviews)
        if decide_pr_action(pr_state, gate_state, ledger) == "check_waiver" and not (
                waive_round_cap(repo, number, head, pr, ledger)
                or bind_round_cap_head(repo, number, head, base, ledger, extension_key)):
            return gate_round_decision(repo, number, head, ledger, gate)
    if verdict == "none" and gatekeep_gave_up(repo, number, head):
        ledger[f"needs-you:{repo}#{number}:{head}"] = "gate ended without verdict after gatekeep retries"
        return f"#{number}: needs-you, gate ended without verdict after gatekeep retries"
    if scope_refused(repo, number, head):
        return f"#{number}: scope-fail on head {head[:8]} (gatekeep refused scope)"
    if pr_action_skip(repo, number, fresh=True)[1]:
        return None
    return f"#{number}: waiting for gatekeep to gate head {head[:8]}"


def fast_forward_main(repo, *, incoming=None):
    canonical = repo_root(repo)
    key = CFG.get(repo, {}).get("key", repo)
    if not canonical or not os.path.isdir(canonical):
        print(f"{key:5} no local checkout for {repo}; main not fast-forwarded")
        return False
    if DRY:
        return False
    listing = run(["git", "-C", canonical, "worktree", "list", "--porcelain", "-z"])
    records = [record.split("\0") for record in listing.split("\0\0") if record]
    if not records or any(not record[0].startswith("worktree ") for record in records):
        raise RuntimeError("invalid worktree listing; main update refused")
    main_paths = [record[0][len("worktree "):] for record in records if "branch refs/heads/main" in record]
    if len(main_paths) > 1:
        raise RuntimeError("multiple main worktrees; main update refused")
    if not main_paths:
        run(["git", "-C", canonical, "fetch", "origin", "main:main"])
        return True

    path = main_paths[0]
    git = ["git", "-C", path]
    branch = [*git, "symbolic-ref", "--quiet", "HEAD"]
    if run(branch) != "refs/heads/main":
        raise RuntimeError("main worktree branch changed; main update refused")
    if incoming is None:
        remote_main = "refs/remotes/origin/main"
        run([*git, "fetch", "--no-write-fetch-head", "origin", f"refs/heads/main:{remote_main}"], timeout=120)
        incoming = run([*git, "rev-parse", "--verify", f"{remote_main}^{{commit}}"], timeout=60)
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", incoming):
        print(f"{key:5} main refresh skipped, could not read incoming main commit")
        return False

    status_cmd = [*git, "--no-optional-locks", "status", "--porcelain=v1", "-z",
                  "--untracked-files=no", "--no-renames", "--ignore-submodules=untracked"]
    diff_cmd = [*git, "diff", "--no-ext-diff", "--name-only", "--no-renames",
                "--ignore-submodules=none", "-z", "HEAD", incoming, "--"]
    path_lists = []
    try:
        for probe, command in (("git status", status_cmd), ("incoming diff", diff_cmd)):
            _check_cancelled()
            result = subprocess.run(command, capture_output=True, check=True, timeout=60)
            raw = result.stdout
            paths = raw.split(b"\0")[:-1]
            if result.stderr or (raw and (not raw.endswith(b"\0") or not all(paths))):
                raise ValueError("unreadable Git path list")
            if probe == "git status":
                if any(record[:2] == b"  " or not re.fullmatch(rb"[ MADTU]{2} .+", record, re.DOTALL)
                       for record in paths):
                    raise ValueError("malformed Git status")
                paths = [record[3:] for record in paths]
            path_lists.append({PurePosixPath(os.fsdecode(name)) for name in paths})
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"{key:5} main refresh skipped, could not read {probe} ({type(exc).__name__})")
        return False

    dirty, changed = path_lists
    changed_or_parent = changed | {parent for name in changed for parent in name.parents}
    overlap = sorted(str(name) for name in dirty
                     if name in changed_or_parent or changed.intersection(name.parents))
    if overlap:
        files = ", ".join(repr(name) for name in overlap)
        digest = hashlib.sha256(os.fsencode("\0".join([repo, *overlap]))).hexdigest()
        card_id = f"dirty-primary-{digest}-MO-0"
        detail = f"incoming main changes locally edited files in {repo}: {files}"
        suffix = ""
        if not card_on_board(card_id) and journal.latest_decision(card_id) is None:
            card = {"id": card_id, "group": "Coordinator", "kind": "action",
                    "title": f"Main refresh skipped for {repo}",
                    "why": f"{detail}. Resolve the local edits in {path} to resume the refresh."}
            if publish_decision(card, legacy=True) != "wrote":
                suffix = " (owner card could not be published)"
        print(f"{key:5} main refresh skipped, {detail}{suffix}")
        return False

    if run(branch) != "refs/heads/main":
        raise RuntimeError("main worktree branch changed; main update refused")
    run([*git, "merge", "--ff-only", "--no-autostash", incoming])
    return True


_COMMIT_OID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
MAIN_REFRESH_LS_REMOTE_TIMEOUT = 20
MAIN_REFRESH_FETCH_TIMEOUT = 120
MAIN_REFRESH_FETCH_RETRIES = 1
MAIN_REFRESH_FETCH_BACKOFF = 2.0


def _is_fetch_timeout(exc):
    return isinstance(exc, subprocess.TimeoutExpired) or (
        isinstance(exc, subprocess.CalledProcessError) and exc.returncode == 124
    )


def _remote_main_oid(output):
    for line in (output or "").splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == "refs/heads/main" and _COMMIT_OID.fullmatch(parts[0]):
            return parts[0]
    return None


def _origin_main_matches(path):
    try:
        local = run(["git", "-C", path, "rev-parse", "--verify", "refs/remotes/origin/main"],
                    timeout=MAIN_REFRESH_LS_REMOTE_TIMEOUT)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return False
    if not _COMMIT_OID.fullmatch(local):
        return False
    try:
        remote_out = run(["git", "-C", path, "ls-remote", "origin", "refs/heads/main"],
                         timeout=MAIN_REFRESH_LS_REMOTE_TIMEOUT)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return False
    return _remote_main_oid(remote_out) == local


def _fetch_origin_main(repo, path):
    if _origin_main_matches(path):
        return True
    cmd = ["git", "-C", path, "fetch", "origin", "main"]
    attempts = 1 + max(0, int(MAIN_REFRESH_FETCH_RETRIES))
    for attempt in range(attempts):
        try:
            run(cmd, timeout=MAIN_REFRESH_FETCH_TIMEOUT)
            return True
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            if not _is_fetch_timeout(exc):
                raise
            if attempt + 1 < attempts:
                _check_cancelled()
                if MAIN_REFRESH_FETCH_BACKOFF > 0:
                    time.sleep(MAIN_REFRESH_FETCH_BACKOFF)
                continue
            code = getattr(exc, "returncode", "timeout")
            print(f"ITEM WARNING repo={repo} item=main-refresh command={shlex.join(cmd)!r} "
                  f"exit={code} output='git fetch origin main timed out after {attempts} attempts; skipping'")
            if not DRY:
                journal.emit("main_refresh_fetch_timeout", "lane", repo=repo, item="main-refresh", attempts=attempts)
            return False
    return False


def drift_ff(ledger):
    for repo in PATHS:
        with item_boundary(repo, "main-refresh", ledger):
            if repo not in LANE_REPOS:
                continue
            d = repo_root(repo)
            if not d or not os.path.isdir(d):
                print(f"{CFG[repo]['key']:5} checkout absent: {d}; skipping")
                continue
            if not _fetch_origin_main(repo, d):
                continue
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
            if fast_forward_main(repo, incoming=ids[1]):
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
    allow = (
        (lambda e: orb_bridge.supports_selection(model_list.selection_for(e, "chore"), list_name="build"))
        if orb_bridge.on() else None
    )
    unsticker = model_list.first_available("build", allow=allow)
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


_BOARD_SNAPSHOT, _RECOVER_DEAD_RUNS = board_snapshot, recover_dead_runs


VERIFY_FIX_WINDOW_HOURS = 72.0
VERIFY_FAULT_RE = re.compile(r"(?im)^[ \t]*fault(?:[ \t]+signature)?[ \t]*:[ \t]*([^\r\n]*)\r?$")
_VERIFY_FIELDS = ("before_count", "before_rate", "after_count", "after_rate", "after_hours", "window_hours", "reason")


def watch_merges():
    seen, now = {}, time.time()
    state = os.environ.get("COORD_MERGE_WATCH_STATE", merge_watch.STATE)
    try:
        cursors = json.loads(Path(state).read_bytes())
    except (OSError, ValueError):
        cursors = {}
    floor = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - merge_watch.LOOKBACK * 86400))
    def fetch(cmd, *, timeout, **_):
        try:
            result = gh_gateway.run(cmd, timeout=timeout, limit=API_FLOOR, caller_name=LANE_CALLER)
            if not result.returncode and isinstance(rows := json.loads(result.stdout), list) and len(rows) < merge_watch.LIMIT:
                repo = cmd[4]
                start = "" if isinstance(cursors, dict) and cursors.get(repo) else floor
                seen[repo] = {(repo, int(row["number"])) for row in rows if row["mergedAt"] >= start}
            return result
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
            raise RuntimeError(str(exc)) from exc
    try:
        merge_watch.run_watch(state_path=state, repos=CFG, dry_run=DRY, now=now, run=fetch)
        merged = {(row.get("repo"), row.get("pr")) for row in journal.recent_rows(now)
                  if isinstance(row, dict) and row.get("event") == "merged"}
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError) as exc:
        print(f"merge_watch: {exc}")
        return set()
    ready = {repo for repo, expected in seen.items() if DRY or expected <= merged}
    for repo in seen.keys() - ready:
        print(f"merge_watch: {repo}: merged rows still missing")
    return ready


@dataclass
class Shift:
    cfg: Optional[dict]
    repos: Collection[str]
    snapshot: dict
    stall_state: dict
    out: Callable[..., None]
    ledger: dict = field(default_factory=dict)
    watched: Collection[str] = ()
    stall_events: list = field(default_factory=list)


_ACTIVE_SHIFT = ContextVar("active_lane_shift")


@contextmanager
def lane_shift(shift):
    global LANE_REPOS, SNAPSHOT, print
    if _ACTIVE_SHIFT.get(None) is shift:
        yield
        return
    prior = LANE_REPOS, SNAPSHOT, globals().get("print")
    LANE_REPOS, SNAPSHOT, print = shift.repos, shift.snapshot, shift.out
    token = _ACTIVE_SHIFT.set(shift)
    try:
        with lane_config(shift.cfg) if shift.cfg is not None else contextlib.nullcontext():
            yield
    finally:
        shift.snapshot = SNAPSHOT
        _ACTIVE_SHIFT.reset(token)
        LANE_REPOS, SNAPSHOT, print = prior
        if print is None:
            del print


def refresh_snapshot(ledger, **options):
    global SNAPSHOT
    SNAPSHOT = board_snapshot(ledger, **options)
    return SNAPSHOT


def run_pass(shift, *, watched=(), cfg=None):
    global SNAPSHOT, STALL_STATE
    legacy = not isinstance(shift, Shift)
    if legacy:
        shift = Shift(cfg, LANE_REPOS, SNAPSHOT, STALL_STATE, print, shift, watched, STALL_EVENTS)
    try:
        with lane_shift(shift):
            _run_pass(shift)
    finally:
        if legacy:
            SNAPSHOT, STALL_STATE = shift.snapshot, shift.stall_state


def _run_pass(shift):
    ledger, watched = shift.ledger, shift.watched
    ledger.pop("_item_failures", None)
    PASS_PRS.clear()
    PASS_WORKTREES.clear()
    watchdog()
    drift_ff(ledger)
    if not isinstance(shift.stall_state, dict):
        shift.stall_state = {}
    state = shift.stall_state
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

    lane_set, merge_set, busy_results, extra = set(shift.repos), {r for r in MERGE_REPOS if r not in gate_policy.LANE_REPOS}, {}, [r for r in MERGE_REPOS if r not in shift.repos]
    def _run_one_repo(repo, wl):
        _WORKER_CANCEL.merge_watch_ready = repo in watched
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
    if board_snapshot is _BOARD_SNAPSHOT: swept = pending(ledger.get("_board_snapshot")); refresh_snapshot(ledger, force=swept, _pipeline=(_run_one_repo, extra, busy_results))
    else: refresh_snapshot(ledger)
    if board_snapshot is not _BOARD_SNAPSHOT and pending(SNAPSHOT): refresh_snapshot(ledger, force=True); swept = True
    if not busy_results.pop("_ran", False): SNAPSHOT.setdefault("repos", {}); busy_results = run_repo_workers(list(shift.repos) + extra, "lane", _run_one_repo, ledger)
    if recover_dead_runs is _RECOVER_DEAD_RUNS: run_repo_workers(["t3"], "idle-settle", lambda _, wl: settle_idle_completed(wl), ledger)
    markers = stall_markers(SNAPSHOT, stall_receipts()); progressed = any(stall.moved(state, k, it["marker"]) for k, it in markers.items()) or bool(stall.arrived(state, board_keys(SNAPSHOT)))
    [shift.stall_events.append({**it, **ev}) or print(f"STALL {k}: no new commit or receipt for {ev['idle']} ticks; reported, the shift keeps working it") for k, it in sorted(markers.items()) if (ev := stall.observe(state, k, it["marker"]))]; stall.prune(state, set(markers))
    if ev := stall.board(state, progressed or any(busy_results.values()), board_items(SNAPSHOT)):
        print(f"STALL board: no board progress for {ev['idle']} ticks; the board is swept again")
        shift.stall_events.append(ev)
        if not swept:
            refresh_snapshot(ledger, force=True)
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


def load_pass_inputs():
    ledger = load_ledger()
    with open("/Users/shyamsivakumar/.coordinator/tickets.json") as handle:
        return ledger, json.load(handle)


def main(shift=None, *, lanes=None):
    global LANE_FLOOR, SNAPSHOT, STALL_STATE
    legacy = shift is None
    if legacy:
        STALL_EVENTS.clear()
        ledger, config = load_pass_inputs()
        lanes = config.get("lanes")
        shift = Shift(config["repos"], LANE_REPOS, SNAPSHOT, STALL_STATE, print, ledger, stall_events=STALL_EVENTS)
    LANE_FLOOR = floor if type(floor := (lanes or {}).get("floor", 10)) is int and floor >= 0 else 10
    try:
        with lane_shift(shift):
            _run_main(shift)
    finally:
        if legacy:
            SNAPSHOT, STALL_STATE = shift.snapshot, shift.stall_state
    return shift.cfg


def _run_main(shift):
    ledger = shift.ledger
    before = None
    try:
        before = api_remaining()
        shift.watched = watch_merges() if shift.cfg else ()
        run_pass(shift)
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
        withdraw_decision(undone)
