"""Proof tests and real-journal replay for coordinator/v2/claims.py (Refs #2111)."""
from __future__ import annotations

import ast
import collections
import datetime
import json
import os
from pathlib import Path
import pwd
import re
import unittest

from coordinator.v2 import claims

ROOT = Path(__file__).resolve().parents[1]
CLAIMS_PATH = ROOT / "coordinator" / "v2" / "claims.py"
JOURNAL_DIR_REL = Path(".local") / "state" / "coordinator" / "journal"
REPO = "shyamsivakumar/mac-ops"
REPO_B = "shyamsivakumar/alpha-agent"
REFUSAL_RE = re.compile(r"^claims:\s+(.+?)\s+held by\s+(.+?)\s+\(([^#]+)#(\d+)\)$")
OWNER_PR_RE = re.compile(r"^(?:check|fix|continue|prereview-fix|review|prereview|vote):([^#:\s]+)#(\d+)(?::|\s|$)")
RELEVANT_EVENTS = frozenset((
    "claim", "claim_released", "claim_lease_learned",
    "merged", "merged_outside_lane", "partial_merged",
    "thread_ended", "attempt_ended",
))
TERMINAL_STATUSES = frozenset(("completed", "interrupted", "failed", "cancelled", "rolled_back", "archived"))
MERGED_EVENTS = frozenset(("merged", "merged_outside_lane", "partial_merged"))


def resolve_journal_dir() -> Path:
    override = os.environ.get("V2_CLAIMS_JOURNAL_DIR")
    if override:
        return Path(override)
    for home in (Path.home(), Path(pwd.getpwuid(os.getuid()).pw_dir)):
        candidate = home / JOURNAL_DIR_REL
        if (candidate / "events-2026-12.jsonl").is_file():
            return candidate
    return Path.home() / JOURNAL_DIR_REL


def _load_jsonl(path: Path) -> list[dict]:
    rows: list[dict] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if s:
                rows.append(json.loads(s))
    return rows


def _independent_path_overlap(a: str, b: str) -> bool:
    """Standalone path/function overlap checker independent of coordinator/v2/claims.py."""
    pa, _, fa_s = a.partition("::")
    pb, _, fb_s = b.partition("::")
    fa = {x.strip() for x in fa_s.split(",") if x.strip()}
    fb = {x.strip() for x in fb_s.split(",") if x.strip()}
    path_hit = (
        pa == "." or pb == "." or pa == pb
        or pa.startswith(pb.rstrip("/") + "/")
        or pb.startswith(pa.rstrip("/") + "/")
    )
    return path_hit and (not fa or not fb or bool(fa & fb))


def replay_mutual_wait_pairs(journal_dir: Path, *, days_back: int = 7) -> dict:
    end_ts = datetime.datetime(2026, 12, 6, tzinfo=datetime.timezone.utc).timestamp()
    cutoff = end_ts - days_back * 86400
    pair_waits: dict[tuple[str, int, int], list[tuple[float, str]]] = collections.defaultdict(list)
    own_paths: dict[tuple[str, int], set[str]] = collections.defaultdict(set)
    rel_events: list[dict] = []

    for name in ("events-2026-11.jsonl", "events-2026-12.jsonl"):
        path = journal_dir / name
        if not path.is_file():
            continue
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                if not any(tok in line for tok in (
                    '"start_deferred"', '"claim"', '"claim_released"', '"claim_lease_learned"',
                    '"merged"', '"partial_merged"', '"merged_outside_lane"',
                    '"thread_ended"', '"attempt_ended"', '"ticket_started"',
                )):
                    continue
                row = json.loads(line)
                ts = row.get("ts")
                if not isinstance(ts, (int, float)) or ts >= end_ts:
                    continue
                ev = row.get("event")
                data = row.get("data") or {}
                if ev in RELEVANT_EVENTS:
                    rel_events.append(row)
                repo = (row.get("repo") or "").lower()
                ticket = row.get("ticket")
                if ev == "claim" and isinstance(data.get("files"), list) and repo and isinstance(ticket, int):
                    own_paths[(repo, ticket)].update(p for p in data["files"] if isinstance(p, str) and p)
                elif ev == "ticket_started" and isinstance(data.get("scope"), list) and repo and isinstance(ticket, int):
                    own_paths[(repo, ticket)].update(p for p in data["scope"] if isinstance(p, str) and p)
                if cutoff <= ts < end_ts and ev == "start_deferred":
                    for ov in data.get("overlaps") or ():
                        ref, ov_path = ov.get("ref"), ov.get("path")
                        if isinstance(ticket, int) and isinstance(ref, int) and isinstance(ov_path, str) and ov_path:
                            pair_waits[(repo, ticket, ref)].append((float(ts), ov_path))
                            own_paths[(repo, ticket)].add(ov_path)
                            own_paths[(repo, ref)].add(ov_path)

    rel_events.sort(key=lambda r: float(r["ts"]))
    pairs = []
    for (repo, a, b), tab in sorted(pair_waits.items()):
        if a < b and (repo, b, a) in pair_waits:
            tba = pair_waits[(repo, b, a)]
            all_ts = [t for t, _ in tab] + [t for t, _ in tba]
            span_h = (max(all_ts) - min(all_ts)) / 3600.0
            first_a, first_b = min(t for t, _ in tab), min(t for t, _ in tba)
            decision_ts = min(first_a, first_b)
            # Preserve each ticket's own recorded paths (filtered to paths valid for fresh requests)
            pa = tuple(sorted(p for p in own_paths[(repo, a)] if p != "." and not p.startswith("/")))
            pb = tuple(sorted(p for p in own_paths[(repo, b)] if p != "." and not p.startswith("/")))
            pairs.append({
                "repo": repo, "a": a, "b": b, "span_h": span_h,
                "first_a": first_a, "first_b": first_b, "decision_ts": decision_ts,
                "paths_a": pa, "paths_b": pb,
            })

    mutual_waits = 0
    winner_started_at_first_eligible = 0
    disjoint_both_started = 0
    loser_deferred_on_winner = 0
    for p in pairs:
        req_a = claims.Request(p["repo"], p["a"], p["paths_a"], f"ticket:{p['repo']}#{p['a']}:a1", p["first_a"])
        req_b = claims.Request(p["repo"], p["b"], p["paths_b"], f"ticket:{p['repo']}#{p['b']}:a1", p["first_b"])
        # Find the winner's first eligible decision timestamp at or after decision_ts
        decision_ts = p["decision_ts"]
        prefix = [r for r in rel_events if float(r["ts"]) <= decision_ts]
        st = claims.reduce(prefix, now=decision_ts)
        wait_edges_t0: set[tuple[int, int]] = set()
        # Check t0 itself first (must never produce a mutual wait at t0)
        for batch in ((req_a, req_b), (req_b, req_a)):
            res0 = claims.admit(st, batch)
            for d in res0.deferred:
                for blk in d.blockers:
                    wait_edges_t0.add((d.request.ticket, blk.ticket))
        if (p["a"], p["b"]) in wait_edges_t0 and (p["b"], p["a"]) in wait_edges_t0:
            mutual_waits += 1
        # If a pre-existing live claim blocked winner `a` at t0, advance to the exact time those live claims clear
        live_blockers = claims.conflicts(st, req_a)
        if live_blockers:
            blocker_ids = {c.claim_id for c in live_blockers}
            next_ts = max(c.expires_at for c in live_blockers)
            for r in rel_events:
                rts = float(r["ts"])
                if rts <= decision_ts:
                    continue
                cand_st = claims.reduce([x for x in rel_events if float(x["ts"]) <= rts], now=rts)
                if not any(c.claim_id in blocker_ids for c in claims.conflicts(cand_st, req_a)) and not claims.conflicts(cand_st, req_a):
                    next_ts = rts
                    st = cand_st
                    break
            else:
                st = claims.expire(st, next_ts)

        wait_edges_elig: set[tuple[int, int]] = set()
        both_ok = True
        both_disjoint = True
        for batch in ((req_a, req_b), (req_b, req_a)):
            res = claims.admit(st, batch)
            for d in res.deferred:
                for blk in d.blockers:
                    wait_edges_elig.add((d.request.ticket, blk.ticket))
            admitted_tickets = [r.ticket for r in res.admitted]
            if p["a"] not in admitted_tickets:
                both_ok = False
            if admitted_tickets == [p["a"], p["b"]] and not res.deferred:
                continue
            both_disjoint = False
            if admitted_tickets != [p["a"]] or len(res.deferred) != 1:
                both_ok = False
            else:
                d0 = res.deferred[0]
                if d0.request.ticket != p["b"] or not any(blk.ticket == p["a"] for blk in d0.blockers):
                    both_ok = False
        if (p["a"], p["b"]) in wait_edges_elig and (p["b"], p["a"]) in wait_edges_elig:
            mutual_waits += 1
        if both_ok:
            winner_started_at_first_eligible += 1
            if both_disjoint:
                disjoint_both_started += 1
            else:
                loser_deferred_on_winner += 1

    worst = max(pairs, key=lambda x: x["span_h"]) if pairs else None
    return {
        "total_pairs": len(pairs),
        "worst": worst,
        "v2_mutual_waits": mutual_waits,
        "winner_started_at_once": winner_started_at_first_eligible,
        "loser_deferred_on_winner": loser_deferred_on_winner,
        "disjoint_both_started": disjoint_both_started,
    }


def _extract_owner_pr(owner: str, repo: str) -> int | None:
    m = OWNER_PR_RE.match(owner) if isinstance(owner, str) else None
    return int(m[2]) if m and m[1].lower() == repo else None


def replay_day_2026_12_05(journal_dir: Path) -> dict:
    rows = _load_jsonl(journal_dir / "events-2026-12.jsonl")
    day_start = datetime.datetime(2026, 12, 5, tzinfo=datetime.timezone.utc).timestamp()
    day_end = datetime.datetime(2026, 12, 6, tzinfo=datetime.timezone.utc).timestamp()

    upto_end = [r for r in rows if isinstance(r.get("ts"), (int, float)) and r["ts"] < day_end]
    full_state = claims.reduce(upto_end, now=day_end)

    relevant_prefix: list[dict] = []
    # Independent prior non-empty file scopes by (repo, ticket_or_pr) reconstructed strictly BEFORE refusals
    prior_scopes: dict[tuple[str, int], list[str]] = {}
    refusals_total = 0
    refusals_unparsed = 0
    refusals_missing_scope = 0
    refusals_reproduced = 0
    refusal_misses = []
    acquires_total = 0
    v2_acquire_conflicts = []
    pr_merged_releases = 0
    pr_merged_matched = 0
    last_limits = None

    # Independent run interval reconstruction [start, actual_end) — never drops a run on lease expiry
    active_runs: dict[str, dict] = {}
    finished_runs: list[dict] = []

    for seq, row in enumerate(rows):
        ts = row.get("ts")
        if not isinstance(ts, (int, float)) or ts >= day_end:
            continue
        ev = row.get("event")
        data = row.get("data") or {}
        in_day = ts >= day_start

        if in_day and ev == "refused":
            reason = data.get("reason", "")
            if isinstance(reason, str) and ("claims:" in reason or "held by" in reason):
                refusals_total += 1
                m = REFUSAL_RE.match(reason)
                if m is None:
                    refusals_unparsed += 1
                    continue
                held_path, held_owner, held_repo, held_num_s = m.groups()
                held_num = int(held_num_s)
                req_repo = (row.get("repo") or held_repo).lower()
                req_num = row.get("ticket") if type(row.get("ticket")) is int else row.get("pr")
                req_files = prior_scopes.get((req_repo, req_num)) if isinstance(req_num, int) else None
                if not req_files:
                    refusals_missing_scope += 1
                    continue
                st = claims.reduce(relevant_prefix, now=ts)
                hits = claims.conflicts(st, {"repo": req_repo, "ticket": req_num, "files": req_files})
                if any(
                    c.ticket == held_num and c.owner == held_owner
                    and any(_independent_path_overlap(f, held_path) for f in c.files)
                    for c in hits
                ):
                    refusals_reproduced += 1
                else:
                    refusal_misses.append((seq, req_repo, req_num, held_path, held_num, held_owner, hits))

        if ev == "claim":
            action = data.get("action")
            repo_l = (row.get("repo") or "").lower()
            ticket = row.get("ticket")
            cid = data.get("claim_id")
            files = data.get("files")
            if isinstance(files, list) and files and repo_l:
                if type(ticket) is int:
                    prior_scopes[(repo_l, ticket)] = list(files)
                if type(data.get("pr")) is int:
                    prior_scopes[(repo_l, data["pr"])] = list(files)
            if in_day and action == "acquire":
                acquires_total += 1
                st = claims.reduce(relevant_prefix, now=ts)
                hits = claims.conflicts(st, {"repo": row["repo"], "ticket": row["ticket"], "files": data["files"]})
                if hits:
                    v2_acquire_conflicts.append((seq, row["repo"], row["ticket"], [c.ticket for c in hits]))
            elif in_day and action == "release" and data.get("reason") == "pr_merged":
                pr_merged_releases += 1
                st = claims.reduce(relevant_prefix, now=ts)
                if any(c.claim_id == cid and c.stale_reason == "pr_merged" for c in st.expired):
                    pr_merged_matched += 1

            # Update independent run intervals
            if action == "acquire" and isinstance(cid, str):
                for ocid, rec in list(active_runs.items()):
                    if rec["repo"] == repo_l and rec["ticket"] == ticket:
                        rec["end"] = ts
                        finished_runs.append(active_runs.pop(ocid))
                active_runs[cid] = {
                    "cid": cid, "repo": repo_l, "ticket": ticket,
                    "pr": data.get("pr") if type(data.get("pr")) is int else _extract_owner_pr(data["owner"], repo_l),
                    "owner": data["owner"], "thread": data.get("thread"),
                    "files": list(files or ()), "start": float(ts), "end": None,
                }
            elif action == "handover" and isinstance(cid, str) and cid in active_runs:
                if data.get("thread"):
                    active_runs[cid]["thread"] = data["thread"]
            elif (action == "release" or (action == "stuck" and "hint" in data)) and isinstance(cid, str) and cid in active_runs:
                rec = active_runs.pop(cid)
                rec["end"] = float(ts)
                finished_runs.append(rec)
        elif ev == "ticket_started" and isinstance(data.get("scope"), list) and data["scope"]:
            repo_l = (row.get("repo") or "").lower()
            if repo_l and type(row.get("ticket")) is int:
                prior_scopes[(repo_l, row["ticket"])] = list(data["scope"])
        elif ev in MERGED_EVENTS and isinstance(row.get("repo"), str):
            repo_m = row["repo"].lower()
            pr_m = row.get("pr") if type(row.get("pr")) is int else None
            t_m = row.get("ticket") if ev != "partial_merged" and type(row.get("ticket")) is int else None
            for cid, rec in list(active_runs.items()):
                if rec["repo"] == repo_m and (rec["ticket"] == t_m or (pr_m is not None and (rec["ticket"] == pr_m or rec["pr"] == pr_m))):
                    rec["end"] = float(ts)
                    finished_runs.append(active_runs.pop(cid))
        elif ev in ("thread_ended", "attempt_ended") and isinstance(row.get("thread"), str):
            st_val = data.get("status") if data.get("status") is not None else data.get("outcome")
            if isinstance(st_val, str) and st_val in TERMINAL_STATUSES:
                for cid, rec in list(active_runs.items()):
                    if rec["thread"] == row["thread"] and not rec["owner"].lower().startswith("ticket:"):
                        rec["end"] = float(ts)
                        finished_runs.append(active_runs.pop(cid))

        if in_day and ev == "claim_lease_learned":
            last_limits = data.get("limits")

        if ev in RELEVANT_EVENTS:
            relevant_prefix.append(row)

    for rec in active_runs.values():
        rec["end"] = day_end
        finished_runs.append(rec)

    dec5_runs = [r for r in finished_runs if r["start"] < day_end and r["end"] > day_start]
    unmatched_runs = sum(1 for r in dec5_runs if r["end"] is None)
    independent_overlaps = []
    for i in range(len(dec5_runs)):
        for j in range(i + 1, len(dec5_runs)):
            a, b = dec5_runs[i], dec5_runs[j]
            if a["repo"] == b["repo"] and a["ticket"] != b["ticket"] and a["start"] < b["end"] and b["start"] < a["end"]:
                shared = [(fa, fb) for fa in a["files"] for fb in b["files"] if _independent_path_overlap(fa, fb)]
                if shared:
                    independent_overlaps.append((a["repo"], a["ticket"], b["ticket"], shared[:2]))

    return {
        "rows_upto_day_end": len(upto_end),
        "unknown_shapes": len(full_state.unknown),
        "refusals_total": refusals_total,
        "refusals_unparsed": refusals_unparsed,
        "refusals_missing_scope": refusals_missing_scope,
        "refusals_reproduced": refusals_reproduced,
        "refusal_misses": refusal_misses,
        "acquires_total": acquires_total,
        "v2_acquire_conflicts": v2_acquire_conflicts,
        "dec5_runs_total": len(dec5_runs),
        "unmatched_runs": unmatched_runs,
        "independent_overlaps": independent_overlaps,
        "pr_merged_releases": pr_merged_releases,
        "pr_merged_matched": pr_merged_matched,
        "limits_match": dict(full_state.limits) == last_limits,
    }


def _acquire(
    cid: str, repo: str, ticket: int, files: list[str], owner: str,
    expires_at: float, *, ts: float = 100.0, thread: str | None = None, pr: int | None = None,
) -> dict:
    data: dict = {"action": "acquire", "claim_id": cid, "files": files, "owner": owner, "expires_at": expires_at}
    if thread is not None:
        data["thread"] = thread
    if pr is not None:
        data["pr"] = pr
    return {"ts": ts, "event": "claim", "repo": repo, "ticket": ticket, "data": data}


class V2ClaimsConstraintsTests(unittest.TestCase):
    def test_pure_stdlib_no_io_and_size_bounds(self) -> None:
        source = CLAIMS_PATH.read_text(encoding="utf-8")
        lines = source.splitlines()
        self.assertLessEqual(len(lines), 400, f"claims.py has {len(lines)} lines")
        tree = ast.parse(source)
        allowed = {"__future__", "collections.abc", "math", "posixpath", "re", "types", "typing"}
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                self.assertNotEqual(node.func.id, "open", "claims.py must not perform file I/O")
        self.assertLessEqual(imported, allowed, f"disallowed imports: {imported - allowed}")


class V2ClaimsPolicyTests(unittest.TestCase):
    def test_path_matching_globs_root_scope_and_narrowing(self) -> None:
        self.assertEqual(claims.scope_paths(["src/*.py", "src/a.py", "src/b.py::f1,f2", "src/b.py"]), ("src", "src/a.py", "src/b.py::f1,f2"))
        self.assertEqual(claims.scope_paths(["*.py"]), (".",))
        self.assertTrue(claims.overlap("src/a.py", "src"))
        self.assertTrue(claims.overlap("src/a.py", "."))
        self.assertFalse(claims.overlap("src/a.py::f1", "src/a.py::f2"))
        self.assertTrue(claims.overlap("src/a.py::f1", "src/a.py::f1,f2"))
        self.assertTrue(claims.overlap("src/a.py::f1", "src/a.py"))

        state = claims.reduce([
            _acquire("c1", REPO, 10, ["src/a.py::f1", "src/a.py"], "ticket:shyamsivakumar/mac-ops#10:a1", 500.0),
        ], now=100.0)
        self.assertEqual(claims.conflicts(state, {"repo": REPO, "ticket": 11, "files": ["src/a.py::f2"]}), ())
        self.assertEqual(len(claims.conflicts(state, {"repo": REPO, "ticket": 11, "files": ["src/a.py::f1"]})), 1)
        self.assertEqual(len(claims.conflicts(state, {"repo": REPO, "ticket": 11, "files": ["src/a.py"]})), 1)
        self.assertEqual(claims.conflicts(state, {"repo": REPO, "ticket": 10, "files": ["src/a.py::f1"]}), ())
        self.assertEqual(claims.conflicts(state, {"repo": REPO_B, "ticket": 11, "files": ["src/a.py::f1"]}), ())

        # Legacy writer persists "*.py" as "."; reducer must preserve it and block any file in that repo
        st_root = claims.reduce([
            _acquire("c_root", REPO, 12, ["."], "ticket:shyamsivakumar/mac-ops#12:a1", 500.0),
        ], now=100.0)
        self.assertEqual(st_root.unknown, ())
        self.assertEqual([c.files for c in st_root.live], [(".",)])
        self.assertEqual([c.claim_id for c in claims.conflicts(st_root, {"repo": REPO, "ticket": 13, "files": ["any/file.py"]})], ["c_root"])

        # Fresh "*.py" request inside admit must not double-normalize or raise ValueError
        empty = claims.reduce(())
        res_glob = claims.admit(empty, [
            {"repo": REPO, "ticket": 14, "files": ["*.py"], "requested_at": 10.0},
            {"repo": REPO, "ticket": 15, "files": ["a.py"], "requested_at": 1.0},
        ])
        self.assertEqual([r.ticket for r in res_glob.admitted], [14])
        self.assertEqual([d.request.ticket for d in res_glob.deferred], [15])

    def test_mid_wait_state_changes_expiry_orphan_handover_and_lease_learning(self) -> None:
        # No learned limits falls back to legacy SIDE_EFFECT_WINDOW + COORDQ_TIMEOUT = 720s
        empty = claims.reduce(())
        self.assertEqual(claims.lease_seconds(empty, "standard"), 720.0)

        events = [
            {"ts": 90.0, "event": "claim_lease_learned", "data": {"limits": {"standard": 420.0, "": 300.0}}},
            _acquire("c1", REPO, 10, ["a.py"], "fix:shyamsivakumar/mac-ops#50:deadbeef", 200.0, ts=100.0, thread="T1", pr=50),
            _acquire("c2", REPO, 20, ["b.py"], "ticket:shyamsivakumar/mac-ops#20:a1", 250.0, ts=105.0, thread="T2"),
            _acquire("c3", REPO, 30, ["c.py"], "ticket:shyamsivakumar/mac-ops#30:a1", 250.0, ts=106.0),
            # Valid handover extends c1 and moves it to thread T1b
            {"ts": 120.0, "event": "claim", "repo": REPO, "ticket": 10, "data": {
                "action": "handover", "claim_id": "c1", "files": ["a.py"], "owner": "fix:shyamsivakumar/mac-ops#50:deadbeef",
                "expires_at": 600.0, "thread": "T1b", "pr": 50}},
            # Orphan handover without acquire must be reported and must NOT create a live holder
            {"ts": 121.0, "event": "claim", "repo": REPO, "ticket": 77, "data": {
                "action": "handover", "claim_id": "c_orphan", "files": ["z.py"], "owner": "ticket:shyamsivakumar/mac-ops#77:a1",
                "expires_at": 600.0}},
            # Old thread T1 ending must NOT expire c1 after handover to T1b
            {"ts": 125.0, "event": "thread_ended", "thread": "T1", "data": {"status": "completed"}},
            # Ticket claim c2 must NOT expire on thread_ended
            {"ts": 126.0, "event": "thread_ended", "thread": "T2", "data": {"status": "completed"}},
            # Stuck without hint keeps c3 held
            {"ts": 127.0, "event": "claim", "repo": REPO, "ticket": 30, "data": {
                "action": "stuck", "claim_id": "c3", "files": ["c.py"], "owner": "ticket:shyamsivakumar/mac-ops#30:a1",
                "expires_at": 250.0, "reason": "waiting"}},
        ]
        st1 = claims.reduce(events, now=150.0)
        self.assertEqual({c.claim_id for c in st1.live}, {"c1", "c2", "c3"})
        self.assertEqual([u["reason"] for u in st1.unknown], ["orphan_handover"])
        self.assertEqual(claims.lease_seconds(st1, "standard"), 420.0)
        self.assertEqual(claims.lease_seconds(st1, "unknown_kind"), 300.0)

        events2 = events + [
            {"ts": 160.0, "event": "attempt_ended", "thread": "T1b", "data": {"outcome": "completed"}},
            {"ts": 165.0, "event": "claim", "repo": REPO, "ticket": 30, "data": {
                "action": "stuck", "claim_id": "c3", "files": ["c.py"], "owner": "ticket:shyamsivakumar/mac-ops#30:a1",
                "expires_at": 250.0, "reason": "blocked", "hint": "needs-shyam"}},
        ]
        st2 = claims.reduce(events2, now=170.0)
        self.assertEqual({c.claim_id for c in st2.live}, {"c2"})
        self.assertEqual([(c.claim_id, c.stale_reason) for c in st2.expired], [("c1", "thread_completed")])

        st3 = claims.expire(st2, 300.0)
        self.assertEqual(st3.live, ())
        self.assertEqual({(c.claim_id, c.stale_reason) for c in st3.expired}, {("c1", "thread_completed"), ("c2", "lease_expired")})
        rel = claims.release_events(st3)
        self.assertEqual(len(rel), 2)
        st4 = claims.reduce(events2 + list(rel), now=300.0)
        self.assertEqual(st4.live, ())
        self.assertEqual(st4.expired, ())
        self.assertEqual(claims.conflicts(st4, {"repo": REPO, "ticket": 99, "files": ["a.py", "b.py", "c.py"]}), ())

        # pr_merged expiry via merged event
        st_m = claims.reduce([
            _acquire("cm", REPO, 40, ["d.py"], "ticket:shyamsivakumar/mac-ops#40:a1", 900.0, ts=100.0),
            {"ts": 150.0, "event": "merged", "repo": REPO, "ticket": 40, "pr": 400, "data": {}},
        ], now=200.0)
        self.assertEqual(st_m.live, ())
        self.assertEqual([(c.claim_id, c.stale_reason) for c in st_m.expired], [("cm", "pr_merged")])

    def test_deadlock_freedom_tie_break_partial_reservations_and_running_agents(self) -> None:
        empty = claims.reduce(())
        # Lower ticket wins even when higher ticket arrived earlier
        r339 = claims.Request(REPO_B, 339, ("bot1/thala_v2_executor.js",), "a1", requested_at=200.0)
        r346 = claims.Request(REPO_B, 346, ("bot1/thala_v2_executor.js",), "a1", requested_at=100.0)
        self.assertTrue(claims.precedes(r339, r346))
        for batch in ((r339, r346), (r346, r339)):
            res = claims.admit(empty, batch)
            self.assertEqual([r.ticket for r in res.admitted], [339])
            self.assertEqual([(d.request.ticket, [b.ticket for b in d.blockers]) for d in res.deferred], [(346, [339])])

        # Equal ticket: older request wins; equal ticket + equal time: owner tie-break matches precedes in both orders
        old_req = claims.Request(REPO_B, 339, ("bot1/thala_v2_executor.js",), "a1", requested_at=100.0)
        new_req = claims.Request(REPO_B, 339, ("bot1/thala_v2_executor.js",), "a2", requested_at=150.0)
        for batch in ((old_req, new_req), (new_req, old_req)):
            res = claims.admit(empty, batch)
            self.assertEqual([r.owner for r in res.admitted], ["a1"])
            self.assertEqual([d.request.owner for d in res.deferred], ["a2"])

        eq_a = claims.Request(REPO_B, 339, ("bot1/thala_v2_executor.js",), "a1", requested_at=100.0)
        eq_b = claims.Request(REPO_B, 339, ("bot1/thala_v2_executor.js",), "a2", requested_at=100.0)
        self.assertTrue(claims.precedes(eq_a, eq_b))
        for batch in ((eq_a, eq_b), (eq_b, eq_a)):
            res = claims.admit(empty, batch)
            self.assertEqual([r.owner for r in res.admitted], ["a1"])
            self.assertEqual([d.request.owner for d in res.deferred], ["a2"])

        # Partial pending reservation deadlock: ticket 1 holds a (thread=None), ticket 2 holds b (thread=None), both want a,b
        partial_st = claims.reduce([
            _acquire("p1", REPO, 1, ["a.py"], "ticket:shyamsivakumar/mac-ops#1:a1", 500.0),
            _acquire("p2", REPO, 2, ["b.py"], "ticket:shyamsivakumar/mac-ops#2:a1", 500.0),
        ], now=100.0)
        req1 = claims.Request(REPO, 1, ("a.py", "b.py"), "ticket:1:a1", requested_at=10.0)
        req2 = claims.Request(REPO, 2, ("a.py", "b.py"), "ticket:2:a1", requested_at=5.0)
        for batch in ((req1, req2), (req2, req1)):
            res = claims.admit(partial_st, batch)
            self.assertEqual([r.ticket for r in res.admitted], [1])
            self.assertEqual([c.claim_id for c in res.yielded], ["p2"])
            self.assertEqual([(d.request.ticket, [b.ticket for b in d.blockers]) for d in res.deferred], [(2, [1])])

        # Running agent claim (thread set) must NEVER be yielded
        running_st = claims.reduce([
            _acquire("p1", REPO, 1, ["a.py"], "ticket:shyamsivakumar/mac-ops#1:a1", 500.0),
            _acquire("p2", REPO, 2, ["b.py"], "ticket:shyamsivakumar/mac-ops#2:a1", 500.0, thread="T-running"),
        ], now=100.0)
        res_run = claims.admit(running_st, [req1, req2])
        self.assertEqual(res_run.yielded, ())
        self.assertEqual(res_run.admitted, ())

    def test_unknown_event_shapes_unhashable_overflow_and_partial_failure(self) -> None:
        stream = [
            "not-a-mapping",
            None,
            {"event": 123},
            {"event": "claim", "data": "bad"},
            {"event": "claim_mystery_kind", "repo": REPO, "ticket": 1, "data": {}},
            {"event": "claim", "repo": REPO, "ticket": True, "data": {"action": "acquire", "claim_id": "x", "owner": "o", "files": ["a.py"], "expires_at": 100}},
            {"event": "claim", "repo": REPO, "ticket": 1, "data": {"action": ["acquire"], "claim_id": "x", "owner": "o", "files": ["a.py"], "expires_at": 100}},
            {"event": "claim", "repo": REPO, "ticket": 1, "data": {"action": "acquire", "claim_id": "x", "owner": "o", "files": ["a.py"], "expires_at": 10**400}},
            {"event": "claim", "repo": REPO, "ticket": 1, "data": {"action": "acquire", "claim_id": "x", "owner": "o", "files": ["../escape.py"], "expires_at": 100}},
            {"event": "claim", "repo": REPO, "ticket": 1, "data": {"action": "acquire", "claim_id": "x", "owner": "o", "files": [".::fn"], "expires_at": 100}},
            {"event": "claim_released", "data": {"claim_id": ""}},
            {"event": "claim_lease_learned", "data": {"limits": {"standard": -5}}},
            {"event": "thread_ended", "thread": "T1", "data": {"status": ["completed"]}},
            {"event": "thread_ended", "data": {"status": "completed"}},
            {"event": "partial_merged", "repo": REPO, "data": {}},
            {"event": "merged", "repo": "", "pr": 1, "data": {}},
            # Partial failure: dead expired claim + one valid live claim in the same stream
            _acquire("c_dead", REPO, 5, ["dead.py"], "ticket:shyamsivakumar/mac-ops#5:a1", 50.0, ts=10.0),
            _acquire("c_ok", REPO, 6, ["live.py"], "ticket:shyamsivakumar/mac-ops#6:a1", 500.0, ts=20.0),
        ]
        st = claims.reduce(iter(stream), now=100.0)
        self.assertEqual(len(st.unknown), 16)
        self.assertEqual(
            [u["reason"] for u in st.unknown],
            ["not_a_mapping", "not_a_mapping", "missing_event", "bad_data", "unknown_claim_event",
             "bad_claim_row", "bad_claim_row", "bad_claim_row", "bad_claim_row", "bad_claim_row",
             "bad_claim_released", "bad_claim_lease_learned",
             "bad_terminal_status", "bad_thread_ended", "bad_merged_row", "bad_merged_row"],
        )
        self.assertEqual([c.claim_id for c in st.live], ["c_ok"])
        self.assertEqual([(c.claim_id, c.stale_reason) for c in st.expired], [("c_dead", "lease_expired")])

        # Bad caller inputs fail closed with ValueError
        for bad_req in (
            "bad",
            {"repo": "", "ticket": 1, "files": ["a.py"]},
            {"repo": REPO, "ticket": True, "files": ["a.py"]},
            {"repo": REPO, "ticket": 0, "files": ["a.py"]},
            {"repo": REPO, "ticket": 1, "files": "a.py"},
            {"repo": REPO, "ticket": 1, "files": ["/etc/passwd"]},
            {"repo": REPO, "ticket": 1, "files": ["../x.py"]},
            {"repo": REPO, "ticket": 1, "files": ["."]},
            {"repo": REPO, "ticket": 1, "files": [".::fn"]},
            {"repo": REPO, "ticket": 1, "files": ["a.py"], "requested_at": float("nan")},
            {"repo": REPO, "ticket": 1, "files": ["a.py"], "requested_at": 10**400},
        ):
            with self.assertRaises(ValueError):
                claims.conflicts(st, bad_req)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            claims.conflicts("not-a-state", {"repo": REPO, "ticket": 1, "files": ["a.py"]})  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            claims.expire(st, float("inf"))
        with self.assertRaises(ValueError):
            claims.expire(st, 10**400)

    def test_multi_value_interleaved_repos_claims_and_requests(self) -> None:
        stream = [
            _acquire("c1", REPO, 10, ["a.py", "b.py"], "o1", 500.0, ts=10.0),
            _acquire("c2", REPO, 11, ["c.py"], "o2", 500.0, ts=11.0),
            _acquire("c3", REPO_B, 10, ["a.py"], "o3", 500.0, ts=12.0),
        ]
        st = claims.reduce(iter(stream), now=100.0)
        hits = claims.conflicts(st, {"repo": REPO, "ticket": 99, "files": ["b.py", "c.py"]})
        self.assertEqual([c.claim_id for c in hits], ["c1", "c2"])
        reqs = [
            {"repo": REPO, "ticket": 30, "files": ["d.py", "e.py"], "requested_at": 1.0},
            {"repo": REPO, "ticket": 25, "files": ["e.py"], "requested_at": 5.0},
            {"repo": REPO, "ticket": 40, "files": ["a.py"], "requested_at": 1.0},
            {"repo": REPO_B, "ticket": 20, "files": ["b.py"], "requested_at": 2.0},
        ]
        res = claims.admit(st, iter(reqs))
        self.assertEqual([(r.repo, r.ticket) for r in res.admitted], [(REPO_B, 20), (REPO, 25)])
        self.assertEqual([(d.request.repo, d.request.ticket, [b.ticket for b in d.blockers]) for d in res.deferred], [
            (REPO, 30, [25]),
            (REPO, 40, [10]),
        ])


class V2ClaimsReplayTests(unittest.TestCase):
    def test_replay_36_mutual_wait_pairs_zero_mutual_waits(self) -> None:
        jdir = resolve_journal_dir()
        self.assertTrue((jdir / "events-2026-12.jsonl").is_file(), f"journal missing in {jdir}")
        summary = replay_mutual_wait_pairs(jdir, days_back=7)
        self.assertEqual(summary["total_pairs"], 36)
        self.assertIsNotNone(summary["worst"])
        self.assertEqual((summary["worst"]["repo"], summary["worst"]["a"], summary["worst"]["b"]), (REPO_B, 339, 346))
        self.assertAlmostEqual(summary["worst"]["span_h"], 17.9, delta=0.1)
        self.assertEqual(summary["v2_mutual_waits"], 0)
        self.assertEqual(summary["winner_started_at_once"], 36)
        self.assertEqual(summary["loser_deferred_on_winner"] + summary["disjoint_both_started"], 36)

    def test_replay_2026_12_05_reproduces_refusals_and_no_concurrent_overlap(self) -> None:
        jdir = resolve_journal_dir()
        self.assertTrue((jdir / "events-2026-12.jsonl").is_file(), f"journal missing in {jdir}")
        summary = replay_day_2026_12_05(jdir)
        self.assertGreater(summary["rows_upto_day_end"], 0)
        self.assertEqual(summary["unknown_shapes"], 0)
        self.assertGreater(summary["refusals_total"], 0, "zero-witness replay is invalid")
        self.assertEqual(summary["refusals_unparsed"], 0)
        self.assertEqual(summary["refusals_missing_scope"], 0)
        self.assertEqual(summary["refusals_reproduced"], summary["refusals_total"], f"misses: {summary['refusal_misses']}")
        self.assertGreater(summary["acquires_total"], 0, "zero-witness acquires is invalid")
        self.assertEqual(summary["v2_acquire_conflicts"], [])
        self.assertGreater(summary["dec5_runs_total"], 0)
        self.assertEqual(summary["unmatched_runs"], 0)
        self.assertEqual(summary["independent_overlaps"], [])
        self.assertGreater(summary["pr_merged_releases"], 0)
        self.assertEqual(summary["pr_merged_matched"], summary["pr_merged_releases"])
        self.assertTrue(summary["limits_match"])


if __name__ == "__main__":
    unittest.main()
