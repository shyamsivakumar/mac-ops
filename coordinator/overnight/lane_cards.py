"""lane_cards: moved from lane_driver.py (split part 2, pure move). Runs in lane_driver's namespace."""
from contextvars import ContextVar
import os
from pathlib import Path
import subprocess
from typing import TYPE_CHECKING

_KEEP_DESIGN_NOTE = ContextVar("lane_keep_design_note", default=None)

def _decisions_path(configured, default=None):
    live = "/Users/shyamsivakumar/Code/coordinator/decisions.json"
    if str(configured) != live:
        return configured
    base = (default if default and str(default) != live else None) or os.environ.get("COORDINATOR_DECISIONS") or live
    if str(base) == live and (iso := os.environ.get("COORDINATOR_TEST_ISOLATION_DIR")):
        path = Path(iso) / "decisions.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.exists() or path.write_text('{"items": []}\n')
        return str(path)
    return base

if TYPE_CHECKING:
    from lane_driver import (  # noqa: F401
        CFG, DECISIONS_PATH, DRY, GATE_ROUND_CAP, LANE_REPOS, UNREVIEWED_REASONS,
        WATCH, _check_cancelled, alarms, compare_decision, gate_round_item, inbox_liveness,
        journal, launchd_state, log_age, merge_mode, open_prs, pr_item, re, sys,
        read_json, record_round_cap, signal, start, ticket_held, time,
        undo_command, undo_experiment, unreviewed_ticket, watchdog_signal, write_factory_state,
        BOARD_REFRESH_PASSES, PASS_PRS, pull_settled, read_backoff, run_repo_workers, ticket_closed,
    )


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


def card_on_board(alarm_id):
    """True when the decisions item is on the board it belongs to.

    The item id is fixed per pull request, so the board is the only place
    that says whether the card is still there. A board that cannot be read
    reads as no card, so a missing card is raised again instead of being
    trusted to a ledger key.
    """
    from lane_cards import _decisions_path
    _, board = alarms.read_board(alarms.board_for(_decisions_path(DECISIONS_PATH, alarms.DECISIONS_PATH), alarm_id))
    return any(isinstance(entry, dict) and entry.get("id") == alarm_id
               for entry in (board or {"items": []})["items"])


def round_cap_to_board(repo):
    return CFG[repo].get("build") == "here"


def design_note_id(repo, number):
    return f"design-note-{repo.replace('/', '-')}-{number}"


def design_note_item(repo, number, head, rounds=None, gate=None, cap=3):
    count, short = (rounds if type(rounds) is int and rounds >= cap else cap), str(head or "")[:8]
    gate_ref = f" (last gate thread {gate})" if isinstance(gate, str) and gate else ""
    return {"id": design_note_id(repo, number), "group": "Coordinator", "kind": "action",
            "title": f"Design note needed for {repo}#{number}: stopped after {count} failed gate rounds.",
            "cause": f"{repo}#{number} head {short}: {count} failed gate rounds (cap {cap})",
            "why": (f"{repo}#{number} hit the {cap}-round gate convergence cap on head {short} ({count} failed reviews){gate_ref}. "
                    "Gate and fix launches are stopped instead of running a 4th findings round. Bring a design note to the Coordinator or re-cut the PR (add `gate:keep-fixing` only after resolving the design issue).")}


def gate_round_decision(repo, number, head, ledger, gate=None):
    """Raise the one decisions item for a pull request that used its rounds.

    The board holds one item per pull request: the item has a fixed id,
    so a later pass over the same pull request finds it already raised
    instead of raising a second one. The ledger key alone is not proof
    that the card is there: a card that was withdrawn or never written is
    raised again, so the ledger and the board cannot disagree.
    """
    from lane_cards import _KEEP_DESIGN_NOTE, _decisions_path, design_note_item
    board = _decisions_path(DECISIONS_PATH, alarms.DECISIONS_PATH)
    if not round_cap_to_board(repo):
        token = _KEEP_DESIGN_NOTE.set((repo, number))
        try:
            note = record_round_cap(repo, number, head, ledger, gate)
        finally:
            _KEEP_DESIGN_NOTE.reset(token)
        if not DRY and isinstance(entry := ledger.get(f"roundcap:{repo}#{number}"), dict):
            item = design_note_item(repo, number, head, entry.get("rounds"), entry.get("gate"), GATE_ROUND_CAP)
            alarms.route_update(board, item["id"], "raise", item)
        return note
    lkey = f"rounds-decision:{repo}#{number}"
    item = {**gate_round_item(repo, number, head), "why": f"The lane stopped after {GATE_ROUND_CAP} failed gate rounds instead of running a 4th findings round. Bring a design note or re-cut the PR before requesting another gate."}
    if lkey in ledger:
        if DRY:
            return f"DRY #{number}: no fix round, the decisions item is on the board"
        if alarms.migrate_stale(board, item["id"]) != "wrote":
            return f"#{number}: the decisions item could not be published"
        if card_on_board(item["id"]):
            return f"#{number}: no fix round, the decisions item is on the board"
        if alarms.route_update(board, item["id"], "raise", item) != "wrote":
            return f"#{number}: the decisions item could not be published"
        return f"#{number}: no fix round, the decisions item was raised again"
    if DRY:
        return f"DRY #{number}: no fix round, one decisions item"
    if alarms.route_update(board, item["id"], "raise", item) != "wrote":
        return f"#{number}: the decisions item could not be published"
    ledger[lkey] = item["id"]
    return (f"#{number}: no fix round after {GATE_ROUND_CAP} failed reviews, "
            "one decisions item is on the board")


def clear_gate_round_decision(repo, number, ledger):
    """Take the decisions item of a pull request off the board when it passes.

    Returns False when the item is still on the board. The ledger key
    stays, so the next pass retries the removal.
    """
    from lane_cards import _KEEP_DESIGN_NOTE, _decisions_path, design_note_id
    board = _decisions_path(DECISIONS_PATH, alarms.DECISIONS_PATH)
    ledger.pop(f"roundcap:{repo}#{number}", None)
    ok, lkey, alarm_id = True, f"rounds-decision:{repo}#{number}", gate_round_item(repo, number, "")["id"]
    if lkey in ledger or (not DRY and (card_on_board(alarm_id) or alarms._has_alarm(board, alarm_id))):
        if not DRY and alarms.route_update(board, alarm_id, "remove") != "wrote":
            ok = False
        else:
            ledger.pop(lkey, None)
    note_id = design_note_id(repo, number)
    if not DRY and _KEEP_DESIGN_NOTE.get() != (repo, number) and (card_on_board(note_id) or alarms._has_alarm(board, note_id)):
        ok &= alarms.route_update(board, note_id, "remove") == "wrote"
    return ok


def decision_route(item):
    subject = item["id"]
    category = item.get("category")
    if category in ("spend", "permissions"):
        return category, "deny"
    if category == "merge_hold":
        return category, "hold"
    if subject.startswith(("prompt-merge-", "manual-merge-", "closed-not-planned-", "lane-gate-split-")):
        return "merge_hold", "hold"
    if subject.startswith(("lane-close-failed-", "lane-merged-unreviewed-")):
        return "merge_hold", "keep open"
    if subject.startswith("base-moved-"):
        return "merge_hold", "keep"
    return None


def publish_decision(item, *, queue=None, legacy=False):
    from lane_cards import _decisions_path, decision_route

    _check_cancelled()
    if DRY:
        return "dry"
    subject = item.get("id") if isinstance(item, dict) else None
    if not isinstance(subject, str) or not subject.strip() or "\x00" in subject:
        sys.stderr.write("lane: decision item needs a valid id\n")
        return "failed"
    board = _decisions_path(DECISIONS_PATH, alarms.DECISIONS_PATH)
    if legacy:
        return alarms.route_update(board, subject, "raise", item)
    route = decision_route(item)
    if route is None:
        if subject.startswith("promoted-"):
            return "wrote"
        if subject.startswith(("lane-gate-rounds-", "design-note-", "herdr-build-", "lane-fix-idle-", "promote-click-")):
            if journal.latest_decision(subject) is None:
                return alarms.route_update(board, subject, "raise", item)
            return "wrote"
        return "skipped"

    if queue is None:
        raise RuntimeError("lane: decision queue is not configured")
    if journal.latest_decision(subject) is not None:
        return withdraw_decision(subject, queue=queue)
    category, default = route
    title = " ".join(part for part in (item.get("title"), item.get("why")) if part)
    status = queue.enqueue(
        {"subject": subject, "category": category, "default": default, "deadline": time.time() + 86400,
         "title": title, "group": item.get("group"),
         "options": [option["label"] for option in item.get("options") or []]},
        once=True, fallback=lambda _: alarms.route_update(board, subject, "raise", item),
    )["status"]
    if status == "answered":
        return withdraw_decision(subject, queue=queue)
    if status != "fallback" and (card_on_board(subject) or alarms._has_alarm(board, subject)):
        alarms.route_update(board, subject, "remove")
    return "wrote"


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


def herdr_build_card(repo, number, head, need, detail=""):
    key = CFG[repo]["key"]
    item = {"id": f"herdr-build-{key}-{number}", "group": "Coordinator", "kind": "action",
            "title": f"{key}-{number} needs work on head {head[:8]}: {need}. The Herdr session builds {repo}, so no builder thread was sent it.",
            "why": f"{repo} has build set to here. Build the fix in the Herdr session and push to the pull request branch." + detail}
    if not DRY:
        publish_decision(item)
    return f"#{number}: {repo} is built in the Herdr session, board card raised"


def withdraw_decision(item_id, *, queue=None):
    if DRY:
        return "dry"
    if queue is not None:
        try:
            queue.withdraw(item_id)
        except (OSError, ValueError) as exc:
            sys.stderr.write(f"lane: could not withdraw queued decision {item_id}: {exc}\n")
    from lane_cards import _decisions_path
    board = _decisions_path(DECISIONS_PATH, alarms.DECISIONS_PATH)
    if card_on_board(item_id) or alarms._has_alarm(board, item_id):
        return alarms.route_update(board, item_id, "remove", None)
    return "wrote"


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
    match = re.fullmatch(r"(?:prompt-merge|manual-merge|closed-not-planned|lane-gate-split)-([A-Za-z0-9]+)-(\d+)", item_id)
    if match and match.group(1) in lane_by_key:
        repo, number = lane_by_key[match.group(1)], int(match.group(2))
        return None if (repo, number) in open_prs else ("pull", repo, number)
    match = re.fullmatch(r"lane-gate-rounds-(.+)-(\d+)", item_id)
    if match and match.group(1) in repos_by_dashed:
        repo, number = repos_by_dashed[match.group(1)], int(match.group(2))
        return None if (repo, number) in open_prs else ("pull", repo, number)
    if (match := re.fullmatch(r"design-note-(.+)-(\d+)", item_id)) and match.group(1) in (dashed := {**{r.replace("/", "-"): r for r in all_by_key.values()}, **repos_by_dashed}):
        repo, number = dashed[match.group(1)], int(match.group(2))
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
    from lane_cards import _decisions_path
    board, boards = _decisions_path(DECISIONS_PATH, alarms.DECISIONS_PATH), []
    for path in (Path(board), alarms.board_for(board, "prompt-merge-MO-0")):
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


def reconcile_queued_decisions(lane, queue):
    all_by_key = {settings["key"]: repo for repo, settings in lane.CFG.items() if settings.get("key")}
    lane_by_key = {key: repo for key, repo in all_by_key.items() if repo in lane.LANE_REPOS}
    open_repos = lane.SNAPSHOT.get("repos")
    if not open_repos:
        return
    open_pulls = {(repo, pr["number"]) for repo, data in open_repos.items() for pr in data["prs"]}
    for subject, entry in queue.pending().items():
        if not isinstance(entry, dict):
            continue
        candidate = lane.card_candidate({"id": subject, "title": entry.get("title")}, lane_by_key, all_by_key, {}, open_pulls)
        if candidate:
            kind, repo, number = candidate
            settled = lane.pull_settled(repo, number) if kind == "pull" else lane.ticket_closed(repo, number)
            if settled:
                lane.withdraw_decision(subject)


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


def manual_merge_ask(repo, number, head, label=None):
    key = CFG[repo]["key"]
    detail = f"Held by `{label}`: review and merge it or send it back." if label else "This repository merges by hand: merge it or send it back."
    item = {"id": f"manual-merge-{key}-{number}", "group": "Coordinator", "kind": "action",
            "title": f"{key}-{number} passed its gate in {repo}. {detail}",
            "why": f"Nothing merged. Merge with `gh pr merge {number} -R {repo} --squash --match-head-commit {head}`."}
    if not DRY:
        ascend = merge_mode(repo, {**CFG[repo], "merge": None}) == "ascend"
        publish_decision(item, legacy=ascend)
    return f"#{number}: gate PASS, {'held by ' + label if label else 'manual merge'}, waiting for a decision"


def close_failed_item(repo, number, head, issue, failed):
    key = CFG[repo]["key"]
    why = "The lane tried the close once and does not retry it every pass."
    if failed:
        why += f" The close checklist said: {'; '.join(failed)}"
    return {"id": f"lane-close-failed-{key}-{number}", "group": "Coordinator", "kind": "action",
            "title": (f"{key}-{number} is merged at head {head[:8]} but closing {key}-{issue} failed: "
                      "check why and close the ticket yourself."),
            "why": why}


def merged_without_gate_item(repo, number, head, issue, verdict):
    key = CFG[repo]["key"]
    return {"id": f"lane-merged-unreviewed-{key}-{number}", "group": "Coordinator", "kind": "action",
            "title": (f"{key}-{number} is merged at head {head[:8]} without a gate PASS the lane can tie to the merge, "
                      f"so its ticket stays open (ticket {key}-{issue}): check the merge and close the ticket yourself."),
            "why": ("The lane closes a ticket only after a merge whose head the recorded gate attempt passed. "
                    f"Here {UNREVIEWED_REASONS[verdict]}.")}


def merge_wait_item(repo, number, head, passes):
    key = CFG[repo]["key"]
    return {"id": f"merge-pass-stuck-{key}-{number}", "group": "Coordinator", "kind": "action",
            "title": f"{key}-{number} has a gate PASS on head {head[:8]} and is still unmerged after {passes} passes: check why and merge it.",
            "why": "The merge pass tried each pass and the merge was refused or failed."}


def watchdog():
    import datetime as dt  # noqa: F401  (unused before the move too)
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
            # route_update: factory-watchdog is a Coordinator item (owner board), not Shyam's (Coordinator 2026-12-07).
            if alarms.route_update(p, "factory-watchdog",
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
        if alarms.route_update(p, "factory-watchdog", "remove") != "wrote":
            print("WATCHDOG could not take the alarm off the board; the board file could not be written")

    # The alarm is not true any more, so the same cause can alarm again
    # the next time it is true. An acknowledgement that is still running
    # keeps the key quiet. The board is cleaned under the board lock,
    # even when the mute state cannot be locked or read, so a broken
    # mute storage does not leave a stale alarm on the board.
    if not alarms.forget_and_save("factory-watchdog", publish_healthy):
        print("WATCHDOG could not write the mute state; the alarm is not muted")


def zero_merge(snapshot):
    import datetime as dt  # noqa: F401  (unused before the move too)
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


def promotion_card(name):
    return {"id": f"promoted-{name}", "group": "Coordinator", "kind": "info",
            "title": f"{name} won and is now the default for new launches. {journal.HOLDBACK_PERCENT} percent of clusters stay on the old default for {journal.PROMOTION_DAYS} days.",
            "why": f"Undo with `{undo_command(name)}`. Launches already running finish on their stamped arm."}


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
