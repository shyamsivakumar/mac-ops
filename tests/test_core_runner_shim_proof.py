from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from coordinator.bin import core_runner, worktree_pool
from scripts import design_matrix, part_map_check

ROOT = Path(__file__).resolve().parents[1]
BIN_DIR = ROOT / "coordinator" / "bin"


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        [
            "git", "-C", str(cwd),
            "-c", "user.name=tester", "-c", "user.email=t@example.com",
            "-c", "commit.gpgsign=false", *args,
        ],
        capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL,
    )
    return res.stdout.strip()


def _make_repo(base: Path) -> tuple[Path, str]:
    origin = base / "demo-origin.git"
    origin.mkdir(parents=True)
    _git(origin, "init", "--bare", "-b", "main")
    work = base / "demo"
    _git(base, "clone", str(origin), str(work))
    (work / ".gitignore").write_text(".venv/\n", encoding="utf-8")
    (work / "requirements.txt").write_text("demo==1.0.0\n", encoding="utf-8")
    (work / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-m", "initial")
    _git(work, "push", "-u", "origin", "main")
    return work, _git(work, "rev-parse", "origin/main")


def _fake_deps(wt: Path) -> str:
    venv = wt / ".venv"
    venv.mkdir(exist_ok=True)
    (venv / "marker.txt").write_text("ok\n", encoding="utf-8")
    return ".venv"


class WorktreePoolShimIdentityAndSeamProof(unittest.TestCase):
    def test_symbols_alias_core_runner_identically(self) -> None:
        self.assertIs(getattr(worktree_pool, "core_runner", None), core_runner)
        self.assertIs(worktree_pool.os, core_runner.os)
        for name in (
            "FLAG_ENV",
            "OFF_VALUES",
            "DEFAULT_POOL_DIR",
            "DEFAULT_BASE_REF",
            "SHARED_INSTALLER",
            "SHA_RE",
            "SLOT_RE",
            "DEPS_MAP",
            "is_enabled",
            "_git",
            "_validate_repo",
            "_resolve_sha",
            "_pool_root",
            "_pool_lock",
            "_expected_deps",
            "_deps_clean",
            "_remove",
            "_slot_valid",
            "_provision",
            "_assert_new_branch",
            "refresh",
            "take",
        ):
            with self.subTest(symbol=name):
                self.assertIs(getattr(worktree_pool, name), getattr(core_runner, name))

    def test_os_replace_seam_and_cross_module_pool_interop(self) -> None:
        with patch.dict(os.environ, {"WORKTREE_POOL": "1"}), tempfile.TemporaryDirectory(prefix="wp-shim-") as tmp:
            base = Path(tmp)
            repo, sha = _make_repo(base)
            pool = base / "pool"
            repo_pool = worktree_pool._pool_root(repo.resolve(), pool)
            self.assertEqual(repo_pool, core_runner._pool_root(repo.resolve(), pool))

            with patch.object(worktree_pool.os, "replace", side_effect=OSError("disk full")):
                with self.assertRaisesRegex(OSError, "disk full"):
                    worktree_pool.refresh(repo, size=1, pool_dir=pool, deps_installer=_fake_deps)
            self.assertEqual(list((repo_pool / "slots").iterdir()), [])
            self.assertEqual(list((repo_pool / "ready").glob("*.json")), [])

            warmed = worktree_pool.refresh(repo, size=1, pool_dir=pool, deps_installer=_fake_deps)
            self.assertEqual(len(warmed), 1)
            taken = core_runner.take(repo, branch="shim-interop", pool_dir=pool, deps_installer=_fake_deps)
            self.assertEqual((taken["source"], taken["sha"], taken["branch"]), ("pool", sha, "shim-interop"))
            self.assertEqual(_git(Path(taken["path"]), "branch", "--show-current"), "shim-interop")


class WorktreePoolScriptModeAndTier0Proof(unittest.TestCase):
    def test_script_mode_and_source_file_loader_resolve_core_runner(self) -> None:
        script_probe = (
            "import core_runner, worktree_pool; "
            "assert worktree_pool.core_runner is core_runner; "
            "assert worktree_pool.os is core_runner.os; "
            "assert worktree_pool.refresh is core_runner.refresh; "
            "assert worktree_pool.take is core_runner.take; "
            "assert worktree_pool._pool_root is core_runner._pool_root; "
            "assert worktree_pool._expected_deps is core_runner._expected_deps; "
            "print(worktree_pool.FLAG_ENV, worktree_pool.is_enabled())"
        )
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "WORKTREE_POOL")}
        env["PYTHONPATH"] = str(BIN_DIR)
        res = subprocess.run(
            [sys.executable, "-B", "-c", script_probe],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
            stdin=subprocess.DEVNULL,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "WORKTREE_POOL True")

        loader_probe = (
            "from importlib.machinery import SourceFileLoader; "
            f"wp = SourceFileLoader('wp_direct', {str(BIN_DIR / 'worktree_pool.py')!r}).load_module(); "
            "import core_runner; "
            "assert wp.core_runner is core_runner; "
            "assert wp.os is core_runner.os; "
            "assert wp.refresh is core_runner.refresh; "
            "assert wp.take is core_runner.take; "
            "print(wp.DEFAULT_BASE_REF)"
        )
        clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        res_loader = subprocess.run(
            [sys.executable, "-B", "-c", loader_probe],
            cwd=str(ROOT),
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=10,
            stdin=subprocess.DEVNULL,
        )
        self.assertEqual(res_loader.returncode, 0, res_loader.stderr)
        self.assertEqual(res_loader.stdout.strip(), "origin/main")

    def test_design_matrix_registers_core_runner_and_worktree_pool_tier0(self) -> None:
        tier0 = design_matrix.TIERS[0].split()
        self.assertIn("core_runner", tier0)
        self.assertIn("worktree_pool", tier0)
        self.assertEqual(design_matrix.TIER.get("core_runner"), 0)
        self.assertEqual(design_matrix.TIER.get("worktree_pool"), 0)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_runner.py")), 0)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/worktree_pool.py")), 0)

        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/bin/worktree_pool.py"), Path("coordinator/bin/core_runner.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/bin/worktree_pool.py -> coordinator/bin/core_runner.py", findings)
        self.assertEqual(part_map_check.main([]), 0)


if __name__ == "__main__":
    unittest.main()
