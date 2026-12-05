import argparse
import gzip
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
HILLCLIMB = ROOT / "coordinator/evals/hillclimb"
if str(HILLCLIMB) not in sys.path:
    sys.path.insert(0, str(HILLCLIMB))

from coordinator.bin import learner
import daily3

EV = ROOT / "evidence/MO-1911"


class DailyTraceLearnerTests(unittest.TestCase):
    def test_correction_is_not_an_incident(self):
        rows = [{"row_id": "c1", "ts": "2026-12-04T12:00:00Z", "role": "user", "text": "Why not use the existing report?"}]
        lessons = learner.daily_lessons(rows, "2026-12-04")
        self.assertEqual([x["category"] for x in lessons], ["correction"])
        report = learner.morning_report(rows, "2026-12-04")
        self.assertIn("Incidents found: Shyam=0 vs checks=0", report)

    def test_2026_12_04_replay_yields_all_seed_lessons_and_four_trends(self):
        rows = [json.loads(line) for line in (EV / "traces-2026-12-04-v2.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        by_id = {x["id"]: x for x in learner.daily_lessons(iter(rows), "2026-12-04")}
        for key, det in (("enqueue-bug-pattas", "shyam"), ("gate-cache-deadlock", "check"), ("review-over-3:shyamsivakumar/alpha-agent#715", "check"), ("partial-pr-closes-issue", "check"), ("lane-merged-held-pr", "unknown"), ("stale-busy-markers", "unknown")):
            self.assertIn(key, by_id)
            self.assertEqual(by_id[key]["caught_by"], det)
            self.assertTrue(by_id[key]["enforceable"] and by_id[key]["evidence"])
        self.assertGreaterEqual(by_id["review-over-3:shyamsivakumar/alpha-agent#715"]["rounds"], 10)
        report = learner.morning_report(iter(rows), "2026-12-04", unreadable=("amp: permission denied",), filed=("MO-1912",))
        for needle in ("## Top 5 Lessons", "shyamsivakumar/mac-ops#1805", "MO-1912", "Incidents found: Shyam=1 vs checks=3 (unknown=2)", "Miss-to-fix time: 218.4 min (n=1)", "Review rounds per PR: 14.00", "Wasted runs: 2", "amp: permission denied"):
            self.assertIn(needle, report)

    def test_causal_edge_cases_overflow_and_bad_input(self):
        for bad_day in ("2026-02-30", "bad", None, 20261204):
            with self.assertRaises(ValueError):
                learner.daily_lessons([], bad_day)
        self.assertEqual(learner.daily_lessons([None, "bad", {"ts": 10**400}, {"ts": True}, {"ts": float("nan")}, {"ts": "nope"}], "2026-12-04"), [])
        for case in json.loads((EV / "causal-cases.json").read_text(encoding="utf-8")):
            with self.subTest(case=case["name"]):
                by_id = {x["id"]: x for x in learner.daily_lessons(case["rows"], "2026-12-04")}
                for k, want in case["present"].items():
                    self.assertIn(k, by_id)
                    for field, val in want.items():
                        self.assertEqual(by_id[k][field], val)
                for k in case["absent"]:
                    self.assertNotIn(k, by_id)
                rep = learner.morning_report(case["rows"], "2026-12-04")
                for needle in case["report_in"]:
                    self.assertIn(needle, rep)

    def test_daily3_collects_files_once_handles_unreadable_partial_fail_dry_run_and_off_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            jdir = base / "journal"
            jdir.mkdir()
            (jdir / "events-2026-12.jsonl").write_text(
                (EV / "traces-2026-12-04-v2.jsonl").read_text(encoding="utf-8") + "{corrupt\n",
                encoding="utf-8",
            )
            seshi = base / "seshi"
            sdir = seshi / "owners/me/sessions/s1"
            sdir.mkdir(parents=True)
            (sdir / "metadata.json").write_text(json.dumps({"session_id": "s1", "native_session_id": "codex-dup", "updated_at": "2026-12-04T10:00:00Z", "source": "codex"}))
            with gzip.open(sdir / "trace.1.json.gz", "wt", encoding="utf-8") as gz:
                json.dump({"events": [{"role": "tool_call", "timestamp": "2026-12-04T10:01:00Z", "text": "gh pr list token=sk-secret1234567890abcd"}]}, gz)
            codex_dir = base / "codex"
            codex_dir.mkdir()
            (codex_dir / "codex-dup.jsonl").write_text(json.dumps({"timestamp": "2026-12-04T10:01:00Z", "role": "tool_call", "text": "sleep 30"}) + "\n")
            sources = {"journal": jdir, "seshi": seshi, "codex": codex_dir, "amp": base / "missing-amp"}
            ledger, report_path = base / "filed.jsonl", base / "morning-report-2026-12-04-v2.md"

            # Dry run writes nothing
            calls = []
            rc_dry, rep_dry, _, _ = daily3.run_daily_learner("2026-12-04", sources=sources, report_path=report_path, ledger_path=ledger, opener=lambda *a: calls.append(a), config={}, dry_run=True)
            self.assertEqual((rc_dry, calls, ledger.exists(), report_path.exists()), (0, [], False, False))
            self.assertNotIn("sk-secret1234567890abcd", rep_dry)
            self.assertIn("amp: missing", rep_dry)

            # Partial failure on one lesson still files all others and does not mark failed one filed
            failed_once = {"done": False}
            opened = []
            def flaky_opener(repo, title, body, labels):
                self.assertNotIn("sk-secret1234567890abcd", body)
                if not failed_once["done"] and "[gate-cache-deadlock]" in title:
                    failed_once["done"] = True
                    raise RuntimeError("transient network error")
                opened.append(title)
                return f"opened:{len(opened)}"

            rc1, rep1, lessons1, filed1 = daily3.run_daily_learner("2026-12-04", sources=sources, report_path=report_path, ledger_path=ledger, opener=flaky_opener, config={})
            enforceable = [x["id"] for x in lessons1 if x["enforceable"]]
            self.assertEqual(rc1, 1)
            self.assertTrue(report_path.is_file())
            self.assertIn("amp: missing", report_path.read_text(encoding="utf-8"))
            self.assertIn("ticket-open(gate-cache-deadlock)", rep1)
            self.assertEqual(len(filed1), len(enforceable) - 1)
            self.assertNotIn("rule-sleep-loop", [x["id"] for x in lessons1])  # codex-dup deduplicated against seshi

            # Second run retries ONLY the previously failed lesson and never double-files
            rc2, _, _, filed2 = daily3.run_daily_learner("2026-12-04", sources=sources, report_path=report_path, ledger_path=ledger, opener=flaky_opener, config={})
            self.assertEqual((rc2, filed2), (0, ["gate-cache-deadlock"]))

            # Third run files ZERO tickets
            rc3, _, _, filed3 = daily3.run_daily_learner("2026-12-04", sources=sources, report_path=report_path, ledger_path=ledger, opener=flaky_opener, config={})
            self.assertEqual((rc3, filed3), (0, []))
            self.assertEqual(len(opened), len(enforceable))

            # Off switch disables cleanly via config or env
            out = io.StringIO()
            with redirect_stdout(out):
                rc_off, rep_off, l_off, f_off = daily3.run_daily_learner("2026-12-04", sources=sources, report_path=base / "off.md", ledger_path=ledger, opener=flaky_opener, config={"dailyTraceLearner": "off"})
            self.assertEqual((rc_off, rep_off, l_off, f_off, (base / "off.md").exists()), (0, "", [], [], False))
            with mock.patch.dict(os.environ, {"DAILY_TRACE_LEARNER": "off"}), redirect_stdout(io.StringIO()):
                self.assertEqual(daily3.run_daily_learner("2026-12-04", sources=sources, config={})[0], 0)

            # Scheduled cmd_post with learn=True triggers run_daily_learner
            decisions = base / "decisions.json"
            decisions.write_text(json.dumps({"items": []}))
            with mock.patch.object(daily3, "DECISIONS", decisions), mock.patch.object(daily3, "GUESSES", base / "g.jsonl"), mock.patch.object(daily3, "BURST", base / "b.jsonl"), mock.patch.object(daily3, "run_daily_learner", return_value=(0, "ok", [], [])) as run_mock, redirect_stdout(io.StringIO()):
                self.assertEqual(daily3.cmd_post(argparse.Namespace(n=3, learn=True)), 0)
            run_mock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
