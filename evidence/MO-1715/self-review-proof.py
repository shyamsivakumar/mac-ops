import unittest

from coordinator.bin import learner
from tests.test_learner_deep import row


class LearnerReviewProof(unittest.TestCase):
    def test_zero_baseline_scores_a_recurrence_or_a_quiet_day(self):
        end = 5 * learner.DAY
        previous = learner.deep(
            [row(1, "attempt_ended", ts=end - 2 * learner.DAY, status="failed")], end=end)
        self.assertEqual(previous[0]["predicted"]["baseline"], 0)
        recurrence = row(2, "attempt_ended", ts=end + learner.DAY, status="failed")
        self.assertEqual(learner.score(previous, [recurrence])[0]["checked"],
                         {"count": 1, "change": 1, "met": False})
        quiet = row(3, "merged", ts=end + learner.DAY)
        self.assertEqual(learner.score(previous, [quiet])[0]["checked"],
                         {"count": 0, "change": 0, "met": True})

    def test_function_locks_count_a_wait_without_counting_an_admission(self):
        admission = row(1, "cell_rule_shadow", new="allow")
        self.assertEqual(learner.deep([admission]), [])
        wait = row(2, "start_deferred", overlaps=[{"ref": 9, "path": "coupled cell Gate x Drive"}])
        findings = learner.deep([admission, wait])
        item = next(f for f in findings if f["predicted"]["metric"][-1] == "function_locks")
        self.assertEqual((item["evidence"], item["frees"]), (["2"], ["owner/repo#2"]))


if __name__ == "__main__":
    unittest.main()
