from contextlib import ExitStack
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from tests.test_gatekeep_backstop_reviewer import load_coordq


class RunnerBackendTest(unittest.TestCase):
    head = "a" * 40
    gate = f"gate:owner/repo#7:{head}"
    ticket = "ticket:owner/repo#8:a1"

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        self.config = self.root / "tickets.json"
        stack.enter_context(patch.dict(os.environ, COORDQ_DIR=str(self.root),
                                      COORDQ_TICKETS_CONFIG=str(self.config),
                                      COORD_JOURNAL_DIR=str(self.root / "journal"),
                                      COORD_INBOX_HOOK="off", ORB_DISPATCH="1", ORB_READ_TTL="0"))
        self.q = load_coordq()
        self.bridge = self.q.orb_bridge
        self.orb = self.bridge.orb
        stack.enter_context(patch.object(self.q.journal, "installation_receipt", return_value={}))
        self.config.write_text('{"RUNNER_PORT": true}')

    def test_live_lookup_uses_receipts_after_runner_recreation(self):
        receipts = {self.gate: "opaque-orb", self.ticket: "native", "ticket:owner/repo#9:a1": []}
        (self.root / "dispatch-receipts.json").write_text(json.dumps(receipts))
        self.bridge.remember("opaque-orb", "project", title=self.gate)
        transport = Mock()
        keys = (self.gate, self.ticket, "opaque-orb", "T-legacy", self.ticket + ":amp",
                "ticket:owner/repo#9:a1", "unknown", [], None)
        for runner in (self.orb.live_runner(transport), self.orb.live_runner(transport)):
            self.assertEqual([runner.backend_of(key) for key in keys],
                             ["amp", "t3", "amp", "amp", None, None, None, None, None])
        self.assertFalse(self.bridge.is_amp_thread(self.gate))
        transport.assert_not_called()

        receipts.update({"old title": "T-legacy", "duplicate": "T-legacy", "invalid": []})
        with patch.object(self.orb, "transcript", return_value={"state": "running", "text": ""}):
            rows = self.bridge.thread_rows(receipts, all_projects=True)
        self.assertCountEqual([row["threadId"] for row in rows], ["opaque-orb", "T-legacy"])

        (self.root / "orb-projects.json").write_text("{")
        self.assertTrue(self.bridge.is_amp_thread("T-legacy"))
        self.assertFalse(self.bridge.is_amp_thread("opaque-orb"))

    def test_flag_off_uses_legacy_builder_and_gate_paths(self):
        self.bridge.remember("opaque-orb", "project", model="recorded")
        legacy = {"thread": {"model": "native-model"}, "recentRuns": []}
        with patch.object(self.q, "call", return_value=(0, json.dumps(legacy))), \
                patch.object(self.orb, "transcript") as transcript:
            for contents in ("{}", '{"RUNNER_PORT": false}', '{"RUNNER_PORT": "true"}', "{"):
                self.config.write_text(contents)
                self.assertEqual(self.q.read_builder_thread("opaque-orb"), (legacy["thread"], []), contents)
                self.assertTrue(self.bridge.is_amp_thread("T-legacy"), contents)
            transcript.assert_not_called()

        self.config.write_text('{"RUNNER_PORT": true}')
        final = f"CHECK: PASS {self.head}\nVERDICT: PASS"
        with patch.object(self.q, "load_receipts", return_value={self.gate: "opaque-orb"}), \
                patch.object(self.orb, "transcript", return_value={"state": "done", "text": final}), \
                patch.object(self.q, "call") as transport:
            self.assertEqual(self.q.read_builder_thread("opaque-orb")[0]["model"], "recorded")
            handle, gate = self.q.read_dead_gate({}, self.gate)
            self.assertEqual((handle, gate["thread"]["status"]), ("opaque-orb", "completed"))
            self.assertEqual(gate["items"][0]["text"], final)
            transport.assert_not_called()

    def test_mid_wait_completion_survives_a_failed_journal_write(self):
        handles = {self.gate: "opaque-gate", self.ticket: "opaque-ticket"}
        for key, handle in handles.items():
            self.bridge.remember(handle, "project", title=key)
        q = self.q
        queue = q.load()
        queue["launchAttempts"] = {
            key: dict(thread=handle, logged=True, runnerJob=True, fields=q.launch_fields(i, {}, key))
            for i, (key, handle) in enumerate(handles.items(), start=1)
        }
        emit = q.journal.emit
        with patch.object(self.orb, "transcript", return_value={"state": "running", "text": ""}) as transcript, \
                patch.object(q, "t3_call") as transport:
            active = q.launch_statuses(queue, set())
            self.assertEqual(active, dict.fromkeys(handles.values(), "running"))
            q.reconcile_launch_attempts(queue, set(), active, None)
            self.assertFalse(any(row["event"] == "job_ended" for row in q.journal.recent_rows()))

            transcript.return_value = {"state": "done", "text": "finished"}
            terminal = q.launch_statuses(queue, set())
            with patch.object(q.journal, "emit", side_effect=lambda event, *args, **kw:
                              None if event == "job_ended" and kw["job_id"] == self.gate
                              else emit(event, *args, **kw)):
                q.reconcile_launch_attempts(queue, set(), terminal, None)
            self.assertEqual(set(queue["launchAttempts"]), {self.gate})
            queue = q.load()
            self.config.write_text('{"RUNNER_PORT": false}')
            q.reconcile_launch_attempts(queue, set(), {}, None)
            transport.assert_not_called()

        rows = [row for row in q.journal.recent_rows() if row["event"] == "job_ended"]
        self.assertCountEqual([(row["data"]["job_id"], row["data"]["outcome"]) for row in rows],
                              [(key, "finished") for key in handles])
        self.assertEqual(queue["launchAttempts"], {})
        print("2 expected job_ended rows, 2 recorded, 0 lost, 0 duplicate")
