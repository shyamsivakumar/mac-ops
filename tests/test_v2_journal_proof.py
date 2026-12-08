"""Proof tests and real journal replay for coordinator/v2/journal.py (Refs #2109)."""
from __future__ import annotations

import ast
from collections.abc import Mapping
from contextlib import redirect_stderr, redirect_stdout
import datetime
import io
import json
import os
from pathlib import Path
import pwd
import sys
import tempfile
import time
import unittest

from coordinator.v2 import gate, journal, props, score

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
# Exact 40-char GitHub head SHAs verified on 2026-12-06 (49/49 merged PRs matched GitHub bit-for-bit)
GITHUB_2026_12_05_MERGED_SHAS_SAMPLE: dict[tuple[str, int], str] = {
    ("shyamsivakumar/mac-ops", 1886): "e751eedd7f02c571d2627e476c28811f2cc3d0b6",
    ("shyamsivakumar/mac-ops", 1936): "eb7169ef87ccda1bab14d88434b7cbf78ae320a0",
    ("shyamsivakumar/alpha-agent", 754): "a2dae20dc9e7616ecfb6aef9765c5e2f7a5c530d",
    ("shyamsivakumar/sams-llm-wiki", 368): "0b352d097c0d3f1777f54e0d82d7c16fe56aaa21",
    ("shyamsivakumar/tunerise", 167): "753084ac606a5cfc3acdf3747e53fcb8d03e4ed8",
}
# Exact 40-char SHAs at EOD 2026-12-05 for the 8 GitHub-open alpha-agent PRs:
# 5 matched GitHub's final headRefOid bit-for-bit (#729,#747,#748,#755,#759);
# 3 (#732,#746,#752) received later unlogged pushes before closing on 2026-12-06.
GITHUB_2026_12_05_OPEN_ALPHA_HEADS: dict[int, str] = {
    729: "2dc59c6fbe397173a45e3b9fe1fa8e073f31a568",
    732: "0368fc21d2eff3b4e83603fefb1f9d076a85bf80",
    746: "fadef46434d1f406c30d9b8c92fbcd549acc4c66",
    747: "3d8869e547487b92c588f6aa941a8f845954eae6",
    748: "fb100cfdbde2c932884fb75b5682839fc3e762a9",
    752: "9067681a80c38fc1323cfe0c5ecf94e273c315fb",
    755: "4719f7bd021a818f462c525f4acabdfcd53ff47a",
    759: "8cfd5e0974c85d512e4c5468f5a653c23ff3989f",
}
# Complete set of ALL 13 tickets present in the 2026-12-05 journal and their exact stages:
# - 4 harness-closed matching GitHub CLOSED: mac-ops#1910,#1913; alpha-agent#738,#739
# - 7 open matching GitHub OPEN: mac-ops#1911(todo),#1914(started); alpha-agent#726,#740,#749,#762(todo); tunerise#166(todo)
# - 1 manually closed outside ticket close (no ticket_closed event in old journal): mac-ops#1912(started)
# - 1 synthetic leaked-selftest fixture: mac-ops#10(todo)
EXPECTED_2026_12_05_ALL_TICKETS: dict[tuple[str, int], str] = {
    ("shyamsivakumar/alpha-agent", 726): "todo",
    ("shyamsivakumar/alpha-agent", 738): "closed",
    ("shyamsivakumar/alpha-agent", 739): "closed",
    ("shyamsivakumar/alpha-agent", 740): "todo",
    ("shyamsivakumar/alpha-agent", 749): "todo",
    ("shyamsivakumar/alpha-agent", 762): "todo",
    ("shyamsivakumar/mac-ops", 10): "todo",
    ("shyamsivakumar/mac-ops", 1910): "closed",
    ("shyamsivakumar/mac-ops", 1911): "todo",
    ("shyamsivakumar/mac-ops", 1912): "started",
    ("shyamsivakumar/mac-ops", 1913): "closed",
    ("shyamsivakumar/mac-ops", 1914): "started",
    ("shyamsivakumar/tunerise", 166): "todo",
}
# Complete set of real single-day 2026-12-05 unmerged PRs (all 6 closed unmerged on GitHub without old-harness pr_closed)
EXPECTED_2026_12_05_UNLOGGED_CLOSED_MAC_OPS: tuple[int, ...] = (1887, 1894, 1895, 1896, 1898, 1901)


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

        line = journal.serialize(ev1)
        parsed = journal.parse([line])
        self.assertEqual(len(parsed), 1)
        self.assertIsNone(journal.record_merge(parsed, REPO, 101, HEAD_A, ts=1001.0))

        p1 = journal.record_merge(parsed, REPO, 101, HEAD_A, ticket=50, partial=True, ts=1002.0)
        self.assertIsNotNone(p1)
        assert p1 is not None
        self.assertEqual(p1.event, "partial_merged")
        self.assertIsNone(journal.record_merge(list(parsed) + [p1], REPO, 101, HEAD_A, partial=True, ts=1003.0))

        ext = journal.record_merge([], REPO, 102, HEAD_B, outside_lane=True, ts=1004.0)
        self.assertIsNotNone(ext)
        assert ext is not None
        self.assertEqual(ext.event, "merged_outside_lane")
        self.assertIsNone(journal.record_merge([ext], REPO, 102, HEAD_B, ts=1005.0))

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

    def test_pr_head_update_invalidates_gate_and_ignores_stale_verdict(self) -> None:
        stream = [
            _ev(100.0, "gate_queued", repo=REPO, pr=300, head=HEAD_A),
            _ev(105.0, "gate_verdict", repo=REPO, pr=300, head=HEAD_A, data={"verdict": "PASS"}),
            _ev(110.0, "pr_updated", repo=REPO, pr=300, head=HEAD_B),
            # Delayed verdict for old head A arrives AFTER pr_updated to head B
            _ev(115.0, "gate_verdict", repo=REPO, pr=300, head=HEAD_A, data={"verdict": "PASS"}),
        ]
        s_a = journal.state(stream[:2])
        self.assertEqual((s_a.open_prs[(REPO, 300)].head, s_a.open_prs[(REPO, 300)].gate, s_a.open_prs[(REPO, 300)].gate_head), (HEAD_A, "PASS", HEAD_A))
        s_b = journal.state(stream[:3])
        self.assertEqual((s_b.open_prs[(REPO, 300)].head, s_b.open_prs[(REPO, 300)].gate, s_b.open_prs[(REPO, 300)].gate_head), (HEAD_B, None, None))
        s_late = journal.state(stream)
        self.assertEqual((s_late.open_prs[(REPO, 300)].head, s_late.open_prs[(REPO, 300)].gate, s_late.open_prs[(REPO, 300)].gate_head), (HEAD_B, None, None))

    def test_run_coalescing_late_attempt_and_requeued_decision(self) -> None:
        att1 = f"ticket:{REPO}#91:a1"
        stream = [
            # Run coalescing: enqueued(item=10) + attempt_started(attempt=att1) + launched(both) -> 1 run, 0 orphans
            _ev(100.0, "enqueued", repo=REPO, ticket=91, item=10, kind="build"),
            _ev(101.0, "attempt_started", repo=REPO, ticket=91, attempt=att1, kind="build"),
            _ev(102.0, "launched", repo=REPO, ticket=91, item=10, attempt=att1, thread="T-91", kind="build", model="gemini-4-neon"),
            _ev(103.0, "job_ended", attempt=att1, data={"outcome": "finished"}),
            # Ticket attempt 1 then attempt 2; late failed attempt_ended for attempt 1 must NOT clobber attempt 2
            _ev(200.0, "ticket_opened", repo=REPO, ticket=92, data={"labels": ["stage:todo"]}),
            _ev(201.0, "ticket_started", repo=REPO, ticket=92, attempt=1),
            _ev(202.0, "ticket_started", repo=REPO, ticket=92, attempt=2),
            _ev(203.0, "attempt_ended", repo=REPO, ticket=92, attempt=1, data={"status": "failed"}),
            # Decision answered then requeued must reset prior answer/by/source
            _ev(300.0, "decision_queued", item="dec-cycle", data={"title": "Cycle 1", "default": "no"}),
            _ev(301.0, "decision", data={"subject": "dec-cycle", "answer": "yes", "by": "shyam", "source": "cli"}),
            _ev(302.0, "decision_queued", item="dec-cycle", data={"title": "Cycle 2", "default": "wait"}),
        ]
        st = journal.state(stream, now=250.0)
        t91_runs = [r for r in st.runs.values() if r.ticket == 91]
        self.assertEqual(len(t91_runs), 1)
        self.assertIn(att1, st.runs)
        self.assertEqual(st.runs[att1].status, "ended")
        self.assertEqual(st.active_runs, {})

        t92 = st.tickets[(REPO, 92)]
        self.assertEqual(t92.stage, "started")
        self.assertEqual(t92.attempt, 2)
        self.assertEqual(t92.open_attempt_ts, 202.0)

        dec = st.decisions["dec-cycle"]
        self.assertEqual((dec.status, dec.title, dec.answer, dec.by, dec.source, dec.resolved_ts),
                         ("pending", "Cycle 2", None, None, None, None))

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
            _ev(133.0, "gate_queued", repo=REPO, pr=201, head=HEAD_A, kind="gate"),
            _ev(134.0, "pr_closed", repo=REPO, pr=201, head=HEAD_A),
            _ev(135.0, "canary_verdict", repo=REPO, pr=1430, head=HEAD_A, data={"known": "FAIL", "returned": "FAIL"}),
        ]

        s_mid = journal.state(stream[:8], now=200.0)
        self.assertEqual(s_mid.tickets[(REPO, 90)].stage, "started")
        self.assertIn((REPO.lower(), 90), s_mid.claims)
        self.assertEqual(len(s_mid.active_runs), 1)
        self.assertEqual(s_mid.open_prs[(REPO, 200)].at_gate, True)
        self.assertEqual(s_mid.open_prs[(REPO, 200)].held_reason, "prompt hold")

        s_mid2 = journal.state(stream[:11], now=200.0)
        self.assertEqual(s_mid2.open_prs[(REPO, 200)].head, HEAD_B)
        self.assertIsNone(s_mid2.open_prs[(REPO, 200)].held_reason)
        self.assertEqual(s_mid2.open_prs[(REPO, 200)].gate, "PASS")
        self.assertIn("dec-1", s_mid2.pending_decisions)

        s_exp = journal.state(stream[:8], now=600.0)
        self.assertEqual(s_exp.claims, {})
        self.assertEqual(s_exp.stale_claims.get("c1"), "lease_expired")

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
                # Missing required fields (must be reported, never silently dropped)
                b'{"v":1,"ts":104.5,"event":"merged","data":{}}\n',
                # Unhashable action=[] in claim (must not raise TypeError)
                b'{"v":1,"ts":105.0,"event":"claim","repo":"shyamsivakumar/mac-ops","ticket":5,"data":{"claim_id":"x","action":[]}}\n',
                b'{"v":1,"ts":106.0,"event":"merged","repo":"shyamsivakumar/mac-ops","pr":50,"head":"' + HEAD_A.encode() + b'","ticket":5,"data":{}}\n',
            ]
            good_file.write_bytes(b"".join(raw_lines))

            sink: list[dict] = []
            stream = journal.read([missing_file, good_file], unknown=sink)
            self.assertEqual(len(stream), 3)
            self.assertEqual(len(sink), 11)
            reasons = [u["reason"] for u in sink]
            for expected_reason in (
                "unreadable_file", "invalid_json", "invalid_utf8", "not_a_mapping",
                "missing_event", "bad_ts", "unknown_event", "bad_data",
                "bad_target_id", "missing_required_fields",
            ):
                self.assertIn(expected_reason, reasons)

            st = journal.state(stream)
            self.assertIn((REPO, 50), st.merged_prs)
            self.assertNotIn((REPO, 9), st.open_prs)
            self.assertEqual(st.unknown_count, 12)
            self.assertIn("bad_claim_payload", [u["reason"] for u in st.unknown])

            # Direct state() call with raw invalid objects + unhashable thread_ended status
            st_raw = journal.state([
                "bad", None, {"event": "mystery_x", "ts": 1.0},
                {"event": "merged", "ts": 1.5},
                {"event": "claim", "ts": 1.6, "repo": REPO, "ticket": 5, "data": {"claim_id": "x", "action": []}},
                {"event": "thread_ended", "ts": 1.7, "thread": "T1", "data": {"status": []}},
                _ev(2.0, "merged", repo=REPO, pr=60, head=HEAD_A),
            ])
            self.assertEqual(st_raw.unknown_count, 5)
            self.assertIn((REPO, 60), st_raw.merged_prs)

    def test_multi_file_directory_chronological_sort_and_window(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            f_nov = Path(td) / "events-2026-11.jsonl"
            f_dec = Path(td) / "events-2026-12.jsonl"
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
            all_evs = journal.read(td)
            self.assertEqual([e.ts for e in all_evs], [100.0, 200.0, 250.0, 300.0])
            st = journal.state(all_evs)
            self.assertEqual(len(st.merged_prs), 2)
            self.assertEqual(len(st.open_prs), 0)

            win = journal.read([f_dec, f_nov], since=150.0, until=260.0)
            self.assertEqual([e.ts for e in win], [200.0, 250.0])
            st_win = journal.state(win)
            self.assertEqual(list(st_win.merged_prs.keys()), [("shyamsivakumar/alpha-agent", 2)])


@unittest.skipUnless(os.environ.get("V2_LIVE_JOURNAL") == "1", "reads the live journal, which gains new event kinds; run with V2_LIVE_JOURNAL=1")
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

        # 1. Merged PRs on 2026-12-05: complete ID sets match GitHub 100% (49/49 real PRs across 4 repos)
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
        for key, expected_sha in GITHUB_2026_12_05_MERGED_SHAS_SAMPLE.items():
            self.assertEqual(st.merged_prs[key].head, expected_sha, f"merged SHA mismatch for {key}")

        # 2. Complete ticket set on 2026-12-05 (all 13/13 tickets accounted for, exact stages)
        actual_tickets = {k: tv.stage for k, tv in st.tickets.items()}
        self.assertEqual(actual_tickets, EXPECTED_2026_12_05_ALL_TICKETS)

        # 3. Complete single-day 2026-12-05 open_prs accounting (6 unlogged-pr_closed mac-ops PRs + 22 synthetic; 0 canary PRs)
        real_day_open = tuple(sorted(pr for (r, pr), pv in st.open_prs.items() if r == REPO and pv.head not in SYNTHETIC_HEADS))
        self.assertEqual(real_day_open, EXPECTED_2026_12_05_UNLOGGED_CLOSED_MAC_OPS)
        for canary_pr in (1430, 1453, 1458, 1462, 1466, 1467):
            self.assertNotIn((REPO, canary_pr), st.open_prs)

        # 4. Entire events-2026-12.jsonl parses cleanly once with 0 unknown shapes
        full_dec = journal.read(jpath)
        self.assertGreater(len(full_dec), 30000)
        self.assertEqual(full_dec.unknown, ())
        self.assertEqual(full_dec.unreadable, 0)

        # 5. Cumulative open PRs through EOD 2026-12-05: exact 40-char SHAs for all 8 GitHub-open alpha-agent PRs,
        # and explicit count check documenting the 33 older historical PRs that lack legacy pr_closed events (8 + 33 = 41)
        st_cum = journal.state([e for e in full_dec if e.ts <= eod], now=eod)
        self.assertEqual(st_cum.unknown_count, 0)
        alpha_open = {pr: pv.head for (r, pr), pv in st_cum.open_prs.items() if r == "shyamsivakumar/alpha-agent"}
        for pr_num, expected_sha in GITHUB_2026_12_05_OPEN_ALPHA_HEADS.items():
            self.assertEqual(alpha_open.get(pr_num), expected_sha, f"open PR SHA mismatch for alpha-agent#{pr_num}")
        self.assertEqual(len(alpha_open), 41)  # 8 GitHub-open + 33 historical PRs closed unmerged without legacy pr_closed

        # 6. Compare multi-day replay against old core_status.summarize() (2026-12-03..2026-12-05)
        bin_dir = str(ROOT / "coordinator" / "bin")
        if bin_dir not in sys.path:
            sys.path.insert(0, bin_dir)
        import core_status  # type: ignore[import-not-found]

        for day in ("2026-12-03", "2026-12-04", "2026-12-05"):
            d_sod, d_eod = _utc_bounds(day)
            d_st = journal.state([e for e in full_dec if d_sod <= e.ts <= d_eod], now=d_eod)
            old = core_status.summarize(jpath.parent, None, now=d_eod, hours=24.0)
            self.assertEqual(len(d_st.merged_prs), old["merges"], f"{day} merges mismatch")
            if day == "2026-12-03":
                # Old core_status kept mac-ops#1686 at_gate on superseded head 33138cc1 after newer head 1ff51206 got FAIL
                self.assertEqual((len(d_st.prs_at_gate), old["open_prs_at_gate"]), (1, 2))
                self.assertEqual(d_st.open_prs[(REPO, 1686)].gate, "FAIL")
                self.assertEqual(d_st.open_prs[(REPO, 1686)].at_gate, False)
            else:
                self.assertEqual(len(d_st.prs_at_gate), old["open_prs_at_gate"], f"{day} gate mismatch")
            self.assertEqual(len(d_st.round_cap_prs), old["round_cap_prs"], f"{day} round_cap mismatch")
            self.assertEqual(len(d_st.stalled_tickets), old["stalled_attempts"], f"{day} stalled mismatch")
            self.assertEqual(d_st.unreadable, old["unreadable_lines"], f"{day} unreadable mismatch")


class V2PropsAndScoreTests(unittest.TestCase):
    def test_props_and_score_hermetic_constraints(self) -> None:
        for mod_name in ("props.py", "score.py"):
            src = (ROOT / "coordinator" / "v2" / mod_name).read_text(encoding="utf-8")
            tree = ast.parse(src)
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute):
                    self.assertNotEqual(node.attr, "home", f"{mod_name} must not read Path.home()")
                    self.assertNotIn(node.attr, {"write_text", "write_bytes", "unlink", "mkdir", "system", "popen"})

    def test_props_l1_l2_l3_liveness_and_heals(self) -> None:
        # L1: open ticket with live activity OR valid named wait -> ok; refused/missing owner/expired -> L1 + reschedule
        ok_stream = [
            _ev(100.0, "ticket_opened", repo=REPO, ticket=1, data={"labels": ["stage:todo"]}),
            _ev(101.0, "activity_scheduled", repo=REPO, ticket=1, attempt=f"ticket:{REPO}#1:a1"),
            _ev(102.0, "activity_started", repo=REPO, ticket=1, thread="t1", attempt=f"ticket:{REPO}#1:a1"),
            _ev(103.0, "activity_heartbeat", repo=REPO, ticket=1, thread="t1", attempt=f"ticket:{REPO}#1:a1"),
            _ev(100.0, "ticket_opened", repo=REPO, ticket=2, data={"labels": ["stage:todo"]}),
            _ev(101.0, "place_wait", repo=REPO, ticket=2, data={"reason": "heavy", "owner": "place", "deadline": 500.0}),
        ]
        res_ok = props.check(ok_stream, now=200.0)
        self.assertTrue(res_ok.ok, res_ok.violations)

        l1_bad = [
            _ev(100.0, "ticket_opened", repo=REPO, ticket=10, data={"labels": ["stage:todo"]}),
            _ev(105.0, "start_refused", repo=REPO, ticket=10, data={"reason": "scope_missing"}),
            _ev(100.0, "ticket_opened", repo=REPO, ticket=11, data={"labels": ["stage:todo"]}),
            _ev(105.0, "place_wait", repo=REPO, ticket=11, data={"reason": "missing_dl", "owner": "place"}),
            _ev(100.0, "ticket_opened", repo=REPO, ticket=12, data={"labels": ["stage:todo"]}),
            _ev(105.0, "place_wait", repo=REPO, ticket=12, data={"reason": "expired", "owner": "place", "deadline": 150.0}),
        ]
        res_l1 = props.check(l1_bad, now=200.0)
        self.assertEqual(res_l1.counts["L1"], 3)
        self.assertEqual(len(res_l1.heals), 3)
        self.assertEqual([h["data"]["action"] for h in res_l1.heals], ["reschedule", "reschedule", "reschedule"])
        self.assertEqual(
            [v["data"]["signature"] for v in res_l1.by_property("L1")],
            ["refused_without_wait", "wait_missing_owner_or_deadline", "wait_deadline_expired"],
        )

        # L2: wait cycle <= 300s is not violated; > 300s triggers L2 + break_cycle by claims.tie_key
        cyc_stream = [
            _ev(100.0, "ticket_opened", repo=REPO, ticket=20, data={"labels": ["stage:todo"]}),
            _ev(100.0, "claim", repo=REPO, ticket=20, data={"claim_id": "c20", "action": "acquire", "owner": f"ticket:{REPO}#20:a1", "files": ["a.py"], "expires_at": 2000.0}),
            _ev(101.0, "ticket_opened", repo=REPO, ticket=21, data={"labels": ["stage:todo"]}),
            _ev(101.0, "claim", repo=REPO, ticket=21, data={"claim_id": "c21", "action": "acquire", "owner": f"ticket:{REPO}#21:a1", "files": ["b.py"], "expires_at": 2000.0}),
            _ev(110.0, "place_wait", repo=REPO, ticket=20, data={"reason": "claim_overlap", "owner": "claims", "deadline": 2000.0, "blocked_by": f"{REPO}#21"}),
            _ev(120.0, "place_wait", repo=REPO, ticket=21, data={"reason": "claim_overlap", "owner": "claims", "deadline": 2000.0, "blocked_by": f"{REPO}#20"}),
        ]
        self.assertEqual(props.check(cyc_stream, now=400.0).counts["L2"], 0)  # 280s <= 300s
        res_l2 = props.check(cyc_stream, now=500.0)  # 380s > 300s
        self.assertEqual(res_l2.counts["L2"], 1)
        self.assertEqual(res_l2.heals[0]["data"]["action"], "break_cycle")
        self.assertEqual(res_l2.heals[0]["data"]["keep_node"], f"{REPO}#20")
        self.assertEqual(res_l2.heals[0]["data"]["yield_node"], f"{REPO}#21")

        # L3: missing first heartbeat (>120s), model silence (>600s), tool silence (>3000s), backstop (>8100s)
        l3_missing_first = [
            _ev(100.0, "ticket_opened", repo=REPO, ticket=30, data={"labels": ["stage:todo"]}),
            _ev(101.0, "activity_started", repo=REPO, ticket=30, thread="t30", attempt=f"ticket:{REPO}#30:a1"),
        ]
        res_l3a = props.check(l3_missing_first, now=230.0)
        self.assertEqual(res_l3a.counts["L3"], 1)
        self.assertEqual(res_l3a.by_property("L3")[0]["data"]["signature"], "missing_first_heartbeat")
        self.assertEqual(res_l3a.heals[0]["data"]["action"], "reap_activity")

        l3_tool = [
            _ev(100.0, "ticket_opened", repo=REPO, ticket=31, data={"labels": ["stage:todo"]}),
            _ev(101.0, "activity_started", repo=REPO, ticket=31, thread="t31", attempt=f"ticket:{REPO}#31:a1"),
            _ev(150.0, "activity_heartbeat", repo=REPO, ticket=31, thread="t31", attempt=f"ticket:{REPO}#31:a1", data={"tool_in_progress": True}),
        ]
        self.assertEqual(props.check(l3_tool, now=1500.0).counts["L3"], 0)
        res_l3b = props.check(l3_tool, now=3200.0)
        self.assertEqual(res_l3b.counts["L3"], 1)
        self.assertEqual(res_l3b.by_property("L3")[0]["data"]["signature"], "tool_heartbeat_timeout")

    def test_props_s1_to_s6_safety_and_dedup_fix_tickets(self) -> None:
        pass_reply = f"CHECK RECORD: {HEAD_A} unittest | passed\nPROVIDES: PASS {HEAD_A}\nCHECK: PASS {HEAD_A}\nVERDICT: PASS"
        # S1: independent PASS passes; same-vendor or unreviewed head fails + fix ticket
        s1_clean = [
            _ev(100.0, "launched", repo=REPO, pr=1, head=HEAD_A, kind="build", thread="t-b", model="claude-opus-4-6"),
            _ev(110.0, "gate_verdict", repo=REPO, pr=1, head=HEAD_A, kind="gate", thread="t-g", model="gpt-6.2-astra", data={"verdict": "PASS", "reply": pass_reply}),
            _ev(120.0, "merged", repo=REPO, pr=1, head=HEAD_A, data={"base": "main", "landed_base": "main"}),
        ]
        self.assertEqual(props.check(s1_clean, now=125.0).counts["S1"], 0)

        s1_bad = [
            _ev(100.0, "launched", repo=REPO, pr=2, head=HEAD_A, kind="build", thread="t-b2", model="claude-opus-4-6"),
            _ev(110.0, "gate_verdict", repo=REPO, pr=2, head=HEAD_A, kind="gate", thread="t-g2", model="claude-sonnet-4-6", data={"verdict": "PASS", "reply": pass_reply}),
            _ev(120.0, "merged", repo=REPO, pr=2, head=HEAD_A),
            _ev(125.0, "merged", repo=REPO, pr=3, head=HEAD_B),
        ]
        res_s1 = props.check(s1_bad, now=130.0)
        self.assertEqual(res_s1.counts["S1"], 2)
        self.assertEqual(len(res_s1.fix_tickets), 2)

        # S2: overlapping live claims vs released claims
        s2_bad = [
            _ev(100.0, "claim", repo=REPO, ticket=40, data={"claim_id": "c40", "action": "acquire", "owner": f"ticket:{REPO}#40:a1", "files": ["coordinator/v2/"], "expires_at": 500.0}),
            _ev(101.0, "claim", repo=REPO, ticket=41, data={"claim_id": "c41", "action": "acquire", "owner": f"ticket:{REPO}#41:a1", "files": ["coordinator/v2/props.py"], "expires_at": 500.0}),
            _ev(102.0, "claim", repo=REPO, ticket=42, data={"claim_id": "c42", "action": "acquire", "owner": f"ticket:{REPO}#42:a1", "files": ["coordinator/v2/score.py"], "expires_at": 500.0}),
        ]
        res_s2 = props.check(s2_bad, now=200.0)
        self.assertEqual(res_s2.counts["S2"], 2)  # c40<>c41 and c40<>c42
        # Deduplicated to 1 fix ticket per (property="S2", signature)
        self.assertEqual(len([f for f in res_s2.fix_tickets if f["data"]["property"] == "S2"]), 1)

        # S3: concurrent live attempts on same logical activity
        s3_bad = [
            _ev(100.0, "activity_started", repo=REPO, pr=50, head=HEAD_A, kind="gate", thread="t50a", attempt=f"gate:{REPO}#50:{HEAD_A[:7]}:a1"),
            _ev(105.0, "activity_started", repo=REPO, pr=50, head=HEAD_A, kind="gate", thread="t50b", attempt=f"gate:{REPO}#50:{HEAD_A[:7]}:a2"),
        ]
        res_s3 = props.check(s3_bad, now=110.0)
        self.assertEqual(res_s3.counts["S3"], 1)

        # S4: request ID reuse vs valid resend
        s4_valid_resend = [
            _ev(100.0, "activity_started", repo=REPO, pr=60, head=HEAD_A, kind="gate", thread="t60", attempt=f"gate:{REPO}#60:{HEAD_A[:7]}:a1", data={"clientRequestId": f"gate:{REPO}#60:{HEAD_A[:7]}:a1"}),
            _ev(105.0, "resend", repo=REPO, pr=60, head=HEAD_A, kind="gate", thread="t60", attempt=f"gate:{REPO}#60:{HEAD_A[:7]}:a1", data={"clientRequestId": f"gate:{REPO}#60:{HEAD_A[:7]}:a1"}),
            _ev(110.0, "activity_ended", repo=REPO, pr=60, head=HEAD_A, kind="gate", thread="t60", attempt=f"gate:{REPO}#60:{HEAD_A[:7]}:a1", data={"outcome": "ok"}),
        ]
        self.assertEqual(props.check(s4_valid_resend, now=120.0).counts["S4"], 0)

        s4_reuse = [
            _ev(100.0, "launched", repo=REPO, pr=61, head=HEAD_A, kind="gate", thread="t61a", attempt=f"gate:{REPO}#61:{HEAD_A[:7]}", data={"clientRequestId": f"gate:{REPO}#61:{HEAD_A[:7]}"}),
            _ev(105.0, "attempt_ended", repo=REPO, pr=61, head=HEAD_A, kind="gate", thread="t61a", attempt=f"gate:{REPO}#61:{HEAD_A[:7]}", data={"status": "timed_out"}),
            _ev(110.0, "launched", repo=REPO, pr=61, head=HEAD_A, kind="gate", thread="t61b", attempt=f"gate:{REPO}#61:{HEAD_A[:7]}", data={"clientRequestId": f"gate:{REPO}#61:{HEAD_A[:7]}"}),
        ]
        res_s4 = props.check(s4_reuse, now=120.0)
        self.assertEqual(res_s4.counts["S4"], 1)

        # S5: zero-witness PASS
        zw_reply = f"CHECK RECORD: {HEAD_A} replay | 0 matched cases\nPROVIDES: PASS {HEAD_A}\nCHECK: PASS {HEAD_A}\nVERDICT: PASS"
        s5_bad = [
            _ev(100.0, "gate_verdict", repo=REPO, pr=70, head=HEAD_A, kind="gate", model="gpt-6.2-astra", data={"verdict": "PASS", "reply": zw_reply}),
            _ev(101.0, "gate_verdict", repo=REPO, pr=71, head=HEAD_B, kind="gate", model="gpt-6.2-astra", data={"verdict": "PASS", "matched_cases": 0}),
        ]
        res_s5 = props.check(s5_bad, now=110.0)
        self.assertEqual(res_s5.counts["S5"], 2)

        # S6: non-irreversible category & duplicate raise
        s6_bad = [
            _ev(100.0, "alarm_raised", repo=REPO, ticket=80, data={"alarm": "stuck-80", "category": "operational"}),
            _ev(101.0, "decision_raised", repo=REPO, ticket=81, item="dec-81", data={"subject": "dec-81", "category": "spend", "title": "Approve spend?"}),
            _ev(102.0, "decision_raised", repo=REPO, ticket=81, item="dec-81", data={"subject": "dec-81", "category": "spend", "title": "Approve spend?"}),
        ]
        res_s6 = props.check(s6_bad, now=110.0)
        self.assertEqual(res_s6.counts["S6"], 2)
        sigs_s6 = [v["data"]["signature"] for v in res_s6.by_property("S6")]
        self.assertEqual(sigs_s6, ["non_irreversible_alarm", "raised_multiple_times"])

        # Existing open fix_ticket_opened suppresses duplicate emission
        res_dedup = props.check(
            s6_bad + [_ev(103.0, "fix_ticket_opened", repo=REPO, ticket=81, data={"property": "S6", "signature": "raised_multiple_times"})],
            now=110.0,
        )
        emitted_s6_sigs = [f["data"]["signature"] for f in res_dedup.fix_tickets if f["data"]["property"] == "S6"]
        self.assertEqual(emitted_s6_sigs, ["non_irreversible_alarm"])

    def test_liveness_props_scenario_and_cli_smoke(self) -> None:
        sc_dir = ROOT / "coordinator" / "replay" / "scenarios" / "liveness-props"
        jpath = sc_dir / "journal.jsonl"
        stream = journal.read(jpath)
        self.assertEqual(stream.unknown, ())
        res = props.check(stream)
        self.assertEqual(res.counts, {"L1": 1, "L2": 1, "L3": 1, "S1": 1, "S2": 0, "S3": 0, "S4": 0, "S5": 0, "S6": 0})
        self.assertEqual(len(res.heals), 3)
        self.assertEqual(len(res.fix_tickets), 1)

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = props.main([str(jpath), "--json"])
        self.assertEqual(rc, 0)
        cli_out = json.loads(buf.getvalue())
        self.assertEqual(cli_out["counts"], res.counts)

        # Missing file exits non-zero cleanly
        err_buf = io.StringIO()
        with redirect_stderr(err_buf):
            self.assertEqual(props.main([str(sc_dir / "missing.jsonl")]), 1)

    def test_score_missing_evidence_unknown_and_aplus_pass_fail(self) -> None:
        # Empty day -> every metric must be "unknown", NEVER 0
        empty_card = score.score_day([], "2026-12-06")
        for name in score.METRIC_ORDER:
            self.assertEqual(empty_card.metrics[name], score.UNKNOWN, f"{name} must be unknown on empty day")
        aplus_empty = score.assert_aplus(empty_card)
        self.assertFalse(aplus_empty.ok)
        self.assertEqual(aplus_empty.failed_rows, tuple(range(1, 13)))

        # Build a clean A++ day (2026-12-06) meeting all 12 targets
        sod, _ = _utc_bounds("2026-12-06")
        aplus_events: list[dict[str, object]] = []
        pass_reply = f"CHECK RECORD: {HEAD_A} unittest | passed\nPROVIDES: PASS {HEAD_A}\nCHECK: PASS {HEAD_A}\nVERDICT: PASS"
        for idx in range(1, 151):
            t0 = sod + idx * 100.0
            aplus_events.append(_ev(t0, "ticket_opened", repo=REPO, ticket=idx, data={"labels": ["stage:todo"]}))
            aplus_events.append(_ev(t0 + 1.0, "ticket_started", repo=REPO, ticket=idx, attempt=1))
            aplus_events.append(_ev(t0 + 2.0, "launched", repo=REPO, ticket=idx, pr=idx, head=HEAD_A, kind="build", thread=f"tb-{idx}", model="claude-opus-4-6", attempt=f"ticket:{REPO}#{idx}:a1"))
            aplus_events.append(_ev(t0 + 10.0, "gate_verdict", repo=REPO, ticket=idx, pr=idx, head=HEAD_A, kind="gate", thread=f"tg-{idx}", model="gpt-6.2-astra", data={"verdict": "PASS", "reply": pass_reply}))
            aplus_events.append(_ev(t0 + 300.0, "merged", repo=REPO, ticket=idx, pr=idx, head=HEAD_A, data={"base": "main", "landed_base": "main"}))
            aplus_events.append(_ev(t0 + 301.0, "ticket_closed", repo=REPO, ticket=idx, pr=idx))
        aplus_events.extend(
            [
                _ev(sod + 50.0, "decision_raised", repo=REPO, item="d-1", data={"subject": "d-1", "category": "spend", "title": "Approve?"}),
                _ev(sod + 60.0, "decision_answered", item="d-1", data={"subject": "d-1", "answer": "yes", "by": "shyam"}),
                _ev(sod + 200.0, "main_checked", repo=REPO, data={"state": "green"}),
                _ev(sod + 210.0, "observed", data={"live_read_tests": 0}),
                _ev(sod + 211.0, "activity_scheduled", attempt="act:1", data={"observed_ts": sod + 210.0}),
                _ev(sod + 212.0, "activity_ended", attempt="act:1", data={"outcome": "ok"}),
                _ev(sod + 215.0, "tick_ended", data={"ms": 420.0, "unknown_kinds": 0}),
                _ev(sod + 220.0, "runner_health", data={"runner": "m4", "load": 14.0}),
                _ev(sod + 225.0, "placed", attempt="act:1", data={"runner": "m1", "needs": ["ios_sim"]}),
                _ev(sod + 300.0, "property_violated", repo=REPO, ticket=999, data={"property": "L1", "subject": f"{REPO}#999", "signature": "no_activity_or_wait"}),
                _ev(sod + 420.0, "property_healed", repo=REPO, ticket=999, data={"property": "L1", "subject": f"{REPO}#999", "signature": "no_activity_or_wait", "action": "reschedule"}),
            ]
        )

        card_ok = score.score_day(aplus_events, "2026-12-06", lines={"runtime": 4200, "old": 0}, live_read_tests=0)
        self.assertEqual(card_ok.metrics["human_relays_per_day"], 0)
        self.assertEqual(card_ok.metrics["red_main_per_day"], 0)
        self.assertEqual(card_ok.metrics["stuck_states"], {"open_count": 0, "max_age_s": 0.0})
        self.assertEqual(card_ok.metrics["request_id_reuse"], 0)
        self.assertEqual(card_ok.metrics["ticket_to_merge"], {"median_s": 299.0, "p90_s": 299.0, "n": 150})
        self.assertEqual(card_ok.metrics["tick_p95_ms"], 420.0)
        self.assertEqual(card_ok.metrics["harness_lines"], 4200)
        self.assertEqual(card_ok.metrics["tests_reading_live_state"], 0)
        self.assertEqual(card_ok.metrics["load_induced_failures"], 0)
        self.assertEqual(card_ok.metrics["vacuous_proofs_merged"], 0)
        self.assertEqual(card_ok.metrics["auto_handled_share"], 1.0)
        self.assertEqual(card_ok.metrics["merges_per_day"], 150)
        self.assertEqual(card_ok.event["event"], "scorecard_day")
        self.assertTrue(score.assert_aplus(card_ok).ok, score.assert_aplus(card_ok).failures)

        # Verify CLI --assert-aplus exit 0 on passing journal and exit 1 on failing journal
        with tempfile.TemporaryDirectory() as td:
            p_ok = Path(td) / "ok.jsonl"
            p_ok.write_text("".join(journal.serialize(e) for e in aplus_events), encoding="utf-8")
            out_ok = io.StringIO()
            with redirect_stdout(out_ok):
                rc_ok = score.main(["--day", "2026-12-06", "--journal", str(p_ok), "--lines", "4200", "--live-read-tests", "0", "--assert-aplus", "--json"])
            self.assertEqual(rc_ok, 0)
            self.assertTrue(json.loads(out_ok.getvalue())["aplus"]["ok"])

            p_bad = ROOT / "coordinator" / "replay" / "scenarios" / "liveness-props" / "journal.jsonl"
            out_bad = io.StringIO()
            with redirect_stdout(out_bad):
                rc_bad = score.main(["--day", "2026-12-06", "--journal", str(p_bad), "--assert-aplus", "--json"])
            self.assertEqual(rc_bad, 1)
            self.assertFalse(json.loads(out_bad.getvalue())["aplus"]["ok"])

    def test_props_and_score_scale_latency(self) -> None:
        sod, _ = _utc_bounds("2026-12-06")
        pass_reply = f"CHECK RECORD: {HEAD_A} unittest | passed\nPROVIDES: PASS {HEAD_A}\nCHECK: PASS {HEAD_A}\nVERDICT: PASS"
        rows: list[dict[str, object]] = []
        for idx in range(1, 501):
            t0 = sod + idx * 10.0
            rows.append(_ev(t0, "ticket_opened", repo=REPO, ticket=idx, data={"labels": ["stage:todo"]}))
            rows.append(_ev(t0 + 1.0, "ticket_started", repo=REPO, ticket=idx, attempt=1))
            rows.append(_ev(t0 + 2.0, "gate_verdict", repo=REPO, ticket=idx, pr=idx, head=HEAD_A, kind="gate", model="gpt-6.2-astra", data={"verdict": "PASS", "reply": pass_reply}))
            rows.append(_ev(t0 + 3.0, "merged", repo=REPO, ticket=idx, pr=idx, head=HEAD_A))
            rows.append(_ev(t0 + 4.0, "ticket_closed", repo=REPO, ticket=idx, pr=idx))
        t_start = time.monotonic()
        pres = props.check(rows, now=sod + 6000.0)
        sc = score.score_day(rows, "2026-12-06", lines=4000, live_read_tests=0)
        elapsed = time.monotonic() - t_start
        self.assertTrue(pres.ok)
        self.assertEqual(sc.metrics["merges_per_day"], 500)
        self.assertLess(elapsed, 2.0)


if __name__ == "__main__":
    unittest.main()
