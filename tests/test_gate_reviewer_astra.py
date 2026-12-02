import argparse
import importlib.machinery
import importlib.util
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
KIMI = {"instanceId": "pi", "model": "morph/morph-kimik31"}
ASTRA = {"instanceId": "openai-api", "model": "openai/gpt-6.2-sol"}
ASTRA_SUB = {"instanceId": "codex", "model": "gpt-6.2-sol"}
OPUS = {"instanceId": "anthropic-api", "model": "anthropic/claude-opus-5-5"}
NEON = {"instanceId": "antigravity", "model": "gemini-4-neon"}
CARBON = {"instanceId": "antigravity", "model": "gemini-4-carbon"}
LIVE = {"thread": {"latestRunId": "r1", "status": "failed"},
        "recentRuns": [{"runId": "r1", "status": "failed", "error": {"code": 429, "message": "Rate limit exceeded. Limit: 24290 uncached input tokens/minute."}}]}


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class GateReviewerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        env = {"COORDQ_DIR": self.tmp.name, "COORD_JOURNAL_DIR": str(Path(self.tmp.name) / "journal"),
               "COORDINATOR_MODELS": str(ROOT / "coordinator/models.json")}
        self.patches = [patch.dict(os.environ, env), patch("sys.stderr")]
        for p in self.patches:
            p.start()
        self.q = load("coordq_gate", "coordinator/bin/coordq")
        self.m = self.q.model_list

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def blocked(self):
        return self.m.read_blocked_file(self.m.blocked_path())["blocked"]

    def test_gate_is_astra_whatever_the_builder_vendor(self):
        # MO-1447 Provides 3: exclude builder executed vendor before picking reviewer (Sol-built PR gets Opus, not OpenAI).
        sol = [{"providerInstanceId": "codex", "model": "gpt-6.2-sol"}]
        self.assertEqual(self.q.gate_model(sol), OPUS)
        self.assertEqual(self.q.gate_model([{"providerInstanceId": "pi", "model": "morph/morph-dsv41flash"}]), ASTRA)

    def test_opus_only_when_astra_is_blocked(self):
        self.m.block_provider(ASTRA, time.time() + 600)
        self.assertEqual(self.q.gate_model([]), ASTRA_SUB)
        self.m.block_provider(ASTRA_SUB, time.time() + 600)
        self.assertEqual(self.q.gate_model([]), OPUS)

    def test_prereview_vendor_does_not_keep_astra_from_gating(self):
        self.assertEqual(self.q.gate_model([], exclude_vendors=("openai",)), ASTRA)

    def test_prereview_still_rotates_and_skips_the_builder_vendor(self):
        # Astra-only reviews (2026-11-30): an OpenAI builder's prereview is Opus,
        # API first, then the subscription; any other builder gets Astra.
        self.assertEqual(self.q._pick_reviewer(["gpt-6.2-sol"]), OPUS)
        self.m.block_provider(OPUS, time.time() + 600)
        self.assertEqual(self.q._pick_reviewer(["gpt-6.2-sol"]), {"instanceId": "claudeAgent", "model": "claude-opus-5-5"})
        self.assertEqual(self.m.vendor_of(self.q._pick_reviewer(["claude-sonnet-5"])), "openai")

    def test_every_gate_vendor_blocked_falls_back_to_the_rotated_rule(self):
        for sel in (ASTRA, ASTRA_SUB, OPUS, {"instanceId": "claudeAgent", "model": "claude-opus-5-5"}):
            self.m.block_provider(sel, time.time() + 600)
        # With Sol and Opus blocked, Gemini takes the gate unless it is also blocked.
        self.assertEqual(self.q.gate_model(["gpt-6.2-sol"]), NEON)
        for sel in (NEON, CARBON):
            self.m.block_provider(sel, time.time() + 600)
        self.assertIsNone(self.q.gate_model(["gpt-6.2-sol"]))

    def test_unreadable_table_uses_only_last_good_reviewers(self):
        # The production failure surface is the table read itself.
        self.q.gate_model([])
        self.m.block_provider(KIMI, time.time() + 600)
        with patch.object(self.m, "load", side_effect=OSError("unreadable")) as unreadable:
            self.assertEqual(self.q.gate_model([]), ASTRA)
            # Morph is the builder's vendor and would win the rotation if its
            # exclusion were lost; it must be excluded from the cached pick.
            picked = self.q.gate_model([KIMI["model"]], key="gate:o/r#7:" + "a" * 40)
            self.assertIsNotNone(picked)
            for selection in (ASTRA, ASTRA_SUB, OPUS, {"instanceId": "claudeAgent", "model": "claude-opus-5-5"}, NEON, CARBON):
                self.m.block_provider(selection, time.time() + 600)
            fallback = self.q.gate_model(["gpt-6.2-sol"])
            unreadable.assert_called()
        # Vendor lookups need a readable table; the choices were made without one.
        self.assertNotEqual(self.m.vendor_of(picked), "moonshot")
        self.assertIsNone(fallback)
        with patch.object(self.q, "LAST_REVIEW_MODELS", None), patch.object(self.m, "load", side_effect=OSError("unreadable")):
            self.assertIsNone(self.q.gate_model([]))

    def test_cached_fallback_keeps_builder_vendor_without_table_reads(self):
        self.q.gate_model([])
        # Every other vendor (Anthropic and Google) is blocked; Sol stays available
        # but is the builder's vendor, so the cached fallback must refuse it.
        blocked = {
            self.m.identity(OPUS),
            self.m.identity({"instanceId": "claudeAgent", "model": "claude-opus-5-5"}),
            self.m.identity(NEON),
            self.m.identity(CARBON),
        }
        with (patch.object(self.m, "in_order", side_effect=OSError("unreadable")),
              patch.object(self.m, "load", side_effect=OSError("unreadable"))):
            selection = self.q.cached_gate_reviewer(["gpt-6.2-sol"], blocked, "gate:o/r#7:" + "a" * 40, ())
            open_pick = self.q.cached_gate_reviewer(["gpt-6.2-sol"], set(), "gate:o/r#7:" + "a" * 40, ())
        self.assertIsNone(selection)
        self.assertEqual(open_pick, OPUS)

    def test_table_failure_does_not_hide_a_persisted_block(self):
        self.q.gate_model([])
        self.m.block_provider(ASTRA, time.time() + 600)
        self.m.block_provider(ASTRA_SUB, time.time() + 600)
        with patch.object(self.m, "load", side_effect=OSError("unreadable")):
            self.assertEqual(self.q.gate_model([]), OPUS)
            self.m.block_provider(OPUS, time.time() + 600)
            self.assertNotIn(self.q.gate_model([]), (ASTRA, ASTRA_SUB, OPUS))

    def test_dry_run_does_not_flush_pending_cooldowns(self):
        with tempfile.TemporaryDirectory() as scratch, patch.dict(os.environ, {"COORDQ_DIR": scratch}), patch.object(self.q, "DIR", scratch):
            self.q.pending_blocks.append((KIMI, LIVE, "gate:r#1:" + "a" * 40))
            Path(scratch, "gatekeep-config.json").write_text('{"repos": {}}')
            with patch.object(self.q, "gate_candidates", return_value=[]):
                self.q.cmd_gatekeep(argparse.Namespace(config=str(Path(scratch, "gatekeep-config.json")), dry_run=True))
            self.assertNotIn(self.m.identity(KIMI), self.blocked())
            self.assertEqual(len(self.q.pending_blocks), 1)

    def test_rate_limited_gate_cools_the_provider_and_moves_to_the_gate_reviewer(self):
        self.q.block_failed_provider(KIMI, LIVE, "gate:r#1:" + "a" * 40)
        self.assertIn(self.m.identity(KIMI), self.blocked())
        self.assertEqual(self.q.gate_model([]), ASTRA)


if __name__ == "__main__":
    unittest.main()
