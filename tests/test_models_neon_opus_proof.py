"""Production model pools: builds and fixes on Neon with no Codex (Shyam 2026-12-07); reviews on Sol only and never an
API-billed instance until the Claude Max reset around 2026-12-12 (Shyam 2026-12-10)."""
import json
import unittest
from pathlib import Path

MODELS = json.loads((Path(__file__).resolve().parents[1] / "coordinator/models.json").read_text())
NEON = {"instanceId": "antigravity", "model": "gemini-4-neon"}
SOL = {"instanceId": "codex", "model": "gpt-6.2-sol"}
API_INSTANCES = {"anthropic-api", "openai-api"}


class NeonOpusPools(unittest.TestCase):
    def test_build_and_fix_start_with_neon_and_never_use_codex(self):
        for task in ("build", "fix"):
            self.assertEqual(MODELS[task][0]["selection"], NEON, task)
            for entry in MODELS[task]:
                self.assertNotEqual(entry["selection"]["instanceId"], "codex", (task, entry))

    def test_reviews_are_sol_only(self):
        self.assertEqual([e["selection"] for e in MODELS["review"]], [SOL])

    def test_no_review_or_panel_model_bills_an_api(self):
        for task in ("review", "panel"):
            for entry in MODELS[task]:
                self.assertNotIn(entry["selection"]["instanceId"], API_INSTANCES, (task, entry))
                self.assertNotIn("-api", entry["id"], (task, entry))

if __name__ == "__main__":
    unittest.main()
