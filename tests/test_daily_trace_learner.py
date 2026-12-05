import json, unittest
from pathlib import Path
from coordinator.bin import learner
EV = Path(__file__).resolve().parents[1] / "evidence/MO-1911"

class DailyTraceLearnerTests(unittest.TestCase):
    def test_2026_12_04_replay_yields_all_seed_lessons_and_four_trends(self):
        rows = [json.loads(line) for line in (EV / "traces-2026-12-04.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        by_id = {x["id"]: x for x in learner.daily_lessons(iter(rows), "2026-12-04")}
        for key, det in (("enqueue-bug-pattas", "shyam"), ("gate-cache-deadlock", "check"), ("review-over-3:shyamsivakumar/alpha-agent#715", "check"), ("partial-pr-closes-issue", "check"), ("lane-merged-held-pr", "unknown"), ("stale-busy-markers", "unknown")):
            self.assertIn(key, by_id); self.assertEqual(by_id[key]["caught_by"], det); self.assertTrue(by_id[key]["enforceable"] and by_id[key]["evidence"])
        self.assertGreaterEqual(by_id["review-over-3:shyamsivakumar/alpha-agent#715"]["rounds"], 10)
        report = learner.morning_report(iter(rows), "2026-12-04", unreadable=("amp: permission denied",), filed=("MO-1912",))
        for needle in ("## Top 5 Lessons", "shyamsivakumar/mac-ops#1805", "MO-1912", "Incidents found: Shyam=1 vs checks=3 (unknown=2)", "Miss-to-fix time: 218.4 min (n=1)", "Review rounds per PR: 14.00", "Wasted runs: 2", "amp: permission denied"):
            self.assertIn(needle, report)
    def test_causal_edge_cases_overflow_and_bad_input(self):
        for bad_day in ("2026-02-30", "bad", None, 20261204):
            with self.assertRaises(ValueError): learner.daily_lessons([], bad_day)
        self.assertEqual(learner.daily_lessons([None, "bad", {"ts": 10**400}, {"ts": True}, {"ts": float("nan")}, {"ts": "nope"}], "2026-12-04"), [])
        for case in json.loads((EV / "causal-cases.json").read_text(encoding="utf-8")):
            with self.subTest(case=case["name"]):
                by_id = {x["id"]: x for x in learner.daily_lessons(case["rows"], "2026-12-04")}
                for k, want in case["present"].items():
                    self.assertIn(k, by_id)
                    for field, val in want.items(): self.assertEqual(by_id[k][field], val)
                for k in case["absent"]: self.assertNotIn(k, by_id)
                rep = learner.morning_report(case["rows"], "2026-12-04")
                for needle in case["report_in"]: self.assertIn(needle, rep)
