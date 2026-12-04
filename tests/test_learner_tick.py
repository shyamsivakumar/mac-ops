import unittest
from coordinator.bin import learner


class FastLearnerTest(unittest.TestCase):
    def test_wait_reason(self):
        cases = {
            "overlaps #1620 on runner.py": ("file_claim", "file", "runner.py"),
            "claims: runner.py::run,stop held by worker (owner/repo#4)": ("function_claim", "functions", ["run", "stop"]),
            "overlaps #1620 on coupled cell Gate x Drive": ("coupled_cell", "cell", "Gate x Drive"),
            "text blockers: owner/repo#9 is open": ("dependency", "blockers", ["owner/repo#9"]),
            "open pull request #20 already references this issue": ("review_queue", "blockers", ["#20"]),
            "maxBuilders=6 reached (6 live or queued builders)": ("load", "blockers", []),
            "unexpected format": ("unknown", "blockers", []),
        }
        for text, (kind, field, value) in cases.items():
            with self.subTest(text=text):
                result = learner.wait_reason(text)
                self.assertEqual((result["reason"], result[field]), (kind, value))

    def test_replay_clears_a_started_ticket_and_preserves_all_overlaps(self):
        row = {"ts": 1700, "repo": "owner/repo", "ticket": 1, "row_id": "journal:1"}
        rows = [{**row, "event": "start_deferred", "data": {"overlaps": [
            {"ref": 3, "path": "runner.py"}, {"ref": 2, "path": "claims.py::live"}]}},
            {**row, "event": "builder_capacity", "data": {"max": 6, "live": 4}},
            {**row, "event": "ticket_started", "ts": 1900, "data": {}}]
        first, second = learner.replay(rows, 1800, 3600)
        wait, capacity = first[1]
        self.assertEqual([r["blockers"] for r in wait["predicted"]["reasons"]], [["#3"], ["#2"]])
        self.assertEqual(wait["evidence"], ["journal:1"])
        self.assertEqual(capacity["predicted"]["idle"], 2)
        self.assertEqual(second, (3600, []))
