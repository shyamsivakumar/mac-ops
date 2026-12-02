import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN = str(ROOT / "coordinator" / "bin")
if BIN not in sys.path:
    sys.path.insert(0, BIN)

import models  # noqa: E402
import orb_bridge  # noqa: E402
import orb_dispatch  # noqa: E402

SEED = ROOT / "coordinator" / "models.json"
EXPECTED_CHAIN = [
    "morph/morph-dsv41flash",
    "morph/morph-dsv41flash-1017",
    "morph/morph-kimik31",
    "antigravity-acp/gemini-4-neon",
]


class SolGatesNeonChainProofTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = patch.dict(
            os.environ,
            {
                "COORDQ_DIR": self.tmp.name,
                "COORDINATOR_MODELS": str(SEED),
                "ORB_DISPATCH": "1",
            },
            clear=False,
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        os.environ.pop("ORB_GATE_MODEL", None)
        os.environ.pop("ORB_BUILDER_MODEL", None)

    def test_review_list_order_and_no_astra(self):
        review = models.entries("review")
        self.assertEqual(
            [e["id"] for e in review],
            ["sol-api", "sol-sub", "opus-api", "opus-sub", "neon", "carbon"],
        )
        self.assertEqual(
            [(e["id"], e["selection"]["instanceId"], e["selection"]["model"], e["vendor"]) for e in review],
            [
                ("sol-api", "openai-api", "openai/gpt-6.2-sol", "openai"),
                ("sol-sub", "codex", "gpt-6.2-sol", "openai"),
                ("opus-api", "anthropic-api", "anthropic/claude-opus-5-5", "anthropic"),
                ("opus-sub", "claudeAgent", "claude-opus-5-5", "anthropic"),
                ("neon", "antigravity", "gemini-4-neon", "google"),
                ("carbon", "antigravity", "gemini-4-carbon", "google"),
            ],
        )
        for entry in review:
            self.assertNotIn("astra", entry["id"].lower())
            self.assertNotIn("astra", entry["selection"]["model"].lower())

    def test_first_available_review_falls_back_sol_opus_gemini_then_waits(self):
        self.assertEqual(models.first_available("review")["id"], "sol-api")
        self.assertEqual(
            models.first_available("review", blocked={"openai-api:gpt-6.2-sol"})["id"],
            "sol-sub",
        )
        sol_and_opus = {
            "openai-api:gpt-6.2-sol",
            "codex:gpt-6.2-sol",
            "anthropic-api:claude-opus-5-5",
            "claudeAgent:claude-opus-5-5",
        }
        self.assertEqual(models.first_available("review", blocked=sol_and_opus)["id"], "neon")
        self.assertEqual(
            models.first_available("review", blocked=sol_and_opus | {"antigravity:gemini-4-neon"})["id"],
            "carbon",
        )
        all_blocked = sol_and_opus | {"antigravity:gemini-4-neon", "antigravity:gemini-4-carbon"}
        self.assertIsNone(models.first_available("review", blocked=all_blocked))

    def test_vendor_distinct_reviewers_and_multi_vendor_builds(self):
        # Google-built PR never gets a Gemini reviewer, even when Sol and Opus are blocked.
        for google_builder in ("gemini-4-neon", "gemini-4-carbon", "antigravity-acp/gemini-4-neon"):
            eligible = models.reviewers([google_builder], blocked=set())
            self.assertEqual([e["id"] for e in eligible], ["sol-api", "sol-sub", "opus-api", "opus-sub"])
            self.assertNotIn("google", {e["vendor"] for e in eligible})
            sol_and_opus = {
                "openai-api:gpt-6.2-sol",
                "codex:gpt-6.2-sol",
                "anthropic-api:claude-opus-5-5",
                "claudeAgent:claude-opus-5-5",
            }
            self.assertEqual(models.reviewers([google_builder], blocked=sol_and_opus), [])

        # OpenAI-built PR skips Sol, uses Opus first, then Gemini when Opus is blocked.
        self.assertEqual(
            [e["id"] for e in models.reviewers(["gpt-6.2-sol"], blocked=set())],
            ["opus-api", "opus-sub", "neon", "carbon"],
        )
        opus_blocked = {"anthropic-api:claude-opus-5-5", "claudeAgent:claude-opus-5-5"}
        self.assertEqual(
            [e["id"] for e in models.reviewers(["gpt-6.2-sol"], blocked=opus_blocked)],
            ["neon", "carbon"],
        )

        # Multi-value builder input excludes every participating builder vendor.
        self.assertEqual(
            [e["id"] for e in models.reviewers(["gpt-6.2-sol", "gemini-4-neon"], blocked=set())],
            ["opus-api", "opus-sub"],
        )
        self.assertEqual(
            models.reviewers(["gpt-6.2-sol", "claude-opus-5-5", "gemini-4-neon"], blocked=set()),
            [],
        )

    def test_orb_dispatch_and_bridge_gate_default_is_sol(self):
        self.assertEqual(orb_dispatch.GATE_MODEL, "openai/gpt-6.2-sol")
        self.assertEqual(orb_dispatch.model_for("gate"), "openai/gpt-6.2-sol")
        self.assertEqual(orb_dispatch.model_for("review"), "openai/gpt-6.2-sol")
        self.assertEqual(
            orb_bridge.amp_model({"instanceId": "router", "model": "task/standard"}, gate=True),
            ("openai/gpt-6.2-sol", None),
        )
        project = {"id": "p1", "title": "repo", "workspaceRoot": str(Path.home())}
        with patch.object(orb_bridge.orb, "launch", return_value={"threadId": "T-gate"}) as picked:
            orb_bridge.call(
                "t3_thread_launch",
                {
                    "title": "gate:SRW#1",
                    "message": "review",
                    "projectId": "p1",
                    "modelSelection": {"instanceId": "router", "model": "task/standard"},
                },
                project,
            )
        self.assertEqual(picked.call_args.args[1], "openai/gpt-6.2-sol")

    def test_morph_router_chains_include_antigravity_neon_locally_and_on_amp(self):
        for list_name in ("build", "fix"):
            router = models.router_entry(list_name)
            self.assertIsNotNone(router)
            for chain_name, chain in router["chains"].items():
                self.assertEqual(chain, EXPECTED_CHAIN, f"{list_name}:{chain_name}")

        for task_type in ("quick", "chore", "standard", "ui", "research", "rca", "risky", "design", "hard"):
            self.assertEqual(models.pi_routes(task_type), EXPECTED_CHAIN, task_type)

        # Cooling the 3 Morph models falls through to Antigravity Neon on Amp as google-vertex/gemini-4-neon.
        for ident in ("pi:morph-dsv41flash", "pi:morph-dsv41flash-1017", "pi:morph-kimik31"):
            models.cool_provider(models.selection_of(ident), reason="service_overloaded")
        for list_name in ("build", "fix"):
            resolved, err = orb_bridge.amp_model(
                {"instanceId": "router", "model": "task/standard"},
                explicit=True,
                list_name=list_name,
            )
            self.assertIsNone(err, list_name)
            self.assertEqual(resolved, "google-vertex/gemini-4-neon", list_name)
            self.assertTrue(
                orb_bridge.supports_selection(
                    {"instanceId": "router", "model": "task/standard"},
                    list_name=list_name,
                )
            )

        # Mid-wait state change: cooling Neon too exhausts the chain cleanly.
        models.cool_provider(models.selection_of("pi:gemini-4-neon"), reason="service_overloaded")
        resolved, err = orb_bridge.amp_model(
            {"instanceId": "router", "model": "task/standard"},
            explicit=True,
        )
        self.assertIsNone(resolved)
        self.assertIn("blocked", err)
        self.assertFalse(orb_bridge.supports_selection({"instanceId": "router", "model": "task/standard"}))

    def test_amp_gemini_selections_and_bad_inputs(self):
        for sel, kwargs, expected in (
            ({"instanceId": "antigravity", "model": "gemini-4-neon"}, {}, "google-vertex/gemini-4-neon"),
            ({"instanceId": "antigravity", "model": "gemini-4-carbon"}, {"gate": True}, "google-vertex/gemini-4-carbon"),
            ({"instanceId": "antigravity", "model": "gemini-4-carbon"}, {"list_name": "review"}, "google-vertex/gemini-4-carbon"),
            ({"model": "antigravity-acp/gemini-4-neon"}, {}, "google-vertex/gemini-4-neon"),
            ({"model": "antigravity/gemini-4-neon"}, {}, "google-vertex/gemini-4-neon"),
            ({"model": "google-vertex/gemini-4-neon"}, {}, "google-vertex/gemini-4-neon"),
        ):
            model, err = orb_bridge.amp_model(sel, explicit=True, **kwargs)
            self.assertIsNone(err, (sel, kwargs))
            self.assertEqual(model, expected, (sel, kwargs))

        # Carbon stays review-only on Amp; unknown/misspelled Vertex names are rejected.
        for bad in (
            {"model": ""},
            {"model": "default"},
            {"model": "gpt-6.1-terra"},
            {"instanceId": "antigravity", "model": "gemini-4-carbon"},
            {"model": "antigravity-acp/not-gemini"},
            {"model": "google-vertex/"},
            {"model": "google-vertex/typo"},
        ):
            model, err = orb_bridge.amp_model(bad, explicit=True)
            self.assertIsNone(model, bad)
            self.assertIsNotNone(err, bad)

    def test_coordq_gate_model_enforces_builder_vendor_exclusion(self):
        loader = importlib.machinery.SourceFileLoader("coordq_sol_gate_proof", str(ROOT / "coordinator/bin/coordq"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        q = importlib.util.module_from_spec(spec)
        loader.exec_module(q)

        sol_api = {"instanceId": "openai-api", "model": "openai/gpt-6.2-sol"}
        opus_api = {"instanceId": "anthropic-api", "model": "anthropic/claude-opus-5-5"}
        neon = {"instanceId": "antigravity", "model": "gemini-4-neon"}
        sol_blocked = {"openai-api:gpt-6.2-sol", "codex:gpt-6.2-sol"}
        opus_blocked = {"anthropic-api:claude-opus-5-5", "claudeAgent:claude-opus-5-5"}
        gemini_blocked = {"antigravity:gemini-4-neon", "antigravity:gemini-4-carbon"}

        # Sol-built PR never gets Sol: skips OpenAI -> Opus -> Gemini -> waits (None).
        sol_builder = [{"providerInstanceId": "codex", "model": "gpt-6.2-sol"}]
        self.assertEqual(q.gate_model(sol_builder), opus_api)
        self.assertEqual(q.gate_model(sol_builder, blocked=opus_blocked), neon)
        self.assertIsNone(q.gate_model(sol_builder, blocked=opus_blocked | gemini_blocked))

        # Opus-built PR gets Sol; when Sol is blocked it skips Opus and picks Gemini, then waits.
        opus_builder = [{"providerInstanceId": "claudeAgent", "model": "claude-opus-5-5"}]
        self.assertEqual(q.gate_model(opus_builder), sol_api)
        self.assertEqual(q.gate_model(opus_builder, blocked=sol_blocked), neon)
        self.assertIsNone(q.gate_model(opus_builder, blocked=sol_blocked | gemini_blocked))

        # Google-built PR gets Sol -> Opus -> waits (never Gemini).
        google_builder = [{"providerInstanceId": "antigravity", "model": "gemini-4-neon"}]
        self.assertEqual(q.gate_model(google_builder), sol_api)
        self.assertEqual(q.gate_model(google_builder, blocked=sol_blocked), opus_api)
        self.assertIsNone(q.gate_model(google_builder, blocked=sol_blocked | opus_blocked))

        # Cached-table fallback (unreadable models.json) preserves builder-vendor exclusion.
        with patch.object(q.model_list, "load", side_effect=OSError("unreadable")):
            self.assertEqual(q.gate_model(sol_builder), opus_api)
            self.assertEqual(q.gate_model(sol_builder, blocked=opus_blocked), neon)
            self.assertIsNone(q.gate_model(sol_builder, blocked=opus_blocked | gemini_blocked))
            self.assertEqual(q.gate_model(opus_builder, blocked=sol_blocked), neon)
            self.assertIsNone(q.gate_model(google_builder, blocked=sol_blocked | opus_blocked))

    def test_partial_failure_malformed_blocked_store_fails_closed(self):
        (Path(self.tmp.name) / models.BLOCKED_FILE).write_text(json.dumps({"blocked": []}))
        with self.assertRaises(models.ModelsError):
            models.first_available("review")
        with self.assertRaises(models.ModelsError):
            orb_bridge.amp_model({"instanceId": "router", "model": "task/standard"}, explicit=True)


if __name__ == "__main__":
    unittest.main()
