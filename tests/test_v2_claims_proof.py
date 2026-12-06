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
RELEVANT_EVENTS = frozenset((
    "claim", "claim_released", "claim_lease_learned",
    "merged", "merged_outside_lane", "partial_merged",
    "thread_ended", "attempt_ended",
))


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


def replay_mutual_wait_pairs(journal_dir: Path, *, days_back: int = 7) -> dict:
    cutoff = datetime.datetime(2026, 12, 6, tzinfo=datetime.timezone.utc).timestamp() - days_back * 86400
    pair_waits: dict[tuple[str, int, int], list[tuple[float, str]]] = collections.defaultdict(list)
    for name in ("events-2026-11.jsonl", "events-2026-12.jsonl"):
        path = journal_dir / name
        if not path.is_file():
            continue
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                if '"start_deferred"' not in line:
                    continue
                row = json.loads(line)
                ts = row.get("ts")
                if not isinstance(ts, (int, float)) or ts < cutoff or row.get("event") != "start_deferred":
                    continue
                repo = (row.get("repo") or "").lower()
                ticket = row.get("ticket")
                for ov in (row.get("data") or {}).get("overlaps") or ():
                    ref, ov_path = ov.get("ref"), ov.get("path")
                    if isinstance(ticket, int) and isinstance(ref, int) and isinstance(ov_path, str) and ov_path:
                        pair_waits[(repo, ticket, ref)].append((float(ts), ov_path))

    pairs = []
    for (repo, a, b), tab in sorted(pair_waits.items()):
        if a < b and (repo, b, a) in pair_waits:
            tba = pair_waits[(repo, b, a)]
            all_ts = [t for t, _ in tab] + [t for t, _ in tba]
            span_h = (max(all_ts) - min(all_ts)) / 3600.0
            shared_paths = tuple(sorted({p for _, p in tab} | {p for _, p in tba}))
            pairs.append({
                "repo": repo, "a": a, "b": b, "span_h": span_h,
                "first_a": min(t for t, _ in tab), "first_b": min(t for t, _ in tba),
                "paths": shared_paths,
            })

    empty_state = claims.reduce(())
    mutual_waits = 0
    winner_started_at_once = 0
    loser_deferred_on_winner = 0
    for p in pairs:
        req_a = claims.Request(p["repo"], p["a"], p["paths"], f"ticket:{p['repo']}#{p['a']}:a1", p["first_a"])
        req_b = claims.Request(p["repo"], p["b"], p["paths"], f"ticket:{p['repo']}#{p['b']}:a1", p["first_b"])
        # Replay in both arrival orders to prove permutation-invariant deadlock freedom
        wait_edges: set[tuple[int, int]] = set()
        both_ok = True
        for batch in ((req_a, req_b), (req_b, req_a)):
            res = claims.admit(empty_state, batch)
            admitted_tickets = [r.ticket for r in res.admitted]
            if admitted_tickets != [p["a"]] or len(res.deferred) != 1:
                both_ok = False
                continue
            d = res.deferred[0]
            if d.request.ticket != p["b"] or not any(blk.ticket == p["a"] for blk in d.blockers):
                both_ok = False
            for blk in d.blockers:
                wait_edges.add((d.request.ticket, blk.ticket))
        if (p["a"], p["b"]) in wait_edges and (p["b"], p["a"]) in wait_edges:
            mutual_waits += 1
        if both_ok:
            winner_started_at_once += 1
            loser_deferred_on_winner += 1

    worst = max(pairs, key=lambda x: x["span_h"]) if pairs else None
    return {
        "total_pairs": len(pairs),
        "worst": worst,
        "v2_mutual_waits": mutual_waits,
        "winner_started_at_once": winner_started_at_once,
        "loser_deferred_on_winner": loser_deferred_on_winner,
    }


def replay_day_2026_12_05(journal_dir: Path) -> dict:
    rows = _load_jsonl(journal_dir / "events-2026-12.jsonl")
    day_start = datetime.datetime(2026, 12, 5, tzinfo=datetime.timezone.utc).timestamp()
    day_end = datetime.datetime(2026, 12, 6, tzinfo=datetime.timezone.utc).timestamp()

    # Full unfiltered stream check up to end of 2026-12-05 proves 0 unknown shapes on real journal
    upto_end = [r for r in rows if isinstance(r.get("ts"), (int, float)) and r["ts"] < day_end]
    full_state = claims.reduce(upto_end, now=day_end)

    relevant_prefix: list[dict] = []
    refusals_total = 0
    refusals_reproduced = 0
    refusal_misses = []
    acquires_total = 0
    concurrent_overlaps = []
    pr_merged_releases = 0
    pr_merged_matched = 0
    last_limits = None

    for seq, row in enumerate(rows):
        ts = row.get("ts")
        if not isinstance(ts, (int, float)) or ts >= day_end:
            continue
        ev = row.get("event")
        data = row.get("data") or {}
        in_day = ts >= day_start

        if in_day and ev == "refused":
            reason = data.get("reason", "")
            m = REFUSAL_RE.match(reason) if isinstance(reason, str) else None
            if m:
                refusals_total += 1
                held_path, held_owner, held_repo, held_num_s = m.groups()
                held_num = int(held_num_s)
                req_repo = (row.get("repo") or held_repo).lower()
                req_num = row.get("ticket") if type(row.get("ticket")) is int else row.get("pr")
                st = claims.reduce(relevant_prefix, now=ts)
                hits = claims.conflicts(st, {"repo": req_repo, "ticket": req_num, "files": [held_path]})
                if any(c.ticket == held_num and c.owner == held_owner for c in hits):
                    refusals_reproduced += 1
                else:
                    refusal_misses.append((seq, req_repo, req_num, held_path, held_num, held_owner, hits))

        if in_day and ev == "claim":
            action = data.get("action")
            if action == "acquire":
                acquires_total += 1
                st = claims.reduce(relevant_prefix, now=ts)
                hits = claims.conflicts(st, {"repo": row["repo"], "ticket": row["ticket"], "files": data["files"]})
                if hits:
                    concurrent_overlaps.append((seq, row["repo"], row["ticket"], [c.ticket for c in hits]))
            elif action == "release" and data.get("reason") == "pr_merged":
                pr_merged_releases += 1
                st = claims.reduce(relevant_prefix, now=ts)
                if any(c.claim_id == data["claim_id"] and c.stale_reason == "pr_merged" for c in st.expired):
                    pr_merged_matched += 1

        if in_day and ev == "claim_lease_learned":
            last_limits = data.get("limits")

        if ev in RELEVANT_EVENTS:
            relevant_prefix.append(row)

    return {
        "rows_upto_day_end": len(upto_end),
        "unknown_shapes": len(full_state.unknown),
        "refusals_total": refusals_total,
        "refusals_reproduced": refusals_reproduced,
        "refusal_misses": refusal_misses,
        "acquires_total": acquires_total,
        "concurrent_overlaps": concurrent_overlaps,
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
        self.assertLessEqual(len(lines), 300, f"claims.py has {len(lines)} lines")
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
    def test_path_matching_globs_functions_and_narrowing(self) -> None:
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
        # Same ticket or different repo does not conflict
        self.assertEqual(claims.conflicts(state, {"repo": REPO, "ticket": 10, "files": ["src/a.py::f1"]}), ())
        self.assertEqual(claims.conflicts(state, {"repo": REPO_B, "ticket": 11, "files": ["src/a.py::f1"]}), ())

    def test_mid_wait_state_changes_expiry_and_lease_learning(self) -> None:
        events = [
            {"ts": 90.0, "event": "claim_lease_learned", "data": {"limits": {"standard": 420.0, "": 300.0}}},
            _acquire("c1", REPO, 10, ["a.py"], "fix:shyamsivakumar/mac-ops#50:deadbeef", 200.0, ts=100.0, thread="T1", pr=50),
            _acquire("c2", REPO, 20, ["b.py"], "ticket:shyamsivakumar/mac-ops#20:a1", 250.0, ts=105.0, thread="T2"),
            _acquire("c3", REPO, 30, ["c.py"], "ticket:shyamsivakumar/mac-ops#30:a1", 250.0, ts=106.0),
            # Handover extends c1 and moves it to thread T1b
            {"ts": 120.0, "event": "claim", "repo": REPO, "ticket": 10, "data": {
                "action": "handover", "claim_id": "c1", "files": ["a.py"], "owner": "fix:shyamsivakumar/mac-ops#50:deadbeef",
                "expires_at": 600.0, "thread": "T1b", "pr": 50}},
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
        self.assertEqual(claims.lease_seconds(st1, "standard"), 420.0)
        self.assertEqual(claims.lease_seconds(st1, "unknown_kind"), 300.0)

        # Mid-wait: T1b completes -> c1 expires as thread_completed; partial_merged on PR 50 also expires PR-owned claims;
        # c3 stuck WITH hint releases; advancing clock to 300 expires c2 as lease_expired.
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

    def test_deadlock_freedom_tie_break_ticket_then_age(self) -> None:
        empty = claims.reduce(())
        # Lower ticket wins even when higher ticket arrived earlier
        r339 = claims.Request(REPO_B, 339, ("bot1/thala_v2_executor.js",), "a1", requested_at=200.0)
        r346 = claims.Request(REPO_B, 346, ("bot1/thala_v2_executor.js",), "a1", requested_at=100.0)
        self.assertTrue(claims.precedes(r339, r346))
        for batch in ((r339, r346), (r346, r339)):
            res = claims.admit(empty, batch)
            self.assertEqual([r.ticket for r in res.admitted], [339])
            self.assertEqual([(d.request.ticket, [b.ticket for b in d.blockers]) for d in res.deferred], [(346, [339])])

        # Equal ticket: older request wins
        old_req = claims.Request(REPO_B, 339, ("bot1/thala_v2_executor.js",), "a1", requested_at=100.0)
        new_req = claims.Request(REPO_B, 339, ("bot1/thala_v2_executor.js",), "a2", requested_at=150.0)
        for batch in ((old_req, new_req), (new_req, old_req)):
            res = claims.admit(empty, batch)
            self.assertEqual([r.owner for r in res.admitted], ["a1"])
            self.assertEqual([d.request.owner for d in res.deferred], ["a2"])

        # Live claim held by #346 still blocks #339 so no two concurrent runs overlap
        held_346 = claims.reduce([_acquire("c346", REPO_B, 346, ["bot1/thala_v2_executor.js"], "ticket:346", 500.0)], now=100.0)
        res_live = claims.admit(held_346, [r339])
        self.assertEqual(res_live.admitted, ())
        self.assertEqual([b.ticket for b in res_live.deferred[0].blockers], [346])

    def test_unknown_event_shapes_bad_input_and_partial_failure(self) -> None:
        stream = [
            "not-a-mapping",
            None,
            {"event": 123},
            {"event": "claim", "data": "bad"},
            {"event": "claim_mystery_kind", "repo": REPO, "ticket": 1, "data": {}},
            {"event": "claim", "repo": REPO, "ticket": True, "data": {"action": "acquire", "claim_id": "x", "owner": "o", "files": ["a.py"], "expires_at": 100}},
            {"event": "claim", "repo": REPO, "ticket": 1, "data": {"action": "bogus", "claim_id": "x", "owner": "o", "files": ["a.py"], "expires_at": 100}},
            {"event": "claim", "repo": REPO, "ticket": 1, "data": {"action": "acquire", "claim_id": "x", "owner": "o", "files": ["../escape.py"], "expires_at": 100}},
            {"event": "claim", "repo": REPO, "ticket": 1, "data": {"action": "acquire", "claim_id": "x", "owner": "o", "files": [".::fn"], "expires_at": 100}},
            {"event": "claim_released", "data": {"claim_id": ""}},
            {"event": "claim_lease_learned", "data": {"limits": {"standard": -5}}},
            # Partial failure: dead expired claim + one valid live claim in the same stream
            _acquire("c_dead", REPO, 5, ["dead.py"], "ticket:shyamsivakumar/mac-ops#5:a1", 50.0, ts=10.0),
            _acquire("c_ok", REPO, 6, ["live.py"], "ticket:shyamsivakumar/mac-ops#6:a1", 500.0, ts=20.0),
        ]
        st = claims.reduce(iter(stream), now=100.0)
        self.assertEqual(len(st.unknown), 11)
        self.assertEqual(
            [u["reason"] for u in st.unknown],
            ["not_a_mapping", "not_a_mapping", "missing_event", "bad_data", "unknown_claim_event",
             "bad_claim_row", "bad_claim_row", "bad_claim_row", "bad_claim_row",
             "bad_claim_released", "bad_claim_lease_learned"],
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
        ):
            with self.assertRaises(ValueError):
                claims.conflicts(st, bad_req)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            claims.conflicts("not-a-state", {"repo": REPO, "ticket": 1, "files": ["a.py"]})  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            claims.expire(st, float("inf"))

    def test_multi_value_interleaved_repos_claims_and_requests(self) -> None:
        stream = [
            _acquire("c1", REPO, 10, ["a.py", "b.py"], "o1", 500.0, ts=10.0),
            _acquire("c2", REPO, 11, ["c.py"], "o2", 500.0, ts=11.0),
            _acquire("c3", REPO_B, 10, ["a.py"], "o3", 500.0, ts=12.0),
        ]
        st = claims.reduce(iter(stream), now=100.0)
        # Request overlapping multiple held claims returns all of them
        hits = claims.conflicts(st, {"repo": REPO, "ticket": 99, "files": ["b.py", "c.py"]})
        self.assertEqual([c.claim_id for c in hits], ["c1", "c2"])
        # Multi-request admission across repos: disjoint ones admit, overlapping ones defer to lower ticket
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
        self.assertEqual(summary["loser_deferred_on_winner"], 36)

    def test_replay_2026_12_05_reproduces_refusals_and_no_concurrent_overlap(self) -> None:
        jdir = resolve_journal_dir()
        self.assertTrue((jdir / "events-2026-12.jsonl").is_file(), f"journal missing in {jdir}")
        summary = replay_day_2026_12_05(jdir)
        self.assertGreater(summary["rows_upto_day_end"], 0)
        self.assertEqual(summary["unknown_shapes"], 0)
        self.assertGreater(summary["refusals_total"], 0, "zero-witness replay is invalid")
        self.assertEqual(summary["refusals_reproduced"], summary["refusals_total"], f"misses: {summary['refusal_misses']}")
        self.assertGreater(summary["acquires_total"], 0, "zero-witness acquires is invalid")
        self.assertEqual(summary["concurrent_overlaps"], [])
        self.assertGreater(summary["pr_merged_releases"], 0)
        self.assertEqual(summary["pr_merged_matched"], summary["pr_merged_releases"])
        self.assertTrue(summary["limits_match"])


if __name__ == "__main__":
    unittest.main()
