import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from tests.test_ticket_gate_live import GATE_ID, ROOT, TITLE, load_ticket


REPO = "shyamsivakumar/mac-ops"
REQUEST = f"ticket:{REPO}#1733:a"


class QueueFileTicketLaneTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.primary = self.root / "queue.json"
        self.previous = self.root / "queue.json.prev"
        self.ticket = load_ticket()
        patches = ExitStack()
        self.addCleanup(patches.close)
        patches.enter_context(patch.object(self.ticket, "QUEUE_DIR", str(self.root)))
        with patch.object(sys, "path", [str(ROOT / "coordinator/overnight"), *sys.path]):
            import lane_driver

        self.lane = lane_driver
        patches.enter_context(patch.object(self.lane, "QUEUE", str(self.primary)))
        self.items = [
            {"id": 4, "args": {"clientRequestId": REQUEST + "2"}},
            {"id": 12, "args": {"clientRequestId": f"ticket:{REPO}#17330:a1"}},
            {"id": 7, "args": {"clientRequestId": REQUEST + "1"}},
        ]
        self.snapshot = {"items": self.items, "gatedHeads": {GATE_ID: {"id": 8, "attempt": 2}}}
        self.previous.write_text(json.dumps(self.snapshot), encoding="utf-8")
        self.primary.write_text("{", encoding="utf-8")

    def test_ticket_items_recover_matching_attempts_in_order(self):
        self.assertEqual(self.ticket.queue_items(REPO, 1733), [self.items[0], self.items[2]])

    def test_gate_reports_recorded_head_from_previous_snapshot(self):
        self.assertEqual(
            self.ticket.gate_live(TITLE, GATE_ID, threads=[]),
            "a gate for this head is already recorded as coordq #8",
        )

    def test_lane_reads_previous_snapshot(self):
        self.assertEqual(self.lane.read_queue(), self.snapshot)

    def test_repaired_primary_replaces_previous_snapshot_on_next_read(self):
        self.assertEqual(self.lane.read_queue(), self.snapshot)
        replacement = self.root / "replacement.json"
        replacement.write_text(json.dumps({"items": [], "gatedHeads": {GATE_ID: 10}}), encoding="utf-8")
        replacement.replace(self.primary)
        self.assertEqual(self.lane.read_queue()["items"], [])
        self.assertEqual(self.ticket.queue_items(REPO, 1733), [])
        self.assertEqual(
            self.ticket.gate_live(TITLE, GATE_ID, threads=[]),
            "a gate for this head is already recorded as coordq #10",
        )

    def test_queued_gate_takes_precedence_over_recorded_head(self):
        self.snapshot["items"].append({"id": 13, "args": {"clientRequestId": GATE_ID}})
        self.previous.write_text(json.dumps(self.snapshot), encoding="utf-8")
        self.assertEqual(self.ticket.gate_live(TITLE, GATE_ID, threads=[]), "queued as coordq #13")

    def test_empty_backup_is_readable(self):
        self.previous.write_text('{"next": 1, "items": []}', encoding="utf-8")
        self.assertEqual(self.lane.read_queue(), {"next": 1, "items": []})
        self.assertEqual(self.ticket.queue_items(REPO, 1733), [])
        self.assertIsNone(self.ticket.gate_live(TITLE, GATE_ID, threads=[]))

    def test_unusable_previous_snapshot_stops_each_caller(self):
        self.previous.unlink()
        cases = (
            ("missing", None),
            ("invalid JSON", "{"),
            ("invalid items", '{"items": {}, "gatedHeads": {}}'),
            ("invalid item among valid items", '{"items": [{"id": 4}, {"id": 7, "args": []}]}'),
            ("invalid gate map", '{"items": [], "gatedHeads": {"key": {"id": []}}}'),
        )
        readers = (
            ("ticket items", self.ticket.Refuse, lambda: self.ticket.queue_items(REPO, 1733)),
            ("ticket gate", self.ticket.Refuse, lambda: self.ticket.gate_live(TITLE, GATE_ID, threads=[])),
            ("lane", ValueError, self.lane.read_queue),
        )
        for previous_state, payload in cases:
            if payload is not None:
                self.previous.write_text(payload, encoding="utf-8")
            for name, error, read in readers:
                with self.subTest(previous_state=previous_state, reader=name), self.assertRaises(error):
                    read()
