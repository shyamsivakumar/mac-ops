import contextlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

BIN = Path(__file__).resolve().parents[1] / "coordinator" / "bin"
sys.path.insert(0, str(BIN))
import claims
import journal

REPO = "shyamsivakumar/mac-ops"
FIRST, SECOND = f"{REPO}#1", f"{REPO}#2"


class ClaimsBoardProof(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.journal_dir = self.root / "journal"
        self.use(patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(self.journal_dir), "COORD_INBOX_HOOK": "off"}))
        self.use(patch.object(journal, "installation_receipt", return_value={}))

    def use(self, mock):
        return self.stack.enter_context(mock)

    def acquire(self, ref=FIRST, files=("src/a.py",), owner="builder-one", seconds=30):
        return claims.claim(ref, files, owner, seconds, cost=3)["data"]

    def cli(self, *args):
        return subprocess.run([sys.executable, str(BIN / "claims.py"), *args], check=True,
                              capture_output=True, text=True, timeout=10,
                              env={**os.environ, "HOME": str(self.root)}).stdout

    def test_handover_stuck_release_and_ordered_cli_audit(self):
        with patch.object(claims.time, "time", return_value=1767225599) as clock:
            first = self.acquire(files=("src/a.py", "src/areas/"))
            clock.return_value += 2
            claims.handover(first["claim_id"], "builder-two")
            claims.stuck(first["claim_id"], "waiting for an input")
            current = claims.live()[0]["data"]
            self.assertEqual(current["owner"], "builder-two")
            self.assertEqual(current["expires_at"], first["expires_at"])
            self.assertEqual(current["files"], ["src/a.py", "src/areas"])
            self.assertEqual(current["cost"], 3)
            with self.assertRaisesRegex(claims.Refused, "held by builder-two"):
                self.acquire(SECOND, ("src/areas/inner.py", "src/independent.py"))
            self.assertEqual(claims.audit(SECOND), [])
            other_repo = self.acquire("other/mac-ops#2", ("src/a.py",))
            claims.release(other_repo["claim_id"])
            claims.release(first["claim_id"])
        current = self.acquire(SECOND, ("src/a.py",))
        self.assertEqual(json.loads(self.cli("list"))[0]["data"]["claim_id"], current["claim_id"])
        self.cli("release", current["claim_id"])
        self.assertEqual(json.loads(self.cli("list")), [])
        audit = json.loads(self.cli("audit", FIRST))
        self.assertEqual([row["data"]["action"] for row in audit], ["acquire", "handover", "stuck", "release"])
        self.assertEqual(audit[2]["data"]["reason"], "waiting for an input")
        self.assertEqual([row["data"]["action"] for row in claims.audit(SECOND)], ["acquire", "release"])

    def test_simultaneous_claims_have_one_winner(self):
        barrier = threading.Barrier(2)

        def acquire(ref):
            barrier.wait(timeout=10)
            try:
                return self.acquire(ref, ("src/independent.py", "./src/a.py"), owner=ref)
            except claims.Refused as exc:
                return str(exc)

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(acquire, (FIRST, SECOND)))
        winners = [outcome for outcome in outcomes if isinstance(outcome, dict)]
        self.assertEqual(len(winners), 1)
        self.assertIn(f"held by {winners[0]['owner']}", next(item for item in outcomes if isinstance(item, str)))
        self.assertEqual(len(claims.live()), 1)
        self.assertEqual(len(claims.audit()), 1)

    def test_bad_scope_or_lease_writes_no_claim(self):
        for seconds in (0, -1, float("inf"), float("nan"), True):
            with self.subTest(seconds=seconds), self.assertRaisesRegex(claims.Refused, "positive finite"):
                self.acquire(seconds=seconds)
        for paths in ("/absolute", ("../outside",), ("/absolute",), ("src/sub/..",), (None,)):
            with self.subTest(paths=paths), self.assertRaisesRegex(claims.Refused, "relative"):
                self.acquire(files=paths)
        self.assertEqual(claims.audit(), [])
        self.assertFalse(self.journal_dir.exists())

    def test_lease_expiry_does_not_relabel_or_renew_a_claim(self):
        with patch.object(claims.time, "time", return_value=1767225599) as clock:
            first = self.acquire(seconds=2)
            with self.assertRaisesRegex(claims.Refused, "held by builder-one"):
                self.acquire(SECOND, owner="builder-two")
            clock.return_value = first["expires_at"]
            second = self.acquire(SECOND, owner="builder-two")
            self.assertEqual([row["data"]["claim_id"] for row in claims.live()], [second["claim_id"]])
            for operation in (claims.release, lambda claim_id: claims.handover(claim_id, "builder-three")):
                with self.assertRaisesRegex(claims.Refused, "no live claim"):
                    operation(first["claim_id"])
            self.assertEqual([row["data"]["action"] for row in claims.audit(FIRST)], ["acquire"])

    def test_glob_reserves_its_directory_in_both_directions(self):
        first = self.acquire(files=("src/example/*.py",))
        self.assertEqual(first["files"], ["src/example"])
        with self.assertRaisesRegex(claims.Refused, "held by builder-one"):
            self.acquire(SECOND, files=("src/example/new.py",))
        claims.release(first["claim_id"])
        self.acquire(SECOND, files=("src/example/new.py",), owner="builder-two")
        with self.assertRaisesRegex(claims.Refused, "held by builder-two"):
            self.acquire("shyamsivakumar/mac-ops#3", files=("src/ex?mple/*.py",))
        self.assertEqual(len(claims.live()), 1)

    def test_claims_cover_noncode_and_extensionless_files(self):
        files = ("docs/conventions.md", "evidence/MO-1487/check-proof.md", "Makefile")
        self.assertEqual(self.acquire(files=files)["files"], sorted(files))
        for path in files:
            with self.subTest(path=path), self.assertRaisesRegex(claims.Refused, "held by builder-one"):
                self.acquire(SECOND, files=(path,))

    def test_unreadable_corrupt_or_unwritable_journal_prevents_acquisition(self):
        self.journal_dir.write_text("not a directory")
        with self.assertRaisesRegex(claims.Refused, "cannot read claims journal"):
            self.acquire()
        self.journal_dir.unlink()
        self.journal_dir.mkdir()
        unreadable = Path(journal.journal_path(journal.time.time()))
        unreadable.mkdir()
        with self.assertRaisesRegex(claims.Refused, "cannot read claims journal"):
            self.acquire()
        unreadable.rmdir()
        unreadable.write_text('{"event":"claim"')
        with self.assertRaisesRegex(claims.Refused, "cannot read claims journal"):
            self.acquire()
        unreadable.unlink()
        with patch.object(claims, "emit", return_value=None):
            with self.assertRaisesRegex(claims.Refused, "cannot write claims journal"):
                self.acquire()
        self.assertEqual(claims.live(), [])
        self.assertEqual(claims.audit(), [])
