import argparse
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
HILLCLIMB = ROOT / "coordinator/evals/hillclimb"
if str(HILLCLIMB) not in sys.path:
    sys.path.insert(0, str(HILLCLIMB))

import daily3


class Daily3PostTests(unittest.TestCase):
    def test_post_returns_zero_when_nothing_to_ask_without_marking_posted(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            decisions = base / "decisions.json"
            decisions.write_text(json.dumps({"items": []}))
            guesses = base / "daily3_guesses.jsonl"
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.object(daily3, "DECISIONS", decisions), \
                    mock.patch.object(daily3, "GUESSES", guesses), \
                    mock.patch.object(daily3, "BURST", base / "burst_queue.jsonl"), \
                    mock.patch.object(daily3, "LABELS", base / "labels.jsonl"), \
                    redirect_stdout(out), redirect_stderr(err):
                rc = daily3.cmd_post(argparse.Namespace(n=3))
            self.assertEqual(rc, 0, msg=f"stdout={out.getvalue()!r} stderr={err.getvalue()!r}")
            self.assertIn("nothing to ask", out.getvalue())
            self.assertFalse(guesses.exists())

    def test_post_returns_nonzero_when_card_publish_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            decisions = base / "decisions.json"
            decisions.write_text(json.dumps({"items": [{
                "id": "q1",
                "kind": "ask",
                "title": "Ship fix now?",
                "options": [{"label": "yes", "recommended": True}, {"label": "no"}],
            }]}))
            guesses = base / "daily3_guesses.jsonl"
            fake_alarms = SimpleNamespace(route_update=lambda *a, **k: "failed")
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.object(daily3, "DECISIONS", decisions), \
                    mock.patch.object(daily3, "GUESSES", guesses), \
                    mock.patch.object(daily3, "BURST", base / "burst_queue.jsonl"), \
                    mock.patch.object(daily3, "LABELS", base / "labels.jsonl"), \
                    mock.patch.object(daily3, "alarms_module", return_value=fake_alarms), \
                    redirect_stdout(out), redirect_stderr(err):
                rc = daily3.cmd_post(argparse.Namespace(n=3))
            self.assertEqual(rc, 1)
            rows = [json.loads(line) for line in guesses.read_text().splitlines() if line.strip()]
            self.assertFalse(any("posted" in r for r in rows))


if __name__ == "__main__":
    unittest.main()
