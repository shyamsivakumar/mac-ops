from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from tests import test_archive_finished_threads_proof, test_runner_ticket

lane = test_archive_finished_threads_proof.lane
LiveRunner = lane.orb_dispatch.LiveRunner
REPO = "example/repo"
HEAD = "a" * 40
MODEL = {"instanceId": "codexSubscription", "model": "fixture"}


class LaneDeadFixRunner(unittest.TestCase):
    def setUp(self):
        self.queue = test_runner_ticket.RunnerTicketProof()
        self.addCleanup(self.queue.doCleanups)
        self.queue.setUp()
        self.q = self.queue.q
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(lane, "DRY", False))
        self.stack.enter_context(patch.object(lane, "run", side_effect=self.lane_transport))
        self.stack.enter_context(patch.object(self.q, "t3_call", side_effect=self.backend))
        self.stack.enter_context(patch.object(lane.model_list, "first_available", return_value={"selection": MODEL}))
        self.threads = {name: {"threadId": name, "status": "completed", "model": MODEL["model"],
                               "providerInstanceId": MODEL["instanceId"]} for name in ("first", "second")}
        self.runs = {}
        self.sent = []
        self.pages = []
        self.settled = []

    def spy(self, method):
        return patch.object(LiveRunner, method, autospec=True, side_effect=getattr(LiveRunner, method))

    def lane_transport(self, argv, **_):
        if argv[0] == lane.COORDQ:
            result = self.queue.cli(argv)
        else:
            self.assertEqual(argv[:2], ["t3mcp", "call"])
            code, raw = self.backend(argv[2], json.loads(argv[3]))
            result = subprocess.CompletedProcess(argv, code, raw, "")
        if result.returncode:
            raise subprocess.CalledProcessError(result.returncode, argv, result.stdout, result.stderr)
        return result.stdout

    def backend(self, tool, args, **_):
        if tool == "t3_thread_list":
            cursor = args.get("cursor", 0)
            self.pages.append(cursor)
            rows = list(self.threads.values())
            return 0, json.dumps({"threads": rows[cursor:cursor + 1],
                                  "nextCursor": cursor + 1 if cursor + 1 < len(rows) else None})
        thread = args["threadId"]
        row = self.threads[thread]
        if tool == "t3_thread_read":
            return 0, json.dumps({"thread": row, "recentRuns": self.runs.get(thread, [])})
        if tool == "t3_thread_send":
            self.sent.append(args)
            run = {"runId": f"run-{thread}", "status": "running"}
            self.runs[thread] = [run]
            row["status"] = "running"
            return 0, json.dumps(run)
        self.assertEqual((tool, args.get("action")), ("t3_thread_organize", "settle"))
        self.settled.append(thread)
        row["settled"] = True
        return 0, '{"sequence":1}'

    def test_flag_off_uses_legacy_read_send_and_settle(self):
        self.queue.config.write_text('{"RUNNER_PORT": false}')
        ledger = {}
        with self.spy("read") as read, self.spy("send") as send, self.spy("settle") as settle:
            self.assertEqual([row["threadId"] for row in lane.project_threads("project")], ["first", "second"])
            self.assertEqual(lane.send("first", "fix", "fix fixture", ledger, f"fix:{REPO}#1:{HEAD}"), "queued #1")
            self.q.drain()
            self.assertTrue(lane.settle_dead_run("second", ledger))
            for operation in (read, send, settle):
                operation.assert_not_called()
        self.assertEqual(self.pages, [0, 1])
        self.assertEqual(self.sent, [{"threadId": "first", "message": "fix"}])
        self.assertEqual(self.settled, ["second"])
        self.assertEqual(ledger["ticket-settled:second"], "settled")

    def test_missing_flag_keeps_legacy_settlement_with_orb_dispatch_on(self):
        self.queue.config.write_text("{}")
        with patch.dict(os.environ, ORB_DISPATCH="1"), self.spy("settle") as settle:
            self.assertIsInstance(lane.orb_dispatch.live_runner(None), LiveRunner)
            self.assertTrue(lane.settle_dead_run("first", {}))
        settle.assert_not_called()

    def test_flag_on_queued_sends_keep_completion_rows_after_settling_and_rollback(self):
        ledger = {}
        with self.spy("read") as read, self.spy("send") as send, self.spy("settle") as settle:
            self.assertEqual([row["threadId"] for row in lane.project_threads("project")], ["first", "second"])
            for index, thread in enumerate(self.threads, 1):
                self.assertEqual(lane.send(thread, "fix", f"fix fixture {index}", ledger,
                                           f"fix:{REPO}#{index}:{HEAD}"), f"queued #{index}")
            self.q.drain()
            for thread in self.threads:
                self.threads[thread]["status"] = self.runs[thread][0]["status"] = "completed"
                self.assertTrue(lane.settle_dead_run(thread, ledger))
            pending = self.q.load()
            statuses = self.q.launch_statuses(pending, set())
            self.assertEqual(statuses, {f"run-{thread}": "completed" for thread in self.threads})
            self.assertEqual(send.call_count, 2)
            self.assertEqual(settle.call_count, 2)
            self.assertGreaterEqual(read.call_count, 6)
        self.assertEqual(self.pages, [0, 1])
        jobs = {args["clientRequestId"] for args in self.sent}
        self.assertEqual(jobs, set(pending["launchAttempts"]))
        self.assertEqual(self.settled, ["first", "second"])
        write = self.q.journal.emit
        retry = self.sent[-1]["clientRequestId"]

        def fail_one_write(event, *args, **fields):
            if event == "job_ended" and fields["job_id"] == retry:
                return None
            return write(event, *args, **fields)

        with patch.object(self.q.journal, "emit", side_effect=fail_one_write):
            self.q.reconcile_launch_attempts(pending, set(), statuses, None)
        self.assertEqual(set(pending["launchAttempts"]), {retry})
        self.q.save(pending)
        self.queue.config.write_text('{"RUNNER_PORT": false}')
        pending = self.q.load()
        self.q.reconcile_launch_attempts(pending, set(), {}, None)
        self.q.reconcile_launch_attempts(pending, set(), {}, None)
        self.assertEqual(pending["launchAttempts"], {})
        rows = [(row["data"]["job_id"], row["data"]["outcome"]) for row in self.queue.rows("job_ended")]
        self.assertCountEqual(rows, [(job, "finished") for job in jobs])
        print(f"job_ended: {len(jobs)} expected, {len(rows)} recorded, 0 lost, 0 duplicates")

    def test_unconfirmed_settlement_and_malformed_page_leave_no_receipt(self):
        ledger = {}
        with patch.object(lane, "run", return_value='{"sequence": true}'):
            self.assertFalse(lane.settle_dead_run("first", ledger))
        self.assertEqual(ledger, {})
        with patch.object(lane, "run", side_effect=['{"threads": [], "nextCursor": 1}', '{"threads": null}']):
            self.assertEqual(lane.idle_completed_threads(), [])
        self.assertEqual(self.settled, [])


class EnabledIdleSettlement(test_archive_finished_threads_proof.ArchiveFinishedThreadsProof):
    def setUp(self):
        super().setUp()
        config = Path(os.environ["COORDQ_DIR"]) / "tickets.json"
        config.write_text('{"RUNNER_PORT": true}')
        self.enter(patch.dict(os.environ, COORDQ_TICKETS_CONFIG=str(config)))

    def test_unread_gate_waits_one_pass_and_wrong_head_stays_unread(self):
        with patch.object(LiveRunner, "read_for_settlement", autospec=True,
                          side_effect=LiveRunner.read_for_settlement) as read:
            super().test_unread_gate_waits_one_pass_and_wrong_head_stays_unread()
        self.assertIn(("T-bad", HEAD), [call.args[1:] for call in read.call_args_list])

    def test_partial_archive_failure_retries_only_failed_thread(self):
        with patch.object(LiveRunner, "archive_idle_threads", autospec=True,
                          side_effect=LiveRunner.archive_idle_threads) as archive:
            super().test_partial_archive_failure_retries_only_failed_thread()
        self.assertEqual(archive.call_args.args[1], ["T-retry"])
