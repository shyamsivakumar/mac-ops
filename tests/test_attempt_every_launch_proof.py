import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tests.test_gatekeep_backstop_reviewer import load_coordq


REPO = "example/repo"
HEAD = "a" * 40
MODEL = {"instanceId": "codex", "model": "example-model"}


class AttemptEveryLaunchProof(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        root = Path(self.scratch.name)
        self.use(patch.dict(os.environ, {
            "COORDQ_DIR": str(root),
            "COORD_JOURNAL_DIR": str(root / "journal"),
            "COORD_INBOX_HOOK": "off",
            "ORB_DISPATCH": "0",
        }))
        self.q = load_coordq()
        self.q.save({"next": 1, "items": []})
        self.use(patch.object(self.q, "kill_switch_on", return_value=False))
        self.use(patch.object(self.q, "cap", return_value=20))
        self.use(patch.object(self.q, "review_max", return_value=20))
        self.use(patch.object(self.q, "rebalance_launch_args", side_effect=lambda args, *_a, **_kw: args))
        self.use(patch.object(self.q, "wants_rules", return_value=False))
        self.use(patch.object(self.q, "reviewer_cooling", return_value=False))
        self.use(patch.object(self.q.journal, "installation_receipt", return_value={}))
        self.active = set()
        self.use(patch.object(self.q, "live", side_effect=lambda: len(self.active)))
        self.read_active = self.q.active_thread_ids
        self.use(patch.object(self.q, "active_thread_ids", side_effect=lambda: self.active.copy()))

    def use(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def step(self, kind, *, request=None):
        task = {"build": "standard", "gate": "review", "review": "review"}.get(kind, "fix")
        request = request or f"{kind}:{REPO}#7:{HEAD}"
        return {"tool": "t3_thread_launch", "args": {
            "clientRequestId": request, "taskType": task, "modelSelection": MODEL,
            "title": f"Run {kind}",
        }}

    def enqueue(self, step, pre=None):
        queue = self.q.load()
        queue["items"].append({"id": queue["next"], **step, "pre": pre or [],
                               "title": step["args"]["title"], "priority": 0})
        queue["next"] += 1
        self.q.save(queue)

    def rows(self, event):
        return [r for r in self.q.journal.recent_rows() if r["event"] == event]

    def release(self):
        with redirect_stdout(io.StringIO()):
            self.q.cmd_status(None)

    def test_gate_completes_after_live_reservation_is_released(self):
        step = self.step("gate")
        request = step["args"]["clientRequestId"]
        thread = "mcp:launch:gate"
        self.enqueue(step)
        self.active.add(thread)
        with patch.object(self.q, "call", return_value=(0, json.dumps({"thread": {"threadId": thread}}))):
            self.q.drain()
        starts = self.rows("attempt_started")
        self.assertEqual(len(starts), 1, "attempt_started must be recorded")
        start = starts[0]
        self.assertEqual([start[k] for k in ("attempt", "kind", "repo", "pr", "head", "model")],
                         [request, "gate", REPO, 7, HEAD, MODEL["model"]])
        self.assertEqual(start["data"]["provider"], MODEL["instanceId"])
        self.assertEqual(self.q.load()["reserved"], {})
        self.assertEqual(self.rows("attempt_ended"), [])

        self.active.clear()
        with patch.object(self.q, "t3_call", return_value=(0, '{"thread":{"status":"completed"}}')):
            self.release()
            self.release()
        ends = self.rows("attempt_ended")
        self.assertEqual([(e["attempt"], e["thread"], e["data"]["outcome"]) for e in ends],
                         [(request, thread, "completed")])
        self.assertGreaterEqual(ends[0]["data"]["seconds"], 0)

    def test_end_append_survives_queue_save_failure(self):
        step = self.step("gate")
        self.enqueue(step)
        thread = "mcp:launch:crash"
        self.active.add(thread)
        with patch.object(self.q, "call", return_value=(0, json.dumps({"threadId": thread}))):
            self.q.drain()
        self.active.clear()
        save = self.q.save

        def interrupt_cleanup(queue):
            if not queue.get("launchAttempts"):
                raise OSError("queue cleanup interrupted")
            save(queue)

        with patch.object(self.q, "t3_call", return_value=(0, '{"thread":{"status":"completed"}}')):
            with patch.object(self.q, "save", side_effect=interrupt_cleanup):
                self.release()
            self.assertEqual(len(self.rows("attempt_ended")), 1, "attempt_ended must be appended before cleanup")
            self.release()
            self.release()
        self.assertEqual(len(self.rows("attempt_ended")), 1)
        self.assertEqual(self.q.load()["launchAttempts"], {})

    def test_ambiguous_launch_recovers_its_request_from_the_census(self):
        for reply in [(0, "{}"), (1, "t3 call t3_thread_launch timed out after 60s")]:
            with self.subTest(reply=reply):
                thread = f"mcp:launch:{reply[0]}"
                step = self.step("gate", request=f"gate:{REPO}#{10 + reply[0]}:{HEAD}")
                request = step["args"]["clientRequestId"]
                self.enqueue(step)
                with patch.object(self.q, "call", return_value=reply), \
                        patch.object(self.q, "failed_gate_reviewer", return_value=None):
                    self.q.drain()
                self.assertFalse(any(e["attempt"] == request for e in self.rows("attempt_ended")))
                row = {"threadId": thread, "clientRequestId": request}
                census = {"threads": [row]}
                with patch.object(self.q, "active_thread_ids", side_effect=self.read_active), \
                        patch.object(self.q, "call", side_effect=lambda *_a, census=census: (0, json.dumps(census))), \
                        patch.object(self.q, "t3_call", return_value=(0, '{"thread":{"status":"completed"}}')):
                    self.release()
                    self.assertFalse(any(e["attempt"] == request for e in self.rows("attempt_ended")))
                    census["threads"] = []
                    self.release()
                self.assertEqual([e["data"]["outcome"] for e in self.rows("attempt_ended") if e["attempt"] == request],
                                 ["completed"])

    def test_transport_retry_keeps_one_durable_attempt(self):
        thread = "mcp:launch:retried"
        step = self.step("build", request=f"ticket:{REPO}#6:a2")
        self.enqueue(step)
        with patch.object(self.q, "call", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.q.drain()
        request = step["args"]["clientRequestId"]
        self.assertIn(request, self.q.load()["launchAttempts"])
        self.active.add(thread)
        with patch.object(self.q, "call", side_effect=[(1, "launch refused"), (0, json.dumps({"threadId": thread}))]) as launch:
            self.q.drain()
        self.assertEqual([args[1]["clientRequestId"] for args, _ in launch.call_args_list], [request, request])
        self.assertEqual([r["attempt"] for r in self.rows("attempt_started")], [request])
        self.active.clear()
        with patch.object(self.q, "t3_call", return_value=(0, '{"thread":{"status":"completed"}}')):
            self.release()
        self.assertEqual([r["data"]["outcome"] for r in self.rows("attempt_ended")], ["completed"])

    def test_older_terminal_read_cannot_override_newer_active_read(self):
        thread = "mcp:launch:ordered"
        self.enqueue(self.step("gate"))
        self.active.add(thread)
        with patch.object(self.q, "call", return_value=(0, json.dumps({"threadId": thread}))):
            self.q.drain()
        older = self.q.load()["launchAttempts"]
        self.release()
        queue = self.q.load()
        self.q.reconcile_reservations(queue, set(), {thread: "completed"}, attempt_snapshot=older)
        self.assertEqual(self.rows("attempt_ended"), [])

    def test_retained_status_reads_share_a_deadline(self):
        queue = {"launchAttempts": {key: {"thread": key} for key in ("one", "two", "three")}}
        with patch.object(self.q.time, "monotonic", side_effect=[10, 10.5, 13.5]), \
                patch.object(self.q, "thread_status", return_value=None) as read:
            self.assertEqual(self.q.launch_statuses(queue, set()), {"one": None})
        read.assert_called_once_with("one", 2.5)

    def test_unreadable_status_is_retried_after_reservation_expiry(self):
        step = self.step("gate")
        self.enqueue(step)
        thread = "mcp:launch:late"
        with patch.object(self.q, "call", side_effect=[
            (0, json.dumps({"threadId": thread})), (1, "unavailable"),
        ]):
            self.q.drain()
        queue = self.q.load()
        queue["reserved"]["1"] -= self.q.RESERVATION_TIMEOUT + 1
        self.q.save(queue)
        for reply in [(0, '{"thread":{"status":"waiting"}}'), (0, 'bad JSON'), (1, "unavailable")]:
            with patch.object(self.q, "t3_call", return_value=reply) as read:
                self.release()
            self.assertEqual(read.call_args.args, ("t3_thread_read", {"threadId": thread, "limit": 1}))
            self.assertGreater(read.call_args.kwargs["timeout"], 0)
            self.assertLessEqual(read.call_args.kwargs["timeout"], 3)
            self.assertEqual(self.rows("attempt_ended"), [])
        self.assertEqual(self.q.load()["reserved"], {})
        with patch.object(self.q, "t3_call", return_value=(0, '{"thread":{"status":"archived"}}')):
            self.release()
        self.assertEqual([r["data"]["outcome"] for r in self.rows("attempt_ended")], ["archived"])

    def test_partial_failure_ends_only_the_failed_launch(self):
        pre, gate = self.step("check"), self.step("gate")
        thread = "mcp:launch:pre"
        self.enqueue(gate, pre=[pre])
        self.active.add(thread)
        with patch.object(self.q, "call", side_effect=[(0, json.dumps({"threadId": thread})), (1, "launch refused")]), \
                patch.object(self.q, "failed_gate_reviewer", return_value=None):
            self.q.drain()
        self.assertEqual([r["kind"] for r in self.rows("attempt_started")], ["check", "gate"])
        self.assertEqual([(r["attempt"], r["data"]["outcome"]) for r in self.rows("attempt_ended")],
                         [(gate["args"]["clientRequestId"], "failed")])
        self.active.clear()
        with patch.object(self.q, "t3_call", return_value=(0, '{"thread":{"status":"interrupted"}}')):
            self.q.drain()
        self.assertEqual([(r["attempt"], r["data"]["outcome"]) for r in self.rows("attempt_ended")],
                         [(gate["args"]["clientRequestId"], "failed"),
                          (pre["args"]["clientRequestId"], "interrupted")])

    def test_archived_thread_frees_its_reservation(self):
        self.enqueue(self.step("gate"))
        thread = "mcp:archived:gate"
        with patch.object(self.q, "call", side_effect=[
            (0, json.dumps({"threadId": thread})),
            (0, '{"thread":{"status":"completed","archived":true}}'),
        ]):
            self.q.drain()
        self.assertEqual(self.q.load()["reserved"], {})
        self.assertEqual([r["data"]["outcome"] for r in self.rows("attempt_ended")], ["archived"])

    def test_amp_and_t3_launch_kinds(self):
        requests = {
            "build": f"ticket:{REPO}#6:a2",
            "fix": f"prereview-fix:{REPO}#7:{HEAD}",
            "review": f"prereview:{REPO}#7:{HEAD}",
        }
        root = self.scratch.name
        for kind, request in requests.items():
            step = self.step(kind, request=request)
            step["args"].update(projectId="mac-ops" if kind == "fix" else "orb-fixture",
                                workspaceStrategy={"type": "worktree", "baseRef": HEAD},
                                message=kind)
            self.enqueue(step)
        thread_ids = {"build": "T-build", "fix": "mcp:launch:fix", "review": "T-review"}
        self.active.update(thread_ids.values())

        def amp_launch(message, model, _root):
            return {"threadId": thread_ids[message], "model": model}

        def local_run(command, **kwargs):
            self.assertEqual(command[2], "t3_thread_launch")
            self.assertEqual(json.loads(kwargs["input"])["clientRequestId"], requests["fix"])
            return subprocess.CompletedProcess(command, 0, json.dumps({"threadId": thread_ids["fix"]}), "")

        def project(project_id):
            return {"id": project_id, "workspaceRoot": root}

        bridge = self.q.orb_bridge
        with patch.dict(os.environ, {"ORB_DISPATCH": "1", "ORB_REPOS": ""}), \
                patch.object(self.q, "with_model", side_effect=lambda args, **_kw: (args, None)), \
                patch.object(self.q, "harness_only_refusal", return_value=None), \
                patch.object(self.q, "orb_project", side_effect=project), \
                patch.object(bridge, "amp_model", return_value=(MODEL["model"], None)), \
                patch.object(bridge, "remember"), \
                patch.object(bridge, "eligible", side_effect=lambda project, *a, **k: bridge.place(project, 10 ** 6, 0.0) == "amp"), \
                patch.object(bridge.orb, "launch", side_effect=amp_launch) as remote, \
                patch.object(bridge, "call", wraps=bridge.call) as adapter, \
                patch.object(self.q.subprocess, "run", side_effect=local_run) as local:
            self.q.drain()
        self.assertEqual(remote.call_count, 2)
        self.assertEqual(local.call_count, 1)
        self.assertEqual({args[1]["clientRequestId"] for args, _ in adapter.call_args_list}, set(requests.values()))
        rows = {r["kind"]: r for r in self.rows("attempt_started")}
        self.assertEqual({k: v["attempt"] for k, v in rows.items()}, requests)
        self.assertEqual((rows["build"]["repo"], rows["build"]["ticket"], rows["build"]["head"]), (REPO, 6, HEAD))
        for kind in ("fix", "review"):
            self.assertEqual((rows[kind]["repo"], rows[kind]["pr"], rows[kind]["head"]), (REPO, 7, HEAD))

        self.active.clear()
        with patch.object(bridge, "read_thread", return_value={"thread": {"status": "failed"}}) as orb_read, \
                patch.object(self.q, "t3_call", return_value=(0, '{"thread":{"status":"completed"}}')) as transport:
            self.release()
        self.assertEqual(orb_read.call_count, 2)
        self.assertEqual(transport.call_count, 1)
        self.assertEqual({r["attempt"]: r["data"]["outcome"] for r in self.rows("attempt_ended")},
                         {requests["build"]: "failed", requests["fix"]: "completed", requests["review"]: "failed"})
