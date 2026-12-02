import io
import json
import os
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
        with patch.object(self.q, "call", return_value=(0, '{"thread":{"status":"completed"}}')):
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

        with patch.object(self.q, "call", return_value=(0, '{"thread":{"status":"completed"}}')):
            with patch.object(self.q, "save", side_effect=interrupt_cleanup):
                self.release()
            self.assertEqual(len(self.rows("attempt_ended")), 1, "attempt_ended must be appended before cleanup")
            self.release()
            self.release()
        self.assertEqual(len(self.rows("attempt_ended")), 1)
        self.assertEqual(self.q.load()["launchAttempts"], {})

    def test_malformed_launch_reply_ends_as_failure(self):
        self.enqueue(self.step("gate"))
        with patch.object(self.q, "call", return_value=(0, "{}")), \
                patch.object(self.q, "failed_gate_reviewer", return_value=None):
            self.q.drain()
        self.assertEqual(len(self.rows("attempt_started")), 1)
        self.assertEqual([(r["thread"], r["data"]["outcome"]) for r in self.rows("attempt_ended")],
                         [(None, "failed")])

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
            with patch.object(self.q, "call", return_value=reply) as read:
                self.release()
            read.assert_called_once_with("t3_thread_read", {"threadId": thread, "limit": 1})
            self.assertEqual(self.rows("attempt_ended"), [])
        self.assertEqual(self.q.load()["reserved"], {})
        with patch.object(self.q, "call", return_value=(0, '{"thread":{"status":"archived"}}')):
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
        with patch.object(self.q, "call", return_value=(0, '{"thread":{"status":"interrupted"}}')):
            self.q.drain()
        self.assertEqual([(r["attempt"], r["data"]["outcome"]) for r in self.rows("attempt_ended")],
                         [(gate["args"]["clientRequestId"], "failed"),
                          (pre["args"]["clientRequestId"], "interrupted")])

    def test_amp_and_t3_launch_kinds(self):
        requests = {
            "build": f"ticket:{REPO}#6:a2",
            "fix": f"fix:{REPO}#7:{HEAD}",
            "review": f"prereview:{REPO}#7:{HEAD}",
        }
        for kind, request in requests.items():
            self.enqueue(self.step(kind, request=request))
        thread_ids = {"build": "T-build", "fix": "mcp:launch:fix", "review": "T-review"}
        self.active.update(thread_ids.values())

        def launch(_tool, args, _rules):
            kind = next(k for k, request in requests.items() if request == args["clientRequestId"])
            return 0, json.dumps({"thread": {"threadId": thread_ids[kind]}})

        with patch.object(self.q, "call", side_effect=launch):
            self.q.drain()
        rows = {r["kind"]: r for r in self.rows("attempt_started")}
        self.assertEqual({k: v["attempt"] for k, v in rows.items()}, requests)
        self.assertEqual((rows["build"]["repo"], rows["build"]["ticket"]), (REPO, 6))
        self.assertEqual((rows["review"]["repo"], rows["review"]["pr"], rows["review"]["head"]), (REPO, 7, HEAD))

        self.active.clear()
        with patch.dict(os.environ, {"ORB_DISPATCH": "1"}), \
                patch.object(self.q.orb_bridge, "read_thread", side_effect=lambda thread, *_a, **_kw:
                             {"thread": {"threadId": thread, "status": "failed"}}) as orb_read, \
                patch.object(self.q, "t3_call", wraps=self.q.t3_call) as transport, \
                patch.object(self.q.subprocess, "run", return_value=type("Reply", (), {
                    "returncode": 0, "stdout": '{"thread":{"status":"completed"}}', "stderr": "",
                })()):
            self.release()
        self.assertEqual(orb_read.call_count, 2)
        self.assertEqual(transport.call_count, 3)
        self.assertEqual({r["attempt"]: r["data"]["outcome"] for r in self.rows("attempt_ended")},
                         {requests["build"]: "failed", requests["fix"]: "completed", requests["review"]: "failed"})
