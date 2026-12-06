"""One repo whose open pull requests cannot be listed is skipped; the other repos are still gated.

Tick alert 2026-12-06 15:50Z: one transient GitHub failure on
repos/shyamsivakumar/openscan/pulls stopped gatekeep for every repo.
"""
import json
import os
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from tests.test_gatekeep_backstop_reviewer import load_coordq

BAD, GOOD = "shyamsivakumar/openscan", "shyamsivakumar/mac-ops"


class GatekeepSkipsUnreadableRepo(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        (root / "tickets.json").write_text("{}")
        stack.enter_context(patch.dict(os.environ, COORDQ_DIR=str(root), COORD_JOURNAL_DIR=str(root / "journal"),
                                       COORDQ_TICKETS_CONFIG=str(root / "tickets.json"), COORD_INBOX_HOOK="off"))
        self.q = load_coordq()

    def test_failed_listing_of_one_repo_does_not_stop_the_pass(self):
        seen = []

        def listing(argv, **_):
            endpoint = argv[-1]
            if BAD in endpoint:
                raise RuntimeError(f"GitHub request failed: {endpoint}")
            seen.append(endpoint)
            return json.dumps([[]])

        settings = {"key": "X", "projectId": "p"}
        err = StringIO()
        with patch.multiple(self.q, load=Mock(return_value={}), load_receipts=Mock(return_value={})), \
                patch.object(self.q.gh_gateway, "cached", side_effect=listing), redirect_stderr(err):
            events = list(self.q.gate_candidates({"repos": {BAD: settings, GOOD: settings}, "receiptOnly": True}))
        self.assertEqual(events, [])
        self.assertTrue(any(GOOD in e for e in seen), seen)
        self.assertIn(f"defer {BAD}: open pull requests unreadable", err.getvalue())


if __name__ == "__main__":
    unittest.main()
