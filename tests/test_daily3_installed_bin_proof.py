import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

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
            empty_home = Path(tmp).resolve() / "empty_home"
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

            # Unrelated ModuleNotFoundError in post (alarms missing journal) keeps its traceback
            home5, daily3_5, local_bin5 = _setup_installed_tree(base / "case_alarms_missing_journal")
            shutil.copy2(OVERNIGHT_SRC / "alarms.py", local_bin5 / "alarms.py")
            (home5 / "Code/coordinator/decisions.json").write_text(json.dumps({"items": []}), encoding="utf-8")
            res5 = subprocess.run(
                [sys.executable, str(daily3_5), "post"],
                cwd=str(base),
                env=_clean_env(home5),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertNotEqual(res5.returncode, 0)
            self.assertIn("Traceback", res5.stderr)
            self.assertIn("journal", res5.stderr)

    def test_sys_modules_and_sys_path_shadowing_load_selected_origin(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home, daily3_copy, local_bin = _setup_installed_tree(base)
            shadow_dir = base / "shadow"
            shadow_dir.mkdir()
            (shadow_dir / "learner.py").write_text("SHADOW = True\n", encoding="utf-8")
            (shadow_dir / "tickets_config.py").write_text("SHADOW = True\n", encoding="utf-8")

            script = (
                "import sys, types\n"
                "from pathlib import Path\n"
                f"shadow_dir = {str(shadow_dir)!r}\n"
                f"local_bin = {str(local_bin)!r}\n"
                f"sys.path.insert(0, {str(daily3_copy.parent)!r})\n"
                "import daily3\n"
                "# Collision 1: preloaded unrelated learner in sys.modules\n"
                "fake = types.ModuleType('learner')\n"
                "fake.__file__ = str(Path(shadow_dir) / 'learner.py')\n"
                "sys.modules['learner'] = fake\n"
                "lr = daily3._cmod('learner')\n"
                "assert lr is not fake, 'returned preloaded fake module'\n"
                "assert Path(lr.__file__).resolve() == (Path(local_bin) / 'learner.py').resolve()\n"
                "assert hasattr(lr, 'daily_lessons')\n"
                "# Collision 2: earlier sys.path entry shadows bin dir already later on sys.path\n"
                "sys.modules.pop('tickets_config', None)\n"
                "sys.modules.pop('learner', None)\n"
                "sys.path = [shadow_dir, str(daily3.HERE), local_bin] + [p for p in sys.path if p not in (shadow_dir, local_bin)]\n"
                "tc = daily3._cmod('tickets_config')\n"
                "lr2 = daily3._cmod('learner')\n"
                "assert Path(tc.__file__).resolve() == (Path(local_bin) / 'tickets_config.py').resolve()\n"
                "assert Path(lr2.__file__).resolve() == (Path(local_bin) / 'learner.py').resolve()\n"
                "assert not getattr(tc, 'SHADOW', False) and not getattr(lr2, 'SHADOW', False)\n"
                "print('SHADOW_OK')\n"
            )
            probe = subprocess.run(
                [sys.executable, "-c", script],
                cwd=str(base),
                env=_clean_env(home),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(probe.returncode, 0, msg=f"stdout={probe.stdout!r}\nstderr={probe.stderr!r}")
            self.assertIn("SHADOW_OK", probe.stdout)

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

            # Bad module names + mid-wait removal in an isolated subprocess (no parent sys.path pollution)
            repo_bin.unlink()
            repo_bin.mkdir(parents=True)
            for mod in ("tickets_config.py", "core_store.py"):
                shutil.copy2(BIN_SRC / mod, repo_bin / mod)

            script = (
                "import shutil, sys\n"
                "from pathlib import Path\n"
                f"repo_bin = Path({str(repo_bin)!r})\n"
                f"local_bin = Path({str(local_bin)!r})\n"
                f"sys.path.insert(0, {str(daily3_copy.parent)!r})\n"
                "import daily3\n"
                "for bad in ('', None, '../escape', 'bad.name'):\n"
                "    try:\n"
                "        daily3._cmod(bad)\n"
                "        raise AssertionError(f'accepted bad name {bad!r}')\n"
                "    except ValueError:\n"
                "        pass\n"
                "shutil.rmtree(repo_bin)\n"
                "loaded = daily3._cmod('learner')\n"
                "assert Path(loaded.__file__).resolve() == (local_bin / 'learner.py').resolve()\n"
                "shutil.rmtree(local_bin)\n"
                "sys.modules.pop('learner', None)\n"
                "try:\n"
                "    daily3._cmod('learner')\n"
                "    raise AssertionError('expected ModuleNotFoundError')\n"
                "except ModuleNotFoundError as exc:\n"
                "    msg = str(exc)\n"
                "    assert str(repo_bin.resolve()) in msg, msg\n"
                "    assert str(local_bin.resolve()) in msg, msg\n"
                "print('MID_WAIT_OK')\n"
            )
            probe = subprocess.run(
                [sys.executable, "-c", script],
                cwd=str(base),
                env=_clean_env(home),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(probe.returncode, 0, msg=f"stdout={probe.stdout!r}\nstderr={probe.stderr!r}")
            self.assertIn("MID_WAIT_OK", probe.stdout)


if __name__ == "__main__":
    unittest.main()
