"""Morph's daily spend limit is learned from the refusal (Shyam via Coder, 2026-12-02): block until the
reset the response names; per-minute 429s still only cool down. No fixed daily number anywhere."""
import calendar, importlib.machinery, importlib.util, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("coordq_daily", str(ROOT / "coordinator/bin/coordq"))
spec = importlib.util.spec_from_loader("coordq_daily", loader)
coordq = importlib.util.module_from_spec(spec)
loader.exec_module(coordq)
DAILY = {"error": {"code": "429", "message": "Server requested 63718s retry delay (max: 60s). 429 You've reached your Ultra daily usage limit. It resets at 00:00 UTC."}}
MINUTE = {"error": {"code": "429", "message": "429 Too Many Requests: rate limit exceeded"}}
NEON = {"instanceId": "antigravity", "model": "gemini-4-neon"}
MORPH = {"instanceId": "morph", "model": "morph/morph-dsv41flash"}


class MorphDailyLearned(unittest.TestCase):
    def run_block(self, selection, failure, now):
        calls, events = [], []
        with mock.patch.object(coordq.model_list, "block_provider", side_effect=lambda sel, until, **k: calls.append(until)), \
                mock.patch.object(coordq.time, "time", return_value=now), mock.patch.object(coordq, "log"), \
                mock.patch.object(coordq.journal, "emit", side_effect=lambda e, *a, **k: events.append((e, k))):
            coordq.block_failed_provider(selection, failure, "fix:o/r#1:h")
        return calls, events

    def test_daily_refusal_blocks_until_the_reported_reset(self):
        now = calendar.timegm((2026, 12, 2, 6, 18, 0))
        calls, events = self.run_block(NEON, DAILY, now)
        self.assertEqual(calls, [now + 63718])
        self.assertEqual(events[0][0], "provider_exhausted")
        self.assertEqual(events[0][1]["reset_at"], now + 63718)
        self.assertEqual(self.run_block(MORPH, DAILY, now), ([], []))

    def test_daily_refusal_with_a_short_delay_still_blocks_until_that_reset(self):
        now = calendar.timegm((2026, 12, 2, 23, 58, 30))
        short = {"error": {"code": "429", "message": "Server requested 90s retry delay. 429 You've reached your Ultra daily usage limit."}}
        calls, events = self.run_block(NEON, short, now)
        self.assertEqual(calls, [now + 90])
        self.assertEqual([e for e, _ in events], ["provider_exhausted"])

    def test_reset_from_clock_text_only(self):
        now = calendar.timegm((2026, 12, 2, 6, 18, 0))
        midnight = calendar.timegm((2026, 12, 3, 0, 0, 0))
        calls, events = self.run_block(NEON, {"error": {"code": "429", "message": "429 Ultra daily usage limit. It resets at 00:00 UTC."}}, now)
        self.assertEqual(calls, [midnight])
        self.assertEqual(events[0][1]["reset_at"], midnight)

    def test_per_minute_429_on_morph_only_cools_down(self):
        now = 1_800_000_000.0
        calls, _ = self.run_block(NEON, MINUTE, now)
        self.assertEqual(len(calls), 1)
        self.assertLessEqual(calls[0] - now, coordq.RATE_LIMIT_COOLDOWN_SECONDS + 1)
        self.assertEqual(self.run_block(MORPH, MINUTE, now), ([], []))


if __name__ == "__main__":
    unittest.main()
