"""A build the Harness tab queues is launched when the dispatch service drains it later (it was dropped:
dispatch.log 2026-12-02 12:27:55 'DROPPED #19772 after 3 attempts: refused: ... built only by the Harness tab').
Launches nobody marked as the harness's are still refused."""
import importlib.machinery, importlib.util, json, os, tempfile, threading, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("coordq_harness_drain", str(ROOT / "coordinator/bin/coordq"))
spec = importlib.util.spec_from_loader("coordq_harness_drain", loader)
coordq = importlib.util.module_from_spec(spec)
loader.exec_module(coordq)
ARGS = {"projectId": "mcp:harness-proj", "taskType": "standard", "title": "MO-1 x", "message": "m"}


class HarnessQueuedLaunch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        json.dump({"repos": {"o/mac-ops": {"projectId": "mcp:harness-proj", "builtBy": "harness"}}}, tmp); tmp.close()
        self.cfg = mock.patch.object(coordq, "TICKETS_CONFIG", tmp.name); self.cfg.start()
        self.env = mock.patch.dict(os.environ, {}, clear=False); self.env.start(); os.environ.pop("COORD_HARNESS", None)

    def tearDown(self):
        self.env.stop(); self.cfg.stop()

    def test_unmarked_build_is_refused_at_drain(self):
        self.assertIn("built only by the Harness tab", coordq.harness_only_refusal(ARGS) or "")

    def test_harness_marked_item_launches_at_drain_without_the_env(self):
        coordq._HARNESS_LAUNCH.on = True
        try:
            self.assertIsNone(coordq.harness_only_refusal(ARGS))
        finally:
            coordq._HARNESS_LAUNCH.on = False

    def test_the_mark_is_per_thread(self):
        coordq._HARNESS_LAUNCH.on = True
        seen = []
        t = threading.Thread(target=lambda: seen.append(coordq.harness_only_refusal(ARGS)))
        t.start(); t.join()
        coordq._HARNESS_LAUNCH.on = False
        self.assertIn("built only by the Harness tab", seen[0] or "")

    def test_queue_item_records_the_harness_mark(self):
        self.assertIn('"harness": os.environ.get("COORD_HARNESS") == "1"', (ROOT / "coordinator/bin/coordq").read_text())


if __name__ == "__main__":
    unittest.main()
