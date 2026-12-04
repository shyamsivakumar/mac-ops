import unittest

from coordinator.bin import learner


def row(number, event, ts=100, **data):
    return {"row_id": str(number), "event": event, "ts": ts, "repo": "owner/repo", "ticket": number, "data": data}


class LearnerDeepTest(unittest.TestCase):
    def test_multiple_queries_and_window(self):
        rows = [row(1, "gate_finding", reason="logic", fingerprint="same"),
                row(2, "gate_finding", reason="logic", fingerprint="same"),
                row(3, "attempt_ended", status="failed"),
                row(4, "start_deferred", overlaps=[{"ref": 9, "path": "coordinator/bin/runner.py"}]),
                row(5, "merged", files=["a.py", "b.py"]), row(6, "merged", files=["b.py", "a.py"]),
                row(7, "attempt_ended", ts=100 - 7 * learner.DAY, status="cut"),
                row(8, "start_deferred", overlaps=9), {"ts": "bad"}, None,
                dict(row(9, "gate_queued"), kind="gate", pr=10, head="rev"),
                dict(row(10, "launched", ts=701), kind="gate", pr=10, head="rev")]
        findings = learner.deep(reversed(rows))
        self.assertEqual({item["query"] for item in findings},
                         {"repeat_findings", "bug_classes", "slow_steps", "wasted_builds", "co_change_coupling"})
        repeat = next(item for item in findings if item["query"] == "repeat_findings")
        self.assertEqual((repeat["evidence"], repeat["frees"]), (["1", "2"], ["owner/repo#1", "owner/repo#2"]))
        review = next(item for item in findings if item["predicted"]["metric"][-1] == "review_slots")
        self.assertEqual(set(review["evidence"]), {"9", "10"})
        self.assertFalse({"7", "8"} & {key for item in findings for key in item["evidence"]})

    def test_predicted_drop_stays_pending_until_next_window_closes(self):
        rows = [row(1, "attempt_ended", status="failed"), row(2, "attempt_ended", status="failed")]
        predictions = learner.deep(rows)
        future = row(3, "attempt_ended", ts=101, status="failed")
        close = row(4, "merged", ts=100 + learner.DAY)
        self.assertIsNone(learner.score(predictions, [future])[0]["checked"])
        self.assertEqual(learner.score(predictions, [future, close])[0]["checked"],
                         {"met": True, "count": 1, "change": -1})
        self.assertFalse(learner.score(predictions, [future, dict(future, row_id="5"), close])[0]["checked"]["met"])
