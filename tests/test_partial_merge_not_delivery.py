"""A merged PR that says `Partial: yes` is not delivery: the ticket's remaining scope can still start
(alpha-agent#433 after partial #670, 2026-12-03)."""
import unittest
from tests.test_ticket_text_blockers import REPO, stub_pull_files, ticket

BODY = "Refs #433\nPartial: yes\n\n## Left for later\n- the rest\n"


class PartialMergeIsNotDelivery(unittest.TestCase):
    def setUp(self):
        saved = ticket.gh_json
        self.addCleanup(lambda: setattr(ticket, "gh_json", saved))
        stub_pull_files(self)

    def pulls(self, body):
        source = {"number": 670, "pull_request": {}, "repository": {"full_name": REPO}, "body": body}
        pull = {"state": "closed", "merged": True, "merged_at": "2026-12-03T07:00:41Z",
                "created_at": "2026-12-02T10:00:00Z", "changed_files": 3, "body": body}
        ticket.gh_json = lambda args: [{"event": "cross-referenced", "source": {"issue": source}}] if "timeline" in args[-1] else pull

    def test_partial_merge_lets_the_rest_start(self):
        self.pulls(BODY)
        notices = []
        self.assertEqual(ticket.pull_guard_reasons(REPO, {"number": 433, "comments": []}, notices), [])
        self.assertIn("merged PR #670 says Partial: yes; not treated as delivery", notices)

    def test_full_merge_still_refuses(self):
        self.pulls(BODY.replace("Partial: yes\n", ""))
        self.assertEqual(ticket.pull_guard_reasons(REPO, {"number": 433, "comments": []}), ["already merged via #670; close the issue"])


if __name__ == "__main__":
    unittest.main()
