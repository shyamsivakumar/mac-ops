"""Proof tests for MO-1502 quota record (usage, refusal limit, reset, malformed)."""
import importlib.util
import json
import os
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from io import StringIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "coordinator/bin/quota.py"


def load_quota():
    loader = SourceFileLoader("quota_under_test", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def turn(ts, provider, model, spend, inp=10, out=2, cache=100):
    return {
        "type": "message",
        "timestamp": ts,
        "message": {
            "role": "assistant",
            "provider": provider,
            "model": model,
            "usage": {
                "input": inp,
                "output": out,
                "cacheRead": cache,
                "cost": {"total": spend},
            },
        },
    }


class QuotaRecordProofTest(unittest.TestCase):
    def setUp(self):
        self.mod = load_quota()
        self.tmp = tempfile.TemporaryDirectory(prefix="mo1502-quota-")
        self.addCleanup(self.tmp.cleanup)
        self.pi = Path(self.tmp.name) / "pi"
        self.sessions = self.pi / "agent" / "sessions" / "s"
        self.sessions.mkdir(parents=True)
        self.quota = Path(self.tmp.name) / "quota.jsonl"
        self.noon = self.mod.parse_iso("2026-12-02T12:00:00Z")
        self.refuse_at = self.mod.parse_iso("2026-12-02T03:40:00Z")

    def write_session(self, name, rows):
        path = self.sessions / name
        body = []
        for row in rows:
            body.append(row if isinstance(row, str) else json.dumps(row))
        path.write_text("\n".join(body) + "\n", encoding="utf-8")
        return path

    def test_fixture_spend_refusal_reset_and_malformed(self):
        self.write_session(
            "day.jsonl",
            [
                turn("2026-12-02T01:00:00Z", "morph", "morph-kimik31", 10.0, 100, 5, 1000),
                turn("2026-12-02T02:00:00Z", "morph", "morph-dsv41flash", 1.5, 50, 3, 200),
                "not-json",
                turn("2026-12-02T02:30:00Z", "morph", "morph-kimik31", 5.0, 20, 1, 50),
                {"type": "session", "cwd": "/tmp"},
            ],
        )
        unreadable = self.write_session("locked.jsonl", [turn("2026-12-02T02:45:00Z", "morph", "x", 9.0)])
        os.chmod(unreadable, 0)

        sampled = self.mod.sample(pi_root=self.pi, path=self.quota, now=self.noon)
        self.assertEqual(sampled["malformed"], 1)
        self.assertEqual(sampled["skipped"], 1)
        self.assertEqual(sampled["rows"], 2)

        st = self.mod.state("morph", path=self.quota, now=self.noon)
        self.assertAlmostEqual(st["spend"], 16.5)
        self.assertAlmostEqual(st["models"]["morph-kimik31"]["spend"], 15.0)
        self.assertEqual(st["models"]["morph-kimik31"]["input"], 120)
        self.assertEqual(st["models"]["morph-dsv41flash"]["output"], 3)
        self.assertIsNone(st["limit"])
        self.assertIsNone(st["remaining"])

        refused = self.mod.refusal("morph", at=self.refuse_at, path=self.quota)
        self.assertAlmostEqual(refused["spend"], 16.5)
        st = self.mod.state("morph", path=self.quota, now=self.noon)
        self.assertAlmostEqual(st["limit"], 16.5)
        self.assertEqual(st["remaining"], 0.0)

        reset_at = self.mod.parse_iso("2026-12-03T23:59:59Z")
        self.mod.reset_event("codex", reset_at, "announced", path=self.quota)
        codex = self.mod.state("codex", path=self.quota, now=self.noon)
        self.assertEqual(codex["next_reset"], reset_at)

        # Cursor: a second sample does not double-count.
        again = self.mod.sample(pi_root=self.pi, path=self.quota, now=self.noon + 60)
        self.assertEqual(again["rows"], 0)
        st = self.mod.state("morph", path=self.quota, now=self.noon)
        self.assertAlmostEqual(st["spend"], 16.5)

        # Malformed quota lines are counted, not fatal.
        with open(self.quota, "a", encoding="utf-8") as fh:
            fh.write("{bad\n")
        st = self.mod.state("morph", path=self.quota, now=self.noon)
        self.assertEqual(st["malformed"], 1)
        self.assertAlmostEqual(st["spend"], 16.5)

        buf = StringIO()
        self.mod.report(path=self.quota, now=self.noon, file=buf)
        text = buf.getvalue()
        self.assertIn("morph-kimik31", text)
        self.assertIn("limit=16.5000", text)
        self.assertIn("malformed_lines=1", text)

        os.chmod(unreadable, 0o644)


if __name__ == "__main__":
    unittest.main()
