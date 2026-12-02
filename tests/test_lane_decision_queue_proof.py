import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "coordinator" / folder) for folder in ("overnight", "bin")]

import decision_queue
import lane_driver as lane
from selftest import load_runner

REPO = "shyamsivakumar/alpha-agent"
HEAD = "a" * 40
NEXT_HEAD = "b" * 40
MANUAL = "manual-merge-AT-637"
CLOSED = "closed-not-planned-AT-637"


class LaneDecisionQueueProof(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.board = self.root / "decisions.json"
        self.queue = self.root / "decision-queue.json"
        self.board.write_text('{"items": []}')
        stack.enter_context(patch.dict(os.environ, {
            "COORD_JOURNAL_DIR": str(self.root / "journal"),
            "COORD_DECISION_QUEUE": str(self.queue),
            "COORDINATOR_OWNER_BOARD": str(self.root / "owner.json"),
            "COORD_INBOX_HOOK": "off",
        }))
        for key, value in {
            "DECISIONS_PATH": str(self.board), "CFG": {REPO: {"key": "AT"}}, "DRY": False,
            "publish_decision": lane.publish_decision, "withdraw_decision": lane.withdraw_decision,
        }.items():
            stack.enter_context(patch.object(lane, key, value))
        load_runner().wire_lane_decisions(lane)

    def board_items(self):
        return json.loads(self.board.read_text())["items"]

    def queue_items(self):
        return json.loads(self.queue.read_text())["items"] if self.queue.exists() else {}

    def closed_pass(self, head, ledger):
        pr = {"number": 637, "state": "OPEN", "headRefOid": head, "body": "Refs #19"}
        snapshot = {"repos": {REPO: {"prs": [pr], "issues": []}}}
        with patch.object(lane, "LANE_REPOS", (REPO,)), \
             patch.object(lane, "SNAPSHOT", snapshot), \
             patch.object(lane, "pr_action_skip", return_value=(pr, None)), \
             patch.object(lane, "builder_thread", return_value=("19", None)), \
             patch.object(lane, "closed_ticket_reason", return_value="not_planned"), \
             patch.object(lane, "merge_passed_pr") as merge:
            self.assertIn("no merge", lane.act_on_pr(REPO, 637, ledger))
            merge.assert_not_called()

    def test_pending_manual_hold_is_enqueued_once_across_heads(self):
        lane.manual_merge_ask(REPO, 637, HEAD, label="merge:shyam-review")
        first = self.queue_items()[MANUAL]
        lane.manual_merge_ask(REPO, 637, NEXT_HEAD, label="merge:shyam-review")
        self.assertEqual(self.queue_items(), {MANUAL: first})
        self.assertEqual(first["default"], "hold")
        self.assertGreater(first["deadline"], first["enqueued_at"])
        self.assertIn(HEAD, first["title"])
        self.assertEqual(self.board_items(), [])
        queued = [r for r in lane.journal.recent_rows() if r["event"] == "decision_queued"]
        self.assertEqual(len(queued), 1)

    def test_answer_between_passes_stays_answered(self):
        self.closed_pass(HEAD, {})
        self.assertEqual(list(self.queue_items()), [CLOSED])
        lane.journal.record_decision(CLOSED, "Done", "shyam", "proof")
        self.closed_pass(NEXT_HEAD, {})
        self.closed_pass(NEXT_HEAD, {})
        self.assertEqual(self.queue_items(), {})
        self.assertEqual(self.board_items(), [])
        self.assertEqual(lane.journal.latest_decision(CLOSED)["answer"], "Done")

    def test_answer_during_enqueue_wins_over_queue_write(self):
        load = decision_queue._load

        def answer_then_load(path):
            lane.journal.record_decision(MANUAL, "Done", "shyam", "proof")
            return load(path)

        with patch.object(decision_queue, "_load", side_effect=answer_then_load):
            lane.manual_merge_ask(REPO, 637, HEAD)
        self.assertFalse(self.queue.exists())
        self.assertEqual(self.board_items(), [])

    def test_legacy_and_archived_answers_suppress_new_asks(self):
        lane.journal.emit("decision_answered", "coordq", item=CLOSED)
        self.closed_pass(HEAD, {})
        archived = self.root / "journal" / "events-2000-01.jsonl"
        archived.write_text(json.dumps({
            "event": "decision", "ts": 946684800,
            "data": {"subject": MANUAL, "answer": "Done", "by": "shyam", "source": "proof"},
        }) + "\n")
        lane.manual_merge_ask(REPO, 637, HEAD)
        self.assertFalse(self.queue.exists())
        self.assertEqual(self.board_items(), [])

    def test_failed_queue_preserves_original_card_and_logs_fallback(self):
        self.queue.mkdir()
        with contextlib.redirect_stderr(io.StringIO()) as log:
            lane.manual_merge_ask(REPO, 637, HEAD)
        self.assertEqual([card["id"] for card in self.board_items()], [MANUAL])
        self.assertIn(HEAD, self.board_items()[0]["why"])
        self.assertIn("raised legacy card", log.getvalue())
        self.assertEqual(sum(r["event"] == "decision_queue_fallback" for r in lane.journal.recent_rows()), 1)
        self.queue.rmdir()
        lane.manual_merge_ask(REPO, 637, HEAD)
        self.assertEqual(list(self.queue_items()), [MANUAL])
        self.assertEqual(self.board_items(), [])

    def test_settled_ask_is_withdrawn_without_creating_an_answer(self):
        lane.manual_merge_ask(REPO, 637, HEAD)
        self.assertIn(MANUAL, self.queue_items())
        self.assertEqual(lane.withdraw_decision(MANUAL), "wrote")
        self.assertEqual(self.queue_items(), {})
        self.assertIsNone(lane.journal.latest_decision(MANUAL))

    def test_multiple_asks_share_batch_and_expire_to_safe_defaults(self):
        lane.manual_merge_ask(REPO, 637, HEAD)
        for category in ("permissions", "spend"):
            lane.publish_decision({"id": category, "category": category,
                                   "options": [{"label": "allow"}, {"label": "deny"}]})
        batch = decision_queue.batch_message()
        self.assertIn("Pending irreversible decisions (3)", batch)
        self.assertEqual(batch.count("options: allow / deny"), 2)
        due = max(item["deadline"] for item in self.queue_items().values())
        expired = decision_queue.expire(now=due + 1)
        self.assertEqual({item["subject"]: item["answer"] for item in expired},
                         {MANUAL: "hold", "permissions": "deny", "spend": "deny"})
        lane.manual_merge_ask(REPO, 637, NEXT_HEAD)
        self.assertEqual(self.queue_items(), {})
        self.assertEqual(self.board_items(), [])

    def test_bad_input_reversible_card_and_dry_run_write_nothing(self):
        with contextlib.redirect_stderr(io.StringIO()) as log:
            self.assertEqual(lane.publish_decision({"id": None}), "failed")
        self.assertIn("valid id", log.getvalue())
        self.assertEqual(lane.publish_decision({"id": "merge-pass-stuck-AT-637"}), "skipped")
        with patch.object(lane, "DRY", True):
            lane.manual_merge_ask(REPO, 637, HEAD)
        self.assertFalse(self.queue.exists())
        self.assertEqual(self.board_items(), [])


if __name__ == "__main__":
    unittest.main()
