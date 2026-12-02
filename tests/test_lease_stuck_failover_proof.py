import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

BIN = Path(__file__).resolve().parents[1] / "coordinator" / "bin"
sys.path.insert(0, str(BIN))
import claims
import journal

FIRST = "shyamsivakumar/mac-ops#1501"
SECOND = "shyamsivakumar/mac-ops#1502"
REASON = "stuck on test setup"
HINT = "Use the checkout's fake test runner."


class LeaseStuckFailoverProof(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.board = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.dict(os.environ, {
            "COORD_JOURNAL_DIR": str(self.board), "COORD_INBOX_HOOK": "off",
        }))
        stack.enter_context(patch.object(journal, "installation_receipt", return_value={}))
        self.clock = stack.enter_context(patch.object(claims.time, "time", return_value=1767225599))

    def acquire(self, ref=FIRST, owner="fake-builder"):
        return claims.claim(ref, ("src/a.py", "src/b.py"), owner, 30, None)["data"]

    def board_actions(self):
        return [row["data"] for path in sorted(self.board.glob("events-*.jsonl"))
                for line in path.read_text().splitlines() if (row := json.loads(line))["event"] == "claim"]

    def test_expired_builder_releases_scope_and_detector_hint_survives_takeover(self):
        first = self.acquire()
        expired_id = first["claim_id"]
        with self.assertRaisesRegex(claims.Refused, "held by fake-builder"):
            self.acquire(SECOND)
        self.clock.return_value = first["expires_at"]
        self.assertEqual(claims.live(), [])
        self.assertEqual(claims.live(), [])
        self.assertEqual([(r["action"], r.get("reason")) for r in self.board_actions()],
                         [("acquire", None), ("release", "lease_expired")])
        claims.stuck(expired_id, REASON, HINT)
        result = subprocess.run([sys.executable, str(BIN / "claims.py"), "audit", FIRST],
                                check=True, capture_output=True, text=True, timeout=10)
        history = [row["data"] for row in json.loads(result.stdout)]
        self.assertEqual([row["action"] for row in history], ["acquire", "release", "stuck"])
        self.assertEqual(history[-1]["hint"], HINT)
        successor = self.acquire(owner="replacement")
        active, = claims.live()
        self.assertEqual(active["data"]["claim_id"], successor["claim_id"])
        self.assertNotEqual(successor["claim_id"], expired_id)
        self.assertEqual(successor["files"], ["src/a.py", "src/b.py"])
        history = [r["data"] for r in claims.audit(FIRST, include_expiry=True)]
        self.assertEqual([r["action"] for r in history], ["acquire", "release", "stuck", "acquire"])
        self.assertEqual([r["claim_id"] for r in history[:3]], [expired_id] * 3)
        self.assertEqual((history[2]["reason"], history[2]["hint"]), (REASON, HINT))
        with self.assertRaisesRegex(claims.Refused, "held by replacement"):
            self.acquire(SECOND)

    def test_stuck_write_failure_preserves_claim_and_late_report_preserves_successor(self):
        first = self.acquire()
        with patch.object(claims, "emit", return_value=None):
            with self.assertRaisesRegex(claims.Refused, "cannot write claims journal"):
                claims.stuck(first["claim_id"], REASON, HINT)
        self.assertEqual([r["data"]["claim_id"] for r in claims.live()], [first["claim_id"]])
        self.assertEqual([r["action"] for r in self.board_actions()], ["acquire"])
        claims.stuck(first["claim_id"], REASON, HINT)
        self.assertEqual(claims.live(), [])

        successor = self.acquire(owner="replacement")
        update = "Use the updated test runner."
        claims.stuck(first["claim_id"], REASON, update)
        claims.stuck(first["claim_id"], REASON, update)
        active, = claims.live()
        self.assertEqual(active["data"]["claim_id"], successor["claim_id"])
        reports = [r["hint"] for r in self.board_actions() if r["action"] == "stuck"]
        self.assertEqual(reports, [HINT, update])

    def test_bad_hint_and_unreadable_journal_refuse_changes(self):
        first = self.acquire()
        with self.assertRaisesRegex(claims.Refused, "reason and hint"):
            claims.stuck(first["claim_id"], REASON, "")
        bad = self.board / "events-unreadable.jsonl"
        bad.mkdir()
        self.clock.return_value = first["expires_at"]
        with self.assertRaisesRegex(claims.Refused, "cannot read claims journal"):
            self.acquire(SECOND)
        bad.rmdir()
        self.assertEqual([r["action"] for r in self.board_actions()], ["acquire"])

    def test_preview_leaves_expired_lease_unmodified(self):
        first = self.acquire()
        self.clock.return_value = first["expires_at"]
        claims.claim(SECOND, ("src/a.py", "src/b.py"), "preview", 30, None, preview=True)
        self.assertEqual([r["action"] for r in self.board_actions()], ["acquire"])
        self.acquire(SECOND)
        self.assertEqual([r["action"] for r in self.board_actions()], ["acquire", "release", "acquire"])

    def test_audit_records_expiry_without_changing_explicit_history(self):
        first = self.acquire()
        self.clock.return_value = first["expires_at"]
        self.assertEqual([row["data"]["action"] for row in claims.audit(FIRST)], ["acquire"])
        self.assertEqual([(row["action"], row.get("reason")) for row in self.board_actions()],
                         [("acquire", None), ("release", "lease_expired")])
