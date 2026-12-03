import json
import unittest
from unittest.mock import patch

from tests import test_runner_ticket
from orb_dispatch import LiveRunner

JOB = "ticket:example/repo#7:a1"
FOLLOW_UP = "follow-up:fixture"


class CoordqRunnerLaunchProof(unittest.TestCase):
    def exercise(self, config, *, retry_reply=None):
        fixture = test_runner_ticket.RunnerTicketProof()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        q = fixture.q
        _, _, launch = fixture.build()
        fixture.config.write_text(config)
        launch.update(title="Builder", clientRequestId=JOB)
        follow_up = {"threadId": "existing", "message": "Continue", "mode": "queue", "clientRequestId": FOLLOW_UP}
        if retry_reply is not None:
            follow_up.pop("clientRequestId")
        q.save({"next": 2, "items": [{"id": 1, "tool": "t3_thread_launch", "args": launch,
                                     "title": "Builder", "priority": 1, "pre": [
                                         {"tool": "t3_thread_send", "args": follow_up}]}]})
        fixture.active.add("existing")
        calls, verbs = [], []
        terminal = False

        def transport(tool, args, **_options):
            if tool == "t3_thread_read":
                thread = args["threadId"]
                return 0, json.dumps({
                    "thread": {"status": "completed" if terminal else "running"},
                    "recentRuns": [{"runId": "send-run", "status": "completed" if terminal else "running"}]
                    if thread == "existing" else [],
                })
            calls.append((tool, json.dumps(args)))
            if tool == "t3_thread_send":
                fixture.config.write_text('{"RUNNER_PORT": false}')
                if retry_reply is not None and len(calls) == 1:
                    return retry_reply
                return 0, '{"runId":"send-run","delivery":"queued"}'
            self.assertEqual(tool, "t3_thread_launch")
            fixture.active.add("builder")
            return 0, '{"thread":{"threadId":"builder"}}'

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
            receipts = json.loads((fixture.path / "dispatch-receipts.json").read_text())
            self.assertEqual(receipts[JOB], "builder")
            self.assertEqual(fixture.rows("job_ended"), [])
            terminal = True
            fixture.active.clear()
            emit = q.journal.emit
            with patch.object(q.journal, "emit", side_effect=lambda event, *a, **kw:
                              None if event == "job_ended" else emit(event, *a, **kw)):
                q.drain()
            self.assertEqual(fixture.rows("job_ended"), [])
            if config == '{"RUNNER_PORT": true}':
                expected = {"coordq:1:1"} if retry_reply is not None else {JOB, FOLLOW_UP}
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
        self.assertEqual(verbs, ["send", "start"])
        self.assertCountEqual(rows, [(JOB, "finished"), (FOLLOW_UP, "finished")])
        print("Identical launch and send payloads. 2 expected job_ended rows, 2 recorded, 0 lost, 0 duplicates.")

    def test_missing_or_bad_flag_uses_legacy_dispatch(self):
        for config in ("{}", '{"RUNNER_PORT": "true"}', "{"):
            with self.subTest(config=config):
                calls, verbs, rows = self.exercise(config)
                self.assertEqual(len(calls), 2)
                self.assertEqual((verbs, rows), ([], []))

    def test_retry_keeps_send_identity_when_flag_turns_off(self):
        for reply in ((1, "fixture timed out"), (0, '{"delivery":"queued"}')):
            with self.subTest(reply=reply):
                calls, verbs, rows = self.exercise('{"RUNNER_PORT": true}', retry_reply=reply)
                self.assertEqual(calls[0], calls[1])
                self.assertEqual(json.loads(calls[0][1])["clientRequestId"], "coordq:1:1")
                self.assertEqual(verbs, ["send"])
                self.assertEqual(rows, [("coordq:1:1", "finished")])
