"""Empirical proof tests for coordinator/bin/worktree_pool.py (Refs #1913)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coordinator.bin import worktree_pool as wp


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(cwd), "-c", "user.name=tester", "-c", "user.email=t@example.com",
         "-c", "commit.gpgsign=false", *args],
        capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL,
    )
    return res.stdout.strip()


def _make_repo_with_origin(base: Path, name: str = "demo", value: int = 1) -> tuple[Path, Path, str]:
    origin = base / f"{name}-origin.git"
    origin.mkdir(parents=True)
    _git(origin, "init", "--bare", "-b", "main")
    work = base / name
    _git(base, "clone", str(origin), str(work))
    (work / ".gitignore").write_text(".venv/\nnode_modules/\n", encoding="utf-8")
    (work / "requirements.txt").write_text("demo==1.0.0\n", encoding="utf-8")
    (work / "app.py").write_text(f"VALUE = {value}\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-m", "initial")
    _git(work, "push", "-u", "origin", "main")
    sha = _git(work, "rev-parse", "origin/main")
    return origin, work, sha


def _push_new_commit(origin: Path, scratch: Path, filename: str, content: str, msg: str) -> str:
    pusher = scratch / f"push-{time.monotonic_ns()}"
    _git(scratch, "clone", str(origin), str(pusher))
    (pusher / filename).write_text(content, encoding="utf-8")
    _git(pusher, "add", filename)
    _git(pusher, "commit", "-m", msg)
    _git(pusher, "push", "origin", "main")
    return _git(pusher, "rev-parse", "HEAD")


def _fake_deps(delay: float = 0.0):
    def install(wt: Path) -> str:
        if delay:
            time.sleep(delay)
        venv = wt / ".venv"
        venv.mkdir(exist_ok=True)
        (venv / "installed.txt").write_text((wt / "requirements.txt").read_text(encoding="utf-8"), encoding="utf-8")
        return ".venv"
    return install


class WorktreePoolTests(unittest.TestCase):
    def test_warm_take_at_origin_main_with_deps_under_5s(self):
        with tempfile.TemporaryDirectory(prefix="wp-warm-") as tmp:
            base = Path(tmp)
            _, repo, sha = _make_repo_with_origin(base)
            pool = base / "pool"
            warmed = wp.refresh(repo, size=1, pool_dir=pool, deps_installer=_fake_deps())
            self.assertEqual(len(warmed), 1)
            self.assertEqual(warmed[0]["sha"], sha)

            started = time.monotonic()
            res = wp.take(repo, branch="mo1913-warm", pool_dir=pool, deps_installer=_fake_deps())
            elapsed = time.monotonic() - started

            wt = Path(res["path"])
            self.assertLess(elapsed, 5.0)
            self.assertEqual(res["source"], "pool")
            self.assertIsNone(res["fallback_reason"])
            self.assertEqual(res["sha"], sha)
            self.assertEqual(res["branch"], "mo1913-warm")
            self.assertEqual(_git(wt, "rev-parse", "HEAD"), sha)
            self.assertEqual(_git(wt, "branch", "--show-current"), "mo1913-warm")
            self.assertTrue((wt / ".venv" / "installed.txt").is_file())

    def test_main_move_refreshes_pool_and_never_hands_out_stale(self):
        with tempfile.TemporaryDirectory(prefix="wp-refresh-") as tmp:
            base = Path(tmp)
            origin, repo, sha1 = _make_repo_with_origin(base)
            pool = base / "pool"
            warmed1 = wp.refresh(repo, size=1, pool_dir=pool, deps_installer=_fake_deps())
            old_slot = Path(warmed1[0]["path"])
            self.assertTrue(old_slot.is_dir())

            sha2 = _push_new_commit(origin, base, "app.py", "VALUE = 2\n", "advance to v2")
            warmed2 = wp.refresh(repo, size=1, pool_dir=pool, fetch=True, deps_installer=_fake_deps())
            self.assertEqual(len(warmed2), 1)
            self.assertEqual(warmed2[0]["sha"], sha2)
            self.assertFalse(old_slot.exists())

            got2 = wp.take(repo, pool_dir=pool, deps_installer=_fake_deps())
            self.assertEqual(got2["source"], "pool")
            self.assertEqual(got2["sha"], sha2)
            self.assertEqual(_git(Path(got2["path"]), "rev-parse", "HEAD"), sha2)
            self.assertEqual((Path(got2["path"]) / "app.py").read_text(encoding="utf-8"), "VALUE = 2\n")

            # Now warm at sha2, advance origin to sha3, and call take(fetch=True) without refresh():
            # stale sha2 slot must be evicted and replaced with a fresh worktree at sha3.
            wp.refresh(repo, size=1, pool_dir=pool, fetch=False, deps_installer=_fake_deps())
            sha3 = _push_new_commit(origin, base, "app.py", "VALUE = 3\n", "advance to v3")
            got3 = wp.take(repo, pool_dir=pool, fetch=True, deps_installer=_fake_deps())
            self.assertEqual(got3["source"], "fresh")
            self.assertEqual(got3["fallback_reason"], "stale_evicted")
            self.assertEqual(got3["sha"], sha3)
            self.assertEqual(_git(Path(got3["path"]), "rev-parse", "HEAD"), sha3)

    def test_empty_pool_and_flag_off_fallback_to_fresh(self):
        with tempfile.TemporaryDirectory(prefix="wp-fallback-") as tmp:
            base = Path(tmp)
            _, repo, sha = _make_repo_with_origin(base)
            pool = base / "pool"

            empty_res = wp.take(repo, pool_dir=pool, deps_installer=_fake_deps())
            self.assertEqual(empty_res["source"], "fresh")
            self.assertEqual(empty_res["fallback_reason"], "pool_empty")
            self.assertEqual(empty_res["sha"], sha)
            self.assertTrue((Path(empty_res["path"]) / ".venv" / "installed.txt").is_file())

            wp.refresh(repo, size=1, pool_dir=pool, deps_installer=_fake_deps())
            with mock.patch.dict(os.environ, {wp.FLAG_ENV: "off"}):
                self.assertFalse(wp.is_enabled())
                self.assertEqual(wp.refresh(repo, size=2, pool_dir=pool, deps_installer=_fake_deps()), [])
                off_res = wp.take(repo, pool_dir=pool, deps_installer=_fake_deps())
                self.assertEqual(off_res["source"], "fresh")
                self.assertEqual(off_res["fallback_reason"], "flag_off")
                self.assertEqual(off_res["sha"], sha)

    def test_mid_wait_state_change_during_refresh_dirty_slot_and_concurrent_take(self):
        with tempfile.TemporaryDirectory(prefix="wp-midwait-") as tmp:
            base = Path(tmp)
            origin, repo, sha1 = _make_repo_with_origin(base)
            pool = base / "pool"
            moved = {"done": False, "sha2": None}

            def moving_deps(wt: Path) -> str:
                if not moved["done"]:
                    moved["done"] = True
                    moved["sha2"] = _push_new_commit(origin, base, "app.py", "VALUE = 2\n", "move during install")
                    _git(repo, "fetch", "origin")
                return _fake_deps()(wt)

            warmed = wp.refresh(repo, size=1, pool_dir=pool, fetch=False, deps_installer=moving_deps)
            self.assertEqual(len(warmed), 1)
            self.assertNotEqual(warmed[0]["sha"], sha1)
            self.assertEqual(warmed[0]["sha"], moved["sha2"])

            # Dirty the pooled slot while idle -> take must reject & evict it.
            slot_path = Path(warmed[0]["path"])
            (slot_path / "stray.txt").write_text("dirty\n", encoding="utf-8")
            got = wp.take(repo, pool_dir=pool, deps_installer=_fake_deps())
            self.assertEqual(got["source"], "fresh")
            self.assertEqual(got["fallback_reason"], "stale_evicted")
            self.assertFalse(slot_path.exists())

            # Concurrent takes against a 1-slot pool: exactly one pool hit, one fresh fallback.
            wp.refresh(repo, size=1, pool_dir=pool, fetch=False, deps_installer=_fake_deps())
            with ThreadPoolExecutor(max_workers=2) as ex:
                futs = [ex.submit(wp.take, repo, pool_dir=pool, deps_installer=_fake_deps()) for _ in range(2)]
                results = [f.result() for f in futs]
            sources = sorted(r["source"] for r in results)
            self.assertEqual(sources, ["fresh", "pool"])
            self.assertNotEqual(results[0]["path"], results[1]["path"])

    def test_bad_inputs_rejected_without_burning_warm_slot(self):
        with tempfile.TemporaryDirectory(prefix="wp-bad-") as tmp:
            base = Path(tmp)
            _, repo, sha = _make_repo_with_origin(base)
            pool = base / "pool"
            non_repo = base / "not-a-repo"
            non_repo.mkdir()
            existing_dest = base / "occupied"
            existing_dest.mkdir()

            for bad_repo in ("", None, str(non_repo), str(base / "missing")):
                with self.assertRaises(ValueError):
                    wp.take(bad_repo, pool_dir=pool)
            for bad_ref in ("", "-flag", "bad\x00ref", "has space", None):
                with self.assertRaises(ValueError):
                    wp.take(repo, base_ref=bad_ref, pool_dir=pool)
            for bad_size in (0, -1, True, "2"):
                with self.assertRaises(ValueError):
                    wp.refresh(repo, size=bad_size, pool_dir=pool)

            wp.refresh(repo, size=1, pool_dir=pool, deps_installer=_fake_deps())
            for bad_branch in ("", "-bad", "bad..branch", "main"):
                with self.assertRaises(ValueError):
                    wp.take(repo, branch=bad_branch, pool_dir=pool)
            with self.assertRaises(ValueError):
                wp.take(repo, dest=existing_dest, pool_dir=pool)

            # Warm slot must still be intact after rejected bad inputs.
            good = wp.take(repo, pool_dir=pool, deps_installer=_fake_deps())
            self.assertEqual(good["source"], "pool")
            self.assertEqual(good["sha"], sha)

    def test_partial_failure_cleanup_and_corrupt_metadata_isolation(self):
        with tempfile.TemporaryDirectory(prefix="wp-partial-") as tmp:
            base = Path(tmp)
            _, repo, sha = _make_repo_with_origin(base)
            pool = base / "pool"

            def failing_deps(_wt: Path) -> str:
                raise RuntimeError("simulated dep failure")

            with self.assertRaisesRegex(RuntimeError, "simulated dep failure"):
                wp.refresh(repo, size=1, pool_dir=pool, deps_installer=failing_deps)

            repo_pool = wp._pool_root(repo.resolve(), pool)
            self.assertEqual(list((repo_pool / "ready").glob("*.json")), [])
            self.assertEqual(list((repo_pool / "slots").iterdir()), [])

            # Plant corrupt metadata AND a path-traversal metadata pointing outside slots/,
            # alongside one healthy warm slot.
            outside = base / "must-not-delete"
            outside.mkdir()
            sentinel = outside / "keep.txt"
            sentinel.write_text("safe", encoding="utf-8")
            wp.refresh(repo, size=1, pool_dir=pool, deps_installer=_fake_deps())
            (repo_pool / "ready" / "000-corrupt.json").write_text("{broken json", encoding="utf-8")
            (repo_pool / "ready" / "001-escape.json").write_text(
                json.dumps({"id": "escape", "path": str(outside), "sha": sha, "deps": "", "deps_ready": True}),
                encoding="utf-8",
            )

            got = wp.take(repo, pool_dir=pool, deps_installer=_fake_deps())
            self.assertEqual(got["source"], "pool")
            self.assertEqual(got["sha"], sha)
            self.assertTrue(sentinel.is_file())
            self.assertFalse((repo_pool / "ready" / "000-corrupt.json").exists())
            self.assertFalse((repo_pool / "ready" / "001-escape.json").exists())

    def test_multi_repo_isolation_multi_slot_pool_and_custom_dest(self):
        with tempfile.TemporaryDirectory(prefix="wp-multi-") as tmp:
            base = Path(tmp)
            # Two different repos with the SAME directory basename in different parents.
            p1, p2 = base / "org1", base / "org2"
            p1.mkdir()
            p2.mkdir()
            _, repo1, sha1 = _make_repo_with_origin(p1, name="app", value=10)
            _, repo2, sha2 = _make_repo_with_origin(p2, name="app", value=20)
            self.assertNotEqual(sha1, sha2)
            pool = base / "pool"

            wp.refresh(repo1, size=2, pool_dir=pool, deps_installer=_fake_deps())
            wp.refresh(repo2, size=1, pool_dir=pool, deps_installer=_fake_deps())

            dest1 = base / "custom-dest"
            r1a = wp.take(repo1, branch="b1", dest=dest1, pool_dir=pool, deps_installer=_fake_deps())
            r1b = wp.take(repo1, branch="b2", pool_dir=pool, deps_installer=_fake_deps())
            r1c = wp.take(repo1, branch="b3", pool_dir=pool, deps_installer=_fake_deps())
            r2a = wp.take(repo2, pool_dir=pool, deps_installer=_fake_deps())

            self.assertEqual((r1a["source"], r1b["source"], r1c["source"]), ("pool", "pool", "fresh"))
            self.assertEqual(Path(r1a["path"]), dest1.resolve())
            self.assertTrue((dest1 / ".venv" / "installed.txt").is_file())
            self.assertEqual(r1c["fallback_reason"], "pool_empty")
            self.assertEqual(r2a["source"], "pool")
            self.assertEqual(r2a["sha"], sha2)
            self.assertEqual(_git(Path(r2a["path"]), "rev-parse", "HEAD"), sha2)


if __name__ == "__main__":
    unittest.main()
