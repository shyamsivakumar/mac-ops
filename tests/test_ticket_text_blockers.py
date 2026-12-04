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



CODE_FILES = ("coordinator/bin/ticket",)
MERGED_1038 = "already merged via #1038; close the issue"


def pull(number, state="open", merged=False, merged_at=None, created_at="2026-11-13T10:00:00Z"):
    return {"number": number, "state": state, "merged": merged, "mergedAt": merged_at,
            "createdAt": created_at}


def merged_1038(**extras):
    return dict(pull(1038, "closed", True, "2026-11-13T12:00:00Z", "2026-11-13T09:00:00Z"), **extras)


def template_and_section(body):
    return ticket.template_status(CFG, body)["Blocked by"], ticket.blocked_by_section(CFG, body)


class SectionTextTest(unittest.TestCase):
    def test_section_parsing(self):
        preserved = ("## Scope and non-goals\n<details><summary>Preserved original contract</summary>\n\n"
                     "Blocked by: #49, #51, #52\n\n</details>\n")
        blocked_by = [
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
        template = [
            ("the_section_is_the_one_the_template_check_reads",
             "Goal and why: x\nBlocked by: SRW-1018 (#806).\nAcceptance: y\n", "SRW-1018 (#806)."),
            ("the_template_check_reads_a_preserved_contract_and_the_blocker_check_does_not",
             "## Goal and why\nx\n\n## Blocked by\n<details><summary>Preserved original contract</summary>\n\n"
             "Blocked by: #49, #51, #52\n\n</details>\n", ""),
        ]
        cases = [
            ("section_stops_at_the_next_heading", ticket.body_section,
             ("## Blocked by\nSRW-1018 (#806).\n\n## Acceptance and proof\nnot a blocker\n", "Blocked by"),
             "SRW-1018 (#806)."),
            ("missing_section_is_none", ticket.body_section, ("## Goal and why\nx\n", "Blocked by"), None),
            ("preserved_contract_is_not_the_section", ticket.blocked_by_section, (CFG, preserved), None),
            *[(case, ticket.blocked_by_section, (CFG, body), expected) for case, body, expected in blocked_by],
            *[(case, template_and_section, (body,), ("ok", expected)) for case, body, expected in template],
        ]
        for case, function, args, expected in cases:
            with self.subTest(case=case):
                self.assertEqual(function(*args), expected)

    def test_approval_sentences(self):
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

        gate = "## Gate\nFinal line exactly `VERDICT: PASS` or `VERDICT: FAIL`.\n"
        with self.subTest(case="gate_boilerplate_is_one_sentence"):
            self.assertEqual(ticket.body_sentences(gate), ["Final line exactly `VERDICT: PASS` or `VERDICT: FAIL`."])

        verdict = [{"body": "Opus reviewed it. VERDICT: PASS", "url": "https://github.com/o/r/issues/1#issuecomment-2"}]
        cases = [
            ("gate_boilerplate_is_not_a_trigger", gate, None, None),
            ("refusal_names_the_sentence",
             "## Data/secrets and stop conditions\n"
             "Build only after the separate Opus design review the design document requires.\n", None,
             ("requires an approval before building", "Build only after the separate Opus design review")),
            ("gate_boilerplate_is_not_a_verdict",
             "## Goal\nx\n\n## Gate\nFinal line exactly `VERDICT: PASS` or `VERDICT: FAIL`.\n\n"
             "## Data\nBuild only after the separate Opus design review.\n", None,
             ("Build only after the separate Opus design review",)),
            ("recorded_verdict_clears_the_refusal",
             "## Data/secrets and stop conditions\nBuild only after the separate Opus design review.\n",
             verdict, None),
        ]
        for case, body, comments, fragments in cases:
            with self.subTest(case=case):
                reasons = ticket.approval_reasons(CFG, REPO, issue(body, comments))
                if fragments is None:
                    self.assertEqual(reasons, [])
                    continue
                self.assertEqual(len(reasons), 1)
                for fragment in fragments:
                    self.assertIn(fragment, reasons[0])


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
            ("none_section_passes", CFG, "## Blocked by\nNone.\n", [], {}, {}),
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
        with self.subTest(case="unresolved_key_is_named"):
            self.reset_lookups()
            reasons = ticket.section_blocker_reasons(CFG, REPO, issue("## Blocked by\nSRW-4242 must merge first.\n"))
            self.assertEqual(len(reasons), 1)
            self.assertIn("SRW-4242", reasons[0])


class ResolveKeyIssueTest(unittest.TestCase):
    def test_resolve_key_issue(self):
        def titled(title):
            return {"items": [{"number": 900, "title": title}]}

        pull_request = {"items": [{"number": 905, "title": "SRW-1119 part 1: a pull request",
                                   "pull_request": {"url": "https://github.com/o/r/pull/905"}}]}
        cases = [
            ("middle_dot_title_resolves", titled("SRW-1119 · Hash-route tabs"), 900),
            ("colon_title_resolves", titled("SRW-1119: Hash-route tabs"), 900),
            ("a_longer_number_does_not_resolve", titled("SRW-11190 · Something else"), None),
            ("another_ticket_does_not_resolve", titled("SRW-1118 · Something else"), None),
            ("a_pull_request_does_not_resolve_a_key", pull_request, None),
        ]
        for case, response, expected in cases:
            with self.subTest(case=case), mock.patch.object(ticket, "gh_json", return_value=response):
                ticket.KEY_ISSUE.clear()
                self.assertEqual(ticket.resolve_key_issue(REPO, "SRW", 1119), expected)
        seen = []
        with self.subTest(case="the_search_asks_for_issues_only"), \
                mock.patch.object(ticket, "gh_json", lambda args: seen.append(args) or {"items": []}):
            ticket.KEY_ISSUE.clear()
            ticket.resolve_key_issue(REPO, "SRW", 1119)
            self.assertIn("is:issue", " ".join(seen[0]))


class StartTest(unittest.TestCase):
    """A start checks text blockers, native blockers, holds and pull requests.

    A ticket Shyam holds waits for him, whatever else it is missing.
    """

    def start(self, issue=None, text_reasons=None, pulls=(), files=CODE_FILES, **kwargs):
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(ticket, "referencing_pulls", lambda repo, number: list(pulls)))
            stack.enter_context(mock.patch.object(
                ticket, "pull_files", lambda repo, number, changed_files=None: list(files)))
            if text_reasons is not None:
                stack.enter_context(mock.patch.object(
                    ticket, "text_blocker_reasons", lambda cfg, repo, issue: list(text_reasons)))
            return ticket.validate_start(START_CFG, REPO, issue or start_issue(templated_body()), **kwargs)

    def test_validate_start_refuses(self):
        text_blocked = ["SRW-9 (#9) is still open"]
        native = start_issue(templated_body())
        native["blockedBy"] = {"nodes": [{"number": 806, "state": "OPEN", "title": "t",
                                          "url": "https://github.com/shyamsivakumar/strategy-replay-workbench/issues/806"}],
                               "totalCount": 1}

        def held(*labels):
            held_issue = start_issue(templated_body())
            held_issue["labels"] = [{"name": name} for name in labels]
            return held_issue

        hold_text = "on hold (stage:hold); only Shyam clears it"
        checks = {
            "in": lambda message, text: self.assertIn(text, message),
            "prefix": lambda message, text: self.assertTrue(message.startswith(text)),
            "equal": lambda message, text: self.assertEqual(message, text),
        }
        cases = [
            ("text_blockers_refuse_the_start", {"text_reasons": text_blocked},
             "in", "text blockers: SRW-9 (#9) is still open"),
            ("native_blocker_refusal_keeps_its_own_text", {"issue": native, "text_reasons": text_blocked},
             "prefix", "blocked by open "),
            ("an_open_pull_request_refuses_the_start",
             {"text_reasons": text_blocked, "pulls": [pull(195)]}, "in", "open pull request #195"),
            ("a_merged_pull_request_refuses_the_start",
             {"text_reasons": text_blocked,
              "pulls": [pull(190, "closed", True, "2026-11-13T10:00:00Z", "2026-11-13T09:00:00Z")]},
             "in", "already merged via #190; close the issue"),
            ("a_held_ticket_is_refused",
             {"issue": held("stage:todo", "type:standard", "priority:1",
                            "builder:router", "reviewer:opus-api", "stage:hold")}, "equal", hold_text),
            ("the_hold_is_reported_before_the_other_rules", {"issue": held("stage:hold")}, "equal", hold_text),
            ("a_code_merge_still_refuses_the_start", {"pulls": [merged_1038()]}, "in", "already merged via #1038"),
        ]
        for case, kwargs, check, text in cases:
            with self.subTest(case=case):
                with self.assertRaises(ticket.Refuse) as caught:
                    self.start(**kwargs)
                checks[check](str(caught.exception), text)

    def test_validate_start_starts(self):
        cases = [
            ("force_skips_the_text_blockers",
             {"text_reasons": ["SRW-9 (#9) is still open"], "check_text": False}, None),
            ("a_ticket_without_the_hold_starts", {}, None),
            ("the_start_proceeds_with_the_notice_on_stderr",
             {"pulls": [merged_1038()], "files": ["evidence/SRW-761/plan.md"]},
             "merged PR #1038 changed only docs; not treated as delivery"),
        ]
        for case, kwargs, notice in cases:
            with self.subTest(case=case):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    started = self.start(**kwargs)
                self.assertEqual(started["builderAlias"], "router")
                if notice is not None:
                    self.assertIn(notice, err.getvalue())

    def test_label_reference_and_restart_text(self):
        with self.subTest(case="a_hold_is_not_a_stage"):
            groups, other = ticket.split_labels(START_CFG, ["stage:todo", "stage:hold"])
            self.assertEqual(groups["stage"], ["todo"])
            self.assertEqual(groups["hold"], ["hold"])
            self.assertEqual(other, [])
        with self.subTest(case="a_hold_is_not_a_label_problem"):
            groups, _ = ticket.split_labels(START_CFG, ["stage:todo", "stage:hold"])
            self.assertEqual(ticket.label_problems(START_CFG, groups), [])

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
    """The pull guard refuses a start that an open or delivering merged pull request already carries.

    A merge that only changed plans and documents does not deliver a ticket.
    A plan PR may name a ticket its implementation has not reached yet, and
    that reference alone must not refuse the start forever.
    """

    def guard(self, number, pulls, files=CODE_FILES, comments=None, patch=None):
        notices = []
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(ticket, "referencing_pulls", lambda repo, n: pulls))
            if files is not None:
                stack.enter_context(mock.patch.object(
                    ticket, "pull_files", lambda repo, n, changed_files=None: list(files)))
            if patch is not None:
                stack.enter_context(mock.patch.object(ticket, *patch))
            reasons = ticket.pull_guard_reasons(REPO, {"number": number, "comments": comments or []}, notices)
        return reasons, notices

    def test_pull_guard_reasons(self):
        merged_190 = pull(190, state="closed", merged=True, merged_at="2026-11-13T12:00:00Z")
        refused_190 = ["already merged via #190; close the issue"]
        delivered = [MERGED_1038]
        plan = ["evidence/SRW-761/plan.md"]
        reported = ["merged PR #1038 changed only docs; not treated as delivery"]

        def after_merge(body):
            return [{"createdAt": "2026-11-13T13:00:00Z", "body": body}]

        def docs(files=plan, comments=None, patch=None, **extras):
            return {"number": 472, "pulls": [merged_1038(**extras)], "files": files,
                    "comments": comments, "patch": patch}

        cases = [
            ("no_pull_request_passes", {"number": 1, "pulls": []}, [], None),
            ("an_open_pull_request_names_the_pull_request", {"number": 1, "pulls": [pull(195)]},
             ["open pull request #195 already references this issue"], None),
            ("the_newest_open_pull_request_is_named",
             {"number": 1, "pulls": [pull(190, created_at="2026-11-13T10:00:00Z"),
                                     pull(195, created_at="2026-11-13T11:00:00Z")]},
             ["open pull request #195 already references this issue"], None),
            ("a_merged_pull_request_names_the_merge", {"number": 1, "pulls": [merged_190]}, refused_190, None),
            ("a_closed_unmerged_pull_request_does_not_block",
             {"number": 1, "pulls": [pull(190, state="closed", merged=False)]}, [], None),
            ("a_restart_after_the_merge_allows_the_start",
             {"number": 1, "pulls": [merged_190],
              "comments": after_merge("Coordinator: the merge missed the last rule, redo it.")}, [], None),
            ("an_intent_comment_is_not_a_restart",
             {"number": 1, "pulls": [merged_190],
              "comments": after_merge("Starting SRW-1 attempt 2.\n\n<!-- coordinator-ticket "
                                      "{\"kind\":\"intent\",\"attempt\":2} -->")}, refused_190, None),
            ("a_coordinator_comment_that_closes_is_not_a_restart",
             {"number": 1, "pulls": [merged_190],
              "comments": after_merge("Coordinator: verified the merge, closing the issue.")}, refused_190, None),
            ("a_receipt_is_not_a_restart",
             {"number": 1, "pulls": [merged_190],
              "comments": after_merge("SRW-1 attempt 1: coordq says \"queued #7\".\n\n<!-- coordinator-ticket "
                                      "{\"kind\":\"receipt\",\"attempt\":1} -->")}, refused_190, None),
            ("a_docs_only_merge_does_not_refuse", docs(), [], None),
            ("a_docs_only_merge_is_reported", docs(), None, reported),
            ("a_docs_merge_with_a_code_file_still_refuses", docs(files=[plan[0], "coordinator/bin/ticket"]),
             delivered, []),
            ("a_merge_that_changed_a_file_outside_docs_refuses", docs(files=["scripts/mac_ops_fast_check.py"]),
             delivered, None),
            ("an_empty_file_list_still_refuses", docs(files=[]), delivered, None),
            ("a_gate_merge_comment_makes_a_docs_merge_deliver",
             docs(comments=[{"body": "Coordinator closeout.\n\nVERDICT: PASS. Merged via #1038",
                             "createdAt": "2026-11-13T13:00:00Z"}]), delivered, []),
            ("a_gate_comment_for_another_merge_does_not_count",
             docs(comments=[{"body": "VERDICT: PASS. Merged via #1039", "createdAt": "2026-11-13T13:00:00Z"}]),
             [], None),
            ("a_gate_comment_without_the_merge_sentence_does_not_count",
             docs(comments=[{"body": "VERDICT: PASS.\n\nThe plan is good.", "createdAt": "2026-11-13T13:00:00Z"}]),
             [], None),
            *[(f"documentation_path_counts_as_docs:{path}", docs(files=[path]), [], None)
              for path in ("evidence/x/plan.md", "docs/design.md", "README.md", "docs/x.png")],
            *[(f"agent_rule_file_is_delivery:{path}", docs(files=[path]), delivered, None)
              for path in ("AGENTS.md", "coordinator/config/AGENT-RULES.md",
                           ".agents/skills/x/SKILL.md", "coordinator/pi/phone-relay/CLAUDE.md")],
            ("a_renamed_code_file_is_delivery",
             docs(files=None, patch=("gh_json", lambda args: [
                 {"filename": "docs/x.md", "previous_filename": "coordinator/bin/x"}])), delivered, None),
            ("a_truncated_file_list_still_refuses",
             docs(files=None, patch=("gh_json", lambda args: [{"filename": "evidence/SRW-761/plan.md"}]),
                  changedFiles=2), delivered, None),
            ("an_unknown_file_list_still_refuses",
             docs(files=None, patch=("pull_files", lambda repo, number, changed_files=None: None)),
             delivered, None),
            ("bad_json_still_refuses",
             docs(files=None, patch=("gh_json", lambda args: (_ for _ in ()).throw(ValueError("bad json")))),
             delivered, []),
        ]
        for case, kwargs, expected, expected_notices in cases:
            with self.subTest(case=case):
                reasons, notices = self.guard(**kwargs)
                if expected is not None:
                    self.assertEqual(reasons, expected)
                if expected_notices is not None:
                    self.assertEqual(notices, expected_notices)



def load_tests(loader, standard_tests, pattern):
    from tests import (
        case_builder_branch_match_proof,
        case_part_map,
        case_requirements_recall,
        case_stack_on_open_branch_proof,
        case_ticket_preflight,
        case_ticket_section_headings,
        case_ticket_spec_proof,
        case_tickets_config_loader_proof,
        case_tickets_config_proof,
    )
    from tests._support import domain_load_tests

    return domain_load_tests(
        __name__,
        "TicketDomainTests",
        [
            case_builder_branch_match_proof,
            case_part_map,
            case_requirements_recall,
            case_stack_on_open_branch_proof,
            case_ticket_preflight,
            case_ticket_section_headings,
            case_ticket_spec_proof,
            case_tickets_config_loader_proof,
            case_tickets_config_proof,
        ],
        groups=12,
    )(loader, standard_tests, pattern)


if __name__ == "__main__":
    unittest.main()
