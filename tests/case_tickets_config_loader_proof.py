import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from coordinator.tools import tickets_config


class TicketsConfigLoaderProof(unittest.TestCase):
    def test_loads_override_then_home_then_checkout(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            installed = home / ".coordinator" / "tickets.json"
            installed.parent.mkdir()
            installed.write_text('{"repos": {"example/home": {}}}', encoding="utf-8")
            override = home / "override.json"
            override.write_text('{"repos": {"example/override": {}}}', encoding="utf-8")

            with patch.dict(os.environ, {"HOME": directory, "COORDQ_TICKETS_CONFIG": str(override)}):
                self.assertEqual(tickets_config.path(), override)
                self.assertEqual(tickets_config.load(), {"repos": {"example/override": {}}})

                os.environ.pop("COORDQ_TICKETS_CONFIG")
                self.assertEqual(tickets_config.path(), installed)
                self.assertEqual(tickets_config.load(), {"repos": {"example/home": {}}})

                installed.unlink()
                checkout = Path(__file__).resolve().parents[1] / "coordinator" / "config" / "tickets.json"
                self.assertEqual(tickets_config.path(), checkout)
                self.assertEqual(tickets_config.load(), json.loads(checkout.read_text(encoding="utf-8")))

    def test_refuses_non_object_override(self):
        with tempfile.TemporaryDirectory() as directory:
            override = Path(directory) / "override.json"
            override.write_text("[]", encoding="utf-8")

            with patch.dict(os.environ, {"COORDQ_TICKETS_CONFIG": str(override)}):
                with self.assertRaisesRegex(ValueError, "must contain a JSON object"):
                    tickets_config.load()
