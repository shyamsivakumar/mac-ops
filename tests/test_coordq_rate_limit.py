import importlib.machinery
import importlib.util
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SEL = {"instanceId": "pi", "model": "morph/morph-kimik31"}
LIVE = {"thread": {"latestRunId": "r1", "status": "failed"},
        "recentRuns": [{"runId": "r1", "status": "failed",
                        "error": {"code": 429, "message": "Rate limit exceeded. Please slow down. Limit: 24290 uncached input tokens/minute."}}]}
QUOTA = {"error": {"code": "insufficient_quota", "message": "You have no credits remaining"}}


def load_coordq():
    loader = importlib.machinery.SourceFileLoader("coordq_rate_limit", str(ROOT / "coordinator/bin/coordq"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class RateLimitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.env = patch.dict(os.environ, {"COORDQ_DIR": cls.tmp.name,
                                         "COORDINATOR_MODELS": str(ROOT / "coordinator/models.json")})
        cls.env.start()
        cls.q = load_coordq()
        cls.logged = patch.object(cls.q, "log").start()

    @classmethod
    def tearDownClass(cls):
        cls.logged.stop()
        cls.env.stop()
        cls.tmp.cleanup()

    def setUp(self):
        # block_provider never shortens a block, so only the scratch file is reset.
        path = Path(self.q.model_list.blocked_path()).resolve()
        self.assertEqual(path.parent.resolve(), Path(self.tmp.name).resolve())
        self.q.model_list.write_blocked(str(path), {"blocked": {}})
        self.q.pending_blocks.clear()

    def block(self, failure, selection=SEL):
        """Block, then return (seconds until it expires, last log line)."""
        self.q.log.reset_mock()
        with patch("sys.stderr"):
            self.q.block_quota_provider(selection, failure, "gate:x#1:" + "a" * 40)
        entry = self.q.model_list.read_blocked_file(self.q.model_list.blocked_path())["blocked"].get(self.q.model_list.identity(selection))
        left = self.q.model_list.expiry(entry) - time.time() if entry else 0
        return left, [c.args[0] for c in self.q.log.call_args_list][-1:]

    def test_429_thread_failure_cools_the_provider_two_minutes(self):
        left, logged = self.block(LIVE)
        self.assertTrue(110 <= left <= 120, left)
        self.assertIn("cooled provider pi:morph-kimik31 for 120s: rate limit exceeded", logged[0])

    def test_provider_429_required_not_plain_failure_text(self):
        self.assertEqual(self.q.rate_limited({"error": {"message": "Too many requests"}}), False)
        self.assertEqual(self.q.rate_limited({"error": {"code": 429, "message": "Too many requests"}}), "too many requests")

    def test_quota_failure_still_blocks_one_hour(self):
        left, logged = self.block(QUOTA)
        self.assertTrue(3500 <= left <= 3600, left)
        self.assertIn("blocked provider", logged[0])

    def test_other_failure_blocks_nothing(self):
        self.assertEqual(self.q.rate_limited({"error": {"message": "context window exceeded"}}), False)
        left, logged = self.block({"error": {"message": "context window exceeded"}})
        self.assertEqual((left, logged), (0, []))

    def test_string_and_bare_failures(self):
        self.assertEqual(self.q.rate_limited('{"error": "429 Too Many Requests"}'), "too many requests")
        self.assertEqual(self.q.rate_limited("not json"), False)
        self.assertEqual(self.q.rate_limited(None), False)
        self.assertEqual(self.q.rate_limited({"thread": {"status": "failed"}, "error": None}), False)

    def test_cooldown_never_shortens_a_quota_block(self):
        self.q.model_list.block_provider(SEL, time.time() + 3000)
        left, _ = self.block(LIVE)
        self.assertGreater(left, 2900)


if __name__ == "__main__":
    unittest.main()
