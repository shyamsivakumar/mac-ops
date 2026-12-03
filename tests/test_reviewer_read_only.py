import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "coordinator" / part) for part in ("bin", "overnight")]

import lane_driver as lane

HEAD, BASE = "a" * 40, "b" * 40
REPO, THREAD = "shyamsivakumar/proof-fixture", "reviewer"
REPORT = f"CHECK: PASS {HEAD}\nPROVIDES: PASS {HEAD}\nVERDICT: PASS"


class ReviewerReadOnlyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / "t3.sqlite"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        env = patch.dict(os.environ, {"T3_STATE_DB": str(self.path), "COORD_JOURNAL_DIR": self.tmp.name})
        state = patch.multiple(lane, RECEIPTS=str(self.root / "receipts.json"), DRY=False,
                               settle_read_gate=lambda *_: None)
        for fixture in (env, state):
            fixture.start()
            self.addCleanup(fixture.stop)
        self.db.executescript("""
            CREATE TABLE orchestration_v2_projection_turn_items (thread_id, type, payload_json, run_id, provider_turn_id);
            CREATE TABLE orchestration_v2_projection_runs (run_id, thread_id, ordinal, payload_json);
            CREATE TABLE orchestration_v2_projection_provider_turns (provider_turn_id, thread_id, payload_json);
        """)

    def review(self, ordinal, report, model, base=BASE, effort="high"):
        run, turn = f"run-{ordinal}", f"turn-{ordinal}"
        with self.db:
            self.db.execute("INSERT INTO orchestration_v2_projection_runs VALUES (?, ?, ?, ?)", (
                run, THREAD, ordinal, json.dumps({
                    "modelSelection": {"model": "configured-model", "options": [{"id": "reasoningEffort", "value": effort}]},
                    "workspacePreparation": {"type": "worktree", "baseRef": base},
                }),
            ))
            self.db.execute("INSERT INTO orchestration_v2_projection_provider_turns VALUES (?, ?, ?)", (
                turn, THREAD, json.dumps({"model": model}),
            ))
            self.db.execute("INSERT INTO orchestration_v2_projection_turn_items VALUES (?, ?, ?, ?, ?)", (
                THREAD, "assistant_message", json.dumps({"text": report}), run, turn,
            ))

    def verdict(self, report=REPORT):
        lane.journal_verdict(REPO, 7, HEAD, "PASS", {"threadId": THREAD}, {}, report=report, base="main")
        journal = next(self.root.glob("events-*.jsonl"))
        return json.loads(journal.read_text().splitlines()[-1])["data"]

    def test_records_the_reply_run_after_a_new_run_starts(self):
        self.review(1, REPORT + "\n", "executed-reviewer")
        later = "Another run appeared while the lane waited.\n" + REPORT
        self.review(2, later, "later-model", "origin/main", {"wrong": "shape"})
        row = self.verdict()
        self.assertEqual((row["reviewer_model"], row["reviewer_effort"], row["base_sha"]),
                         ("executed-reviewer", "high", BASE))

        row = self.verdict(later)
        self.assertEqual((row["reviewer_model"], row["reviewer_effort"], row["base_sha"]),
                         ("later-model", None, None))

    def test_missing_unreadable_and_ambiguous_provenance_still_journal(self):
        self.review(1, REPORT, "first")
        self.review(2, REPORT, "second")
        for report, db_path in ((REPORT, self.path), ("unmatched", self.path), (REPORT, self.root / "missing"),
                                (REPORT, self.root)):
            with self.subTest(report=report, path=db_path), patch.dict(os.environ, {"T3_STATE_DB": str(db_path)}):
                row = self.verdict(report)
                self.assertTrue(all(key in row and row[key] is None
                                    for key in ("reviewer_model", "reviewer_effort", "base_sha")))
