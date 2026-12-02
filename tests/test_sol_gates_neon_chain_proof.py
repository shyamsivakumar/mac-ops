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
sys.path.insert(0, str(ROOT / "coordinator/bin"))
import models
import orb_bridge
import orb_dispatch

SEED = ROOT / "coordinator/models.json"
CHAIN = ["morph/morph-dsv41flash", "morph/morph-dsv41flash-1017", "morph/morph-kimik31", "antigravity-acp/gemini-4-neon"]
SOL_OPUS = {"openai-api:gpt-6.2-sol", "codex:gpt-6.2-sol", "anthropic-api:claude-opus-5-5", "claudeAgent:claude-opus-5-5"}


class SolGatesNeonChainProofTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, {"COORDQ_DIR": self.tmp.name, "COORDINATOR_MODELS": str(SEED), "ORB_DISPATCH": "1", "ORB_GATE_MODEL": "", "ORB_BUILDER_MODEL": ""})
        env.start()
        self.addCleanup(env.stop)

    def test_review_list_order_fallback_and_vendor_split(self):
        self.assertEqual(
            [(e["id"], e["selection"]["instanceId"], e["selection"]["model"], e["vendor"]) for e in models.entries("review")],
            [("sol-api", "openai-api", "openai/gpt-6.2-sol", "openai"), ("sol-sub", "codex", "gpt-6.2-sol", "openai"),
             ("opus-api", "anthropic-api", "anthropic/claude-opus-5-5", "anthropic"), ("opus-sub", "claudeAgent", "claude-opus-5-5", "anthropic"),
             ("neon", "antigravity", "gemini-4-neon", "google"), ("carbon", "antigravity", "gemini-4-carbon", "google")],
        )
        self.assertEqual(models.first_available("review")["id"], "sol-api")
        self.assertEqual(models.first_available("review", blocked=SOL_OPUS)["id"], "neon")
        self.assertEqual(models.first_available("review", blocked=SOL_OPUS | {"antigravity:gemini-4-neon"})["id"], "carbon")
        self.assertIsNone(models.first_available("review", blocked=SOL_OPUS | {"antigravity:gemini-4-neon", "antigravity:gemini-4-carbon"}))
        for g in ("gemini-4-neon", "gemini-4-carbon", "antigravity-acp/gemini-4-neon"):
            self.assertEqual([e["id"] for e in models.reviewers([g], blocked=set())], ["sol-api", "sol-sub", "opus-api", "opus-sub"])
            self.assertEqual(models.reviewers([g], blocked=SOL_OPUS), [])
        self.assertEqual([e["id"] for e in models.reviewers(["gpt-6.2-sol"], blocked=set())], ["opus-api", "opus-sub", "neon", "carbon"])
        self.assertEqual([e["id"] for e in models.reviewers(["gpt-6.2-sol", "gemini-4-neon"], blocked=set())], ["opus-api", "opus-sub"])
        loader = importlib.machinery.SourceFileLoader("coordq_sol_proof", str(ROOT / "coordinator/bin/coordq"))
        q = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(q)
        opus_blk = {"anthropic-api:claude-opus-5-5", "claudeAgent:claude-opus-5-5"}
        gem_blk = {"antigravity:gemini-4-neon", "antigravity:gemini-4-carbon"}
        self.assertEqual(q.gate_model(["gpt-6.2-sol"])["model"], "anthropic/claude-opus-5-5")
        self.assertEqual(q.gate_model(["gpt-6.2-sol"], blocked=opus_blk)["model"], "gemini-4-neon")
        self.assertIsNone(q.gate_model(["gpt-6.2-sol"], blocked=opus_blk | gem_blk))
        self.assertIsNone(q.gate_model(["gemini-4-neon"], blocked=SOL_OPUS))
        for receipt in ("gemini-4-neon", "google-vertex/gemini-4-neon", "antigravity-acp/gemini-4-neon"):
            self.assertEqual(q.selection_from_model(receipt), {"instanceId": "antigravity", "model": "gemini-4-neon"})

    def test_sol_gate_default_and_neon_router_chains_local_and_amp(self):
        self.assertEqual((orb_dispatch.GATE_MODEL, orb_dispatch.model_for("gate")), ("openai/gpt-6.2-sol", "openai/gpt-6.2-sol"))
        self.assertEqual(orb_bridge.amp_model({"instanceId": "router", "model": "task/standard"}, gate=True), ("openai/gpt-6.2-sol", None))
        for ln in ("build", "fix"):
            for chain in models.router_entry(ln)["chains"].values():
                self.assertEqual(chain, CHAIN)
        for tt in ("standard", "rca", "risky", "design"):
            self.assertEqual(models.pi_routes(tt), CHAIN)
        for ident in ("pi:morph-dsv41flash", "pi:morph-dsv41flash-1017", "pi:morph-kimik31"):
            models.cool_provider(models.selection_of(ident), reason="service_overloaded")
        for ln in ("build", "fix"):
            self.assertEqual(orb_bridge.amp_model({"instanceId": "router", "model": "task/standard"}, explicit=True, list_name=ln), ("google-vertex/gemini-4-neon", None))
        models.cool_provider(models.selection_of("pi:gemini-4-neon"), reason="service_overloaded")
        self.assertIsNone(orb_bridge.amp_model({"instanceId": "router", "model": "task/standard"}, explicit=True)[0])
        self.assertEqual(orb_bridge.amp_model({"instanceId": "antigravity", "model": "gemini-4-carbon"}, gate=True, explicit=True), ("google-vertex/gemini-4-carbon", None))
        for bad in ({"instanceId": "antigravity", "model": "gemini-4-carbon"}, {"model": "google-vertex/typo"}):
            self.assertIsNone(orb_bridge.amp_model(bad, explicit=True)[0])
        (Path(self.tmp.name) / models.BLOCKED_FILE).write_text(json.dumps({"blocked": []}))
        with self.assertRaises(models.ModelsError):
            models.first_available("review")
