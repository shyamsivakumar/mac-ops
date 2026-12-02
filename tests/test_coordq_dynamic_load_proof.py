import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "coordinator/bin"))

import models  # noqa: E402

SEED = ROOT / "coordinator/models.json"


def _load_coordq():
    loader = importlib.machinery.SourceFileLoader("coordq_dyn_test", str(ROOT / "coordinator/bin/coordq"))
    spec = importlib.util.spec_from_loader("coordq_dyn_test", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _catalog_with_caps():
    data = json.loads(SEED.read_text())
    for entry in data["build"]:
        entry["maxConcurrent"] = 3 if entry["id"] == "router" else 2
    for entry in data["fix"]:
        entry["maxConcurrent"] = 3 if entry["id"] == "router" else 2
    return data


class CoordqDynamicLoadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.models_file = self.dir / "models.json"
        self.models_file.write_text(json.dumps(_catalog_with_caps()))
        self.blocked_file = self.dir / models.BLOCKED_FILE
        env = patch.dict(
            os.environ,
            {"COORDQ_DIR": str(self.dir), "COORDINATOR_MODELS": str(self.models_file)},
        )
        env.start()
        self.addCleanup(env.stop)
        self.q = _load_coordq()
        self.q.DIR = str(self.dir)
        self.q.LAST_ACTIVE_COUNTS.clear()

    def test_service_overloaded_is_rate_limit_while_bare_429_stays_ignored(self):
        self.assertTrue(self.q.rate_limit_failure({"error": '429: {"message":"Service temporarily overloaded","code":"service_overloaded"}'}))
        self.assertTrue(self.q.rate_limit_failure({"error": "upstream service overloaded, please retry"}))
        self.assertFalse(self.q.rate_limit_failure({"error": "HTTP 429"}))
        self.assertFalse(self.q.rate_limit_failure({"error": "429"}))

    def test_with_model_and_rebalance_spread_load_and_reroute_blocked_or_capped(self):
        # Unpinned standard launch spreads across subscriptions using active_counts.
        resolved, refusal = self.q.with_model({"taskType": "standard"}, active_counts={"router:standard": 1})
        self.assertIsNone(refusal)
        self.assertEqual(resolved["modelSelection"], {"instanceId": "cursor", "model": "default"})

        # MO-1447: explicit selection at cap waits (returns None) instead of substituting; model-less spills to least-loaded.
        self.assertIsNone(self.q.rebalance_launch_args(
            {"taskType": "standard", "modelSelection": {"instanceId": "router", "model": "task/standard"}},
            {"router:standard": 3, "cursor:default": 0},
        ))
        rebalanced = self.q.rebalance_launch_args({"taskType": "standard"}, {"router:standard": 3, "cursor:default": 0})
        self.assertEqual(rebalanced["modelSelection"], {"instanceId": "cursor", "model": "default"})

        # MO-1447: explicit selection blocked in providers-blocked.json is refused (returns None), while model-less picks healthy.
        for ident in models.selection_identities({"instanceId": "router", "model": "task/standard"}, "build"):
            models.cool_provider(models.selection_of(ident), reason="service_overloaded")
        self.assertIsNone(self.q.rebalance_launch_args(
            {"taskType": "standard", "modelSelection": {"instanceId": "router", "model": "task/standard"}},
            {},
        ))
        self.assertEqual(self.q.rebalance_launch_args({"taskType": "standard"}, {})["modelSelection"],
                         {"instanceId": "cursor", "model": "default"})

        # Review launches are never rebalanced by build load logic.
        rev = {"taskType": "review", "modelSelection": {"instanceId": "codex", "model": "gpt-6.2-astra"}}
        self.assertEqual(self.q.rebalance_launch_args(rev, {"codex:gpt-6.2-astra": 9}), rev)

    def test_active_thread_ids_captures_provider_counts_without_extra_rpc(self):
        calls = []

        def fake_call(tool, args, rules=None):
            calls.append((tool, args))
            return 0, json.dumps({
                "threads": [
                    {"threadId": "t1", "providerInstanceId": "router", "model": "task/standard"},
                    {"threadId": "t2", "providerInstanceId": "router", "model": "task/rca"},
                    {"threadId": "t3", "providerInstanceId": "cursor", "model": "default"},
                ]
            })

        with patch.object(self.q, "call", side_effect=fake_call):
            ids = self.q.active_thread_ids()
        self.assertEqual(ids, {"t1", "t2", "t3"})
        self.assertEqual(len(calls), 1)
        self.assertEqual(
            dict(self.q.LAST_ACTIVE_COUNTS),
            {"router:standard": 1, "router:rca": 1, "cursor:default": 1},
        )

    def test_drain_cools_overloaded_build_and_falls_back_to_next_subscription(self):
        queue_file = self.dir / "queue.json"
        queue_file.write_text(json.dumps({
            "nextId": 2,
            "items": [{
                "id": 1,
                "tool": "t3_thread_launch",
                "title": "AT-121 build",
                "priority": 1,
                "attempts": 0,
                "args": {
                    "taskType": "standard",
                    "title": "AT-121 build",
                    "message": "implement feature",
                    "modelSelection": {"instanceId": "router", "model": "task/standard"},
                },
            }],
            "reserved": {},
            "reservedThreads": {},
            "reservedClass": {},
            "failed": [],
        }))
        launched = []

        def fake_call(tool, args, rules=None):
            if tool == "t3_thread_launch":
                sel = args.get("modelSelection")
                launched.append(sel)
                if sel["instanceId"] == "router":
                    return 1, '429: {"message":"Service temporarily overloaded","code":"service_overloaded"}'
                return 0, json.dumps({"thread": {"threadId": "t-cursor-1"}})
            return 0, "{}"

        with patch.object(self.q, "live", return_value=0), \
             patch.object(self.q, "active_thread_ids", return_value=set()), \
             patch.object(self.q, "review_threads", return_value=set()), \
             patch.object(self.q, "cap", return_value=6), \
             patch.object(self.q, "read_rules", return_value="rules"), \
             patch.object(self.q, "call", side_effect=fake_call), \
             patch.object(self.q.journal, "emit"):
            self.q.drain()

        self.assertEqual(
            launched,
            [
                {"instanceId": "router", "model": "task/standard"},
                {"instanceId": "cursor", "model": "default"},
            ],
        )
        blocked = models.read_blocked_file(str(self.blocked_file))["blocked"]
        for ident in models.selection_identities({"instanceId": "router", "model": "task/standard"}, "build"):
            self.assertIn(ident, blocked)
            self.assertTrue(blocked[ident]["cooldown"])

    def test_probe_one_block_unblocks_cooled_morph_on_ok_and_backs_off_on_fail(self):
        morph = {"instanceId": "pi", "model": "morph/morph-dsv41flash"}
        # Due cooldown probe succeeds -> unblocks cleanly using morph/ prefix selection.
        models.cool_provider(morph, now=1000, reason="service_overloaded")
        seen_selections = []

        def ok_t3(tool, args, timeout=None):
            if tool == "t3_thread_launch":
                seen_selections.append(args["modelSelection"])
                return 0, json.dumps({"thread": {"threadId": "probe-ok"}})
            if tool == "t3_thread_read":
                return 0, json.dumps({
                    "thread": {"status": "completed", "latestRunId": "r1"},
                    "recentRuns": [{"runId": "r1", "status": "completed"}],
                    "items": [{"type": "assistant_message", "text": "ok"}],
                })
            return 0, "{}"

        with patch.object(models.time, "time", return_value=1200), \
             patch.object(self.q, "t3_call", side_effect=ok_t3), \
             patch.object(self.q.journal, "emit"):
            self.q.probe_one_block()
        self.assertEqual(seen_selections, [morph])
        self.assertEqual(models.read_blocked_file(str(self.blocked_file))["blocked"], {})

        # Failed cooldown probe extends backoff (strikes 1 -> 2, probe_after +360s).
        models.cool_provider(morph, now=2000, reason="service_overloaded")

        def fail_t3(tool, args, timeout=None):
            if tool == "t3_thread_launch":
                return 1, '429: {"code":"service_overloaded"}'
            return 0, "{}"

        with patch.object(models.time, "time", return_value=2200), \
             patch.object(self.q, "t3_call", side_effect=fail_t3), \
             patch.object(self.q.journal, "emit"):
            self.q.probe_one_block()
        stored = models.read_blocked_file(str(self.blocked_file))["blocked"]["pi:morph-dsv41flash"]
        self.assertEqual(stored["strikes"], 2)
        self.assertEqual(stored["probe_after"], 2200 + 360)

    def test_all_subscriptions_at_cap_defers_launch_instead_of_exceeding_cap(self):
        # Fill every eligible standard build subscription to its exact maxConcurrent cap.
        active = {
            models.identity(entry["selection"]): entry["maxConcurrent"]
            for entry in models.in_order("build", task_type="standard")
        }
        pinned_args = {"taskType": "standard", "modelSelection": {"instanceId": "pi", "model": "task/standard"}}
        unpinned_args = {"taskType": "standard"}
        self.assertIsNone(self.q.rebalance_launch_args(pinned_args, active))
        self.assertIsNone(self.q.rebalance_launch_args(unpinned_args, active))

        # Verify drain() leaves the queued build item deferred without launching over cap.
        (self.dir / "config.json").write_text(json.dumps({"cap": 20}))
        queue = self.q.load()
        queue["items"] = [{
            "id": 1, "priority": 10, "tool": "t3_thread_launch",
            "args": {**pinned_args, "title": "MO-sat", "message": "build"},
            "attempts": 0, "pre": [],
        }]
        self.q.save(queue)
        launched = []

        def fake_active():
            self.q.LAST_ACTIVE_COUNTS.update(active)
            return {f"t-{i}" for i in range(sum(active.values()))}

        with patch.object(self.q, "live", return_value=sum(active.values())), \
             patch.object(self.q, "active_thread_ids", side_effect=fake_active), \
             patch.object(self.q, "review_threads", return_value=set()), \
             patch.object(self.q, "call", side_effect=lambda *a, **k: launched.append(a) or (0, "{}")):
            self.q.drain()
        self.assertEqual(launched, [])
        self.assertEqual(len(self.q.load()["items"]), 1)
        self.assertIn("all eligible subscriptions at maxConcurrent cap", (self.dir / "dispatch.log").read_text())

    def test_all_subscriptions_blocked_defers_launch_instead_of_exhausting_retries(self):
        # Block/cool every eligible standard build subscription.
        for entry in models.in_order("build", task_type="standard"):
            for ident in models.entry_identities(entry):
                models.cool_provider(models.selection_of(ident), reason="service_overloaded")
        pinned_args = {"taskType": "standard", "modelSelection": {"instanceId": "pi", "model": "task/standard"}}
        unpinned_args = {"taskType": "standard"}
        self.assertIsNone(self.q.rebalance_launch_args(pinned_args, {}))
        self.assertIsNone(self.q.rebalance_launch_args(unpinned_args, {}))

        # Verify drain() defers the item with attempts=0 instead of launching back onto a blocked provider.
        (self.dir / "config.json").write_text(json.dumps({"cap": 20}))
        queue = self.q.load()
        queue["items"] = [{
            "id": 2, "priority": 10, "tool": "t3_thread_launch",
            "args": {**pinned_args, "title": "MO-all-blocked", "message": "build"},
            "attempts": 0, "pre": [],
        }]
        self.q.save(queue)
        launched = []
        with patch.object(self.q, "live", return_value=0), \
             patch.object(self.q, "active_thread_ids", return_value=set()), \
             patch.object(self.q, "review_threads", return_value=set()), \
             patch.object(self.q, "call", side_effect=lambda *a, **k: launched.append(a) or (0, "{}")):
            self.q.drain()
        self.assertEqual(launched, [])
        remaining = self.q.load()["items"]
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]["attempts"], 0)


if __name__ == "__main__":
    unittest.main()
