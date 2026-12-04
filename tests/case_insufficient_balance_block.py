"""A 402 Insufficient Balance (DeepSeek direct) blocks the provider like any spent quota."""
import importlib.machinery, importlib.util, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("coordq_balance", str(ROOT / "coordinator/bin/coordq"))
spec = importlib.util.spec_from_loader("coordq_balance", loader)
coordq = importlib.util.module_from_spec(spec)
loader.exec_module(coordq)


class InsufficientBalance(unittest.TestCase):
    def test_deepseek_402_is_a_quota_failure(self):
        failure = {"error": {"code": "402", "message": "Insufficient Balance"}}
        self.assertEqual(coordq.quota_failure(failure), "insufficient balance")

    def test_plain_failure_is_not(self):
        self.assertFalse(coordq.quota_failure({"error": {"code": "500", "message": "server error"}}))


if __name__ == "__main__":
    unittest.main()
