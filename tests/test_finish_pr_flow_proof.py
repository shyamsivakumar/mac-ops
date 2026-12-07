"""Finish PRs keep flowing (Coordinator, 2026-12-06).

1. A partial merge moves a still-open ticket to stage:todo, not stage:backlog, so its finish PR is gated.
2. `ticket set owner/repo#n --stage todo` replaces the stage labels for the Coordinator.
3. The supervisor settles a PR resend whose fixer thread is gone instead of retrying it every pass.
"""
import os
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.test_check_proof import BIN, load

REPO = "shyamsivakumar/alpha-agent"


class FinishPrFlow(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        (root / "tickets.json").write_text('{"repos": {"%s": {"key": "AT", "projectId": "p"}}}' % REPO)
        stack.enter_context(patch.dict(os.environ, COORDQ_DIR=str(root), COORD_JOURNAL_DIR=str(root / "j"),
                                       COORDQ_TICKETS_CONFIG=str(root / "tickets.json"), COORD_INBOX_HOOK="off"))
        self.ticket = load(BIN / "ticket", "ticket_finish_pr_flow")

    def test_ticket_set_stage_replaces_stage_labels(self):
        edits = []
        with patch.object(self.ticket, "gh_json", return_value={"labels": [{"name": "stage:backlog"}, {"name": "type:standard"}]}), \
             patch.object(self.ticket, "gh", side_effect=lambda argv: edits.append(argv)), redirect_stdout(StringIO()) as out:
            self.ticket.cmd_set(SimpleNamespace(ref=f"{REPO}#749", stage="todo"))
        self.assertEqual(edits, [["issue", "edit", "749", "-R", REPO, "--add-label", "stage:todo", "--remove-label", "stage:backlog"]])
        self.assertIn("stage:backlog -> stage:todo", out.getvalue())

    def test_partial_merge_returns_open_ticket_to_todo(self):
        source = (BIN / "ticket").read_text()
        self.assertNotIn('swap_stage(repo, number, staged[0], "stage:backlog")', source)
        self.assertIn('swap_stage(repo, number, staged[0], "stage:todo")', source)

    def test_supervisor_settles_pr_resend_without_thread(self):
        sys.path.insert(0, str(BIN))
        import supervisor
        source = Path(supervisor.__file__).read_text()
        self.assertIn('return "resend_no_thread"', source)
        self.assertIn('recorded_events = (action, "resend_no_thread") if row.get("pr")', source)


if __name__ == "__main__":
    unittest.main()
