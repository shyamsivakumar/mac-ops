import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

COORDQ = Path(__file__).resolve().parents[1] / "coordinator" / "bin" / "coordq"


class BoardT3Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.queue = self.root / "queue"
        self.queue.mkdir()
        (self.queue / "dispatch-receipts.json").write_text(json.dumps({"ticket:o/r#7:a2": "T-live"}))
        (self.queue / "orb-projects.json").write_text(json.dumps({"T-live": {"projectId": "p1", "title": "o/r#7 build"}}))
        self.calls = self.root / "calls.jsonl"
        t3 = self.root / "t3mcp"
        t3.write_text(
            "#!/bin/sh\n"
            f"printf '%s %s\\n' \"$2\" \"$(cat)\" >> {self.calls}\n"
            "case \"$2\" in\n"
            "  t3_thread_list) echo '{\"threads\":[{\"threadId\":\"t3-1\",\"title\":\"local\"}],\"total\":1}' ;;\n"
            "  t3_thread_send) echo '{\"ok\":true}' ;;\n"
            "  *) echo 'thread not found' >&2; exit 3 ;;\n"
            "esac\n")
        t3.chmod(0o755)
        amp = self.root / "amp"
        amp.write_text("#!/bin/sh\necho '{\"messages\":[]}'\n")
        amp.chmod(0o755)
        self.env = {**os.environ, "COORDQ_DIR": str(self.queue), "COORDQ_T3MCP": str(t3), "AMP_BIN": str(amp)}
        self.env.pop("ORB_DISPATCH", None)

    def run_t3(self, tool, args, **env):
        return subprocess.run([sys.executable, str(COORDQ), "t3", tool, json.dumps(args)],
                              capture_output=True, text=True, env={**self.env, **env}, stdin=subprocess.DEVNULL, timeout=60)

    def test_list_shows_live_orb_runs_without_orb_env(self):
        out = self.run_t3("t3_thread_list", {"allProjects": True})
        self.assertEqual(out.returncode, 0, out.stderr)
        data = json.loads(out.stdout)
        self.assertEqual([t["threadId"] for t in data["threads"]], ["T-live", "t3-1"])
        self.assertEqual(data["total"], 2)

    def test_orb_read_never_calls_t3(self):
        out = self.run_t3("t3_thread_read", {"threadId": "T-live"})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout)["thread"]["status"], "running")
        self.assertFalse(self.calls.exists())

    def test_other_tools_pass_through_even_with_orb_env(self):
        out = self.run_t3("t3_thread_send", {"threadId": "t3-1", "message": "hi"}, ORB_DISPATCH="1")
        self.assertEqual((out.returncode, json.loads(out.stdout)), (0, {"ok": True}))
        self.assertIn("t3_thread_send", self.calls.read_text())

    def test_errors_keep_exit_code_and_stderr(self):
        out = self.run_t3("t3_thread_interrupt", {"threadId": "T-live"})
        self.assertEqual(out.returncode, 3)
        self.assertEqual((out.stdout, out.stderr.strip()), ("", "thread not found"))


if __name__ == "__main__":
    unittest.main()
