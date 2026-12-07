"""A per-minute 429 cools the provider for two minutes, not the hour a quota takes.

Every gate thread on one key shares Morph's per-minute token limit, so a 429
names a cooldown; the gate reads the same block list and skips the provider.
"""
import os
import runpy
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
C = runpy.run_path(str(ROOT / "coordinator" / "bin" / "coordq"))
MODELS = C["model_list"]
# The message a Morph Kimi thread reported when it overlapped another thread.
PER_MINUTE = {"error": {"message": "429 Rate limit exceeded. Limit: 24290 uncached input tokens/minute"}}


class RateLimitCooldownTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        environment = patch.dict(os.environ, {"COORDQ_DIR": tmp.name,
                                              "COORD_JOURNAL_DIR": os.path.join(tmp.name, "journal"),
                                              "COORDINATOR_MODELS": str(ROOT / "tests" / "fixtures" / "models_routing.json")})
        environment.start()
        self.addCleanup(environment.stop)
        self.selection = MODELS.entries("review")[0]["selection"]
        self.before = time.time()

    def block(self, failure, selection=None):
        C["block_failed_provider"](selection or self.selection, failure, "gate:o/r#1:abc")

    def expiry(self):
        entry = MODELS.read_blocked_file(MODELS.blocked_path())["blocked"].get(MODELS.identity(self.selection))
        return None if entry is None else entry["expires_at"]

    def age_the_block(self, seconds):
        path = MODELS.blocked_path()
        data = MODELS.read_blocked_file(path)
        for entry in data["blocked"].values():
            entry["expires_at"] -= seconds
        MODELS.write_blocked(path, data)

    def test_the_per_minute_429_cools_for_about_two_minutes(self):
        self.block(PER_MINUTE)
        self.assertAlmostEqual(self.expiry() - self.before, 120, delta=5)
        self.assertTrue(MODELS.is_blocked(self.selection))

    def test_the_cooldown_ends_on_the_clock_and_a_quota_block_does_not(self):
        self.block(PER_MINUTE)
        self.age_the_block(125)
        self.assertFalse(MODELS.is_blocked(self.selection))
        self.assertIn(self.selection, [e["selection"] for e in MODELS.reviewers(["minimax/MiniMax-M3"])])
        self.block({"error": {"message": "insufficient_quota"}})
        self.age_the_block(125)
        self.assertTrue(MODELS.is_blocked(self.selection))

    def test_a_spent_quota_still_blocks_for_an_hour(self):
        self.block(PER_MINUTE)
        self.block({"error": {"message": "429 insufficient_quota"}})
        self.assertAlmostEqual(self.expiry() - self.before, C["PROVIDER_BLOCK_SECONDS"], delta=5)
        self.age_the_block(125)
        self.assertTrue(MODELS.is_blocked(self.selection))

    def test_a_later_cooldown_never_shortens_the_quota_block(self):
        self.block({"error": {"message": "spend limit reached"}})
        quota = self.expiry()
        self.block(PER_MINUTE)
        self.assertEqual(self.expiry(), quota)

    def test_structured_429_cools_even_without_rate_limit_text(self):
        self.block({"error": {"code": "429", "message": "HTTP 429"}})
        self.assertIsNotNone(self.expiry())

    def test_unstructured_429_without_a_rate_limit_marker_is_left_alone(self):
        for failure in [{"error": {"message": "upstream 429"}}, {"error": "429"}]:
            self.assertFalse(C["rate_limit_failure"](failure), failure)
            self.assertFalse(C["quota_failure"](failure), failure)
            self.block(failure)
            self.assertIsNone(self.expiry(), failure)

    def test_a_failure_that_is_not_a_run_failure_blocks_nothing(self):
        partial = {"thread": {"status": "interrupted"}, "recentRuns": [],
                   "items": [{"type": "assistant_message", "text": "rate limit exceeded"}]}
        for failure in [partial, {"thread": {"status": "failed"}, "recentRuns": []}, "not json", None]:
            self.block(failure)
            self.assertIsNone(self.expiry(), failure)

    def test_every_reviewer_on_cooldown_leaves_the_gate_without_a_choice(self):
        for entry in MODELS.entries("review"):
            self.block(PER_MINUTE, entry["selection"])
        self.assertEqual(MODELS.reviewers(["gpt-6.1-sol"]), [])
        self.assertIsNone(C["_pick_reviewer"](["gpt-6.1-sol"], key="gate:o/r#1:abc"))
