from __future__ import annotations
import contextlib, importlib.util, io, json, os, subprocess, sys, tempfile, threading, time, unittest
from pathlib import Path
from unittest import mock
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path: sys.path.insert(0, str(ROOT))
import install_coordinator as ic
def _imp(folder: Path, name: str):
    spec = importlib.util.spec_from_file_location(f"_t_{name}_{time.time_ns()}", folder / f"{name}.py")
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); return mod
class TestAtomicInstall(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory(); self.addCleanup(self._td.cleanup)
        r = Path(self._td.name).resolve()
        self.home, self.co, self.coord, self.src = r / "home", r / "co", r / "coord", {}
        for d in (self.home, self.co / "coordinator/config", self.coord, *ic.overnight_dirs(self.coord)): d.mkdir(parents=True, exist_ok=True)
        (self.co / "coordinator/config/factory.json").write_text('{"arms": {}}')
    def _set_rev(self, rev: int, extra: bool = False):
        files = {"entry.py": "import mod_a, mod_b\nprint(mod_a.REV, mod_b.REV)\n", "mod_a.py": f"REV = {rev} # {'a' * rev}\n", "mod_b.py": f"REV = {rev} # {'b' * rev}\n"}
        if extra: files["mod_c.py"] = f"REV = {rev}\n"
        self.src = {n: self.co / n for n in files}
        for n, body in files.items(): (self.co / n).write_text(body)
    def _run(self, fn, *, healthy=None):
        buf = io.StringIO()
        with contextlib.ExitStack() as s, contextlib.redirect_stdout(buf):
            for name, kw in (("require_main_source", {"return_value": "a" * 40}), ("require_real_home", {}), ("render_plists", {"return_value": []}), ("shim_item", {"return_value": None}), ("gitignore_item", {"return_value": None}), ("manual_monitors", {"return_value": []}), ("require_healthy", {"side_effect": healthy}),
                             ("plan", {"side_effect": lambda co, h: [(p, h / ".local/bin" / n, 0o755) for n, p in sorted(self.src.items())]})): s.enter_context(mock.patch.object(ic, name, **kw))
            for attr in ("HILLCLIMB_FILES", "LOOP_FILES"): s.enter_context(mock.patch.object(ic, attr, ()))
            s.enter_context(mock.patch.object(Path, "home", return_value=self.home)); fn()
        return buf.getvalue()
    def _install(self, **kw): return self._run(lambda: ic.install(self.co, False, self.home, self.coord), **kw)
    def _status(self): return json.loads(self._run(lambda: ic.status(self.co, self.coord, smoke=False)))
    def test_concurrent_reader_never_sees_mixed_revisions(self):
        self._set_rev(1); self._install(); stop, seen, mixed = threading.Event(), set(), []
        def reader():
            while not stop.is_set():
                d = (self.home / ".local/bin/entry.py").resolve().parent
                a = _imp(d, "mod_a").REV; time.sleep(0.002); b = _imp(d, "mod_b").REV
                seen.add((a, b)); (mixed.append((a, b)) if a != b else None)
        t = threading.Thread(target=reader); t.start()
        try:
            for rev in (2, 3, 4, 5): self._set_rev(rev, extra=(rev == 5)); self._install(); time.sleep(0.01)
        finally: stop.set(); t.join(timeout=5)
        self.assertEqual(mixed, []); self.assertIn((5, 5), seen); self.assertGreaterEqual(len(seen), 2)
        self.assertEqual(subprocess.check_output([sys.executable, str(self.home / ".local/bin/entry.py")], text=True).strip(), "5 5")
    def test_failed_staging_noop_rollback_bad_link_and_flag_off(self):
        self._set_rev(1); self._install(); self.assertTrue(self._status()["in_sync"])
        cur_link, rel_dir = self.home / ic.BIN_RELEASES / "current", self.home / ic.BIN_RELEASES / "releases"
        snap = (os.readlink(cur_link), sorted(p.name for p in rel_dir.iterdir()))
        self.assertIn("Wrote 0 coordinator files.", self._install()); self.assertEqual((os.readlink(cur_link), sorted(p.name for p in rel_dir.iterdir())), snap)
        self._set_rev(2); real_aw, n = ic.atomic_write, [0]
        def fail2(t, d, m, **kw):
            if ".stage-" in str(t) and n.__setitem__(0, n[0] + 1) is None and n[0] == 2: raise OSError("disk full")
            return real_aw(t, d, m, **kw)
        with mock.patch.object(ic, "atomic_write", side_effect=fail2), self.assertRaises(RuntimeError): self._install()
        self.assertTrue((self.home / ".local/bin/mod_a.py").read_text().startswith("REV = 1") and not any(p.name.startswith(".stage-") for p in rel_dir.iterdir()))
        st = self._status(); self.assertFalse(st["in_sync"]); self.assertIn(str(self.home / ".local/bin/mod_a.py"), st["differs"])
        with self.assertRaises(RuntimeError): self._install(healthy=RuntimeError("smoke"))
        self.assertEqual(os.readlink(cur_link), snap[0])
        with mock.patch.dict(os.environ, {ic.ATOMIC_FLAG: "0"}): self._install()
        self.assertFalse((self.home / ".local/bin/mod_a.py").is_symlink()); self.assertTrue(self._status()["in_sync"])
        (self.home / ".local/bin/mod_a.py").unlink(); (self.home / ".local/bin/mod_a.py").symlink_to("/etc/hosts")
        with self.assertRaises(ValueError): ic.read_regular(self.home / ".local/bin/mod_a.py", self.home)
    def test_migration_reader_consistent_and_completes_on_second_install(self):
        self._set_rev(1)
        with mock.patch.dict(os.environ, {ic.ATOMIC_FLAG: "0"}): self._install()
        d_old = (self.home / ".local/bin/entry.py").resolve().parent
        self.assertEqual(d_old, (self.home / ".local/bin").resolve())
        first = _imp(d_old, "mod_a").REV
        self._set_rev(2, extra=True)
        with mock.patch.dict(os.environ, {ic.ATOMIC_FLAG: "1"}):
            out = self._install()
        self.assertIn("Migrated ~/.local/bin", out)
        self.assertEqual(first, _imp(d_old, "mod_b").REV)
        self.assertTrue((self.home / ".local/bin/entry.py").is_symlink())
        self.assertFalse((self.home / ".local/bin/mod_c.py").exists())
        self.assertFalse(self._status()["in_sync"])
        d_mid = (self.home / ".local/bin/entry.py").resolve().parent
        self.assertNotEqual(d_mid, d_old)
        mid_first = _imp(d_mid, "mod_a").REV
        with mock.patch.dict(os.environ, {ic.ATOMIC_FLAG: "1"}): self._install()
        self.assertEqual(mid_first, _imp(d_mid, "mod_b").REV)
        self.assertTrue(self._status()["in_sync"])
        self.assertEqual(subprocess.check_output([sys.executable, str(self.home / ".local/bin/entry.py")], text=True).strip(), "2 2")
        self.assertIn("Wrote 0 coordinator files.", self._install())
    def test_rollback_keeps_live_release_and_cleans_unexposed_release(self):
        self._set_rev(1); self._install()
        cur_link, rel_dir = self.home / ic.BIN_RELEASES / "current", self.home / ic.BIN_RELEASES / "releases"
        rev1_link = os.readlink(cur_link)
        self._set_rev(2)
        pinned = []
        def smoke(home):
            pinned.append((home / ".local/bin/entry.py").resolve().parent)
            raise RuntimeError("smoke failed")
        with self.assertRaises(RuntimeError): self._install(healthy=smoke)
        self.assertEqual(len(pinned), 1)
        self.assertTrue((pinned[0] / "mod_b.py").is_file())
        self.assertEqual(_imp(pinned[0], "mod_b").REV, 2)
        self.assertEqual(os.readlink(cur_link), rev1_link)
        before_pre_fail = sorted(p.name for p in rel_dir.iterdir())
        self._set_rev(3, extra=True)
        real_link = ic.atomic_symlink
        def fail_new_link(target, dest, **kw):
            if target.name == "mod_c.py": raise OSError("link failed")
            return real_link(target, dest, **kw)
        with mock.patch.object(ic, "atomic_symlink", side_effect=fail_new_link), self.assertRaises(RuntimeError):
            self._install()
        self.assertEqual(os.readlink(cur_link), rev1_link)
        self.assertEqual(sorted(p.name for p in rel_dir.iterdir()), before_pre_fail)
    def test_migration_rollback_and_flag_roundtrip(self):
        self._set_rev(1)
        with mock.patch.dict(os.environ, {ic.ATOMIC_FLAG: "0"}): self._install()
        self._set_rev(2)
        pinned = []
        def smoke(home):
            pinned.append((home / ".local/bin/entry.py").resolve().parent)
            raise RuntimeError("smoke failed")
        with mock.patch.dict(os.environ, {ic.ATOMIC_FLAG: "1"}), self.assertRaises(RuntimeError):
            self._install(healthy=smoke)
        self.assertEqual(len(pinned), 1)
        self.assertTrue((pinned[0] / "mod_b.py").is_file())
        self.assertFalse((self.home / ".local/bin/mod_a.py").is_symlink())
        self.assertFalse((self.home / ic.BIN_RELEASES / "current").exists())
        self._set_rev(1); self._install(); self._install()
        self._set_rev(2)
        with mock.patch.dict(os.environ, {ic.ATOMIC_FLAG: "0"}): self._install()
        d_reg = (self.home / ".local/bin").resolve()
        first = _imp(d_reg, "mod_a").REV
        self._set_rev(3)
        with mock.patch.dict(os.environ, {ic.ATOMIC_FLAG: "1"}): self._install()
        self.assertEqual(first, _imp(d_reg, "mod_b").REV)
        with mock.patch.dict(os.environ, {ic.ATOMIC_FLAG: "1"}): self._install()
        self.assertTrue(self._status()["in_sync"])
        self.assertEqual(subprocess.check_output([sys.executable, str(self.home / ".local/bin/entry.py")], text=True).strip(), "3 3")
    def test_second_install_waits_for_legacy_reader_drain_and_rollback_reports_errors(self):
        self._set_rev(1)
        with mock.patch.dict(os.environ, {ic.ATOMIC_FLAG: "0"}): self._install()
        d_old = (self.home / ".local/bin/entry.py").resolve().parent
        first = _imp(d_old, "mod_a").REV
        self._set_rev(2)
        with mock.patch.dict(os.environ, {ic.ATOMIC_FLAG: "1"}): self._install()
        with mock.patch.dict(os.environ, {ic.ATOMIC_FLAG: "1"}), mock.patch.object(ic, "legacy_bin_readers", return_value=[99999]):
            with self.assertRaisesRegex(RuntimeError, "legacy ~/.local/bin readers"):
                self._install()
        self.assertEqual(first, _imp(d_old, "mod_b").REV)
        with mock.patch.dict(os.environ, {ic.ATOMIC_FLAG: "1"}), mock.patch.object(ic, "legacy_bin_readers", return_value=[]):
            self._install()
        self.assertTrue(self._status()["in_sync"])
        self.assertFalse((self.home / ic.BIN_RELEASES / ".migrated-at").exists())
    def test_fresh_rollback_unlinks_current_even_if_restore_fails_and_reports_unlink_error(self):
        self._set_rev(1)
        pinned = []
        def smoke(home):
            pinned.append((home / ".local/bin/entry.py").resolve().parent)
            raise RuntimeError("smoke failed")
        with mock.patch.object(ic, "restore_files", side_effect=RuntimeError("restore boom")):
            with self.assertRaisesRegex(RuntimeError, "rollback incomplete.*restore boom"):
                self._install(healthy=smoke)
        self.assertFalse((self.home / ic.BIN_RELEASES / "current").exists())
        self.assertTrue((pinned[0] / "mod_b.py").is_file())
        real_unlink = os.unlink
        def deny_current(path, *args, **kw):
            if path == "current": raise PermissionError("denied")
            return real_unlink(path, *args, **kw)
        with mock.patch.object(os, "unlink", side_effect=deny_current):
            with self.assertRaisesRegex(RuntimeError, "rollback incomplete.*current unlink"):
                self._install(healthy=RuntimeError("smoke2"))
    def test_legacy_bin_readers_ignores_unmanaged_local_bin_processes(self):
        migrated_at = time.mktime(time.strptime("Wed Dec  9 19:13:35 2026", "%a %b %d %H:%M:%S %Y"))
        bin_dir = str(self.home / ".local/bin")
        ps_out = "\n".join([
            f"5044 Wed Dec  9 18:00:00 2026 {bin_dir}/node /tmp/app.js",
            f"8682 Wed Dec  9 18:05:00 2026 {bin_dir}/claude --resume 1234",
            f"8683 Wed Dec  9 18:06:00 2026 {bin_dir}/cursor-agent --disable-sigusr1",
            f"8684 Wed Dec  9 18:07:00 2026 {bin_dir}/ticket-other status",
            f"9001 Wed Dec  9 18:10:00 2026 {bin_dir}/ticket open",
            f"9002 Wed Dec  9 18:11:00 2026 /usr/bin/python3 {bin_dir}/core_policy.py",
            f"9003 Wed Dec  9 18:12:00 2026 {bin_dir}/coord tick",
            f"9004 Wed Dec  9 19:20:00 2026 {bin_dir}/coord tick",
        ]) + "\n"
        fake_pw = mock.Mock(pw_dir=str(self.home))
        fake_res = subprocess.CompletedProcess(args=["ps"], returncode=0, stdout=ps_out, stderr="")
        with mock.patch.object(ic.pwd, "getpwuid", return_value=fake_pw), mock.patch.object(ic.subprocess, "run", return_value=fake_res):
            self.assertEqual(ic.legacy_bin_readers(self.home, migrated_at, {"ticket", "core_policy.py", "coord"}), [9001, 9002, 9003])
            self.assertEqual(ic.legacy_bin_readers(self.home, migrated_at, None), [5044, 8682, 8683, 8684, 9001, 9002, 9003])
