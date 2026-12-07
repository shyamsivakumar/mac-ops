import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "coordinator/bin"))
orb = importlib.import_module("orb_dispatch")
IOS = "shyamsivakumar/scripture-scroll"
URL = "https://ampcode.com/threads/T-proof"
PROVIDER = "m1-provider-fixture"


class IosM1OrbSetup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.journal = Path(tmp.name) / "journal"
        self.repos = json.loads((ROOT / "coordinator/config/tickets.json").read_text())["repos"]
        env = patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(self.journal), "COORD_INBOX_HOOK": "off"})
        env.start()
        self.addCleanup(env.stop)

    def launch_ios(self, provider=PROVIDER):
        return orb.launch("ios proof", repo=IOS, platform="ios", orb_provider=provider)

    def refusal(self):
        receipt, = self.journal.glob("events-*.jsonl")
        row, = map(json.loads, receipt.read_text().splitlines())
        self.assertEqual((row["event"], row["actor"], row["repo"]), ("refused", "orb_dispatch", IOS))
        return row["data"]["reason"]

    def test_six_ios_repos_are_marked_and_paused(self):
        marked = {name.split("/")[-1]: row.get("maxBuilders") for name, row in self.repos.items()
                  if row.get("platform") == "ios"}
        # Shyam 2026-12-06: CineJar and tunerise resume one builder each; the other iOS repos stay paused.
        self.assertEqual(marked, {**dict.fromkeys(["openscan", "recoup", "scripture-scroll"], 0),
                                  "CineJar": 1, "tunerise": 1, "catalouge": 1})

    def test_ios_chooses_provider_and_non_ios_uses_default(self):
        with patch.object(orb, "_run", return_value=URL) as run:
            for repo, config in self.repos.items():
                if config.get("platform") != "ios":
                    continue
                with self.subTest(repo=repo):
                    thread = orb.launch("ios proof", repo=repo, platform=config["platform"], orb_provider=PROVIDER)
                    self.assertEqual(thread["url"], URL)
                    argv = run.call_args.args[0]
                    self.assertIn("--orb-execute", argv)
                    self.assertEqual(argv[argv.index("--orb-provider") + 1], PROVIDER)
            self.assertEqual(run.call_count, 6)
            orb.launch("default proof", repo="shyamsivakumar/mac-ops")
            self.assertEqual(run.call_args.args[0], ["--executor", "orb", "--model", orb.model_for("build"),
                                                   "-x", "default proof"])
        self.assertFalse(self.journal.exists())

    def test_missing_or_invalid_provider_refuses_before_running_amp(self):
        with patch.object(orb, "_run", return_value=URL) as run:
            for provider in (None, True, "  ", "builtin", "aop_fixture"):
                with self.subTest(provider=provider), self.assertRaisesRegex(orb.OrbError, "provider"):
                    self.launch_ios(provider)
                self.assertEqual(self.refusal(), "ios_orb_provider_invalid")
                next(self.journal.glob("events-*.jsonl")).unlink()
        run.assert_not_called()

    def test_cli_rejection_is_journaled(self):
        with patch.dict(os.environ, {"AMP_BIN": "/usr/bin/false"}), self.assertRaisesRegex(orb.OrbError, "exited"):
            self.launch_ios()
        self.assertEqual(self.refusal(), "ios_orb_launch_failed")

    def test_reply_without_thread_is_journaled_without_retry(self):
        with patch.object(orb, "_run", return_value="no thread here") as run:
            with self.assertRaisesRegex(orb.OrbError, "no thread URL"):
                self.launch_ios()
        run.assert_called_once()
        self.assertEqual(self.refusal(), "ios_orb_launch_failed")

    def test_cli_timeout_is_journaled_without_retry(self):
        with patch.dict(os.environ, {"AMP_BIN": "/usr/bin/false"}):
            with patch.object(orb.subprocess, "run", side_effect=subprocess.TimeoutExpired("amp", 300)) as run:
                with self.assertRaisesRegex(orb.OrbError, "timed out"):
                    self.launch_ios()
        run.assert_called_once()
        self.assertEqual(self.refusal(), "ios_orb_launch_failed")
