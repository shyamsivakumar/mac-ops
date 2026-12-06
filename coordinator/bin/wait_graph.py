"""Versioned graph of directed waits between (repository, issue number) pairs."""
import json
from pathlib import Path
import runpy
from subprocess import SubprocessError
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import claims as board
    import core_store
    import journal
elif __package__:
    from . import claims as board, core_store, journal
else:
    import claims as board
    import core_store
    import journal

READ_ERRORS = (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, SubprocessError)
build, cycles = core_store.build_wait_graph, core_store.wait_graph_cycles
blocked_edges, stack_edges, claim_edges = core_store.wait_blocked_edges, core_store.wait_stack_edges, core_store.wait_claim_edges

def cell_edges(ticket, waiting, held, acquired, rows):
    return core_store.wait_cell_edges(ticket, waiting, held, acquired, rows, journal.time.time(), journal.SIDE_EFFECT_WINDOW)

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
             for num in core_store.pr_ticket_refs(r["title"], r["body"], repo)},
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
    waiting = read("waiters", lambda: core_store.wait_waiting_issues(issues, excluded, ticket["HOLD_LABEL"]), {})
    claims = read("claim_scopes", lambda: list(claim_edges(ticket, waiting, held)), [])
    cells = read("cells", lambda: list(cell_edges(ticket, waiting, held, acquired, rows)), [])
    graph = build(claims, cells, blocked, ((a, b) for a, b in stacks if a in issues and b in issues))
    for group in cycles(graph):
        victim = core_store.wait_cycle_victim(group, claims, cells, held, acquired)
        if victim is None:
            continue
        claim_id = held[victim]["data"]["claim_id"]
        expected = {node: live_claims.get(node) for node in group}
        if read("release", lambda claim_id=claim_id, expected=expected: board.release(
                claim_id, reason="wait_cycle", expected=expected), [], victim[0]):
            journal.emit("wait_cycle_broken", "supervisor", repo=victim[0], ticket=victim[1],
                         claim_id=claim_id, cycle=group, graph_version=graph["version"])
            yield {"action": "wait_cycle_broken", "key": f"{victim[0]}#{victim[1]}"}
