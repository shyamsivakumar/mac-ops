from contextlib import ExitStack
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_gatekeep_backstop_reviewer import load_coordq


class CoordqRunnerReadsTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(TemporaryDirectory()))
        self.config = root / "tickets.json"
        stack.enter_context(patch.dict(os.environ, COORDQ_DIR=str(root), COORDQ_TICKETS_CONFIG=str(self.config),
                                     COORD_JOURNAL_DIR=str(root / "journal"), COORD_INBOX_HOOK="off"))
        self.q = load_coordq()
        from orb_dispatch import LiveRunner
        self.runner = LiveRunner
        stack.enter_context(patch.object(self.q.journal, "installation_receipt", return_value={}))

    def test_flag_controls_count_and_paginated_reads(self):
        for enabled in (False, True):
            self.config.write_text(json.dumps({"RUNNER_PORT": enabled}))
            replies = [{"total": 2}, {"threads": [{"threadId": "one"}], "nextCursor": 1},
                       {"threads": [{"threadId": "two", "clientRequestId": "job"}]}]
            with self.subTest(enabled=enabled), \
                    patch.object(self.q, "call", side_effect=[(0, json.dumps(p)) for p in replies]) as transport, \
                    patch.object(self.runner, "read", autospec=True, side_effect=self.runner.read) as read:
                self.assertEqual(self.q.live(), 2)
                self.assertEqual(self.q.active_thread_ids(), {"one", "two"})
                self.assertEqual(self.q.LAST_ACTIVE_REQUESTS, {"job": "two"})
                self.assertEqual([call.args[1].get("cursor") for call in transport.call_args_list], [None, None, 1])
                self.assertEqual(read.call_count, 3 if enabled else 0)

    def test_invalid_activity_does_not_publish_partial_requests(self):
        self.config.write_text('{"RUNNER_PORT":true}')
        replies = [(0, '{"threads":[{"threadId":"one","clientRequestId":"partial"}],"nextCursor":1}'),
                   (0, '{"threads":[],"nextCursor":1}')]
        with patch.object(self.q, "call", side_effect=replies):
            with self.assertRaises(RuntimeError):
                self.q.active_thread_ids()
        self.assertEqual(self.q.LAST_ACTIVE_REQUESTS, {})

    def test_receipt_and_exact_send_run_survive_partial_write_and_rollback(self):
        self.config.write_text('{"RUNNER_PORT":true}')
        q = self.q
        launch, send = "ticket:example/repo#1:a1", "follow-up"
        queue = {"items": [], "launchAttempts": {
            job: dict(thread="busy", logged=True, runnerJob=True, fields=q.launch_fields(1, {}, job))
            for job in (launch, send)}}
        queue["launchAttempts"][send].update(send=True, run="previous")
        emit = q.journal.emit
        emit("job_ended", "coordq", attempt=launch, job_id=launch, head="a" * 40, outcome="failed")
        reply = {"thread": {"status": "running"}, "recentRuns": [{"runId": "previous", "status": "completed"}]}
        with patch.object(q, "t3_call", return_value=(0, json.dumps(reply))), \
                patch.object(self.runner, "read", autospec=True, side_effect=self.runner.read) as read:
            live = {"busy"}
            statuses = q.launch_statuses(queue, live)
            self.assertEqual(read.call_args.kwargs["limit"], 1)
            self.assertGreater(read.call_args.kwargs["timeout"], 0)
        with patch.object(q.journal, "emit", side_effect=lambda event, *args, **kw:
                          None if event == "job_ended" else emit(event, *args, **kw)):
            q.reconcile_launch_attempts(queue, live, statuses, None)
        self.assertFalse(any(row["event"] == "attempt_ended" for row in q.journal.recent_rows()))
        queue = q.load()
        self.assertEqual(queue["launchAttempts"][send]["outcome"], "completed")
        q.reconcile_launch_attempts(queue, live, {}, None)
        emit("job_ended", "coordq", attempt=launch, job_id=launch, outcome="finished")
        with patch.object(q.journal, "emit", side_effect=lambda event, *args, **kw:
                          None if event == "attempt_ended" else emit(event, *args, **kw)):
            q.reconcile_launch_attempts(queue, live, q.launch_statuses(queue, live), None)
        self.assertEqual(queue["launchAttempts"][launch]["outcome"], "completed")
        self.config.write_text('{"RUNNER_PORT":false}')
        q.reconcile_launch_attempts(queue, live, {}, None)
        self.assertEqual(queue["launchAttempts"], {})
        rows = [row for row in q.journal.recent_rows() if row["event"] == "job_ended" and row["head"] is None]
        self.assertCountEqual([(row["data"]["job_id"], row["data"]["outcome"]) for row in rows],
                              [(launch, "finished"), (send, "finished")])
        print("2 matching job_ended rows, 0 lost, 0 duplicates after retry and flag rollback")
