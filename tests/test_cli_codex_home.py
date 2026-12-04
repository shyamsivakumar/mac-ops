"""The CLI runner lets codex write its own state in the isolated home (CODEX_HOME) and nowhere else outside the
scratch dir; without it codex exits with 'failed to initialize in-process app-server client: Operation not permitted'
(#1660 live acceptance, 2026-12-04)."""
import sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "coordinator/bin"))
import cli_runner  # noqa: E402


class CodexHome(unittest.TestCase):
    def test_sandbox_allows_writes_to_the_isolated_codex_home_only(self):
        profile = cli_runner.sandbox("/tmp/scratch", "/tmp/isohome")[2]
        self.assertIn('(subpath "/private/tmp/isohome/.codex")', profile.replace('"/tmp/isohome/.codex"', '"/private/tmp/isohome/.codex"'))
        self.assertNotIn('(allow file-write* (subpath "/private/tmp/isohome"))', profile)

    def test_runner_sets_codex_home(self):
        src = (Path(cli_runner.__file__)).read_text()
        self.assertIn('CODEX_HOME=str(self.home / ".codex")', src)


if __name__ == "__main__":
    unittest.main()
