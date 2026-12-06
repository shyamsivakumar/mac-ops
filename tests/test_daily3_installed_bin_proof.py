import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
HILLCLIMB_SRC = ROOT / "coordinator/evals/hillclimb"
BIN_SRC = ROOT / "coordinator/bin"
OVERNIGHT_SRC = ROOT / "coordinator/overnight"
CONFIG_SRC = ROOT / "coordinator/config/tickets.json"

INSTALLED_BIN_MODULES = (
    "tickets_config.py",
    "core_store.py",
    "learner.py",
    "core_status.py",
)


def _clean_env(home: Path, **extra: str) -> dict:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
    }
    env.update(extra)
    return env


def _setup_installed_tree(base: Path, *, copy_modules=INSTALLED_BIN_MODULES, copy_alarms=False):
    home = base / "home"
    evals_dir = home / "Code/coordinator/evals/hillclimb"
    local_bin = home / ".local/bin"
    coord_cfg = home / ".coordinator"
    evals_dir.mkdir(parents=True)
    local_bin.mkdir(parents=True)
    coord_cfg.mkdir(parents=True)

    for name in ("daily3.py", "build_labels.py"):
        shutil.copy2(HILLCLIMB_SRC / name, evals_dir / name)
    (evals_dir / "labels.jsonl").write_text("", encoding="utf-8")
    shutil.copy2(CONFIG_SRC, coord_cfg / "tickets.json")

    for mod in copy_modules:
        shutil.copy2(BIN_SRC / mod, local_bin / mod)
    if copy_alarms:
        shutil.copy2(OVERNIGHT_SRC / "alarms.py", local_bin / "alarms.py")
        shutil.copy2(BIN_SRC / "journal.py", local_bin / "journal.py")

    return home, evals_dir / "daily3.py", local_bin


def _load_daily3_from(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Daily3InstalledBinProofTests(unittest.TestCase):
    def test_installed_layout_learn_dry_run_imports_from_local_bin(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home, daily3_copy, local_bin = _setup_installed_tree(base)
            repo_bin = home / "Code/coordinator/bin"
            self.assertFalse(repo_bin.exists())

            res = subprocess.run(
                [sys.executable, str(daily3_copy), "learn", "--dry-run", "--day", "2026-12-04"],
                cwd=str(base),
                env=_clean_env(home),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(res.returncode, 0, msg=f"stdout={res.stdout!r}\nstderr={res.stderr!r}")
            self.assertNotIn("ModuleNotFoundError", res.stderr)
            self.assertIn("2026-12-04", res.stdout)
            self.assertFalse((daily3_copy.parent / "daily_trace_filed.jsonl").exists())
            self.assertFalse((daily3_copy.parent / "morning-report-2026-12-04.md").exists())

            (local_bin / "ticket").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
            probe = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    (
                        f"import sys; sys.path.insert(0, {str(daily3_copy.parent)!r}); "
                        "import daily3; "
                        "tc = daily3._cmod('tickets_config'); "
                        "lr = daily3._cmod('learner'); "
                        "print(daily3.BIN_DIR); print(tc.__file__); print(lr.__file__); "
                        "print(daily3._resolve_bin_dir('ticket') / 'ticket')"
                    ),
                ],
                cwd=str(base),
                env=_clean_env(home),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(probe.returncode, 0, msg=probe.stderr)
            lines = probe.stdout.strip().splitlines()
            self.assertEqual(Path(lines[0]).resolve(), local_bin.resolve())
            self.assertEqual(Path(lines[1]).resolve(), (local_bin / "tickets_config.py").resolve())
            self.assertEqual(Path(lines[2]).resolve(), (local_bin / "learner.py").resolve())
            self.assertEqual(Path(lines[3]).resolve(), (local_bin / "ticket").resolve())

    def test_installed_layout_post_nothing_to_ask_exits_zero_without_filing(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home, daily3_copy, _ = _setup_installed_tree(base, copy_alarms=True)
            decisions = home / "Code/coordinator/decisions.json"
            decisions.write_text(json.dumps({"items": []}), encoding="utf-8")

            res = subprocess.run(
                [sys.executable, str(daily3_copy), "post"],
                cwd=str(base),
                env=_clean_env(home),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(res.returncode, 0, msg=f"stdout={res.stdout!r}\nstderr={res.stderr!r}")
            self.assertIn("nothing to ask", res.stdout)
            self.assertFalse((daily3_copy.parent / "daily_trace_filed.jsonl").exists())
            reports = list(daily3_copy.parent.glob("morning-report-*.md"))
            self.assertEqual(len(reports), 1, msg=f"expected learner report, got {reports}")

    def test_repo_layout_still_works_without_local_bin(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty_home = Path(tmp) / "empty_home"
            empty_home.mkdir()
            repo_daily3 = HILLCLIMB_SRC / "daily3.py"
            res = subprocess.run(
                [sys.executable, str(repo_daily3), "learn", "--dry-run", "--day", "2026-12-04"],
                cwd=str(ROOT),
                env=_clean_env(empty_home),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(res.returncode, 0, msg=f"stdout={res.stdout!r}\nstderr={res.stderr!r}")
            self.assertNotIn("ModuleNotFoundError", res.stderr)
            self.assertIn("2026-12-04", res.stdout)

            probe = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    (
                        f"import sys; sys.path.insert(0, {str(HILLCLIMB_SRC)!r}); "
                        "import daily3; "
                        "tc = daily3._cmod('tickets_config'); "
                        "lr = daily3._cmod('learner'); "
                        "print(daily3.BIN_DIR); print(tc.__file__); print(lr.__file__)"
                    ),
                ],
                cwd=str(ROOT),
                env=_clean_env(empty_home),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(probe.returncode, 0, msg=probe.stderr)
            lines = probe.stdout.strip().splitlines()
            self.assertEqual(Path(lines[0]).resolve(), BIN_SRC.resolve())
            self.assertEqual(Path(lines[1]).resolve(), (BIN_SRC / "tickets_config.py").resolve())
            self.assertEqual(Path(lines[2]).resolve(), (BIN_SRC / "learner.py").resolve())

    def test_missing_module_in_both_bin_dirs_reports_paths_tried(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home, daily3_copy, local_bin = _setup_installed_tree(base, copy_modules=())
            repo_bin = home / "Code/coordinator/bin"

            res = subprocess.run(
                [sys.executable, str(daily3_copy), "learn", "--dry-run", "--day", "2026-12-04"],
                cwd=str(base),
                env=_clean_env(home),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertNotIn("Traceback", res.stderr)
            self.assertIn("tickets_config", res.stderr)
            self.assertIn(str(repo_bin.resolve()), res.stderr)
            self.assertIn(str(local_bin.resolve()), res.stderr)

    def test_partial_and_multi_dir_layouts_and_missing_dependency(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()

            # Empty repo bin dir beside installed evals still falls back to ~/.local/bin
            home1, daily3_1, _ = _setup_installed_tree(base / "case_empty_repo_bin")
            (home1 / "Code/coordinator/bin").mkdir(parents=True)
            res1 = subprocess.run(
                [sys.executable, str(daily3_1), "learn", "--dry-run", "--day", "2026-12-04"],
                cwd=str(base),
                env=_clean_env(home1),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(res1.returncode, 0, msg=res1.stderr)

            # Multi-value split: tickets_config in repo bin, learner in ~/.local/bin
            home2, daily3_2, _ = _setup_installed_tree(
                base / "case_split",
                copy_modules=("learner.py", "core_status.py"),
            )
            repo_bin2 = home2 / "Code/coordinator/bin"
            repo_bin2.mkdir(parents=True)
            for mod in ("tickets_config.py", "core_store.py"):
                shutil.copy2(BIN_SRC / mod, repo_bin2 / mod)
            res2 = subprocess.run(
                [sys.executable, str(daily3_2), "learn", "--dry-run", "--day", "2026-12-04"],
                cwd=str(base),
                env=_clean_env(home2),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(res2.returncode, 0, msg=res2.stderr)

            # Partial failure: tickets_config present, learner missing in both dirs
            home3, daily3_3, local_bin3 = _setup_installed_tree(
                base / "case_missing_learner",
                copy_modules=("tickets_config.py", "core_store.py"),
            )
            repo_bin3 = home3 / "Code/coordinator/bin"
            res3 = subprocess.run(
                [sys.executable, str(daily3_3), "learn", "--dry-run", "--day", "2026-12-04"],
                cwd=str(base),
                env=_clean_env(home3),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertNotEqual(res3.returncode, 0)
            self.assertNotIn("Traceback", res3.stderr)
            self.assertIn("learner", res3.stderr)
            self.assertIn(str(repo_bin3.resolve()), res3.stderr)
            self.assertIn(str(local_bin3.resolve()), res3.stderr)

            # Partial failure: tickets_config present but dependency core_store missing
            home4, daily3_4, local_bin4 = _setup_installed_tree(
                base / "case_missing_dep",
                copy_modules=("tickets_config.py",),
            )
            res4 = subprocess.run(
                [sys.executable, str(daily3_4), "learn", "--dry-run", "--day", "2026-12-04"],
                cwd=str(base),
                env=_clean_env(home4),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertNotEqual(res4.returncode, 0)
            self.assertNotIn("Traceback", res4.stderr)
            self.assertIn("core_store", res4.stderr)
            self.assertIn(str(local_bin4.resolve()), res4.stderr)

    def test_bad_input_and_mid_wait_state_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home, daily3_copy, local_bin = _setup_installed_tree(base)
            # Bad path shape: repo bin path is a regular file, not a directory
            repo_bin = home / "Code/coordinator/bin"
            repo_bin.write_text("not a directory", encoding="utf-8")
            res = subprocess.run(
                [sys.executable, str(daily3_copy), "learn", "--dry-run", "--day", "2026-12-04"],
                cwd=str(base),
                env=_clean_env(home),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(res.returncode, 0, msg=res.stderr)

            # Bad module names rejected cleanly; mid-wait removal of repo_bin falls back or fails clearly
            repo_bin.unlink()
            repo_bin.mkdir(parents=True)
            for mod in ("tickets_config.py", "core_store.py"):
                shutil.copy2(BIN_SRC / mod, repo_bin / mod)

            with mock.patch.dict(os.environ, {"HOME": str(home)}):
                mod = _load_daily3_from(daily3_copy, "daily3_installed_proof_mod")
                for bad in ("", None, "../escape", "bad.name"):
                    with self.assertRaises(ValueError):
                        mod._cmod(bad)

                # Mid-wait state change: repo_bin disappears after module load before learner import
                shutil.rmtree(repo_bin)
                saved_sys_path = list(sys.path)
                saved_learner = sys.modules.pop("learner", None)
                saved_core_status = sys.modules.pop("core_status", None)
                try:
                    loaded = mod._cmod("learner")
                    self.assertEqual(Path(loaded.__file__).resolve(), (local_bin / "learner.py").resolve())

                    # Mid-wait removal of ~/.local/bin as well reports both tried paths
                    shutil.rmtree(local_bin)
                    sys.modules.pop("learner", None)
                    with self.assertRaises(ModuleNotFoundError) as ctx:
                        mod._cmod("learner")
                    self.assertIn(str(repo_bin.resolve()), str(ctx.exception))
                    self.assertIn(str(local_bin.resolve()), str(ctx.exception))
                finally:
                    sys.path[:] = saved_sys_path
                    if saved_learner is not None:
                        sys.modules["learner"] = saved_learner
                    else:
                        sys.modules.pop("learner", None)
                    if saved_core_status is not None:
                        sys.modules["core_status"] = saved_core_status
                    else:
                        sys.modules.pop("core_status", None)


if __name__ == "__main__":
    unittest.main()
