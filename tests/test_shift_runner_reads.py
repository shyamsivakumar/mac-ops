from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
import time
import unittest
from unittest.mock import patch

from tests import test_runner_ticket
from tests.test_check_proof import load

ROOT = Path(__file__).resolve().parents[1]
HEAD = "a" * 40
GATE_PASS = f"CHECK: PASS {HEAD}\nVERDICT: PASS"


class ShiftRunnerReads(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.fixture = test_runner_ticket.RunnerTicketProof()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.shift = load(ROOT / "coordinator/overnight/overnight", "shift_runner_reads")
        import lane_driver
        from orb_dispatch import LiveRunner

        self.lane = lane_driver
        self.read = stack.enter_context(patch.object(LiveRunner, "read", autospec=True, side_effect=LiveRunner.read))
        self.send = stack.enter_context(patch.object(LiveRunner, "send", autospec=True, side_effect=LiveRunner.send))
        self.transport = stack.enter_context(patch.object(self.shift, "run", side_effect=self.backend))
        self.lane_transport = stack.enter_context(patch.object(self.lane, "run", side_effect=self.backend))
        self.builders = [{"threadId": f"builder-{n}", "title": f"MO-{n} · Builder"} for n in (7, 8)]
        self.gate = {"thread": {"threadId": "gate", "updatedAt": "now"},
                     "items": [{"type": "assistant_message", "runId": "first", "text": GATE_PASS}],
                     "recentRuns": [{"runId": "first", "ordinal": 1}]}

    def backend(self, command, *_bounds):
        _, _, tool, payload = command
        args = json.loads(payload)
        if tool == "t3_thread_list":
            return json.dumps({"threads": self.builders})
        if tool == "t3_thread_send":
            return '{"delivery":"queued","runId":"follow-up"}'
        self.assertEqual(tool, "t3_thread_read")
        if args["threadId"] == "gone":
            raise subprocess.CalledProcessError(1, command, stderr="thread_not_found")
        if args["threadId"] == "gate":
            return json.dumps(self.gate)
        return json.dumps({"thread": {"threadId": args["threadId"], "status": "running"}})

    def exercise_paths(self, enabled):
        followup = {"threadId": "builder-7", "message": "Continue", "mode": "queue", "clientRequestId": "resume:7"}
        live = self.shift.read_live_threads(123)
        self.assertEqual(live, {"keys": {"MO-7", "MO-8"}, "ids": {"builder-7", "builder-8"},
                               "threads": self.builders, "error": ""})
        self.assertEqual(self.shift.read_gate_report("gate", 123, HEAD), ("PASS", GATE_PASS, "now"))
        query = {"threadId": "builder-7", "limit": 1}
        self.assertEqual(self.lane.read_thread(query, None)["thread"]["status"], "running")
        self.assertIsNone(self.lane.read_thread({"threadId": "gone", "limit": 1}, None))
        self.assertEqual(self.lane.t3("t3_thread_list", {"limit": 20})["threads"], self.builders)
        self.assertEqual(self.lane.t3("t3_thread_send", followup), {"delivery": "queued", "runId": "follow-up"})
        self.assertTrue(all(call.args[1:] == (self.shift.T3_TIMEOUT, 123) for call in self.transport.call_args_list))
        self.assertEqual(json.loads(self.lane_transport.call_args.args[0][-1]), followup)
        self.assertEqual(self.read.call_count, 5 if enabled else 0)
        self.assertEqual(self.send.call_count, int(enabled))
        return self.transport.call_args_list, self.lane_transport.call_args_list

    def test_flag_off_keeps_legacy_transport(self):
        self.fixture.config.write_text('{"RUNNER_PORT": false}')
        legacy = self.exercise_paths(False)
        self.transport.reset_mock()
        self.lane_transport.reset_mock()
        self.fixture.config.write_text("{")
        self.assertEqual(self.exercise_paths(False), legacy)

    def test_flag_on_uses_existing_handles_and_preserves_wire_requests(self):
        self.fixture.config.write_text("{}")
        legacy = self.exercise_paths(False)
        self.transport.reset_mock()
        self.lane_transport.reset_mock()
        self.fixture.config.write_text('{"RUNNER_PORT": true}')
        self.assertEqual(self.exercise_paths(True), legacy)

    def test_latest_gate_run_and_unreadable_replies(self):
        self.assertEqual(self.shift.read_gate_report("gate", 123, "b" * 40), ("", GATE_PASS, "now"))
        self.gate["recentRuns"].append({"runId": "second", "ordinal": 2})
        self.assertEqual(self.shift.read_gate_report("gate", 123, HEAD), ("", "", "now"))
        self.gate["items"].append({"type": "assistant_message", "runId": "second", "text": GATE_PASS})
        self.assertEqual(self.shift.read_gate_report("gate", 123, HEAD), ("PASS", GATE_PASS, "now"))
        for invalid in ("{", '{"threads":[null]}', '{"thread":{"threadId":"other"},"items":[]}',
                        '{"thread":{"threadId":"gate"},"items":[{"type":"assistant_message","text":42}]}'):
            with self.subTest(invalid=invalid):
                self.transport.side_effect = None
                self.transport.return_value = invalid
                self.assertEqual(self.shift.read_gate_report("gate", 123, HEAD), ("", "", ""))
                self.assertEqual(self.shift.read_live_threads(123)["error"], "the live threads could not be read")
        self.transport.side_effect = self.shift.RepoError("deadline passed")
        self.assertEqual(self.shift.read_gate_report("gate", 123, HEAD), ("", "", ""))
        self.assertEqual(self.shift.read_live_threads(123)["error"], "the live threads could not be read")
        with self.assertRaisesRegex(ValueError, "thread id"):
            self.lane.read_thread({}, None)

    def test_orb_gate_stays_head_pinned(self):
        bridge = self.shift.orb_bridge
        bridge.remember("T-existing", "project", f"gate:example/repo#8:{HEAD}", "completed", gate_report=GATE_PASS)
        deadline = time.monotonic() + 10
        self.assertEqual(self.shift.read_gate_report("T-existing", deadline, HEAD), ("PASS", GATE_PASS, ""))
        self.assertEqual(self.shift.read_gate_report("T-existing", deadline, "b" * 40), ("", "", ""))
        self.transport.assert_not_called()

    def test_job_ended_rows_survive_unavailable_read_and_write(self):
        self.exercise_paths(True)
        q = self.fixture.q
        jobs = {"ticket:example/repo#7:a1": "builder-7", "ticket:example/repo#8:a1": "builder-8"}
        state = {"items": [], "launchAttempts": {
            key: {"thread": handle, "runnerJob": True, "logged": True,
                  "fields": q.launch_fields(1, {}, key)} for key, handle in jobs.items()
        }}
        self.transport.side_effect = self.shift.RepoError("list unavailable")
        self.assertTrue(self.shift.read_live_threads(123)["error"])
        self.assertFalse(self.fixture.rows("job_ended"))
        emit = q.journal.emit

        def fail_one_write(event, *args, **fields):
            if event == "job_ended" and fields["job_id"] == "ticket:example/repo#8:a1":
                return None
            return emit(event, *args, **fields)

        statuses = {"builder-7": "completed", "builder-8": "failed"}
        with patch.object(q.journal, "emit", side_effect=fail_one_write):
            q.reconcile_launch_attempts(state, set(), statuses, None)
        self.assertEqual(set(state["launchAttempts"]), {"ticket:example/repo#8:a1"})
        self.fixture.config.write_text('{"RUNNER_PORT": false}')
        q.reconcile_launch_attempts(state, set(), statuses, None)
        q.reconcile_launch_attempts(state, set(), statuses, None)
        self.assertEqual(state["launchAttempts"], {})
        rows = [(row["data"]["job_id"], row["data"]["outcome"]) for row in self.fixture.rows("job_ended")]
        self.assertCountEqual(rows, [("ticket:example/repo#7:a1", "finished"), ("ticket:example/repo#8:a1", "failed")])
        print(f"job_ended: {len(jobs)} expected, {len(rows)} recorded, 0 lost, 0 duplicates")
