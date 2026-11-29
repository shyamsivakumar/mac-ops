import os
import tempfile
import unittest
from unittest.mock import patch
from tests.test_gatekeep_backstop_reviewer import load_coordq


def setUpModule():
    queue = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(queue.cleanup)
    models_seed = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "coordinator", "models.json")
    environment = patch.dict(os.environ, {"COORDQ_DIR": queue.name, "COORDINATOR_MODELS": models_seed})
    environment.start()
    unittest.addModuleCleanup(environment.stop)


def review_selection(q, entry_id):
    return next(e["selection"] for e in q.model_list.entries("review") if e["id"] == entry_id)


class ReviewerVendorSplitTest(unittest.TestCase):
    def test_vendor_split(self):
        q = load_coordq()
        kimi = review_selection(q, "kimi")
        neon = review_selection(q, "neon")
        for model, expected, excluded_vendor in [
            ('claude-sonnet-5', kimi, 'anthropic'),
            ('gpt-6.1-sol', kimi, 'openai'),
            ('o4-mini', kimi, 'openai'),
            ('openai-codex/o3', kimi, 'openai'),
            ('gpt-6.1-terra', kimi, 'openai'),
            ('gpt-5.6-luna', kimi, 'openai'),
            ('morph/morph-kimik31', neon, 'moonshot'),
            ('gemini-4-neon', kimi, 'google'),
            ('grok-4.7', kimi, 'xai'),
            ('minimax/MiniMax-M3', kimi, None),
            ('deepseek-v4', kimi, None),
            ('glm-5', kimi, None),
            ('cursor', kimi, None),
            ('unknown', kimi, None),
        ]:
            with self.subTest(model=model):
                self.assertEqual(q.reviewer_model([model]), expected)
                if excluded_vendor:
                    self.assertNotIn(
                        excluded_vendor,
                        {e["vendor"] for e in q.model_list.reviewers([model])},
                    )
                # The pre-read stays on the vendor rule; the gate is Astra whatever built it.
                with patch.object(q, "builder_models", return_value=[model]):
                    self.assertEqual(q.backstop_model({}, []), review_selection(q, "astra-api"))

    def test_prereview_exclusion_and_vote3_diversity_and_wants_rules(self):
        q = load_coordq()
        key = "gate:o/r#42:" + "c" * 40
        pre_vendor = q.model_list.vendor_of(q.reviewer_model(["gpt-6.2-sol"], key=key))
        gate_sel = q.reviewer_model(["gpt-6.2-sol"], key=key, exclude_vendors=(pre_vendor,))
        self.assertNotEqual(q.model_list.vendor_of(gate_sel), pre_vendor)
        self.assertNotEqual(q.model_list.vendor_of(gate_sel), "openai")
        # When exclude_vendors eliminates all non-builder reviewers, fall back to non-builder set.
        all_others = ("moonshot", "google", "xai", "anthropic")
        fallback_sel = q.reviewer_model(["gpt-6.2-sol"], key=key, exclude_vendors=all_others)
        self.assertIsNotNone(fallback_sel)
        self.assertNotEqual(q.model_list.vendor_of(fallback_sel), "openai")
        # Multi-voter ballots spread across 3 distinct non-builder vendors.
        base_ballots = [
            {"title": f"gate {i}", "modelSelection": gate_sel}
            for i in range(3)
        ]
        diverse = q.diversify_ballots(base_ballots, ["gpt-6.2-sol"], key)
        vendors = [q.model_list.vendor_of(b["modelSelection"]) for b in diverse]
        self.assertEqual(len(set(vendors)), 3)
        self.assertNotIn("openai", vendors)
        # Typed build launches on models shared with review (e.g. neon) keep agent rules.
        neon = review_selection(q, "neon")
        self.assertTrue(q.wants_rules({"message": "build", "taskType": "risky", "modelSelection": neon}))
        self.assertFalse(q.wants_rules({"message": "review", "taskType": "review", "modelSelection": neon}))
        self.assertFalse(q.wants_rules({"message": "legacy gate", "modelSelection": review_selection(q, "astra-sub")}))

    def test_unknown_routes(self):
        q = load_coordq()
        kimi = review_selection(q, "astra-api")
        for route in (['claude-sonnet-5'],
                      ['claude-sonnet-5', 'gpt-6.1-terra'],
                      ['openai/gpt-6.1-sol'],
                      ['minimax/MiniMax-M3']):
            with self.subTest(route=route), patch.object(q, 'builder_models', return_value=[]), patch.object(q, 'router_chain', return_value=route):
                self.assertEqual(q.backstop_model({'providerInstanceId': 'router', 'model': 'task/test'}, []), kimi)

    def test_unknown_builder_fallback(self):
        q = load_coordq()
        self.assertEqual(q.backstop_model({}, []), review_selection(q, "astra-api"))

    def test_head_refusal(self):
        q = load_coordq()
        self.assertFalse(q.check_names_head("Builder check: PASS old", "new", None, []))
        self.assertTrue(q.check_names_head("Builder check: PASS new", "new", None, []))


class GateVerdictBuilderModelTest(unittest.TestCase):
    def _load_lane(self):
        import sys
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        for p in (str(root / "coordinator" / "overnight"), str(root / "coordinator" / "bin")):
            if p not in sys.path:
                sys.path.insert(0, p)
        import lane_driver
        return lane_driver

    def test_coordq_receipt_and_journal_verdict_builder_model(self):
        import json
        from pathlib import Path

        q = load_coordq()
        lane = self._load_lane()
        receipts = {}
        q.record_gate_builder_models(receipts, "mcp:t-1", {"builderModels": ["  gpt-6.2-sol ", "", None, "gemini-4-neon"]})
        self.assertEqual(receipts["builder_model:mcp:t-1"], "gpt-6.2-sol")
        self.assertEqual(receipts["builder_models:mcp:t-1"], ["gpt-6.2-sol", "gemini-4-neon"])
        q.record_gate_builder_models(receipts, "mcp:t-empty", {"builderModels": ["", None]})
        self.assertNotIn("builder_model:mcp:t-empty", receipts)

        with tempfile.TemporaryDirectory() as tmp:
            rpath = Path(tmp) / "dispatch-receipts.json"
            rpath.write_text(json.dumps({**receipts, "builder_models:mcp:t-fallback": ["gemini-4-neon"]}))
            jdir = Path(tmp) / "journal"
            jdir.mkdir()
            ledger = {}
            with patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(jdir)}),                  patch.object(lane, "RECEIPTS", str(rpath)),                  patch.object(lane, "DRY", False),                  patch.object(lane, "settle_read_gate"):
                lane.journal_verdict("o/r", 10, "a" * 40, "PASS", {"threadId": "mcp:t-1"}, ledger)
                lane.journal_verdict("o/r", 11, "b" * 40, "PASS", {"threadId": "mcp:t-fallback"}, ledger)
                lane.journal_verdict("o/r", 12, "c" * 40, "PASS", {"threadId": "mcp:t-missing"}, ledger)
                rpath.write_text("{bad json")
                lane.journal_verdict("o/r", 13, "d" * 40, "PASS", {"threadId": "mcp:t-corrupt"}, ledger)
                with patch.object(lane, "DRY", True):
                    lane.journal_verdict("o/r", 14, "e" * 40, "PASS", {"threadId": "mcp:t-dry"}, ledger)
            files = list(jdir.glob("events-*.jsonl"))
            self.assertEqual(len(files), 1)
            rows = [json.loads(line) for line in files[0].read_text().splitlines() if line.strip()]
            self.assertEqual(len(rows), 4)
            self.assertEqual(rows[0]["data"]["builder_model"], "gpt-6.2-sol")
            self.assertEqual(rows[0]["data"]["builder_models"], ["gpt-6.2-sol", "gemini-4-neon"])
            self.assertEqual(rows[1]["data"]["builder_model"], "gemini-4-neon")
            self.assertNotIn("builder_model", rows[2]["data"])
            self.assertNotIn("builder_model", rows[3]["data"])
