import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_check_proof import BIN, ROOT, load

REPO = "shyamsivakumar/mac-ops"
GATE = f"gate:{REPO}#8:{'a' * 40}"
TITLE = "MO-1641 review #8 aaaaaaaa"


class QueueFileProof(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.path = self.root / "queue.json"
        self.ticket = load(BIN / "ticket", "queue_proof_ticket")
        self.lane = load(ROOT / "coordinator/overnight/lane_driver.py", "queue_proof_lane")
        for module, name, value in ((self.ticket, "QUEUE_DIR", str(self.root)),
                                    (self.lane, "QUEUE", str(self.path))):
            override = patch.object(module, name, value)
            override.start()
            self.addCleanup(override.stop)

    def test_corrupt_primary_refuses_gate_even_with_previous_snapshot(self):
        self.path.write_text("{")
        (self.root / "queue.json.prev").write_text('{"items": []}')
        with patch.object(self.ticket, "t3_call") as t3:
            with self.assertRaisesRegex(self.ticket.Refuse, "cannot read queue.json"):
                self.ticket.gate_live(TITLE, GATE)
            with self.assertRaisesRegex(self.ticket.Refuse, "cannot read queue.json"):
                self.ticket.gate_request_id(TITLE, GATE, threads=[], receipts={})
        t3.assert_not_called()
        import queue_file

        self.assertIsInstance(queue_file.load(self.root), queue_file.Unreadable)
        with self.assertRaisesRegex(self.ticket.Refuse, "JSONDecodeError"):
            self.ticket.queue_items(REPO, 16)
        with self.assertRaisesRegex(queue_file.Unreadable, "JSONDecodeError"):
            self.lane.read_queue()
        self.assertEqual(self.path.read_text(), "{")
        self.assertFalse((self.root / "dispatch.stopped").exists())

    def test_unreadable_primary_reaches_ticket_and_lane(self):
        import queue_file

        self.path.mkdir()
        self.assertIsInstance(queue_file.load(self.root), queue_file.Unreadable)
        with self.assertRaisesRegex(self.ticket.Refuse, "IsADirectoryError"):
            self.ticket.queue_items(REPO, 16)
        with self.assertRaisesRegex(queue_file.Unreadable, "IsADirectoryError"):
            self.lane.read_queue()

    def test_malformed_queue_shapes_refuse(self):
        import queue_file

        for data in ([], {"items": {}}, {"items": [{"id": 1, "args": []}]},
                     {"items": [], "gatedHeads": [1]}, {"items": [], "gatedHeads": {GATE: {"id": []}}}):
            with self.subTest(data=data):
                self.path.write_text(json.dumps(data))
                self.assertIsInstance(queue_file.load(self.root), queue_file.Unreadable)
                with self.assertRaises(self.ticket.Refuse):
                    self.ticket.gate_live(TITLE, GATE, threads=[])
                with self.assertRaises(queue_file.Unreadable):
                    self.lane.read_queue()

    def test_missing_queue_uses_existing_empty_behavior(self):
        self.assertEqual(self.ticket.queue_items(REPO, 16), [])
        self.assertIsNone(self.ticket.gate_live(TITLE, GATE, threads=[]))
        self.assertEqual(self.lane.read_queue(), {"items": []})

    def test_retries_use_the_replaced_snapshot_and_keep_queue_order(self):
        self.path.write_text("{")
        with self.assertRaises(self.ticket.Refuse):
            self.ticket.gate_live(TITLE, GATE, threads=[])
        retry = GATE + ":a2"
        items = [
            {"id": 1, "args": {"clientRequestId": f"ticket:{REPO}#16:a1"}},
            {"id": 2, "args": {"clientRequestId": retry}},
            {"id": 3, "args": {"clientRequestId": f"ticket:{REPO}#166:a2"}},
            {"id": 4, "args": {"clientRequestId": f"ticket:{REPO}#16:a3"}},
        ]
        data = {"items": items, "gatedHeads": {GATE: 6, retry: {"id": 2, "attempt": 2}}}
        replacement = self.path.with_suffix(".tmp")
        replacement.write_text(json.dumps(data))
        replacement.replace(self.path)
        self.assertEqual(self.ticket.queue_items(REPO, 16), [items[0], items[3]])
        self.assertEqual(self.ticket.gate_request_id(TITLE, GATE, threads=[], receipts={}), retry)
        self.assertEqual(self.ticket.gate_live(TITLE, retry, threads=[]), "queued as coordq #2")
        self.assertEqual(self.ticket.gate_live(TITLE, GATE, threads=[]),
                         "a gate for this head is already recorded as coordq #6")
        self.assertEqual(self.lane.read_queue(), data)

    def test_writer_api_keeps_previous_snapshot_and_existing_recovery(self):
        import queue_file

        writer = load(BIN / "coordq", "queue_proof_writer")
        first = {"next": 2, "items": [{"id": 1, "args": {}}]}
        second = {"next": 3, "items": [{"id": 2, "args": {}}]}
        previous = self.root / "queue.json.prev"
        with patch.object(writer, "DIR", str(self.root)), \
                patch.object(writer.journal, "emit") as emit, \
                patch.object(writer.alarms, "route_update") as alarm:
            snapshot = queue_file.load(self.root)
            snapshot.data.update(first)
            queue_file.save(snapshot)
            writer.save(second)
            self.assertEqual(queue_file.load(self.root).data, second)
            self.assertEqual(json.loads(previous.read_text()), first)
            self.assertFalse(self.path.with_suffix(".json.tmp").exists())

            self.path.write_text("{")
            self.assertEqual(writer.load(), first)
            self.assertTrue(writer.dispatch_stopped())
            self.assertIsInstance(queue_file.load(self.root), queue_file.Unreadable)
            emit.assert_called_once_with("queue_fallback", "coordq",
                                         reason="queue.json is not valid JSON, read queue.json.prev")
            alarm.assert_called_once()

            writer.save(second)
            self.assertEqual(json.loads(previous.read_text()), first)
            self.assertEqual(writer.load(), second)

    def test_failed_replacement_leaves_primary_readable(self):
        import queue_file

        writer = load(BIN / "coordq", "queue_proof_writer")
        original = {"next": 1, "items": []}
        with patch.object(writer, "DIR", str(self.root)):
            writer.save(original)
            with patch.object(queue_file.os, "replace", side_effect=OSError("replace failed")):
                with self.assertRaisesRegex(OSError, "replace failed"):
                    writer.save({"next": 2, "items": []})
            self.assertEqual(writer.load(), original)
