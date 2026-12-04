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
        with patch.object(coordq.time, "time", return_value=NOW + coordq.PROBE_INTERVAL + 1), \
             patch.object(coordq, "t3_call") as probe:
            coordq.probe_one_block()
            probe.assert_not_called()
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
        failure = json.dumps({"status": 400, "error": {
            "code": "invalid_argument", "message": "Field rate_limit must be an integer",
        }})
        calls = self.drain(NOW, lambda *args: (1, failure))
        self.assertEqual(coordq.model_list.blocked_identities(), set())
        self.assertEqual(len(calls), coordq.MAX_ATTEMPTS)
        self.assertEqual([item["id"] for item in coordq.load()["failed"]], [1])

    def test_limit_headers_accept_dates_and_ignore_invalid_values(self):
        with_header = {"error": {"code": 429, "headers": {"X-RateLimit-Reset": str(RESET)}}}
        self.assertEqual(coordq.route.refusal_response(json.dumps(with_header), NOW)[1:], (429, RESET))
        date = formatdate(RESET, usegmt=True)
        for headers in ({"Retry-After": date}, {"Retry-After": str(RESET - NOW)}):
            self.assertEqual(coordq.route.refusal_response({"status": 429, "headers": headers}, NOW)[1:],
                             (429, RESET))
        invalid = {"code": 429, "headers": {"x-ratelimit-reset": "nan", "retry-after": "1e100"}}
        self.assertEqual(coordq.route.refusal_response(invalid, NOW)[1:], (429, None))
        self.assertEqual(coordq.route.refusal_response({"code": 400, "headers": {"retry-after": "60"}}, NOW)[1:],
                         (400, None))

    def test_bad_reset_still_reroutes(self):
        self.enqueue()
        failures = [
            json.dumps({"status": 429, "headers": {"Retry-After": "1e100"}}),
            "429 daily usage limit. Server requested 99999999999999999999s retry delay",
        ]
        answers = iter([(1, failure) for failure in failures] + [(0, '{"threadId":"started"}')])
        self.assertEqual(self.route_ids(self.drain(NOW, lambda *args: next(answers))), self.models[:3])
        self.assertEqual(coordq.load()["items"], [])
        self.assertFalse(coordq.load().get("failed"))

    def test_short_resets_do_not_starve_other_items_in_same_drain(self):
        self.enqueue()
        queue = coordq.load()
        queue["items"].append({"id": 2, "priority": 0, "tool": "t3_thread_send",
                               "title": "unrelated send", "args": {"threadId": "other"}})
        coordq.save(queue)
        clock = [NOW]
        failure = json.dumps({"status": 429, "headers": {"Retry-After": "1"}})
        answers = iter([(1, failure)] * len(self.models) + [(0, "{}")])

        def live():
            clock[0] += 2
            return 0

        with patch.object(coordq.time, "time", side_effect=lambda: clock[0]), \
             patch.object(coordq, "live", side_effect=live), \
             patch.object(coordq, "call", side_effect=lambda *args: next(answers)) as call:
            coordq.drain()
        calls = call.call_args_list
        self.assertEqual(self.route_ids(calls[:-1]), self.models)
        self.assertEqual(calls[-1].args[:2], ("t3_thread_send", {"threadId": "other"}))
        self.assertEqual([(item["id"], item["attempts"]) for item in coordq.load()["items"]], [(1, 0)])

    def test_retry_survives_interruption_after_writing_a_provider_block(self):
        cursor = {"instanceId": "cursor", "model": "default"}
        self.enqueue(args={"taskType": "standard", "modelSelection": cursor, "title": "build"})
        block_provider = coordq.model_list.block_provider

        def block_and_interrupt(*args, **kwargs):
            block_provider(*args, **kwargs)
            raise OSError("simulated interruption after provider block")

        with patch.object(coordq.model_list, "block_provider", side_effect=block_and_interrupt):
            with self.assertRaisesRegex(OSError, "simulated interruption"):
                self.drain(NOW, lambda *args: (1, DAILY_LIMIT))
        self.assertTrue(coordq.load()["items"][0]["afterRefusal"])
        calls = self.drain(NOW, lambda *args: (0, '{"threadId":"started"}'))
        self.assertNotEqual(calls[0].args[1]["modelSelection"], cursor)
        self.assertEqual(coordq.load()["items"], [])

    def test_in_progress_probe_does_not_clear_a_new_reported_reset(self):
        cursor = {"instanceId": "cursor", "model": "default"}
        probe_at = NOW + coordq.PROBE_INTERVAL + 1
        coordq.model_list.block_provider(cursor, RESET, now=NOW, reason="usage limit")

        def probe_reply(*args):
            coordq.model_list.block_provider(cursor, RESET + 1, reason="reported reset")
            return "completed", "ok"

        with patch.object(coordq.time, "time", return_value=probe_at), \
             patch.object(coordq, "t3_call", return_value=(0, '{"threadId":"probe"}')), \
             patch.object(coordq, "probe_reply", side_effect=probe_reply):
            coordq.probe_one_block()
            self.assertTrue(coordq.model_list.is_blocked(cursor))
            self.assertEqual(coordq.model_list.block_reason(cursor), "reported reset")

    def test_gate_refusal_routes_to_an_independent_reviewer(self):
        key = "gate:fixture/repo#7:" + "a" * 40
        self.enqueue(args={"taskType": "review", "clientRequestId": key, "title": "Gate: fixture"})
        queue = coordq.load()
        queue["items"][0]["args"]["modelSelection"] = coordq.gate_model(["gpt-6.2-sol"])
        queue["items"][0]["builderModels"] = ["gpt-6.2-sol"]
        coordq.save(queue)
        refusal = json.dumps({"status": 429, "headers": {"Retry-After": "30"}})
        answers = iter([(1, refusal), (0, '{"threadId":"gate-started"}')])
        with patch.object(coordq, "pending_blocks", []):
            calls = self.drain(NOW, lambda *args: next(answers))
            self.assertEqual(len(coordq.pending_blocks), 1)
        reviewers = [call.args[1]["modelSelection"] for call in calls if call.args[0] == "t3_thread_launch"]
        self.assertEqual(len(reviewers), 2)
        self.assertNotEqual(reviewers[0], reviewers[1])
        self.assertTrue(all(coordq.model_list.vendor_of(model) != "openai" for model in reviewers))
        self.assertEqual(coordq.load()["items"], [])

    def test_stale_pr_review_refusal_drops_on_first_attempt(self):
        head = "a" * 40
        model = {"instanceId": "claudeAgent", "model": "claude-opus-5-5"}
        for prefix in ("gate", "prereview", "review", "vote"):
            with self.subTest(prefix=prefix):
                coordq.save({"next": 2, "items": [], "failed": []})
                self.events.reset_mock()
                self.enqueue(args={
                    "taskType": "review",
                    "title": f"{prefix} #1869",
                    "clientRequestId": f"{prefix}:shyamsivakumar/mac-ops#1869:{head}",
                    "modelSelection": model,
                    "message": "review fixture",
                })
                calls = self.drain(NOW, lambda *args: (1, coordq.STALE_PR_REFUSAL))
                self.assertEqual(len(calls), 1)
                queue = coordq.load()
                self.assertEqual(queue["items"], [])
                self.assertEqual(len(queue["failed"]), 1)
                self.assertEqual(queue["failed"][0]["attempts"], 1)
                self.assertEqual(queue["failed"][0]["last_error"], coordq.STALE_PR_REFUSAL)
                self.assertNotIn("gateInfrastructure", queue)
                dropped = [e for e in self.events.call_args_list if e.args[0] == "dropped"]
                self.assertEqual(len(dropped), 1)
                self.assertEqual(dropped[0].kwargs["tries"], 1)

    def test_gate_pr_read_drops_confirmed_stale_and_retries_malformed(self):
        head, base = "a" * 40, "b" * 40
        model = {"instanceId": "claudeAgent", "model": "claude-opus-5-5"}
        settings = {"projectId": "proj", "key": "MO", "reviewBase": "main"}
        valid_pr = {
            "state": "open", "draft": False,
            "head": {"sha": head}, "base": {"sha": base, "ref": "main"},
            "user": {"login": "contributor"}, "reviewerLogin": "reviewer", "builderThreadId": "builder",
        }
        gate_args = {
            **coordq.gate_args(settings, coordq.GATE_TRUST_REPO, 7, 1869, head, False, model),
            "gateTrust": valid_pr,
            "workspaceStrategy": {"type": "worktree", "baseRef": base, "startFromOrigin": True},
        }
        for label, reply in (
            ("closed-lower", {**valid_pr, "state": "closed"}),
            ("closed-upper", {**valid_pr, "state": "CLOSED"}),
            ("merged", {**valid_pr, "state": "MERGED"}),
            ("draft", {**valid_pr, "draft": True}),
        ):
            with self.subTest(stale=label):
                coordq.save({"next": 2, "items": [], "failed": []})
                self.events.reset_mock()
                self.enqueue(args=dict(gate_args))
                with patch.object(coordq.time, "time", return_value=NOW), \
                     patch.object(coordq, "gh_json", return_value=[reply]) as gh_read, \
                     patch.object(coordq, "read_live_login", return_value="reviewer"), \
                     patch.object(coordq, "t3_call", return_value=(0, '{"threadId":"gate-started"}')) as launch:
                    coordq.drain()
                self.assertEqual(gh_read.call_count, 1)
                launch.assert_not_called()
                queue = coordq.load()
                self.assertEqual(queue["items"], [])
                self.assertEqual(len(queue["failed"]), 1)
                self.assertEqual(queue["failed"][0]["attempts"], 1)
                self.assertEqual(queue["failed"][0]["last_error"], coordq.STALE_PR_REFUSAL)
                self.assertNotIn("gateInfrastructure", queue)
        for label, malformed in (
            ("none", None),
            ("missing-state", {}),
            ("non-string-state", {**valid_pr, "state": 123}),
            ("unknown-state", {**valid_pr, "state": "unknown"}),
            ("missing-draft", {k: v for k, v in valid_pr.items() if k != "draft"}),
            ("string-draft", {**valid_pr, "draft": "false"}),
            ("int-draft", {**valid_pr, "draft": 1}),
        ):
            with self.subTest(malformed_recovers=label):
                coordq.save({"next": 2, "items": [], "failed": []})
                self.events.reset_mock()
                self.enqueue(args=dict(gate_args))
                with patch.object(coordq.time, "time", return_value=NOW), \
                     patch.object(coordq, "pending_blocks", []), \
                     patch.object(coordq, "gh_json", side_effect=[[malformed], [valid_pr]]) as gh_read, \
                     patch.object(coordq, "read_live_login", return_value="reviewer"), \
                     patch.object(coordq, "t3_call", return_value=(0, '{"threadId":"gate-started"}')) as launch:
                    coordq.drain()
                    self.assertEqual(coordq.pending_blocks, [])
                self.assertEqual(gh_read.call_count, 2)
                self.assertEqual(launch.call_count, 1)
                self.assertEqual(launch.call_args.args[1]["modelSelection"], model)
                queue = coordq.load()
                self.assertEqual(queue["items"], [])
                self.assertEqual(queue["failed"], [])
                self.assertNotIn("gateInfrastructure", queue)
        coordq.save({"next": 2, "items": [], "failed": []})
        self.events.reset_mock()
        self.enqueue(args=dict(gate_args))
        with patch.object(coordq.time, "time", return_value=NOW), \
             patch.object(coordq, "gh_json", return_value=[{k: v for k, v in valid_pr.items() if k != "draft"}]) as gh_read, \
             patch.object(coordq, "read_live_login", return_value="reviewer"), \
             patch.object(coordq, "t3_call", return_value=(0, '{"threadId":"gate-started"}')) as launch:
            coordq.drain()
        self.assertEqual(gh_read.call_count, coordq.MAX_ATTEMPTS)
        launch.assert_not_called()
        queue = coordq.load()
        self.assertEqual(queue["failed"][0]["attempts"], coordq.MAX_ATTEMPTS)
        self.assertEqual(queue["failed"][0]["last_error"], coordq.UNREADABLE_PR_REFUSAL)

    def test_gate_dependency_and_missing_field_refusals_keep_healthy_reviewer(self):
        import subprocess
        head, base = "a" * 40, "b" * 40
        model = {"instanceId": "claudeAgent", "model": "claude-opus-5-5"}
        settings = {"projectId": "proj", "key": "MO", "reviewBase": "main"}
        valid_pr = {
            "state": "open", "draft": False,
            "head": {"sha": head}, "base": {"sha": base, "ref": "main"},
            "user": {"login": "contributor"}, "reviewerLogin": "reviewer", "builderThreadId": "builder",
        }
        gate_args = {
            **coordq.gate_args(settings, coordq.GATE_TRUST_REPO, 7, 1869, head, False, model),
            "gateTrust": valid_pr,
            "workspaceStrategy": {"type": "worktree", "baseRef": base, "startFromOrigin": True},
        }
        cases = (
            ("empty-reply", [[], [valid_pr]]),
            ("multi-record", [[valid_pr, valid_pr], [valid_pr]]),
            ("gh-read-error", [coordq.GhReadError("repos/x/pulls/1869", "gh failed"), [valid_pr]]),
            ("api-budget-exhausted", [coordq.gh_gateway.ApiBudgetExhausted("budget"), [valid_pr]]),
            ("missing-head", [[{**valid_pr, "head": {}}], [valid_pr]]),
            ("missing-base", [[{**valid_pr, "base": {}}], [valid_pr]]),
            ("missing-author", [[{**valid_pr, "user": {}}], [valid_pr]]),
        )
        for label, side_effect in cases:
            with self.subTest(dependency=label):
                coordq.save({"next": 2, "items": [], "failed": []})
                self.enqueue(args=dict(gate_args))
                with patch.object(coordq.time, "time", return_value=NOW), \
                     patch.object(coordq, "pending_blocks", []), \
                     patch.object(coordq, "gh_json", side_effect=side_effect) as gh_read, \
                     patch.object(coordq, "read_live_login", return_value="reviewer"), \
                     patch.object(coordq, "t3_call", return_value=(0, '{"threadId":"gate-started"}')) as launch:
                    coordq.drain()
                    self.assertEqual(coordq.pending_blocks, [])
                self.assertEqual(gh_read.call_count, 2)
                self.assertEqual(launch.call_count, 1)
                self.assertEqual(launch.call_args.args[1]["modelSelection"], model)
                queue = coordq.load()
                self.assertEqual(queue["items"], [])
                self.assertEqual(queue["failed"], [])
                self.assertNotIn("gateInfrastructure", queue)
        with patch.object(coordq, "gh_json", return_value=[{**valid_pr, "head": {}}]), \
             patch.object(coordq, "read_live_login", return_value="reviewer"):
            code, out = coordq.call("t3_thread_launch", dict(gate_args))
        self.assertEqual((code, out), (1, "refused: PR head SHA is unreadable"))
        with patch.object(coordq, "gh_json", return_value=[{**valid_pr, "head": {"sha": "c" * 40}}]), \
             patch.object(coordq, "read_live_login", return_value="reviewer"):
            code, out = coordq.call("t3_thread_launch", dict(gate_args))
        self.assertEqual((code, out), (1, "refused: review PR head changed while queued"))
        for label, stale_reply in (
            ("closed", {"state": "closed"}),
            ("merged", {"state": "MERGED"}),
            ("draft", {**valid_pr, "draft": True}),
        ):
            with self.subTest(stale_before_login=label):
                coordq.save({"next": 2, "items": [], "failed": []})
                self.enqueue(args=dict(gate_args))
                with patch.object(coordq.time, "time", return_value=NOW), \
                     patch.object(coordq, "gh_json", return_value=[stale_reply]), \
                     patch.object(coordq, "read_live_login", side_effect=subprocess.TimeoutExpired(["gh"], 15)) as login, \
                     patch.object(coordq, "t3_call", return_value=(0, '{"threadId":"gate-started"}')) as launch:
                    coordq.drain()
                login.assert_not_called()
                launch.assert_not_called()
                queue = coordq.load()
                self.assertEqual(queue["items"], [])
                self.assertEqual(len(queue["failed"]), 1)
                self.assertEqual(queue["failed"][0]["attempts"], 1)
                self.assertEqual(queue["failed"][0]["last_error"], coordq.STALE_PR_REFUSAL)


class LearnedRouteProof(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, {"COORDINATOR_MODELS": str(ROOT / "coordinator/models.json")})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_task_value_and_provider_pressure_change_the_pick(self):
        route = coordq.route
        entries = [e for e in coordq.model_list.in_order("build", task_type="standard")
                   if e["id"] in ("cursor", "terra")]
        rows = [
            {"event": "route_result", "kind": "standard", "model": "default",
             "data": {"provider": "cursor", "verified": True, "cost_usd": 4, "seconds": 20}},
            {"event": "route_result", "kind": "standard", "model": "gpt-6.1-terra",
             "data": {"provider": "codex", "verified": True, "cost_usd": 1, "seconds": 10}},
            {"event": "route_observed", "data": {"provider": "codex", "demand": 3, "success": True}},
            {"event": "route_observed", "data": {"provider": "codex", "demand": 3, "success": False}},
        ]
        self.assertEqual(route.choose("standard", entries, rows, now=NOW)["id"], "terra")
        self.assertEqual(route.choose("standard", entries, rows, active_counts={"codex:gpt-6.2-sol": 2},
                                      now=NOW)["id"], "cursor")
        rows.append({"event": "route_observed", "data": {"provider": "codex", "demand": 3, "success": True}})
        self.assertEqual(route.choose("standard", entries, rows, active_counts={"codex:gpt-6.2-sol": 2},
                                      now=NOW)["id"], "terra")

    def test_reviewer_recovers_after_reset_and_excludes_builder_vendor(self):
        catalog = coordq.model_list.load()
        candidates = [e for e in catalog["review"] if e["id"] in ("neon", "opus-sub", "sol")]
        route = coordq.route
        rows = [
            {"event": "route_result", "kind": "review", "model": name,
             "data": {"verified": True, "cost_usd": cost, "seconds": latency}}
            for name, cost, latency in (("gemini-4-neon", 2, 30), ("gpt-6.2-sol", 1, 10), ("claude-opus-5-5", 4, 100))
        ]
        rows.append({"kind": "reset", "provider": "codex:gpt-6.2-sol", "at": RESET})
        for order in (candidates, list(reversed(candidates))):
            self.assertEqual(route.reviewer("anthropic", rows, candidates=order, now=RESET - 1)["model"],
                             "gemini-4-neon")
            self.assertEqual(route.reviewer("anthropic", rows, candidates=order, now=RESET)["model"],
                             "gpt-6.2-sol")
            self.assertEqual(route.reviewer("openai", rows, candidates=order, now=RESET)["model"],
                             "gemini-4-neon")
        with patch.object(coordq.model_list, "load", return_value={**catalog, "review": candidates}), \
             patch.object(coordq.model_list, "blocked_identities", return_value=set()), \
             patch.object(route, "signals", return_value=rows), \
             patch.object(route.time, "time", return_value=RESET - 1):
            self.assertEqual(coordq.gate_model(["claude-opus-5-5"])["model"], "gemini-4-neon")

    def test_unreadable_signal_falls_back_to_task_chain(self):
        route = coordq.route
        entries = coordq.model_list.in_order("build", task_type="standard")
        with patch.object(route.quota, "read_rows", side_effect=OSError), \
             patch.object(route.journal, "recent_rows", return_value=iter(())):
            self.assertEqual(route.choose("standard", entries, route.signals()), entries[0])
