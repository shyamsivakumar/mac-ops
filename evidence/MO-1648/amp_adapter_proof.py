import json
import os
import unittest
from unittest.mock import patch

from tests import test_runner_ticket

REPO = "example/repo"
HEAD = "a" * 40
JOBS = [f"ticket:{REPO}#{number}:a1" for number in (7, 8)]


class AmpAdapterProof(unittest.TestCase):
    def setUp(self):
        self.fixture = test_runner_ticket.RunnerTicketProof()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.q = self.fixture.q
        self.bridge = self.q.orb_bridge
        self.project = {"id": "p1", "title": "example", "workspaceRoot": str(self.fixture.path)}
        self.states = {}
        self.calls = []
        self.enter(patch.dict(os.environ, ORB_DISPATCH="1", ORB_READ_TTL="0", T3_STATE_DB=str(self.fixture.path / "absent.sqlite")))
        selection = {"instanceId": "router", "model": "task/standard"}
        self.enter(patch.object(self.q, "with_model", side_effect=lambda args, **_: ({**args, "modelSelection": selection}, None)))
        self.enter(patch.object(self.q, "T3MCP", str(self.fixture.path / "no-t3")))
        self.enter(patch.object(self.q, "orb_project", return_value=self.project))
        self.enter(patch.object(self.bridge, "eligible", return_value=True))
        self.enter(patch.object(self.bridge, "amp_model", return_value=("fixture/model", None)))
        self.enter(patch.object(self.bridge.orb, "_run", side_effect=self.amp))

    def enter(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def amp(self, args, cwd=None, timeout=None):
        self.calls.append(args)
        if args[0] == "--executor":
            thread = f"T-fixture-{len(self.states) + 1}"
            self.states[thread] = {"messages": []}
            return f"https://ampcode.com/threads/{thread}"
        if args[:2] == ["threads", "export"]:
            state = self.states[args[2]]
            return state if isinstance(state, str) else json.dumps(state)
        if args[:2] == ["threads", "archive"]:
            if self.states[args[2]] == "archive failed":
                raise self.bridge.orb.OrbError("archive failed")
            return ""
        self.fail(f"unexpected command: {args[:2]}")

    def queue(self, jobs):
        items = []
        for number, request in enumerate(jobs, 1):
            args = {"projectId": "p1", "title": request, "message": "fixture", "clientRequestId": request,
                    "workspaceStrategy": {"type": "worktree", "baseRef": HEAD, "branch": f"fixture-{number}"},
                    "modelSelection": {"instanceId": "router", "model": "task/standard"}}
            items.append({"id": number, "tool": "t3_thread_launch", "args": args, "title": request, "priority": 1})
        self.q.save({"next": len(items) + 1, "items": items})
        self.q.drain()
        self.assertEqual(self.q.load()["items"], [])
        receipts = json.loads((self.fixture.path / "dispatch-receipts.json").read_text())
        return [receipts[job] for job in jobs]

    def test_default_on_keeps_ids_private_and_journals_across_rollback(self):
        self.fixture.config.write_text("{}")
        first, second = self.queue(JOBS)
        self.assertTrue(all(job.startswith("runner:") for job in (first, second)))
        self.assertNotIn("T-fixture", (self.fixture.path / "dispatch-receipts.json").read_text())
        self.assertEqual(self.fixture.rows("job_ended"), [])
        self.assertEqual(self.bridge.read_builder_model(first), "fixture/model")
        projected = self.bridge.thread_rows({}, self.project["id"])
        self.assertCountEqual([row["clientRequestId"] for row in projected], JOBS)

        self.fixture.config.write_text('{"RUNNER_PORT":false}')
        code, reply = self.q.t3_call("t3_thread_launch", {
            "projectId": self.project["id"], "title": JOBS[0], "clientRequestId": JOBS[0],
            "message": "fixture", "modelSelection": {"instanceId": "router", "model": "task/standard"},
        })
        self.assertEqual((code, json.loads(reply)["thread"]["threadId"]), (0, first))
        self.assertEqual(len(self.states), 2)
        self.states["T-fixture-1"] = {"messages": [{"role": "assistant", "content": [{"type": "text", "text": "final"}]}]}
        self.states["T-fixture-2"] = "not JSON"
        self.assertEqual(self.q.thread_status(first), "completed")
        self.assertEqual(self.q.thread_status(second), "preparing")
        code, _ = self.q.t3_call("t3_thread_interrupt", {"threadId": second, "stop": True})
        self.assertEqual(code, 0)
        self.assertEqual(self.q.thread_status(second), "archived")
        self.assertEqual(self.bridge.AmpRunner.stop(second), {"status": "no_active_run"})
        self.assertEqual(sum(args[:2] == ["threads", "archive"] for args in self.calls), 1)

        emit = self.q.journal.emit
        with patch.object(self.q.journal, "emit", side_effect=lambda event, *a, **kw:
                          None if event == "job_ended" else emit(event, *a, **kw)):
            self.q.drain()
        self.assertEqual(self.fixture.rows("job_ended"), [])
        self.assertEqual(set(self.q.load()["launchAttempts"]), set(JOBS))
        self.q.drain()
        self.q.drain()
        rows = [(row["data"]["job_id"], row["head"], row["data"]["outcome"])
                for row in self.fixture.rows("job_ended")]
        self.assertCountEqual(rows, [(JOBS[0], HEAD, "finished"), (JOBS[1], HEAD, "stopped")])
        self.assertEqual(self.q.load()["launchAttempts"], {})
        print("Default on: 2 expected job_ended rows, 2 recorded after journal failure and rollback, 0 lost, 0 duplicates.")

    def test_flag_off_uses_legacy_receipt_and_does_not_enroll_completion(self):
        self.fixture.config.write_text('{"RUNNER_PORT":false}')
        thread, = self.queue(JOBS[:1])
        self.assertEqual(thread, "T-fixture-1")
        self.assertEqual(self.calls[0], ["--executor", "orb", "--model", "fixture/model", "-x", "fixture"])
        self.states[thread] = {"messages": [{"role": "assistant", "content": [{"type": "text", "text": "done"}]}]}
        self.assertEqual(self.q.thread_status(thread), "completed")
        self.q.drain()
        self.assertEqual(self.fixture.rows("job_ended"), [])
        print("Flag off: original launch arguments and native receipt, no port completion.")

    def test_unknown_stop_and_failed_archive_never_report_success(self):
        self.fixture.config.write_text('{"RUNNER_PORT":true}')
        job, = self.queue(JOBS[:1])
        self.states["T-fixture-1"] = "archive failed"
        for target, run in [(job, "wrong-run"), (self.bridge.AmpRunner.handle("unknown"), None), (job, None)]:
            code, _ = self.q.t3_call("t3_thread_interrupt", {"threadId": target, "runId": run, "stop": True})
            self.assertEqual(code, 1)
        self.assertEqual([args[2] for args in self.calls if args[:2] == ["threads", "archive"]], ["T-fixture-1"])
        self.assertEqual(self.bridge.registry()[1][job]["state"], "running")
        self.assertEqual(self.fixture.rows("job_ended"), [])
        print("Bad input and provider archive failure leave the job running.")

    def test_gate_verdict_is_checked_against_the_requested_head(self):
        self.fixture.config.write_text('{"RUNNER_PORT":true}')
        args = {"projectId": self.project["id"], "title": f"gate:{REPO}#1:{HEAD}",
                "clientRequestId": f"gate:{REPO}#1:{HEAD}", "message": "review"}
        job = self.bridge.call("t3_thread_launch", args, self.project)["thread"]["threadId"]
        for head, expected in [("b" * 40, "preparing"), (HEAD, "completed")]:
            report = f"CHECK: PASS {head}\nVERDICT: PASS"
            self.states["T-fixture-1"] = {"messages": [{"role": "assistant",
                "content": [{"type": "text", "text": report}]}]}
            self.assertEqual(self.bridge.read_thread(job)["thread"]["status"], expected)
        self.assertEqual(self.bridge.read_thread(job, "b" * 40)["thread"]["status"], "preparing")
        print("Gate transcript must name its requested head, including after it is cached.")
