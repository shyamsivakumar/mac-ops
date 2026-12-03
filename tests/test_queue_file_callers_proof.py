import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from tests.test_supervisor_events_proof import load_supervisor


class QueueFileCallersProof(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.primary = Path(scratch.name) / "queue.json"
        self.supervisor = load_supervisor()
        self.log, self.recover = Mock(), Mock()

    def run_without_recovery(self):
        with patch.object(self.supervisor, "read_since") as read:
            result = self.supervisor.pass_once(self.primary, self.recover, log=self.log, now=0)
        self.assertEqual(result, [])
        read.assert_not_called()
        self.recover.assert_not_called()

    def test_corrupt_primary_refuses_recovery_with_valid_backup(self):
        self.primary.write_text("{")
        self.primary.with_suffix(".json.prev").write_text('{"items": []}')
        self.run_without_recovery()
        self.log.assert_called_once_with("supervisor skipped: cannot read queue.json (JSONDecodeError)")
        self.assertEqual(self.primary.read_text(), "{")

    def test_missing_primary_skips_recovery(self):
        self.run_without_recovery()
        self.log.assert_called_once()

    def test_shared_validation_rejects_an_invalid_item_among_valid_items(self):
        self.primary.write_text(json.dumps({"items": [{"id": 1}, {"id": 2, "args": []}, {"id": 3}]}))
        self.run_without_recovery()
        self.log.assert_called_once_with("supervisor skipped: queue.json has an invalid item")

    def test_recreated_primary_cannot_validate_an_empty_default(self):
        self.primary.write_text('{"items": []}')
        shared = self.supervisor.queue_file
        load = shared.load

        def replace_during_load(directory):
            self.primary.unlink()
            snapshot = load(directory)
            self.primary.write_text("{")
            return snapshot

        with patch.object(shared, "load", side_effect=replace_during_load):
            self.run_without_recovery()
        self.log.assert_called_once_with("supervisor skipped: queue changed during read")

    def test_restored_corrupt_primary_cannot_validate_an_empty_default(self):
        self.primary.write_text("{")
        saved = self.primary.with_suffix(".saved")
        shared = self.supervisor.queue_file
        load = shared.load

        def move_during_load(directory):
            self.primary.rename(saved)
            try:
                return load(directory)
            finally:
                saved.rename(self.primary)

        with patch.object(shared, "load", side_effect=move_during_load):
            self.run_without_recovery()
        self.log.assert_called_once()

    def test_alternate_filename_does_not_read_neighboring_queue(self):
        self.primary.write_text('{"items": [{"id": 1}]}')
        self.primary = self.primary.with_name("alternate.json")
        self.primary.write_text("{")
        self.run_without_recovery()
        self.log.assert_called_once_with("supervisor skipped: unexpected queue filename")
