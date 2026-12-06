"""Proof tests for overnight selftest relocation loader and installer support (Stage 2 P0.4b-1)."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import install_coordinator  # noqa: E402


def _load_overnight():
    path = ROOT / "coordinator/overnight/overnight"
    loader = importlib.machinery.SourceFileLoader("overnight_selftest_loader_test", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class TestOvernightSelftestLoader(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.overnight = _load_overnight()

    def setUp(self):
        self._prev_selftest = sys.modules.get("selftest")
        self.addCleanup(self._restore_selftest)

    def _restore_selftest(self):
        if self._prev_selftest is None:
            sys.modules.pop("selftest", None)
        else:
            sys.modules["selftest"] = self._prev_selftest

    def test_loads_sibling_selftest_when_present(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            script = root / "coordinator/overnight/overnight"
            script.parent.mkdir(parents=True)
            script.write_text("#!/usr/bin/env python3\n")
            (script.parent / "selftest.py").write_text(
                "import sys\n"
                "REGISTERED = sys.modules.get('selftest') is not None\n"
                "def main():\n"
                "    return ('sibling', __name__, REGISTERED)\n"
            )
            proof = root / "tests/overnight_selftest_proof.py"
            proof.parent.mkdir(parents=True)
            proof.write_text("def main():\n    return ('proof', __name__, True)\n")

            with mock.patch.object(self.overnight, "__file__", str(script)):
                result = self.overnight._run_selftest()
                loaded_file = Path(sys.modules["selftest"].__file__).resolve()

            self.assertEqual(result, ("sibling", "selftest", True))
            self.assertEqual(loaded_file, (script.parent / "selftest.py").resolve())

    def test_falls_back_to_proof_selftest_when_sibling_absent(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            script = root / "coordinator/overnight/overnight"
            script.parent.mkdir(parents=True)
            script.write_text("#!/usr/bin/env python3\n")
            proof = root / "tests/overnight_selftest_proof.py"
            proof.parent.mkdir(parents=True)
            proof.write_text(
                "import sys\n"
                "REGISTERED = sys.modules.get('selftest') is not None\n"
                "def main():\n"
                "    return ('proof', __name__, REGISTERED)\n"
            )

            with mock.patch.object(self.overnight, "__file__", str(script)):
                result = self.overnight._run_selftest()
                loaded_file = Path(sys.modules["selftest"].__file__).resolve()

            self.assertEqual(result, ("proof", "selftest", True))
            self.assertEqual(loaded_file, proof.resolve())

    def test_raises_file_not_found_when_neither_exists(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            script = root / "coordinator/overnight/overnight"
            script.parent.mkdir(parents=True)
            script.write_text("#!/usr/bin/env python3\n")

            with mock.patch.object(self.overnight, "__file__", str(script)):
                with self.assertRaises(FileNotFoundError) as ctx:
                    self.overnight._run_selftest()

            msg = str(ctx.exception)
            self.assertIn("selftest.py", msg)
            self.assertIn("overnight_selftest_proof.py", msg)

    def test_cleans_sys_modules_if_exec_module_raises(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            script = root / "coordinator/overnight/overnight"
            script.parent.mkdir(parents=True)
            script.write_text("#!/usr/bin/env python3\n")
            proof = root / "tests/overnight_selftest_proof.py"
            proof.parent.mkdir(parents=True)
            proof.write_text("raise RuntimeError('broken selftest')\n")

            sys.modules.pop("selftest", None)
            with mock.patch.object(self.overnight, "__file__", str(script)):
                with self.assertRaisesRegex(RuntimeError, "broken selftest"):
                    self.overnight._run_selftest()

            self.assertNotIn("selftest", sys.modules)


class TestInstallCoordinatorSelftestPlan(unittest.TestCase):
    def _make_checkout(self, root: Path, *, legacy: bool, proof: bool) -> Path:
        (root / "coordinator/bin").mkdir(parents=True)
        (root / "coordinator/overnight").mkdir(parents=True)
        (root / "coordinator/overnight/overnight").write_text("#!/usr/bin/env python3\n")
        if legacy:
            (root / "coordinator/overnight/selftest.py").write_text("# legacy\n")
        if proof:
            (root / "tests").mkdir(parents=True, exist_ok=True)
            (root / "tests/overnight_selftest_proof.py").write_text("# proof\n")
        return root

    def test_plan_prefers_legacy_selftest_without_duplicate(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            checkout = self._make_checkout(root / "repo", legacy=True, proof=True)
            home = root / "home"
            entries = [
                item for item in install_coordinator.plan(checkout, home)
                if item[1] == home / ".local/bin/selftest.py"
            ]
            self.assertEqual(
                entries,
                [(checkout / "coordinator/overnight/selftest.py", home / ".local/bin/selftest.py", 0o755)],
            )

    def test_plan_installs_proof_selftest_when_legacy_absent(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            checkout = self._make_checkout(root / "repo", legacy=False, proof=True)
            home = root / "home"
            entries = [
                item for item in install_coordinator.plan(checkout, home)
                if item[1] == home / ".local/bin/selftest.py"
            ]
            self.assertEqual(
                entries,
                [(checkout / "tests/overnight_selftest_proof.py", home / ".local/bin/selftest.py", 0o755)],
            )

    def test_plan_omits_selftest_when_neither_exists(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            checkout = self._make_checkout(root / "repo", legacy=False, proof=False)
            home = root / "home"
            entries = [
                item for item in install_coordinator.plan(checkout, home)
                if item[1] == home / ".local/bin/selftest.py"
            ]
            self.assertEqual(entries, [])


class TestInstallCoordinatorVerifyArchive(unittest.TestCase):
    def _fake_launchctl(self, labels):
        list_output = "PID\tStatus\tLabel\n" + "".join(f"-\t0\t{label}\n" for label in sorted(labels))
        disabled_output = "\ndisabled services = {\n\t}\n"
        orig_run = subprocess.run

        def dispatch(argv, *args, **kwargs):
            if argv[0] != "launchctl":
                return orig_run(argv, *args, **kwargs)
            stdout = list_output if argv[1] == "list" else disabled_output
            return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr="")

        return mock.patch.object(install_coordinator.subprocess, "run", side_effect=dispatch)

    def test_verify_archives_relocated_selftest_proof_and_detects_drift(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            home = base / "home"
            home.mkdir()
            checkout = base / "checkout"
            subprocess.run(
                ["git", "clone", "--quiet", "--shared", "--template=", str(ROOT), str(checkout)],
                check=True,
                timeout=30,
            )
            labels = {
                label for data, _ in install_coordinator.render_plists(checkout, home)
                if (label := install_coordinator.plist_label(data)) and label.startswith("dev.coordinator.")
            }

            archive_calls: list[list[str]] = []
            orig_check_output = subprocess.check_output

            def spy_check_output(argv, *args, **kwargs):
                if len(argv) >= 4 and argv[0] == "git" and argv[3] == "archive":
                    archive_calls.append(list(argv))
                return orig_check_output(argv, *args, **kwargs)

            def write_matching_install():
                for target, data, mode in install_coordinator.changes(checkout, home, home / "coordinator"):
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                    target.chmod(mode)

            with mock.patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(home / "journal")}), \
                 mock.patch.object(install_coordinator, "require_real_home"), \
                 self._fake_launchctl(labels), \
                 mock.patch.object(install_coordinator.subprocess, "check_output", side_effect=spy_check_output):
                if (checkout / install_coordinator.SELFTEST_PROOF_PATH).is_file():
                    subprocess.run(
                        ["git", "-C", str(checkout), "mv",
                         install_coordinator.SELFTEST_PROOF_PATH, "coordinator/overnight/selftest.py"],
                        check=True,
                        timeout=30,
                    )
                    subprocess.run(
                        ["git", "-C", str(checkout),
                         "-c", "user.name=Test", "-c", "user.email=test@example.com",
                         "commit", "-q", "-m", "restore legacy selftest path"],
                        check=True,
                        timeout=30,
                    )
                # Before relocation: archive does not include tests/overnight_selftest_proof.py.
                write_matching_install()
                before = install_coordinator.verify(
                    checkout, home, home / "coordinator", main_ref="HEAD", fetch=False, session=lambda _: None
                )
                self.assertTrue(before["match"], before)
                self.assertNotIn(install_coordinator.SELFTEST_PROOF_PATH, archive_calls[-1])

                # Simulate PR 2 relocation in the cloned repo.
                subprocess.run(
                    ["git", "-C", str(checkout), "mv",
                     "coordinator/overnight/selftest.py", install_coordinator.SELFTEST_PROOF_PATH],
                    check=True,
                    timeout=30,
                )
                subprocess.run(
                    ["git", "-C", str(checkout),
                     "-c", "user.name=Test", "-c", "user.email=test@example.com",
                     "commit", "-q", "-m", "relocate selftest"],
                    check=True,
                    timeout=30,
                )
                write_matching_install()
                after = install_coordinator.verify(
                    checkout, home, home / "coordinator", main_ref="HEAD", fetch=False, session=lambda _: None
                )
                self.assertTrue(after["match"], after)
                self.assertEqual(after["differ"], [])
                self.assertIn(install_coordinator.SELFTEST_PROOF_PATH, archive_calls[-1])

                # Drift on ~/.local/bin/selftest.py must be caught against archived proof file.
                installed_selftest = home / ".local/bin/selftest.py"
                installed_selftest.write_bytes(installed_selftest.read_bytes() + b"\n# drift\n")
                drifted = install_coordinator.verify(
                    checkout, home, home / "coordinator", main_ref="HEAD", fetch=False, session=lambda _: None
                )
                self.assertFalse(drifted["match"])
                self.assertIn(str(installed_selftest), drifted["differ"])


class TestSelftestRelocated(unittest.TestCase):
    def test_selftest_relocated_out_of_runtime(self):
        import json

        sys.path.insert(0, str(ROOT / "coordinator" / "bin"))
        import proof_run

        self.assertFalse((ROOT / "coordinator" / "overnight" / "selftest.py").exists())
        self.assertTrue((ROOT / "tests" / "overnight_selftest_proof.py").is_file())
        self.assertIn("tests/overnight_selftest_proof.py", proof_run.SELFTEST_PATHS)
        tickets = json.loads((ROOT / "coordinator" / "config" / "tickets.json").read_text())
        hot_files = tickets["repos"]["shyamsivakumar/mac-ops"]["hotFiles"]
        self.assertIn("tests/overnight_selftest_proof.py", hot_files)
        self.assertNotIn("coordinator/overnight/selftest.py", hot_files)


if __name__ == "__main__":
    unittest.main()
