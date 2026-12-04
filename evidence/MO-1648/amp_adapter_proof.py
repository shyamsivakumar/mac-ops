import json
import os
import subprocess
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from threading import Event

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
        self.project = {"id": "p1", "repositoryIdentity": {"displayName": REPO}, "workspaceRoot": str(self.fixture.path)}
        self.config(RUNNER_PORT=True)
        self.cli_run = self.bridge.orb._run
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

    def config(self, **flags):
        self.fixture.config.write_text(json.dumps({"repos": {REPO: {}}, **flags}))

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
        self.config()
        first, second = self.queue(JOBS)
        self.assertTrue(all(job.startswith("runner:") for job in (first, second)))
        self.assertNotIn("T-fixture", (self.fixture.path / "dispatch-receipts.json").read_text())
        self.assertEqual(self.fixture.rows("job_ended"), [])
        self.assertEqual(self.bridge.read_builder_model(first), "fixture/model")
        projected = self.bridge.thread_rows({}, self.project["id"])
        self.assertCountEqual([row["clientRequestId"] for row in projected], JOBS)

        self.config(RUNNER_PORT=False)
        with patch.object(self.bridge, "eligible", return_value=False) as placement:
            code, reply = self.q.t3_call("t3_thread_launch", {
                "projectId": self.project["id"], "title": JOBS[0], "clientRequestId": JOBS[0],
                "message": "fixture", "modelSelection": {"instanceId": "router", "model": "task/standard"},
            })
        placement.assert_not_called()
        self.assertEqual((code, json.loads(reply)["thread"]["threadId"]), (0, first))
        self.assertEqual(len(self.states), 2)
        self.states["T-fixture-1"] = {"messages": [{"role": "assistant", "content": [{"type": "text", "text": "final"}]}]}
        self.states["T-fixture-2"] = "not JSON"
        self.assertEqual(self.q.thread_status(first), "completed")
        self.assertEqual(self.q.thread_status(second), "preparing")
        self.states["T-fixture-2"] = {"messages": []}
        runner = self.bridge.orb.LiveRunner(self.q.t3_call, None)
        code, _ = runner.stop(second, None)
        self.assertEqual(code, 0)
        self.assertEqual(self.q.thread_status(second), "archived")
        self.assertEqual(self.bridge.stop_runner_job(second), {"status": "no_active_run"})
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
        self.config(RUNNER_PORT=False)
        thread, = self.queue(JOBS[:1])
        self.assertEqual(thread, "T-fixture-1")
        self.assertEqual(self.calls[0], ["--executor", "orb", "--model", "fixture/model", "-x", "fixture"])
        self.states[thread] = {"messages": [{"role": "assistant", "content": [{"type": "text", "text": "done"}]}]}
        self.assertEqual(self.q.thread_status(thread), "completed")
        self.q.drain()
        self.assertEqual(self.fixture.rows("job_ended"), [])
        print("Flag off: original launch arguments and native receipt, no port completion.")

    def test_unknown_stop_and_failed_archive_never_report_success(self):
        job, = self.queue(JOBS[:1])
        self.states["T-fixture-1"] = "archive failed"
        for target, run in [(job, "wrong-run"), (("runner:" + "0" * 64), None), (job, None)]:
            code, _ = self.q.t3_call("t3_thread_interrupt", {"threadId": target, "runId": run, "stop": True})
            self.assertEqual(code, 1)
        self.assertEqual([args[2] for args in self.calls if args[:2] == ["threads", "archive"]], ["T-fixture-1"])
        self.assertEqual(self.bridge.registry()[1][job]["state"], "running")
        self.assertEqual(self.fixture.rows("job_ended"), [])
        print("Bad input and provider archive failure leave the job running.")

    def test_gate_verdict_is_checked_against_the_requested_head(self):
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

    def test_request_is_reserved_before_provider_launch(self):
        request = {"projectId": self.project["id"], "clientRequestId": JOBS[0], "message": "fixture"}
        started, release = Event(), Event()

        def paused(args, cwd=None, timeout=None):
            if not started.is_set():
                started.set()
                self.assertTrue(release.wait(2))
            return self.amp(args, cwd, timeout)

        with patch.object(self.bridge.orb, "_run", side_effect=paused), ThreadPoolExecutor(1) as pool:
            first = pool.submit(self.bridge.call, "t3_thread_launch", request, self.project)
            try:
                self.assertTrue(started.wait(2))
                duplicate = self.bridge.call("t3_thread_launch", request, self.project)
                self.assertIsInstance(duplicate, tuple)
                self.assertEqual(duplicate[0], 1)
            finally:
                release.set()
            handle = first.result(timeout=2)["thread"]["threadId"]
        self.assertEqual(self.bridge.call("t3_thread_launch", request, self.project)["thread"]["threadId"], handle)
        self.assertEqual(len(self.states), 1)
        print("Two overlapping starts with one request reached the provider once.")

    def test_accepted_launch_recovers_from_failed_registry_write(self):
        request = {"projectId": self.project["id"], "clientRequestId": JOBS[0], "message": "fixture"}
        remember = self.bridge.remember

        def unavailable(*args, **kwargs):
            if kwargs.get("native") and not kwargs.get("receipt"):
                raise OSError("registry unavailable after provider acknowledged")
            return remember(*args, **kwargs)

        with patch.object(self.bridge, "remember", side_effect=unavailable):
            job, = self.queue(JOBS[:1])
        durable = self.bridge.registry(job)[1][job]
        self.assertEqual(durable["nativeThread"], "T-fixture-1")
        self.config(RUNNER_PORT=False)
        result = self.bridge.call("t3_thread_launch", request, self.project)
        self.assertEqual(result["thread"]["threadId"], job)
        self.assertEqual(len(self.states), 1)
        self.states["T-fixture-1"] = {"messages": [{"role": "assistant", "content": [{"type": "text", "text": "done"}]}]}
        self.q.drain()
        self.assertEqual([row["data"]["outcome"] for row in self.fixture.rows("job_ended")], ["finished"])
        print("A separate receipt recovered one accepted launch and its completion after the registry write failed.")

    def test_unreadable_registry_preserves_its_bytes_and_refuses_launch(self):
        request = {"projectId": self.project["id"], "clientRequestId": JOBS[0], "message": "fixture"}
        path, _ = self.bridge.registry()
        for content in ("{", "[]", "[" * 2000):
            for port in (True, False):
                self.config(RUNNER_PORT=port)
                path.write_text(content)
                with self.subTest(content=content, port=port):
                    self.assertEqual(self.bridge.call("t3_thread_launch", request, self.project),
                                     (1, "runner registry unreadable"))
                    self.assertEqual(path.read_text(), content)
        self.assertEqual(self.calls, [])
        print("Malformed and wrong-type registries stayed intact and sent zero launches.")

    def test_finish_during_archive_preserves_the_transcript_and_outcome(self):
        job, = self.queue(JOBS[:1])
        self.assertEqual(self.q.thread_status(job), "running")

        def finished(args, cwd=None, timeout=None):
            if args[:2] == ["threads", "archive"]:
                self.states[args[2]] = {"messages": [{"role": "assistant",
                    "content": [{"type": "text", "text": "finished during archive"}]}]}
            return self.amp(args, cwd, timeout)

        with patch.object(self.bridge.orb, "_run", side_effect=finished):
            code, reply = self.q.t3_call("t3_thread_interrupt", {"threadId": job, "stop": True})
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(reply)["status"], "no_active_run")
        self.states["T-fixture-1"] = "not JSON"
        read = self.bridge.read_thread(job)
        self.assertEqual(read["thread"]["status"], "completed")
        self.assertEqual(read["items"][0]["text"], "finished during archive")
        self.q.drain()
        self.assertEqual([row["data"]["outcome"] for row in self.fixture.rows("job_ended")], ["finished"])
        print("A finish during archive preserved the final transcript and finished outcome.")

    def test_throttled_export_after_archive_can_finish_on_replay(self):
        job, = self.queue(JOBS[:1])
        orb = self.bridge.orb

        def throttled(args, cwd=None, timeout=None):
            if args[:2] == ["threads", "export"]:
                raise orb.ReadThrottled("fixture throttled")
            return self.amp(args, cwd, timeout)

        with patch.object(orb, "_run", side_effect=throttled):
            code, _ = self.q.t3_call("t3_thread_interrupt", {"threadId": job, "stop": True})
            self.assertEqual(code, 1)
        self.assertEqual(self.bridge.registry()[1][job]["state"], "running")
        self.states["T-fixture-1"] = {"messages": [{"role": "assistant", "content": [{"type": "text", "text": "done"}]}]}
        self.q.drain()
        self.assertEqual([row["data"]["outcome"] for row in self.fixture.rows("job_ended")], ["finished"])
        print("A throttled stop probe deferred the outcome and the next read recorded finished.")

    def test_confirmed_rate_limit_releases_reservation_for_retry(self):
        request = {"projectId": self.project["id"], "clientRequestId": JOBS[0], "message": "fixture"}
        orb = self.bridge.orb
        responses = [
            subprocess.CompletedProcess([], 1, "", "HTTP 429 Too Many Requests"),
            subprocess.CompletedProcess([], 0, "https://ampcode.com/threads/T-retry", ""),
        ]
        with patch.dict(os.environ, AMP_BIN="fixture-amp"), patch.object(orb, "_run", self.cli_run), \
                patch.object(orb.subprocess, "run", side_effect=responses) as cli:
            self.assertEqual(self.bridge.call("t3_thread_launch", request, self.project), (1, "rate limit exceeded"))
            self.assertEqual(self.bridge.thread_rows({}, self.project["id"]), [])
            other = {**request, "projectId": "other-project"}
            self.assertEqual(self.bridge.call("t3_thread_launch", other, self.project)[0], 1)
            reply = self.bridge.call("t3_thread_launch", request, self.project)
            self.assertTrue(reply["thread"]["threadId"].startswith("runner:"))
            self.assertEqual(self.bridge.call("t3_thread_launch", request, self.project), reply)
        self.assertEqual(cli.call_count, 2)
        print("Confirmed CLI 429: one refusal, one retry, one accepted launch.")

    def test_missing_launch_acknowledgement_is_not_retried(self):
        request = {"projectId": self.project["id"], "clientRequestId": JOBS[0], "message": "fixture"}
        with patch.object(self.bridge.orb, "_run", return_value="unrecognizable reply") as cli:
            self.assertEqual(self.bridge.call("t3_thread_launch", request, self.project)[0], 1)
            self.assertEqual(self.bridge.thread_rows({}, self.project["id"]), [])
            self.assertEqual(self.bridge.call("t3_thread_launch", request, self.project)[0], 1)
            cli.assert_called_once()
        print("Missing launch acknowledgement: no second provider call.")

    def test_public_runner_whole_job_stop(self):
        job, = self.queue(JOBS[:1])
        runner = self.bridge.orb.live_runner(self.q.t3_call)
        code, _ = runner.stop(job, None)
        self.assertEqual(code, 0)
        self.assertEqual(self.q.thread_status(job), "archived")
        print("LiveRunner.stop archived the registered job without a provider run ID.")
