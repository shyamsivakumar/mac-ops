import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "coordinator/bin"))

import models  # noqa: E402

SEED = ROOT / "coordinator/models.json"


def _catalog_with_caps():
    data = json.loads(SEED.read_text())
    for entry in data["build"]:
        entry["maxConcurrent"] = 3 if entry["id"] == "router" else 2
    return data


class DynamicRoutingTest(unittest.TestCase):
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

    def test_validate_max_concurrent_accepts_positive_int_and_rejects_bad_values(self):
        valid = _catalog_with_caps()
        self.assertEqual(models.validate(valid), valid)
        for bad in (0, -1, True, False, 1.5, "2", None):
            broken = _catalog_with_caps()
            broken["build"][0]["maxConcurrent"] = bad
            with self.assertRaises(models.ModelsError):
                models.validate(broken)

    def test_first_available_spreads_load_by_utilization_and_honors_preferred(self):
        # Empty/omitted active_counts keeps default rank order.
        self.assertEqual(models.first_available("build", task_type="standard")["id"], "router")
        self.assertEqual(models.first_available("build", task_type="standard", active_counts={})["id"], "router")

        # Wave 1: 1 active on router (1/3) spills across idle cursor, terra, sonnet, carbon (0/2 each).
        counts = {"router:standard": 1}
        self.assertEqual(models.first_available("build", task_type="standard", active_counts=counts)["id"], "cursor")
        counts["cursor:default"] = 1
        self.assertEqual(models.first_available("build", task_type="standard", active_counts=counts)["id"], "terra")
        counts["codex:gpt-6.1-terra"] = 1
        self.assertEqual(models.first_available("build", task_type="standard", active_counts=counts)["id"], "sonnet")
        counts["claudeAgent:claude-sonnet-5-5"] = 1
        self.assertEqual(models.first_available("build", task_type="standard", active_counts=counts)["id"], "carbon")
        counts["antigravity:gemini-4-carbon"] = 1
        # Wave 2: router is at 1/3 (0.33) vs 1/2 (0.5) on all other subscriptions -> router wins next.
        self.assertEqual(models.first_available("build", task_type="standard", active_counts=counts)["id"], "router")

        # Explicit preferred pin is always honored when unblocked, even if busy.
        counts["cursor:default"] = 5
        self.assertEqual(
            models.first_available("build", preferred="cursor", task_type="standard", active_counts=counts)["id"],
            "cursor",
        )
        # When preferred is blocked, falls back to least-utilized unblocked entry.
        self.assertEqual(
            models.first_available(
                "build",
                preferred="cursor",
                blocked={"cursor:default"},
                task_type="standard",
                active_counts={"router:standard": 2, "codex:gpt-6.1-terra": 0},
            )["id"],
            "terra",
        )

    def test_first_available_counts_direct_pi_and_all_router_routes_against_router(self):
        counts = {
            "router:rca": 1,
            "pi:morph-dsv41flash": 1,
            "cursor:default": 1,
            "codex:gpt-6.1-terra": 1,
            "claudeAgent:claude-sonnet-5-5": 1,
            "antigravity:gemini-4-carbon": 1,
        }
        # router load = 2/3 (0.67) > cursor 1/2 (0.5) -> cursor wins.
        self.assertEqual(models.first_available("build", task_type="standard", active_counts=counts)["id"], "cursor")
        # Even when all entries are at/above cap, least-utilized unblocked entry wins instead of stalling.
        overloaded = {
            "router:standard": 4,
            "cursor:default": 2,
            "codex:gpt-6.1-terra": 3,
            "claudeAgent:claude-sonnet-5-5": 3,
            "antigravity:gemini-4-carbon": 3,
        }
        self.assertEqual(models.first_available("build", task_type="standard", active_counts=overloaded)["id"], "cursor")

    def test_selection_of_preserves_morph_prefix_for_router_chain_identities(self):
        self.assertEqual(
            models.selection_of("pi:morph-dsv41flash"),
            {"instanceId": "pi", "model": "morph/morph-dsv41flash"},
        )
        self.assertEqual(
            models.selection_of("pi:morph-dsv41flash-1017"),
            {"instanceId": "pi", "model": "morph/morph-dsv41flash-1017"},
        )
        self.assertEqual(
            models.selection_of("router:standard"),
            {"instanceId": "router", "model": "task/standard"},
        )
        self.assertEqual(
            models.selection_of("cursor:default"),
            {"instanceId": "cursor", "model": "default"},
        )

    def test_cool_provider_backoff_coalescing_due_probes_and_extend(self):
        sel = {"instanceId": "pi", "model": "morph/morph-dsv41flash"}
        delay1 = models.cool_provider(sel, now=1000, reason="service_overloaded")
        self.assertEqual(delay1, 180)
        with patch.object(models.time, "time", return_value=1000):
            self.assertIn("pi:morph-dsv41flash", models.blocked_identities())
        self.assertEqual(models.due_cooldown_probes(now=1179), [])
        self.assertEqual(models.due_cooldown_probes(now=1180), ["pi:morph-dsv41flash"])

        # Burst failures before probe_after coalesce instead of jumping strikes.
        delay_burst = models.cool_provider(sel, now=1010, reason="service_overloaded")
        self.assertEqual(delay_burst, 170)
        stored = models.read_blocked_file(str(self.blocked_file))["blocked"]["pi:morph-dsv41flash"]
        self.assertEqual(stored["strikes"], 1)
        self.assertEqual(stored["probe_after"], 1180)

        # Failed probes escalate 180 -> 360 -> 720 -> 900 (capped).
        self.assertEqual(models.extend_cooldown(sel, now=1180), 360)
        self.assertEqual(models.due_cooldown_probes(now=1539), [])
        self.assertEqual(models.due_cooldown_probes(now=1540), ["pi:morph-dsv41flash"])
        self.assertEqual(models.extend_cooldown(sel, now=1540), 720)
        self.assertEqual(models.extend_cooldown(sel, now=2260), 900)
        self.assertEqual(models.extend_cooldown(sel, now=3160), 900)

        # Unblock removes the cooldown cleanly.
        models.unblock(sel)
        self.assertEqual(models.due_cooldown_probes(now=5000), [])

    def test_cool_provider_preserves_manual_quota_and_legacy_cooldown_semantics(self):
        # Manual block is never weakened or probed.
        self.blocked_file.write_text(json.dumps({"blocked": {"antigravity:gemini-4-neon": {"by": "manual"}}}))
        self.assertIsNone(models.cool_provider({"instanceId": "antigravity", "model": "gemini-4-neon"}, now=1000))
        self.assertEqual(models.due_cooldown_probes(now=5000), [])

        # Quota block (cooldown absent) is never downgraded to an auto-expiring cooldown.
        cursor = {"instanceId": "cursor", "model": "default"}
        models.block_provider(cursor, expires_at=2000, now=1000, cooldown=False)
        self.assertIsNone(models.cool_provider(cursor, now=1100))
        stored = models.read_blocked_file(str(self.blocked_file))["blocked"]["cursor:default"]
        self.assertNotIn("cooldown", stored)
        # MO-1447: once the quota block expires at 2000, a new failure at 3000 starts a fresh cooldown.
        self.assertEqual(models.cool_provider(cursor, now=3000), 180)

        # Legacy block_provider(..., cooldown=True) has no probe_after, so due_cooldown_probes leaves it alone.
        terra = {"instanceId": "codex", "model": "gpt-6.1-terra"}
        models.block_provider(terra, expires_at=1120, now=1000, cooldown=True)
        self.assertEqual(models.due_cooldown_probes(now=1100), [])

    def test_cool_provider_refuses_corrupt_file(self):
        self.blocked_file.write_text("{corrupt")
        log = StringIO()
        with redirect_stderr(log), self.assertRaises(models.ModelsError):
            models.cool_provider({"instanceId": "cursor", "model": "default"}, now=1000)
        self.assertEqual(self.blocked_file.read_text(), "{corrupt")


if __name__ == "__main__":
    unittest.main()
