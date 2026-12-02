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
        self.journal = Path(self.tmp.name) / "journal"
        self.journal.mkdir()
        self.noon = self.mod.parse_iso("2026-12-02T12:00:00Z")
        self.refuse_at = self.mod.parse_iso("2026-12-02T03:40:00Z")

    def write_session(self, name, rows):
        path = self.sessions / name
        body = [(row if isinstance(row, str) else json.dumps(row)) for row in rows]
        path.write_text("\n".join(body) + "\n", encoding="utf-8")
        return path

    def test_fixture_spend_refusal_reset_and_malformed(self):
        self.write_session("day.jsonl", [
            turn("2026-12-02T01:00:00Z", "morph", "morph-kimik31", 10.0, 100, 5, 1000),
            turn("2026-12-02T02:00:00Z", "morph", "morph-dsv41flash", 1.5, 50, 3, 200),
            "not-json",
            turn("2026-12-02T02:30:00Z", "morph", "morph-kimik31", 5.0, 20, 1, 50),
            turn("2026-12-02T05:00:00Z", "morph", "morph-kimik31", 7.0, 1, 1, 0),
            {"type": "session", "cwd": "/tmp"},
            [],
            {"type": "message", "timestamp": "2026-12-02T02:00:00Z", "message": []},
        ])
        unreadable = self.write_session("locked.jsonl", [turn("2026-12-02T02:45:00Z", "morph", "late", 9.0)])
        os.chmod(unreadable, 0)
        outside = Path(self.tmp.name) / "outside.jsonl"
        outside.write_text(json.dumps(turn("2026-12-02T02:50:00Z", "morph", "linked", 99.0)) + "\n")
        os.symlink(outside, self.sessions / "link.jsonl")
        sampled = self.mod.sample(pi_root=self.pi, path=self.quota, now=self.noon, journal_dir=self.journal)
        self.assertGreaterEqual(sampled["malformed"], 2)
        self.assertEqual(sampled["skipped"], 1)
        self.assertEqual(sampled["rows"], 4)
        self.assertNotIn("linked", self.quota.read_text())
        st = self.mod.state("morph", path=self.quota, now=self.noon)
        self.assertAlmostEqual(st["spend"], 23.5)
        self.assertAlmostEqual(st["models"]["morph-kimik31"]["spend"], 22.0)
        self.assertEqual(st["models"]["morph-dsv41flash"]["output"], 3)
        refused = self.mod.refusal("morph", at=self.refuse_at, path=self.quota)
        self.assertAlmostEqual(refused["spend"], 16.5)
        st = self.mod.state("morph", path=self.quota, now=self.noon)
        self.assertAlmostEqual(st["limit"], 16.5)
        first, second = self.noon + 100, self.noon + 200
        self.mod.reset_event("codex", first, "announced", path=self.quota)
        self.mod.reset_event("codex", second, "announced", path=self.quota)
        self.assertEqual(self.mod.state("codex", path=self.quota, now=self.noon)["next_reset"], second)
        self.assertIsNone(self.mod.state("codex", path=self.quota, now=second + 1)["next_reset"])
        self.assertEqual(self.mod.sample(pi_root=self.pi, path=self.quota, now=self.noon + 60, journal_dir=self.journal)["rows"], 0)
        os.chmod(unreadable, 0o644)
        self.assertEqual(self.mod.sample(pi_root=self.pi, path=self.quota, now=self.noon + 120, journal_dir=self.journal)["rows"], 1)
        self.assertAlmostEqual(self.mod.state("morph", path=self.quota, now=self.noon)["spend"], 32.5)
        (self.sessions / "early.jsonl").write_text(json.dumps(turn("2026-12-02T03:00:00Z", "morph", "backfill", 3.0)) + "\n")
        self.assertEqual(self.mod.sample(pi_root=self.pi, path=self.quota, now=self.noon + 180, journal_dir=self.journal)["rows"], 1)
        self.assertAlmostEqual(self.mod.state("morph", path=self.quota, now=self.noon)["spend"], 35.5)
        (self.journal / "events-2026-12.jsonl").write_text(json.dumps({
            "event": "provider_exhausted", "ts": self.refuse_at,
            "data": {"provider": "morph", "reset_at": self.noon + 500},
        }) + "\n")
        fresh = Path(self.tmp.name) / "quota2.jsonl"
        self.mod.sample(pi_root=self.pi, path=fresh, now=self.noon, journal_dir=self.journal)
        st = self.mod.state("morph", path=fresh, now=self.noon)
        self.assertAlmostEqual(st["limit"], 28.5)
        self.assertEqual(st["next_reset"], self.noon + 500)
        with open(self.quota, "a", encoding="utf-8") as fh:
            fh.write("{bad" + "\n")
        self.assertEqual(self.mod.state("morph", path=self.quota, now=self.noon)["malformed"], 1)
        buf = StringIO()
        self.mod.report(path=self.quota, now=self.noon, file=buf)
        self.assertIn("morph-kimik31", buf.getvalue())
        self.assertIn("limit=16.5000", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
