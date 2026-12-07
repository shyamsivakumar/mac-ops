import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "coordinator/bin"))
import learner

REPLAY_OUTPUT_THAT_FILED_2181 = (
    "EXPLAINED #719 pattas_pwr_sell_half discord:1578073937080885370\n"
    "    post:       SELL HALF PWR Dec 18 $690 Call\n"
    "    production: refused unconsumed_text\n"
    "    replay:     enqueued close"
)


def lesson_ids(role, text):
    row = {"row_id": "r1", "ts": "2026-12-06T18:30:00Z", "event": "trace_message", "data": {"role": role, "text": text}}
    return [x["id"] for x in learner.daily_lessons([row], "2026-12-06")]


class EnqueueBugPattasTests(unittest.TestCase):
    def test_recorded_incident_report_is_caught(self):
        trace = ROOT / "evidence/MO-1911/traces-2026-12-04-v2.jsonl"
        rows = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertIn("enqueue-bug-pattas", [x["id"] for x in learner.daily_lessons(rows, "2026-12-04")])
        self.assertIn("enqueue-bug-pattas", lesson_ids("assistant", REPLAY_OUTPUT_THAT_FILED_2181))

    def test_tool_output_is_not_an_incident_report(self):
        for role in ("tool_result", "toolResult"):
            with self.subTest(role=role):
                self.assertNotIn("enqueue-bug-pattas", lesson_ids(role, REPLAY_OUTPUT_THAT_FILED_2181))


if __name__ == "__main__":
    unittest.main()
