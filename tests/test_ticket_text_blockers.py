"""Tests for the text blocker checks in the ticket CLI.

The CLI is a script without a .py suffix, so it is loaded by path.
"""
import contextlib
import importlib.util
import io
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def load_ticket():
    path = ROOT / "coordinator" / "bin" / "ticket"
    loader = SourceFileLoader("ticket_cli", str(path))
    spec = importlib.util.spec_from_loader("ticket_cli", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


ticket = load_ticket()

CFG = {"repos": {"shyamsivakumar/strategy-replay-workbench": {"key": "SRW"}},
       "template": ["Goal and why", "Blocked by", "Acceptance and proof"]}
REPO = "shyamsivakumar/strategy-replay-workbench"


def issue(body, comments=None):
    return {"body": body, "comments": comments or []}


class BodySectionTest(unittest.TestCase):
    def test_section_stops_at_the_next_heading(self):
        body = "## Blocked by\nSRW-1018 (#806).\n\n## Acceptance and proof\nnot a blocker\n"
        self.assertEqual(ticket.body_section(body, "Blocked by"), "SRW-1018 (#806).")

    def test_none_section_passes(self):
        self.assertEqual(ticket.section_blocker_reasons(CFG, REPO, issue("## Blocked by\nNone.\n")), [])

    def test_absent_section_is_none(self):
        preserved = ("## Scope and non-goals\n<details><summary>Preserved original contract</summary>\n\n"
                     "Blocked by: #49, #51, #52\n\n</details>\n")
        cases = [
            ("missing_section_is_none", ticket.body_section, ("## Goal and why\nx\n", "Blocked by")),
            ("preserved_contract_is_not_the_section", ticket.blocked_by_section, (CFG, preserved)),
        ]
        for case, function, args in cases:
            with self.subTest(case=case):
                self.assertIsNone(function(*args))

    def test_blocked_by_section_is_read(self):
        cases = [
            ("labelled_section_is_read", "Blocked by: SRW-1018 (#806).\n", "SRW-1018 (#806)."),
            ("bold_labelled_section_is_read", "**Blocked by**: None.\n", "None."),
            ("labelled_section_is_read_when_there_is_no_heading",
             "Goal and why: x\nBlocked by: SRW-1018 (#806).\nAcceptance: y\n", "SRW-1018 (#806)."),
            ("a_list_under_a_labelled_section_is_read",
             "Goal and why: x\nBlocked by:\n- SRW-1018 (#806)\nAcceptance: y\n", "- SRW-1018 (#806)"),
            ("a_blank_line_before_a_list_is_read",
             "Goal and why: x\nBlocked by:\n\n- SRW-1018 (#806)\nAcceptance: y\n", "- SRW-1018 (#806)"),
            ("a_blank_line_before_the_next_section_ends_the_list",
             "Goal and why: x\nBlocked by: SRW-1018 (#806).\n\nAcceptance: y\n", "SRW-1018 (#806)."),
            ("the_first_marker_wins_like_the_template_check",
             "Blocked by: SRW-1018 (#806).\n\n## Blocked by\nSRW-789 (#490).\n", "SRW-1018 (#806)."),
        ]
        for case, body, expected in cases:
            with self.subTest(case=case):
                self.assertEqual(ticket.blocked_by_section(CFG, body), expected)

    def test_template_check_and_blocker_check_read_the_same_section(self):
        cases = [
            ("the_section_is_the_one_the_template_check_reads",
             "Goal and why: x\nBlocked by: SRW-1018 (#806).\nAcceptance: y\n", "SRW-1018 (#806)."),
            ("the_template_check_reads_a_preserved_contract_and_the_blocker_check_does_not",
             "## Goal and why\nx\n\n## Blocked by\n<details><summary>Preserved original contract</summary>\n\n"
             "Blocked by: #49, #51, #52\n\n</details>\n", ""),
        ]
        for case, body, expected in cases:
            with self.subTest(case=case):
                self.assertEqual(ticket.template_status(CFG, body)["Blocked by"], "ok")
                self.assertEqual(ticket.blocked_by_section(CFG, body), expected)


class ApprovalSentenceTest(unittest.TestCase):
    def test_which_sentences_require_approval(self):
        caught = [
            ("design_review_sentence_is_caught",
             "Build only after the separate Opus design review the design document requires."),
        ]
        not_caught = [
            ("sentence_without_a_keyword_is_not_caught", "Start only after the remaining work has merged."),
            ("approval_word_alone_is_not_caught", "No build starts before approval."),
        ]
        for case, sentence in caught:
            with self.subTest(case=case):
                self.assertTrue(ticket.requires_approval(sentence))
        for case, sentence in not_caught:
            with self.subTest(case=case):
                self.assertFalse(ticket.requires_approval(sentence))

    def test_gate_boilerplate_is_not_a_trigger(self):
        body = "## Gate\nFinal line exactly `VERDICT: PASS` or `VERDICT: FAIL`.\n"
        self.assertEqual(ticket.body_sentences(body), ["Final line exactly `VERDICT: PASS` or `VERDICT: FAIL`."])
        self.assertEqual(ticket.approval_reasons(CFG, REPO, issue(body)), [])

    def test_refusal_names_the_sentence(self):
        cases = [
            ("refusal_names_the_sentence",
             "## Data/secrets and stop conditions\n"
             "Build only after the separate Opus design review the design document requires.\n",
             ("requires an approval before building", "Build only after the separate Opus design review")),
            ("gate_boilerplate_is_not_a_verdict",
             "## Goal\nx\n\n## Gate\nFinal line exactly `VERDICT: PASS` or `VERDICT: FAIL`.\n\n"
             "## Data\nBuild only after the separate Opus design review.\n",
             ("Build only after the separate Opus design review",)),
        ]
        for case, body, fragments in cases:
            with self.subTest(case=case):
                reasons = ticket.approval_reasons(CFG, REPO, issue(body))
                self.assertEqual(len(reasons), 1)
                for fragment in fragments:
                    self.assertIn(fragment, reasons[0])

    def test_recorded_verdict_clears_the_refusal(self):
        body = "## Data/secrets and stop conditions\nBuild only after the separate Opus design review.\n"
        comments = [{"body": "Opus reviewed it. VERDICT: PASS", "url": "https://github.com/o/r/issues/1#issuecomment-2"}]
        self.assertEqual(ticket.approval_reasons(CFG, REPO, issue(body, comments)), [])


class SectionBlockerTest(unittest.TestCase):
    SCOPE_CFG = dict(CFG, template=CFG["template"] + ["Scope and non-goals"])

    def setUp(self):
        self.reset_lookups()
        saved_state = ticket.reference_state
        saved_key = ticket.resolve_key_issue
        self.addCleanup(lambda: setattr(ticket, "reference_state", saved_state))
        self.addCleanup(lambda: setattr(ticket, "resolve_key_issue", saved_key))
        ticket.reference_state = lambda repo, number: self.states.get((repo, number))
        ticket.resolve_key_issue = lambda repo, key, number: self.keys.get((repo, key, number))

    def reset_lookups(self):
        self.states = {("shyamsivakumar/strategy-replay-workbench", 806): "open",
                       ("shyamsivakumar/strategy-replay-workbench", 816): "open",
                       ("shyamsivakumar/strategy-replay-workbench", 898): "merged",
                       ("shyamsivakumar/strategy-replay-workbench", 490): "open"}
        self.keys = {("shyamsivakumar/strategy-replay-workbench", "SRW", "1018"): 806,
                     ("shyamsivakumar/strategy-replay-workbench", "SRW", "789"): 490}
        ticket.REF_STATE.clear()
        ticket.KEY_ISSUE.clear()
        ticket.COMMENT_TEXT.clear()

    def test_section_blocker_reasons(self):
        requires_heading = "## Blocked by\nNone.\n\n## Requires\n#816 must land.\n\n## Scope and non-goals\nA re-cut of #490.\n"
        requires_line = "**Requires:** #816 must land.\n\n**Scope and non-goals:** A re-cut of #490.\n"
        unmerged_816 = {(REPO, 816): "unmerged"}
        cases = [
            ("open_key_reference_is_named_with_its_number", CFG,
             "## Blocked by\nSRW-1018 (#806, still open).\n",
             ["SRW-1018 (#806) is still open"], {}, {}),
            ("a_closed_pull_request_cited_in_scope_does_not_block", self.SCOPE_CFG,
             "**Blocked by:** #898 is merged. No open predecessor.\n\n**Scope and non-goals:** A re-cut of #816.\n",
             [], unmerged_816, {}),
            ("a_closed_pull_request_in_requires_still_refuses_heading", self.SCOPE_CFG,
             requires_heading, [f"{REPO}#816 is not merged"], unmerged_816, {}),
            ("a_closed_pull_request_in_requires_still_refuses_line", self.SCOPE_CFG,
             requires_line, [f"{REPO}#816 is not merged"], unmerged_816, {}),
            ("merged_pull_request_passes", CFG, "## Blocked by\nB1 #898 is complete.\n", [], {}, {}),
            ("closed_reference_passes", CFG, "## Blocked by\nB1 #898 is complete.\n", [],
             {(REPO, 898): "closed"}, {}),
            ("foreign_keys_are_ignored", CFG, "## Blocked by\nPR-905 is merged and JIRA-12 is done.\n", [], {}, {}),
            ("closed_but_unmerged_pull_request_is_refused", CFG,
             "## Blocked by\nThe part 1 pull request #905 is closed.\n",
             [f"{REPO}#905 is not merged"], {(REPO, 905): "unmerged"}, {}),
            ("none_with_prose_passes", CFG,
             "## Blocked by\nNone. This is the frontier ticket and can start immediately.\n", [], {}, {}),
            ("labelled_section_names_an_open_key", CFG, "Blocked by: SRW-1018, SRW-1019.\n",
             ["SRW-1018 (#806) is still open", "SRW-1019 (#816) is still open"], {},
             {(REPO, "SRW", "1019"): 816}),
            ("labelled_none_passes", CFG, "Blocked by: none.\n", [], {}, {}),
            ("preserved_contract_does_not_block", CFG,
             "## Scope and non-goals\n<details><summary>Preserved contract</summary>\n\n"
             "Blocked by: #806\n\n</details>\n", [], {}, {}),
        ]
        for case, cfg, body, expected, states, keys in cases:
            with self.subTest(case=case):
                self.reset_lookups()
                self.states.update(states)
                self.keys.update(keys)
                self.assertEqual(ticket.section_blocker_reasons(cfg, REPO, issue(body)), expected)

    def test_unresolved_key_is_named(self):
        body = "## Blocked by\nSRW-4242 must merge first.\n"
        reasons = ticket.section_blocker_reasons(CFG, REPO, issue(body))
        self.assertEqual(len(reasons), 1)
        self.assertIn("SRW-4242", reasons[0])


class ResolveKeyIssueTest(unittest.TestCase):
    def setUp(self):
        ticket.KEY_ISSUE.clear()
        self.saved = ticket.gh_json
        self.titles = []
        self.addCleanup(lambda: setattr(ticket, "gh_json", self.saved))

    def fake(self, args):
        return {"items": [{"number": 900 + i, "title": title} for i, title in enumerate(self.titles)]}

    def resolve(self, titles, number):
        ticket.KEY_ISSUE.clear()
        self.titles = titles
        ticket.gh_json = self.fake
        return ticket.resolve_key_issue(REPO, "SRW", number)

    def test_title_resolves(self):
        cases = [
            ("middle_dot_title_resolves", "SRW-1119 · Hash-route tabs"),
            ("colon_title_resolves", "SRW-1119: Hash-route tabs"),
        ]
        for case, title in cases:
            with self.subTest(case=case):
                self.assertEqual(self.resolve([title], 1119), 900)

    def test_title_does_not_resolve(self):
        cases = [
            ("a_longer_number_does_not_resolve", "SRW-11190 · Something else"),
            ("another_ticket_does_not_resolve", "SRW-1118 · Something else"),
        ]
        for case, title in cases:
            with self.subTest(case=case):
                self.assertIsNone(self.resolve([title], 1119))

    def test_a_pull_request_does_not_resolve_a_key(self):
        self.titles = ["SRW-1119 part 1: a pull request"]
        ticket.gh_json = lambda args: {"items": [{"number": 905, "title": "SRW-1119 part 1: a pull request",
                                                    "pull_request": {"url": "https://github.com/o/r/pull/905"}}]}
        self.assertIsNone(ticket.resolve_key_issue(REPO, "SRW", 1119))

    def test_the_search_asks_for_issues_only(self):
        seen = []
        ticket.gh_json = lambda args: seen.append(args) or {"items": []}
        ticket.resolve_key_issue(REPO, "SRW", 1119)
        self.assertIn("is:issue", " ".join(seen[0]))


TEMPLATE = ["Goal and why", "Context", "Scope and non-goals", "Design fit", "Blocked by",
            "Acceptance and proof", "CI", "Must not cause", "Data/secrets and stop conditions",
            "Rollback", "Gate", "Finish"]

START_CFG = {
    "repos": {"shyamsivakumar/strategy-replay-workbench": {"key": "SRW"}},
    "labels": {"stage": ["backlog", "todo"], "priority": ["1"], "type": ["standard"]},
    "template": TEMPLATE,
}


def templated_body(sections=None):
    sections = sections or {}
    return "\n".join(f"## {name}\n{sections.get(name, 'x')}\n" for name in TEMPLATE)


def start_issue(body):
    return {
        "id": "I_1", "number": 1, "url": "https://github.com/o/r/issues/1", "title": "SRW-1 · x",
        "state": "OPEN", "body": body, "comments": [],
        "labels": [{"name": "stage:todo"}, {"name": "type:standard"}, {"name": "priority:1"},
                   {"name": "builder:router"}, {"name": "reviewer:opus-api"}],
        "blockedBy": {"nodes": [], "totalCount": 0},
    }


def stub_pull_files(test, files=("coordinator/bin/ticket",)):
    """Answer the pull guard's changed-file question without the network.

    The guard asks GitHub which files a merged pull request changed. A fake
    pull request number must never reach the network, so the tests answer for
    it: by default a changed code file, which is a merge that delivered.
    """
    saved = ticket.pull_files
    ticket.pull_files = lambda repo, number, changed_files=None: list(files)
    test.addCleanup(lambda: setattr(ticket, "pull_files", saved))


class ValidateStartTest(unittest.TestCase):
    def setUp(self):
        self.saved = ticket.text_blocker_reasons
        ticket.text_blocker_reasons = lambda cfg, repo, issue: ["SRW-9 (#9) is still open"]
        self.addCleanup(lambda: setattr(ticket, "text_blocker_reasons", self.saved))
        self.saved_pulls = ticket.referencing_pulls
        ticket.referencing_pulls = lambda repo, number: []
        self.addCleanup(lambda: setattr(ticket, "referencing_pulls", self.saved_pulls))
        stub_pull_files(self)

    def stub_pulls(self, pulls):
        ticket.referencing_pulls = lambda repo, number: pulls

    def test_text_blockers_refuse_the_start(self):
        with self.assertRaises(ticket.Refuse) as caught:
            ticket.validate_start(START_CFG, REPO, start_issue(templated_body()))
        self.assertIn("text blockers: SRW-9 (#9) is still open", str(caught.exception))

    def test_force_skips_the_text_blockers(self):
        started = ticket.validate_start(START_CFG, REPO, start_issue(templated_body()), check_text=False)
        self.assertEqual(started["builderAlias"], "router")

    def test_native_blocker_refusal_keeps_its_own_text(self):
        issue = start_issue(templated_body())
        issue["blockedBy"] = {"nodes": [{"number": 806, "state": "OPEN", "title": "t",
                                         "url": "https://github.com/shyamsivakumar/strategy-replay-workbench/issues/806"}],
                              "totalCount": 1}
        with self.assertRaises(ticket.Refuse) as caught:
            ticket.validate_start(START_CFG, REPO, issue)
        self.assertTrue(str(caught.exception).startswith("blocked by open "))

    def test_a_referencing_pull_request_refuses_the_start(self):
        cases = [
            ("an_open_pull_request_refuses_the_start",
             [{"number": 195, "state": "open", "merged": False, "mergedAt": None,
               "createdAt": "2026-11-13T10:00:00Z"}],
             "open pull request #195"),
            ("a_merged_pull_request_refuses_the_start",
             [{"number": 190, "state": "closed", "merged": True, "mergedAt": "2026-11-13T10:00:00Z",
               "createdAt": "2026-11-13T09:00:00Z"}],
             "already merged via #190; close the issue"),
        ]
        for case, pulls, fragment in cases:
            with self.subTest(case=case):
                self.stub_pulls(pulls)
                with self.assertRaises(ticket.Refuse) as caught:
                    ticket.validate_start(START_CFG, REPO, start_issue(templated_body()))
                self.assertIn(fragment, str(caught.exception))


class HoldLabelTest(unittest.TestCase):
    """A ticket Shyam holds waits for him, whatever else it is missing."""

    def setUp(self):
        self.saved_pulls = ticket.referencing_pulls
        ticket.referencing_pulls = lambda repo, number: []
        self.addCleanup(lambda: setattr(ticket, "referencing_pulls", self.saved_pulls))

    def held_issue(self, labels=("stage:todo",)):
        issue = start_issue(templated_body())
        issue["labels"] = [{"name": name} for name in labels]
        return issue

    def test_a_held_ticket_is_refused(self):
        cases = [
            ("a_held_ticket_is_refused", ("stage:todo", "type:standard", "priority:1",
                                          "builder:router", "reviewer:opus-api", "stage:hold")),
            ("the_hold_is_reported_before_the_other_rules", ("stage:hold",)),
        ]
        for case, labels in cases:
            with self.subTest(case=case):
                with self.assertRaises(ticket.Refuse) as caught:
                    ticket.validate_start(START_CFG, REPO, self.held_issue(labels))
                self.assertEqual(str(caught.exception), "on hold (stage:hold); only Shyam clears it")

    def test_a_hold_is_not_a_stage(self):
        groups, other = ticket.split_labels(START_CFG, ["stage:todo", "stage:hold"])
        self.assertEqual(groups["stage"], ["todo"])
        self.assertEqual(groups["hold"], ["hold"])
        self.assertEqual(other, [])

    def test_a_hold_is_not_a_label_problem(self):
        groups, _ = ticket.split_labels(START_CFG, ["stage:todo", "stage:hold"])
        self.assertEqual(ticket.label_problems(START_CFG, groups), [])

    def test_a_ticket_without_the_hold_starts(self):
        started = ticket.validate_start(START_CFG, REPO, start_issue(templated_body()))
        self.assertEqual(started["builderAlias"], "router")


class ReferenceWordTest(unittest.TestCase):
    def test_which_text_references_the_issue(self):
        references = [
            ("refs_is_a_reference", ("Refs #160", 160)),
            ("fixes_is_a_reference", ("Fixes #160", 160)),
            ("closes_is_a_reference", ("Closes #160", 160)),
            ("the_reference_is_case_insensitive", ("refs #160", 160)),
            ("a_second_number_on_the_line_counts", ("Refs #161, #160", 160)),
            ("a_qualified_reference_counts_in_the_same_repository",
             ("Refs shyamsivakumar/mac-ops#160", 160, "shyamsivakumar/mac-ops")),
        ]
        not_references = [
            ("another_number_is_not_a_reference", ("Refs #161", 160)),
            ("a_bare_number_is_not_a_reference", ("see #160 for the details", 160)),
            ("a_number_without_the_keyword_is_not_a_reference",
             ("the coordinator wrote `Refs #<n>` in the brief", 160)),
            ("a_number_on_another_line_does_not_count", ("Fixes #12.\nAlso mentions #160.", 160)),
            ("a_qualified_reference_from_another_repository_does_not_count",
             ("Refs shyamsivakumar/other#160", 160, "shyamsivakumar/mac-ops")),
        ]
        for case, args in references:
            with self.subTest(case=case):
                self.assertTrue(ticket.references_issue(*args))
        for case, args in not_references:
            with self.subTest(case=case):
                self.assertFalse(ticket.references_issue(*args))


class RestartCommentTest(unittest.TestCase):
    def test_which_comments_are_a_restart(self):
        restarts = [
            ("a_coordinator_comment_that_says_the_work_starts_again_is_a_restart",
             "Coordinator: the merge missed the last rule, redo it."),
        ]
        not_restarts = [
            ("a_coordinator_comment_that_closes_is_not_a_restart",
             "Coordinator: verified the merge, closing the issue."),
            ("a_comment_that_does_not_open_with_coordinator_is_not_a_restart",
             "the merge missed the last rule, redo it."),
        ]
        for case, comment in restarts:
            with self.subTest(case=case):
                self.assertTrue(ticket.is_restart_comment(comment))
        for case, comment in not_restarts:
            with self.subTest(case=case):
                self.assertFalse(ticket.is_restart_comment(comment))


class PullGuardTest(unittest.TestCase):
    def setUp(self):
        self.saved = ticket.referencing_pulls
        self.addCleanup(lambda: setattr(ticket, "referencing_pulls", self.saved))
        self.pulls = []
        ticket.referencing_pulls = lambda repo, number: self.pulls
        stub_pull_files(self)

    def pull(self, number, state="open", merged=False, merged_at=None, created_at="2026-11-13T10:00:00Z"):
        return {"number": number, "state": state, "merged": merged, "mergedAt": merged_at,
                "createdAt": created_at}

    def guard(self, comments=None):
        return ticket.pull_guard_reasons(REPO, {"number": 1, "comments": comments or []})

    def test_the_guard_reads_the_pull_requests(self):
        merged = self.pull(190, state="closed", merged=True, merged_at="2026-11-13T12:00:00Z")
        cases = [
            ("no_pull_request_passes", [], None, []),
            ("an_open_pull_request_names_the_pull_request", [self.pull(195)],
             None, ["open pull request #195 already references this issue"]),
            ("the_newest_open_pull_request_is_named",
             [self.pull(190, created_at="2026-11-13T10:00:00Z"), self.pull(195, created_at="2026-11-13T11:00:00Z")],
             None, ["open pull request #195 already references this issue"]),
            ("a_merged_pull_request_names_the_merge", [merged], None,
             ["already merged via #190; close the issue"]),
            ("a_closed_unmerged_pull_request_does_not_block",
             [self.pull(190, state="closed", merged=False)], None, []),
        ]
        for case, pulls, comments, expected in cases:
            with self.subTest(case=case):
                self.pulls = pulls
                self.assertEqual(self.guard(comments), expected)

    def test_a_comment_after_the_merge(self):
        merged = [self.pull(190, state="closed", merged=True, merged_at="2026-11-13T12:00:00Z")]
        refused = ["already merged via #190; close the issue"]
        cases = [
            ("a_restart_after_the_merge_allows_the_start",
             "Coordinator: the merge missed the last rule, redo it.", []),
            ("an_intent_comment_is_not_a_restart",
             "Starting SRW-1 attempt 2.\n\n<!-- coordinator-ticket "
             "{\"kind\":\"intent\",\"attempt\":2} -->", refused),
            ("a_coordinator_comment_that_closes_is_not_a_restart",
             "Coordinator: verified the merge, closing the issue.", refused),
            ("a_receipt_is_not_a_restart",
             "SRW-1 attempt 1: coordq says \"queued #7\".\n\n<!-- coordinator-ticket "
             "{\"kind\":\"receipt\",\"attempt\":1} -->", refused),
        ]
        for case, body, expected in cases:
            with self.subTest(case=case):
                self.pulls = merged
                comments = [{"createdAt": "2026-11-13T13:00:00Z", "body": body}]
                self.assertEqual(self.guard(comments), expected)


class DocsOnlyDeliveryTest(unittest.TestCase):
    """A merge that only changed plans and documents does not deliver a ticket.

    A plan PR may name a ticket its implementation has not reached yet, and
    that reference alone must not refuse the start forever.
    """

    def setUp(self):
        self.saved = ticket.referencing_pulls
        self.addCleanup(lambda: setattr(ticket, "referencing_pulls", self.saved))
        self.pulls = self.merged_pulls()
        ticket.referencing_pulls = lambda repo, number: self.pulls
        self.notices = []

    def merged_pulls(self):
        return [{"number": 1038, "state": "closed", "merged": True,
                 "mergedAt": "2026-11-13T12:00:00Z", "createdAt": "2026-11-13T09:00:00Z"}]

    def guard(self, comments=None):
        self.notices = []
        return ticket.pull_guard_reasons(REPO, {"number": 472, "comments": comments or []}, self.notices)

    def test_the_guard_reads_the_changed_files(self):
        plan = ["evidence/SRW-761/plan.md"]
        delivered = ["already merged via #1038; close the issue"]
        reported = ["merged PR #1038 changed only docs; not treated as delivery"]
        gate_comment = {
            "body": "Coordinator closeout.\n\nVERDICT: PASS. Merged via #1038",
            "createdAt": "2026-11-13T13:00:00Z",
        }
        other_merge_comment = {
            "body": "VERDICT: PASS. Merged via #1039",
            "createdAt": "2026-11-13T13:00:00Z",
        }
        no_sentence_comment = {
            "body": "VERDICT: PASS.\n\nThe plan is good.",
            "createdAt": "2026-11-13T13:00:00Z",
        }
        cases = [
            ("a_docs_only_merge_does_not_refuse", plan, None, [], None),
            ("a_docs_only_merge_is_reported", plan, None, None, reported),
            (
                "a_docs_merge_with_a_code_file_still_refuses",
                [plan[0], "coordinator/bin/ticket"],
                None,
                delivered,
                [],
            ),
            (
                "a_merge_that_changed_a_file_outside_docs_refuses",
                ["scripts/mac_ops_fast_check.py"],
                None,
                delivered,
                None,
            ),
            ("an_empty_file_list_still_refuses", [], None, delivered, None),
            (
                "a_gate_merge_comment_makes_a_docs_merge_deliver",
                plan,
                [gate_comment],
                delivered,
                [],
            ),
            (
                "a_gate_comment_for_another_merge_does_not_count",
                plan,
                [other_merge_comment],
                [],
                None,
            ),
            (
                "a_gate_comment_without_the_merge_sentence_does_not_count",
                plan,
                [no_sentence_comment],
                [],
                None,
            ),
        ]
        for case, files, comments, expected, expected_notices in cases:
            with self.subTest(case=case):
                stub_pull_files(self, files)
                reasons = self.guard(comments)
                if expected is not None:
                    self.assertEqual(reasons, expected)
                if expected_notices is not None:
                    self.assertEqual(self.notices, expected_notices)

    def test_every_documentation_path_counts_as_docs(self):
        for path in ("evidence/x/plan.md", "docs/design.md", "README.md", "docs/x.png"):
            with self.subTest(path=path):
                stub_pull_files(self, [path])
                self.assertEqual(self.guard(), [])

    def test_an_agent_rule_file_is_delivery(self):
        for path in ("AGENTS.md", "coordinator/config/AGENT-RULES.md",
                     ".agents/skills/x/SKILL.md", "coordinator/pi/phone-relay/CLAUDE.md"):
            with self.subTest(path=path):
                stub_pull_files(self, [path])
                self.assertEqual(self.guard(), ["already merged via #1038; close the issue"])

    def test_a_file_list_that_cannot_prove_docs_only_still_refuses(self):
        cases = [
            (
                "a_renamed_code_file_is_delivery",
                "gh_json",
                lambda args: [
                    {"filename": "docs/x.md", "previous_filename": "coordinator/bin/x"}
                ],
                {},
                None,
            ),
            (
                "a_truncated_file_list_still_refuses",
                "gh_json",
                lambda args: [{"filename": "evidence/SRW-761/plan.md"}],
                {"changedFiles": 2},
                None,
            ),
            (
                "an_unknown_file_list_still_refuses",
                "pull_files",
                lambda repo, number, changed_files=None: None,
                {},
                None,
            ),
            (
                "bad_json_still_refuses",
                "gh_json",
                lambda args: (_ for _ in ()).throw(ValueError("bad json")),
                {},
                [],
            ),
        ]
        for case, name, replacement, extras, expected_notices in cases:
            with self.subTest(case=case):
                self.pulls = self.merged_pulls()
                self.pulls[0].update(extras)
                with mock.patch.object(ticket, name, replacement):
                    reasons = self.guard()
                self.assertEqual(reasons, ["already merged via #1038; close the issue"])
                if expected_notices is not None:
                    self.assertEqual(self.notices, expected_notices)

    def test_the_start_proceeds_with_the_notice_on_stderr(self):
        stub_pull_files(self, ["evidence/SRW-761/plan.md"])
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            started = ticket.validate_start(START_CFG, REPO, start_issue(templated_body()))
        self.assertEqual(started["builderAlias"], "router")
        self.assertIn("merged PR #1038 changed only docs; not treated as delivery", err.getvalue())

    def test_a_code_merge_still_refuses_the_start(self):
        stub_pull_files(self, ["coordinator/bin/ticket"])
        with self.assertRaises(ticket.Refuse) as caught:
            ticket.validate_start(START_CFG, REPO, start_issue(templated_body()))
        self.assertIn("already merged via #1038", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
