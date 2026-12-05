"""Proof tests for #1381: Amp thread read cache, export read-throttle, and overnight park diagnostics."""

from importlib.machinery import SourceFileLoader
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN = str(ROOT / "coordinator" / "bin")
if BIN not in sys.path:
    sys.path.insert(0, BIN)

import orb_bridge as bridge
import orb_dispatch as od


def load_overnight():
    path = ROOT / "coordinator" / "overnight" / "overnight"
    spec = importlib.util.spec_from_loader("overnight_1381_test", SourceFileLoader("overnight_1381_test", str(path)))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class OrbReadCacheProofTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = patch.dict(os.environ, {"COORDQ_DIR": self.tmp.name, "ORB_DISPATCH": "1", "ORB_READ_TTL": "25"}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)

    def _fake_amp(self, body: str) -> str:
        script = Path(self.tmp.name, "amp-fake")
        script.write_text("#!/bin/sh\n" + body + "\n")
        script.chmod(0o755)
        return str(script)

    def test_orb_dispatch_classifies_read_throttle_and_missing_thread_without_leaking_stderr(self):
        secret = "sk-secret-do-not-leak-12345"
        throttled_amp = self._fake_amp(
            f'echo "Error: Failed to export thread: Too many full reads of this thread. Try again in a minute. {secret}" >&2; exit 1'
        )
        with patch.dict(os.environ, {"AMP_BIN": throttled_amp}):
            with self.assertRaises(od.ReadThrottled) as ctx:
                od.transcript("T-throttled")
            self.assertNotIn(secret, str(ctx.exception))

        missing_amp = self._fake_amp(
            f'printf "Thread https://ampcode.com/threads/T-gone does not exist.\\n%s\\n" "{secret}" >&2; exit 1'
        )
        with patch.dict(os.environ, {"AMP_BIN": missing_amp}):
            with self.assertRaises(od.ThreadNotFound) as ctx:
                od.transcript("T-gone")
            self.assertEqual(str(ctx.exception), "thread not found")
            self.assertNotIn(secret, str(ctx.exception))

        # Generic non-matching error remains plain OrbError (not ReadThrottled or ThreadNotFound).
        other_amp = self._fake_amp(f'echo "network reset {secret}" >&2; exit 1')
        with patch.dict(os.environ, {"AMP_BIN": other_amp}):
            with self.assertRaises(od.OrbError) as ctx:
                od.transcript("T-other")
            self.assertNotIsInstance(ctx.exception, (od.ReadThrottled, od.ThreadNotFound))
            self.assertNotIn(secret, str(ctx.exception))

    def test_read_thread_caches_completed_and_ttl_running_and_falls_back_on_read_throttle(self):
        bridge.remember("T-done-1", "p1", "ticket:o/r#1")
        with patch.object(bridge.orb, "transcript", return_value={"state": "done", "text": "builder finished"}) as mock_tx:
            first = bridge.read_thread("T-done-1")
            second = bridge.read_thread("T-done-1")
        self.assertEqual(first["thread"]["status"], "completed")
        self.assertEqual(second["thread"]["status"], "completed")
        self.assertEqual(second["items"][0]["text"], "builder finished")
        self.assertEqual(mock_tx.call_count, 1)

        # Running read is cached within TTL and refreshes once TTL expires; ReadThrottled returns running.
        bridge.remember("T-run-1", "p1", "ticket:o/r#2")
        with patch.object(bridge.orb, "transcript", return_value={"state": "running", "text": ""}) as mock_run:
            r1 = bridge.read_thread("T-run-1")
            r2 = bridge.read_thread("T-run-1")
        self.assertEqual((r1["thread"]["status"], r2["thread"]["status"], mock_run.call_count), ("running", "running", 1))

        # Expire cache timestamp in orb-read-cache.json and simulate Amp read-throttling on refresh.
        cache_path = Path(self.tmp.name, "orb-read-cache.json")
        rows = json.loads(cache_path.read_text())
        rows["T-run-1"]["at"] = time.time() - 60
        cache_path.write_text(json.dumps(rows))

        with patch.object(bridge.orb, "transcript", side_effect=od.ReadThrottled("amp threads export read-throttled")) as mock_th:
            r3 = bridge.read_thread("T-run-1")
        self.assertEqual(r3["thread"]["status"], "running")
        self.assertEqual(r3["items"], [])
        self.assertEqual(mock_th.call_count, 1)

        # Cold untracked thread throttled on very first read still returns running (never preparing error).
        with patch.object(bridge.orb, "transcript", side_effect=od.ReadThrottled("amp threads export read-throttled")):
            cold = bridge.read_thread("T-cold-throttled")
        self.assertEqual(cold["thread"]["status"], "running")
        self.assertEqual(cold["items"], [])

    def test_cached_gate_verdict_still_enforces_requested_head_and_persist_false_skips_cache_write(self):
        head_a = "a" * 40
        head_b = "b" * 40
        report_a = f"All good\nCHECK: PASS {head_a}\nVERDICT: PASS"
        bridge.remember("T-gate-cache", "p1", "AT-1 review #1")
        # First read without head caches the completed transcript in orb-read-cache.json (leaving orb-projects.json unchanged).
        with patch.object(bridge.orb, "transcript", return_value={"state": "done", "text": report_a}):
            bridge.read_thread("T-gate-cache")
        self.assertNotIn("readText", bridge.registry()[1]["T-gate-cache"])
        # Reading with matching head passes from cache; wrong head refuses with preparing.
        with patch.object(bridge.orb, "transcript", side_effect=AssertionError("should use cache")):
            ok = bridge.read_thread("T-gate-cache", head_a)
            bad = bridge.read_thread("T-gate-cache", head_b)
        self.assertEqual(ok["thread"]["status"], "completed")
        self.assertEqual(bad["thread"]["status"], "preparing")
        self.assertIn("requested head", bad["items"][0]["text"])

        # persist=False does not populate orb-read-cache.json.
        bridge.remember("T-dry", "p1", "ticket:o/r#3")
        with patch.object(bridge.orb, "transcript", return_value={"state": "done", "text": "dry"}):
            dry = bridge.read_thread("T-dry", persist=False)
        self.assertEqual(dry["thread"]["status"], "completed")
        self.assertIsNone(bridge._cache_get("T-dry"))

    def test_overnight_park_succeeds_on_throttled_amp_thread_and_skips_missing_amp_thread(self):
        ov = load_overnight()
        deadline = time.monotonic() + 30

        # Throttled Amp thread returns running -> read_thread_record succeeds with no error.
        with patch.object(bridge.orb, "transcript", side_effect=od.ReadThrottled("amp threads export read-throttled")):
            record, err = ov.read_thread_record("T-throttled-park", deadline)
        self.assertEqual(err, "")
        self.assertEqual(record["thread"]["status"], "running")

        # Confirmed missing Amp thread returns structured thread_not_found -> retried once -> THREAD_MISSING.
        with patch.object(bridge.orb, "transcript", side_effect=od.ThreadNotFound("thread not found")) as mock_missing:
            record, err = ov.read_thread_record("T-missing-park", deadline)
        self.assertEqual(err, ov.THREAD_MISSING)
        self.assertEqual(record, {})
        self.assertEqual(mock_missing.call_count, 2)

        # Generic Amp read error includes thread id and diagnostic detail.
        with patch.object(bridge.orb, "transcript", side_effect=od.OrbError("amp threads exited 1")):
            record, err = ov.read_thread_record("T-err-park", deadline)
        self.assertIn("T-err-park", err)
        self.assertIn("amp threads exited 1", err)
        self.assertEqual(record, {})

        # read_builder_model defers on ReadThrottled and accepts recorded model on ThreadNotFound.
        bridge.remember("T-bm", "p1", "ticket:o/r#1", model="google-vertex/gemini-4-neon")
        with patch.object(bridge.orb, "transcript", side_effect=od.ReadThrottled("amp threads export read-throttled")):
            with self.assertRaises(bridge.BuilderReadDeferred):
                bridge.read_builder_model("T-bm")
        with patch.object(bridge.orb, "transcript", side_effect=od.ThreadNotFound("thread not found")):
            self.assertEqual(bridge.read_builder_model("T-bm"), "google-vertex/gemini-4-neon")

        # Non-finite ORB_READ_TTL falls back to 25.0.
        with patch.dict(os.environ, {"ORB_READ_TTL": "inf"}):
            self.assertEqual(bridge._read_ttl(), 25.0)

    def test_round1_and_round2_astra_probes(self):
        # F1: Oversized (>20000 chars) transcript is skipped before redaction, even if redaction would shrink it.
        head_a, head_b = "a" * 40, "b" * 40
        big_report = ("x" * 21000) + f"\nCHECK: PASS {head_a}\nVERDICT: PASS"
        bridge.remember("T-big-verdict", "p1", "AT-9 review #9")
        with patch.object(bridge.orb, "transcript", return_value={"state": "done", "text": big_report}):
            first = bridge.read_thread("T-big-verdict")
            second = bridge.read_thread("T-big-verdict", head_b)
        self.assertEqual(first["thread"]["status"], "completed")
        self.assertIsNone(bridge._cache_get("T-big-verdict"))
        self.assertEqual(second["thread"]["status"], "preparing")

        # Pre-redaction size check: 20,074-char synthetic token shrinks under redact() but must still skip cache.
        token_report = "sk-" + ("a" * 20050) + f"\nCHECK: PASS {head_a}\nVERDICT: PASS"
        bridge.remember("T-big-token", "p1", "AT-10 review #10")
        with patch.object(bridge.orb, "transcript", return_value={"state": "done", "text": token_report}):
            bridge.read_thread("T-big-token")
        self.assertIsNone(bridge._cache_get("T-big-token"))

        # F2: Unrelated stderr, stdout-only match, local-file path, split-line stderr, and suffix match stay retryable OrbError.
        for body, tid in (
            ('echo "Failed to export thread: configuration file not found" >&2; exit 1', "T-cfg"),
            ('echo "T-out not found"; echo "configuration file not found" >&2; exit 1', "T-out"),
            ('echo "Thread unrelated-T-suf does not exist." >&2; exit 1', "T-suf"),
            ('echo "Thread https://ampcode.com/threads/T-other does not exist." >&2; exit 1', "T-req"),
            ('echo "Local export file /tmp/amp-mirror/T-local not found" >&2; exit 1', "T-local"),
            ('printf "Thread T-split\\nnot found\\n" >&2; exit 1', "T-split"),
        ):
            amp = self._fake_amp(body)
            with patch.dict(os.environ, {"AMP_BIN": amp}):
                with self.assertRaises(od.OrbError) as ctx:
                    od.transcript(tid)
                self.assertNotIsInstance(ctx.exception, od.ThreadNotFound)
        ov = load_overnight()
        for body, tid in (
            ('echo "Local export file /tmp/amp-mirror/T-local not found" >&2; exit 1', "T-local"),
            ('printf "Thread T-split\\nnot found\\n" >&2; exit 1', "T-split"),
        ):
            with patch.dict(os.environ, {"AMP_BIN": self._fake_amp(body)}):
                rec, err = ov.read_thread_record(tid, time.monotonic() + 30)
            self.assertEqual(rec, {})
            self.assertNotEqual(err, ov.THREAD_MISSING)
            self.assertIn(tid, err)

        # F3: Four immediate reads of a registered throttled thread only invoke export once (bounded orb-read-cache.json).
        bridge.remember("T-throttle-burst", "p1", "ticket:o/r#9")
        with patch.object(bridge.orb, "transcript", side_effect=od.ReadThrottled("amp threads export read-throttled")) as mock_tx:
            statuses = [bridge.read_thread("T-throttle-burst")["thread"]["status"] for _ in range(4)]
        self.assertEqual(statuses, ["running", "running", "running", "running"])
        self.assertEqual(mock_tx.call_count, 1)
        self.assertEqual(bridge._cache_get("T-throttle-burst")["status"], "running")

        # Concurrent terminal result cached while an export was in flight is returned on ReadThrottled.
        bridge.remember("T-race", "p1", "ticket:o/r#10")
        def race_throttle(tid, timeout=120):
            bridge._cache_put(tid, "completed", "finished concurrently")
            raise od.ReadThrottled("amp threads export read-throttled")
        with patch.object(bridge.orb, "transcript", side_effect=race_throttle):
            raced = bridge.read_thread("T-race")
        self.assertEqual(raced["thread"]["status"], "completed")
        self.assertEqual(raced["items"][0]["text"], "finished concurrently")


if __name__ == "__main__":
    unittest.main()
