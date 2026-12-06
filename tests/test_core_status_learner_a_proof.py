"""Proof tests for Stage 2 W10-2 (MO-2087): learner Slice A pure helpers in Tier-0 core_status."""
from __future__ import annotations

import ast
import hashlib
import importlib.util
from importlib.machinery import SourceFileLoader
import inspect
import math
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BIN_DIR = ROOT / "coordinator" / "bin"
CORE_PATH = BIN_DIR / "core_status.py"
LEARNER_PATH = BIN_DIR / "learner.py"

from coordinator.bin import core_status, learner  # noqa: E402
from tests import case_core_names_no_backend  # noqa: E402


def load_learner_via_loader(module_name: str):
    loader = SourceFileLoader(module_name, str(LEARNER_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def make_row(number: int, event: str, ts: float = 100.0, **data: object) -> dict[str, object]:
    return {"row_id": str(number), "event": event, "ts": ts, "repo": "owner/repo", "ticket": number, "data": data}


def make_wait(ref: str, reasons: list[dict[str, object]], rid: str = "w1", **extra: object) -> dict[str, object]:
    predicted: dict[str, object] = {"metric": "waiting_tickets", "change": -1, "reasons": reasons, **extra}
    return {"version": 1, "query": "wait", "evidence": [rid], "lever": None, "frees": [ref], "predicted": predicted, "checked": None}


def make_cap(idle: int, rid: str = "c1") -> dict[str, object]:
    return {"version": 1, "query": "idle_capacity", "evidence": [rid], "lever": None, "frees": [], "predicted": {"metric": "idle_builders", "change": 0, "max": 6, "live": 6 - idle, "idle": idle}, "checked": None}


class LearnerSliceADelegationAndCompatibilityProof(unittest.TestCase):
    def test_reexports_delegation_signatures_and_no_duplicate_bodies(self) -> None:
        self.assertIs(learner.core_status, core_status)
        for const in ("VERSION", "DAY", "SLOW", "TICK", "LEVER_NAMES"):
            with self.subTest(const=const):
                self.assertEqual(getattr(learner, const), getattr(core_status, const))
        for direct in ("_dated", "_signals", "idle_while_blocked", "liveness"):
            with self.subTest(direct=direct):
                self.assertIs(getattr(learner, direct), getattr(core_status, direct))

        expected_sigs = {
            "_dated": "(rows: 'Iterable[Any]') -> 'list[dict[str, Any]]'",
            "_groups": "(rows)",
            "deep": "(rows, days=7, *, end=None)",
            "score": "(previous, rows)",
            "levers": "(ticks)",
            "_assess": "(ticks)",
            "morning_report": "(rows, day, *, lessons=None, unreadable=(), filed=())",
        }
        for name, sig in expected_sigs.items():
            with self.subTest(sig=name):
                self.assertEqual(str(inspect.signature(getattr(learner, name))), sig)

        tree = ast.parse(LEARNER_PATH.read_text(encoding="utf-8"), filename=str(LEARNER_PATH), feature_version=(3, 9))
        top_funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        for removed in ("_dated", "_signals", "idle_while_blocked", "liveness"):
            self.assertNotIn(removed, top_funcs)
        expected_calls = {
            "_groups": "core_status._groups",
            "deep": "core_status.deep",
            "score": "core_status.score",
            "levers": "core_status.levers",
            "_assess": "core_status._assess",
            "morning_report": "core_status.format_morning_report",
        }
        for fn_name, target in expected_calls.items():
            calls = {
                f"{n.func.value.id}.{n.func.attr}"
                for n in ast.walk(top_funcs[fn_name])
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name)
            }
            self.assertIn(target, calls, f"learner.{fn_name} must delegate to {target}")

    def test_import_modes_package_flat_and_source_file_loader(self) -> None:
        if str(BIN_DIR) not in sys.path:
            sys.path.insert(0, str(BIN_DIR))
        import learner as flat_learner

        self.assertEqual(flat_learner.VERSION, core_status.VERSION)
        self.assertEqual(flat_learner.deep([]), [])

        for mod_name in ("learner_slice_a_flat_loader", "synthetic_pkg.learner_slice_a_dotted"):
            with self.subTest(mod_name=mod_name):
                loaded = load_learner_via_loader(mod_name)
                self.assertEqual(loaded.TICK, 1800)
                self.assertEqual(loaded.idle_while_blocked([make_cap(2), make_wait("o/r#1", [])]), 2)
                self.assertEqual(loaded.deep([]), [])

    def test_monkeypatch_seams_preserved_on_learner(self) -> None:
        calls: list[str] = []

        def fake_signals(row, queued):
            calls.append(f"sig:{row['row_id']}")
            yield "bug_classes", "logic", "Fix logic failures", ()

        with patch.object(learner, "_signals", side_effect=fake_signals):
            grouped = learner._groups([make_row(1, "gate_finding", reason="logic")])
        self.assertEqual(calls, ["sig:1"])
        self.assertIn(("owner/repo", "bug_classes", "logic"), grouped)

        with patch.object(learner, "_dated", return_value=[make_row(7, "stack_base_unreadable", ts=500)]) as m_dated, \
             patch.object(learner, "_groups", wraps=learner._groups) as m_groups:
            findings = learner.deep(["ignored"])
        m_dated.assert_called_once()
        m_groups.assert_called_once()
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["evidence"], ["7"])

        prev = {"version": 1, "query": "top_lever", "predicted": {"boundary": 1800, "idle": 3, "change": -1}}
        with patch.object(learner, "idle_while_blocked", return_value=1) as m_idle:
            scored = learner.score(prev, [(3600, [])])
        m_idle.assert_called_once_with([])
        self.assertEqual(scored["checked"], {"count": 1, "change": -2, "met": True})

        with patch.object(learner, "idle_while_blocked", return_value=0) as m_idle_zero:
            self.assertIsNone(learner.levers([(1800, []), (3600, [])]))
        m_idle_zero.assert_called_once_with([])

        fake_lever = {"version": 1, "query": "top_lever", "evidence": ["e1"], "lever": "L", "frees": ["o/r#1"],
                      "predicted": {"boundary": 3600, "idle": 2, "change": -1}, "checked": None}
        prev_lever = {"version": 1, "query": "top_lever", "evidence": ["e0"], "lever": "P", "frees": ["o/r#1"],
                      "predicted": {"boundary": 1800, "idle": 2, "change": -1}, "checked": None}
        ticks = [(1800, [prev_lever]), (3600, [])]
        with patch.object(learner, "levers", return_value=fake_lever) as m_lev, \
             patch.object(learner, "score", return_value={**prev_lever, "checked": {"count": 1, "change": -1, "met": True}}) as m_sc, \
             patch.object(learner, "liveness", return_value={"late": [{"ticket": "o/r#1", "reasons": []}], "violations": 1}) as m_liv:
            assessed = learner._assess(ticks)
        m_lev.assert_called_once_with(ticks)
        m_sc.assert_called_once_with(prev_lever, ticks)
        m_liv.assert_called_once_with(ticks)
        self.assertEqual([f["query"] for f in assessed], ["top_lever", "top_lever", "liveness"])

        with patch.object(learner, "_daily_scan", return_value=([], {"enforced": ["o/r#9"], "pr_rounds": {}, "wasted": 4})) as m_scan:
            rep = learner.morning_report([], "2026-12-04", filed=("MO-1",))
        m_scan.assert_called_once_with([], "2026-12-04")
        self.assertIn("- Merged PRs: o/r#9", rep)
        self.assertIn("- Wasted runs: 4", rep)
        self.assertIn("- Tickets filed: MO-1", rep)

    def test_tier0_purity_python39_ast_and_no_backend_names(self) -> None:
        src = CORE_PATH.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(CORE_PATH), feature_version=(3, 9))
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module.split(".")[0])
        forbidden = {"subprocess", "urllib", "http", "socket", "sqlite3", "shutil", "tempfile"}
        self.assertEqual(imports & forbidden, set())
        self.assertEqual(case_core_names_no_backend.added_backend_names(ROOT), [])


class CoreStatusDeepAnalyticsAndScoringProof(unittest.TestCase):
    def test_dated_filters_invalid_rows_and_sorts_stably(self) -> None:
        raw = [
            None, "bad", {"ts": 10, "row_id": 5}, {"ts": "10", "row_id": "a"},
            {"ts": math.nan, "row_id": "n"}, {"ts": math.inf, "row_id": "i"}, {"ts": -math.inf, "row_id": "ni"},
            {"ts": 20, "row_id": "b"}, {"ts": 20, "row_id": "a"}, {"ts": 10.5, "row_id": "c"},
        ]
        got = core_status._dated(iter(raw))
        self.assertEqual([(r["ts"], r["row_id"]) for r in got], [(10.5, "c"), (20, "a"), (20, "b")])
        self.assertEqual(learner._dated(raw), got)

    def test_signals_covers_every_event_branch_and_edge_case(self) -> None:
        queued: dict[tuple[object, object, object], dict[str, object]] = {}
        self.assertEqual(list(core_status._signals({"event": "gate_finding", "data": "bad"}, queued)), [])

        # gate_finding: valid fingerprint + valid reason, plus empty fingerprint + unknown reason
        fp = "dup-finding"
        sig_gf = list(core_status._signals(make_row(1, "gate_finding", fingerprint=fp, reason="proof"), queued))
        self.assertEqual(sig_gf, [
            ("repeat_findings", hashlib.sha256(fp.encode()).hexdigest(), "Fix the recurring finding", ()),
            ("bug_classes", "proof", "Fix proof failures", ()),
        ])
        self.assertEqual(list(core_status._signals(make_row(2, "gate_finding", fingerprint="", reason="other"), queued)), [])

        # attempt_ended: wasted statuses + slow threshold (exact SLOW vs below SLOW vs non-numeric)
        self.assertEqual(
            list(core_status._signals(make_row(3, "attempt_ended", ts=1000, status="cut", started=400), queued)),
            [("wasted_builds", "cut", "Prevent wasted builds", ()), ("slow_steps", "build", "Shorten slow builds", ())],
        )
        self.assertEqual(
            list(core_status._signals(make_row(4, "attempt_ended", ts=1000, status="ok", started=401), queued)),
            [],
        )
        self.assertEqual(
            list(core_status._signals(make_row(5, "attempt_ended", ts=1000, status="superseded", started="bad"), queued)),
            [("wasted_builds", "superseded", "Prevent wasted builds", ())],
        )

        # start_deferred: runner.py, coupled cell, bool ref rejected, non-dict ignored
        overlaps = [
            "bad",
            {"ref": True, "path": "coordinator/bin/runner.py"},
            {"ref": 12, "path": "coordinator/bin/runner.py"},
            {"ref": 15, "path": "coupled cell Gate x Drive"},
        ]
        self.assertEqual(
            list(core_status._signals(make_row(6, "start_deferred", overlaps=overlaps), queued)),
            [
                ("slow_steps", "blocked:12", "Land #12 first", ()),
                ("slow_steps", "runner", "Split runner.py", ()),
                ("slow_steps", "blocked:15", "Land #15 first", ()),
                ("slow_steps", "function_locks", "Review function locks for coupled-cell deferrals", ()),
            ],
        )

        # stack_base_unreadable
        self.assertEqual(
            list(core_status._signals(make_row(7, "stack_base_unreadable"), queued)),
            [("slow_steps", "stacking", "Restore stacking on readable bases", ())],
        )

        # merged: pairwise co-change coupling deduplicated & sorted
        merged_sigs = list(core_status._signals(make_row(8, "merged", files=["b.py", "", None, "a.py", "a.py", "c.py"]), queued))
        self.assertEqual(len(merged_sigs), 3)
        self.assertEqual(merged_sigs[0][0], "co_change_coupling")
        self.assertEqual(merged_sigs[0][1], hashlib.sha256(repr(("a.py", "b.py")).encode()).hexdigest())
        self.assertEqual(list(core_status._signals(make_row(9, "merged", files=["only.py"]), queued)), [])

        # gate_queued -> launched wait >= 300s vs < 300s
        q1 = {**make_row(10, "gate_queued", ts=100), "kind": "gate", "pr": 5, "head": "abc"}
        l1 = {**make_row(11, "launched", ts=399), "kind": "gate", "pr": 5, "head": "abc"}
        self.assertEqual(list(core_status._signals(q1, queued)), [])
        self.assertEqual(list(core_status._signals(l1, queued)), [])
        q2 = {**make_row(12, "gate_queued", ts=500), "kind": "gate", "pr": 6, "head": "def"}
        l2 = {**make_row(13, "launched", ts=800), "kind": "gate", "pr": 6, "head": "def"}
        self.assertEqual(list(core_status._signals(q2, queued)), [])
        self.assertEqual(
            list(core_status._signals(l2, queued)),
            [("slow_steps", "review_slots", "Reduce the wait for review slots", ("12",))],
        )

    def test_groups_and_deep_window_thresholds_and_baseline(self) -> None:
        end = 10 * core_status.DAY
        rows = [
            make_row(1, "gate_finding", ts=end - 2 * core_status.DAY, fingerprint="single"),
            make_row(2, "gate_finding", ts=end - 2 * core_status.DAY, fingerprint="dup"),
            make_row(3, "gate_finding", ts=end - 10, fingerprint="dup"),
            make_row(4, "merged", ts=end - 100, files=["x.py", "y.py"]),
            make_row(5, "merged", ts=end - 50, files=["y.py", "x.py"]),
            make_row(6, "merged", ts=end - 50, files=["z.py", "w.py"]),
            make_row(7, "attempt_ended", ts=end - 3 * core_status.DAY, status="failed"),
            make_row(8, "attempt_ended", ts=end - 7 * core_status.DAY, status="cut"),  # exactly at window start -> excluded
            make_row(9, "attempt_ended", ts=end + 1, status="cut"),  # after end -> excluded
            {"row_id": "10", "event": "stack_base_unreadable", "ts": end - 5, "data": {}},  # no repo/ticket
        ]
        got = core_status.deep(rows, days=7, end=end)
        self.assertEqual(got, learner.deep(rows, days=7, end=end))
        by_query = {f["query"]: f for f in got}
        self.assertEqual(set(by_query), {"repeat_findings", "co_change_coupling", "wasted_builds", "slow_steps"})
        self.assertEqual(by_query["repeat_findings"]["predicted"]["baseline"], 1)
        self.assertEqual(by_query["repeat_findings"]["predicted"]["change"], -1)
        self.assertEqual(by_query["co_change_coupling"]["evidence"], ["4", "5"])
        self.assertEqual(by_query["wasted_builds"]["predicted"]["baseline"], 0)
        self.assertEqual(by_query["wasted_builds"]["predicted"]["change"], 0)
        self.assertEqual(by_query["slow_steps"]["frees"], [])
        self.assertEqual(core_status.deep([]), [])

    def test_score_deep_findings_and_tick_lever_predictions(self) -> None:
        # Deep findings mode
        preds = core_status.deep([make_row(1, "attempt_ended", ts=100, status="failed"),
                                  make_row(2, "attempt_ended", ts=100, status="failed")])
        pending = core_status.score(preds, [make_row(3, "attempt_ended", ts=200, status="failed")])
        self.assertIsNone(pending[0]["checked"])
        met = core_status.score(preds, [make_row(3, "attempt_ended", ts=200, status="failed"),
                                        make_row(4, "merged", ts=100 + core_status.DAY)])
        self.assertEqual(met[0]["checked"], {"count": 1, "change": -1, "met": True})
        missed = core_status.score(preds, [make_row(3, "attempt_ended", ts=200, status="failed"),
                                           make_row(4, "attempt_ended", ts=300, status="failed"),
                                           make_row(5, "merged", ts=100 + core_status.DAY)])
        self.assertEqual(missed[0]["checked"], {"count": 2, "change": 0, "met": False})
        self.assertEqual(learner.score(preds, [make_row(3, "attempt_ended", ts=200, status="failed"),
                                               make_row(4, "merged", ts=100 + core_status.DAY)]), met)

        # Top-lever dict mode (accepts generator/sequence ticks)
        lever = {"version": 1, "query": "top_lever", "predicted": {"boundary": 1800, "idle": 3, "change": -2}}
        self.assertIsNone(core_status.score(lever, [])["checked"])
        self.assertIsNone(core_status.score(lever, [(5400, [make_cap(1)])])["checked"])
        self.assertIsNone(core_status.score(lever, [(3600, [])])["checked"])
        good = core_status.score(lever, iter([(3600, [make_cap(1), make_wait("o/r#1", [])])]))
        self.assertEqual(good["checked"], {"count": 1, "change": -2, "met": True})
        short = core_status.score(lever, [(3600, [make_cap(2), make_wait("o/r#1", [])])])
        self.assertEqual(short["checked"], {"count": 2, "change": -1, "met": False})


class CoreStatusLeversLivenessAssessAndReportProof(unittest.TestCase):
    def test_idle_while_blocked_edges(self) -> None:
        self.assertIsNone(core_status.idle_while_blocked([]))
        self.assertEqual(core_status.idle_while_blocked([make_cap(3)]), 0)
        self.assertEqual(core_status.idle_while_blocked([make_cap(-2), make_wait("o/r#1", [])]), 0)
        self.assertEqual(core_status.idle_while_blocked([make_cap(4), make_wait("o/r#1", [])]), 4)

    def test_levers_grouping_filtering_tiebreak_and_kinds(self) -> None:
        # Guard rails: <2 ticks, non-adjacent, idle <= 0, before not blocked
        w_before = make_wait("o/r#1", [{"reason": "load", "blockers": []}], rid="wb")
        self.assertIsNone(core_status.levers([(1800, [w_before, make_cap(2)])]))
        self.assertIsNone(core_status.levers([(1800, [w_before, make_cap(2)]), (5400, [w_before, make_cap(2)])]))
        self.assertIsNone(core_status.levers([(1800, [w_before, make_cap(2)]), (3600, [w_before, make_cap(0)])]))
        self.assertIsNone(core_status.levers([(1800, [make_cap(2)]), (3600, [w_before, make_cap(2)])]))

        # review_queue without blocker -> review_slots, plus fallback subject on load/stacking
        ticks_rs = [
            (1800, [w_before, make_cap(2, "c0")]),
            (3600, [make_wait("o/r#2", [{"reason": "review_queue", "blockers": []}], rid="w2"), make_cap(2, "c1")]),
        ]
        top_rs = core_status.levers(ticks_rs)
        self.assertIsNotNone(top_rs)
        assert top_rs is not None
        self.assertEqual(top_rs["predicted"]["kind"], "review_slots")
        self.assertEqual(top_rs["lever"], "Review available review slots for o/r#2")
        self.assertEqual(top_rs["evidence"], ["c0", "c1", "w2", "wb"])
        self.assertEqual(learner.levers(ticks_rs), top_rs)

        # coupled_cell, function_claim (dedup+sort), closed_dependencies skipped, multi-blocker skipped, hold wins over dependent
        w_closed = make_wait("o/r#3", [{"reason": "dependency", "blockers": ["#9"]}], rid="w3", closed_dependencies={"o/r#9": 100})
        w_multi = make_wait("o/r#4", [{"reason": "dependency", "blockers": ["#8", "#9"]}], rid="w4")
        w_fn1 = make_wait("o/r#5", [{"reason": "function_claim", "file": "a.py", "functions": ["z", "a", "a"], "blockers": ["#7"]}], rid="w5")
        w_fn2 = make_wait("o/r#6", [{"reason": "function_claim", "file": "a.py", "functions": ["a", "z"], "blockers": ["#7"]}], rid="w6")
        w_hold = make_wait("o/r#9", [{"reason": "dependency", "blockers": [], "hold": True}], rid="w9")
        w_dep_on_hold = make_wait("o/r#10", [{"reason": "dependency", "blockers": ["#9"]}], rid="w10")
        ticks_mix = [(1800, [w_before, make_cap(1, "c0")]), (3600, [w_closed, w_multi, w_fn1, w_fn2, w_hold, w_dep_on_hold, make_cap(1, "c1")])]
        top_mix = core_status.levers(ticks_mix)
        assert top_mix is not None
        self.assertEqual(top_mix["predicted"]["kind"], "function_claim")
        self.assertEqual(top_mix["lever"], "Review function claims on a.py::a,z #7")
        self.assertEqual(top_mix["frees"], ["o/r#5", "o/r#6"])
        self.assertEqual(top_mix["predicted"]["change"], -1)  # capped by idle=1

        # No eligible groups -> None
        self.assertIsNone(core_status.levers([(1800, [w_before, make_cap(2)]), (3600, [w_closed, w_multi, make_cap(2)])]))

    def test_liveness_and_assess_full_flow(self) -> None:
        ready = lambda ref: {"version": 1, "query": "ready", "evidence": ["r"], "lever": None, "frees": [ref], "predicted": {}, "checked": None}
        start = lambda ref: {"version": 1, "query": "start", "evidence": ["s"], "lever": None, "frees": [ref], "predicted": {}, "checked": None}
        ticks = [
            (1800, [ready("Owner/Repo#1"), ready("Owner/Repo#2"), ready("Owner/Repo#3")]),
            (3600, [start("owner/repo#3")]),
            (5400, [make_wait("owner/repo#1", [{"reason": "dependency", "blockers": ["#9"]}]),
                    make_wait("owner/repo#2", [{"reason": "unknown", "blockers": []}])]),
        ]
        liv = core_status.liveness(ticks)
        self.assertEqual(learner.liveness(ticks), liv)
        self.assertEqual([e["ticket"] for e in liv["late"]], ["Owner/Repo#1", "Owner/Repo#2"])
        self.assertEqual(liv["violations"], 1)  # #1 explained, #2 unknown

        # _assess combines current + new top_lever + scored prior top_lever + liveness without mutating current
        w = make_wait("o/r#1", [{"reason": "load", "blockers": []}], rid="w1")
        prev_top = {"version": 1, "query": "top_lever", "evidence": ["w1"], "lever": "Review overflow capacity for o/r#1",
                    "frees": ["o/r#1"], "predicted": {"metric": "idle_while_blocked", "change": -1, "idle": 2, "boundary": 3600, "kind": "load", "subject": "o/r#1"}, "checked": None}
        cur_list = [w, make_cap(1, "c2")]
        assess_ticks = [
            (1800, [ready("o/r#9")]),
            (3600, [w, make_cap(2, "c1"), prev_top]),
            (5400, cur_list),
        ]
        res = core_status._assess(assess_ticks)
        self.assertEqual(len(cur_list), 2)  # input not mutated
        self.assertEqual([f["query"] for f in res], ["wait", "idle_capacity", "top_lever", "top_lever", "liveness"])
        scored_prev = [f for f in res if f["query"] == "top_lever" and f["checked"] is not None]
        self.assertEqual(scored_prev[0]["checked"], {"count": 1, "change": -1, "met": True})
        self.assertEqual(res[-1]["frees"], ["o/r#9"])
        self.assertEqual(learner._assess(assess_ticks), res)

    def test_format_morning_report_edges_and_learner_parity(self) -> None:
        empty = core_status.format_morning_report("2026-12-05", [], {"enforced": [], "pr_rounds": {}, "wasted": 0})
        for needle in ("# Morning Harness Trace Report — 2026-12-05", "- None", "- Merged PRs: none", "- Tickets filed: none",
                       "Shyam=0 vs checks=0 (unknown=0)", "Miss-to-fix time: n/a (n=0)", "Review rounds per PR: 0.00",
                       "Wasted runs: 0", "## Unreadable Sources\n- none"):
            self.assertIn(needle, empty)
        self.assertEqual(learner.morning_report([], "2026-12-05"), empty)

        lessons = [
            {"category": "incident", "title": f"Inc {i}", "caught_by": ("shyam" if i == 1 else "check" if i == 2 else "unknown"),
             "enforcement": "hook" if i == 1 else None, "evidence": ["e1", "e2", "e3", "e4"],
             "first_ts": 1000.0, "fix_ts": (1600.0 if i == 1 else 2800.0 if i == 2 else 900.0 if i == 3 else None)}
            for i in range(1, 7)
        ]
        metrics = {"enforced": [f"o/r#{i}" for i in range(1, 13)], "pr_rounds": {("o/r", 1): 4, ("o/r", 2): 2}, "wasted": 3}
        rep = core_status.format_morning_report("2026-12-05", lessons, metrics, unreadable=("src: denied",), filed=("MO-10", "MO-11"))
        self.assertIn("(+2 more)", rep)
        self.assertIn("Inc 5", rep)
        self.assertNotIn("Inc 6", rep)
        self.assertIn("evidence=e1, e2, e3)", rep)
        self.assertNotIn("e4", rep)
        self.assertIn("enforcement=none", rep)
        self.assertIn("Incidents found: Shyam=1 vs checks=1 (unknown=4)", rep)
        self.assertIn("Miss-to-fix time: 20.0 min (n=2)", rep)  # even median of [10.0, 30.0]; fix_ts < first_ts skipped
        self.assertIn("Review rounds per PR: 3.00", rep)
        self.assertIn("- src: denied", rep)
        self.assertIn("- Tickets filed: MO-10, MO-11", rep)
        self.assertEqual(learner.morning_report([], "2026-12-05", lessons=lessons, unreadable=("src: denied",), filed=("MO-10", "MO-11")).splitlines()[:9],
                         rep.splitlines()[:9])


if __name__ == "__main__":
    unittest.main()
