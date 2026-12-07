"""Only the Harness tab builds mac-ops (Shyam, 2026-11-30): `coordq start` refuses other build launches."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COORDQ = ROOT / "coordinator" / "bin" / "coordq"
MO = "mcp:a55b7217-1c6b-462c-806f-81c1b9604f33"
OTHER = "mcp:other-project"


class HarnessOnlyBuilds(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        config = json.loads((ROOT / "coordinator" / "config" / "tickets.json").read_text())
        config["repos"]["o/other"] = {"key": "OT", "projectId": OTHER}
        self.config = Path(self.tmp.name) / "tickets.json"
        self.config.write_text(json.dumps(config))

    def start(self, project, task_type, harness=False):
        env = {**os.environ, "COORDQ_DIR": self.tmp.name, "COORDQ_TICKETS_CONFIG": str(self.config),
               "COORDINATOR_MODELS": str(ROOT / "tests" / "fixtures" / "models_routing.json"),
               "COORDQ_RULES": str(ROOT / "coordinator" / "config" / "AGENT-RULES.md"),
               "COORD_JOURNAL_DIR": str(Path(self.tmp.name) / "journal"), "COORDQ_T3MCP": "/usr/bin/false"}
        env.pop("COORD_HARNESS", None)
        if harness:
            env["COORD_HARNESS"] = "1"
        args = {"projectId": project, "title": "MO-1 build", "taskType": task_type, "message": "build",
                "clientRequestId": f"t-{project}-{task_type}-{harness}"}
        done = subprocess.run([sys.executable, str(COORDQ), "start", json.dumps(args)], env=env,
                              capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        return done.returncode, done.stdout + done.stderr

    def test_a_build_or_continue_into_mac_ops_is_refused(self):
        for task_type in ("standard", "worker", "fix"):
            code, out = self.start(MO, task_type)
            self.assertNotEqual(code, 0, task_type)
            self.assertIn("built only by the Harness tab", out, task_type)

    def test_a_direct_coordq_launch_into_mac_ops_is_refused_too(self):
        # `coordq t3 t3_thread_launch` and dispatch reach t3_call without `coordq start`.
        env = {**os.environ, "COORDQ_DIR": self.tmp.name, "COORDQ_TICKETS_CONFIG": str(self.config),
               "COORDINATOR_MODELS": str(ROOT / "tests" / "fixtures" / "models_routing.json"),
               "COORD_JOURNAL_DIR": str(Path(self.tmp.name) / "journal"), "COORDQ_T3MCP": "/usr/bin/false"}
        env.pop("COORD_HARNESS", None)
        env.pop("ORB_DISPATCH", None)
        for project, task_type, refused in ((MO, "worker", True), (MO, "review", False), (OTHER, "worker", False)):
            args = {"projectId": project, "title": "x", "taskType": task_type, "message": "x"}
            done = subprocess.run([sys.executable, str(COORDQ), "t3", "t3_thread_launch", json.dumps(args)], env=env,
                                  capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
            self.assertEqual("built only by the Harness tab" in done.stdout + done.stderr, refused, (project, task_type))

    def test_queued_dispatch_through_call_is_refused_before_task_type_is_stripped(self):
        import importlib.util
        from importlib.machinery import SourceFileLoader
        from unittest.mock import patch
        env = {"COORDQ_DIR": self.tmp.name, "COORDQ_TICKETS_CONFIG": str(self.config),
               "COORDINATOR_MODELS": str(ROOT / "tests" / "fixtures" / "models_routing.json"),
               "COORD_JOURNAL_DIR": str(Path(self.tmp.name) / "journal")}
        with patch.dict(os.environ, env):
            os.environ.pop("COORD_HARNESS", None)
            loader = SourceFileLoader("coordq_ho", str(COORDQ))
            spec = importlib.util.spec_from_loader("coordq_ho", loader)
            q = importlib.util.module_from_spec(spec)
            loader.exec_module(q)
            with patch.object(q, "t3_call", return_value=(0, "{}")) as sent:
                code, out = q.call("t3_thread_launch", {"projectId": MO, "title": "x", "taskType": "worker",
                                                        "modelSelection": {"instanceId": "router", "model": "task/standard"},
                                                        "message": "x"}, rules="rules")
        self.assertEqual(code, 1)
        self.assertIn("built only by the Harness tab", out)
        sent.assert_not_called()

    def test_the_harness_tab_may_build_mac_ops(self):
        code, out = self.start(MO, "standard", harness=True)
        self.assertNotIn("built only by the Harness tab", out)

    def test_a_review_of_mac_ops_and_a_build_elsewhere_are_not_refused(self):
        for project, task_type in ((MO, "review"), (OTHER, "standard")):
            code, out = self.start(project, task_type)
            self.assertNotIn("built only by the Harness tab", out, (project, task_type))


if __name__ == "__main__":
    unittest.main()
