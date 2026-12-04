import json
import os
import runpy
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
gh = runpy.run_path(str(ROOT / "evidence/MO-1751/prove_gh_waste_cut.py"))["gh_gateway"]


class QuotaAndLoginProof(unittest.TestCase):
    def test_tick_logs_three_paid_callers_for_low_resource(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "usage.jsonl"
            tick = runpy.run_path(str(ROOT / "coordinator/pi/bin/coord-tick"))
            messages = []
            core = [{"caller": name, "resource": "core", "ts": 7190} for name in "aaabbcdef"]
            excluded = [{"caller": "free", "resource": "core", "cost": 0, "ts": 7190},
                        {"caller": "expired", "resource": "core", "ts": 3500},
                        {"caller": "unknown-resource", "resource": [], "ts": 7190},
                        {"caller": "healthy", "resource": "graphql", "ts": 7190}]
            log.write_text("broken json\n" + "\n".join(map(json.dumps, core + excluded)))
            log.with_suffix(".jsonl.1").write_text(json.dumps(core[0]))
            balance = {"core": 1400, "graphql": 5000}
            available = Mock(return_value=True)
            callbacks = {"tick_alarm": lambda: "", "skip_reason": lambda _: None,
                         "tick_selftest": lambda: "ok", "model_available": available,
                         "run_tick": lambda *_: 0, "log": messages.append}
            with patch.object(gh, "USAGE_LOG", log), patch.object(gh.time, "time", return_value=7200), \
                 patch.object(gh, "remaining_or_none", return_value=balance) as quota, patch.dict(tick["main"].__globals__, callbacks), \
                 patch.object(tick["signal"], "signal"), patch.dict(os.environ, {"COORD_TICK_LOCK": tmp + "/tick.lock",
                                                                               "COORD_TICK_PRECHECK": "off"}):
                self.assertEqual(tick["main"](), 0)
                balance["core"] = 1500
                self.assertEqual(tick["main"](), 0)
                available.return_value = False
                self.assertEqual(tick["main"](), 75)
                self.assertEqual(quota.call_count, 2)
            reports = [msg for msg in messages if msg.startswith("GitHub callers below the API floor ")]
            self.assertEqual(len(reports), 1)
            self.assertEqual(json.loads(reports[0].split("floor ", 1)[1]), {
                "core": {"remaining": 1400, "paid_calls": [["a", 4], ["b", 2], ["c", 1]]}
            })

    def test_daily_login_reuses_only_a_current_readable_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            identity = ["github.com", "alice", "", ""]
            read = Mock(return_value="alice")
            with patch.object(gh, "_login_context", side_effect=lambda: identity.copy()):
                self.assertEqual(gh.cached_login(tmp, read), "alice")
                self.assertEqual(gh.cached_login(tmp, read), "alice")
                read.assert_called_once_with()
                cache = Path(tmp) / "gh-login.json"
                cache.write_text("corrupt json")
                self.assertEqual(gh.cached_login(tmp, read), "alice")
                os.utime(cache, (1, 1))
                self.assertEqual(gh.cached_login(tmp, read), "alice")
                read.return_value = identity[1] = "bob"
                self.assertEqual(gh.cached_login(tmp, read), "bob")
                self.assertEqual(read.call_count, 4)

    def test_login_account_switch_during_read_discards_the_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            switch = [["github.com", name, "", ""] for name in ("old", "new")]
            with patch.object(gh, "_login_context", side_effect=switch):
                with self.assertRaisesRegex(gh.GhError, "account changed"):
                    gh.cached_login(tmp, lambda: "old")
            self.assertFalse((Path(tmp) / "gh-login.json").exists())

    def test_versioned_cache_leaves_the_legacy_login_file_plain(self):
        with tempfile.TemporaryDirectory() as tmp:
            legacy = Path(tmp) / "gh-login"
            legacy.write_text("alice\n")
            identity = ["github.com", "bob", "", ""]
            with patch.object(gh, "_login_context", return_value=identity):
                self.assertEqual(gh.cached_login(tmp, lambda: "bob"), "bob")
            self.assertEqual(legacy.read_text(), "alice\n")
            current = Path(tmp) / "gh-login.json"
            self.assertEqual(json.loads(current.read_text())["login"], "bob")

    def test_concurrent_cache_misses_share_one_login_read(self):
        identity = ["github.com", "alice", "", ""]
        second_waits = threading.Event()
        read_started = threading.Event()
        flock = gh.fcntl.flock
        locks = Mock()

        def lock(fd, flags):
            locks()
            if locks.call_count == 2:
                second_waits.set()
            return flock(fd, flags)

        def lookup():
            read_started.set()
            self.assertTrue(second_waits.wait(5))
            return "alice"

        read = Mock(side_effect=lookup)
        with tempfile.TemporaryDirectory() as tmp, patch.object(gh, "_login_context", return_value=identity), \
             patch.object(gh.fcntl, "flock", side_effect=lock), ThreadPoolExecutor(2) as pool:
            first = pool.submit(gh.cached_login, tmp, read)
            self.assertTrue(read_started.wait(5))
            second = pool.submit(gh.cached_login, tmp, read)
            self.assertEqual([first.result(5), second.result(5)], ["alice", "alice"])
            read.assert_called_once_with()
