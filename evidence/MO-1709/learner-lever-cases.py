import unittest

from coordinator.bin import learner


class LearnerLeverTest(unittest.TestCase):
    def test_two_adjacent_observations_and_next_tick_score(self):
        rows = [{"event": "builder_capacity", "ts": t - 1,
                 "data": {"max": 6, "live": 4 if t < 5400 else 5}} for t in (1800, 3600, 5400)]
        for ts in (1798, 3598, 5398):
            rows += [{"event": "refused", "ts": ts, "repo": "owner/repo", "ticket": n,
                      "data": {"reason": "overlaps #9 on runner.py"}} for n in (1, 2)]
        ticks = learner.replay(rows, 1800, 5400)
        self.assertIsNone(learner.levers(ticks[:1]))
        self.assertIsNone(learner.levers(ticks[::2]))
        top = learner.levers(ticks[:2])
        self.assertEqual(top["frees"], ["owner/repo#1", "owner/repo#2"])
        self.assertEqual(top["lever"], "Split the whole-file claim on runner.py #9")
        self.assertEqual(learner.score(top, ticks)["checked"], {"count": 1, "change": -1, "met": False})
        self.assertIsNone(learner.score(top, [(5400, [])])["checked"])

    def test_liveness_counts_only_observed_ready_tickets_and_clears_a_start(self):
        row = {"ts": 1700, "event": "enqueued", "repo": "owner/repo", "ticket": 1, "kind": "build", "data": {}}
        ticks = learner.replay([row], 1800, 5400)
        self.assertEqual(learner.liveness(ticks)["violations"], 1)
        self.assertEqual(learner.liveness(learner.replay([row, dict(row, ts=5000, event="launched")],
                                                        1800, 5400))["violations"], 0)
