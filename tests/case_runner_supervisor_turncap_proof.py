import json
import os
import subprocess
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from coordinator.overnight import turn_cap
from tests import test_background_wake_resend_proof as wake
from tests import test_supervisor_acts_proof as recovery
from tests.test_gatekeep_backstop_reviewer import load_coordq
from tests.test_supervisor_events_proof import load_supervisor


class RunnerSupervisorTurncapProof(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = self.root / "tickets.json"
        env = patch.dict(os.environ, COORDQ_DIR=temp.name, COORD_JOURNAL_DIR=temp.name,
                         COORD_INBOX_HOOK="off", COORDQ_TICKETS_CONFIG=str(self.config))
        env.start()
        self.addCleanup(env.stop)
        self.config.write_text('{"RUNNER_PORT": true}')
        self.sup = load_supervisor()
        receipt = patch.object(self.sup.journal, "installation_receipt", return_value={})
        receipt.start()
        self.addCleanup(receipt.stop)

    def trace_port(self, module):
        factory = module.live_runner
        ports = []

        def bind(*args, **kwargs):
            if runner := factory(*args, **kwargs):
                ports.append(Mock(wraps=runner))
                return ports[-1]
            return None

        spy = patch.object(module, "live_runner", side_effect=bind)
        spy.start()
        self.addCleanup(spy.stop)
        return ports

    def test_flag_off_matches_wire_and_queued_race_cancels_only_the_continuation(self):
        ports = self.trace_port(self.sup)
        current = {**wake.INACTIVE, "parentThreadId": None, "blockedOnThreadWait": False,
                   "pendingBackgroundTasks": []}
        snapshot = json.dumps({"thread": current, "items": wake.OPUS_ACTIVITY})
        expected = None
        for config in ("{}", '{"RUNNER_PORT": false}', '{"RUNNER_PORT": "true"}', "{", '{"RUNNER_PORT": true}'):
            with self.subTest(config=config):
                self.config.write_text(config)
                call = Mock(side_effect=[(0, snapshot), (0, '{"delivery":"queued","runId":"next"}'), (0, "{}")])
                with patch.object(self.sup.route, "_same_checkpoint_head", return_value=True):
                    event = ("opus", wake.RUN, "fixture", wake.REPO, "ticket", "", 2, "", "", "")
                    self.assertTrue(self.sup.on_thread_ended(call, self.fail, set(), set(), event, lambda: True))
                if expected is None:
                    expected = call.call_args_list
                self.assertEqual(call.call_args_list, expected)
                self.assertEqual([c.args[0] for c in expected], ["t3_thread_read", "t3_thread_send", "t3_queue"])
                self.assertEqual(expected[-1].args[1], {"threadId": "opus", "action": "cancel", "queuedRunId": "next"})
                self.assertTrue(all(c.kwargs == {"timeout": 1} for c in expected))
                self.assertEqual(len(ports), int(config == '{"RUNNER_PORT": true}'))
        ports[0].read.assert_called_once()
        ports[0].send.assert_called_once()
        ports[0].stop.assert_called_once_with("opus", "next", queued=True, timeout=1)

    def test_background_multiple_candidates_keep_the_valid_wake_after_a_bad_read(self):
        fixture = wake.BackgroundWakeResendProof()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        ports = self.trace_port(fixture.sup)
        fixture.candidates.insert(0, {**wake.THREAD, "threadId": "unreadable"})
        fixture.reports["unreadable"] = None
        fixture.report["items"] = [wake.wait(wake.TASK, "second-task")]
        fixture.dispatch()
        fixture.dispatch()
        self.assertEqual(len(fixture.sent), 1)
        self.assertIn(f"{wake.TASK}, second-task", fixture.sent[0]["message"])
        self.assertTrue(any("unreadable" in log for log in fixture.logs))
        self.assertEqual(ports[0].read.call_count, 3)
        ports[0].send.assert_called_once()
        ports[1].send.assert_not_called()

    def test_queued_recovery_keeps_the_existing_action_key_and_deduplication(self):
        fixture = recovery.SupervisorActsProof()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.seed()
        q = fixture.make_dispatcher()
        ports = self.trace_port(fixture.sup)
        fixture.sup.dispatch(q)
        queue = q.load()
        sends = {item["args"]["threadId"]: item for item in queue["items"] if item["tool"] == "t3_thread_send"}
        self.assertEqual(len(sends), 5)
        self.assertEqual(sends["builder-1489"]["actionKey"], f"supervisor:ticket:{wake.REPO}#1489:a1")
        self.assertEqual(sum(port.send.call_count for port in ports), 5)
        self.assertEqual(sum(port.read.call_count for port in ports), 4)
        fixture.sup.dispatch(q)
        self.assertEqual(q.load(), queue)

    def test_interrupted_jobs_keep_their_existing_completion_rows_across_retry(self):
        ports = self.trace_port(turn_cap)
        q = load_coordq()
        now = datetime.now(timezone.utc)
        jobs = [f"ticket:{wake.REPO}#{number}:a1" for number in (7, 8)]
        threads = ["first", "second"]
        state = {"handled": []}
        statuses = dict.fromkeys(threads, "running")

        def interrupt(cli, tool, args):
            self.assertEqual((cli, tool), ("t3mcp", "t3_thread_interrupt"))
            handle = args["threadId"]
            self.assertEqual(args, {"threadId": handle, "runId": f"{handle}-old"})
            if handle == "first" and rpc.call_count == 1:
                raise subprocess.TimeoutExpired(cli, turn_cap.CALL_TIMEOUT)
            statuses[handle] = "interrupted"
            return {}

        def active(_cli, _tool, thread, _observe):
            old = now - timedelta(minutes=11)
            return f"{thread['threadId']}-old", 1, old, old, False

        queue = {"items": [], "launchAttempts": {
            jobs[index]: {"runnerJob": True, "thread": thread, "logged": True,
                          "fields": {"item": index + 7, "repo": wake.REPO, "ticket": index + 7,
                                     "head": "a" * 40, "started": time.time() - 1000}}
            for index, thread in enumerate(threads)
        }}
        q.save(queue)
        by_id = [{"threadId": handle} for handle in threads]
        with patch.object(turn_cap, "current_run", side_effect=active), \
                patch.object(turn_cap, "call", side_effect=interrupt) as rpc, \
                patch.object(turn_cap, "log_hit"), patch.object(turn_cap, "save_state"):
            with self.assertRaises(subprocess.TimeoutExpired):
                turn_cap.handle_thread("fixture", by_id[0], state, False)
            self.assertEqual(state["handled"], [])
            for thread in by_id:
                turn_cap.handle_thread("fixture", thread, state, False)
            turn_cap.handle_thread("fixture", by_id[0], state, False)
            self.assertEqual(rpc.call_count, 3)
        self.assertEqual(state["handled"], ["first-old", "second-old"])
        self.assertEqual([port.stop.call_args.args for port in ports],
                         [("first", "first-old"), ("first", "first-old"), ("second", "second-old")])
        self.assertFalse([row for row in q.journal.recent_rows() if row["event"] == "job_ended"])
        emit = q.journal.emit

        def fail_one_end(event, actor, **fields):
            if event == "job_ended" and fields["job_id"] == jobs[0]:
                return None
            return emit(event, actor, **fields)

        with patch.object(q.journal, "emit", side_effect=fail_one_end):
            q.reconcile_launch_attempts(queue, set(), statuses, None)
        q.save(queue)
        self.assertEqual(set(q.load()["launchAttempts"]), {jobs[0]})
        self.config.write_text('{"RUNNER_PORT": false}')
        fresh = load_coordq()
        replay = fresh.load()
        fresh.reconcile_launch_attempts(replay, set(), statuses, None)
        rows = [row for row in fresh.journal.recent_rows() if row["event"] == "job_ended"]
        self.assertCountEqual([(row["data"]["job_id"], row["data"]["outcome"]) for row in rows],
                              [(job, "stopped") for job in jobs])
        self.assertEqual(replay["launchAttempts"], {})
