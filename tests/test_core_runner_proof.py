from __future__ import annotations

import ast
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from coordinator.bin import core_runner, worktree_pool
from scripts import mac_ops_fast_check, part_map_check

ROOT = Path(__file__).resolve().parents[1]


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


def _make_repo(base: Path, name: str = "demo", lockfile: str = "requirements.txt") -> tuple[Path, Path, str]:
    origin = base / f"{name}-origin.git"
    origin.mkdir(parents=True)
    _git(origin, "init", "--bare", "-b", "main")
    work = base / name
    _git(base, "clone", str(origin), str(work))
    (work / ".gitignore").write_text(".venv/\nnode_modules/\n", encoding="utf-8")
    (work / lockfile).write_text("demo==1.0.0\n", encoding="utf-8")
    (work / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-m", "initial")
    _git(work, "push", "-u", "origin", "main")
    return origin, work, _git(work, "rev-parse", "origin/main")


def _push_commit(origin: Path, base: Path, content: str, msg: str) -> str:
    pusher = base / f"push-{time.monotonic_ns()}"
    _git(base, "clone", str(origin), str(pusher))
    (pusher / "app.py").write_text(content, encoding="utf-8")
    _git(pusher, "add", "app.py")
    _git(pusher, "commit", "-m", msg)
    _git(pusher, "push", "origin", "main")
    return _git(pusher, "rev-parse", "HEAD")


def _fake_deps(deps_dir: str = ".venv"):
    def install(wt: Path) -> str:
        target = wt / deps_dir
        target.mkdir(exist_ok=True)
        (target / "marker.txt").write_text("ready\n", encoding="utf-8")
        return deps_dir
    return install


class CoreRunnerPurityAndRegistrationProof(unittest.TestCase):
    def test_tier0_purity_stdlib_only_no_local_imports(self) -> None:
        source = (ROOT / "coordinator/bin/core_runner.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "Tier-0 module must not use relative imports")
                if node.module == "os":
                    self.assertNotIn("replace", {a.name for a in node.names}, "keep os.replace via os module")
                if node.module:
                    imported.add(node.module.split(".")[0])
        forbidden = {
            "urllib", "http", "socket", "worktree_pool", "core_store", "core_policy",
            "coordq", "runner", "orb_dispatch", "cli_runner", "journal",
        }
        self.assertFalse(imported & forbidden, f"forbidden imports: {sorted(imported & forbidden)}")
        coordinator_stems = {p.stem for p in (ROOT / "coordinator").rglob("*") if p.is_file()}
        self.assertFalse(imported & coordinator_stems, f"coordinator imports: {sorted(imported & coordinator_stems)}")
        for name in sorted(imported):
            if name == "__future__":
                continue
            spec = importlib.util.find_spec(name)
            self.assertIsNotNone(spec, f"cannot locate imported module {name}")
            if spec and spec.origin and spec.origin not in ("built-in", "frozen"):
                origin = str(Path(spec.origin).resolve())
                self.assertFalse(origin.startswith(str(ROOT.resolve())), f"repo-local import not allowed: {name}")
                self.assertNotIn("site-packages", origin, f"third-party import not allowed: {name}")
        self.assertIn("os.replace(", source)
        self.assertEqual(core_runner.SHARED_INSTALLER, ROOT / "scripts/shared_npm_install.py")

    def test_script_mode_import_and_registrations(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONPATH"] = str(ROOT / "coordinator/bin")
        probe = (
            "import core_runner; "
            "print(core_runner.FLAG_ENV, core_runner.DEFAULT_BASE_REF, "
            "core_runner.SHARED_INSTALLER.name, core_runner.is_enabled())"
        )
        result = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=str(ROOT / "coordinator/bin"),
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
            stdin=subprocess.DEVNULL,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "WORKTREE_POOL origin/main shared_npm_install.py True")
        self.assertIn("coordinator/bin/core_runner.py", mac_ops_fast_check.MYPY_TARGETS)
        self.assertIn("coordinator/bin/core_runner.py", part_map_check.ADDITIONAL_FILES["Dispatch"])
        self.assertEqual(part_map_check.main([]), 0)


class CoreRunnerHelpersAndParityProof(unittest.TestCase):
    def test_constants_and_is_enabled_behavior(self) -> None:
        self.assertEqual(core_runner.FLAG_ENV, worktree_pool.FLAG_ENV)
        self.assertEqual(core_runner.OFF_VALUES, worktree_pool.OFF_VALUES)
        self.assertEqual(core_runner.DEFAULT_POOL_DIR, worktree_pool.DEFAULT_POOL_DIR)
        self.assertEqual(core_runner.DEFAULT_BASE_REF, worktree_pool.DEFAULT_BASE_REF)
        self.assertEqual(core_runner.SHARED_INSTALLER, worktree_pool.SHARED_INSTALLER)
        self.assertEqual(core_runner.SHA_RE.pattern, worktree_pool.SHA_RE.pattern)
        self.assertEqual(core_runner.SLOT_RE.pattern, worktree_pool.SLOT_RE.pattern)
        self.assertEqual(core_runner.DEPS_MAP, worktree_pool.DEPS_MAP)

        for value, expected in (
            (None, True), ("1", True), ("true", True), ("on", True),
            ("0", False), ("false", False), ("no", False), ("off", False), (" OFF ", False),
        ):
            with self.subTest(value=value):
                patch_env = {} if value is None else {core_runner.FLAG_ENV: value}
                with patch.dict(os.environ, patch_env, clear=False):
                    if value is None:
                        os.environ.pop(core_runner.FLAG_ENV, None)
                    self.assertEqual(core_runner.is_enabled(), expected)

    def test_validate_repo_expected_deps_and_pool_root(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cr-helpers-") as tmp:
            base = Path(tmp)
            _, repo, _ = _make_repo(base)
            sub = repo / "nested"
            sub.mkdir()
            self.assertEqual(core_runner._validate_repo(repo), repo.resolve())
            self.assertEqual(core_runner._validate_repo(str(sub)), repo.resolve())

            non_repo = base / "plain"
            non_repo.mkdir()
            for bad in ("", "   ", str(non_repo), str(base / "missing")):
                with self.assertRaises(ValueError):
                    core_runner._validate_repo(bad)
            with self.assertRaises(ValueError):
                core_runner._validate_repo(None)  # type: ignore[arg-type]

            for lockfile, expected in (
                ("package-lock.json", "node_modules"),
                ("uv.lock", ".venv"),
                ("requirements.txt", ".venv"),
                ("Podfile.lock", "Pods"),
                ("Package.resolved", ".build"),
                (None, ""),
            ):
                sample = base / f"deps-{lockfile or 'none'}"
                sample.mkdir()
                if lockfile is not None:
                    (sample / lockfile).write_text("x\n", encoding="utf-8")
                self.assertEqual(core_runner._expected_deps(sample), expected)

            pool = base / "pool"
            root1 = core_runner._pool_root(repo.resolve(), pool)
            other_parent = base / "other"
            other_parent.mkdir()
            _, repo_same_name, _ = _make_repo(other_parent, name="demo")
            root2 = core_runner._pool_root(repo_same_name.resolve(), pool)
            self.assertNotEqual(root1, root2)
            with patch.dict(os.environ, {"WORKTREE_POOL_DIR": str(pool)}):
                self.assertEqual(core_runner._pool_root(repo.resolve()), root1)

            real_dir = base / "real"
            real_dir.mkdir()
            sym_dir = base / "sym"
            sym_dir.symlink_to(real_dir)
            with self.assertRaises(ValueError):
                core_runner._pool_root(repo.resolve(), sym_dir)


class CoreRunnerPoolEndToEndProof(unittest.TestCase):
    def test_refresh_and_take_warm_pool_and_relocatable_dest(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cr-e2e-") as tmp:
            base = Path(tmp)
            _, py_repo, py_sha = _make_repo(base, name="py-app", lockfile="requirements.txt")
            _, js_repo, js_sha = _make_repo(base, name="js-app", lockfile="package-lock.json")
            pool = base / "pool"

            warmed = core_runner.refresh(py_repo, size=1, pool_dir=pool, deps_installer=_fake_deps(".venv"))
            self.assertEqual(len(warmed), 1)
            self.assertEqual(warmed[0]["sha"], py_sha)

            # Custom dest on a .venv repo falls back to fresh and preserves warm slot.
            py_dest = base / "py-custom"
            res_dest = core_runner.take(
                py_repo, branch="b-dest", dest=py_dest, pool_dir=pool, deps_installer=_fake_deps(".venv"),
            )
            self.assertEqual((res_dest["source"], res_dest["fallback_reason"]), ("fresh", "non_relocatable_dest"))
            self.assertEqual(Path(res_dest["path"]), py_dest.resolve())
            self.assertEqual(_git(py_dest, "branch", "--show-current"), "b-dest")

            # Warm .venv slot is still available for default-location take.
            res_pool = core_runner.take(py_repo, branch="b-warm", pool_dir=pool, deps_installer=_fake_deps(".venv"))
            self.assertEqual(res_pool["source"], "pool")
            self.assertIsNone(res_pool["fallback_reason"])
            self.assertEqual(res_pool["sha"], py_sha)
            self.assertEqual(_git(Path(res_pool["path"]), "branch", "--show-current"), "b-warm")
            self.assertTrue((Path(res_pool["path"]) / ".venv" / "marker.txt").is_file())

            # Relocatable node_modules slot moves cleanly into custom dest from pool.
            core_runner.refresh(js_repo, size=1, pool_dir=pool, deps_installer=_fake_deps("node_modules"))
            js_dest = base / "js-custom"
            js_taken = core_runner.take(
                js_repo, branch="js-warm", dest=js_dest, pool_dir=pool, deps_installer=_fake_deps("node_modules"),
            )
            self.assertEqual(js_taken["source"], "pool")
            self.assertIsNone(js_taken["fallback_reason"])
            self.assertEqual(Path(js_taken["path"]), js_dest.resolve())
            self.assertEqual(_git(js_dest, "rev-parse", "HEAD"), js_sha)
            self.assertTrue((js_dest / "node_modules" / "marker.txt").is_file())

    def test_stale_eviction_empty_pool_and_flag_off_fallback(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cr-stale-") as tmp:
            base = Path(tmp)
            origin, repo, sha1 = _make_repo(base)
            pool = base / "pool"

            empty = core_runner.take(repo, pool_dir=pool, deps_installer=_fake_deps())
            self.assertEqual((empty["source"], empty["fallback_reason"], empty["sha"]), ("fresh", "pool_empty", sha1))

            core_runner.refresh(repo, size=1, pool_dir=pool, deps_installer=_fake_deps())
            sha2 = _push_commit(origin, base, "VALUE = 2\n", "v2")
            stale = core_runner.take(repo, pool_dir=pool, fetch=True, deps_installer=_fake_deps())
            self.assertEqual((stale["source"], stale["fallback_reason"], stale["sha"]), ("fresh", "stale_evicted", sha2))
            self.assertEqual(_git(Path(stale["path"]), "rev-parse", "HEAD"), sha2)

            with patch.dict(os.environ, {core_runner.FLAG_ENV: "off"}):
                self.assertEqual(core_runner.refresh(repo, size=1, pool_dir=pool, deps_installer=_fake_deps()), [])
                off = core_runner.take(repo, pool_dir=pool, deps_installer=_fake_deps())
                self.assertEqual((off["source"], off["fallback_reason"], off["sha"]), ("fresh", "flag_off", sha2))

    def test_os_replace_failure_safety_and_branch_collision_refusal(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cr-safety-") as tmp:
            base = Path(tmp)
            _, repo, sha = _make_repo(base)
            pool = base / "pool"
            repo_pool = core_runner._pool_root(repo.resolve(), pool)

            # os.replace failure during refresh rolls back slot + temp metadata cleanly.
            with patch.object(core_runner.os, "replace", side_effect=OSError("disk full")):
                with self.assertRaisesRegex(OSError, "disk full"):
                    core_runner.refresh(repo, size=1, pool_dir=pool, deps_installer=_fake_deps())
            self.assertEqual(list((repo_pool / "slots").iterdir()), [])
            self.assertEqual(list((repo_pool / "ready").iterdir()), [])

            # Warm one slot, then verify branch collision + bad inputs refuse without burning the slot.
            core_runner.refresh(repo, size=1, pool_dir=pool, deps_installer=_fake_deps())
            with self.assertRaisesRegex(ValueError, "branch already exists: main"):
                core_runner.take(repo, branch="main", pool_dir=pool, deps_installer=_fake_deps())
            for bad_branch in ("", "-bad", "bad..branch"):
                with self.assertRaises(ValueError):
                    core_runner.take(repo, branch=bad_branch, pool_dir=pool, deps_installer=_fake_deps())

            dangling = base / "dangling-dest"
            dangling.symlink_to(base / "never-created")
            with self.assertRaises(ValueError):
                core_runner.take(repo, dest=dangling, pool_dir=pool, deps_installer=_fake_deps())
            self.assertFalse((base / "never-created").exists())

            # Warm slot was preserved across all refusals and serves a valid new branch from pool.
            self.assertEqual(len(list((repo_pool / "ready").glob("*.json"))), 1)
            taken = core_runner.take(repo, branch="after-collision", pool_dir=pool, deps_installer=_fake_deps())
            self.assertEqual((taken["source"], taken["sha"], taken["branch"]), ("pool", sha, "after-collision"))
            self.assertEqual(_git(Path(taken["path"]), "branch", "--show-current"), "after-collision")

            # os.replace failure during take of a .venv slot rolls back failed slot and leaves prior claim intact.
            warmed2 = core_runner.refresh(repo, size=1, pool_dir=pool, deps_installer=_fake_deps())
            failed_slot = Path(warmed2[0]["path"])
            with patch.object(core_runner.os, "replace", side_effect=OSError("claim failed")):
                with self.assertRaisesRegex(OSError, "claim failed"):
                    core_runner.take(repo, branch="claim-fail", pool_dir=pool, deps_installer=_fake_deps())
            self.assertFalse(failed_slot.exists())
            self.assertEqual(
                [p.name for p in (repo_pool / "claimed").iterdir()],
                [f"{Path(taken['path']).name}.json"],
            )
            recovered = core_runner.take(repo, branch="claim-fail", pool_dir=pool, deps_installer=_fake_deps())
            self.assertEqual((recovered["source"], recovered["fallback_reason"]), ("fresh", "stale_evicted"))
            self.assertEqual(list((repo_pool / "ready").glob("*.json")), [])


if __name__ == "__main__":
    unittest.main()
