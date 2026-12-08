"""A runner thread with no final reply that has not moved for 30 minutes reads as failed, not running forever.

2026-12-06: runner jobs for JAR#85, TNR#169 and AT#714 never started (one user message, no reply) and AT#761 stopped
without a final message; each read `running` for hours to days and held a builder slot.
"""
import json
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "coordinator/tools"))
import orb_dispatch  # noqa: E402


def export(updated, replies=0, final=None):
    msgs = [{"role": "user", "content": [{"type": "text", "text": "do the ticket"}]}]
    msgs += [{"role": "assistant", "content": [{"type": "text", "text": "working"}]} for _ in range(replies)]
    if final:
        msgs.append({"role": "assistant", "content": [{"type": "text", "text": final}], "state": {"type": "complete"}})
    return {"messages": msgs, "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(updated))}


class RunnerStaleThread(unittest.TestCase):
    def read(self, data):
        with patch.object(orb_dispatch, "_run", return_value=json.dumps(data)), \
             patch.object(orb_dispatch, "final_text", side_effect=lambda e: ""):
            return orb_dispatch.transcript("T-1")

    def test_never_started_thread_older_than_30_min_is_failed(self):
        r = self.read(export(time.time() - 3 * 3600))
        self.assertEqual(r["state"], "failed")
        self.assertIn("never started", r["text"])

    def test_stopped_thread_with_replies_but_no_final_is_failed(self):
        r = self.read(export(time.time() - 40 * 60, replies=29))
        self.assertEqual(r["state"], "failed")
        self.assertIn("stopped", r["text"])

    def test_fresh_thread_without_final_is_still_running(self):
        self.assertEqual(self.read(export(time.time() - 5 * 60))["state"], "running")

    def test_unreadable_timestamp_stays_running(self):
        self.assertEqual(self.read({"messages": [], "updatedAt": "garbage"})["state"], "running")


if __name__ == "__main__":
    unittest.main()
