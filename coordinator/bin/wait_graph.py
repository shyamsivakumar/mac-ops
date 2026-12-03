"""Versioned graph of directed waits between (repository, issue number) pairs."""
from collections import defaultdict
from graphlib import CycleError, TopologicalSorter
from itertools import chain
import json
from pathlib import Path
import re
import runpy
from subprocess import SubprocessError

import claims as board
import journal
from pr_refs import pr_ticket_refs, same_repo

READ_ERRORS = (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, SubprocessError)

def build(claims, cells, blocked_by, stacks):
    """Build a v1 graph from four iterables of (waiting ticket, blocker) edges."""
    return {"version": 1, "edges": set(chain(claims, cells, blocked_by, stacks))}

def cycles(graph):
    edges, reverse = defaultdict(set), defaultdict(set)
    for waiter, holder in sorted(graph["edges"]):
        edges[waiter].add(holder)
        reverse[holder].add(waiter)

    def reachable(start, links):
        seen, pending = set(), {start}
        while pending:
            node = pending.pop()
            seen.add(node)
            pending.update(links.get(node, set()) - seen)
        return seen
    while edges:
        try:
            TopologicalSorter(edges).prepare()
            return
        except CycleError as exc:
            start = exc.args[1][0]
        group = reachable(start, edges) & reachable(start, reverse)
        yield tuple(sorted(group))
        edges = {node: targets - group for node, targets in edges.items() if node not in group}

def blocked_edges(ticket, config, issues):
    keys = {(node[0], match[0]): node for node, issue in issues.items()
            if (match := ticket["TITLE_KEY"].match(issue["title"]))}
    for (repo, number), issue in issues.items():
        body, *_ = ticket["blocker_sections"](config, issue["body"] or "", (ticket["SECTION_NAME"],)) or [""]
        if not body or body.splitlines()[0].strip().lower().rstrip(".:") in ("none", "n/a", "nil", "-"):
            continue
        qualified, bare = ticket["REPO_REF"], ticket["BARE_REF"]
        local = qualified.sub(" ", body)
        targets = [(m[1].lower(), int(m[2])) for m in qualified.finditer(body)]
        targets.extend((repo, int(m[1])) for m in bare.finditer(local))
        if key := config["repos"][repo].get("key"):
            targets.extend(keys.get((repo, word)) for word in re.findall(rf"\b{re.escape(key)}-\d+\b", local))
        yield from (((repo, number), target) for target in targets if target in issues)

def stack_edges(repo, pulls, held, rows):
    refs, branches = {}, defaultdict(set)
    for pr in pulls:
        numbers = pr_ticket_refs(pr["title"], pr["body"], repo)
        if len(numbers) == 1 and same_repo((pr["head"]["repo"] or {}).get("full_name"), repo):
            node = repo, int(numbers[0])
            refs[pr["number"]] = node, pr["base"]["ref"]
            branches[pr["head"]["ref"]].add(node)
    for node, base in refs.values():
        if base != "main" and len(parents := branches[base]) == 1 and node not in parents:
            yield node, next(iter(parents))
    for row in rows:
        node = str(row.get("repo")).lower(), row.get("ticket")
        if (row["event"] == "stack_prepared" and node[0] == repo and node in held
                and all(child != node for child, _ in refs.values()) and held[node]["data"]["owner"].lower() == f"ticket:{repo}#{node[1]}:a{row.get('attempt')}"):
            parent, _ = refs.get(int(row["data"]["stackedOn"].split(":")[0]), (None, None))
            if parent and parent != node:
                yield node, parent

def claim_edges(ticket, waiting, held):
    for node, issue in waiting.items():
        paths = board.scope_paths(ticket["ticket_scope"](issue["body"] or ""))
        for key, claim in held.items():
            if node[0] == key[0] and any(board._overlap(a, b) for a in paths for b in claim["data"]["files"]):
                yield node, key

def cell_edges(ticket, waiting, held, acquired, rows):
    deferrals = {(str(r.get("repo")).lower(), r.get("ticket")): r for r in rows if r["event"] in ("start_deferred", "ticket_started")}
    for node in waiting.keys() & deferrals.keys():
        row = deferrals[node]
        updated = ticket["iso_time"](waiting[node]["updated_at"])
        if (row["event"] == "start_deferred" and updated and updated.timestamp() + 1 <= row["ts"]
                and journal.time.time() - row["ts"] <= journal.SIDE_EFFECT_WINDOW):
            for overlap in row["data"]["overlaps"]:
                key = node[0], overlap["ref"]
                if (overlap["path"].startswith("coupled cell ") and key in held
                        and acquired[held[key]["data"]["claim_id"]] <= row["ts"]):
                    yield node, key

def tick(q, pulls, rows):
    def read(source, load, fallback, repo=None):
        try:
            return load()
        except READ_ERRORS as exc:
            journal.emit("wait_source_unreadable", "supervisor", repo=repo, source=source, error=type(exc).__name__)
            return fallback

    def snapshot():
        with board._board() as history:
            return board.live(history), {r["data"]["claim_id"]: r["ts"] for r in history if r["data"]["action"] == "acquire"}

    config = read("config", lambda: dict(json.loads(Path(q.TICKETS_CONFIG).read_bytes())), {})
    if not config or config.get("waitGraph", "on") != "on":
        return
    if rows is None:
        journal.emit("wait_source_unreadable", "supervisor", source="journal")
    if not any(r["event"] == "claim" for r in rows or ()):
        return
    held_rows, acquired = read("claims", snapshot, ([], {}))
    live_claims = {(r["repo"], r["ticket"]): r for r in held_rows}
    held = {node: r for node, r in live_claims.items()
            if r["data"]["owner"].lower().startswith(f"ticket:{node[0]}#{node[1]}:a")}
    config["repos"] = read("repos", lambda: {repo.lower(): cfg for repo, cfg in config["repos"].items()}, {})
    repos = set()
    for repo in {repo for repo, _ in held} & config["repos"].keys():
        settings = config["repos"][repo]
        if not isinstance(settings, dict):
            journal.emit("wait_source_unreadable", "supervisor", repo=repo, source="repos")
        elif q.merge_mode(repo, {"ascend": settings.get("ascend")}) != "ascend":
            repos.add(repo)
    if not repos:
        return
    ticket = read("ticket", lambda: runpy.run_path(str(Path(__file__).with_name("ticket"))), {})
    if not ticket:
        return
    issues, stacks, in_review = {}, [], set()
    def open_items(repo):
        records = q.gh_json(f"repos/{repo}/issues?state=open&per_page=100", fresh=True)
        return (
            {(repo, r["number"]): r for r in records if r["state"] == "open" and "pull_request" not in r},
            {(repo, int(num)) for r in records if r["state"] == "open" and "pull_request" in r
             for num in pr_ticket_refs(r["title"], r["body"], repo)},
        )

    for repo in sorted(repos):
        open_issues, reviewed = read("issues", lambda repo=repo: open_items(repo), ({}, set()), repo)
        issues.update(open_issues)
        in_review.update(reviewed)
        prs = read("pulls", lambda repo=repo: pulls[repo] if repo in pulls else
                   q.gh_json(f"repos/{repo}/pulls?state=open&per_page=100", fresh=True), [], repo)
        stacks.extend(read("stacks", lambda repo=repo, prs=prs: list(stack_edges(repo, prs, held, rows)), [], repo))
    held = {node: claim for node, claim in held.items() if node in issues}
    blocked = read("blocked_by", lambda: list(blocked_edges(ticket, config, issues)), [])
    excluded = held.keys() | in_review | {node for node, _ in blocked}
    waiting = read("waiters", lambda: {node: issue for node, issue in issues.items() if node not in excluded
                   and "stage:todo" in {label["name"] for label in issue["labels"]}
                   and all(label["name"] != ticket["HOLD_LABEL"] for label in issue["labels"])}, {})
    claims = read("claim_scopes", lambda: list(claim_edges(ticket, waiting, held)), [])
    cells = read("cells", lambda: list(cell_edges(ticket, waiting, held, acquired, rows)), [])
    graph = build(claims, cells, blocked, ((a, b) for a, b in stacks if a in issues and b in issues))
    for group in cycles(graph):
        members = set(group)
        candidates = {target for source, target in chain(claims, cells) if source in members and target in members}
        if not candidates:
            continue
        victim = max(candidates, key=lambda node: (acquired[held[node]["data"]["claim_id"]], node))
        claim_id = held[victim]["data"]["claim_id"]
        expected = {node: live_claims.get(node) for node in members}
        if read("release", lambda claim_id=claim_id, expected=expected: board.release(
                claim_id, reason="wait_cycle", expected=expected), [], victim[0]):
            journal.emit("wait_cycle_broken", "supervisor", repo=victim[0], ticket=victim[1],
                         claim_id=claim_id, cycle=group, graph_version=graph["version"])
            yield {"action": "wait_cycle_broken", "key": f"{victim[0]}#{victim[1]}"}
