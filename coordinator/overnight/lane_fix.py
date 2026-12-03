"""lane_fix: moved from lane_driver.py (split part 2, pure move). Runs in lane_driver's namespace."""
from contextlib import ExitStack, contextmanager
import fcntl
import json
import re
import subprocess
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from lane_driver import (  # noqa: F401
        CFG, COORDQ, Counter, DRY, GATE_ROUND_CAP, KEEP_FIXING_LABEL,
        LANE_FLOOR, OPEN_FINDINGS_NONE, OPEN_PR_LIMIT, PASS_PRS, PASS_WORKTREES, PATHS,
        Path, QUEUE, RECEIPTS, SNAPSHOT, _NON_BUILDER_TYPES, _WORKER_CANCEL,
        builder_thread, check_step, clear_gate_round_decision, duplicate_refusal, gate_in_flight, gate_verdict, herdr_build_card,
        is_builder_thread_candidate, issue_held, item_boundary, journal, journal_event, journal_once,
        last_reply, math, message_title, model_list, orb_bridge,
        open_prs, os, owned_by_live_builder, parse_verdict, pr_action_skip, publish_decision, publisher_status,
        read_json, read_verdict, report_for_builder, run, stall_receipts, t3,
        time,
    )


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

    def eligible(entry):
        selection = entry["selection"]
        model = selection["model"]
        effective = orb_bridge.amp_model(selection, explicit=True, list_name="fix")[0] if excluded_models and orb_bridge.is_amp_thread(thread_id) else model
        return (effective and model.split("/")[-1] not in excluded_models and effective.split("/")[-1] not in excluded_models
                and model_list.load_of(entry, active_counts) < entry.get("maxConcurrent", math.inf))
    if preferred or excluded_models or active_counts is not None:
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
    if workspace and workspace["type"] == "existing_worktree":
        PASS_WORKTREES.add(workspace["worktreePath"])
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
    count, failed_head = failed_reviews(repo, number, ledger)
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
    removed = clear_gate_round_decision(repo, number, ledger)
    pr = next((p for p in SNAPSHOT["repos"][repo]["prs"] if p["number"] == number), {})
    lines = pr["additions"] + pr["deletions"] if "additions" in pr and "deletions" in pr else None
    count, _ = failed_reviews(repo, number, ledger)
    ledger[key] = {"repo": repo, "pr": number, "head": head,
                   "rounds": count,
                   "gate": (gate or {}).get("threadId") or (prior.get("gate") if same else None),
                   "lines": lines, "at": prior["at"] if same else time.time()}
    if not removed:
        return (f"#{number}: no fix round, the round cap is on coordq status, "
                "the old decisions item could not be taken off the board")
    return (f"#{number}: no fix round after {count} failed reviews, "
            "the round cap is on coordq status")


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


def _admission_threads(call, project, ticket_prefix, maximum):
    args = {"statuses": ["preparing", "queued", "starting", "running", "waiting"],
            "includeSubagents": False, "limit": 100}
    args.update({"allProjects": True} if ticket_prefix else {"projectId": project})
    if ticket_prefix and maximum is None:
        args["titleContains"] = ticket_prefix
    threads = {}
    while True:
        page = call("t3_thread_list", args.copy())
        if not isinstance(page["threads"], list):
            raise ValueError("invalid thread list")
        for row in page["threads"]:
            tid = row["threadId"]
            if not isinstance(tid, str) or not tid or not isinstance(row.get("title", ""), str):
                raise ValueError("invalid thread entry")
            if ticket_prefix and maximum is not None and not isinstance(row.get("projectId"), str):
                raise ValueError("thread has no project")
            threads[tid] = row
        cursor = page.get("nextCursor")
        if cursor is None:
            total = page.get("total", len(threads))
            if type(total) is not int or total != len(threads):
                raise ValueError("incomplete thread list")
            return threads
        if type(cursor) is not int or cursor <= args.get("cursor", 0) or not page["threads"]:
            raise ValueError("thread list pagination did not advance")
        args["cursor"] = cursor


def _review_slot(payload):
    return (str(payload.get("taskType") or "").lower() in
            {"review", "gate", "prereview", "pre-review", "self-review", "panel", "vote", "audit"}
            or bool(re.fullmatch(r"[\w-]+ review #\d+ [a-f0-9]{8}", payload.get("title", ""), re.I)))


def _queued_builders(repo, settings, queue):
    pending = {}
    for item in queue["items"]:
        args = item["args"]
        if (item.get("tool") == "t3_thread_launch" and args.get("projectId") == settings["projectId"]
                and not _review_slot(args)):
            pending[item["id"]] = f"queue #{item['id']}"
        elif item.get("tool") == "t3_thread_send" and (item.get("claim") or [None])[0] == repo:
            pending[item["id"]] = args["threadId"]
    for attempt in queue.get("launchAttempts", {}).values():
        if not attempt.get("thread") or attempt.get("outcome") or attempt.get("rejected"):
            continue
        fields = attempt["fields"]
        if fields.get("repo") == repo and fields["kind"] not in {"review", "gate"}:
            pending[fields["item"]] = attempt["thread"]
    for row in queue.get("started", []):
        if (row.get("thread") and row.get("title", "").startswith(settings["key"] + "#")
                and str(row["id"]) in queue.get("reserved", {})):
            pending[row["id"]] = row["thread"]
    return set(pending.values())


@contextmanager
def repo_builder_slot(repo, settings, queue_path, call, *, ticket_prefix="", preview=False):
    maximum = settings.get("maxBuilders")
    if maximum is None and not ticket_prefix:
        yield None
        return
    with ExitStack() as locks:
        reason = None
        try:
            if maximum is not None:
                if type(maximum) is not int or maximum < 1:
                    raise ValueError("maxBuilders must be a positive integer")
                if not preview:
                    queue_path.parent.mkdir(parents=True, exist_ok=True)
                    lock = locks.enter_context(queue_path.with_name(f"builders-{settings['key']}.lock").open("a"))
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                try:
                    queue = json.loads(queue_path.read_bytes())
                except FileNotFoundError:
                    queue = {"items": []}
                pending = _queued_builders(repo, settings, queue)
            threads = _admission_threads(call, settings["projectId"], ticket_prefix, maximum)
            duplicate = next((tid for tid, row in threads.items()
                              if ticket_prefix and row.get("title", "").startswith(ticket_prefix)), None)
            if duplicate:
                reason = f"already started: thread {duplicate} ({threads[duplicate]['title']})"
            elif maximum is not None:
                active = {tid for tid, row in threads.items()
                          if row.get("projectId", settings["projectId"]) == settings["projectId"]
                          and not _review_slot(row)}
                occupied = len(active | pending)
                if occupied >= maximum:
                    reason = f"{repo} maxBuilders={maximum} reached ({occupied} live or queued builders)"
        except BlockingIOError:
            reason = f"{repo} builder admission is busy"
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError, subprocess.SubprocessError) as exc:
            reason = f"cannot read live builder activity for {repo} ({exc})"
        yield reason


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
    from lane_fix import repo_builder_slot
    with repo_builder_slot(repo, CFG[repo], Path(QUEUE), t3, preview=DRY) as reason:
        if reason:
            return f"skip #{number}: {reason}"
        return f"#{number} resend: " + send(thread_id, message, message_title(repo, number, "continue", head), ledger,
                                            retry, repo=repo, pr_number=number, force_fresh=True, worktree_only=True,
                                            excluded_models=models, expected_head=head)


def top_up_fixes(ledger, fixes):
    from lane_fix import repo_builder_slot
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
