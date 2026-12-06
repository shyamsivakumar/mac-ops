from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import install_coordinator as ic


def _imp(folder: Path, name: str):
    spec = importlib.util.spec_from_file_location(f"_t_{name}_{time.time_ns()}", folder / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestAtomicInstall(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        root = Path(self._td.name).resolve()
        self.home, self.co, self.coord = root / "home", root / "co", root / "coord"
        for folder in (self.home, self.co / "coordinator/config", self.coord, *ic.overnight_dirs(self.coord)):
            folder.mkdir(parents=True, exist_ok=True)
        (self.co / "coordinator/config/factory.json").write_text('{"arms": {}}')
        self.src: dict[str, Path] = {}

    def _set_rev(self, rev: int, *, extra: bool = False, paused_entry: bool = False):
        entry = (
            "import sys, mod_a\n"
            "print('READY', flush=True)\n"
            "sys.stdin.readline()\n"
            "import mod_b\n"
            "print(mod_a.REV, mod_b.REV, flush=True)\n"
            if paused_entry
            else "import mod_a, mod_b\nprint(mod_a.REV, mod_b.REV)\n"
        )
        files = {
            "entry.py": entry,
            "mod_a.py": f"REV = {rev} # {'a' * rev}\n",
            "mod_b.py": f"REV = {rev} # {'b' * rev}\n",
        }
        if extra:
            files["mod_c.py"] = f"REV = {rev}\n"
        self.src = {name: self.co / name for name in files}
        for name, body in files.items():
            (self.co / name).write_text(body)

    def _run(self, fn, *, healthy=None, src_override=None):
        buf = io.StringIO()

        def planned(_co, home):
            items = src_override if src_override is not None else self.src
            return [(path, home / ".local/bin" / name, 0o755) for name, path in sorted(items.items())]

        with contextlib.ExitStack() as stack, contextlib.redirect_stdout(buf):
            for name, kw in (
                ("require_main_source", {"return_value": "a" * 40}),
                ("require_real_home", {}),
                ("plan", {"side_effect": planned}),
                ("render_plists", {"return_value": []}),
                ("shim_item", {"return_value": None}),
                ("gitignore_item", {"return_value": None}),
                ("manual_monitors", {"return_value": []}),
                ("require_healthy", {"side_effect": healthy}),
            ):
                stack.enter_context(mock.patch.object(ic, name, **kw))
            for attr in ("HILLCLIMB_FILES", "LOOP_FILES"):
                stack.enter_context(mock.patch.object(ic, attr, ()))
            stack.enter_context(mock.patch.object(Path, "home", return_value=self.home))
            fn()
        return buf.getvalue()

    def _install(self, **kw):
        return self._run(lambda: ic.install(self.co, False, self.home, self.coord), **kw)

    def _status(self):
        return json.loads(self._run(lambda: ic.status(self.co, self.coord, smoke=False)))

    def test_subprocess_forced_switch_between_imports_and_concurrent_loop(self):
        self._set_rev(1, paused_entry=True)
        self._install()
        proc = subprocess.Popen(
            [sys.executable, str(self.home / ".local/bin/entry.py")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            self.assertEqual(proc.stdout.readline().strip(), "READY")
            self._set_rev(2, paused_entry=True)
            self._install()
            out, err = proc.communicate("go\n", timeout=10)
            self.assertEqual(proc.returncode, 0, err)
            self.assertEqual(out.strip(), "1 1")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
        after = subprocess.run(
            [sys.executable, str(self.home / ".local/bin/entry.py")],
            input="go\n", capture_output=True, text=True, check=True, timeout=10,
        )
        self.assertEqual(after.stdout.splitlines(), ["READY", "2 2"])

        stop, seen, mixed = threading.Event(), set(), []

        def reader():
            while not stop.is_set():
                folder = (self.home / ".local/bin/entry.py").resolve().parent
                a = _imp(folder, "mod_a").REV
                time.sleep(0.002)
                b = _imp(folder, "mod_b").REV
                seen.add((a, b))
                if a != b:
                    mixed.append((a, b))

        t = threading.Thread(target=reader)
        t.start()
        try:
            for rev in (3, 4, 5):
                self._set_rev(rev, extra=(rev == 5))
                self._install()
                time.sleep(0.01)
        finally:
            stop.set()
            t.join(timeout=5)
        self.assertEqual(mixed, [])
        self.assertIn((5, 5), seen)
        self.assertGreaterEqual(len(seen), 2)

    def test_first_migration_from_regular_files_has_no_mixed_revisions(self):
        self._set_rev(1)
        with mock.patch.dict(os.environ, {ic.ATOMIC_FLAG: "0"}):
            self._install()
        self.assertFalse((self.home / ".local/bin/mod_a.py").is_symlink())
        stop, seen, mixed = threading.Event(), set(), []

        def reader():
            while not stop.is_set():
                folder = (self.home / ".local/bin/entry.py").resolve().parent
                a = _imp(folder, "mod_a").REV
                time.sleep(0.002)
                b = _imp(folder, "mod_b").REV
                seen.add((a, b))
                if a != b:
                    mixed.append((a, b))

        t = threading.Thread(target=reader)
        t.start()
        try:
            self._set_rev(2)
            self._install()
            time.sleep(0.01)
        finally:
            stop.set()
            t.join(timeout=5)
        self.assertEqual(mixed, [])
        self.assertIn((2, 2), seen)
        self.assertTrue((self.home / ".local/bin/mod_a.py").is_symlink())

    def test_failed_staging_keeps_old_install_and_noop_on_same_revision(self):
        self._set_rev(1)
        self._install()
        self.assertTrue(self._status()["in_sync"])
        cur_link = self.home / ic.BIN_RELEASES / "current"
        rel_dir = self.home / ic.BIN_RELEASES / "releases"
        snap = (os.readlink(cur_link), sorted(p.name for p in rel_dir.iterdir()))
        self.assertIn("Wrote 0 coordinator files.", self._install())
        self.assertEqual((os.readlink(cur_link), sorted(p.name for p in rel_dir.iterdir())), snap)

        self._set_rev(2)
        real_write_fd, calls = ic._write_fd, [0]

        def fail_second(parent, target_name, data, mode):
            if target_name in ("entry.py", "mod_a.py", "mod_b.py"):
                calls[0] += 1
                if calls[0] == 2:
                    raise OSError("disk full")
            return real_write_fd(parent, target_name, data, mode)

        with mock.patch.object(ic, "_write_fd", side_effect=fail_second), self.assertRaises(RuntimeError):
            self._install()
        self.assertTrue((self.home / ".local/bin/mod_a.py").read_text().startswith("REV = 1"))
        self.assertFalse(any(p.name.startswith(".stage-") for p in rel_dir.iterdir()))
        st = self._status()
        self.assertFalse(st["in_sync"])
        self.assertIn(str(self.home / ".local/bin/mod_a.py"), st["differs"])

    def test_smoke_rollback_retains_published_release_for_in_flight_reader(self):
        self._set_rev(1, paused_entry=True)
        self._install()
        cur_link = self.home / ic.BIN_RELEASES / "current"
        rev1_link = os.readlink(cur_link)

        self._set_rev(2, paused_entry=True)
        in_flight: list[subprocess.Popen] = []

        def smoke_then_fail(_home):
            proc = subprocess.Popen(
                [sys.executable, str(self.home / ".local/bin/entry.py")],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            in_flight.append(proc)
            self.assertEqual(proc.stdout.readline().strip(), "READY")
            raise RuntimeError("smoke failed")

        with self.assertRaises(RuntimeError):
            self._install(healthy=smoke_then_fail)
        self.assertEqual(os.readlink(cur_link), rev1_link)
        proc = in_flight[0]
        try:
            out, err = proc.communicate("go\n", timeout=10)
            self.assertEqual(proc.returncode, 0, err)
            self.assertEqual(out.strip(), "2 2")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

    def test_off_switch_converts_unchanged_entrypoint_and_rolls_back_links(self):
        self._set_rev(1)
        self._install()
        # Change only mod_a and mod_b; leave entry.py byte-identical.
        self._set_rev(2)
        with mock.patch.dict(os.environ, {ic.ATOMIC_FLAG: "0"}), self.assertRaises(RuntimeError):
            self._install(healthy=RuntimeError("smoke failed"))
        for name in ("entry.py", "mod_a.py", "mod_b.py"):
            self.assertTrue((self.home / ".local/bin" / name).is_symlink())
        self.assertEqual(
            subprocess.check_output([sys.executable, str(self.home / ".local/bin/entry.py")], text=True).strip(),
            "1 1",
        )
        with mock.patch.dict(os.environ, {ic.ATOMIC_FLAG: "0"}):
            self._install()
        for name in ("entry.py", "mod_a.py", "mod_b.py"):
            self.assertFalse((self.home / ".local/bin" / name).is_symlink())
        self.assertTrue(self._status()["in_sync"])
        self.assertEqual(
            subprocess.check_output([sys.executable, str(self.home / ".local/bin/entry.py")], text=True).strip(),
            "2 2",
        )

    def test_overlapping_installers_serialize_without_clobbering_success(self):
        self._set_rev(1)
        self._install()
        rev2_co, rev3_co = self.co / "rev2", self.co / "rev3"
        for folder, rev in ((rev2_co, 2), (rev3_co, 3)):
            (folder / "coordinator/config").mkdir(parents=True)
            (folder / "coordinator/config/factory.json").write_text('{"arms": {}}')
            (folder / "entry.py").write_text("import mod_a, mod_b\nprint(mod_a.REV, mod_b.REV)\n")
            (folder / "mod_a.py").write_text(f"REV = {rev}\n")
            (folder / "mod_b.py").write_text(f"REV = {rev}\n")

        in_smoke = threading.Event()
        a_err: list[BaseException] = []
        b_err: list[BaseException] = []

        def planned(co, home):
            return [(co / n, home / ".local/bin" / n, 0o755) for n in ("entry.py", "mod_a.py", "mod_b.py")]

        def healthy(home):
            if "REV = 2" in (home / ".local/bin/mod_a.py").read_text():
                in_smoke.set()
                time.sleep(0.08)
                return
            raise RuntimeError("b failed")

        with contextlib.ExitStack() as stack, contextlib.redirect_stdout(io.StringIO()):
            for name, kw in (
                ("require_main_source", {"return_value": "a" * 40}),
                ("require_real_home", {}),
                ("plan", {"side_effect": planned}),
                ("render_plists", {"return_value": []}),
                ("shim_item", {"return_value": None}),
                ("gitignore_item", {"return_value": None}),
                ("manual_monitors", {"return_value": []}),
                ("require_healthy", {"side_effect": healthy}),
            ):
                stack.enter_context(mock.patch.object(ic, name, **kw))
            for attr in ("HILLCLIMB_FILES", "LOOP_FILES"):
                stack.enter_context(mock.patch.object(ic, attr, ()))
            stack.enter_context(mock.patch.object(Path, "home", return_value=self.home))

            def run_a():
                try:
                    ic.install(rev2_co, False, self.home, self.coord)
                except BaseException as exc:
                    a_err.append(exc)

            def run_b():
                in_smoke.wait(timeout=5)
                try:
                    ic.install(rev3_co, False, self.home, self.coord)
                except RuntimeError as exc:
                    b_err.append(exc)

            ta, tb = threading.Thread(target=run_a), threading.Thread(target=run_b)
            ta.start()
            tb.start()
            ta.join(timeout=10)
            tb.join(timeout=10)

        self.assertEqual(a_err, [])
        self.assertEqual(len(b_err), 1)
        self.assertEqual(
            subprocess.check_output([sys.executable, str(self.home / ".local/bin/entry.py")], text=True).strip(),
            "2 2",
        )

    def test_bad_symlinks_refused(self):
        self._set_rev(1)
        self._install()
        bad_bin = self.home / ".local/bin/mod_a.py"
        bad_bin.unlink()
        bad_bin.symlink_to("/etc/hosts")
        with self.assertRaises(ValueError):
            ic.read_regular(bad_bin, self.home)
        cur_link = self.home / ic.BIN_RELEASES / "current"
        cur_link.unlink()
        cur_link.symlink_to("/etc")
        with self.assertRaises(ValueError):
            ic.current_release_dir(self.home)
