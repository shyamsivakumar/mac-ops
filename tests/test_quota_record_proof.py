"""Proof tests for MO-1502 quota record (usage, refusal limit, reset, malformed)."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from importlib.machinery import SourceFileLoader
from io import StringIO
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "coordinator/bin/quota.py"


def load_quota():
    loader = SourceFileLoader("quota_under_test", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def turn(ts, provider, model, spend, inp=10, out=2, cache=100, **usage_extra):
    usage = {"input": inp, "output": out, "cacheRead": cache, "cost": {"total": spend}}
    usage.update(usage_extra)
    return {
        "type": "message",
        "timestamp": ts,
        "message": {
            "role": "assistant",
            "provider": provider,
            "model": model,
            "usage": usage,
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
            {"type": "message", "timestamp": 1796176800, "message": {
                "role": "assistant", "provider": "morph", "model": "numts",
                "usage": {"input": 1, "output": 1, "cacheRead": 0, "cost": {"total": 0.25}},
            }},
            {"type": "message", "timestamp": "2026-12-02T02:10:00Z", "message": {
                "role": "assistant", "provider": "morph", "model": "badcost",
                "usage": {"input": 1, "output": 1, "cacheRead": 0, "cost": ["x"]},
            }},
        ])
        unreadable = self.write_session("locked.jsonl", [turn("2026-12-02T02:45:00Z", "morph", "late", 9.0)])
        os.chmod(unreadable, 0)
        outside = Path(self.tmp.name) / "outside.jsonl"
        outside.write_text(json.dumps(turn("2026-12-02T02:50:00Z", "morph", "linked", 99.0)) + "\n")
        os.symlink(outside, self.sessions / "link.jsonl")
        writes = []
        real_open = open

        def counting_open(path, mode="r", *a, **k):
            fh = real_open(path, mode, *a, **k)
            if Path(path) == self.quota and "a" in mode:
                orig = fh.write
                def tracked(data, *args, **kwargs):
                    writes.append(data)
                    return orig(data, *args, **kwargs)
                fh.write = tracked
            return fh

        with mock.patch("builtins.open", counting_open):
            sampled = self.mod.sample(pi_root=self.pi, path=self.quota, now=self.noon, journal_dir=self.journal)
        self.assertEqual(len(writes), 1)
        self.assertIn('"kind":"cursor"', writes[0])
        self.assertIn('"kind":"usage"', writes[0])
        self.assertGreaterEqual(sampled["malformed"], 3)
        self.assertEqual(sampled["skipped"], 1)
        self.assertEqual(sampled["rows"], 5)
        self.assertNotIn("linked", self.quota.read_text())
        st = self.mod.state("morph", path=self.quota, now=self.noon)
        self.assertAlmostEqual(st["spend"], 23.75)
        self.assertAlmostEqual(st["models"]["morph-kimik31"]["spend"], 22.0)
        self.assertEqual(st["models"]["morph-dsv41flash"]["output"], 3)
        refused = self.mod.refusal("morph", at=self.refuse_at, path=self.quota)
        self.assertAlmostEqual(refused["spend"], 16.75)
        st = self.mod.state("morph", path=self.quota, now=self.noon)
        self.assertAlmostEqual(st["limit"], 16.75)
        first, second = self.noon + 100, self.noon + 200
        self.mod.reset_event("codex", first, "announced", path=self.quota)
        self.mod.reset_event("codex", second, "announced", path=self.quota)
        self.assertEqual(self.mod.state("codex", path=self.quota, now=self.noon)["next_reset"], second)
        # Expired later announcement must not hide an earlier still-future one.
        self.mod.reset_event("codex", self.noon - 10, "expired-announcement", path=self.quota)
        self.assertEqual(self.mod.state("codex", path=self.quota, now=self.noon)["next_reset"], second)
        self.assertIsNone(self.mod.state("codex", path=self.quota, now=second + 1)["next_reset"])
        self.assertEqual(self.mod.sample(pi_root=self.pi, path=self.quota, now=self.noon + 60, journal_dir=self.journal)["rows"], 0)
        os.chmod(unreadable, 0o644)
        self.assertEqual(self.mod.sample(pi_root=self.pi, path=self.quota, now=self.noon + 120, journal_dir=self.journal)["rows"], 1)
        self.assertAlmostEqual(self.mod.state("morph", path=self.quota, now=self.noon)["spend"], 32.75)
        (self.sessions / "early.jsonl").write_text(json.dumps(turn("2026-12-02T03:00:00Z", "morph", "backfill", 3.0)) + "\n")
        self.assertEqual(self.mod.sample(pi_root=self.pi, path=self.quota, now=self.noon + 180, journal_dir=self.journal)["rows"], 1)
        self.assertAlmostEqual(self.mod.state("morph", path=self.quota, now=self.noon)["spend"], 35.75)
        (self.journal / "events-2026-12.jsonl").write_text(json.dumps({
            "event": "provider_exhausted", "ts": self.refuse_at,
            "data": {"provider": "morph", "reset_at": self.noon + 500},
        }) + "\n")
        fresh = Path(self.tmp.name) / "quota2.jsonl"
        self.mod.sample(pi_root=self.pi, path=fresh, now=self.noon, journal_dir=self.journal)
        st = self.mod.state("morph", path=fresh, now=self.noon)
        self.assertAlmostEqual(st["limit"], 28.75)
        self.assertEqual(st["next_reset"], self.noon + 500)
        with open(self.quota, "a", encoding="utf-8") as fh:
            fh.write("{bad\n")
        self.assertEqual(self.mod.state("morph", path=self.quota, now=self.noon)["malformed"], 1)
        buf = StringIO()
        self.mod.report(path=self.quota, now=self.noon, file=buf)
        self.assertIn("morph-kimik31", buf.getvalue())
        self.assertIn("limit=16.7500", buf.getvalue())


    def test_cli_report_prints_today_table(self):
        day = time.strftime("%Y-%m-%d", time.gmtime())
        self.write_session("cli.jsonl", [turn("%sT01:00:00Z" % day, "morph", "cli-model", 2.5, 3, 1, 0)])
        self.mod.sample(pi_root=self.pi, path=self.quota, now=time.time(), journal_dir=self.journal)
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--path", str(self.quota), "report"],
            cwd=str(ROOT), capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("quota day %s (UTC)" % day, proc.stdout)
        self.assertIn("cli-model", proc.stdout)
        self.assertIn("spend=2.5000", proc.stdout)
        self.assertGreater(len(proc.stdout), 0)


if __name__ == "__main__":
    unittest.main()
