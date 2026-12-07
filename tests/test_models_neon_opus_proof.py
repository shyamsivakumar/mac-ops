"""Production model pools: builds and fixes on Neon, every review on Opus 5.5, no Codex (Shyam 2026-12-07)."""
import json
import unittest
from pathlib import Path

MODELS = json.loads((Path(__file__).resolve().parents[1] / "coordinator/models.json").read_text())
NEON = {"instanceId": "antigravity", "model": "gemini-4-neon"}
OPUS = {"instanceId": "claudeAgent", "model": "claude-opus-5-5"}


class NeonOpusPools(unittest.TestCase):
    def test_build_and_fix_start_with_neon_and_never_use_codex(self):
        for task in ("build", "fix"):
            self.assertEqual(MODELS[task][0]["selection"], NEON, task)
            for entry in MODELS[task]:
                self.assertNotEqual(entry["selection"]["instanceId"], "codex", (task, entry))

    def test_reviews_are_opus_5_5_only(self):
        self.assertEqual(MODELS["review"][0]["selection"], OPUS)
        for entry in MODELS["review"]:
            self.assertIn("claude-opus-5-5", entry["selection"]["model"], entry)

    def test_no_codex_reviewer_anywhere(self):
        for task in ("review", "panel"):
            for entry in MODELS[task]:
                self.assertNotEqual(entry["selection"]["instanceId"], "codex", (task, entry))
                self.assertNotIn("gpt-", entry["selection"]["model"], (task, entry))


if __name__ == "__main__":
    unittest.main()
