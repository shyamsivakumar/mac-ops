import json
import subprocess
import unittest
from unittest.mock import patch

from tests.test_gatekeep_backstop_reviewer import load_coordq


class ReviewerMergeTests(unittest.TestCase):
    def setUp(self):
        self.q = load_coordq()
        self.repo = "shyamsivakumar/mo1620-fixture"
        self.head = "a" * 40

    def test_review_requests_supervision_and_hands_merge_to_launcher(self):
        args = self.q.gate_args({"key": "T", "projectId": "fixture"}, self.repo, 1, 2,
                               self.head, False, {})
        from gate_policy import brief_merger
        self.assertEqual(args["runtimeMode"], "approval-required")
        self.assertEqual(brief_merger(args["message"]), "launcher-merges")
        self.assertIn("Do not merge, close or fast-forward main. The launcher owns the merge.", args["message"])
        self.assertNotIn("run `gh pr merge", args["message"])

    def test_launcher_requires_current_pass_and_green_checks(self):
        h, repo = self.head, self.repo
        receipts = {f"gate:{repo}#2:{h}": "reviewer", "brief:reviewer": "launcher-merges", "base:reviewer": "main"}
        scenarios = (
            (h, h, ["success", "success"], True),
            ("b" * 40, h, ["success"], False),
            (h, "b" * 40, ["success"], False),
            (h, h, ["success", "pending"], False),
            (h, h, [], False),
            (None, h, ["success"], False),
        )
        for reviewed, current, statuses, merged in scenarios:
            with self.subTest(reviewed=reviewed, current=current, statuses=statuses):
                report = f"CHECK: PASS {reviewed}\nPROVIDES: PASS {reviewed}\nVERDICT: PASS"
                reply = {"thread": {"threadId": "reviewer", "status": "completed", "latestRunId": "run"},
                         "items": [{"type": "assistant_message", "runId": "run", "text": report}]}
                pr = {"author": {"login": "dev"}, "headRefOid": current, "baseRefName": "main", "state": "OPEN",
                      "isDraft": False, "labels": [], "body": "",
                      "statusCheckRollup": [{"state": state.upper()} for state in statuses]}
                with patch.object(self.q, "load_receipts", return_value=receipts), \
                     patch.object(self.q, "kill_switch_on", return_value=False), \
                     patch.object(self.q, "dispatch_stopped", return_value=False), \
                     patch.object(self.q, "t3_call", return_value=(0, json.dumps(reply))), \
                     patch.object(self.q.gh_gateway, "read_json", return_value=pr), \
                     patch.object(self.q.gh_gateway, "run", return_value=subprocess.CompletedProcess([], 0, '{"merged": true, "sha": "fixture-merge"}')) as write:
                    self.assertEqual(self.q.launcher_merge(repo, 2, h), "merged fixture-merge" if merged else None)
                if merged:
                    write.assert_called_once_with(["gh", "api", "--method", "PUT", f"repos/{repo}/pulls/2/merge",
                                                   "-f", f"sha={h}", "-f", "merge_method=squash"], timeout=40)
                else:
                    write.assert_not_called()
