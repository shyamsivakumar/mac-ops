import json
import os
import stat
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from tests.test_install_verified_live_proof import ROOT, coordinator_labels, fake_launchctl, inst


class InstallConfigDrift(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve()
        self.runtime = self.home / "coordinator"
        self.tickets = self.home / ".coordinator/tickets.json"
        for target, data, mode in inst.changes(ROOT, self.home, self.runtime):
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            target.chmod(mode)
        self.defaults = json.loads(self.tickets.read_bytes())
        self.labels = coordinator_labels()
        env = mock.patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(self.home / "journal")})
        env.start()
        self.addCleanup(env.stop)

    def verify(self):
        with mock.patch.object(inst, "require_real_home"), fake_launchctl(self.labels):
            return inst.verify(
                ROOT, self.home, self.runtime, main_ref="HEAD", fetch=False, session=lambda _: None
            )

    def install(self, smoke_error=None):
        with ExitStack() as stack:
            stack.enter_context(redirect_stdout(StringIO()))
            for name, value in (
                ("require_main_source", "test-source"),
                ("require_real_home", None),
                ("retire_jobs", []),
                ("converge_jobs", None),
                ("reload_jobs", []),
                ("manual_monitors", []),
            ):
                stack.enter_context(mock.patch.object(inst, name, return_value=value))
            stack.enter_context(mock.patch.object(inst, "require_healthy", side_effect=smoke_error))
            inst.install(ROOT, False, self.home, self.runtime)

    def write_config(self, config):
        self.tickets.write_text(json.dumps(config) + "\n")
        self.tickets.chmod(0o600)

    def test_verify_names_missing_keys_until_one_install_fills_them(self):
        local = json.loads(self.tickets.read_bytes())
        del local["limits"]
        del local["templateDefaults"]["Standing instruction"]
        local["templateDefaults"]["Local instruction"] = "Keep this"
        local["template"] = []
        local["repos"]["shyamsivakumar/mac-ops"]["projectId"] = None
        self.write_config(local)

        before = self.verify()
        print(f"Before install: match={before['match']}, differ={before['differ']}")
        self.assertFalse(before["match"], f"config_key_drift: {before['differ']}")
        self.assertIn("limits.maxCodeFiles", before["differ"])
        self.assertIn("limits.maxCodeLines", before["differ"])
        self.assertIn("templateDefaults.Standing instruction", before["differ"])

        self.install()

        expected = {
            **local,
            "limits": self.defaults["limits"],
            "templateDefaults": {**self.defaults["templateDefaults"], **local["templateDefaults"]},
        }
        self.assertEqual(json.loads(self.tickets.read_bytes()), expected)
        self.assertEqual(stat.S_IMODE(self.tickets.stat().st_mode), 0o600)
        after = self.verify()
        print(f"After install: match={after['match']}, differ={after['differ']}; local values preserved")
        self.assertTrue(after["match"])
        self.assertEqual(after["differ"], [])
        self.assertEqual(inst.changes(ROOT, self.home, self.runtime), [])

    def test_existing_repo_drift_and_blocking_values_remain_visible(self):
        local = json.loads(self.tickets.read_bytes())
        local["templateDefaults"] = None
        local["repos"]["shyamsivakumar/mac-ops"]["key"] = "local"
        self.write_config(local)
        original = self.tickets.read_bytes()

        self.install()

        self.assertEqual(self.tickets.read_bytes(), original)
        result = self.verify()
        self.assertFalse(result["match"])
        self.assertIn("templateDefaults.Standing instruction", result["differ"])
        self.assertIn("repos.shyamsivakumar/mac-ops.key", result["differ"])

    def test_bad_live_config_never_gets_replaced(self):
        for invalid in (b"{", b"[]"):
            with self.subTest(invalid=invalid):
                self.tickets.write_bytes(invalid)
                with self.assertRaises(ValueError):
                    self.verify()
                with self.assertRaises(ValueError):
                    self.install()
                self.assertEqual(self.tickets.read_bytes(), invalid)

    def test_edit_after_planning_is_preserved(self):
        local = json.loads(self.tickets.read_bytes())
        del local["templateDefaults"]["Standing instruction"]
        self.write_config(local)

        def edit_after_plan(_home):
            local["templateDefaults"]["Standing instruction"] = "Added during install"
            self.write_config(local)
            return []

        with mock.patch.object(inst, "archive_model_lists", side_effect=edit_after_plan):
            with self.assertRaisesRegex(RuntimeError, "tickets.json changed during install"):
                self.install()

        self.assertEqual(json.loads(self.tickets.read_bytes()), local)
        self.assertTrue(self.verify()["match"])

    def test_failed_smoke_check_restores_the_old_config(self):
        local = json.loads(self.tickets.read_bytes())
        del local["templateDefaults"]["Standing instruction"]
        self.write_config(local)
        original = self.tickets.read_bytes()

        def fail_after_write(_home):
            self.assertIn("Standing instruction", json.loads(self.tickets.read_bytes())["templateDefaults"])
            raise RuntimeError("synthetic smoke failure")

        with self.assertRaisesRegex(RuntimeError, "replaced files rolled back"):
            self.install(smoke_error=fail_after_write)

        self.assertEqual(self.tickets.read_bytes(), original)
        self.assertEqual(stat.S_IMODE(self.tickets.stat().st_mode), 0o600)
        self.assertFalse(self.verify()["match"])
