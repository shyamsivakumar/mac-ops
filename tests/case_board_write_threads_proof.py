"""Two lane-worker threads publishing to one board must not share a temporary file (cards were lost)."""
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "coordinator/overnight"), str(ROOT / "coordinator/bin")]
import alarms  # noqa: E402


class BoardWriteThreads(unittest.TestCase):
    def test_concurrent_thread_writes_use_distinct_temporaries(self):
        with tempfile.TemporaryDirectory() as tmp:
            board = Path(tmp, "decisions.json")
            board.write_text('{"items": []}')
            names, gate, real_write = [], threading.Barrier(2), Path.write_text

            def slow_write(self, text, *a, **k):
                if str(self).endswith(".tmp"):
                    names.append(self.name)
                    gate.wait(timeout=5)  # both writers hold their temporary at the same moment
                return real_write(self, text, *a, **k)

            with mock.patch.object(Path, "write_text", slow_write):
                results = []
                workers = [threading.Thread(target=lambda n=n: results.append(
                    alarms.write_board(board, {"items": [{"id": f"card-{n}"}]}))) for n in (1, 2)]
                for w in workers: w.start()
                for w in workers: w.join(10)
            self.assertEqual(len(set(names)), 2, names)
            self.assertEqual(results, [True, True])
            self.assertEqual(sorted(p.name for p in Path(tmp).glob("*.tmp")), [])
            self.assertIn(json.loads(board.read_text())["items"][0]["id"], ("card-1", "card-2"))


if __name__ == "__main__":
    unittest.main()
