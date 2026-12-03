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

    def test_live_lookup_handles_bad_receipts_and_mixed_listings(self):
        receipts = {self.gate: "T-gate", self.ticket: "native", "ticket:owner/repo#9:a1": []}
        path = self.root / "dispatch-receipts.json"
        path.write_text(json.dumps(receipts))
        transport = Mock()
        runner = self.orb.live_runner(transport)
        keys = (self.gate, self.ticket, "T-legacy", self.ticket + ":amp", "ticket:owner/repo#9:a1", [], None)
        self.assertEqual([runner.backend_of(key) for key in keys], ["amp", "t3", "amp", None, None, None, None])
        self.assertFalse(self.bridge.is_amp_thread(self.gate))
        transport.assert_not_called()
        path.write_text("[" * 2000)
        self.assertIsNone(runner.backend_of(self.gate))
        self.assertTrue(self.bridge.is_amp_thread("T-legacy"))

        registry = {"T-bad": {"state": []}, "T-legacy": {"projectId": "project"}}
        projects = self.root / "orb-projects.json"
        projects.write_text(json.dumps(registry))
        receipts.update({"bad": "T-bad", "duplicate": "T-gate"})
        with patch.object(self.orb, "transcript", return_value={"state": "running", "text": ""}):
            rows = self.bridge.thread_rows(receipts, all_projects=True)
        self.assertCountEqual([row["threadId"] for row in rows], ["T-gate", "T-legacy"])
        projects.write_text("[" * 2000)
        with self.assertRaises(RecursionError):
            self.bridge.remember("T-new", "project")
        self.assertEqual(projects.read_text(), "[" * 2000)

    def test_flag_off_uses_legacy_builder_and_head_pinned_gate_reads(self):
        self.bridge.remember("T-gate", "project", model="recorded")
        q = self.q
        final = f"CHECK: PASS {self.head}\nVERDICT: PASS"
        with patch.object(q, "load_receipts", return_value={self.gate: "T-gate"}), \
                patch.object(self.orb, "transcript", return_value={"state": "done", "text": final}), \
                patch.object(self.orb.LiveRunner, "backend_of", autospec=True,
                             side_effect=self.orb.LiveRunner.backend_of) as lookup:
            for flag in ("false", '"true"', "true"):
                self.config.write_text(f'{{"RUNNER_PORT": {flag}}}')
                self.assertEqual(q.read_builder_thread("T-gate")[0]["model"], "recorded")
                handle, gate = q.read_dead_gate({}, self.gate)
                self.assertEqual((handle, gate["items"][0]["text"]), ("T-gate", final))
                self.assertEqual(lookup.call_count, 2 if flag == "true" else 0)

    def test_mid_wait_rollback_and_partial_write_keep_both_completions(self):
        handles = {self.gate: "T-gate", self.ticket: "T-ticket"}
        q = self.q
        queue = q.load()
        queue["launchAttempts"] = {
            key: dict(thread=handle, logged=True, runnerJob=True, fields=q.launch_fields(i, {}, key))
            for i, (key, handle) in enumerate(handles.items(), start=1)
        }
        replies = {handle: {"state": "running", "text": ""} for handle in handles.values()}
        with patch.object(self.orb, "transcript", side_effect=lambda handle, **kw: replies[handle]), \
                patch.object(q, "t3_call") as transport:
            running = q.launch_statuses(queue, set())
            self.assertEqual(running, dict.fromkeys(handles.values(), "running"))
            replies["T-gate"]["state"] = "done"
            emit = q.journal.emit
            with patch.object(q.journal, "emit", side_effect=lambda event, *args, **kw:
                              None if event == "job_ended" else emit(event, *args, **kw)):
                q.reconcile_launch_attempts(queue, set(), q.launch_statuses(queue, set()), None)
            queue = q.load()
            self.assertEqual(queue["launchAttempts"][self.gate]["outcome"], "completed")
            self.assertNotIn("outcome", queue["launchAttempts"][self.ticket])
            self.config.write_text('{"RUNNER_PORT": false}')
            replies["T-ticket"]["state"] = "done"
            q.reconcile_launch_attempts(queue, set(), q.launch_statuses(queue, set()), None)
            transport.assert_not_called()

        rows = [row for row in q.journal.recent_rows() if row["event"] == "job_ended"]
        self.assertCountEqual([(row["data"]["job_id"], row["data"]["outcome"]) for row in rows],
                              [(key, "finished") for key in handles])
        self.assertEqual(queue["launchAttempts"], {})
        print("2 expected job_ended rows, 2 recorded, 0 lost, 0 duplicate")
