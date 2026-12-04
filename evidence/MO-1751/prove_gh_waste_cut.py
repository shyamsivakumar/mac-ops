import json
import os
import select
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
BIN = ROOT / "coordinator" / "bin"
sys.path.insert(0, str(BIN))
import gh_gateway

PULL = ["gh", "api", "repos/example/project/pulls/7"]


class GitHubUsageProof(unittest.TestCase):
    def test_gateway_keeps_caller_and_attributes_each_page(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "usage.jsonl"
            with patch.object(gh_gateway, "USAGE_LOG", log):
                gh_gateway.record(PULL, count=2, caller_name="fixture-gateway")
            rows = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0], rows[1])
            self.assertEqual(rows[0]["caller"], "fixture-gateway")
            self.assertEqual(rows[0]["pid"], os.getpid())
            self.assertTrue(rows[0]["parent_command"])
            self.assertEqual(rows[0]["cwd"], os.getcwd())
            self.assertEqual(rows[0]["route"], "repos/*/*/pulls/*")

    def test_shim_names_unnamed_python_and_leaves_arguments_out(self):
        self._check_shim_caller("fixture_burner.py")

    def test_shim_names_extensionless_watcher(self):
        self._check_shim_caller("coord-watch")

    def _check_shim_caller(self, program):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            shim = root / "gh"
            shim.write_text((ROOT / "coordinator/shim/gh").read_text().replace("@REAL_GH@", "/usr/bin/true"))
            shim.chmod(0o755)
            writer = root / "gh_gateway.py"
            writer.write_text(
                "import os, runpy, sys\n"
                f"sys.path.insert(0, {str(BIN)!r})\n"
                "try:\n"
                f"    runpy.run_path({str(BIN / 'gh_gateway.py')!r}, run_name='__main__')\n"
                "finally:\n"
                "    os.write(int(os.environ['FIXTURE_SIGNAL_FD']), b'x')\n"
            )
            app = root / program
            app.write_text(
                "import os, subprocess, sys\n"
                "print(os.getpid(), flush=True)\n"
                "subprocess.run(['./gh', 'api', 'user', '-H', sys.argv[1]], "
                "pass_fds=(int(os.environ['FIXTURE_SIGNAL_FD']),), check=True)\n"
            )
            read_fd, write_fd = os.pipe()
            log = root / "usage.jsonl"
            try:
                env = {"PATH": os.defpath, "FIXTURE_SIGNAL_FD": str(write_fd),
                       "COORDINATOR_GH_USAGE_LOG": str(log)}
                result = subprocess.run([sys.executable, str(app), "Authorization: fixture-only"],
                                        cwd=root, env=env, pass_fds=(write_fd,), capture_output=True,
                                        text=True, check=True, timeout=10)
                self.assertTrue(select.select([read_fd], [], [], 10)[0], "shim logger did not complete")
                self.assertEqual(os.read(read_fd, 1), b"x")
            finally:
                os.close(read_fd)
                os.close(write_fd)
            row = json.loads(log.read_text())
            self.assertEqual(row["pid"], int(result.stdout))
            self.assertEqual(row["caller"], app.name)
            self.assertIn(app.name, row["parent_command"])
            self.assertEqual(row["cwd"], str(root))
            self.assertEqual(row["via"], "shim")
            self.assertNotIn("fixture-only", log.read_text())

    def test_public_priority_uses_the_merge_journal(self):
        now = 120
        head = "a" * 40
        merge = {"event": "merged", "actor": "lane", "repo": "example/project", "pr": 7,
                 "head": head, "ts": now - 1}
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "usage.jsonl"
            with patch.object(gh_gateway, "USAGE_LOG", log), \
                 patch.object(gh_gateway.journal, "recent_rows", return_value=[merge]):
                log.write_text(json.dumps({"caller": "lane_driver", "route": "repos/*/*/pulls/*", "ts": now - 3}))
                with patch.object(gh_gateway, "caller", return_value="lane_driver"), \
                     patch.object(gh_gateway.time, "time", return_value=now):
                    self.assertEqual(gh_gateway.priority(PULL), 1)


if __name__ == "__main__":
    unittest.main()
