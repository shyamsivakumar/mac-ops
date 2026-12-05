"""lane_fix: moved from lane_driver.py (split part 2, pure move). Runs in lane_driver's namespace."""
from contextlib import nullcontext
from functools import cache
import re
import runpy
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from lane_driver import (  # noqa: F401
        CFG, COORDQ, Counter, DECISIONS_PATH, DRY, GATE_ROUND_CAP, KEEP_FIXING_LABEL,
        LANE_FLOOR, OPEN_FINDINGS_NONE, OPEN_PR_LIMIT, PASS_PRS, PASS_WORKTREES, PATHS,
        Path, QUEUE, RECEIPTS, SNAPSHOT, _NON_BUILDER_TYPES, _WORKER_CANCEL, alarms,
        builder_thread, check_step, clear_gate_round_decision, duplicate_refusal, gate_in_flight, gate_rounds, gate_verdict, herdr_build_card,
        is_builder_thread_candidate, issue_held, item_boundary, journal, journal_event, journal_once,
        json, last_reply, math, message_title, model_list, orb_bridge, orb_dispatch,
        open_prs, os, owned_by_live_builder, parse_verdict, pr_action_skip, publish_decision, publisher_status,
        read_json, read_verdict, report_for_builder, run, stall_receipts, subprocess, t3,
        time, withdraw_decision,
    )

_REPO_ACCESS_DIRECT = re.compile(r"(?:could not resolve to a repository|(?:remote|fatal|gh|graphql|error):\s*(?:repository\b[^\n]*\bnot found|[^\n]*\brepository not found)|could not read username|resource not accessible by integration|permission denied\s*\(publickey\)|permission denied to\s+\S+|permission denied\b[^\n]{0,40}\b(?:repo(?:sitory)?|origin|github\.com|git\b|gh\b)|(?:cannot|could not|unable to)\s+(?:read|access)\s+(?:the\s+)?(?:repo(?:sitory)?|origin\b|github\b))", re.I)
_REPO_ACCESS_CONTEXT = re.compile(r"(?:\bgh\s+(?:pr|api|issue|repo)\b|\bgh:|\bgraphql:|\bgit\s+(?:fetch|pull|clone|ls-remote|remote)\b|\b(?:remote|fatal):|api\.github\.com|https?://github\.com/|git@github\.com:|\bgithub\s+token\b|\borg(?:anization)?\s+access\b)", re.I)
_REPO_ACCESS_ERROR = re.compile(r"(?:\b(?:http|status|code|error|returned)\s*[:=]?\s*40[134]\b|\b401\s+unauthorized\b|\b403\s+forbidden\b|\b404\s+not\s+found\b|\brepository\s+not\s+found\b|\bcould\s+not\s+resolve\s+to\s+a\s+repository\b|\b(?:permission denied|bad credentials|authentication failed|not accessible)\b)", re.I)
_FINDING_HEAD = re.compile(r"^(?:(?:#{1,6}\s+|(?:[-*]|\d+[.)])\s+))?(?:\*{1,2}|\[)?(?:(?:F\d+\s*[·:–—-]\s*)?(?:critical|major|minor|nit)|F\d+)\b(?:\s*[·:–—\]-]|\s*\*{1,2}|\s*$)", re.I)
_REPORT_FOOTER = re.compile(r"^(?:(?:VERDICT|CHECK|PROVIDES|PREREVIEW|CHECK RECORD)\s*:|```)", re.I)
_TRANSIENT_NET = re.compile(r"\b(?:timed?\s+out|timeout|connection\s+(?:refused|reset|closed)|econnreset|etimedout|rate\s+limit|too\s+many\s+requests|abuse\s+detection|http\s*(?:429|50[0234]))\b", re.I)
_CODE_LOC = re.compile(r"(?:^|[\s(`'\"])(?!https?://)(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+|[A-Za-z0-9_.-]+\.(?:py|ts|tsx|js|jsx|sh|bash|zsh|json|md|yml|yaml|toml|go|rs|swift|tla|cfg|ini|txt|c|cc|cpp|h|hpp|rb|java|kt|sql|html|css|plist)):\d+(?:[–—-]\d+)?")
_REPO_MENTION = re.compile(r"(?:github\.com[:/]|repos/|repository\s+['\"`]?|(?:-R|--repo)(?:=|\s+)['\"`]?)([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?(?=[\s'\"`#:/,.)]|$)", re.I)

def _mentions_only_other_repo(window, repo):
    mentioned = {m.group(1).lower() for m in _REPO_MENTION.finditer(window)} if isinstance(repo, str) and "/" in repo else set()
    return bool(mentioned) and repo.strip().lower() not in mentioned

def _access_reason(lines, repo=None):
    for idx, line in enumerate(lines):
        if _TRANSIENT_NET.search(line) or _CODE_LOC.search(line):
            continue
        tail = lines[idx + 1:idx + 3]
        tail = tail[:next((i for i, nxt in enumerate(tail) if _FINDING_HEAD.match(nxt) or _REPORT_FOOTER.match(nxt)), len(tail))]
        if any(_TRANSIENT_NET.search(nxt) for nxt in tail):
            continue
        has_ctx, err = bool(_REPO_ACCESS_CONTEXT.search(line)), _REPO_ACCESS_ERROR.search(line)
        if not _mentions_only_other_repo(line, repo):
            if (m := _REPO_ACCESS_DIRECT.search(line)):
                return m.group(0)
            if has_ctx and err:
                return err.group(0)
        if not (has_ctx or err):
            continue
        for nxt in tail:
            if _CODE_LOC.search(nxt):
                break
            if _mentions_only_other_repo(f"{line}\n{nxt}", repo):
                continue
            if has_ctx and (m := _REPO_ACCESS_ERROR.search(nxt)):
                return m.group(0)
            if err and _REPO_ACCESS_CONTEXT.search(nxt):
                return err.group(0)
    return None

def _repo_access_failure(text, repo=None):
    lines = [raw.strip() for raw in text.splitlines() if raw.strip()] if isinstance(text, str) and text else []
    if not lines or any(_CODE_LOC.search(line) for line in lines):
        return None
    for line in lines:
        if line.startswith("{") and '"findings"' in line:
            try:
                items = __import__("json").loads(line).get("findings")
            except ValueError:
                continue
            if isinstance(items, list) and items and not all(
                    isinstance(f, dict) and not (f.get("path") and f.get("line"))
                    and _access_reason([ln.strip() for ln in str(f.get("text") or "").splitlines() if ln.strip()], repo) for f in items):
                return None
    heads = [i for i, line in enumerate(lines) if _FINDING_HEAD.match(line)]
    if heads:
        blocks = [lines[s:heads[p + 1] if p + 1 < len(heads) else len(lines)] for p, s in enumerate(heads)]
        reasons = [_access_reason(b[:next((i for i, ln in enumerate(b) if _REPORT_FOOTER.match(ln)), len(b))], repo) for b in blocks]
        return next((r for r in reasons if r), None) if all(reasons) else None
    return _access_reason(lines, repo)

def _clear_repo_access(repo, number, ledger, withdraw_fn, cfg, dry):
    card_key = f"repo-access:{repo}#{number}"
    if dry or card_key not in ledger or repo not in cfg or withdraw_fn(f"lane-repo-access-{cfg[repo]['key']}-{number}") != "wrote":
        return False
    ledger.pop(card_key, None)
    return True

def _block_repo_access(repo, number, head, message, ledger, publish_fn, withdraw_fn, cfg, dry, journal_fn, clear_on_clean=True):
    if not isinstance(message, str) or not message.strip():
        return None
    reason = _repo_access_failure(message, repo)
    if not reason:
        if clear_on_clean:
            _clear_repo_access(repo, number, ledger, withdraw_fn, cfg, dry)
        return None
    card_key = f"repo-access:{repo}#{number}"
    if not dry and repo in cfg and ledger.get(card_key) != head:
        item = {"id": f"lane-repo-access-{cfg[repo]['key']}-{number}", "group": "Coordinator", "kind": "action",
                "title": f"{repo}#{number} gate hit GitHub repo-access failure on {(head or '')[:8]}",
                "why": f"Gate findings report a GitHub repo-access failure ({reason}); fixer skipped until access is fixed."}
        status = publish_fn(item, legacy=True)
        if status != "wrote":
            journal_fn("repo_access_alert_failed", repo, number, head, reason=reason, status=status)
            return f"blocked by GitHub repo-access failure ({reason}); owner alert failed"
        ledger[card_key] = head
        journal_fn("repo_access_blocked", repo, number, head, reason=reason)
    return f"blocked by GitHub repo-access failure ({reason})"


def repo_root(repo):
    """Return the shared checkout of a repository, or none when unknown."""
    folder = PATHS.get(repo)
    return "/Users/shyamsivakumar/Code/" + folder if folder else None


def root_workspace(thread):
    return orb_dispatch.is_root_workspace(thread, run)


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
         worktree_only=False, force_fresh=False, excluded_models=(), expected_head=None, active_counts=None,
         merge_conflict=False):
    """Send work to a thread, or start a fresh one when it cannot take it.

    With `worktree_only` the work belongs in a worktree of its own: a
    thread that works in a shared checkout of a repository never takes
    it, and the work starts a fresh worktree instead. That is the
    fix-check path's rule; the other paths keep their own routing.
    """
    if merge_conflict:
        lkey += ":conflict"
    merge_conflict = lkey.startswith("check:") and lkey.endswith(":conflict")
    if merge_conflict:
        force_fresh = False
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
        if merge_conflict and (pr.get("mergeable") != "CONFLICTING" or pr.get("baseRefName") != "main"):
            return f"skip {lkey}: PR is no longer conflicting with main"
        if expected_head and (issue := builder_thread(repo, pr.get("body") or "")[0]):
            if merge_conflict and any(
                other > pr_number and not row.get("isDraft") and re.search(rf"\bRefs #{issue}\b", row.get("body") or "")
                for other, row in open_prs(repo).items()
            ):
                return f"skip #{pr_number}: superseded by a newer pull request for #{issue}"
            ticket = read_json(["gh", "issue", "view", issue, "-R", repo, "--json", "state,labels"], fresh=True)
            if ticket.get("state") != "OPEN" or issue_held(ticket):
                return f"skip {lkey}: ticket already held or closed"
    if pr_number is not None and repo and (lkey.startswith(("fix:", "prereview-fix:", "continue:")) or merge_conflict):
        from lane_fix import _block_repo_access
        if blocked := _block_repo_access(repo, pr_number, expected_head or (pr or {}).get("headRefOid") or "",
                                         message, ledger, publish_decision, withdraw_decision, CFG, DRY, journal_event,
                                         clear_on_clean=lkey.startswith(("fix:", "prereview-fix:"))):
            return f"skip {lkey}: {blocked}"
    dropped_id = dropped_ledger_item(ledger[lkey]) if lkey in ledger else None
    if lkey in ledger and not dropped_id:
        return f"skip {lkey}: conflict repair already queued" if merge_conflict else f"already done {lkey}"
    if dropped_id:
        force_fresh = True
    fixes = getattr(_WORKER_CANCEL, "floor_fixes", None)
    if fixes is not None and pr and lkey.startswith(("fix:", "check:")):
        fixes[repo, pr_number] = (pr.get("createdAt", ""), pr["headRefOid"], lkey, thread_id, message, title, worktree_only)
        return f"deferred {lkey} for the floor"
    try:
        reply = t3("t3_thread_read", {"threadId": thread_id, "limit": 1}) if thread_id else {}
    except (subprocess.SubprocessError, OSError, ValueError, RuntimeError):
        if not merge_conflict:
            raise
        reply = {}
    if merge_conflict and thread_id:
        thread = reply.get("thread") if isinstance(reply, dict) else None
        if not isinstance(thread, dict) or not isinstance(thread.get("status"), str) or not thread["status"]:
            return f"skip {lkey}: builder thread could not be read"
    thread = reply.get("thread") or {}
    thread_model = {"instanceId": thread.get("providerInstanceId"), "model": thread.get("model")}
    preferred = model_list.find(thread_model, ("fix",)) if merge_conflict and thread else None

    backend_allow = (
        (lambda e: orb_bridge.supports_selection(model_list.selection_for(e, "fix"), list_name="fix"))
        if orb_bridge.on() else None
    )

    def eligible(entry):
        if backend_allow is not None and not backend_allow(entry):
            return False
        selection = entry["selection"]
        model = selection["model"]
        effective = orb_bridge.amp_model(selection, explicit=True, list_name="fix")[0] if excluded_models and orb_bridge.is_amp_thread(thread_id) else model
        return (effective and model.split("/")[-1] not in excluded_models and effective.split("/")[-1] not in excluded_models
                and model_list.load_of(entry, active_counts) < entry.get("maxConcurrent", math.inf))
    if preferred or excluded_models or active_counts is not None or backend_allow is not None:
        fixer = model_list.first_available("fix", preferred=preferred["id"] if preferred else None,
                                           active_counts=active_counts, allow=eligible)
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
        workspace = None
        if (reroute in {"model is not first available", "fresh fixer", "dropped retry", "settled"}
                and thread.get("status") in {"completed", "interrupted", "failed"}):
            workspace = orb_dispatch.lane_fixer_workspace(thread, pr, PASS_WORKTREES, run)
        if workspace is None:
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
    if merge_conflict:
        options += ["--action-key", lkey]
    _WORKER_CANCEL.launch_scope = (repo, pr_number, pr, lkey) if pr is not None else None
    try:
        receipt = run([COORDQ, "start", json.dumps(args), *options]).strip()
    except subprocess.CalledProcessError as exc:
        if duplicate_refusal(exc):
            return f"skip {lkey}: the queue already holds this message"
        detail = (exc.stderr or "").strip()
        if merge_conflict and f"the action key {lkey} is already " in detail:
            return f"skip {lkey}: already recorded by the queue"
        if detail.startswith("claims:"):
            return f"skip {lkey}: {detail}"
        raise
    except (ValueError, KeyError, TypeError, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        if pr is None:
            raise
        return f"skip {lkey}: claims or dispatch unavailable: {exc}"
    finally:
        _WORKER_CANCEL.launch_scope = None
    if not receipt:
        raise RuntimeError(f"Empty dispatch receipt for {lkey}")
    out = receipt.splitlines()[-1]
    ledger[lkey] = out
    if active_counts is not None:
        active_counts[model_list.identity(fixer["selection"])] += 1
    orb_dispatch.record_fixer_workspace(workspace, PASS_WORKTREES)
    if merge_conflict:
        journal_event("conflict_sent", repo, pr_number, expected_head, thread=thread_id if sendable else None, receipt=out)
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


def resolve_conflict(repo, pr, head, ledger, *, verdict_report=None):
    number = pr["number"]
    if verdict_report is None:
        verdict, _, reply = gate_verdict(repo, number, head, "main", ledger)
    else:
        verdict, reply = verdict_report
    if verdict in ("running", "SPLIT"):
        return f"skip #{number}: gate {verdict} on the conflicting head"
    issue, builder = builder_thread(repo, pr.get("body") or "")
    proof_path = f"evidence/{CFG[repo]['key']}-{issue}/check-proof.md" if issue else "evidence/check-proof.md"
    latest = f"Verify it is still the latest open PR for ticket #{issue}. " if issue else ""
    message = (f"Coordinator: PR #{number} in {repo} conflicts with main at {head}. Fetch origin and verify the PR branch and head. "
               f"{latest}On that branch, merge origin/main and resolve the conflicts keeping both intents. "
               f"Then {check_step(repo, proof_path)}, push the branch, and set "
               "`Builder check: PASS <full new head sha>` on its own line in the PR body. Report the new head. "
               "Do not force push or merge the PR. 45 minutes at most. "
               "Run each command under `timeout 300` and allow `timeout 900` for the full check.")
    if verdict == "FAIL":
        message += "\n\nFix the critical and major findings from the gate on this head in the same round:\n" + report_for_builder(reply)[-6000:]
    result = send(builder or "", message, message_title(repo, number, "check", head), ledger,
                  f"check:{repo}#{number}:{head}", repo=repo, pr_number=number, worktree_only=True,
                  expected_head=head, merge_conflict=True)
    return result if result.startswith("skip ") else f"#{number} fix-conflict: {result}"


def park(repo, number, issue, head, reply, ledger, why="failed its gate after two fix rounds"):
    lkey = f"park:{repo}#{number}"
    if lkey in ledger:
        return f"#{number}: parked, re-cut on the way"
    if DRY:
        return f"DRY park #{number}"
    allow = (
        (lambda e: orb_bridge.supports_selection(model_list.selection_for(e, "design"), list_name="build"))
        if orb_bridge.on() else None
    )
    recutter = model_list.first_available("build", allow=allow)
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


def record_failed_review(repo, number, head, ledger):
    count, recorded = gate_rounds.record_failed(repo, number, head, ledger)
    if recorded and count is not None and count >= GATE_ROUND_CAP:
        journal_event("round_cap", repo, number, head, reviews=count)
    return count


def no_open_findings(reply, head):
    from gate_reply import read

    return read(reply, head).no_open_findings


def gate_round_item(repo, number, head):
    """The one decisions item a pull request with no review rounds left raises."""
    return {
        "id": f"lane-gate-rounds-{repo.replace('/', '-')}-{number}",
        "group": "Coordinator",
        "kind": "ask",
        "title": f"Shyam, PR #{number} in {repo} reached its gate round cap without PASS.",
        "cause": f"{repo}#{number} head {head[:8]}: gate round cap reached without PASS",
        "why": "The lane stopped sending fix rounds. Read the last gate report before deciding what to do.",
        "options": [
            {"label": "Leave it at the cap",
             "detail": "The pull request waits for a decision on the last gate findings.",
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
    labels = pr.get("labels") if isinstance(pr, dict) else None
    return isinstance(labels, list) and any(
        isinstance(label, dict) and label.get("name") == KEEP_FIXING_LABEL for label in labels
    )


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


def extend_round_cap(repo, number, head, base, ledger, key, reply):
    if DRY or key in ledger or f"fix:{repo}#{number}:{head}" in ledger:
        return False
    if not any(f["severity"] in ("critical", "major") for f in read_verdict(reply)[1]):
        return False
    if not journal.emit("round_cap_extended", "lane", repo=repo, pr=number, head=head, base=base):
        return False
    ledger[key] = {"from": head, "base": base}
    clear_gate_round_decision(repo, number, ledger)
    return True


def bind_round_cap_head(repo, number, head, base, ledger, key):
    grant = ledger.get(key)
    count, failed_head = gate_rounds.failed_reviews(repo, number, ledger)
    if (not isinstance(grant, dict) or count != GATE_ROUND_CAP or grant.get("base") != base
            or not failed_head or grant.get("from") != failed_head or head == failed_head):
        return False
    if "head" in grant:
        return grant["head"] == head
    if DRY or not latest_fixer(stall_receipts(), f"fix:{repo}#{number}:{failed_head}"):
        return False
    pr, skip = pr_action_skip(repo, number, fresh=True)
    if skip or pr.get("headRefOid") != head or (pr.get("baseRefName") or "main") != base:
        return False
    ledger[key] = {**grant, "head": head}
    clear_gate_round_decision(repo, number, ledger)
    return True


def record_round_cap(repo, number, head, ledger, gate):
    """The clear runs first because it pops the key this write puts back."""
    key = f"roundcap:{repo}#{number}"
    prior = ledger.get(key) if isinstance(ledger.get(key), dict) else {}
    same = prior.get("head") == head
    if DRY:
        return f"DRY #{number}: no fix round, the round cap goes to coordq status"
    count = gate_rounds.rounds(repo, number, ledger)
    if count is None:
        return f"#{number}: at the gate round cap (round count unreadable)"
    removed = clear_gate_round_decision(repo, number, ledger)
    pr = next((p for p in SNAPSHOT["repos"][repo]["prs"] if p["number"] == number), {})
    lines = pr["additions"] + pr["deletions"] if "additions" in pr and "deletions" in pr else None
    ledger[key] = {"repo": repo, "pr": number, "head": head,
                   "rounds": count,
                   "gate": (gate or {}).get("threadId") or (prior.get("gate") if same else None),
                   "lines": lines, "at": prior["at"] if same else time.time()}
    if not removed:
        return (f"#{number}: no fix round, the round cap is on coordq status, "
                "the old decisions item could not be taken off the board")
    return (f"#{number}: no fix round after {count} failed reviews, "
            "the round cap is on coordq status")


def _valid_pr_inventory(repo_data, limit):
    prs = repo_data.get("prs") if isinstance(repo_data, dict) and repo_data.get("stale") is not True else None
    return prs if isinstance(prs, list) and len(prs) < limit and all(isinstance(p, dict) and type(p.get("number")) is int for p in prs) else None

def prune_round_caps(snapshot, ledger):
    """Drop the round cap keys of pull requests that are no longer open.

    A repository that is whole in the snapshot and short of the read
    limit is read whole, so a pull request missing from it is closed. A
    repository that is missing, stale or at the limit is unread or
    truncated, and keeps its keys.
    """
    from lane_fix import _clear_repo_access, _valid_pr_inventory
    repos = snapshot.get("repos") if isinstance(snapshot, dict) and isinstance(snapshot.get("repos"), dict) else {}
    for key in list(ledger):
        if key.startswith("repo-access:"):
            repo, _, num = key[len("repo-access:"):].rpartition("#")
            prs = _valid_pr_inventory(repos.get(repo), OPEN_PR_LIMIT) if num.isdigit() else None
            if prs is not None:
                pr = next((p for p in prs if p["number"] == int(num)), None)
                pfx = f"merge-pass:{repo}#{num}:{pr['headRefOid']}" if pr and pr.get("headRefOid") else None
                if pr is None or (pfx and any((k == pfx or k.startswith(pfx + ":")) and v and v not in ("FAIL", "SPLIT") and not str(v).startswith("skip ") for k, v in ledger.items())):
                    _clear_repo_access(repo, int(num), ledger, withdraw_decision, CFG, DRY)
            continue
        if not key.startswith("roundcap:"):
            continue
        value = ledger[key]
        if not isinstance(value, dict):
            del ledger[key]
            continue
        prs = _valid_pr_inventory(repos.get(value.get("repo")), OPEN_PR_LIMIT)
        if prs is not None and value.get("pr") not in [pr["number"] for pr in prs]:
            del ledger[key]


def prereview_findings(repo, number, head, body, builder, proof_path, ledger):
    """Send the findings of a head's pre-review to its builder, once, before the gate.

    A pre-review that is clean, unreadable or malformed holds nothing back:
    it is journaled and the gate goes on. A pull request owned by a live
    builder or an `Owner:` session gets the findings in the journal and no card.
    """
    sent = f"prereview-fix:{repo}#{number}:{head}"
    if sent in ledger or not os.path.exists(RECEIPTS):
        return None
    def skip(reason):
        journal_once("prereview_skipped", repo, number, head, ledger, sent, reason=reason)
    try:
        receipts = json.loads(Path(RECEIPTS).read_text())
    except (OSError, json.JSONDecodeError, ValueError):
        return skip("the pre-review receipts file could not be read")
    if not isinstance(receipts, dict):
        return skip("the pre-review receipts file is malformed")
    thread = receipts.get(f"prereview:{repo}#{number}:{head}")
    if thread is None:
        return None
    if not isinstance(thread, str) or not thread.strip():
        return skip("the pre-review receipt thread id is invalid")
    try:
        if gate_in_flight(thread):
            return None
        reply = last_reply(thread)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        return skip("the pre-review could not be read")
    lines = [line.strip() for line in reply.splitlines() if line.strip()] if isinstance(reply, str) else []
    markers = {line for line in lines if line in ("PREREVIEW: CLEAN", "PREREVIEW: FINDINGS")}
    verdict = lines[-1] if lines and lines[-1] in markers and len(markers) == 1 else None
    if verdict == "PREREVIEW: CLEAN":
        from lane_fix import _clear_repo_access
        _clear_repo_access(repo, number, ledger, withdraw_decision, CFG, DRY)
        if not DRY and f"repo-access:{repo}#{number}" not in ledger:
            ledger[sent] = "clean"
        return None
    if verdict != "PREREVIEW: FINDINGS":
        return skip("the reply has conflicting or non-final PREREVIEW lines" if markers else "the reply has no PREREVIEW line")
    raw_findings = "\n".join(line for line in reply.splitlines() if line.strip() != "PREREVIEW: FINDINGS").strip()
    if not raw_findings:
        return skip("the reply has empty PREREVIEW findings")
    from lane_fix import _block_repo_access
    if blocked := _block_repo_access(repo, number, head, raw_findings, ledger, publish_decision, withdraw_decision, CFG, DRY, journal_event):
        return f"skip #{number}: {blocked}"
    findings = raw_findings[-6000:]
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
    return f"#{number} prereview fix: " + send(builder, msg, message_title(repo, number, "pre-review findings", head), ledger, sent, repo=repo, pr_number=number, expected_head=head)


def latest_fixer(receipts, key):
    retries = [k for k in receipts if k.startswith(key + ":retry") and k[len(key) + 6:].isdigit()]
    return receipts.get(max(retries, key=lambda k: int(k[len(key) + 6:]), default=key))


def read_queue():
    from lane_fix import _ticket_cli

    return _ticket_cli()["read_queue_snapshot"](Path(QUEUE).parent).data


@cache
def _ticket_cli():
    from pathlib import Path
    installed = Path(__file__).resolve().with_name("ticket")
    return runpy.run_path(str(installed if installed.is_file() else installed.parent.parent / "bin/ticket"))


def repo_builder_slot(repo, settings, queue_path, call, *, preview):
    if settings.get("maxBuilders") is not None:
        return _ticket_cli()["repo_builder_slot"](repo, settings, queue_path, call, preview=preview)
    return nullcontext()


def retry_idle_fixer(repo, number, head, message, ledger, fix_key, receipts):
    from lane_fix import _block_repo_access
    if blocked := _block_repo_access(repo, number, head, message, ledger, publish_decision, withdraw_decision, CFG, DRY, journal_event, clear_on_clean=False):
        return f"skip #{number}: {blocked}"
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
    from lane_fix import repo_builder_slot
    with repo_builder_slot(repo, CFG[repo], Path(QUEUE), t3, preview=DRY) as reason:
        if reason:
            return f"skip #{number}: {reason}"
        return f"#{number} resend: " + send(thread_id, message, message_title(repo, number, "continue", head), ledger,
                                            retry, repo=repo, pr_number=number, force_fresh=True, worktree_only=True,
                                            excluded_models=models, expected_head=head)


def restack_sends(rows, repos, receipts, queue, read_pr):
    stacks = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("event") not in {"stack_prepared", "ticket_started", "attempt_ended"}:
            continue
        repo, ticket, attempt = row.get("repo"), row.get("ticket"), row.get("attempt")
        if not isinstance(repo, str) or repo not in repos or type(ticket) is not int or type(attempt) is not int:
            continue
        key = repo, ticket
        previous = stacks.get(key)
        if row["event"] == "stack_prepared":
            stacks[key] = row
        elif previous and (attempt > previous["attempt"] or
                           (attempt == previous["attempt"] and row["event"] == "attempt_ended")):
            del stacks[key]
    if not stacks:
        return
    threads = receipts()
    try:
        actions = queue().get("actionKeys") or {}
    except (OSError, ValueError, AttributeError):
        print("stack updates skipped: queue unreadable")
        return
    if not isinstance(actions, dict):
        return
    read_pr = cache(read_pr)
    for (repo, ticket), row in stacks.items():
        request = f"ticket:{repo}#{ticket}:a{row['attempt']}"
        thread = threads.get(request)
        data = row.get("data")
        recorded = data.get("stackedOn") if isinstance(data, dict) else None
        match = re.fullmatch(r"([1-9][0-9]*):([0-9a-f]{40})", str(recorded))
        if not isinstance(thread, str) or not thread or not match:
            continue
        number, pinned = match.groups()
        key = f"stack:{request}:{number}"
        if f"{key}:merged" in actions:
            continue
        pr = read_pr(repo, number)
        if not isinstance(pr, dict) or pr.get("baseRefName") != "main":
            continue
        head = pr.get("headRefOid")
        if not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head):
            continue
        if pr.get("state") == "MERGED":
            target, message = "merged", (f"Base PR #{number} merged. Fetch origin and rebase onto origin/main with "
                                         "`git rebase --onto origin/main <old-base-sha>`, using the base your branch used. "
                                         "Publish from a fresh branch if a force push would be needed. Point the PR at main, "
                                         "rerun the builder check, and then mark it ready.")
        elif pr.get("state") == "OPEN" and head != pinned:
            target, message = head, (f"Please rebuild on {head} from base PR #{number}. Verify the PR still has "
                                     "this head before rebuilding. Reapply only your ticket's commits to it. "
                                     "Keep any PR in draft and avoid force pushes.")
        else:
            continue
        action = f"{key}:{target}"
        if action not in actions:
            yield repo, ticket, action, thread, message


def top_up_fixes(ledger, fixes):
    from lane_fix import repo_builder_slot, restack_sends

    def read_base(repo, number):
        try:
            return read_json(["gh", "pr", "view", number, "-R", repo, "--json",
                              "state,headRefOid,baseRefName"], fresh=True)
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError):
            journal_once("stack_base_unreadable", repo, int(number), None, ledger, f"stack-unreadable:{repo}#{number}")
            return None

    if not DRY:
        for repo, ticket, action, thread, message in restack_sends(
                journal.recent_rows(), CFG, stall_receipts, read_queue, read_base):
            with item_boundary(repo, ticket, ledger):
                args = {"threadId": thread, "message": message}
                receipt = run([COORDQ, "start", json.dumps(args), "--action-key", action, "--title", action])
                print(f"{CFG[repo]['key']:5} #{ticket} {action}: {receipt}")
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
            with repo_builder_slot(repo, CFG[repo], Path(QUEUE), t3, preview=DRY) as reason:
                if reason:
                    print(f"{CFG[repo]['key']:5} #{number} floor: deferred: {reason}")
                    continue
                result = send(thread, message, title, ledger, key, repo=repo, pr_number=number, force_fresh=bool(room) or not isolated,
                              worktree_only=isolated, expected_head=head, active_counts=counts if room else None)
            dispatched += ledger.get(key) != previous
            print(f"{CFG[repo]['key']:5} #{number} floor: {result}")
    if room and dispatched:
        journal.emit("floor_topup", "lane", live=live, queued=queued, dispatched=dispatched, floor=LANE_FLOOR)
