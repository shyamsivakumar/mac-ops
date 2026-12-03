from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tests import test_runner_ticket

import orb_bridge as bridge
import route


class RoutePlacementTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.config = root / "tickets.json"
        self.env = patch.dict(os.environ, COORDQ_TICKETS_CONFIG=str(self.config), COORDQ_DIR=str(root))
        self.addCleanup(self.env.stop)
        self.env.start()
        self.logged = Mock(side_effect=lambda where, reason: where)
        replace = patch.object(bridge, "_log_placement", self.logged)
        self.addCleanup(replace.stop)
        replace.start()
        self.project = {"id": "p1", "title": "repo", "workspaceRoot": str(root)}

    def test_disabled_or_unreadable_flag_keeps_legacy_placement(self):
        for value in ('{}', '{"RUNNER_PORT": "true"}', '{',
                      '{"RUNNER_PORT": false, "placement": {"localRepos": ["repo"]}}'):
            self.config.write_text(value)
            with self.subTest(value=value):
                self.assertTrue(bridge.eligible(self.project, live_local=4, load=0.0))
                self.assertEqual(bridge.place(self.project, 0, 0.0), "local")
                self.assertEqual(bridge.place(self.project, None, 100.0), "local")

    def test_switched_config_and_existing_launch_fence_agree(self):
        self.config.write_text('{"RUNNER_PORT": true, "placement": {"localRepos": ["owner/repo"]}}')
        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, ORB_DISPATCH="1"))
            stack.enter_context(patch.object(bridge, "_read_live_local", return_value=4))
            stack.enter_context(patch.object(bridge, "_read_load", return_value=0.0))
            launch = stack.enter_context(patch.object(bridge.orb, "launch"))
            for project in (self.project, dict(self.project, title="iOS work", workspaceRoot="/fixture/OpenScan")):
                with self.subTest(project=project):
                    self.assertFalse(bridge.eligible(project))
                    self.assertIsNone(bridge.call("t3_thread_launch", {"message": "fixture"}, project))
        launch.assert_not_called()
        self.logged.assert_called_with("local", "local repository")

    def test_bad_policy_or_load_keeps_work_local(self):
        for config, live, load, reason in (
            ({"localRepos": "repo"}, 4, 100.0, "placement config unread"),
            ({}, 4, float("nan"), "load unread"),
            ({}, None, 100.0, "live unread"),
        ):
            self.config.write_text(json.dumps({"RUNNER_PORT": True, "placement": config}))
            with self.subTest(reason=reason):
                self.assertEqual(bridge.place(self.project, live, load), "local")
                self.logged.assert_called_with("local", reason)

    def test_gate_manifest_canary_and_learned_signals(self):
        manifests = {
            "t3": {"workspace": "local", "enforces": ["no_merge"]},
            "amp": {"workspace": "remote", "provider": "overflow", "enforces": ["no_merge"]},
            "cli": {"workspace": "local", "enforces": ["read_only", "no_merge"]},
        }
        load = dict(live_local=4, slots=4, load=1.0, cpus=4, now=10)
        job = {"enforces": ["read_only", "no_merge"]}
        self.assertEqual(route.place(job, manifests, **load, rows=[])[0], "cli")
        self.assertIsNone(route.place(job, {k: manifests[k] for k in ("t3", "amp")}, **load, rows=[])[0])
        self.assertEqual(route.place({}, manifests, **load, rows=[])[0], "amp")
        reset = {"kind": "reset", "at": 11, "provider": "overflow"}
        self.assertEqual(route.place({}, manifests, **load, rows=[reset]), ("t3", "learned provider pressure"))
        self.assertEqual(route.place({}, manifests, **{**load, "now": 12}, rows=[reset])[0], "amp")
        observed = {"event": "route_observed", "data": {"provider": "overflow", "demand": 2, "success": True}}
        self.assertEqual(route.place({}, manifests, **load, rows=[observed], active_counts={"overflow:work": 2})[0], "t3")

    def test_switched_bridge_reads_learned_provider_resets(self):
        self.config.write_text('{"RUNNER_PORT": true, "placement": {"providers": {"amp": "overflow"}}}')
        reset = {"kind": "reset", "at": 11, "provider": "overflow"}
        with patch.object(route, "signals", return_value=[reset]) as signals, patch.object(route.time, "time", return_value=10):
            self.assertEqual(bridge.place(self.project, 4, 0.0), "local")
        signals.assert_called_once()
        self.logged.assert_called_with("local", "learned provider pressure")
        with patch.object(route, "signals", side_effect=OSError("fixture unavailable")):
            self.assertEqual(bridge.place(self.project, 4, 0.0), "amp")


class PlacementQueueProof(unittest.TestCase):
    def test_two_jobs_finish_with_no_loss_after_a_partial_write(self):
        fixture = test_runner_ticket.RunnerTicketProof()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        q = fixture.q
        jobs = {}
        for number, handle in ((7, "local-builder"), (8, "T-overflow-builder")):
            request, command, payload = fixture.build(number)
            payload["modelSelection"]["model"] = "openai/gpt-6.2-sol"
            command[3] = json.dumps(payload)
            reply = fixture.cli(command)
            self.assertEqual(reply.returncode, 0, reply.stderr)
            jobs[request] = handle
        project = {"id": "fixture-project", "repositoryIdentity": {"displayName": "example/repo"},
                   "workspaceRoot": str(fixture.path)}
        dispatch = q.t3_call
        finished = False

        def transport(tool, args, **options):
            if tool == "t3_thread_launch":
                options["project"] = project
                reply = dispatch(tool, args, **options)
                self.assertEqual(reply[0], 0, reply[1])
                fixture.active.add(json.loads(reply[1])["thread"]["threadId"])
                return reply
            self.assertEqual(tool, "t3_thread_read")
            return 0, json.dumps({"thread": {"status": "completed" if finished else "running"}})

        def transcript(thread, **_):
            self.assertEqual(thread, "T-overflow-builder")
            return {"state": "done" if finished else "running", "text": "fixture"}

        local = Mock(return_value=subprocess.CompletedProcess([], 0, '{"thread":{"threadId":"local-builder"}}', ""))
        fake_subprocess = SimpleNamespace(run=local, TimeoutExpired=subprocess.TimeoutExpired,
                                         SubprocessError=subprocess.SubprocessError)
        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, ORB_DISPATCH="1", ORB_READ_CACHE_TTL="0"))
            stack.enter_context(patch.object(q, "t3_call", side_effect=transport))
            stack.enter_context(patch.object(bridge, "_read_live_local", return_value=0))
            stack.enter_context(patch.object(bridge, "_read_load", side_effect=[0.0, 1000.0]))
            stack.enter_context(patch.object(q, "subprocess", fake_subprocess))
            launch = stack.enter_context(patch.object(bridge.orb, "launch", return_value={"threadId": "T-overflow-builder"}))
            stack.enter_context(patch.object(bridge.orb, "transcript", side_effect=transcript))
            q.drain()
            self.assertEqual(fixture.active, set(jobs.values()))
            self.assertEqual(fixture.rows("job_ended"), [])
            local.assert_called_once()
            self.assertEqual(local.call_args.args[0], [q.T3MCP, "call", "t3_thread_launch", "-"])
            launch.assert_called_once()
            finished = True
            fixture.active.clear()
            emit = q.journal.emit

            def fail_one(event, *args, **fields):
                if event == "job_ended" and fields["attempt"] == next(iter(jobs)):
                    return None
                return emit(event, *args, **fields)

            with patch.object(q.journal, "emit", side_effect=fail_one):
                q.drain()
            self.assertEqual(len(fixture.rows("job_ended")), 1)
            q.drain()
            q.drain()
        rows = [(row["job"], row["data"]["outcome"]) for row in fixture.rows("job_ended")]
        self.assertCountEqual(rows, [(job, "finished") for job in jobs])
        print("Placement queue: 2 jobs, 2 job_ended rows, 0 lost, 0 duplicates.")
