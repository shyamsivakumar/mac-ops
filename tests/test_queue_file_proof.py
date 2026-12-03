import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from coordinator.bin import queue_file


class QueueFileProof(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.primary = self.root / "queue.json"
        self.previous = self.root / "queue.json.prev"

    def test_missing_queue_is_empty(self):
        self.assertEqual(queue_file.load(self.root).data, {"items": []})

    def test_load_preserves_order_and_both_gate_head_formats(self):
        items = [
            {"id": 3, "args": {"clientRequestId": "first"}},
            {"id": 2, "args": {"clientRequestId": "second"}},
        ]
        data = {"items": items, "gatedHeads": {"first": 3, "second": {"id": 2}}}
        self.primary.write_text(json.dumps(data), encoding="utf-8")

        queue = queue_file.load(self.root)

        self.assertEqual(queue.items, items)
        self.assertEqual(queue.item_for("second"), items[1])
        self.assertEqual(queue.queued_ids(), {2, 3})
        self.assertEqual(queue.gated_head("first"), 3)
        self.assertEqual(queue.gated_head("second"), 2)

    def test_malformed_queue_shapes_are_unreadable(self):
        for data in (
            [],
            {"items": {}},
            {"items": [{"id": 1, "args": []}]},
            {"items": [], "gatedHeads": [1]},
            {"items": [], "gatedHeads": {"first": {"id": []}}},
        ):
            with self.subTest(data=data):
                self.primary.write_text(json.dumps(data), encoding="utf-8")
                self.assertIsInstance(queue_file.load(self.root), queue_file.Unreadable)

    def test_read_error_is_unreadable(self):
        self.primary.mkdir()
        self.assertIsInstance(queue_file.load(self.root), queue_file.Unreadable)

    def test_dispatch_falls_back_to_previous_snapshot_and_reloads_primary(self):
        snapshot = {"next": 2, "items": [{"id": 1}]}
        self.previous.write_text(json.dumps(snapshot), encoding="utf-8")
        self.primary.write_text("{", encoding="utf-8")
        stop_dispatch = Mock()

        self.assertIsInstance(queue_file.load(self.root), queue_file.Unreadable)
        self.assertEqual(queue_file.load_for_dispatch(self.root, stop_dispatch), snapshot)
        stop_dispatch.assert_called_once_with("queue.json is not valid JSON, read queue.json.prev")
        self.assertEqual(self.primary.read_text(encoding="utf-8"), "{")

        replacement = {"next": 3, "items": [{"id": 2}]}
        new_primary = self.root / "replacement.json"
        new_primary.write_text(json.dumps(replacement), encoding="utf-8")
        new_primary.replace(self.primary)
        self.assertEqual(queue_file.load_for_dispatch(self.root, stop_dispatch), replacement)
        stop_dispatch.assert_called_once()

    def test_save_keeps_previous_snapshot(self):
        original = {"next": 2, "items": [{"id": 1}]}
        updated = {"next": 3, "items": [{"id": 2}]}
        queue_file.save(queue_file.Queue(self.root, original))
        queue_file.save(queue_file.Queue(self.root, updated))

        self.assertEqual(queue_file.load(self.root).data, updated)
        self.assertEqual(json.loads(self.previous.read_text(encoding="utf-8")), original)
        self.assertFalse(self.primary.with_suffix(".json.tmp").exists())

        (self.root / "dispatch.stopped").touch()
        queue_file.save(queue_file.Queue(self.root, {"next": 4, "items": [{"id": 3}]}))
        self.assertEqual(json.loads(self.previous.read_text(encoding="utf-8")), original)

    def test_failed_replacement_leaves_primary_readable(self):
        original = {"next": 2, "items": [{"id": 1}]}
        updated = {"next": 3, "items": [{"id": 2}]}
        queue_file.save(queue_file.Queue(self.root, original))

        with patch.object(queue_file.os, "replace", side_effect=OSError("replace failed")):
            with self.assertRaisesRegex(OSError, "replace failed"):
                queue_file.save(queue_file.Queue(self.root, updated))

        self.assertEqual(queue_file.load(self.root).data, original)
