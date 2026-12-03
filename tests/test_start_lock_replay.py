import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts.start_lock_replay import GIT, replay, run

class StartLockReplayTests(unittest.TestCase):
    def test_git_conflict_disjoint_test_regression(self):
        def run_fixture(root, *args, **kwargs):
            return run(root, *(args[3:] if args[0] == "/usr/bin/sandbox-exec" else args), **kwargs)
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp, patch("scripts.start_lock_replay.run", run_fixture):
            root = Path(tmp).resolve() / "repo"
            (root / "tests").mkdir(parents=True)
            run(root, *GIT, "init", "--template=")
            for name in ("left", "right", "extra", "tests/__init__.py"):
                (root / name).write_text("0\n")
            (root / "tests/test_behavior.py").write_text(
                "from pathlib import Path\nimport unittest\nclass Behavior(unittest.TestCase):\n    def test_either_side_alone(self):\n"
                "        self.assertNotEqual(Path('left').read_text() + Path('right').read_text(), '1\\n1\\n')\n")
            run(root, *GIT, "add", ".")
            run(root, *GIT, "commit", "-m", "baseline")
            base = run(root, *GIT, "rev-parse", "HEAD").stdout.strip()
            def commit_patch(order, path, value):
                run(root, *GIT, "reset", "--hard", base)
                (root / path).write_text(value + "\n")
                if path == "right":
                    (root / "tests/test_smoke.py").write_text("from unittest import TestCase\nclass Smoke(TestCase):\n    def test_smoke(self):\n        pass\n")
                run(root, *GIT, "add", ".")
                run(root, *GIT, "commit", "-m", path)
                return (order, order + 10, run(root, *GIT, "rev-parse", "HEAD").stdout.strip(), base)
            blocker = commit_patch(1, "left", "1")
            for path, value, want in (("left", "2", "conflict: Git"), ("extra", "1", "none"),
                                      ("right", "1", "conflict: unittest")):
                self.assertEqual(replay(root, commit_patch(0, path, value), blocker), want, path)
