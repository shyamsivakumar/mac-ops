"""A Coordinator keep-fixing comment lifts the round cap on the explicit gate path (ticket gate / coordq gate).

Regression 2026-12-06: alpha-agent #770 and #773 were refused at the 3-round cap after the Coordinator posted
"keep fixing"; only gatekeep's --pr path read escalation comments.
"""
import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

from tests.test_gatekeep_backstop_reviewer import load_coordq

REPO, PR, HEAD = "shyamsivakumar/alpha-agent", 770, "c" * 40
PULL = {"number": PR, "labels": [], "base": {"ref": "main"}, "head": {"sha": HEAD}}


def comment(cid, body, login="me"):
    return {"id": cid, "user": {"login": login}, "body": body}


class KeepFixingCommentExplicitGate(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        (root / "tickets.json").write_text("{}")
        stack.enter_context(patch.dict(os.environ, COORDQ_DIR=str(root), COORD_JOURNAL_DIR=str(root / "journal"),
                                       COORDQ_TICKETS_CONFIG=str(root / "tickets.json"), COORD_INBOX_HOOK="off"))
        self.q = load_coordq()

    def refusal(self, count, comments):
        with patch.object(self.q.gate_rounds, "failed_reviews", return_value=(count, "b" * 40)), \
                patch.multiple(self.q, read_live_login=Mock(return_value="me"),
                               read_pr_comments=Mock(return_value=comments),
                               _auto_round_cap_allowed=Mock(return_value=False)):
            return self.q._explicit_round_cap_refusal(REPO, PR, HEAD, pr=dict(PULL), rounds={})

    def test_escalation_comment_allows_one_more_round_per_comment(self):
        note = "Coordinator escalation decision: keep fixing."
        self.assertIn("gate cap", self.refusal(3, []))
        self.assertIsNone(self.refusal(3, [comment(1, note)]))
        self.assertIn("gate cap", self.refusal(4, [comment(1, note)]))
        self.assertIsNone(self.refusal(4, [comment(1, note), comment(2, note)]))

    def test_other_authors_and_loose_text_do_not_lift_the_cap(self):
        self.assertIn("gate cap", self.refusal(3, [comment(1, "Coordinator escalation decision: keep fixing.", "someone")]))
        self.assertIn("gate cap", self.refusal(3, [comment(1, "maybe keep fixing?")]))

    def test_label_still_waives(self):
        with patch.object(self.q.gate_rounds, "failed_reviews", return_value=(5, "b" * 40)):
            pr = {**PULL, "labels": [{"name": "gate:keep-fixing"}]}
            self.assertIsNone(self.q._explicit_round_cap_refusal(REPO, PR, HEAD, pr=pr, rounds={}))


if __name__ == "__main__":
    unittest.main()
