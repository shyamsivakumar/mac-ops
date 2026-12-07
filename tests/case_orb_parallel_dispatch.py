import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "coordinator" / "bin"
sys.path.insert(0, str(ROOT / "coordinator" / "overnight"))
sys.path.insert(0, str(BIN))
import coordinator.overnight.lane_driver as lane


def load_coordq():
    loader = importlib.machinery.SourceFileLoader("coordq_orb_parallel", str(BIN / "coordq"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class OrbParallelDispatchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"COORDQ_DIR": self.temp.name, "ORB_DISPATCH": "1",
                                            "ORB_REPOS": "strategy-replay-workbench,mac-ops,CineJar",
                                            "COORDINATOR_MODELS": str(ROOT / "tests" / "fixtures" / "models_routing.json")})
        self.env.start()
        self.q = load_coordq()
        # Placement is dynamic since #1496 (slots and load); these cases test Amp behaviour, so pin it to Amp.
        self.pin = patch.object(self.q.orb_bridge, "eligible", side_effect=lambda project, *a, **k: self.q.orb_bridge.place(project, 10 ** 6, 0.0) == "amp"); self.pin.start(); self.addCleanup(self.pin.stop)

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def write_config(self, **values):
        Path(self.temp.name, "config.json").write_text(json.dumps(values))

    def test_missing_capacity_defaults_high_for_orb_jobs(self):
        self.write_config(cap=999)
        self.assertEqual((self.q.cap(), self.q.review_max()), (999, 999))
        self.write_config()
        self.assertEqual((self.q.cap(), self.q.review_max()), (999, 999))

    def test_local_defaults_and_explicit_review_limits_are_unchanged(self):
        self.write_config(cap=6)
        self.assertEqual(self.q.cap(), 6)
        self.assertEqual(self.q.review_max(), 999)
        self.write_config(cap=999, reviewMax=2)
        self.assertEqual(self.q.review_max(), 2)
        with patch.dict(os.environ, {"ORB_DISPATCH": "0"}):
            self.write_config(cap=999)
            self.assertEqual(self.q.review_max(), 3)

    def test_orb_repository_does_not_consult_local_live_threads(self):
        cfg = {"strategy-replay-workbench": {"projectId": "orb"}}
        with patch.object(lane, "CFG", cfg), patch.object(lane, "t3", side_effect=AssertionError("local list read")):
            self.assertEqual(lane.busy("strategy-replay-workbench"), "")

    def test_mac_ops_and_ios_keep_one_live_local_lane(self):
        for repo in ("mac-ops", "CineJar"):
            with self.subTest(repo=repo), patch.object(lane, "CFG", {repo: {"projectId": repo}}), \
                    patch.object(lane, "t3", return_value={"threads": [{"title": "local builder"}]}) as read:
                self.assertEqual(lane.busy(repo), "live: local builder")
                read.assert_called_once()


if __name__ == "__main__":
    unittest.main()
