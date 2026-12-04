import json
import os
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from unittest.mock import patch


class OvernightOrbLiveProof(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / "coordinator/overnight/overnight"
        loader = SourceFileLoader("overnight_orb_live", str(path))
        spec = spec_from_loader(loader.name, loader)
        cls.overnight = module_from_spec(spec)
        loader.exec_module(cls.overnight)

    def setUp(self):
        queue = tempfile.TemporaryDirectory(prefix="overnight-orb-live-")
        self.addCleanup(queue.cleanup)
        env = patch.dict(os.environ, {"COORDQ_DIR": queue.name, "ORB_DISPATCH": "1"})
        env.start()
        self.addCleanup(env.stop)

        self.receipts = Path(queue.name) / "dispatch-receipts.json"
        self.receipts.write_text(json.dumps({"ticket:example/mac-ops#42:a1": "T-orb-builder"}))
        bridge = self.overnight.orb_bridge
        bridge.remember("T-orb-builder", "test-project", "MO-42 · Orb builder")

        self.native = {"threadId": "native-builder", "title": "MO-41 · Native builder"}
        native_list = patch.object(self.overnight, "run", return_value=json.dumps({"threads": [self.native]}))
        self.native_list = native_list.start()
        self.addCleanup(native_list.stop)

        transcript = patch.object(bridge.orb, "transcript", return_value={"state": "running", "text": ""})
        self.transcript = transcript.start()
        self.addCleanup(transcript.stop)

    def test_merges_live_orb_receipt_with_native_list(self):
        live = self.overnight.read_live_threads(123)
        self.assertEqual(live["keys"], {"MO-41", "MO-42"})
        self.assertEqual(live["ids"], {"native-builder", "T-orb-builder"})
        self.assertEqual(live["threads"][0]["clientRequestId"], "ticket:example/mac-ops#42:a1")
        self.assertEqual(live["threads"][1:], [self.native])
        self.assertEqual(live["error"], "")
        command, timeout, deadline = self.native_list.call_args.args
        self.assertEqual(command[:3], [self.overnight.T3MCP, "call", "t3_thread_list"])
        self.assertEqual(json.loads(command[3]), {
            "allProjects": True,
            "statuses": ["running", "starting", "preparing", "queued"],
            "limit": 100,
        })
        self.assertEqual((timeout, deadline), (self.overnight.T3_TIMEOUT, 123))

    def test_flag_off_leaves_native_list_unchanged(self):
        with patch.dict(os.environ, {"ORB_DISPATCH": "0"}):
            with patch.object(self.overnight.orb_bridge, "receipts") as receipts:
                live = self.overnight.read_live_threads(123)
        self.assertEqual(live, {
            "keys": {"MO-41"}, "ids": {"native-builder"}, "threads": [self.native], "error": "",
        })
        receipts.assert_not_called()
        self.transcript.assert_not_called()

    def test_excludes_orb_that_finished_before_status_reply(self):
        self.transcript.return_value = {"state": "done", "text": ""}
        live = self.overnight.read_live_threads(123)
        self.transcript.assert_called_once()
        self.assertEqual(live["threads"], [self.native])
        self.assertEqual(live["keys"], {"MO-41"})
        self.assertEqual(live["ids"], {"native-builder"})

    def test_unreadable_receipts_still_use_the_registry(self):
        self.receipts.write_text("{")
        live = self.overnight.read_live_threads(123)
        self.assertEqual(live["keys"], {"MO-41", "MO-42"})
        self.assertEqual(live["ids"], {"native-builder", "T-orb-builder"})

    def test_malformed_native_reply_reports_error_without_reading_amp(self):
        self.native_list.return_value = "{"
        live = self.overnight.read_live_threads(123)
        self.assertEqual(live, {
            "keys": set(), "ids": set(), "threads": [], "error": "the live threads could not be read",
        })
        self.transcript.assert_not_called()
