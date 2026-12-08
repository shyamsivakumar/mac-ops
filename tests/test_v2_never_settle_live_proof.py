"""v2 never settles a live thread (2026-12-07: reap tried to settle three running Fable design climbs)."""
import json
import sys
import unittest
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "coordinator/v2"))
import tick  # noqa: E402

TID = "mcp:launch:" + "a" * 64


def run_settle(thread_state):
    calls = []

    def t3(tool, args):
        calls.append(tool)
        if tool == "t3_thread_read":
            return 0, json.dumps({"thread": thread_state})
        return 0, "{}"

    action = tick.Action("t3_settle", TID, "settle", {"thread": TID, "run_id": "r1"})
    res = tick._execute_action(action, now=0.0, jstate=None, route_state=None, in_tick_prov=Counter(), failed_keys=set(),
                               gh=lambda argv: (0, ""), t3=t3, sync_board=lambda *a: False, append_batch=lambda rows: None)
    return res, calls


class NeverSettleLive(unittest.TestCase):
    def test_running_waiting_or_active_threads_are_not_settled(self):
        for state in ({"status": "running"}, {"status": "waiting"}, {"status": "completed", "activeRunId": "run:1"}):
            with self.subTest(state=state):
                res, calls = run_settle(state)
                self.assertNotIn("t3_thread_organize", calls)
                self.assertIn("skipped: thread is live", res.output)

    def test_finished_thread_is_settled(self):
        res, calls = run_settle({"status": "completed"})
        self.assertIn("t3_thread_organize", calls)
        self.assertTrue(res.ok)


if __name__ == "__main__":
    unittest.main()
