"""Proof tests and real journal replay for coordinator/v2/journal.py (Refs #2109)."""
from __future__ import annotations

import ast
from collections.abc import Mapping
import datetime
import json
import os
from pathlib import Path
import pwd
import sys
import tempfile
import unittest

from coordinator.v2 import gate, journal

ROOT = Path(__file__).resolve().parents[1]
JOURNAL_MOD_PATH = ROOT / "coordinator" / "v2" / "journal.py"
JOURNAL_REL = Path(".local") / "state" / "coordinator" / "journal" / "events-2026-12.jsonl"
DEFAULT_JOURNAL = Path.home() / JOURNAL_REL

REPO = "shyamsivakumar/mac-ops"
HEAD_A = "1" * 40
HEAD_B = "2" * 40
SYNTHETIC_HEADS = frozenset(ch * 40 for ch in "abcdef0123456789")

# Live GitHub ground truth verified on 2026-12-06 for UTC day 2026-12-05
GITHUB_2026_12_05_MERGED: dict[str, tuple[int, ...]] = {
    "shyamsivakumar/mac-ops": (
        1886, 1888, 1889, 1890, 1891, 1892, 1893, 1897, 1899, 1900,
        1902, 1903, 1904, 1905, 1906, 1907, 1908, 1909, 1915, 1916,
        1917, 1918, 1919, 1920, 1921, 1922, 1923, 1924, 1925, 1926,
        1927, 1928, 1929, 1930, 1931, 1932, 1933, 1934, 1935, 1936,
    ),
    "shyamsivakumar/alpha-agent": (731, 751, 754, 756, 761, 763),
    "shyamsivakumar/sams-llm-wiki": (368, 369),
    "shyamsivakumar/tunerise": (167,),
}
GITHUB_2026_12_05_OPEN_ALPHA: tuple[int, ...] = (729, 732, 746, 747, 748, 752, 755, 759)
GITHUB_2026_12_05_CLOSED_TICKETS: set[tuple[str, int]] = {
    ("shyamsivakumar/mac-ops", 1910),
    ("shyamsivakumar/mac-ops", 1913),
    ("shyamsivakumar/alpha-agent", 738),
    ("shyamsivakumar/alpha-agent", 739),
}
GITHUB_2026_12_05_OPEN_TICKETS: set[tuple[str, int]] = {
    ("shyamsivakumar/mac-ops", 1911),
    ("shyamsivakumar/mac-ops", 1914),
    ("shyamsivakumar/alpha-agent", 726),
    ("shyamsivakumar/alpha-agent", 740),
    ("shyamsivakumar/alpha-agent", 749),
    ("shyamsivakumar/alpha-agent", 762),
    ("shyamsivakumar/tunerise", 166),
}


def resolve_journal_path() -> Path:
    override = os.environ.get("V2_JOURNAL_PATH")
    if override:
        return Path(override)
    for home in (Path.home(), Path(pwd.getpwuid(os.getuid()).pw_dir)):
        candidate = home / JOURNAL_REL
        if candidate.is_file():
            return candidate
    return DEFAULT_JOURNAL


def _utc_bounds(day: str) -> tuple[float, float]:
    y, m, d = (int(p) for p in day.split("-"))
    sod = datetime.datetime(y, m, d, 0, 0, 0, tzinfo=datetime.timezone.utc).timestamp()
    eod = datetime.datetime(y, m, d, 23, 59, 59, tzinfo=datetime.timezone.utc).timestamp()
    return sod, eod


def _ev(ts: float, event: str, **fields: object) -> dict[str, object]:
    data = fields.pop("data", {})
    row: dict[str, object] = {"v": 1, "ts": ts, "event": event, "actor": "test", "data": data}
    row.update(fields)
    return row


class V2JournalConstraintsTests(unittest.TestCase):
    def test_stdlib_only_and_no_write_io(self) -> None:
        source = JOURNAL_MOD_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source)
        allowed = {"__future__", "collections.abc", "dataclasses", "json", "math", "os", "pathlib", "re", "types", "typing"}
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        self.assertLessEqual(imported, allowed, f"disallowed imports: {imported - allowed}")

        banned_attrs = {"write_text", "write_bytes", "unlink", "mkdir", "rmdir", "replace", "rename", "chmod", "system", "popen"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                self.assertNotIn(node.attr, banned_attrs, f"disallowed I/O attribute: {node.attr}")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "open":
                # Only read-only binary open is allowed (in journal.read)
                self.assertEqual(len(node.args), 2)
                self.assertIsInstance(node.args[1], ast.Constant)
                self.assertEqual(node.args[1].value, "rb")


class V2JournalFR1AndStateTests(unittest.TestCase):
    def test_typed_event_mapping_and_gate_interop(self) -> None:
        reply = f"PROVIDES: PASS {HEAD_A}\nCHECK: PASS {HEAD_A}\nVERDICT: PASS"
        lines = [
            json.dumps(_ev(100.0, "gate", repo=REPO, pr=55, head=HEAD_A, thread="T-rev",
                           model="gpt-6.2-astra", data={"reply": reply, "base": "main"})),
        ]
        stream = journal.parse(lines, source="mem.jsonl")
        self.assertEqual(len(stream), 1)
        self.assertEqual(stream.unknown, ())
        ev = stream[0]
        self.assertIsInstance(ev, journal.Event)
        self.assertIsInstance(ev, Mapping)
        self.assertEqual((ev.repo, ev.pr, ev["event"], ev.get("head")), (REPO, 55, "gate", HEAD_A))
        self.assertEqual(gate.verdict(stream, REPO, 55, HEAD_A, base="main"), "PASS")

    def test_fr1_record_merge_dedup_and_validation(self) -> None:
        st0 = journal.state([])
        ev1 = journal.record_merge(st0, REPO, 101, HEAD_A, ticket=50, base="main", landed_base="main", ts=1000.0)
        self.assertIsNotNone(ev1)
        assert ev1 is not None
        self.assertEqual((ev1.event, ev1.repo, ev1.pr, ev1.head, ev1.ticket), ("merged", REPO, 101, HEAD_A, 50))

        # Round-trip serialize -> parse -> dedup
        line = journal.serialize(ev1)
        parsed = journal.parse([line])
        self.assertEqual(len(parsed), 1)
        self.assertIsNone(journal.record_merge(parsed, REPO, 101, HEAD_A, ts=1001.0))

        # Partial annotation allowed once after merged, then deduped
        p1 = journal.record_merge(parsed, REPO, 101, HEAD_A, ticket=50, partial=True, ts=1002.0)
        self.assertIsNotNone(p1)
        assert p1 is not None
        self.assertEqual(p1.event, "partial_merged")
        self.assertIsNone(journal.record_merge(list(parsed) + [p1], REPO, 101, HEAD_A, partial=True, ts=1003.0))

        # merged_outside_lane dedupes subsequent merged
        ext = journal.record_merge([], REPO, 102, HEAD_B, outside_lane=True, ts=1004.0)
        self.assertIsNotNone(ext)
        assert ext is not None
        self.assertEqual(ext.event, "merged_outside_lane")
        self.assertIsNone(journal.record_merge([ext], REPO, 102, HEAD_B, ts=1005.0))

        # Invalid inputs raise ValueError
        for bad_args in (
            ("not-a-repo", 1, HEAD_A, {}),
            (REPO, 0, HEAD_A, {}),
            (REPO, True, HEAD_A, {}),
            (REPO, 1, "", {}),
            (REPO, 1, HEAD_A, {"ts": float("nan")}),
            (REPO, 1, HEAD_A, {"ts": -1.0}),
            (REPO, 1, HEAD_A, {"ticket": 0}),
        ):
            with self.assertRaises(ValueError):
                journal.record_merge([], bad_args[0], bad_args[1], bad_args[2], **bad_args[3])  # type: ignore[arg-type]

    def test_mid_wait_state_changes_all_views(self) -> None:
        stream = [
            _ev(100.0, "ticket_opened", repo=REPO, ticket=90, data={"key": "MO-90", "labels": ["stage:todo", "priority:1"]}),
            _ev(101.0, "claim", repo=REPO, ticket=90, data={
                "action": "acquire", "claim_id": "c1", "owner": f"ticket:{REPO}#90:a1",
                "files": ["coordinator/v2/journal.py"], "expires_at": 500.0, "thread": "T-b",
            }),
            _ev(102.0, "enqueued", repo=REPO, ticket=90, item=10, attempt=1, kind="build", model="gemini-4-neon"),
            _ev(103.0, "ticket_started", repo=REPO, ticket=90, attempt=1),
            _ev(104.0, "attempt_started", repo=REPO, ticket=90, item=10, attempt=f"ticket:{REPO}#90:a1", kind="build"),
            _ev(105.0, "launched", repo=REPO, ticket=90, item=10, attempt=1, thread="T-b", kind="build", model="gemini-4-neon"),
            _ev(110.0, "gate_queued", repo=REPO, pr=200, head=HEAD_A, ticket=90, item=11, kind="gate"),
            _ev(115.0, "merge_held", repo=REPO, pr=200, head=HEAD_A, data={"reason": "prompt hold"}),
            _ev(120.0, "pr_updated", repo=REPO, pr=200, head=HEAD_B, ticket=90, data={"base": "main"}),
            _ev(125.0, "gate_verdict", repo=REPO, pr=200, head=HEAD_B, data={"verdict": "PASS"}),
            _ev(126.0, "decision_queued", item="dec-1", data={"title": "Approve?", "default": "no", "deadline": 600.0}),
            _ev(127.0, "decision", data={"subject": "dec-1", "answer": "yes", "by": "shyam", "source": "cli"}),
            _ev(130.0, "merged", repo=REPO, pr=200, head=HEAD_B, ticket=90, data={"base": "main", "landed_base": "main"}),
            _ev(131.0, "attempt_ended", repo=REPO, ticket=90, pr=200, attempt=1, thread="T-b", data={"status": "completed"}),
            _ev(132.0, "ticket_closed", repo=REPO, ticket=90, pr=200),
            # Separate unmerged closed PR + canary_verdict (must not appear in open_prs)
            _ev(133.0, "gate_queued", repo=REPO, pr=201, head=HEAD_A, kind="gate"),
            _ev(134.0, "pr_closed", repo=REPO, pr=201, head=HEAD_A),
            _ev(135.0, "canary_verdict", repo=REPO, pr=1430, head=HEAD_A, data={"known": "FAIL", "returned": "FAIL"}),
        ]

        # Mid-wait prefix 1: ticket started, claim live, run running, PR at gate & held
        s_mid = journal.state(stream[:8], now=200.0)
        self.assertEqual(s_mid.tickets[(REPO, 90)].stage, "started")
        self.assertIn((REPO.lower(), 90), s_mid.claims)
        self.assertEqual(len(s_mid.active_runs), 1)
        self.assertEqual(s_mid.open_prs[(REPO, 200)].at_gate, True)
        self.assertEqual(s_mid.open_prs[(REPO, 200)].held_reason, "prompt hold")

        # Mid-wait prefix 2: new head pushed clears old hold; decision pending before answer
        s_mid2 = journal.state(stream[:11], now=200.0)
        self.assertEqual(s_mid2.open_prs[(REPO, 200)].head, HEAD_B)
        self.assertIsNone(s_mid2.open_prs[(REPO, 200)].held_reason)
        self.assertEqual(s_mid2.open_prs[(REPO, 200)].gate, "PASS")
        self.assertIn("dec-1", s_mid2.pending_decisions)

        # Mid-wait prefix 3: lease expiry check on live claim
        s_exp = journal.state(stream[:8], now=600.0)
        self.assertEqual(s_exp.claims, {})
        self.assertEqual(s_exp.stale_claims.get("c1"), "lease_expired")

        # Final state: PR merged, ticket closed, claim stale(pr_merged), run ended, decision answered,
        # pr 201 closed unmerged, canary pr 1430 ignored
        s_end = journal.state(stream, now=200.0)
        self.assertNotIn((REPO, 200), s_end.open_prs)
        self.assertIn((REPO, 200), s_end.merged_prs)
        self.assertIn((REPO, 201), s_end.closed_prs)
        self.assertNotIn((REPO, 1430), s_end.open_prs)
        self.assertEqual(s_end.tickets[(REPO, 90)].stage, "closed")
        self.assertEqual(s_end.claims, {})
        self.assertEqual(s_end.stale_claims.get("c1"), "pr_merged")
        self.assertEqual(s_end.active_runs, {})
        self.assertEqual(s_end.decisions["dec-1"].status, "answered")
        self.assertEqual(s_end.decisions["dec-1"].answer, "yes")
        self.assertEqual(s_end.unknown_count, 0)

    def test_bad_inputs_unknown_shapes_and_partial_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            good_file = Path(td) / "events-2026-12.jsonl"
            missing_file = Path(td) / "events-missing.jsonl"
            raw_lines = [
                b'{"v":1,"ts":100.0,"event":"ticket_opened","actor":"ticket","repo":"shyamsivakumar/mac-ops","ticket":5,"data":{"labels":["stage:todo"]}}\n',
                b"not valid json\n",
                b'{"v":1,"ts":NaN,"event":"merged","data":{}}\n',
                b"\xff\xfe\xfd\n",
                b"[1, 2, 3]\n",
                b'{"v":1,"ts":101.0,"event":"","data":{}}\n',
                b'{"v":1,"ts":true,"event":"merged","data":{}}\n',
                b'{"v":1,"ts":102.0,"event":"mystery_future_event","repo":"shyamsivakumar/mac-ops","pr":9,"data":{}}\n',
                b'{"v":1,"ts":103.0,"event":"merged","data":"bad-data"}\n',
                b'{"v":1,"ts":104.0,"event":"merged","repo":"shyamsivakumar/mac-ops","pr":true,"data":{}}\n',
                b'{"v":1,"ts":105.0,"event":"claim","repo":"shyamsivakumar/mac-ops","ticket":5,"data":{"action":"acquire"}}\n',
                b'{"v":1,"ts":106.0,"event":"merged","repo":"shyamsivakumar/mac-ops","pr":50,"head":"' + HEAD_A.encode() + b'","ticket":5,"data":{}}\n',
            ]
            good_file.write_bytes(b"".join(raw_lines))

            sink: list[dict] = []
            stream = journal.read([missing_file, good_file], unknown=sink)
            self.assertEqual(len(stream), 3)  # ticket_opened, invalid-payload claim (event valid), merged
            self.assertEqual(len(sink), 10)  # missing_file + 9 bad/unknown lines
            reasons = [u["reason"] for u in sink]
            self.assertIn("unreadable_file", reasons)
            self.assertIn("invalid_json", reasons)
            self.assertIn("invalid_utf8", reasons)
            self.assertIn("not_a_mapping", reasons)
            self.assertIn("missing_event", reasons)
            self.assertIn("bad_ts", reasons)
            self.assertIn("unknown_event", reasons)
            self.assertIn("bad_data", reasons)
            self.assertIn("bad_target_id", reasons)

            st = journal.state(stream)
            self.assertIn((REPO, 50), st.merged_prs)
            self.assertNotIn((REPO, 9), st.open_prs)  # unknown event was NOT guessed
            # Claim payload error adds +1 to unknown
            self.assertEqual(st.unknown_count, 11)
            self.assertIn("bad_claim_payload", [u["reason"] for u in st.unknown])

            # Direct state() call with raw invalid objects also counts & reports without guessing
            st_raw = journal.state(["bad", None, {"event": "mystery_x", "ts": 1.0}, _ev(2.0, "merged", repo=REPO, pr=60, head=HEAD_A)])
            self.assertEqual(st_raw.unknown_count, 3)
            self.assertIn((REPO, 60), st_raw.merged_prs)

    def test_multi_file_directory_chronological_sort_and_window(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            f_nov = Path(td) / "events-2026-11.jsonl"
            f_dec = Path(td) / "events-2026-12.jsonl"
            # Intentionally write out-of-order across two files and two repos
            f_dec.write_text(
                json.dumps(_ev(300.0, "merged", repo=REPO, pr=1, head=HEAD_A)) + "\n"
                + json.dumps(_ev(200.0, "gate_queued", repo="shyamsivakumar/alpha-agent", pr=2, head=HEAD_B)) + "\n",
                encoding="utf-8",
            )
            f_nov.write_text(
                json.dumps(_ev(100.0, "gate_queued", repo=REPO, pr=1, head=HEAD_A)) + "\n"
                + json.dumps(_ev(250.0, "merged", repo="shyamsivakumar/alpha-agent", pr=2, head=HEAD_B)) + "\n",
                encoding="utf-8",
            )
            # Directory read sorts chronologically across files
            all_evs = journal.read(td)
            self.assertEqual([e.ts for e in all_evs], [100.0, 200.0, 250.0, 300.0])
            st = journal.state(all_evs)
            self.assertEqual(len(st.merged_prs), 2)
            self.assertEqual(len(st.open_prs), 0)

            # Window filter [150, 260] sees only alpha-agent#2 (queued & merged)
            win = journal.read([f_dec, f_nov], since=150.0, until=260.0)
            self.assertEqual([e.ts for e in win], [200.0, 250.0])
            st_win = journal.state(win)
            self.assertEqual(list(st_win.merged_prs.keys()), [("shyamsivakumar/alpha-agent", 2)])


class V2JournalReplayRealTests(unittest.TestCase):
    def test_replay_2026_12_05_matches_github_and_old_harness(self) -> None:
        jpath = resolve_journal_path()
        self.assertTrue(jpath.is_file(), f"journal missing: {jpath}")
        sod, eod = _utc_bounds("2026-12-05")
        day_evs = journal.read(jpath, since=sod, until=eod)
        self.assertGreater(len(day_evs), 0, "zero-witness replay is invalid")
        self.assertEqual(day_evs.unknown, ())
        self.assertEqual(day_evs.unreadable, 0)

        st = journal.state(day_evs, now=eod)
        self.assertEqual(st.unknown_count, 0)

        # 1. Merged PRs on 2026-12-05 match GitHub 100% (49/49 real PRs across 4 repos)
        real_merged_by_repo: dict[str, list[int]] = {}
        leaked_selftest: list[tuple[str, int]] = []
        for (repo, pr), pv in sorted(st.merged_prs.items()):
            if pv.head in SYNTHETIC_HEADS:
                leaked_selftest.append((repo, pr))
            else:
                real_merged_by_repo.setdefault(repo, []).append(pr)
        for repo, expected_ids in GITHUB_2026_12_05_MERGED.items():
            self.assertEqual(tuple(sorted(real_merged_by_repo.get(repo, ()))), expected_ids, f"merged mismatch in {repo}")
        self.assertEqual(sum(len(v) for v in real_merged_by_repo.values()), 49)
        self.assertEqual(leaked_selftest, [(REPO, 30), (REPO, 37)])

        # 2. Ticket stages on 2026-12-05 match GitHub (closed vs open)
        for key in GITHUB_2026_12_05_CLOSED_TICKETS:
            self.assertIn(key, st.tickets)
            self.assertEqual(st.tickets[key].stage, "closed", f"expected closed: {key}")
        for key in GITHUB_2026_12_05_OPEN_TICKETS:
            self.assertIn(key, st.tickets)
            self.assertNotEqual(st.tickets[key].stage, "closed", f"expected open: {key}")
        self.assertEqual(st.tickets[(REPO, 1911)].stage, "todo")
        self.assertEqual(st.tickets[(REPO, 1914)].stage, "started")

        # 3. Entire events-2026-12.jsonl parses cleanly once with 0 unknown shapes
        full_dec = journal.read(jpath)
        self.assertGreater(len(full_dec), 30000)
        self.assertEqual(full_dec.unknown, ())
        self.assertEqual(full_dec.unreadable, 0)

        # 4. Cumulative open PRs through EOD 2026-12-05 include all GitHub open alpha-agent PRs with 40-char heads,
        # and exclude canary_verdict-only historical PRs
        st_cum = journal.state([e for e in full_dec if e.ts <= eod], now=eod)
        self.assertEqual(st_cum.unknown_count, 0)
        for pr_num in GITHUB_2026_12_05_OPEN_ALPHA:
            key = ("shyamsivakumar/alpha-agent", pr_num)
            self.assertIn(key, st_cum.open_prs, f"missing open PR {key}")
            self.assertIsNotNone(st_cum.open_prs[key].head)
            self.assertEqual(len(st_cum.open_prs[key].head or ""), 40)
        for canary_pr in (1430, 1453, 1458, 1462, 1466, 1467):
            self.assertNotIn((REPO, canary_pr), st.open_prs)

        # 5. Compare multi-day replay against old core_status.summarize() (2026-12-03..2026-12-05)
        bin_dir = str(ROOT / "coordinator" / "bin")
        if bin_dir not in sys.path:
            sys.path.insert(0, bin_dir)
        import core_status  # type: ignore[import-not-found]

        for day in ("2026-12-03", "2026-12-04", "2026-12-05"):
            d_sod, d_eod = _utc_bounds(day)
            d_st = journal.state([e for e in full_dec if d_sod <= e.ts <= d_eod], now=d_eod)
            old = core_status.summarize(jpath.parent, None, now=d_eod, hours=24.0)
            self.assertEqual(len(d_st.merged_prs), old["merges"], f"{day} merges mismatch")
            self.assertEqual(len(d_st.prs_at_gate), old["open_prs_at_gate"], f"{day} gate mismatch")
            self.assertEqual(len(d_st.round_cap_prs), old["round_cap_prs"], f"{day} round_cap mismatch")
            self.assertEqual(len(d_st.stalled_tickets), old["stalled_attempts"], f"{day} stalled mismatch")
            self.assertEqual(d_st.unreadable, old["unreadable_lines"], f"{day} unreadable mismatch")


if __name__ == "__main__":
    unittest.main()
