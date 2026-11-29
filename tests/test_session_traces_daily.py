import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DAILY_SH = ROOT / "scripts/session-traces/daily.sh"


class SessionTracesDailyPathTests(unittest.TestCase):
    def _run_daily(self, home: Path, state: Path, coord: Path):
        env = {
            "HOME": str(home),
            "MAC_OPS_STATE": str(state),
            "COORD_DIR": str(coord),
            "PATH": "/usr/bin:/bin",
        }
        return subprocess.run(
            ["/bin/sh", str(DAILY_SH), "2026-11-28"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_finds_t3mcp_in_home_local_bin(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            local_bin = home / ".local/bin"
            local_bin.mkdir(parents=True)
            marker = base / "t3mcp.called"
            stub = local_bin / "t3mcp"
            stub.write_text(
                "#!/bin/sh\n"
                f"echo \"$*\" >> {marker}\n"
                "echo '{\"threads\": []}'\n"
            )
            stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
            state = base / "state"
            coord = base / "coord"
            coord.mkdir()

            res = self._run_daily(home, state, coord)
            logs = sorted((state / "session-evals/logs").glob("daily-*.log"))
            log_text = logs[-1].read_text() if logs else ""
            self.assertEqual(res.returncode, 0, msg=f"stderr={res.stderr!r} log={log_text!r}")
            self.assertTrue(marker.is_file(), "stub t3mcp in $HOME/.local/bin was not called")
            self.assertTrue((coord / "session-eval-2026-11-28.md").is_file())
            self.assertTrue((coord / "session-eval-2026-11-28.json").is_file())

    def test_missing_t3mcp_fails_nonzero_and_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            home.mkdir()
            state = base / "state"
            coord = base / "coord"
            coord.mkdir()

            res = self._run_daily(home, state, coord)
            self.assertNotEqual(res.returncode, 0)
            logs = sorted((state / "session-evals/logs").glob("daily-*.log"))
            self.assertTrue(logs)
            self.assertIn("FileNotFoundError", logs[-1].read_text())


if __name__ == "__main__":
    unittest.main()
