import json, unittest
from pathlib import Path
from coordinator.bin import learner

FIXTURE = Path(__file__).resolve().parents[1] / "evidence/MO-1911/traces-2026-12-04.jsonl"

class DailyTraceLearnerTests(unittest.TestCase):
    def test_2026_12_04_replay_yields_all_seed_lessons_and_four_trends(self):
        rows = [json.loads(line) for line in FIXTURE.read_text(encoding="utf-8").splitlines() if line.strip()]
        lessons = learner.daily_lessons(iter(rows), "2026-12-04")
        by_id = {item["id"]: item for item in lessons}
        for key in ("enqueue-bug-pattas", "gate-cache-deadlock", "review-over-3:shyamsivakumar/alpha-agent#715", "partial-pr-closes-issue", "lane-merged-held-pr", "stale-busy-markers"):
            self.assertIn(key, by_id)
            self.assertTrue(by_id[key]["enforceable"] and by_id[key]["evidence"])
        self.assertEqual(by_id["enqueue-bug-pattas"]["caught_by"], "shyam")
        self.assertGreaterEqual(by_id["review-over-3:shyamsivakumar/alpha-agent#715"]["rounds"], 10)
        self.assertTrue({"incident", "review_over_3_rounds", "rule_broken", "wasted_run", "correction", "human_relay_delay"} <= {item["category"] for item in lessons})
        report = learner.morning_report(iter(rows), "2026-12-04", unreadable=("amp: permission denied",), filed=("MO-1912",))
        for needle in ("## Top 5 Lessons", "## Enforced Yesterday", "MO-1912", "Incidents found: Shyam=", "Miss-to-fix time:", "Review rounds per PR:", "Wasted runs:", "amp: permission denied"):
            self.assertIn(needle, report)

    def test_failure_paths_bad_input_state_change_and_multi_value(self):
        for bad_day in ("2026-02-30", "bad", None, 20261204):
            with self.assertRaises(ValueError):
                learner.daily_lessons([], bad_day)
        ts = 1796360000.0
        rows = [None, "bad", {"ts": True}, {"ts": float("nan")}, {"ts": "not-a-date"}, {"ts": ts - 90000, "event": "dead_run_reported"}, {"row_id": "m1", "ts": ts + 10, "event": "merged", "repo": "o/r", "pr": 2, "data": {"path": "lane"}}, {"row_id": "h1", "ts": ts + 1, "event": "merge_held", "repo": "o/r", "pr": 2, "data": {"reason": "head moved"}}, {"row_id": "p1", "ts": ts + 2, "event": "partial_merged", "repo": "o/r", "pr": 3, "ticket": 9, "data": {}}, {"row_id": "c1", "ts": ts + 5, "event": "ticket_closed", "repo": "o/r", "pr": 3, "ticket": 9, "data": {}}, *({"row_id": f"v{i}", "ts": ts + 20 + i, "event": "gate_verdict", "repo": "o/b", "pr": 8, "data": {}} for i in range(4)), {"row_id": "b1", "ts": ts + 30, "event": "merged", "repo": "o/r", "pr": True, "ticket": False, "data": {}}]
        by_id = {item["id"]: item for item in learner.daily_lessons(rows, "2026-12-04")}
        self.assertNotIn("lane-merged-held-pr", by_id)
        self.assertIn("partial-pr-closes-issue", by_id)
        self.assertEqual(by_id["review-over-3:o/b#8"]["rounds"], 4)
        empty = learner.morning_report([], "2026-12-04", unreadable=("codex: unreadable", "t3: timeout"))
        for needle in ("codex: unreadable", "t3: timeout", "Miss-to-fix time: n/a"):
            self.assertIn(needle, empty)
