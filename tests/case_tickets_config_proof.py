import contextlib
import io
import json
import os
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ("coordinator/bin/ticket", "coordinator/overnight/overnight")


class TicketsConfigProof(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        home = Path(directory.name)
        environment = patch.dict(os.environ, {"HOME": str(home)})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("COORDQ_TICKETS_CONFIG", None)
        self.home_file = home / ".coordinator" / "tickets.json"
        self.home_file.parent.mkdir()
        self.home_config = {"repos": {"shyamsivakumar/alpha-agent": {"key": "AT"}}}
        self.home_file.write_text(json.dumps(self.home_config), encoding="utf-8")
        self.override_file = home / "override.json"

    def loaders(self):
        with patch.object(sys, "path", sys.path.copy()):
            return [
                (script, runpy.run_path(str(ROOT / script))["load_config"])
                for script in SCRIPTS
            ]

    def assert_loads(self, expected):
        for script, load in self.loaders():
            with self.subTest(script=script):
                self.assertTrue(load() == expected, "loader selected the wrong config")

    def assert_refuses(self, loaders):
        for script, load in loaders:
            with self.subTest(script=script):
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as failure:
                    load()
                self.assertEqual(failure.exception.code, 1)
                self.assertEqual(len(stderr.getvalue().splitlines()), 1)
                self.assertIn("cannot read", stderr.getvalue())

    def test_home_wins_when_checkout_config_exists(self):
        self.assertTrue((ROOT / "coordinator/config/tickets.json").is_file())
        self.assert_loads(self.home_config)

    def test_override_wins_when_both_defaults_exist(self):
        override = {"repos": {"example/override": {"key": "EX"}}}
        self.override_file.write_text(json.dumps(override), encoding="utf-8")
        os.environ["COORDQ_TICKETS_CONFIG"] = str(self.override_file)
        self.assert_loads(override)
        self.assertEqual(sys.modules["tickets_config"].path(), self.override_file)

    def test_checkout_wins_when_home_is_missing(self):
        self.home_file.unlink()
        checkout = ROOT / "coordinator/config/tickets.json"
        self.assert_loads(json.loads(checkout.read_text(encoding="utf-8")))
        self.assertEqual(sys.modules["tickets_config"].path(), checkout)

    def test_missing_or_unreadable_override_refuses_with_readable_defaults(self):
        loaders = self.loaders()
        os.environ["COORDQ_TICKETS_CONFIG"] = str(self.override_file)
        self.assert_refuses(loaders)
        self.override_file.mkdir()
        self.assert_refuses(loaders)

    def test_dangling_home_config_refuses_with_readable_checkout(self):
        loaders = self.loaders()
        self.home_file.unlink()
        self.home_file.symlink_to(self.override_file)
        self.assert_refuses(loaders)

    def test_bad_home_config_refuses_with_readable_checkout(self):
        loaders = self.loaders()
        for bad_input in ("{", "[]"):
            with self.subTest(bad_input=bad_input):
                self.home_file.write_text(bad_input, encoding="utf-8")
                self.assert_refuses(loaders)
