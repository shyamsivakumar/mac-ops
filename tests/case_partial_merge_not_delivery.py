"""A merged PR that says `Partial: yes` is not delivery: the ticket's remaining scope can still start
(alpha-agent#433 after partial #670, 2026-12-03)."""
import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.test_ticket_text_blockers import REPO, stub_pull_files, ticket

BODY = "Refs #433\nPartial: yes\n\n## Left for later\n- the rest\n"


class PartialMergeIsNotDelivery(unittest.TestCase):
    def setUp(self):
        saved = ticket.gh_json
        self.addCleanup(lambda: setattr(ticket, "gh_json", saved))
        stub_pull_files(self)

    def pulls(self, body, title=""):
        source = {"number": 670, "pull_request": {}, "repository": {"full_name": REPO}, "body": body, "title": title}
        pull = {"state": "closed", "merged": True, "merged_at": "2026-12-03T07:00:41Z",
                "created_at": "2026-12-02T10:00:00Z", "changed_files": 3, "body": body, "title": title}
        ticket.gh_json = lambda args: [{"event": "cross-referenced", "source": {"issue": source}}] if "timeline" in args[-1] else pull

    def test_partial_merge_lets_the_rest_start(self):
        self.pulls(BODY)
        notices = []
        self.assertEqual(ticket.pull_guard_reasons(REPO, {"number": 433, "comments": []}, notices), [])
        self.assertIn("merged PR #670 says Partial: yes; not treated as delivery", notices)

    def test_title_partial_merge_lets_the_rest_start(self):
        self.pulls("Refs #433\n", title="AT-185 partial: wire first slice")
        notices = []
        self.assertEqual(ticket.pull_guard_reasons(REPO, {"number": 433, "comments": []}, notices), [])
        self.assertIn("merged PR #670 says Partial: yes; not treated as delivery", notices)

    def test_left_for_later_only_merge_lets_the_rest_start(self):
        self.pulls(BODY.replace("Partial: yes\n", ""))
        self.assertEqual(ticket.pull_guard_reasons(REPO, {"number": 433, "comments": []}), [])

    def test_full_merge_still_refuses(self):
        self.pulls("Refs #433\n")
        self.assertEqual(ticket.pull_guard_reasons(REPO, {"number": 433, "comments": []}), ["already merged via #670; close the issue"])
        self.pulls("Refs #433\n\n## Left for later\nNone.\n")
        self.assertEqual(ticket.pull_guard_reasons(REPO, {"number": 433, "comments": []}), ["already merged via #670; close the issue"])


class PartialCloseNeverClosesIssueTest(unittest.TestCase):
    def _run_close(self, pull, issue_state="OPEN", state_reason=None):
        head = pull["headRefOid"]
        pr_json_fields = []
        gh_calls = []

        def fake_gh_json(args, **kw):
            if args[:2] == ["pr", "view"]:
                pr_json_fields.append(args[args.index("--json") + 1])
                return pull
            if args[:2] == ["issue", "view"]:
                return {"state": issue_state, "stateReason": state_reason,
                        "labels": [{"name": "stage:started"}], "comments": []}
            raise AssertionError(f"unexpected gh_json: {args}")

        def fake_gh(args, **kw):
            gh_calls.append(args)
            return ""

        with tempfile.TemporaryDirectory() as tmp:
            board = Path(tmp) / "decisions.json"
            board.write_text('{"items": []}\n')
            env = {
                "COORDINATOR_DECISIONS": str(board),
                "COORDINATOR_OWNER_BOARD": str(Path(tmp) / "mac-ops-owner.json"),
                "COORD_JOURNAL_DIR": str(Path(tmp) / "journal"),
            }
            args = SimpleNamespace(ref="shyamsivakumar/alpha-agent#709", pr=710, head=head, gate_thread="g1")
            with patch.dict(os.environ, env, clear=False), \
                 patch.object(ticket, "CACHE_DIR", tmp), \
                 patch.object(ticket, "gh_json", side_effect=fake_gh_json), \
                 patch.object(ticket, "gh", side_effect=fake_gh), \
                 patch.object(ticket, "swap_stage", return_value=None), \
                 patch.object(ticket, "t3_call", side_effect=AssertionError("partial PR should not read gate thread")), \
                 contextlib.redirect_stdout(io.StringIO()):
                ticket.cmd_close(args)
        return pr_json_fields, gh_calls

    def test_cmd_close_keeps_issue_open_for_all_partial_markers_and_reopens_completed(self):
        head = "a" * 40
        base = {"state": "MERGED", "headRefOid": head, "mergeCommit": {"oid": "b" * 40}, "baseRefName": "main"}
        cases = [
            ("title_partial_710_709", "AT-185 partial: parser slice", "Refs #709\n", "OPEN", None, False),
            ("body_partial_yes", "AT-185 slice", "Refs #709\nPartial: yes\n\n## Left for later\n- rest", "OPEN", None, False),
            ("body_partial_word", "AT-185 slice", "Refs #709\nPartial. Adds parser.\n\n## Left for later\n- veto", "OPEN", None, False),
            ("left_for_later_only", "AT-185 slice", "Refs #709\n\n## Left for later\n- wire live order path", "OPEN", None, False),
            ("closes_keyword_reopens_completed", "AT-185 partial: first slice", "Closes #709\n", "CLOSED", "COMPLETED", True),
            ("fixes_keyword_reopens_completed", "AT-185 slice", "Fixes #709\n\n## Left for later\n- remaining exit guard", "CLOSED", "COMPLETED", True),
            ("resolves_keyword_reopens_completed", "AT-185 slice", "Resolves #709\nPartial: yes\n", "CLOSED", "COMPLETED", True),
        ]
        for name, title, body, state, reason, expect_reopen in cases:
            with self.subTest(case=name):
                fields, calls = self._run_close({**base, "title": title, "body": body}, state, reason)
                self.assertIn("title", fields[0].split(","))
                self.assertFalse(any(c[:2] == ["issue", "close"] for c in calls), f"{name} closed the issue!")
                self.assertTrue(any(c[:2] == ["issue", "comment"] for c in calls))
                self.assertEqual(any(c[:2] == ["issue", "reopen"] for c in calls), expect_reopen)

    def test_empty_or_fenced_left_for_later_is_not_partial(self):
        for body in (
            "Refs #709\n\n## Left for later\nNone.\n",
            "Refs #709\n\n## Left for later\n- N/A\n",
            "Refs #709\n\n```\n## Left for later\n- example\n```\n",
        ):
            self.assertIsNone(ticket.partial_close_left(body, "AT-185 complete fix"))
        self.assertEqual(
            ticket.partial_close_left("Refs #709\n\n## Left for later\n- wire live execution", "AT-185 slice"),
            "- wire live execution",
        )

    def test_fenced_or_quoted_closes_does_not_link_partial_pr(self):
        head = "a" * 40
        for body in (
            "Partial: yes\n\n```md\nCloses #709\n```\n",
            "Partial: yes\n\n> Closes #709\n",
        ):
            pull = {"state": "MERGED", "headRefOid": head, "title": "AT-185 partial", "body": body,
                    "mergeCommit": {"oid": "b" * 40}, "baseRefName": "main"}
            with self.assertRaises(ticket.Refuse):
                self._run_close(pull)

    def test_missing_or_malformed_pr_metadata_refuses_with_pr_number(self):
        head = "a" * 40
        base = {"state": "MERGED", "headRefOid": head, "mergeCommit": {"oid": "b" * 40}, "baseRefName": "main"}
        for bad in (
            {**base, "title": None, "body": "Refs #709"},
            {**base, "title": "ok"},
            {**base, "title": 123, "body": "Refs #709"},
            {**base, "title": "ok", "body": ["bad"]},
        ):
            with self.assertRaises(ticket.Refuse) as cm:
                self._run_close(bad)
            self.assertIn("#710", str(cm.exception))
        # Explicitly null body is allowed when title carries metadata and body is validated as empty.
        self.assertEqual(ticket._validated_pr_text({"title": "AT partial", "body": None}, 710), ("", "AT partial"))

    def test_gate_partial_state_uses_left_for_later_classifier(self):
        files = [{"filename": "bot1/a.py", "additions": 220, "deletions": 0, "patch": "\n".join(f"+x{i}" for i in range(220))}]
        body = "Refs #709\n\n## Left for later\n- wire live execution\n"
        self.assertTrue(ticket.gate_partial_state(body, lambda: files, "AT-185 slice"))
        self.assertIsNone(ticket.gate_partial_state("Refs #709\n\n## Left for later\nNone.\n", lambda: files, "AT-185 slice"))

    def test_keep_open_partial_retry_reconciles_reopen_and_missing_journal_without_duplicating_comment(self):
        gh_calls = []
        head = "a" * 40
        merge = "b" * 40
        marker = "<!-- partial-merged #710 -->"

        def fake_gh_json(args, **kw):
            return {"state": "CLOSED", "stateReason": "COMPLETED",
                    "labels": [{"name": "stage:started"}], "comments": [{"body": f"Prior\n{marker}"}]}

        with tempfile.TemporaryDirectory() as tmp:
            board = Path(tmp) / "decisions.json"
            board.write_text('{"items": []}\n')
            jdir = Path(tmp) / "journal"
            env = {
                "COORDINATOR_DECISIONS": str(board),
                "COORDINATOR_OWNER_BOARD": str(Path(tmp) / "mac-ops-owner.json"),
                "COORD_JOURNAL_DIR": str(jdir),
            }
            with patch.dict(os.environ, env, clear=False), \
                 patch.object(ticket, "gh_json", side_effect=fake_gh_json), \
                 patch.object(ticket, "gh", side_effect=lambda args, **kw: gh_calls.append(args) or ""), \
                 patch.object(ticket, "swap_stage", return_value=None), \
                 contextlib.redirect_stdout(io.StringIO()):
                ticket.keep_open_partial("shyamsivakumar/alpha-agent", 709, 710, head, merge, "- remaining")
                ticket.keep_open_partial("shyamsivakumar/alpha-agent", 709, 710, head, merge, "- remaining")
            self.assertTrue(any(c[:2] == ["issue", "reopen"] for c in gh_calls))
            self.assertFalse(any(c[:2] == ["issue", "comment"] for c in gh_calls))
            rows = [line for p in jdir.glob("*.jsonl") for line in p.read_text().splitlines() if "partial_merged" in line]
            self.assertEqual(len(rows), 1)
            # Replaying after both marker and journal exist must NOT reopen an issue later closed by a full PR.
            gh_calls.clear()
            with patch.dict(os.environ, env, clear=False), \
                 patch.object(ticket, "gh_json", side_effect=fake_gh_json), \
                 patch.object(ticket, "gh", side_effect=lambda args, **kw: gh_calls.append(args) or ""), \
                 contextlib.redirect_stdout(io.StringIO()):
                ticket.keep_open_partial("shyamsivakumar/alpha-agent", 709, 710, head, merge, "- remaining")
            self.assertEqual(gh_calls, [])

    def test_prereview_edge_cases_quoted_refs_depth_and_merge_commit(self):
        head = "a" * 40
        for body in ("Partial: yes\n\n> Refs #709\n", "Partial: yes\n\nSee `Refs #709`.\n"):
            pull = {"state": "MERGED", "headRefOid": head, "title": "AT-185 partial", "body": body,
                    "mergeCommit": {"oid": "b" * 40}, "baseRefName": "main"}
            with self.assertRaises(ticket.Refuse):
                self._run_close(pull)
        for bad_mc in ("not-a-dict", {"oid": "not-a-sha!"}, {"oid": ""}):
            pull = {"state": "MERGED", "headRefOid": head, "title": "AT-185 partial", "body": "Refs #709\nPartial: yes\n",
                    "mergeCommit": bad_mc, "baseRefName": "main"}
            with self.assertRaises(ticket.Refuse):
                self._run_close(pull)
        self.assertIsNone(ticket.partial_close_left("Refs #709\n\n### Left for later\nNone.\n\n### Tests\n- ran\n", "AT-185"))
        self.assertEqual(
            ticket.partial_close_left("Refs #709\n\n## Left for later\nNone.\n\n## Left for later\n- wire live\n", "AT-185"),
            "- wire live",
        )
        with tempfile.TemporaryDirectory() as tmp:
            jdir = Path(tmp)
            (jdir / "2026-12-05.jsonl").write_text("null\n123\nnot-json\n")
            with patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(jdir)}, clear=False):
                self.assertFalse(ticket._has_partial_journal("shyamsivakumar/alpha-agent", 709, 710, head))


if __name__ == "__main__":
    unittest.main()
