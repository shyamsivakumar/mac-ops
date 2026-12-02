import importlib.machinery
import importlib.util
import json
import os
import tempfile
import unittest
from email.utils import formatdate
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
LOADER = importlib.machinery.SourceFileLoader("coordq_route_proof", str(ROOT / "coordinator/bin/coordq"))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
coordq = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(coordq)

NOW = 1796192280
RESET = NOW + 63718
DAILY_LIMIT = "429 Ultra daily usage limit. Server requested 63718s retry delay (max: 60s)."


class LaunchRefusalProof(unittest.TestCase):
    def setUp(self):
        scratch = self.enter(tempfile.TemporaryDirectory())
        self.enter(patch.dict(os.environ, {
            "COORDQ_DIR": scratch,
            "COORD_JOURNAL_DIR": scratch,
            "COORDINATOR_MODELS": str(ROOT / "coordinator/models.json"),
            "ORB_DISPATCH": "0",
        }))
        self.enter(patch.object(coordq, "DIR", scratch))
        self.enter(patch.object(coordq, "live", return_value=0))
        self.enter(patch.object(coordq, "active_thread_ids", return_value=set()))
        self.enter(patch.object(coordq, "review_threads", return_value=set()))
        self.enter(patch.object(coordq, "launch_statuses", return_value={}))
        self.enter(patch.object(coordq, "dispatch_stopped", return_value=False))
        self.enter(patch.object(coordq, "kill_switch_on", return_value=False))
        self.enter(patch.object(coordq, "read_rules", return_value="fixture rules"))
        self.events = self.enter(patch.object(coordq.journal, "emit", return_value=True))
        (Path(scratch) / "config.json").write_text('{"cap": 20}')
        self.models = [entry["id"] for entry in coordq.model_list.in_order("build", task_type="standard")]

    def enter(self, context):
        result = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        return result

    def enqueue(self, pre=(), tool="t3_thread_launch", args=None):
        queue = coordq.load()
        queue["items"].append({
            "id": 1, "priority": 1, "attempts": 0, "tool": tool, "pre": list(pre),
            "title": "build", "args": args or {"taskType": "standard", "title": "build", "message": "fixture"},
        })
        coordq.save(queue)

    def drain(self, now, answer):
        with patch.object(coordq.time, "time", return_value=now), patch.object(coordq, "call", side_effect=answer) as call:
            coordq.drain()
        return call.call_args_list

    def route_ids(self, calls):
        return [coordq.model_list.find(call.args[1]["modelSelection"], ("build",))["id"] for call in calls]

    def test_limit_refusals_beyond_attempt_budget_reach_another_provider(self):
        self.enqueue()
        responses = iter([(1, DAILY_LIMIT)] * (len(self.models) - 1) + [(0, '{"threadId":"started"}')])
        calls = self.drain(NOW, lambda *args: next(responses))
        self.assertGreater(len(calls) - 1, coordq.MAX_ATTEMPTS)
        self.assertEqual(self.route_ids(calls), self.models)
        queue = coordq.load()
        self.assertEqual(queue["items"], [])
        self.assertFalse(queue.get("failed"))
        reset_events = [event.kwargs["reset_at"] for event in self.events.call_args_list
                        if event.args[0] == "provider_exhausted"]
        self.assertEqual(set(reset_events), {RESET})

    def test_all_routes_refused_wait_for_reset_and_resume_with_original_item(self):
        self.enqueue()
        self.assertEqual(self.route_ids(self.drain(NOW, lambda *args: (1, DAILY_LIMIT))), self.models)
        queue = coordq.load()
        self.assertEqual([(item["id"], item["attempts"]) for item in queue["items"]], [(1, 0)])
        self.assertFalse(queue.get("failed"))
        accept = lambda *args: (0, '{"threadId":"started"}')
        self.assertEqual(self.drain(RESET - 1, accept), [])
        self.assertEqual(self.route_ids(self.drain(RESET, accept)), self.models[:1])
        self.assertEqual(coordq.load()["items"], [])

    def test_failed_prelaunch_reroutes_only_that_step(self):
        self.enqueue(
            pre=[
                {"tool": "t3_thread_send", "args": {"threadId": "prepare"}},
                {"tool": "t3_thread_launch", "args": {"taskType": "standard", "title": "build"}},
            ],
            tool="t3_thread_send", args={"threadId": "finish"},
        )
        responses = iter([(0, "{}"), (1, DAILY_LIMIT), (0, '{"threadId":"started"}'), (0, "{}")])
        calls = self.drain(NOW, lambda *args: next(responses))
        self.assertEqual([call.args[0] for call in calls],
                         ["t3_thread_send", "t3_thread_launch", "t3_thread_launch", "t3_thread_send"])
        self.assertEqual(self.route_ids(calls[1:3]), self.models[:2])
        self.assertEqual([calls[0].args[1]["threadId"], calls[-1].args[1]["threadId"]], ["prepare", "finish"])

    def test_non_provider_error_still_uses_normal_attempt_accounting(self):
        self.enqueue()
        calls = self.drain(NOW, lambda *args: (1, "invalid projectId"))
        self.assertEqual(len(calls), coordq.MAX_ATTEMPTS)
        self.assertEqual([item["id"] for item in coordq.load()["failed"]], [1])

    def test_limit_headers_accept_dates_and_ignore_invalid_values(self):
        with_header = {"error": {"code": 429, "headers": {"X-RateLimit-Reset": str(RESET)}}}
        self.assertEqual(coordq.route.rate_limit_response(json.dumps(with_header), NOW), (True, RESET))
        date = formatdate(RESET, usegmt=True)
        for headers in ({"Retry-After": date}, {"Retry-After": str(RESET - NOW)}):
            self.assertEqual(coordq.route.rate_limit_response({"status": 429, "headers": headers}, NOW),
                             (True, RESET))
        invalid = {"code": 429, "headers": {"x-ratelimit-reset": "nan", "retry-after": "1e100"}}
        self.assertEqual(coordq.route.rate_limit_response(invalid, NOW), (True, None))
        self.assertEqual(coordq.route.rate_limit_response({"code": 400, "headers": {"retry-after": "60"}}, NOW),
                         (False, None))

    def test_structured_429_with_bad_reset_still_reroutes(self):
        self.enqueue()
        failure = json.dumps({"status": 429, "headers": {"Retry-After": "1e100"}})
        answers = iter([(1, failure), (0, '{"threadId":"started"}')])
        self.assertEqual(self.route_ids(self.drain(NOW, lambda *args: next(answers))), self.models[:2])
        self.assertEqual(coordq.load()["items"], [])
        self.assertFalse(coordq.load().get("failed"))
