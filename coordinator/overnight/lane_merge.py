import json
import re
import subprocess
import time
from typing import TYPE_CHECKING

import tickets_config

if TYPE_CHECKING:
    from lane_driver import (
        CFG, COORDQ, DRY, LANDED_ELSEWHERE, LOOP_RELEASE_LABEL, LOOP_REPO,
        MERGE_WAIT_PASSES, PASS_PRS, SNAPSHOT, _check_cancelled, clear_gate_round_decision,
        close_check, close_failed_item, fail_size, fast_forward_main, gate_policy,
        gate_split_decision, gate_verdict, issue_record, journal, merge_watch, _WORKER_CANCEL,
        journal_once, journal_verdict, loop_merge_item, manual_merge_ask, merge_mode,
        merge_on_reviewed_base, merge_wait_item, merged_without_gate_item, pr_action_skip,
        prompt_paths, prompt_pull,
        orb_bridge, publish_decision, publisher_status, read_json, record_verify_fix, run, settle_dead_run,
        stall_receipts, t3, withdraw_decision,
    )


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
    # Shyam 2026-12-03 20:10: no protected core, loop code merges loose and the harness heals itself.
    # The hold comes back only when the config sets loopCodeHold to true.
    import tickets_config as config  # local: lane_driver rebinds this function to its own globals
    try:
        if config.load().get("loopCodeHold") is not True:
            return None
    except (OSError, ValueError):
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
    if (not getattr(_WORKER_CANCEL, "merge_watch_ready", True)
            or not journal.emit("merge_intent", "lane", repo=repo, pr=number, head=head, base=base)):
        return f"#{number}: merge_watch unavailable, no merge until it is"
    merged, note = merge_on_reviewed_base(repo, number, head, base)
    landed = LANDED_ELSEWHERE.pop((repo, number, head), None)
    if merged or landed:
        fields = {"path": "lane", "thread": gate["threadId"], "base": base, "landed_base": landed or base,
                  "verdict": "PASS", **({"prompt": True} if prompt == prompt_paths.HOLD else {})}
        recorded = merge_watch.emit_merged_once(repo, number, head, int(issue) if issue else None, fields)
        if not recorded and not any(r.get("event") == "merged" and r.get("repo") == repo and r.get("pr") == number
                                    for r in journal.recent_rows() if isinstance(r, dict)):
            print(f"merge_watch: #{number} write unconfirmed, the next pass reconciles it")
            return note
    if not merged:
        return note
    close_after_merge(repo, number, head, issue, gate, ledger)
    return note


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


def job_query(thread, limit=1, **params):
    return {"threadId": thread, "limit": limit, **params}


def runner_reader(run, coordq, gone=None):
    try:
        if tickets_config.load().get("RUNNER_PORT") is not True:
            return None
    except (OSError, ValueError):
        return None

    def read(query, fallback=None):
        command = [coordq, "runner", "read", "job", json.dumps(query)]
        try:
            reply = json.loads(run(command))
            job, items = reply["thread"], reply.get("items") or []
            if (job["threadId"] != query["threadId"] or not isinstance(job["status"], str)
                    or not isinstance(items, list) or any(not isinstance(item, dict) for item in items)):
                raise ValueError("invalid runner job response")
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            if gone and gone(exc):
                return fallback
            raise
        except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
            raise subprocess.CalledProcessError(1, command, stderr="unreadable runner job response") from exc
        return reply

    return read


def settle_ticket_threads(repo, number, issue, ledger):
    from lane_merge import job_query, runner_reader

    read = runner_reader(run, COORDQ)
    owned = re.compile(rf"(?:fix|check|continue|gate|vote|regate):{re.escape(repo)}#{number}:|ticket:{re.escape(repo)}#{re.escape(str(issue))}(?::a\d+)?$")
    receipts = stall_receipts()
    for key, thread in sorted(receipts.items()):
        lkey = f"ticket-settled:{thread}"
        if (DRY or lkey in ledger or not isinstance(thread, str) or not owned.match(key)
                or orb_bridge.is_amp_thread(thread) or receipts.get(f"model:{thread}")):
            continue
        try:
            query = job_query(thread)
            reply = read(query) if read else t3("t3_thread_read", query)
            status = (reply.get("thread") or {}).get("status")
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
            print(f"CLOSE {thread}: thread unread ({exc}); left for the next pass")
            continue
        if status in ("completed", "failed", "interrupted") and settle_dead_run(thread):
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
        if verdict == "PASS":
            if close_after_merge(repo, number, head, found.group(1), gate, ledger, merged_at=pr.get("mergedAt")):
                print(f"{CFG[repo]['key']:5} #{number}: merged earlier, ticket closed and main fast-forwarded")
            else:
                print(f"{CFG[repo]['key']:5} #{number}: merged earlier, close failed, board item raised")
        else:
            publish_decision(merged_without_gate_item(repo, number, head, found.group(1), verdict))
            ledger[lkey] = "item raised"


def merge_candidates(repo, ledger):
    import request_id

    receipts = stall_receipts()
    for key, thread in sorted(receipts.items()):
        if not key.startswith("gate:") or receipts.get(f"brief:{thread}") != "lane-merges":
            continue
        gate_id = request_id.parse(key)
        if (gate_id.kind != "gate" or gate_id.repo != repo
                or key != request_id.gate(repo, gate_id.pr, gate_id.head)):
            continue
        settled = f"merge-pass:{repo}#{gate_id.pr}:{gate_id.head}:{thread}"
        if settled not in ledger:
            yield gate_id.pr, gate_id.head, thread, receipts.get(f"base:{thread}")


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
