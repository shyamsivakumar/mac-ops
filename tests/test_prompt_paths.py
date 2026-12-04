"""Prompt, skill and playbook changes merge on gate PASS (Refs #1296).

One path list decides the loop-code hold and the unreadable case, and two
places read it: the gate brief built by `ticket gate`, and the lane driver
that merges a passing pull request. The tests here pin the list and both call
sites. Prompt text stopped stopping at the verdict on 2026-11-30; the merged
pull request is journaled as a prompt merge.
"""

import io
import json
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import ExitStack, nullcontext, redirect_stderr
from pathlib import Path
from unittest.mock import patch

from tests.test_check_proof import load

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "coordinator" / "bin"
OVERNIGHT = ROOT / "coordinator" / "overnight"
# `ticket`, `gate_policy` and `lane_driver` import their neighbours by bare
# name, the way they run from the installed bin directory.
for folder in (BIN, OVERNIGHT):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import prompt_paths  # noqa: E402

SHA = "a" * 40
MAC_OPS = "shyamsivakumar/mac-ops"
PROMPT_TASK = "This pull request's task is prompt, skill or playbook text."
TRUSTED = "Merge owner: trusted launcher"
SHYAM_MERGES = "Shyam merges passed PRs himself"


def huge_code_trees(endpoint):
    if "/compare/" in endpoint:
        return {"merge_base_commit": {"sha": "base"}}
    if endpoint.endswith("/git/trees/base?recursive=1"):
        return {"tree": [{"type": "blob", "path": "bin/ticket", "sha": "1"}]}
    if endpoint.endswith("/git/trees/head?recursive=1"):
        return {
            "tree": [
                {"type": "blob", "path": "bin/ticket", "sha": "2"},
                {"type": "blob", "path": "prompts/reviewer.md", "sha": "3"},
            ]
        }
    raise AssertionError(endpoint)


def submodule_trees(endpoint):
    if "/compare/" in endpoint:
        return {"merge_base_commit": {"sha": "base"}}
    if endpoint.endswith("/git/trees/base?recursive=1"):
        return {
            "tree": [{"type": "blob", "path": "a.py", "mode": "100644", "sha": "1"}]
        }
    return {
        "tree": [
            {"type": "blob", "path": "a.py", "mode": "100644", "sha": "2"},
            {
                "type": "commit",
                "path": "skills/reviewer",
                "mode": "160000",
                "sha": "abc",
            },
        ]
    }


def mode_only_trees(endpoint):
    if "/compare/" in endpoint:
        return {"merge_base_commit": {"sha": "base"}}
    if endpoint.endswith("/git/trees/base?recursive=1"):
        return {
            "tree": [
                {
                    "type": "blob",
                    "path": "prompts/reviewer.md",
                    "mode": "100644",
                    "sha": "same",
                }
            ]
        }
    return {
        "tree": [
            {
                "type": "blob",
                "path": "prompts/reviewer.md",
                "mode": "100755",
                "sha": "same",
            }
        ]
    }


def truncated_trees(endpoint):
    if "/compare/" in endpoint:
        return [{"merge_base_commit": {"sha": "base"}}]
    if endpoint.endswith("/git/trees/head?recursive=1"):
        return {
            "truncated": True,
            "tree": [{"type": "tree", "path": "skills", "sha": "sub"}],
        }
    if endpoint.endswith("/git/trees/head"):
        # The fresh root listing: a root file and a directory.
        return {
            "tree": [
                {
                    "type": "blob",
                    "path": "AGENT-RULES.md",
                    "mode": "100644",
                    "sha": "root",
                },
                {"type": "tree", "path": "skills", "sha": "sub"},
            ]
        }
    if endpoint.endswith("/git/trees/sub"):
        return {
            "tree": [
                {"type": "blob", "path": "x/SKILL.md", "mode": "100644", "sha": "9"}
            ]
        }
    if endpoint.endswith("/git/trees/base?recursive=1"):
        return {
            "tree": [{"type": "blob", "path": "a.py", "mode": "100644", "sha": "1"}]
        }
    raise AssertionError(endpoint)


def out_of_requests_trees(endpoint):
    if "/compare/" in endpoint:
        return {"merge_base_commit": {"sha": "base"}}
    if endpoint.endswith("?recursive=1"):
        return {"truncated": True, "tree": []}
    raise AssertionError(endpoint)


def own_base_trees(endpoint):
    if "/compare/" in endpoint:
        return {"merge_base_commit": {"sha": "base"}}
    if endpoint.endswith("/git/trees/base?recursive=1"):
        return {
            "tree": [{"type": "blob", "path": "a.py", "mode": "100644", "sha": "1"}]
        }
    return {
        "tree": [
            {"type": "blob", "path": "skills/x/SKILL.md", "mode": "100644", "sha": "2"}
        ]
    }


# A feature branch's own prompt edit is not the child's change.
def inherited_trees(endpoint):
    if "/compare/" in endpoint:
        return {"merge_base_commit": {"sha": "base"}}
    if endpoint.endswith("/git/trees/base?recursive=1"):
        return {
            "tree": [
                {
                    "type": "blob",
                    "path": "skills/x/SKILL.md",
                    "mode": "100644",
                    "sha": "2",
                }
            ]
        }
    return {
        "tree": [
            {"type": "blob", "path": "skills/x/SKILL.md", "mode": "100644", "sha": "2"},
            {"type": "blob", "path": "a.py", "mode": "100644", "sha": "3"},
        ]
    }


class PromptPathTest(unittest.TestCase):
    """The paths that stop a pull request at the verdict."""

    def test_prompt_paths_module(self):
        classification = (
            (
                "the_prompt_paths_are_prompt_paths",
                True,
                (
                    "AGENT-RULES.md",
                    "coordinator/config/AGENT-RULES.md",
                    "coordinator/bin/answer_format.py",
                    "coordinator/bin/gate_bar.py",
                    "coordinator/bin/gate_policy.py",
                    "coordinator/overnight/playbook.md",
                    "coordinator/config/agents/code-reviewer.md",
                    "skills/animate/SKILL.md",
                    "runtime/codex/skills/animate/SKILL.md",
                    "prompts/builder.md",
                ),
            ),
            (
                "runtime_code_is_not_a_prompt_path",
                False,
                (
                    "tools/ticket",
                    "coordinator/overnight/lane_driver.py",
                    "coordinator/bin/gate_reviewers.py",
                    "scripts/mac_ops_fast_check.py",
                    "docs/ticket-gate.md",
                    "evidence/MO-543/check-proof.md",
                    "tests/test_prompt_paths.py",
                    "",
                    None,
                ),
            ),
            (
                "a_skills_directory_at_the_top_counts",
                True,
                ("skills/SKILL.md", "prompts/x.md"),
            ),
        )
        for case, expected, paths in classification:
            check = self.assertTrue if expected else self.assertFalse
            for path in paths:
                with self.subTest(case=case, path=path):
                    check(prompt_paths.is_prompt_path(path))

        tree_diffs = (
            # The files endpoint stops at 3,000, so the trees give the whole diff.
            (
                "a_huge_code_pull_request_clears_from_its_trees",
                huge_code_trees,
                ["bin/ticket", "prompts/reviewer.md"],
            ),
            # A submodule is a `commit` entry, not a blob, and still counts.
            (
                "a_submodule_under_a_prompt_directory_is_a_change",
                submodule_trees,
                ["a.py", "skills/reviewer"],
            ),
            # The blob sha stays the same, yet the path changed.
            (
                "a_mode_only_change_is_a_change",
                mode_only_trees,
                ["prompts/reviewer.md"],
            ),
            # A cut-short listing is no list: walk the root, files included.
            (
                "a_truncated_tree_is_walked_from_a_fresh_root",
                truncated_trees,
                ["AGENT-RULES.md", "a.py", "skills/x/SKILL.md"],
            ),
        )
        for case, fetch, expected in tree_diffs:
            with self.subTest(case=case):
                paths = prompt_paths.tree_diff(fetch, "o/r", "main", "head")
                self.assertEqual(paths, expected)
                self.assertEqual(prompt_paths.prompt_scan(paths), prompt_paths.HOLD)

        entry = {
            "filename": "archive/reviewer.md",
            "previous_filename": "prompts/reviewer.md",
        }
        short_entries = [{"filename": "tools/ticket"}]
        pages = [[{"filename": "a.py"}], [{"filename": "prompts/reviewer.md"}]]
        helpers = (
            (
                "one_prompt_path_is_enough",
                (
                    (
                        lambda: prompt_paths.prompt_change(
                            ["tools/ticket", "coordinator/config/AGENT-RULES.md"]
                        ),
                        True,
                    ),
                    (lambda: prompt_paths.prompt_change(["tools/ticket"]), False),
                ),
            ),
            # An unknown list must not read as clear: clear authorizes a merge.
            (
                "an_unreadable_list_is_unknown_never_clear",
                (
                    (lambda: prompt_paths.prompt_scan(None), prompt_paths.UNKNOWN),
                    (lambda: prompt_paths.prompt_scan([]), prompt_paths.CLEAR),
                    (lambda: prompt_paths.prompt_change(None), ValueError),
                ),
            ),
            # Merging is the dangerous direction: loop code outranks prompt text.
            # A skill or playbook edit must not carry loop code past its release
            # label, while prompt text that lives under `coordinator/` still merges.
            (
                "loop_code_does_not_ride_a_prompt_edit",
                (
                    (
                        lambda: prompt_paths.prompt_scan(
                            [
                                "skills/x/SKILL.md",
                                "coordinator/overnight/lane_driver.py",
                            ]
                        ),
                        prompt_paths.LOOP_HOLD,
                    ),
                    (
                        lambda: prompt_paths.prompt_scan(
                            [
                                "coordinator/overnight/playbook.md",
                                "coordinator/bin/heavy.py",
                            ]
                        ),
                        prompt_paths.LOOP_HOLD,
                    ),
                    (
                        lambda: prompt_paths.prompt_scan(
                            ["coordinator/config/AGENT-RULES.md"]
                        ),
                        prompt_paths.HOLD,
                    ),
                    (
                        lambda: prompt_paths.prompt_scan(
                            ["coordinator/overnight/lane_driver.py"]
                        ),
                        prompt_paths.LOOP_HOLD,
                    ),
                ),
            ),
            # Moving prompt text out of a prompt directory still changed it.
            (
                "a_renamed_prompt_file_still_counts",
                (
                    (
                        lambda: prompt_paths.entry_paths(entry),
                        ["archive/reviewer.md", "prompts/reviewer.md"],
                    ),
                    (
                        lambda: prompt_paths.entries_paths([entry]),
                        prompt_paths.entry_paths(entry),
                    ),
                    (
                        lambda: prompt_paths.prompt_scan(
                            prompt_paths.entries_paths([entry])
                        ),
                        prompt_paths.HOLD,
                    ),
                    (lambda: prompt_paths.entry_paths(None), []),
                    (lambda: prompt_paths.entry_paths("not an entry"), []),
                ),
            ),
            # GitHub stops the files endpoint at 3,000, so a short list hides files.
            (
                "a_short_list_is_not_complete",
                (
                    (lambda: prompt_paths.list_is_complete(short_entries, 3001), False),
                    (lambda: prompt_paths.list_is_complete(short_entries, 1), True),
                    (lambda: prompt_paths.list_is_complete(short_entries, None), False),
                    (lambda: prompt_paths.list_is_complete(short_entries, []), False),
                ),
            ),
            # `--slurp` wraps every page, so 101 files arrive as two arrays.
            (
                "slurped_pages_are_flattened",
                (
                    (
                        lambda: prompt_paths.page_entries(pages),
                        [{"filename": "a.py"}, {"filename": "prompts/reviewer.md"}],
                    ),
                    (lambda: prompt_paths.page_entries([{"filename": "a.py"}]), None),
                    (lambda: prompt_paths.page_entries(None), None),
                    (lambda: prompt_paths.page_entries("not a page list"), None),
                ),
            ),
            # A nameless entry could be the prompt file, so the list is unusable.
            (
                "an_entry_with_no_name_is_not_a_complete_list",
                (
                    (lambda: prompt_paths.list_is_complete([{}], 1), False),
                    (
                        lambda: prompt_paths.list_is_complete([{"filename": ""}], 1),
                        False,
                    ),
                    (
                        lambda: prompt_paths.list_is_complete(
                            [{"filename": "a.py"}], 1
                        ),
                        True,
                    ),
                ),
            ),
            (
                "a_tree_entry_without_a_path_is_no_diff",
                (
                    (
                        lambda: prompt_paths.tree_entries(
                            {"tree": [{"type": "blob", "sha": "1"}]}
                        ),
                        None,
                    ),
                ),
            ),
            (
                "a_walk_that_runs_out_of_requests_is_no_diff",
                (
                    (
                        lambda: prompt_paths.tree_paths(
                            out_of_requests_trees, "o/r", "head", requests=[0]
                        ),
                        None,
                    ),
                    (lambda: prompt_paths.changed_paths(None, {}), None),
                    (lambda: prompt_paths.tree_entries([{"sha": "x"}]), None),
                    (lambda: prompt_paths.one_object([{"a": 1}]), {"a": 1}),
                    (lambda: prompt_paths.one_object([]), None),
                ),
            ),
        )
        for case, checks in helpers:
            for index, (call, expected) in enumerate(checks):
                with self.subTest(case=case, check=index):
                    if expected is ValueError:
                        with self.assertRaises(ValueError):
                            call()
                    elif expected is None or isinstance(expected, bool):
                        self.assertIs(call(), expected)
                    else:
                        self.assertEqual(call(), expected)

        # Two truncated trees are walked in step, and equal subtrees are
        # skipped. A code-only pull request in a repository of 5,000
        # directories gives the same subtree sha on both sides for every
        # directory it did not touch, so those cost no request at all.
        with self.subTest(case="a_walk_spends_its_requests_on_the_changed_directories"):
            reads = []

            def fetch(endpoint):
                reads.append(endpoint)
                if "/compare/" in endpoint:
                    return {"merge_base_commit": {"sha": "base"}}
                if endpoint.endswith("?recursive=1"):
                    return {"truncated": True, "tree": []}
                if endpoint.endswith("/git/trees/base"):
                    return {
                        "tree": [
                            {"type": "tree", "path": "docs", "sha": "same-docs"},
                            {"type": "tree", "path": "vendor", "sha": "same-vendor"},
                            {"type": "tree", "path": "bin", "sha": "old-bin"},
                        ]
                    }
                if endpoint.endswith("/git/trees/head"):
                    return {
                        "tree": [
                            {"type": "tree", "path": "docs", "sha": "same-docs"},
                            {"type": "tree", "path": "vendor", "sha": "same-vendor"},
                            {"type": "tree", "path": "bin", "sha": "new-bin"},
                        ]
                    }
                if endpoint.endswith("/git/trees/old-bin"):
                    return {"tree": [{"type": "blob", "path": "run.py", "sha": "1"}]}
                if endpoint.endswith("/git/trees/new-bin"):
                    return {"tree": [{"type": "blob", "path": "run.py", "sha": "2"}]}
                raise AssertionError(f"unexpected endpoint {endpoint}")

            self.assertEqual(
                prompt_paths.tree_diff(fetch, "o/r", "main", "head"), ["bin/run.py"]
            )
            # compare, the two truncated listings, the two roots, and the one
            # directory that changed: the untouched subtrees cost nothing.
            self.assertEqual(len(reads), 7)
            for endpoint in reads:
                self.assertNotIn("same-docs", endpoint)
                self.assertNotIn("same-vendor", endpoint)


class GateBriefTest(unittest.TestCase):
    """The gate brief orders the same merge for prompt text as for code."""

    def brief(self, **kwargs):
        gate_policy = load(BIN / "gate_policy.py", "gate_policy")
        return gate_policy.build_gate_brief(
            {"key": "MO"},
            "shyamsivakumar/fixture",
            543,
            544,
            SHA,
            False,
            proof="| syntax | passed |",
            proof_path="evidence/MO-543/check-proof.md",
            proof_state="found",
            **kwargs,
        )

    def test_brief_text(self):
        verdict = ("CHECK: PASS " + SHA, "VERDICT: PASS")
        cases = (
            (
                "a_prompt_change_keeps_the_merge_order",
                True,
                ("never auto-merges", "gh pr merge"),
                (TRUSTED, "review and merge", PROMPT_TASK),
            ),
            (
                "a_prompt_change_closes_its_issue_like_code",
                True,
                (),
                ("gh issue close",),
            ),
            (
                "code_only_keeps_the_merge_order",
                False,
                ("gh pr merge", "never auto-merges"),
                (TRUSTED, "review and merge"),
            ),
            ("the_verdict_lines_are_the_same_either_way/prompt", True, (), verdict),
            ("the_verdict_lines_are_the_same_either_way/code", False, (), verdict),
        )
        for case, prompt, absent, present in cases:
            with self.subTest(case=case):
                text = self.brief(prompt=prompt)
                for fragment in absent:
                    self.assertNotIn(fragment, text)
                for fragment in present:
                    self.assertIn(fragment, text)

        gate_policy = load(BIN / "gate_policy.py", "gate_policy")
        text = self.brief()
        sample = "The trusted operator command is `gh pr merge 544 --squash`."
        stale = (
            (
                "a_stale_launcher_brief_cannot_supply_the_old_merge_command/bare",
                text + "\n" + sample,
                "reviewer-merges",
            ),
            (
                "a_stale_launcher_brief_cannot_supply_the_old_merge_command/fenced",
                text + "\n```text\n" + sample + "\n```",
                "launcher-merges",
            ),
        )
        for case, brief, expected in stale:
            with self.subTest(case=case):
                self.assertEqual(gate_policy.brief_merger(brief), expected)


class TicketGateTest(unittest.TestCase):
    """`ticket gate` reads the pull request's paths through the list."""

    def test_ticket_gate_reads_the_paths(self):
        ticket = load(BIN / "ticket", "ticket")
        pull = lambda: ticket.prompt_pull(MAC_OPS, 544, None)  # noqa: E731
        hold = lambda: ticket.prompt_hold(MAC_OPS, 544)  # noqa: E731
        cases = (
            (
                "a_prompt_pull_request_is_held",
                ["coordinator/config/AGENT-RULES.md"],
                pull,
                prompt_paths.HOLD,
            ),
            (
                "a_code_pull_request_is_not_held",
                ["tools/ticket", "docs/ticket-gate.md"],
                pull,
                prompt_paths.CLEAR,
            ),
            (
                "an_unreadable_list_is_unknown_and_holds_the_merge",
                None,
                pull,
                prompt_paths.UNKNOWN,
            ),
            ("the_brief_refuses_an_unreadable_list", None, hold, ticket.Refuse),
            (
                "the_brief_holds_a_renamed_prompt_file",
                ["archive/reviewer.md", "prompts/reviewer.md"],
                hold,
                True,
            ),
            ("the_brief_does_not_hold_code", ["tools/ticket"], hold, False),
        )
        for case, files, call, expected in cases:
            with (
                self.subTest(case=case),
                patch.object(ticket, "pull_files", return_value=files),
            ):
                if expected is ticket.Refuse:
                    with self.assertRaises(ticket.Refuse):
                        call()
                elif isinstance(expected, bool):
                    check = self.assertTrue if expected else self.assertFalse
                    check(call())
                else:
                    self.assertEqual(call(), expected)

        # The files read is slurped, so 101 files arrive as two pages.
        with self.subTest(case="the_read_flattens_pages"):
            pages = [
                [{"filename": "tools/ticket"}],
                [{"filename": "prompts/reviewer.md"}],
            ]
            with patch.object(ticket, "gh_json", return_value=pages):
                self.assertEqual(
                    ticket.pull_files(MAC_OPS, 544, 2),
                    ["tools/ticket", "prompts/reviewer.md"],
                )
                self.assertIsNone(ticket.pull_files(MAC_OPS, 544, 3))

        # The list cannot be complete, so the merge base's trees decide.
        with self.subTest(case="a_huge_prompt_pull_request_holds_through_the_trees"):

            def gh(args):
                endpoint = args[-1]
                if endpoint.endswith("/files?per_page=100"):
                    return [{"filename": "tools/ticket"}]
                if "/compare/" in endpoint:
                    return {"merge_base_commit": {"sha": "base"}}
                if endpoint.endswith("/git/trees/base?recursive=1"):
                    return {"tree": [{"type": "blob", "path": "a.py", "sha": "1"}]}
                if endpoint.endswith("/git/trees/head?recursive=1"):
                    return {
                        "tree": [
                            {"type": "blob", "path": "a.py", "sha": "2"},
                            {"type": "blob", "path": "skills/x/SKILL.md", "sha": "3"},
                        ]
                    }
                raise AssertionError(args)

            with (
                patch.object(ticket, "gh_json", gh),
                patch.object(ticket, "pull_changed_count", return_value=3001),
            ):
                self.assertTrue(
                    ticket.prompt_hold(MAC_OPS, 544, base="main", head="head")
                )


class CoordqGateTest(unittest.TestCase):
    """The queue's own gatekeep builds the same held brief."""

    REPO = "shyamsivakumar/fixture"
    HEAD = SHA

    def setUp(self):
        from tests.test_gatekeep_backstop_reviewer import load_coordq

        self.coordq = load_coordq()
        self.coordq._base_pins.clear()
        patcher = patch.object(self.coordq, "load", return_value={"gatedHeads": {}})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_gate_prompt_state(self):
        repo = MAC_OPS
        files = [{"filename": "tools/ticket"}]
        two_files = [{"filename": "tools/ticket"}, {"filename": "docs/ticket-gate.md"}]

        def missing_count(endpoint):
            if endpoint.endswith("/files?per_page=100"):
                return files
            self.assertEqual(endpoint, "repos/shyamsivakumar/mac-ops/pulls/544")
            # The real helper slurps its pages, so one pull request arrives as
            # the only row of a list. A dict here hid that shape, and the
            # missing count deferred every code-only pull request.
            return [{"changed_files": 3001}]

        def huge_code(endpoint):
            if endpoint.endswith("/files?per_page=100"):
                return [{"filename": "coordinator/bin/coordq"}]
            if endpoint.endswith("/git/ref/heads/main"):
                return [{"object": {"sha": "mainsha"}}]
            if endpoint.endswith("/compare/mainsha...head"):
                return [{"merge_base_commit": {"sha": "base"}}]
            if endpoint.endswith("/git/trees/base?recursive=1"):
                return [{"tree": [{"type": "blob", "path": "a.py", "sha": "1"}]}]
            if endpoint.endswith("/git/trees/head?recursive=1"):
                return [{"tree": [{"type": "blob", "path": "a.py", "sha": "2"}]}]
            if endpoint == "repos/shyamsivakumar/mac-ops/pulls/544":
                return [{"changed_files": 3001}]
            raise AssertionError(endpoint)

        def counted_code(endpoint):
            if endpoint.endswith("/files?per_page=100"):
                return two_files
            return [{"changed_files": len(two_files)}]

        def failed_count(endpoint):
            if endpoint.endswith("/files?per_page=100"):
                return [{"filename": "tools/ticket"}]
            raise RuntimeError("count read failed")

        # The gate never decides from a file list read by pull-request number.
        # Such a list describes whatever head GitHub holds at that moment, so a
        # code-only revision with the same file count could clear a prompt
        # head, and `--match-head-commit` still merges when that head is
        # restored before the merge.
        def pinned_head(endpoint):
            if "/files" in endpoint:
                raise AssertionError("a file list read by number describes a live head")
            if endpoint.endswith("/git/ref/heads/main"):
                return [{"object": {"sha": "mainsha"}}]
            if "/compare/" in endpoint:
                return [{"merge_base_commit": {"sha": "base"}}]
            if endpoint.endswith("/git/trees/base?recursive=1"):
                return [
                    {
                        "tree": [
                            {"type": "blob", "path": "skills/x/SKILL.md", "sha": "1"}
                        ]
                    }
                ]
            if endpoint.endswith(f"/git/trees/{self.HEAD}?recursive=1"):
                return [
                    {
                        "tree": [
                            {"type": "blob", "path": "skills/x/SKILL.md", "sha": "2"}
                        ]
                    }
                ]
            raise AssertionError(f"unexpected endpoint {endpoint}")

        def listed(rows):
            return {"return_value": rows}

        no_kwargs = {}
        cases = (
            (
                "the_queue_reads_the_same_list/prompt",
                listed([{"filename": "coordinator/config/AGENT-RULES.md"}]),
                (repo, 544, 1),
                no_kwargs,
                prompt_paths.HOLD,
                None,
            ),
            (
                "the_queue_reads_the_same_list/code",
                listed([{"filename": "tools/ticket"}]),
                (repo, 544, 1),
                no_kwargs,
                prompt_paths.CLEAR,
                None,
            ),
            (
                "a_renamed_prompt_file_is_held",
                listed(
                    [
                        {
                            "filename": "archive/reviewer.md",
                            "previous_filename": "prompts/reviewer.md",
                        }
                    ]
                ),
                (repo, 544, 1),
                no_kwargs,
                prompt_paths.HOLD,
                None,
            ),
            # A 3,001-file PR may have dropped its one prompt file from the list.
            (
                "a_truncated_list_is_unknown_never_clear/3001",
                listed(files),
                (repo, 544, 3001),
                no_kwargs,
                prompt_paths.UNKNOWN,
                None,
            ),
            (
                "a_truncated_list_is_unknown_never_clear/1",
                listed(files),
                (repo, 544, 1),
                no_kwargs,
                prompt_paths.CLEAR,
                None,
            ),
            (
                "a_nameless_entry_is_unknown_never_clear",
                listed([{}]),
                (repo, 544, 1),
                no_kwargs,
                prompt_paths.UNKNOWN,
                None,
            ),
            # One slow read must not end the pass before later PRs are read.
            (
                "a_timeout_defers_instead_of_stopping_the_scan",
                {"side_effect": subprocess.TimeoutExpired("gh api", 40)},
                (repo, 544, 1),
                no_kwargs,
                prompt_paths.UNKNOWN,
                None,
            ),
            # A transient GitHub error must not authorize the merge it once did.
            (
                "a_failed_read_is_unknown_never_clear",
                {"side_effect": RuntimeError("boom")},
                (repo, 544, 1),
                no_kwargs,
                prompt_paths.UNKNOWN,
                2,
            ),
            # The list entry's count is not trusted by presence alone.
            (
                "a_missing_changed_count_is_read_from_the_pull_request",
                {"new": missing_count},
                (repo, 544),
                no_kwargs,
                prompt_paths.UNKNOWN,
                None,
            ),
            # 3,001 files never fit the list, so the trees decide it.
            (
                "a_huge_code_pull_request_clears_through_the_trees",
                {"new": huge_code},
                (repo, 544),
                {"base": "main", "head": "head"},
                prompt_paths.CLEAR,
                None,
            ),
            # The count read is a one-row list, and its count is used.
            (
                "a_code_pull_request_without_a_list_count_is_clear",
                {"new": counted_code},
                (repo, 544),
                no_kwargs,
                prompt_paths.CLEAR,
                None,
            ),
            # No count means no completeness, and no completeness means no merge.
            (
                "a_failed_changed_count_read_is_unknown",
                {"new": failed_count},
                (repo, 544),
                no_kwargs,
                prompt_paths.UNKNOWN,
                None,
            ),
            (
                "the_pinned_head_decides_the_paths",
                {"new": pinned_head},
                (self.REPO, 7, 1),
                {"base": "main", "head": self.HEAD},
                prompt_paths.HOLD,
                None,
            ),
            (
                "an_unreadable_base_pin_is_unknown",
                listed([]),
                ("o/r", 1),
                {"base": "main", "head": "h"},
                prompt_paths.UNKNOWN,
                None,
            ),
        )
        for case, gh_kwargs, args, kwargs, expected, read_calls in cases:
            self.coordq._base_pins.clear()
            with self.subTest(case=case):
                with patch.object(self.coordq, "gh_json", **gh_kwargs) as read:
                    self.assertEqual(
                        self.coordq.gate_prompt_state(*args, **kwargs), expected
                    )
                if read_calls is not None:
                    self.assertEqual(read.call_count, read_calls)

        with self.subTest(case="the_base_branch_is_pinned_once"):
            self.coordq._base_pins.clear()
            reads = []

            def gh(endpoint):
                reads.append(endpoint)
                return [{"object": {"sha": "m" * 40}}]

            with patch.object(self.coordq, "gh_json", gh):
                first = self.coordq.pinned_base("o/r", "main")
                self.assertEqual(self.coordq.pinned_base("o/r", "main"), first)
            self.assertEqual(reads, ["repos/o/r/git/ref/heads/main"])

        with self.subTest(case="the_open_pulls_read_is_never_served_from_the_cache"):
            seen = {}

            def run(argv, **kwargs):
                seen[argv[-1]] = kwargs.get("fresh")
                return subprocess.CompletedProcess(argv, 0, "[[]]", "")

            with patch.object(self.coordq.gh_gateway, "run", run):
                self.coordq.gh_json("repos/o/r/pulls?state=open&per_page=100")
                self.coordq.gh_json("repos/o/r/issues/9/comments?per_page=100")
            self.assertIs(seen["repos/o/r/pulls?state=open&per_page=100"], True)
            self.assertIs(seen["repos/o/r/issues/9/comments?per_page=100"], False)

        import gh_gateway

        other = "b" * 40
        immutable = (
            ("kept", ["gh", "api", f"repos/o/r/git/trees/{SHA}"], True),
            ("kept", ["gh", "api", f"repos/o/r/git/trees/{SHA}?recursive=1"], True),
            ("kept", ["gh", "api", f"repos/o/r/compare/{SHA}...{other}"], True),
            (
                "kept",
                ["gh", "api", f"repos/o/r/contents/evidence/x.md?ref={SHA}"],
                True,
            ),
            ("moving", ["gh", "api", "repos/o/r/git/trees/main"], False),
            ("moving", ["gh", "api", "repos/o/r/compare/main..." + other], False),
            ("moving", ["gh", "api", "repos/o/r/contents/x.md?ref=main"], False),
            (
                "moving",
                ["gh", "api", f"repos/o/r/commits/{SHA}/statuses?per_page=100"],
                False,
            ),
            ("moving", ["gh", "api", "repos/o/r/git/ref/heads/main"], False),
            ("post", ["gh", "api", "-X", "POST", f"repos/o/r/git/trees/{SHA}"], False),
        )
        for kind, argv, expected in immutable:
            with self.subTest(
                case="only_reads_of_full_shas_are_kept_for_long",
                kind=kind,
                route=argv[-1],
            ):
                check = self.assertTrue if expected else self.assertFalse
                check(gh_gateway.immutable(argv))

    def gate_events(self, read_files, changed_count, issue_labels=None):
        """The events the queue's own gatekeeper yields for one pull request."""
        coordq = self.coordq
        head, repo = self.HEAD, self.REPO
        pull = {
            "draft": False,
            "number": 7,
            "head": {"sha": head},
            "changed_files": changed_count,
            "body": f"Refs #9\nBuilder check: PASS {head}\n",
        }
        receipt = {"kind": "receipt", "attempt": 1, "requestId": "req-1"}
        comment = {
            "user": {"login": "me"},
            "body": "attempt 1\n<!-- coordinator-ticket "
            + json.dumps(receipt)
            + " -->",
        }

        def fake_gh(endpoint):
            if "/files" in endpoint:
                return read_files()
            if endpoint.startswith(f"repos/{repo}/pulls"):
                return [dict(pull)]
            if endpoint.endswith("/comments?per_page=100"):
                return [comment]
            if issue_labels is not None and endpoint.startswith(
                f"repos/{repo}/issues/"
            ):
                return {"labels": [{"name": name} for name in issue_labels]}
            if endpoint.startswith(f"repos/{repo}/commits/"):
                return []
            raise AssertionError(f"unexpected endpoint {endpoint}")

        quiet = types.SimpleNamespace(returncode=0, stdout="me\n", stderr="")
        fake_subprocess = types.SimpleNamespace(
            run=lambda *a, **k: quiet, SubprocessError=subprocess.SubprocessError
        )
        # The lane's round count is not what this test is about, and the live
        # ledger is not read here: an empty one keeps the gatekeep path
        # hermetic.
        with (
            patch.object(coordq, "subprocess", fake_subprocess),
            patch.object(coordq.gh_gateway, "run", return_value=quiet),
            patch.object(
                coordq.gh_gateway, "cached_login", lambda _directory, read: read()
            ),
            patch.object(
                coordq,
                "reviewer_model",
                return_value={
                    "providerInstanceId": "openai-api",
                    "model": "openai/gpt-6.2-astra",
                },
            ),
            patch.object(coordq, "gh_json", fake_gh),
            patch.object(coordq, "load_receipts", return_value={"req-1": "thread-1"}),
            patch.object(
                coordq,
                "read_builder_thread",
                return_value=(
                    {"providerInstanceId": "codex", "model": "gpt-6.2-astra"},
                    [],
                ),
            ),
            patch.object(coordq, "builder_thread_for_issue", return_value="thread-1"),
            patch.object(coordq, "lane_ledger", return_value={}),
            patch(
                "builtins.open", side_effect=AssertionError("live filesystem forbidden")
            ),
            redirect_stderr(io.StringIO()),
        ):
            return list(
                coordq.gate_candidates(
                    {"repos": {repo: {"key": "T", "projectId": "P"}}}
                )
            )

    def gatekeep(self, changed, issue_labels=()):
        """The gate the queue's own gatekeeper would queue, for one file list."""
        rows = [{"filename": path, "additions": 1, "deletions": 0} for path in changed]
        events = self.gate_events(lambda: rows, len(changed), issue_labels)
        messages = [
            event["args"]["message"] for event in events if event["kind"] == "candidate"
        ]
        self.assertEqual(len(messages), 1)
        return messages[0]

    def backstop_message(self, labels):
        coordq = self.coordq
        head = self.HEAD
        pr = {
            "number": 7,
            "head": {"sha": head},
            "base": {"ref": "main"},
            "changed_files": 1,
            "labels": [],
            "body": f"Refs #9\nBuilder check: PASS {head}\n",
        }
        model = {"instanceId": "codex", "model": "gpt-6.2-astra"}
        with (
            patch.object(coordq, "builder_thread_for_issue", return_value=None),
            patch.object(coordq, "backstop_model", return_value=model),
            patch.object(coordq, "publisher_checks", return_value=[]),
            patch.object(coordq, "gate_proof", return_value=("none", "", "")),
            patch.object(coordq, "gate_prompt_state", return_value=prompt_paths.CLEAR),
            patch.object(coordq, "partial_head", return_value=None),
            patch.object(coordq, "gate_sizes", return_value=None),
            patch.object(coordq, "gh_json", return_value={"labels": labels}),
        ):
            _key, args, _models = coordq.gate_request(
                self.REPO, pr, {"key": "T", "projectId": "P"}, {}, {}, "me"
            )
        return args["message"]

    def test_queued_gate_brief(self):
        settings = {"key": "MO", "projectId": "fixture"}
        model = {"instanceId": "codex", "model": "gpt-6.2-astra"}
        cases = (
            (
                "the_queued_brief_orders_the_merge/prompt",
                lambda: self.coordq.gate_args(
                    settings, MAC_OPS, 543, 544, SHA, False, model, prompt=True
                )["message"],
                ("never auto-merges",),
                (PROMPT_TASK,),
            ),
            (
                "the_queued_brief_orders_the_merge/code",
                lambda: self.coordq.gate_args(
                    settings, "shyamsivakumar/fixture", 543, 544, SHA, False, model
                )["message"],
                ("gh pr merge",),
                (TRUSTED,),
            ),
            (
                "the_gatekeep_queues_a_mergeable_gate",
                lambda: self.gatekeep(["coordinator/config/AGENT-RULES.md"]),
                ("never auto-merges",),
                (PROMPT_TASK,),
            ),
            (
                "the_gatekeep_queues_a_mergeable_gate_for_code/no_label",
                lambda: self.gatekeep(["tools/ticket"]),
                ("gh pr merge", "never auto-merges"),
                (TRUSTED,),
            ),
            (
                "the_gatekeep_queues_a_mergeable_gate_for_code/shyam_review",
                lambda: self.gatekeep(
                    ["tools/ticket"], issue_labels=("merge:shyam-review",)
                ),
                (SHYAM_MERGES,),
                (TRUSTED,),
            ),
            (
                "backstop_gate_request_ignores_shyam_review",
                lambda: self.backstop_message([{"name": "merge:shyam-review"}]),
                (SHYAM_MERGES,),
                (TRUSTED,),
            ),
            (
                "backstop_gate_request_ignores_unreadable_labels",
                lambda: self.backstop_message(None),
                (SHYAM_MERGES,),
                (TRUSTED,),
            ),
        )
        for case, message, absent, present in cases:
            with self.subTest(case=case):
                text = message()
                for fragment in absent:
                    self.assertNotIn(fragment, text)
                for fragment in present:
                    self.assertIn(fragment, text)

        # No queue entry means no brief, so no merge order can be written.
        with self.subTest(case="an_unreadable_file_list_defers_the_gate"):

            def unreadable():
                raise RuntimeError("transient GitHub error")

            events = self.gate_events(unreadable, 1)
            self.assertEqual([event["kind"] for event in events], ["skip"])
            self.assertIn("unreadable", events[0]["reason"])


class LaneDriverTest(unittest.TestCase):
    """A passing prompt change merges; loop code still waits for its label."""

    def setUp(self):
        import lane_driver

        self.lane = lane_driver
        saved = lane_driver.CFG
        lane_driver.CFG = {MAC_OPS: {"key": "MO", "projectId": "fixture"}}
        self.addCleanup(lambda: setattr(lane_driver, "CFG", saved))

    def loop_code_hold(self, enabled=True):
        import tickets_config

        return patch.object(
            tickets_config,
            "load",
            return_value={"loopCodeHold": True} if enabled else {},
        )

    def test_prompt_pull_and_pass(self):
        lane = self.lane
        code = '[[{"filename": "tools/ticket"}]]'

        def huge_code(cmd, timeout=150):
            endpoint = cmd[-1]
            if "/files?per_page=100" in endpoint:
                return '[[{"filename": "tools/ticket"}]]'
            if "/compare/" in endpoint:
                return '{"merge_base_commit": {"sha": "base"}}'
            if endpoint.endswith("/git/trees/base?recursive=1"):
                return '{"tree": [{"type": "blob", "path": "a.py", "sha": "1"}]}'
            if endpoint.endswith("/git/trees/head?recursive=1"):
                return '{"tree": [{"type": "blob", "path": "a.py", "sha": "2"}]}'
            raise AssertionError(cmd)

        def listed(output, count):
            return ({"run": {"return_value": output}}, (MAC_OPS, 544, count), {})

        pulls = (
            (
                "the_lane_reads_the_same_list/prompt",
                *listed('[[{"filename": "skills/x/SKILL.md"}]]', 1),
                prompt_paths.HOLD,
            ),
            ("the_lane_reads_the_same_list/code", *listed(code, 1), prompt_paths.CLEAR),
            (
                "a_renamed_prompt_file_is_held",
                *listed(
                    '[[{"filename": "archive/reviewer.md", '
                    '"previous_filename": "prompts/reviewer.md"}]]',
                    1,
                ),
                prompt_paths.HOLD,
            ),
            ("a_complete_list_of_code_is_clear", *listed(code, 1), prompt_paths.CLEAR),
            # A 101-file PR arrives as two pages, and page 2 still counts.
            (
                "a_multi_page_list_holds_its_prompt_file/prompt",
                *listed(
                    '[[{"filename": "tools/ticket"}],'
                    ' [{"filename": "prompts/reviewer.md"}]]',
                    2,
                ),
                prompt_paths.HOLD,
            ),
            (
                "a_multi_page_list_holds_its_prompt_file/code",
                *listed(
                    '[[{"filename": "tools/ticket"}],'
                    ' [{"filename": "docs/ticket-gate.md"}]]',
                    2,
                ),
                prompt_paths.CLEAR,
            ),
            # A 3,001-file PR of code must still merge, not defer for ever.
            (
                "a_huge_code_pull_request_merges_through_the_trees",
                {"run": {"new": huge_code}, "pr_changed_count": {"return_value": 3001}},
                (MAC_OPS, 544),
                {"base": "main", "head": "head"},
                prompt_paths.CLEAR,
            ),
            # The classification reads the pull request's own base and nothing else.
            (
                "a_prompt_change_against_the_own_base_holds",
                {"api_json": {"new": own_base_trees}},
                ("o/r", 544),
                {"base": "feature", "head": "head"},
                prompt_paths.HOLD,
            ),
            (
                "an_inherited_prompt_change_does_not_hold_code_work",
                {"api_json": {"new": inherited_trees}},
                ("o/r", 544),
                {"base": "feature", "head": "head"},
                prompt_paths.CLEAR,
            ),
        )
        for case, patches, args, kwargs, expected in pulls:
            with self.subTest(case=case), self.loop_code_hold(), ExitStack() as stack:
                for name, patch_kwargs in patches.items():
                    stack.enter_context(patch.object(lane, name, **patch_kwargs))
                self.assertEqual(lane.prompt_pull(*args, **kwargs), expected)

        def missing_count(cmd, timeout=150):
            if cmd[:2] == ["gh", "api"] and cmd[2] != "--paginate":
                self.assertEqual(cmd[2], "repos/shyamsivakumar/mac-ops/pulls/544")
                return '{"changed_files": 3001}'
            return '[{"filename": "tools/ticket"}]'

        defers = (
            # Without a count the lane cannot tell a capped list from a complete one.
            (
                "a_missing_changed_count_defers_the_pass",
                {"new": missing_count},
                (MAC_OPS, 544),
                ("next run retries",),
            ),
            # A list the lane cannot read is retried, then merged nothing on.
            (
                "an_unreadable_list_defers_the_pass",
                {"side_effect": RuntimeError("boom")},
                (MAC_OPS, 544, 1),
                ("could not be read", "next run retries"),
            ),
            # A short list may have hidden the prompt file, so it is no list.
            (
                "a_truncated_list_defers_the_pass",
                {"return_value": '[[{"filename": "tools/ticket"}]]'},
                (MAC_OPS, 544, 3001),
                ("could not be read",),
            ),
            (
                "a_timeout_defers_the_pass",
                {"side_effect": subprocess.TimeoutExpired("gh api", 40)},
                (MAC_OPS, 544, 1),
                ("next run retries",),
            ),
        )
        for case, run_kwargs, pull_args, fragments in defers:
            written = []
            with (
                self.subTest(case=case),
                self.loop_code_hold(),
                patch.object(lane, "run", **run_kwargs),
                patch.object(lane, "publish_decision", written.append),
            ):
                state = lane.prompt_pull(*pull_args)
                held = lane.prompt_pass(MAC_OPS, 544, SHA, state)
                self.assertEqual(state, prompt_paths.UNKNOWN)
                for fragment in fragments:
                    self.assertIn(fragment, held)
                self.assertEqual(written, [])

        release = [{"name": "merge:human-ok"}]
        passes = (
            # Loop code merges loose (Shyam 2026-12-03 20:10, no protected core);
            # mac-ops#1761 was held at gate PASS.
            (
                "loop_code_merges_by_default",
                {
                    "hold": False,
                    "dry": False,
                    "publish": "wrote",
                    "cfg": {lane.LOOP_REPO: {"key": "MO", "projectId": "fixture"}},
                },
                lane.LOOP_REPO,
                1761,
                "2253ab93",
                ((prompt_paths.LOOP_HOLD, (), {"is": None}),),
                None,
            ),
            # The board write is live state, so a dry run must not reach it.
            (
                "a_dry_run_writes_no_board_item",
                {"dry": True, "publish": None},
                MAC_OPS,
                544,
                SHA,
                ((prompt_paths.LOOP_HOLD, (), {"equal": "DRY hold #544 " + SHA}),),
                [],
            ),
            (
                "loop_code_waits_for_its_label",
                {"publish": "wrote"},
                MAC_OPS,
                544,
                SHA,
                (
                    (
                        prompt_paths.LOOP_HOLD,
                        (),
                        {
                            "equal": "skip #544: gate PASS, loop code change, Shyam merges"
                        },
                    ),
                    (prompt_paths.LOOP_HOLD, release, {"is": None}),
                ),
                ["prompt-merge-MO-544"],
            ),
            # Prompt, skill and playbook text merges on its verdict (Refs #1296).
            (
                "a_prompt_change_merges",
                {"publish": AssertionError("a prompt pass writes no board item")},
                MAC_OPS,
                544,
                SHA,
                ((prompt_paths.HOLD, (), {"is": None}),),
                None,
            ),
            (
                "a_code_pull_request_merges",
                {"publish": AssertionError("a code pass writes no board item")},
                MAC_OPS,
                544,
                SHA,
                ((prompt_paths.CLEAR, (), {"is": None}),),
                None,
            ),
            (
                "a_failed_board_write_is_not_a_merge_ask",
                {"dry": False, "publish": "failed"},
                MAC_OPS,
                544,
                SHA,
                (
                    (
                        prompt_paths.LOOP_HOLD,
                        (),
                        {"contains": "could not be written", "lacks": "Shyam merges"},
                    ),
                ),
                None,
            ),
        )
        for case, setup, repo, number, head, calls, written_ids in passes:
            written = []

            def publish(item, result=setup["publish"], written=written):
                if isinstance(result, Exception):
                    raise result
                written.append(item)
                return result

            with self.subTest(case=case), ExitStack() as stack:
                stack.enter_context(self.loop_code_hold(setup.get("hold", True)))
                stack.enter_context(patch.object(lane, "publish_decision", publish))
                if "dry" in setup:
                    stack.enter_context(patch.object(lane, "DRY", setup["dry"]))
                if "cfg" in setup:
                    stack.enter_context(patch.object(lane, "CFG", setup["cfg"]))
                for state, labels, expect in calls:
                    result = lane.prompt_pass(
                        repo, number, head, state, *([labels] if labels else [])
                    )
                    if "is" in expect:
                        self.assertIs(result, expect["is"])
                    if "equal" in expect:
                        self.assertEqual(result, expect["equal"])
                    if "contains" in expect:
                        self.assertIn(expect["contains"], result)
                    if "lacks" in expect:
                        self.assertNotIn(expect["lacks"], result)
                if written_ids is not None:
                    self.assertEqual([item["id"] for item in written], written_ids)

        item = lane.loop_merge_item(MAC_OPS, 544, SHA)
        with self.subTest(case="the_item_is_one_action_for_shyam"):
            self.assertEqual(item["id"], "prompt-merge-MO-544")
            self.assertEqual(item["group"], "Coordinator")
            self.assertEqual(item["kind"], "action")
            self.assertNotIn("options", item)
            self.assertIn("loop", item["title"])
            self.assertIn("gh pr merge 544 -R shyamsivakumar/mac-ops", item["why"])

        with (
            self.subTest(case="it_publishes_under_the_board_lock"),
            self.loop_code_hold(),
        ):
            import decision_queue

            board_calls = []

            def board_update(
                path, alarm_id, action, item=None, attempts=5, create=False
            ):
                board_calls.append((path, alarm_id, action, item))
                return "wrote"

            with tempfile.TemporaryDirectory() as scratch:
                decisions = Path(scratch) / "decisions.json"
                unavailable = Path(scratch) / "queue"
                unavailable.mkdir()
                with (
                    patch.object(
                        decision_queue, "queue_path", return_value=str(unavailable)
                    ),
                    patch.object(decision_queue, "was_answered", return_value=False),
                    patch.object(decision_queue.journal, "emit"),
                    patch.object(lane, "DECISIONS_PATH", str(decisions)),
                    patch.object(lane.alarms, "board_update", board_update),
                ):
                    self.assertEqual(
                        lane.publish_decision(item, queue=decision_queue), "wrote"
                    )
            self.assertEqual(
                board_calls,
                [
                    (
                        Path(scratch) / "mac-ops-owner.json",
                        "prompt-merge-MO-544",
                        "raise",
                        {"owner": "t1j", **item},
                    )
                ],
            )

    def reconcile(self, states=None, read_error=None, board_readable=True):
        """A merge ask for a settled pull request is taken down."""
        board = (
            {
                "items": [
                    {"id": "prompt-merge-MO-544"},
                    {"id": "prompt-merge-MO-545"},
                    {"id": "prompt-merge-MO-546"},
                    {"id": "unrelated"},
                ]
            }
            if board_readable
            else None
        )
        snapshot = {"repos": {MAC_OPS: {"prs": [{"number": 545}]}}}
        taken = []
        # 544 is merged, 546 is still open but fell outside the capped list.
        by_number = states or {
            544: {"state": "MERGED", "mergedAt": "2026-11-18T00:00:00Z"},
            546: {"state": "OPEN", "mergedAt": None},
        }

        def read(cmd, timeout=150):
            if read_error is not None:
                raise read_error
            return json.dumps(by_number[int(cmd[3])])

        def withdraw(item_id):
            taken.append(item_id)
            return "wrote"

        with (
            patch.object(self.lane, "run", read),
            patch.object(self.lane.alarms, "read_board", return_value=(b"", board)),
            patch.object(self.lane, "withdraw_decision", withdraw),
        ):
            removed = self.lane.reconcile_prompt_items(snapshot)
        return removed, taken

    def test_board_reconcile(self):
        merged = "prompt-merge-MO-544"
        cases = (
            # The pull request's own state says it is settled.
            (
                "a_merged_prompt_request_is_taken_down",
                {},
                False,
                {"taken": [merged], "removed": 1},
            ),
            (
                "a_closed_prompt_request_is_taken_down",
                {
                    "states": {
                        544: {"state": "CLOSED", "mergedAt": None},
                        546: {"state": "CLOSED", "mergedAt": None},
                    }
                },
                False,
                {"taken": [merged, "prompt-merge-MO-546"], "removed": 2},
            ),
            # Absence from a 200-row snapshot is not proof of closure.
            (
                "an_open_request_outside_the_capped_list_stays",
                {},
                False,
                {"absent": ["prompt-merge-MO-546"], "removed": 1},
            ),
            # A state that did not come back is not a closed pull request.
            (
                "an_unread_state_leaves_the_card",
                {"read_error": RuntimeError("gh failed")},
                False,
                {"taken": [], "removed": 0},
            ),
            (
                "an_open_prompt_request_stays",
                {},
                False,
                {"absent": ["prompt-merge-MO-545"]},
            ),
            ("someone_elses_item_is_left_alone", {}, False, {"absent": ["unrelated"]}),
            ("a_dry_run_takes_nothing_down", {}, True, {"taken": [], "removed": 0}),
            (
                "an_unreadable_board_is_not_an_error",
                {"board_readable": False},
                False,
                {"removed": 0},
            ),
        )
        for case, kwargs, dry, expect in cases:
            with (
                self.subTest(case=case),
                patch.object(self.lane, "DRY", True) if dry else nullcontext(),
            ):
                removed, taken = self.reconcile(**kwargs)
                if "removed" in expect:
                    self.assertEqual(removed, expect["removed"])
                if "taken" in expect:
                    self.assertEqual(taken, expect["taken"])
                for item_id in expect.get("absent", ()):
                    self.assertNotIn(item_id, taken)

    def merge(self, before, after):
        """Merge #544 with the base reading `before`, and `after` once merged."""
        calls, published = [], []
        base = {"now": before}

        def command(cmd, timeout=150):
            calls.append(cmd)
            if cmd[:3] == ["gh", "pr", "merge"]:
                base["now"] = after
                return ""
            if (
                cmd[:2] == ["gh", "pr"]
                and "view" in cmd
                and any("baseRefName" in str(part) for part in cmd)
            ):
                return '{{"baseRefName": "{}", "headRefOid": "{}"}}'.format(
                    base["now"], SHA
                )
            return ""

        with (
            patch.object(self.lane, "run", command),
            patch.object(
                self.lane,
                "publish_decision",
                lambda item: (published.append(item), "wrote")[1],
            ),
        ):
            merged, note = self.lane.merge_on_reviewed_base(MAC_OPS, 544, SHA, "main")
        return merged, note, calls, published

    def test_merge_on_reviewed_base(self):
        moved = "release/next"
        merged_note = "#544: merged " + SHA
        cases = (
            # A merge that landed on another base reaches Shyam as a board item.
            (
                "a_merge_that_landed_on_the_reviewed_base_stands",
                "main",
                "main",
                {"merged": True, "published_ids": [], "note": merged_note},
            ),
            (
                "a_merge_that_landed_elsewhere_reaches_shyam",
                "main",
                moved,
                {
                    "merged": False,
                    "note_has": "critical",
                    "published_ids": ["base-moved-MO-544"],
                    "published_kind": "action",
                    "published_title_has": moved,
                },
            ),
            # A pull request is merged only when its base is still the reviewed one.
            (
                "a_merge_on_the_reviewed_base_is_issued",
                "main",
                "main",
                {"merged": True, "note": merged_note, "merges": 1},
            ),
            # The merge cannot enforce the base, so a moved base is refused.
            (
                "a_moved_base_merges_nothing",
                moved,
                moved,
                {"merged": False, "note_has": "nothing merged", "merges": 0},
            ),
            # No merge is issued, so there is nothing to take back.
            (
                "a_moved_base_reverts_nothing",
                moved,
                moved,
                {"merged": False, "reverts": 0},
            ),
            # No `gh` call pins the base, so the pre-merge read covers only the
            # interval before it. A pull request that lands on another base is
            # reported as one, and the caller closes and fast-forwards nothing.
            (
                "a_retarget_after_the_merge_is_reported_not_merged",
                "main",
                moved,
                {
                    "merged": False,
                    "note_has": "not the reviewed main",
                    "published_ids": ["base-moved-MO-544"],
                    "merges": 1,
                },
            ),
            # One read guards the interval before the merge, one the merge itself.
            (
                "the_base_is_read_before_and_after_the_merge",
                "main",
                "main",
                {"views_around_merge": True},
            ),
        )
        for case, before, after, expect in cases:
            with self.subTest(case=case):
                merged, note, calls, published = self.merge(before, after)
                merges = [c for c in calls if c[:3] == ["gh", "pr", "merge"]]
                if "merged" in expect:
                    self.assertIs(merged, expect["merged"])
                if "note" in expect:
                    self.assertEqual(note, expect["note"])
                if "note_has" in expect:
                    self.assertIn(expect["note_has"], note)
                if "published_ids" in expect:
                    self.assertEqual(
                        [item["id"] for item in published], expect["published_ids"]
                    )
                if "published_kind" in expect:
                    self.assertEqual(published[0]["kind"], expect["published_kind"])
                if "published_title_has" in expect:
                    self.assertIn(expect["published_title_has"], published[0]["title"])
                if "merges" in expect:
                    self.assertEqual(len(merges), expect["merges"])
                if "reverts" in expect:
                    self.assertEqual([c for c in calls if "revert" in " ".join(c)], [])
                if "views_around_merge" in expect:
                    views = [c for c in calls if c[:2] == ["gh", "pr"] and "view" in c]
                    self.assertEqual(len(views), 2)
                    merge_at = calls.index(merges[0])
                    self.assertLess(calls.index(views[0]), merge_at)
                    self.assertGreater(calls.index(views[1]), merge_at)
