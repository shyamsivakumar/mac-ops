import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_gatekeep_backstop_reviewer import ROOT, load_coordq

sys.path.insert(0, str(ROOT / "coordinator" / "overnight"))

import lane_driver


REPO = "o/r"
HEAD = "ab" * 20
KEY = f"gate:{REPO}#5:{HEAD}"
UPPER_HEAD_KEY = f"gate:{REPO}#5:{HEAD.upper()}"
THREAD = "gate-thread"
CANDIDATE = (5, HEAD, THREAD, "main")


class RequestIdLaneMergeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.coordq = load_coordq()

    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.receipts_path = Path(scratch.name) / "dispatch-receipts.json"
        receipts = patch.object(lane_driver, "RECEIPTS", self.receipts_path)
        receipts.start()
        self.addCleanup(receipts.stop)

    def candidates(self, receipts, repo=REPO, ledger=None):
        self.receipts_path.write_text(json.dumps(receipts), encoding="utf-8")
        return list(lane_driver.merge_candidates(repo, ledger if ledger is not None else {}))

    def test_shared_gate_identity_and_canonical_lane_receipt(self):
        for key, repo, gate in (
            (KEY, REPO, True),
            (KEY + ":retry1", REPO, True),
            (UPPER_HEAD_KEY, REPO, True),
            (f"gate:o r#5:{HEAD}", "o r", False),
            (f"gate:o/r#5#6:{HEAD}", "o/r#5", False),
            ("ticket:o/r#5:a2", REPO, False),
        ):
            with self.subTest(key=key):
                receipts = {key: THREAD, f"brief:{THREAD}": "lane-merges", f"base:{THREAD}": "main"}
                held = {"event": "merge_held", "repo": repo, "pr": 5, "head": HEAD,
                        "data": {"reason": "prompt hold"}}
                identity = self.coordq.request_id.parse(key)
                self.assertEqual(identity.kind == "gate", gate)
                if gate:
                    self.assertEqual((identity.repo, identity.pr, identity.head), (repo, 5, HEAD))
                self.assertEqual(self.coordq.held_gate_thread(THREAD, receipts, [held]),
                                 (f"{repo}#5", "prompt hold") if gate else None)
                self.assertEqual(self.candidates(receipts, repo), [CANDIDATE] if key == KEY else [])

    def test_retry_aliases_do_not_duplicate_or_reopen_a_candidate(self):
        receipts = {
            KEY: THREAD,
            KEY + ":retry1": "old-gate",
            KEY + ":retry2": THREAD,
            UPPER_HEAD_KEY: "old-gate",
            f"gate:{REPO}#005:{HEAD}": "old-gate",
            f"gate:{REPO}#6:{HEAD}": "report-only-gate",
            f"gate:another/repo#5:{HEAD}": THREAD,
            f"gate:{REPO}#7:short": THREAD,
            f"brief:{THREAD}": "lane-merges",
            f"base:{THREAD}": "main",
            "brief:old-gate": "lane-merges",
            "base:old-gate": "old-base",
        }
        self.assertEqual(self.candidates(receipts), [CANDIDATE])
        settled = {f"merge-pass:{REPO}#5:{HEAD}:{THREAD}": "done"}
        self.assertEqual(self.candidates(receipts, ledger=settled), [])

    def test_missing_or_unreadable_receipts_have_no_candidates(self):
        self.assertEqual(list(lane_driver.merge_candidates(REPO, {})), [])
        self.receipts_path.write_text("{", encoding="utf-8")
        self.assertEqual(list(lane_driver.merge_candidates(REPO, {})), [])
        self.assertEqual(self.candidates([]), [])
