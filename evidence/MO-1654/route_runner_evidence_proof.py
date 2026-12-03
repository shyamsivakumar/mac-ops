import json
import os
import unittest
from unittest.mock import patch

from tests import test_early_end_signal_proof as fixture


class RunnerEvidenceTest(unittest.TestCase):
    def setUp(self):
        case = self.case = fixture.EarlyEndSignalProof()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.config = case.db.parent / "tickets.json"
        env = patch.dict(os.environ, COORDQ_TICKETS_CONFIG=str(self.config),
                         COORD_JOURNAL_DIR=str(case.db.parent), COORD_INBOX_HOOK="off")
        env.start()
        self.addCleanup(env.stop)

    def test_flag_on_uses_snapshot_and_leaves_completion_rows_intact(self):
        from orb_dispatch import LiveRunner

        case, route = self.case, fixture.route
        case.completed("early", 30, observed=240)
        case.completed("commit", 30, ref="changed")
        case.completed("missing", 30, ref="missing")
        case.completed("bad-clock", 30, started_at="invalid")
        case.git("update-ref", "HEAD", case.new_head)
        case.con.execute("UPDATE orchestration_v2_projection_runs SET payload_json = "
                         "json_set(payload_json, '$.modelSelection.model', 'recorded') WHERE run_id = 'attempt-0'")
        case.con.commit()
        start, end = case.rows[:2]
        end["data"]["cost_usd"] = 4
        with patch.object(route.journal.time, "time", return_value=end["ts"]):
            for head, cost in ((None, 2), ("a" * 40, 90), (None, "invalid")):
                self.assertTrue(route.journal.emit("job_ended", "test", job_id=start["attempt"], head=head, outcome="finished", cost_usd=cost))
        saved = list(route.journal.recent_rows(end["ts"]))
        case.rows.extend(saved)
        self.config.write_text(json.dumps({"RUNNER_PORT": True}))
        why, readings = {}, []

        def record_read(port, **options):
            readings.extend(read(port, **options))
            return readings

        read = LiveRunner.read
        with patch.object(route, "_first_run_checkpoints", side_effect=AssertionError("legacy read")), \
                patch.object(LiveRunner, "read", autospec=True, side_effect=record_read):
            self.assertEqual(case.pick("early", "commit"), "commit")
            readings.clear()
            case.pick("early", why=why)
        self.assertEqual(len(saved), 3)
        self.assertEqual(saved, list(route.journal.recent_rows(end["ts"])))
        self.assertEqual([(r["head_before"], r["head_after"]) for r in readings],
                         [(case.base, case.base), (case.base, case.new_head), (None, None), (None, None)])
        self.assertEqual((readings[0]["models"], why["cost_usd"], why["early_ends"]), (["recorded"], 2, 1))
        print("4 attempts, 3 persisted job_ended rows, 0 lost or duplicated by Route reads")

    def test_flag_off_keeps_checkpoint_and_cost_behavior(self):
        from orb_dispatch import LiveRunner

        self.case.completed("early", 30)
        self.case.rows[1]["data"]["cost_usd"] = 4
        for settings in ({}, {"RUNNER_PORT": False}, {"RUNNER_PORT": "true"}):
            self.config.write_text(json.dumps(settings))
            why = {}
            with patch.object(LiveRunner, "read", side_effect=AssertionError("runner read")):
                self.case.pick("early", why=why)
            self.assertEqual((why["early_ends"], why["completed"], why["cost_usd"]), (1, 0, 4))
