from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tests import BIN

with patch.object(sys, "path", [str(BIN), *sys.path]):
    import tick_health


class SelftestAttribution(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-b", "test-base")
        self.runner = self.repo / "coordinator/overnight/overnight"
        self.runner.parent.mkdir(parents=True)
        self.green = self.commit("print('PASS board')\n")

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", str(self.repo), "-c", "user.name=Fixture",
             "-c", "user.email=fixture@example.test", *args],
            text=True, stderr=subprocess.PIPE, timeout=15,
        ).strip()

    def commit(self, script):
        self.runner.write_text(script)
        self.git("add", str(self.runner))
        self.git("commit", "--allow-empty", "-m", "fixture revision")
        return self.git("rev-parse", "HEAD")

    def blame(self, head):
        return tick_health.attribute_selftest_failure(self.repo, self.green, head, "FAIL board: regression")

    def test_blames_first_failure_despite_a_newer_merge(self):
        failed = "print('FAIL board: regression')\nraise SystemExit(1)\n"
        self.git("switch", "-c", "seed-regression")
        self.commit(failed)
        self.git("switch", "test-base")
        self.git("merge", "--no-ff", "seed-regression")
        culprit = self.git("rev-parse", "HEAD")
        self.git("switch", "-c", "unrelated")
        (self.repo / "unrelated.txt").write_text("later unrelated change\n")
        self.git("add", "unrelated.txt")
        self.commit(failed)
        self.git("switch", "test-base")
        self.git("merge", "--no-ff", "unrelated")
        self.assertEqual(self.blame(self.git("rev-parse", "HEAD")), culprit)

    def test_refuses_bad_input_overlong_chain_and_unreadable_outcomes(self):
        self.assertIsNone(self.blame("--all"))
        self.assertIsNone(self.blame(self.commit("print('FAIL board: unrelated sandbox failure')\nraise SystemExit(1)\n")))
        self.assertIsNone(self.blame(self.commit("print('PASS board')\nprint('FAIL board: ambiguous')\n")))
        self.assertIsNone(self.blame(self.commit("print('PASS board')\n")))
        self.assertIsNone(self.blame(self.commit("print('PASS board')\n")))
        self.assertIsNone(self.blame(self.commit("print('FAIL board: too old')\nraise SystemExit(1)\n")))

    def test_replay_cannot_write_outside_scratch(self):
        marker = self.root / "external"
        head = self.commit(
            f"from pathlib import Path\nPath({str(marker)!r}).touch()\n"
            "print('FAIL board: forged after external write')\nraise SystemExit(1)\n",
        )
        self.assertIsNone(self.blame(head))
        self.assertFalse(marker.exists())
