from subprocess import TimeoutExpired
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts.start_lock_replay import GIT, landings, replay, run

class StartLockReplayTests(unittest.TestCase):
    def test_git_conflict_disjoint_test_regression(self):
        bad_base = []

        def run_fixture(root, *args, **kwargs):
            if bad_base and "ls-tree" in args:
                args = tuple("refs/missing" if arg == "HEAD^" else arg for arg in args)
            return run(root, *(args[3:] if args[0] == "/usr/bin/sandbox-exec" else args), **kwargs)
        with tempfile.TemporaryDirectory() as tmp, patch("scripts.start_lock_replay.run", run_fixture):
            root = Path(tmp).resolve() / "repo"
            (root / "tests").mkdir(parents=True)
            run(root, *GIT, "init", "--template=")
            for name in ("left", "right", "extra", "tests/__init__.py"):
                (root / name).write_text("0\n")
            (root / "tests/test_behavior.py").write_text(
                "from pathlib import Path\nimport unittest\nclass Behavior(unittest.TestCase):\n    def test_either_side_alone(self):\n"
                "        self.assertNotEqual(Path('left').read_text() + Path('right').read_text(), '1\\n1\\n')\n"
                "        self.assertNotEqual(Path('right').read_text(), 'red\\n')\n")
            overnight = root / "coordinator/overnight/overnight"
            overnight.parent.mkdir(parents=True)
            overnight.write_text("""from pathlib import Path
from sys import argv, exit

assert argv[1:] == ["selftest"]
extra = Path("extra").read_text().strip()
if extra == "malformed":
    print("no check result")
    exit(0)
if extra == "partial":
    print("PASS interaction")
    print("FAIL broken row")
    exit(0)
broken = extra == "control" or (extra == "standalone" and Path("left").read_text().strip() == "1")
print("FAIL interaction: combined fixture" if broken else "PASS interaction")
exit(int(broken))
""")
            run(root, *GIT, "add", ".")
            run(root, *GIT, "commit", "-m", "baseline")
            base = run(root, *GIT, "rev-parse", "HEAD").stdout.strip()

            def commit_patch(order, path, value):
                run(root, *GIT, "reset", "--hard", base)
                (root / path).write_text(value + "\n")
                if path == "right":
                    (root / "tests/test_smoke.py").write_text(
                        "from unittest import TestCase\nclass Smoke(TestCase):\n    def test_smoke(self):\n        pass\n")
                if value == "missing-runner":
                    overnight.unlink()
                run(root, *GIT, "add", ".")
                run(root, *GIT, "commit", "-m", path)
                return (order, order + 10, run(root, *GIT, "rev-parse", "HEAD").stdout.strip(), base)

            blocker = commit_patch(1, "left", "1")
            cases = (("left", "2", "conflict: Git"), ("extra", "1", "none"),
                     ("right", "1", "conflict: unittest"), ("right", "red", "unknown: unittest control failed"),
                     ("extra", "standalone", "conflict: overnight selftest"),
                     ("extra", "control", "unknown: overnight selftest control failed"),
                     ("extra", "malformed", "unknown: overnight selftest incomplete"),
                     ("extra", "partial", "unknown: overnight selftest incomplete"),
                     ("extra", "missing-runner", "unknown: overnight selftest incomplete"))
            for path, value, want in cases:
                with self.subTest(path=path, value=value):
                    self.assertEqual(replay(root, commit_patch(0, path, value), blocker), want)

            bad_base.append(True)
            self.assertEqual(replay(root, commit_patch(0, "extra", "missing-runner"), blocker),
                             "unknown: Git or test unavailable")
            bad_base.clear()

            refused = commit_patch(0, "extra", "1")
            with patch("scripts.start_lock_replay.test_tree", side_effect=TimeoutExpired("unittest", 90)):
                self.assertEqual(replay(root, refused, blocker), "unknown: Git or test timed out")

            self.assertEqual(replay(root, None, blocker), "unknown: missing, ambiguous or shared landing")
            with patch("scripts.start_lock_replay.transplant", return_value=None):
                self.assertEqual(replay(root, refused, blocker), "unknown: individual patch does not apply")

    def test_regular_merge_landing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run(root, *GIT, "init", "--template=", "--initial-branch=main")
            run(root, *GIT, "commit", "--allow-empty", "-m", "baseline")
            parent = run(root, *GIT, "rev-parse", "HEAD").stdout.strip()
            run(root, *GIT, "switch", "-c", "work")
            run(root, *GIT, "commit", "--allow-empty", "-m", "patch")
            run(root, *GIT, "switch", "main")
            run(root, *GIT, "merge", "--no-ff", "-m", "Merge pull request #77 from owner/work",
                "-m", "Independent patch (Refs #55)", "work")
            sha, refs = landings(root)
            self.assertEqual(refs[55], (0, 77, sha, parent))
            self.assertEqual(refs[77], refs[55])
