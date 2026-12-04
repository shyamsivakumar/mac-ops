"""Morph only has per-minute limits (Shyam, 2026-12-02): a Morph failure never blocks it for an hour or a day."""
import importlib.machinery, importlib.util, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("coordq_morph", str(ROOT / "coordinator/bin/coordq"))
spec = importlib.util.spec_from_loader("coordq_morph", loader)
coordq = importlib.util.module_from_spec(spec)
loader.exec_module(coordq)
DAILY = {"error": {"code": "429", "message": "429 You have reached your Ultra daily usage limit. It resets at 00:00 UTC"}}


class MorphMinuteOnly(unittest.TestCase):
    def blocked_for(self, selection, failure):
        calls = []
        with mock.patch.object(coordq.model_list, "block_provider", side_effect=lambda sel, until, **k: calls.append(until - coordq.time.time())), \
                mock.patch.object(coordq, "log"), mock.patch.object(coordq.journal, "emit"):
            coordq.block_failed_provider(selection, failure, "fix:o/r#1:h")
        return calls

    def test_morph_daily_message_blocks_until_its_reported_reset(self):
        # Morph is retired: block_failed_provider ignores retired Morph selections instead of writing stale blocks.
        for sel in ({"instanceId": "morph", "model": "morph/morph-kimik31"}, {"instanceId": "pi", "model": "morph-dsv41flash"}):
            self.assertEqual(self.blocked_for(sel, DAILY), [], sel)
        # Active providers still learn the reported reset from daily refusals.
        secs = self.blocked_for({"instanceId": "antigravity", "model": "gemini-4-neon"}, DAILY)
        self.assertEqual(len(secs), 1)
        self.assertGreater(secs[0], coordq.RATE_LIMIT_COOLDOWN_SECONDS + 1)

    def test_other_providers_still_get_the_quota_block(self):
        secs = self.blocked_for({"instanceId": "openai-api", "model": "openai/gpt-6.2-sol"}, DAILY)
        self.assertGreater(secs[0], coordq.RATE_LIMIT_COOLDOWN_SECONDS + 1)


if __name__ == "__main__":
    unittest.main()
