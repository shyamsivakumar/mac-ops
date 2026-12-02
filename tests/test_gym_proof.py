import contextlib
import hashlib
import importlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "coordinator" / name) for name in ("bin", "overnight")]
gym = importlib.import_module("gym")
lane = importlib.import_module("lane_driver")
REPO = "shyamsivakumar/mac-ops"
DAY = "2026-12-02"
FIRST, NEXT = "a" * 40, "b" * 40


class GymProof(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enter(tempfile.TemporaryDirectory()))
        self.journal = self.home / "journal"
        self.journal.mkdir()
        self.cache = self.home / "cache"
        self.cache.mkdir()
        self.switch = self.home / ".coordinator/gym.json"
        self.switch.parent.mkdir()
        self.output = self.home / ".local/state/coordinator/gym/proposals.jsonl"
        self.enter(patch.object(gym.Path, "home", return_value=self.home))
        self.enter(patch.object(gym.gh_gateway, "CACHE_DIR", self.cache))
        self.enter(patch.object(gym.gh_gateway, "run", side_effect=AssertionError("unexpected network call")))
        self.enter(patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(self.journal), "COORD_INBOX_HOOK": "off"}))
        self.enter(patch.object(gym.journal, "installation_receipt", return_value={}))
        self.set_mode("shadow")

    def enter(self, manager):
        self.addCleanup(manager.__exit__, None, None, None)
        return manager.__enter__()

    def set_mode(self, value):
        self.switch.write_text(json.dumps({"mode": value}))

    def finding(self, fingerprint, head, pr=72, **data):
        return gym.journal.emit("gate_finding", "test", repo=REPO, pr=pr, head=head, thread=f"gate-{pr}-{head[:1]}",
                                finding_index=1, fingerprint=fingerprint, **data)

    def repeat(self, fingerprint, **data):
        self.finding(fingerprint, FIRST, **data)
        self.finding(fingerprint, NEXT, **data)
        return hashlib.sha256(("gate_finding" + fingerprint).encode()).hexdigest()

    def run_gym(self, day=DAY):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            gym.run(day)
        return output.getvalue()

    def proposals(self):
        return [json.loads(line) for line in self.output.read_text().splitlines()]

    def receipts(self):
        return [r["data"]["proposal"] for p in self.journal.iterdir() for r in gym.read_rows(p)
                if r and r["event"] == "gym_proposed"]

    def cache_payload(self, number, payload, directory=None):
        (self.cache if directory is None else directory).joinpath(f"{number:064x}").write_text(
            json.dumps({"stdout": json.dumps(payload)}))

    def test_repeat_requires_different_shas_and_emits_once(self):
        self.finding("recurring", FIRST, 71)
        self.finding("recurring", FIRST, 72)
        self.assertIn("proposals=0", self.run_gym())
        self.assertFalse(self.output.exists())
        fp = self.repeat("recurring")
        self.assertIn("proposals=1 duplicates=0 capped=0", self.run_gym())
        before = self.output.read_bytes()
        self.assertIn("proposals=0 duplicates=1 capped=0", self.run_gym())
        self.assertEqual(self.output.read_bytes(), before)
        proposal, = self.proposals()
        self.assertEqual(proposal["fp"], fp)
        self.assertEqual([ref["head"] for ref in proposal["evidence_refs"]], [FIRST, NEXT])
        self.assertEqual(self.receipts(), [proposal])

    def test_daily_budget_persists_across_runs(self):
        for number in range(10):
            self.repeat(f"finding {number}")
        self.assertIn("proposals=3 duplicates=0 capped=7", self.run_gym())
        self.assertIn("proposals=0 duplicates=3 capped=7", self.run_gym())
        self.assertEqual(len(self.proposals()), 3)
        self.assertIn("proposals=3 duplicates=3 capped=4", self.run_gym("2026-12-03"))
        self.assertEqual(len(self.proposals()), 6)
        self.assertEqual(self.receipts(), self.proposals())

    def test_canary_mismatch_and_oversize_proposals(self):
        for returned in ("FAIL", "PASS", "FAIL"):
            gym.journal.emit("canary_verdict", "judge_canary", repo=REPO, pr=87, head=FIRST, model="test-model",
                             thread=f"judge-{returned}", provider="test-provider", known="PASS", returned=returned)
        self.repeat("over line cap", text=" ".join(f"coordinator/tool.py:{i}" for i in range(1, 6)))
        self.repeat("over file cap", text=" ".join(f"coordinator/tool{i}.py:1" for i in range(4)))
        self.assertIn("proposals=3", self.run_gym())
        canary, *designs = self.proposals()
        identity = json.dumps([REPO, 87, FIRST, "test-model", "test-provider", "PASS", "FAIL"])
        self.assertEqual(canary["fp"], hashlib.sha256(("canary_verdict" + identity).encode()).hexdigest())
        self.assertEqual(canary["source"], "canary_verdict")
        self.assertIn("test_judge_canary_proof", canary["draft_proof_command"])
        self.assertEqual([r["type"] for r in designs], ["design", "design"])
        self.assertEqual([r["deliverable"] for r in designs], ["best-of-25 plan", "best-of-25 plan"])

    def test_cached_open_recent_closed_and_merged_references(self):
        now = datetime.now(timezone.utc).replace(microsecond=0)
        recent = (now - timedelta(days=13)).strftime("%Y-%m-%dT%H:%M:%SZ")
        older = (now - timedelta(days=15)).strftime("%Y-%m-%dT%H:%M:%SZ")
        unlinked = None
        issues = []
        for n, closed_at in enumerate([None, recent, older, older], 1):
            fp = self.repeat(f"cached marker {n}")
            issues.append(dict(html_url=f"https://github.com/{REPO}/issues/{n}", body=f"<!-- gym:{fp} -->",
                               closed_at=closed_at, state="closed" if closed_at else "open"))
            if n == 4:
                unlinked = fp
        self.cache_payload(1, [issues[:2], issues[2:]])
        etag = self.cache / "etag"
        etag.mkdir()
        self.cache_payload(2, {"number": 73, "headRefOid": NEXT, "mergedAt": recent, "body": "Refs #3"}, etag)
        self.cache_payload(3, {"number": 73, "headRefOid": FIRST, "mergedAt": recent, "body": "Refs #4"}, etag)
        gym.journal.emit("merged", "merge_watch", repo=REPO, pr=73, head=NEXT)
        self.assertIn("proposals=1 duplicates=3 capped=0", self.run_gym())
        self.assertEqual([r["fp"] for r in self.proposals()], [unlinked])

    def test_disabled_missing_and_unsupported_switches_write_nothing(self):
        self.repeat("pending")
        journal_before = [p.read_bytes() for p in self.journal.iterdir()]
        self.switch.unlink()
        self.assertEqual(self.run_gym(), "")
        for mode in ("off", "hold", "live", "invalid"):
            with self.subTest(mode=mode):
                self.set_mode(mode)
                output = self.run_gym()
                self.assertEqual("unsupported mode" in output, mode != "off")
                self.assertFalse(self.output.exists())
        self.assertEqual([p.read_bytes() for p in self.journal.iterdir()], journal_before)

    def test_unreadable_input_leaves_outputs_untouched(self):
        self.repeat("pending")
        broken = self.cache / ("f" * 64)
        broken.mkdir()
        self.assertEqual(self.run_gym(), f"GYM {DAY} skipped (IsADirectoryError)\n")
        broken.rmdir()
        bad_journal_month = self.journal / "events-1900-01.jsonl"
        bad_journal_month.mkdir()
        self.assertEqual(self.run_gym(), f"GYM {DAY} skipped (IsADirectoryError)\n")
        bad_journal_month.rmdir()
        self.switch.write_text("{")
        self.assertEqual(self.run_gym(), f"GYM {DAY} skipped (JSONDecodeError)\n")
        self.assertEqual(self.receipts(), [])
        self.assertFalse(self.output.exists())

    def test_switch_can_turn_off_during_a_pass(self):
        self.repeat("pending")
        original = gym.cached_fingerprints

        def cache_read(*args):
            self.set_mode("off")
            return original(*args)

        with patch.object(gym, "cached_fingerprints", side_effect=cache_read):
            self.assertEqual(self.run_gym(), f"GYM {DAY} off\n")
        self.assertEqual(self.receipts(), [])
        self.assertFalse(self.output.exists())

    def test_retry_recovers_a_committed_receipt_after_publish_fails(self):
        self.repeat("recover")
        with patch.object(gym, "write_atomic", return_value=False):
            self.assertEqual(self.run_gym(), f"GYM {DAY} skipped (OSError)\n")
        self.assertFalse(self.output.exists())
        self.assertEqual(len(self.receipts()), 1)
        self.assertIn("proposals=0 duplicates=1", self.run_gym())
        self.assertEqual(self.proposals(), self.receipts())

    def test_retry_after_a_partial_journal_failure(self):
        self.repeat("first")
        self.repeat("second")
        emit = gym.journal.emit
        calls = iter((True, False))

        def partial_emit(*args, **kwargs):
            return emit(*args, **kwargs) if next(calls) else None

        with patch.object(gym.journal, "emit", side_effect=partial_emit):
            self.assertEqual(self.run_gym(), f"GYM {DAY} skipped (OSError)\n")
        self.assertFalse(self.output.exists())
        self.assertEqual(len(self.receipts()), 1)
        self.assertIn("proposals=1 duplicates=1", self.run_gym())
        self.assertEqual(len(self.proposals()), 2)
        self.assertEqual(self.proposals(), self.receipts())

    def test_daily_pass_output_changes_only_by_the_gym_line(self):
        self.repeat("pending")
        (self.home / f"{DAY}.json").touch()
        outcomes = {}
        for mode in ("off", "shadow"):
            self.set_mode(mode)
            ledger = {}
            with patch.multiple(lane, DRY=False, SCORECARD_DIR=str(self.home),
                                SCORECARD_LOG=str(self.home / "scorecard.log")), \
                    patch.object(lane, "local_datetime") as clock, patch.object(lane.subprocess, "Popen") as launch, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                clock.now.return_value = datetime(2026, 12, 3, 0, 10)
                lane.daily_scorecard(ledger)
                lane.daily_scorecard(ledger)
            launch.assert_called_once()
            self.assertEqual(ledger["gym"], DAY)
            outcomes[mode] = output.getvalue().splitlines()
        self.assertEqual(outcomes["off"], [f"SCORECARD {DAY} written"])
        self.assertEqual(outcomes["shadow"], [f"GYM {DAY} proposals=1 duplicates=0 capped=0", *outcomes["off"]])
        self.assertEqual(len(self.proposals()), 1)
