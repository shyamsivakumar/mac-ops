"""--quick is the iteration check: fast, writes no proof, and never passes when a check could not run."""
import ast
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


FIXTURE_FILES = ("scripts/mac_ops_fast_check.py", "coordinator/tools/gh_isolation.py", "scripts/ruff-baseline.txt",
                 "tests/__init__.py")


def proofs(root):
    return {p: p.read_bytes() for p in root.glob("evidence/**/check-proof.md")}


@unittest.skipIf(os.environ.get("MAC_OPS_FAST_CHECK_QUICK"), "started by --quick itself")
class Quick(unittest.TestCase):
    """--quick runs in a small git checkout: one changed module and its test differ from origin/main."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="fast-check-quick-")
        cls.root = Path(cls.tmp.name) / "repo"
        cls.tmpdir = Path(cls.tmp.name) / "tmp"
        cls.tmpdir.mkdir()
        for name in FIXTURE_FILES:
            (cls.root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, cls.root / name)
        for name in ("evidence/check-proof.md", "evidence/old/check-proof.md"):
            (cls.root / name).parent.mkdir(parents=True, exist_ok=True)
            (cls.root / name).write_bytes(f"# proof {name}\n".encode())

        def git(*args):
            subprocess.run(["git", "-C", str(cls.root), "-c", "user.name=t", "-c", "user.email=t@t",
                            "-c", "commit.gpgsign=false", *args], check=True, capture_output=True,
                           stdin=subprocess.DEVNULL)
        git("init", "-q", "-b", "main")
        git("add", "-A")
        git("commit", "-q", "-m", "base")
        git("update-ref", "refs/remotes/origin/main", "HEAD")
        (cls.root / "tiny.py").write_text("def double(n):\n    return n * 2\n")
        (cls.root / "tests/test_tiny.py").write_text(
            "import unittest\n\nimport tiny\n\n\nclass Tiny(unittest.TestCase):\n"
            "    def test_double(self):\n        self.assertEqual(tiny.double(2), 4)\n")
        git("add", "-A")
        git("commit", "-q", "-m", "change")
        cls.proofs, cls.live_proofs = proofs(cls.root), proofs(ROOT)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_quick(self, path):
        env = {**os.environ, "PATH": path, "TMPDIR": str(self.tmpdir)}
        return subprocess.run([sys.executable, "scripts/mac_ops_fast_check.py", "--quick"], cwd=self.root, env=env,
                              capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)

    def test_a_missing_tool_fails_quick(self):
        result = self.run_quick("/usr/bin:/bin")  # no uvx, so Ruff is `not run`
        self.assertEqual(result.returncode, 1, result.stdout[-400:])
        self.assertIn("not run", result.stdout)
        self.assertIn("quick: failed", result.stdout)

    def test_quick_writes_no_proof_file(self):
        """Neither a failing nor a passing --quick run changes any proof file's bytes."""
        self.assertEqual(len(self.proofs), 2)
        failing = self.run_quick("/usr/bin:/bin")
        passing = self.run_quick(os.environ["PATH"])
        self.assertEqual(failing.returncode, 1)
        self.assertEqual(passing.returncode, 0, passing.stdout[-400:])
        self.assertIn("quick: passed", passing.stdout)
        self.assertRegex(passing.stdout, r"passed .*tests: tests/test_tiny\.py")
        self.assertRegex(passing.stdout, r"passed .*python syntax: tiny\.py")
        self.assertEqual(proofs(self.root), self.proofs)
        self.assertEqual(proofs(ROOT), self.live_proofs)


def load_script():
    spec = importlib.util.spec_from_file_location("mac_ops_fast_check", ROOT / "scripts/mac_ops_fast_check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Sharding(unittest.TestCase):
    def test_real_modules_split_evenly_with_heavy_ones_apart(self):
        script = load_script()
        modules = sorted(f"tests.{p.stem}" for p in (ROOT / "tests").glob("test*.py"))
        shards = script.shard_modules(modules, shards=8)
        flat = [m for shard in shards for m in shard]
        self.assertEqual(len(shards), 8)
        self.assertTrue(all(shards))
        self.assertEqual(sorted(flat), modules)
        self.assertLessEqual(max(map(len, shards)) - min(map(len, shards)), 1)
        homes = {next(i for i, s in enumerate(shards) if m in s) for m in script.HEAVY_MODULES[:8]}
        self.assertEqual(len(homes), 8)

    def test_shards_clamp_to_module_count(self):
        script = load_script()
        self.assertEqual(len(script.shard_modules(["a", "b", "c"], shards=8)), 3)

    def test_env_overrides_shard_count(self):
        script = load_script()
        with mock.patch.dict(os.environ, {"MAC_OPS_UNITTEST_SHARDS": "3"}):
            self.assertEqual(len(script.shard_modules(list("abcdef"))), 3)


class StdinClosed(unittest.TestCase):
    def test_every_subprocess_run_gets_devnull_stdin(self):
        tree = ast.parse((ROOT / "scripts/mac_ops_fast_check.py").read_text())
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and ast.unparse(n.func) == "subprocess.run"]
        self.assertTrue(calls)
        for call in calls:
            stdin = {k.arg: ast.unparse(k.value) for k in call.keywords}.get("stdin")
            self.assertEqual(stdin, "subprocess.DEVNULL", f"line {call.lineno}")


if __name__ == "__main__":
    unittest.main()
