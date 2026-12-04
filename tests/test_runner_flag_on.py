import json
from pathlib import Path
import unittest

import install_coordinator
from tests import test_runner_ticket


DEFAULT_CONFIG = Path(__file__).resolve().parents[1] / "coordinator/config/tickets.json"


class RunnerFlagOnTest(unittest.TestCase):
    def setUp(self):
        self.fixture = test_runner_ticket.RunnerTicketProof()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()

    def test_repo_default_queues_a_runner_job(self):
        self.fixture.config.write_bytes(DEFAULT_CONFIG.read_bytes())
        _, command, _ = self.fixture.build()

        self.assertEqual(command[1:3], ["runner", "start"])
        reply = self.fixture.cli(command)
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertIs(self.fixture.q.load()["items"][0]["runnerJob"], True)

    def test_explicit_off_keeps_the_legacy_builder_launch(self):
        config = json.loads(DEFAULT_CONFIG.read_bytes())
        config.pop("RUNNER_PORT", None)
        self.fixture.config.write_text(json.dumps(config), encoding="utf-8")
        _, before, _ = self.fixture.build()

        config["RUNNER_PORT"] = False
        self.fixture.config.write_text(json.dumps(config), encoding="utf-8")
        _, command, _ = self.fixture.build()

        self.assertEqual(command[1], "start")
        self.assertEqual(command, before)
        reply = self.fixture.cli(command)
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertNotIn("runnerJob", self.fixture.q.load()["items"][0])

    def test_install_fills_the_default_and_preserves_rollback(self):
        defaults = DEFAULT_CONFIG.read_bytes()
        for installed, enabled in (({}, True), ({"RUNNER_PORT": False}, False)):
            with self.subTest(installed=installed):
                data = json.dumps(installed).encode()
                rendered = install_coordinator.render_live_tickets(data, defaults)
                self.assertIs(json.loads(rendered)["RUNNER_PORT"], enabled)
