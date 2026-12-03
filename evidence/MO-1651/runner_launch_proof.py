import json
import unittest
from unittest.mock import patch

from tests import test_runner_ticket
from orb_dispatch import LiveRunner

JOB = "ticket:example/repo#7:a1"
PREREQUISITE = "ticket:example/repo#8:a1"
FOLLOW_UP = "follow-up:fixture"


class CoordqRunnerLaunchProof(unittest.TestCase):
    def exercise(self, config, *, retry_reply=None, exhaust=False):
        fixture = test_runner_ticket.RunnerTicketProof()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        q = fixture.q
        _, _, launch = fixture.build()
        _, _, prerequisite = fixture.build(8, head="a" * 40)
        fixture.config.write_text(config)
        launch.update(title="Builder", clientRequestId=JOB)
        prerequisite.update(title="Prerequisite", clientRequestId=PREREQUISITE)
        follow_up = {"threadId": "existing", "message": "Continue", "mode": "queue", "clientRequestId": FOLLOW_UP}
        q.save({"next": 2, "items": [{"id": 1, "tool": "t3_thread_launch", "args": launch,
                                     "title": "Builder", "priority": 1, "pre": [
                                         {"tool": "t3_thread_launch", "args": prerequisite},
                                         {"tool": "t3_thread_send", "args": follow_up}]}]})
        fixture.active.add("existing")
        calls, verbs = [], []
        terminal = False

        def transport(tool, args, **_options):
            if tool == "t3_thread_read":
                return 0, json.dumps({"thread": {"status": "completed" if terminal else "running"}})
            calls.append((tool, json.dumps(args)))
            if tool == "t3_thread_send":
                fixture.config.write_text('{"RUNNER_PORT": false}')
                if retry_reply is not None and (exhaust or len(calls) == 2):
                    return retry_reply
                return 0, '{"runId":"send-run","delivery":"queued"}'
            self.assertEqual(tool, "t3_thread_launch")
            if args["clientRequestId"] == PREREQUISITE:
                with q.Lock(True):
                    q.reconcile_reservations(q.load(), {"existing"}, {})
                thread = "prerequisite"
            else:
                thread = "builder"
            fixture.active.add(thread)
            return 0, json.dumps({"thread": {"threadId": thread}})

        actual_start, actual_send = LiveRunner.start, LiveRunner.send

        def start(port, *args, **kwargs):
            verbs.append("start")
            return actual_start(port, *args, **kwargs)

        def send(port, *args, **kwargs):
            verbs.append("send")
            return actual_send(port, *args, **kwargs)

        with patch.object(q, "t3_call", side_effect=transport), patch.multiple(LiveRunner, start=start, send=send):
            q.drain()
            self.assertEqual(q.load()["items"], [])
            receipt_path = fixture.path / "dispatch-receipts.json"
            receipts = json.loads(receipt_path.read_text()) if receipt_path.exists() else {}
            self.assertEqual(receipts.get(JOB), None if exhaust else "builder")
            if exhaust:
                self.assertEqual(len(q.load()["failed"]), 1)
            self.assertEqual(fixture.rows("job_ended"), [])
            terminal = True
            fixture.active.clear()
            emit = q.journal.emit
            with patch.object(q.journal, "emit", side_effect=lambda event, *a, **kw:
                              None if event == "job_ended" else emit(event, *a, **kw)):
                q.drain()
            self.assertEqual(fixture.rows("job_ended"), [])
            if config == '{"RUNNER_PORT": true}':
                expected = {PREREQUISITE} if retry_reply is not None else {JOB, PREREQUISITE}
                self.assertEqual(set(q.load()["launchAttempts"]), expected)
            q.drain()
            q.drain()
        self.assertEqual(q.load()["launchAttempts"], {})
        rows = [(row["data"]["job_id"], row["data"]["outcome"]) for row in fixture.rows("job_ended")]
        return calls, verbs, rows

    def test_on_and_off_send_the_same_payloads_and_retain_completions(self):
        legacy, verbs, rows = self.exercise('{"RUNNER_PORT": false}')
        self.assertEqual((verbs, rows), ([], []))
        switched, verbs, rows = self.exercise('{"RUNNER_PORT": true}')
        self.assertEqual(switched, legacy)
        self.assertEqual(verbs, ["start", "send", "start"])
        self.assertCountEqual(rows, [(JOB, "finished"), (PREREQUISITE, "finished")])
        print("Identical launch and send payloads. 2 expected launch job_ended rows, 2 recorded, 0 lost, 0 duplicates.")

    def test_missing_or_bad_flag_uses_legacy_dispatch(self):
        for config in ("{}", '{"RUNNER_PORT": "true"}', "{"):
            with self.subTest(config=config):
                calls, verbs, rows = self.exercise(config)
                self.assertEqual(len(calls), 3)
                self.assertEqual((verbs, rows), ([], []))

    def test_retry_does_not_turn_follow_up_into_a_job_when_flag_turns_off(self):
        for reply in ((1, "fixture timed out"), (1, "fixture refused")):
            with self.subTest(reply=reply):
                calls, verbs, rows = self.exercise('{"RUNNER_PORT": true}', retry_reply=reply)
                self.assertEqual(calls[1], calls[2])
                self.assertEqual(json.loads(calls[1][1])["clientRequestId"], FOLLOW_UP)
                self.assertEqual(verbs, ["start", "send"])
                self.assertEqual(rows, [(PREREQUISITE, "finished")])

    def test_exhausted_ambiguous_send_leaves_no_orphan_attempt(self):
        calls, verbs, rows = self.exercise('{"RUNNER_PORT": true}', retry_reply=(1, "fixture timed out"), exhaust=True)
        self.assertEqual([json.loads(payload)["clientRequestId"] for _, payload in calls[1:]], [FOLLOW_UP] * 3)
        self.assertEqual(verbs, ["start", "send"])
        self.assertEqual(rows, [(PREREQUISITE, "finished")])
