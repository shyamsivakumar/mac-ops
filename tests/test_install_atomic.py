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
