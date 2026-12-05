"""Tests for warm worktree pool and mac_ops_fast_check --core."""
import importlib.util, os, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT / "coordinator/bin"))
import worktree_pool as wp
def _make_repo(base, name="repo"):
    repo = base / name; repo.mkdir()
    git = lambda *a: subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *a], check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout.strip()
    git("init", "-q", "-b", "main"); (repo / ".gitignore").write_text(".deps/\n"); (repo / "requirements.txt").write_text("pkg==1\n")
    git("add", "-A"); git("commit", "-q", "-m", "v1"); sha = git("rev-parse", "HEAD"); git("update-ref", "refs/remotes/origin/main", sha); return repo, sha, git
def _setup(wt): (wt / ".deps").mkdir(exist_ok=True); (wt / ".deps/stamp").write_text((wt / "requirements.txt").read_text())
class WorktreePoolTests(unittest.TestCase):
    def test_pool_lifecycle_refresh_stale_fallback_and_errors(self):
        with tempfile.TemporaryDirectory(prefix="wt-pool-") as tmp:
            t, pool = Path(tmp), Path(tmp) / "pool"; repo, sha1, git = _make_repo(t, "alpha"); repo2, sha_b, _ = _make_repo(t, "beta")
            self.assertEqual((wp.warm(repo, count=2, pool_dir=pool, setup_cmd=_setup)["created"], wp.warm(repo2, count=1, pool_dir=pool, setup_cmd=_setup)["ready"]), (2, 1))
            t0 = time.monotonic(); got1 = wp.take(repo, pool_dir=pool, setup_cmd=_setup)
            self.assertLess(time.monotonic() - t0, 5.0); self.assertEqual((got1["source"], got1["sha"], (Path(got1["path"]) / ".deps/stamp").read_text()), ("pool", sha1, "pkg==1\n"))
            self.assertEqual((wp.take(repo2, pool_dir=pool, setup_cmd=_setup)["sha"], wp.take(repo, branch="feat-2", pool_dir=pool, setup_cmd=_setup)["source"]), (sha_b, "pool"))
            self.assertEqual(wp.take(repo, pool_dir=pool, setup_cmd=_setup)["reason"], "pool_empty"); wp.warm(repo, count=1, pool_dir=pool, setup_cmd=_setup)
            (repo / "requirements.txt").write_text("pkg==2\n"); git("add", "-A"); git("commit", "-q", "-m", "v2"); sha2 = git("rev-parse", "HEAD"); git("update-ref", "refs/remotes/origin/main", sha2)
            self.assertEqual(wp.refresh(repo, count=1, pool_dir=pool, setup_cmd=_setup)["refreshed"], 1)
            got3 = wp.take(repo, pool_dir=pool, setup_cmd=_setup); self.assertEqual((got3["source"], got3["sha"], (Path(got3["path"]) / ".deps/stamp").read_text()), ("pool", sha2, "pkg==2\n"))
            wp.warm(repo, count=1, pool_dir=pool, setup_cmd=_setup); (repo / "f.txt").write_text("v3\n"); git("add", "-A"); git("commit", "-q", "-m", "v3"); sha3 = git("rev-parse", "HEAD"); git("update-ref", "refs/remotes/origin/main", sha3)
            self.assertEqual((wp.take(repo, pool_dir=pool, setup_cmd=_setup)["reason"], wp.warm(repo, count=1, pool_dir=pool, setup_cmd=_setup)["sha"]), ("stale_pool", sha3))
            with mock.patch.dict(os.environ, {"WORKTREE_POOL": "off"}): self.assertEqual(wp.take(repo, pool_dir=pool, setup_cmd=_setup)["reason"], "flag_off")
            for bad in (t / "missing", ""): self.assertRaises(ValueError, wp.take, bad, pool_dir=pool)
            self.assertRaises(ValueError, wp.take, repo, base_ref="--bad", pool_dir=pool); self.assertRaises(ValueError, wp.take, repo, branch="a..b", pool_dir=pool)
            slot_root = wp._slot_root(repo, pool); (slot_root / "slot-0000bad.json").write_text("{bad")
            self.assertEqual((wp.take(repo, pool_dir=pool, setup_cmd=_setup)["source"], wp.warm(repo, count=1, pool_dir=pool, setup_cmd=_setup)["ready"]), ("pool", 1))
            [(p / "dirty.txt").write_text("x") for p in slot_root.glob("slot-*") if p.is_dir()]
            self.assertEqual(wp.take(repo, pool_dir=pool, setup_cmd=_setup)["reason"], "stale_pool")
            self.assertRaises(RuntimeError, wp.warm, repo, count=1, pool_dir=pool, setup_cmd=["/usr/bin/false"]); self.assertEqual(list(slot_root.glob("slot-*.json")), [])
    def test_fast_core_and_cli(self):
        spec = importlib.util.spec_from_file_location("mac_ops_fast_check_core", ROOT / "scripts/mac_ops_fast_check.py"); fc = importlib.util.module_from_spec(spec); spec.loader.exec_module(fc)
        proof, fake_run = fc.Proof("evidence/MO-1913/unused.md"), lambda cmd, **kw: None
        with mock.patch.object(fc, "check_ruff", return_value="ok"), mock.patch.object(fc, "check_mypy", return_value="ok"), mock.patch.object(fc, "check_isolation", side_effect=AssertionError("full")):
            ok = fc.fast_core(proof, fake_run, {}, ["ruff"], lambda: None, ["scripts/mac_ops_fast_check.py"], [], ["tests/test_worktree_pool.py"])
        names = [r[0] for r in proof.rows]; self.assertTrue(ok); self.assertIn("mypy", names); self.assertFalse(any(k in n for n in names for k in ("isolation", "TLC", "installed"))); self.assertFalse((ROOT / "evidence/MO-1913/unused.md").exists())
        with mock.patch.object(fc, "check_ruff", side_effect=fc.NotRun("no uvx")), mock.patch.object(fc, "check_mypy", return_value="ok"): self.assertFalse(fc.fast_core(fc.Proof("evidence/MO-1913/unused.md"), fake_run, {}, ["ruff"], lambda: None, [], [], []))
        with mock.patch.object(sys, "argv", ["mac_ops_fast_check.py", "--core"]), mock.patch.object(fc, "fast_core", return_value=True) as spy, self.assertRaises(SystemExit) as cm: fc.main()
        self.assertEqual(cm.exception.code, 0); spy.assert_called_once()
if __name__ == "__main__": unittest.main()
