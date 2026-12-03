import fcntl
import io
import json
import os
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from tests.test_check_proof import BIN, load
from tests.test_gatekeep_backstop_reviewer import load_coordq


REPO = "example/repo"
MODEL = {"instanceId": "codexSubscription", "model": "fixture"}
PROJECT = "fixture-project"
JOB = f"ticket:{REPO}#7:a1"
OTHER = f"ticket:{REPO}#8:a1"
HEAD = "a" * 40


class RunnerTicketProof(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.path = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.config = self.path / "tickets.json"
        self.config.write_text('{"RUNNER_PORT": true}')
        stack.enter_context(patch.dict(os.environ, COORDQ_DIR=str(self.path),
                                     COORD_JOURNAL_DIR=str(self.path / "journal"),
                                     COORDQ_TICKETS_CONFIG=str(self.config), COORD_INBOX_HOOK="off",
                                     ORB_DISPATCH="0"))
        self.ticket = load(BIN / "ticket", "ticket_runner_fixture")
        self.q = load_coordq()
        self.q.save({"next": 1, "items": []})
        self.active = set()
        for name, replacement in {
            "cap": lambda: 20,
            "review_max": lambda: 20,
            "active_thread_ids": self.active.copy,
            "live": lambda: len(self.active),
            "wants_rules": lambda *_: False,
            "reviewer_cooling": lambda *_: False,
            "kill_switch_on": lambda: False,
            "rebalance_launch_args": lambda args, *_, **__: args,
            "tool_schema": lambda *_: {},
            "with_model": lambda args, **_: (args, None),
            "harness_only_refusal": lambda *_: None,
            "schema_refusal": lambda *_: None,
            "_kick_dispatch": lambda: None,
        }.items():
            stack.enter_context(patch.object(self.q, name, replacement))
        stack.enter_context(patch.object(self.q.journal, "installation_receipt", return_value={}))
        stack.enter_context(patch.object(self.ticket, "assemble_brief", return_value="Build the fixture"))
        stack.enter_context(patch.object(self.ticket, "default_branch", return_value="main"))

    def build(self, number=7, *, head=None):
        cfg = self.ticket.tickets_config.load()
        cfg["repos"] = {REPO: {"projectId": PROJECT}}
        return self.ticket.build_start(cfg, {
            "repo": REPO, "number": number, "type": "standard", "builderSelection": MODEL,
            "key": f"MO-{number}", "title": f"MO-{number} fixture", "priority": "1", "stackRef": head,
        }, 1, {})

    def cli(self, command, _timeout=30, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        with patch("sys.argv", command), patch("sys.stdin", io.StringIO(stdin or "")), \
                redirect_stdout(out), redirect_stderr(err):
            try:
                self.q.main()
            except SystemExit as exc:
                code = exc.code
            else:
                code = 0
        return subprocess.CompletedProcess(command, code, out.getvalue(), err.getvalue())

    def rows(self, event):
        return [row for row in self.q.journal.recent_rows() if row["event"] == event]

    def test_flag_off_reproduces_legacy_read_and_start(self):
        for value in ({}, {"RUNNER_PORT": False}, {"RUNNER_PORT": "true"}):
            with self.subTest(config=value):
                self.config.write_text(json.dumps(value))
                page = {"threads": [{"threadId": "known", "clientRequestId": JOB}]}
                reply = subprocess.CompletedProcess([], 0, json.dumps(page), "")
                with patch.object(self.ticket, "run", return_value=reply) as transport:
                    self.assertEqual(self.ticket.active_builder_requests(PROJECT, {JOB}), {JOB})
                    argv, _, payload = transport.call_args.args
                    self.assertEqual(argv, [self.ticket.T3MCP, "call", "t3_thread_list", "-"])
                    self.assertEqual(json.loads(payload)["projectId"], PROJECT)
                _, command, _ = self.build()
                self.assertEqual(command[:2], [self.ticket.COORDQ, "start"])
        self.assertEqual(self.cli(command).returncode, 0)
        self.assertFalse(self.q.load()["items"][0].get("runnerJob"))

    def test_flag_on_reads_all_pages_and_prior_receipts(self):
        (self.path / "dispatch-receipts.json").write_text(json.dumps({JOB: "prior"}))
        pages = [
            {"threads": [{"threadId": "another", "clientRequestId": OTHER}], "nextCursor": 1, "total": 2},
            {"threads": [{"threadId": "prior"}], "total": 2},
        ]
        amp = {"threadId": "T-existing", "title": "Existing Amp builder", "projectId": PROJECT}
        requested = []

        def backend(tool, args, **_):
            self.assertEqual(tool, "t3_thread_list")
            requested.append(args.copy())
            return 0, self.q.orb_bridge.with_orbs(json.dumps(pages[args.get("cursor", 0)]), {}, args)

        with patch.object(self.ticket, "run", side_effect=self.cli) as client, \
                patch.object(self.q.orb_bridge, "thread_rows", return_value=[amp]), \
                patch.object(self.q, "t3_call", side_effect=backend):
            slots = self.ticket._admission_threads(self.ticket.builder_reader(), PROJECT, "", 3)
            self.assertEqual(set(slots), {"prior", "another", "T-existing"})
            requested.clear()
            self.assertEqual(self.ticket.active_builder_requests(PROJECT, {JOB, OTHER}) - {None}, {JOB, OTHER})
            self.assertEqual(client.call_args.args[0][1:4], ["runner", "read", "list"])
            self.assertEqual([args.get("cursor") for args in requested], [None, 1])
            self.assertTrue(all("waiting" in args["statuses"] for args in requested))

    def test_builder_job_read_preserves_receipt_identity(self):
        (self.path / "dispatch-receipts.json").write_text(json.dumps({JOB: "prior"}))
        ledger = [{"kind": "intent", "attempt": 1}]
        live = '{"thread":{"threadId":"prior","status":"running"}}'
        with patch.object(self.ticket, "run", side_effect=self.cli) as client, \
                patch.object(self.q, "t3_call", return_value=(0, live)) as backend:
            with self.assertRaisesRegex(self.ticket.Refuse, "already started"):
                self.ticket.assert_not_active({}, {"repo": REPO, "number": 7}, ledger)
            self.assertEqual(client.call_args.args[0][1:4], ["runner", "read", "job"])
            backend.assert_called_once_with("t3_thread_read", {"threadId": "prior", "limit": 1})

    def test_malformed_or_stalled_reads_refuse_admission(self):
        repeated = '{"threads": [{"threadId": "prior"}], "nextCursor": 1}'
        for responses, error in [([(0, "{}")], "cannot read builder activity"),
                                 ([(0, repeated)] * 2, "pagination did not advance"),
                                 ([(1, "fixture timeout")], "cannot read builder activity")]:
            with self.subTest(error=error), patch.object(self.ticket, "run", side_effect=self.cli), \
                    patch.object(self.q, "t3_call", side_effect=responses):
                with self.assertRaisesRegex(self.ticket.Refuse, error):
                    self.ticket.active_builder_requests(PROJECT, {JOB})
        for operation in ("read", "start"):
            argv = ["coordq", "runner", operation, *(["list"] if operation == "read" else []), "["]
            response = self.cli(argv)
            self.assertNotEqual(response.returncode, 0)
            self.assertIn("expects a JSON object", response.stderr)
        self.assertEqual(self.q.load()["items"], [])

    def test_runner_rejects_incomplete_or_invalid_activity(self):
        for reply, error in [({'threads': [], 'total': 1}, "incomplete runner activity"),
                             ({'threads': [{'threadId': ''}]}, "invalid runner job handle")]:
            with self.subTest(error=error), patch.object(self.q, "t3_call", return_value=(0, json.dumps(reply))):
                result = self.cli(["coordq", "runner", "read", "list", "{}"])
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(error, result.stderr)

    def test_queue_launch_and_terminal_journal_survive_restart(self):
        for number, request, pinned in [(7, JOB, None), (8, OTHER, HEAD)]:
            job, command, payload = self.build(number, head=pinned)
            self.assertEqual((job, command[1:3]), (request, ["runner", "start"]))
            receipt = self.cli(command)
            self.assertEqual(receipt.returncode, 0, receipt.stderr)
            self.assertTrue(receipt.stdout.startswith("queued #"), receipt.stdout)
            item = self.q.load()["items"][-1]
            self.assertTrue(item["runnerJob"])
            self.assertEqual(item["args"], {**payload, "title": f"MO-{number} · fixture [{request}]"})
            self.assertEqual(item["priority"], 3)

        self.config.write_text('{"RUNNER_PORT": false}')
        self.active.update(("first", "second"))
        replies = [(0, json.dumps({"threadId": name})) for name in ("first", "second")]
        with patch.object(self.q, "call", side_effect=replies) as dispatch:
            self.q.drain()
        self.assertEqual(dispatch.call_count, 2)
        self.assertEqual(self.rows("job_ended"), [])

        fresh = load_coordq()
        queue = fresh.load()
        statuses = {"first": "completed", "second": "failed"}
        fresh.reconcile_launch_attempts(queue, {"first"}, {}, None)
        self.assertEqual(self.rows("job_ended"), [])

        real_emit = fresh.journal.emit
        with patch.object(fresh.journal, "emit", side_effect=lambda event, *args, **kw:
                          None if event == "job_ended" else real_emit(event, *args, **kw)):
            fresh.reconcile_launch_attempts(queue, set(), statuses, None)
        self.assertEqual(self.rows("job_ended"), [])
        self.assertEqual({key: record["outcome"] for key, record in fresh.load()["launchAttempts"].items()},
                         {JOB: "completed", OTHER: "failed"})

        self.config.write_text('{"RUNNER_PORT": true}')
        with open(fresh.journal.journal_path(time.time()), "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            fresh.reconcile_launch_attempts(fresh.load(), set(), {}, None)
        self.assertEqual(self.rows("job_ended"), [])
        self.assertEqual(set(fresh.load()["launchAttempts"]), {JOB, OTHER})
        self.config.write_text('{"RUNNER_PORT": false}')
        queue = fresh.load()
        self.assertTrue(fresh.reconcile_launch_attempts(queue, set(), {}, None))
        fresh.save(queue)
        self.assertEqual(len(self.rows("job_ended")), 2, "rollback cannot strand spooled completions")
        self.config.write_text('{"RUNNER_PORT": true}')
        fresh.journal.emit("fixture_flush", "test")
        self.assertCountEqual([(r["data"]["job_id"], r["head"], r["data"]["outcome"])
                               for r in self.rows("job_ended")],
                              [(JOB, None, "finished"), (OTHER, HEAD, "failed")])
        self.assertCountEqual([r["attempt"] for r in self.rows("attempt_ended")], [JOB, OTHER])
        self.assertEqual(fresh.load()["launchAttempts"], {})

    def test_lost_launch_receipt_recovers_terminal_job_by_request(self):
        _, command, _ = self.build()
        self.assertEqual(self.cli(command).returncode, 0)
        with patch.object(self.q, "call", return_value=(0, "{}")):
            self.q.drain()
        fresh = load_coordq()
        queue = fresh.load()
        self.assertFalse(queue["launchAttempts"][JOB].get("thread"))
        self.assertEqual(queue["items"], [])
        title = f"MO-7 · fixture [{JOB}]"
        terminal = {"threads": [{"threadId": "fast", "title": title, "status": "completed"},
                                {"threadId": "other", "title": title + " extra", "status": "completed"}], "total": 2}
        with patch.object(fresh, "t3_call", return_value=(0, json.dumps(terminal))) as listing, \
                patch.object(fresh, "thread_status_or_none", return_value="completed"):
            known = fresh.launch_statuses(queue, set())
        self.assertEqual(known, {"fast": "completed"})
        self.assertEqual(listing.call_args.args[1]["titleContains"], title)
        self.assertNotIn("statuses", listing.call_args.args[1])
        self.assertTrue(fresh.reconcile_launch_attempts(queue, set(), known, None))
        self.assertEqual([(r["data"]["job_id"], r["data"]["outcome"]) for r in self.rows("job_ended")],
                         [(JOB, "finished")])

    def test_flag_off_after_enqueue_still_records_completion(self):
        _, command, _ = self.build()
        receipt = self.cli(command)
        self.assertEqual(receipt.returncode, 0, receipt.stderr)
        self.config.write_text('{"RUNNER_PORT": false}')
        self.active.add("prior")
        with patch.object(self.q, "call", return_value=(0, '{"threadId":"prior"}')):
            self.q.drain()

        fresh = load_coordq()
        queue = fresh.load()
        self.assertTrue(fresh.reconcile_launch_attempts(queue, set(), {"prior": "completed"}, None))
        queue = fresh.load()
        self.assertTrue(fresh.reconcile_launch_attempts(queue, set(), {}, None))
        fresh.save(queue)
        self.assertEqual([r["data"]["job_id"] for r in self.rows("job_ended")], [JOB])
        self.assertEqual(fresh.load()["launchAttempts"], {})

    def test_runner_start_does_not_admit_gate_or_send(self):
        _, command, payload = self.build()
        for changes in ({"clientRequestId": f"gate:{REPO}#7:{HEAD}", "taskType": "review"},
                        {"threadId": "existing"}):
            with self.subTest(changes=changes):
                response = self.cli([*command[:3], json.dumps({**payload, **changes}), *command[4:]])
                self.assertNotEqual(response.returncode, 0)
                self.assertIn("requires a ticket builder launch", response.stderr)
        self.assertEqual(self.q.load()["items"], [])
