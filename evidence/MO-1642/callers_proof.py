import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from tests.test_orb_parallel_dispatch import load_coordq
from tests.test_overnight_board import load_overnight


class QueueMigrationProof(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.primary = self.root / "queue.json"
        self.previous = self.primary.with_suffix(".json.prev")
        self.overnight = load_overnight()
        self.coordq = load_coordq()
        for module, setting in ((self.overnight, "COORDQ_DIR"), (self.coordq, "DIR")):
            override = patch.object(module, setting, scratch.name)
            override.start()
            self.addCleanup(override.stop)

    def test_overnight_rejects_partial_queue(self):
        self.primary.write_text(json.dumps({"items": [
            {"id": 1, "args": {"clientRequestId": "ticket:fixture/repo#1:a1"}},
            {"id": 2, "args": []},
        ]}))

        state = self.overnight.read_queue_state()
        self.assertIn("invalid item", state["error"])
        self.assertEqual(state["queuedTickets"], set())

    def test_overnight_preserves_queue_state_and_reports_absence(self):
        self.assertTrue(self.overnight.read_queue_state()["error"])
        self.primary.write_text('{"items": []}')
        self.assertEqual(self.overnight.read_queue_state()["error"], "")
        first, second = "ticket:fixture/repo#1:a1", "ticket:fixture/repo#2:a1"
        legacy, modern = "gate:fixture/repo#11:legacy", "gate:fixture/repo#12:modern"
        self.primary.write_text(json.dumps({
            "items": [{"id": 1, "args": {"clientRequestId": first}},
                      {"id": 2, "args": {"clientRequestId": second}}],
            "gatedHeads": {legacy: 11, modern: {"id": 12, "retries": 1}},
            "fixedHeads": {"fix:fixture/repo#11:legacy": "receipt"},
            "scopeHeads": {legacy: {"refused": True}},
            "proofHeads": {modern: {"state": "unresolved"}, legacy: {"state": "green"}},
        }))

        self.assertEqual(self.overnight.read_queue_state(), {
            "gatedHeads": {legacy, modern},
            "queuedTickets": {first, second},
            "fixedHeads": {"fix:fixture/repo#11:legacy": "receipt"},
            "scopeHeads": {legacy: {"refused": True}},
            "unresolvedProofHeads": {modern},
            "error": "",
        })

    def test_overnight_rejects_corruption_with_good_backup(self):
        self.primary.write_text("{")
        self.previous.write_text('{"next": 4, "items": []}')
        self.assertIn("JSONDecodeError", self.overnight.read_queue_state()["error"])
        self.assertFalse((self.root / "dispatch.stopped").exists())

    def test_overnight_detects_recreated_corrupt_primary(self):
        shared = self.overnight.queue_file
        original_load = shared.load
        self.primary.write_text('{"items": []}')

        def replace_during_load(directory):
            self.primary.unlink()
            snapshot = original_load(directory)
            self.primary.write_text("{")
            return snapshot

        with patch.object(shared, "load", side_effect=replace_during_load):
            self.assertTrue(self.overnight.read_queue_state()["error"])

    def test_coordq_uses_shared_dispatch_load_and_save(self):
        shared = self.coordq.queue_file
        stop = Mock(side_effect=lambda _: (self.root / "dispatch.stopped").touch())
        self.primary.write_text("{")
        self.previous.write_text('{"next": 4, "items": []}')

        with patch.object(self.coordq, "stop_dispatch", stop), \
             patch.object(shared, "load_for_dispatch", wraps=shared.load_for_dispatch) as load, \
             patch.object(shared, "save", wraps=shared.save) as save:
            snapshot = self.coordq.load()
            self.coordq.save(snapshot)

        load.assert_called_once_with(self.root, stop)
        save.assert_called_once_with(shared.Queue(self.root, snapshot))
        stop.assert_called_once_with("queue.json is not valid JSON, read queue.json.prev")
        self.assertEqual(json.loads(self.primary.read_text()), {"next": 4, "items": []})
        self.assertEqual(json.loads(self.previous.read_text()), {"next": 4, "items": []})
