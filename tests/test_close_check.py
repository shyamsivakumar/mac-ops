"""The close checklist that runs before the coordinator closes a ticket."""
import importlib.util
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import SimpleNamespace
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "coordinator" / "bin"
if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))


def load(path, name):
    loader = SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def close_check():
    return load(BIN / "close_check.py", "close_check")


class ScopeTest(unittest.TestCase):
    def test_scope_tokens(self):
        check = close_check()
        includes = [
            ("the_ticket_names_its_files", "In: the fix-check path in lane_driver.py skips herdr/* branches.",
             ("lane_driver.py", "herdr/*")),
        ]
        equals = [
            ("a_dotfile_path_keeps_its_leading_dot",
             "In: `.claude/hooks/config.json` and (a/b.py). Not e.g. 3.9 or Foo.swift.",
             {".claude/hooks/config.json", "a/b.py", "Foo.swift"}),
            ("an_excluded_file_is_not_a_permission",
             "In: `close_check.py`. Out of scope: `gate_policy.py`.", {"close_check.py"}),
            # A later section is background once the ticket declares its scope. The declaration is the
            # permission: a file named in a later section is a reference, not a permission.
            ("a_heading_does_not_widen_a_declared_scope",
             "## Scope and non-goals\nIn: `close_check.py`. Out: `gate_policy.py`\n\n"
             "## Files\n`close_check.py` and `lane_driver.py`.\n", {"close_check.py"}),
            # The gate's counterexample: the context names another file.
            ("a_background_reference_is_not_a_permission",
             "In: src/parser.py\n\n## Context\nsrc/legacy.py calls the parser\n", {"src/parser.py"}),
            # A top-level directory is a declaration too. "In: src/" has no component after the slash, and it
            # still bounds every path under it.
            ("a_top_level_directory_declaration_bounds_the_scope", "In: src/\n", {"src/"}),
            # A declared directory of the repository says where the change is.
            ("a_declared_directory_bounds_the_scope", "In: coordinator/bin/\n", {"coordinator/bin/"}),
            # A phrase that forbids no file excludes no file. "builders and gates never file follow-up issues"
            # forbids a practice, not a file, so the file the same line names is still in scope.
            ("a_prohibition_phrase_excludes_only_what_it_forbids",
             "In: coordinator/config/AGENT-RULES.md. Add the missing decision: builders "
             "and gates never file follow-up issues.", {"coordinator/config/AGENT-RULES.md"}),
            ("a_without_clause_excludes_only_what_it_names",
             "In: Change src/a.py without changing src/b.py.", {"src/a.py"}),
            ("a_prohibition_before_a_without_clause_still_excludes/must_not_change",
             "In: src/b.py. src/a.py must not change.", {"src/b.py"}),
            ("a_prohibition_before_a_without_clause_still_excludes/do_not_touch",
             "In: src/b.py. Do not touch src/a.py.", {"src/b.py"}),
            ("a_without_clause_inside_an_out_section_stays_excluded",
             "In: src/a.py.\n\n## Out of scope\n- src/b.py, without changing src/c.py.\n", {"src/a.py"}),
            # The gate's counterexample: the scope is declared by a heading. A ticket that declares its scope
            # under a heading is judged by that section, so a file named in the context section is a reference
            # and not a permission.
            ("a_scope_heading_declares_the_scope",
             "## Scope\nOnly src/parser.py.\n\n## Context\nsrc/legacy.py calls the parser.\n",
             {"src/parser.py"}),
            ("a_home_path_is_not_a_path_in_this_repository",
             "Source: ~/Code/inbox/2026-11-17-ideas.md, requested by Shyam.", set()),
            ("a_url_query_does_not_permit_the_swift_file",
             "In: the issue: https://example.org/?file=Foo.swift", set()),
            ("a_dockerfile_path_stays_one_path", "In: docker/Dockerfile.web", {"docker/Dockerfile.web"}),
            ("a_name_that_ends_in_dockerfile_is_untouched", "In: MyDockerfile.py", {"MyDockerfile.py"}),
            ("a_sentence_ending_after_the_name_still_names_it",
             "In: the sheet: TRSourceImportSheet.swift.", {"TRSourceImportSheet.swift"}),
            ("a_trailing_hyphen_still_names_the_file", "In: Foo.swift-only", {"Foo.swift"}),
        ]
        excludes = [
            # An exclusion holds to the end of its section. "Out of scope:" followed by a bullet list excludes
            # every file the list names: the list continues the exclusion the heading began.
            ("a_markdown_list_under_an_exclusion_heading_is_excluded",
             "Change `close_check.py`.\n\n## Out of scope:\n- `gate_policy.py`\n- `ticket`\n",
             ("gate_policy.py", "ticket")),
            ("an_excluded_dockerfile_variant_is_not_a_permission",
             "In: `close_check.py`. Out of scope: `Dockerfile.dashboard`.", ("Dockerfile.dashboard",)),
            ("a_longer_name_does_not_permit_the_swift_file/template",
             "In: the new template: Foo.swift.template.", ("Foo.swift",)),
            ("a_longer_name_does_not_permit_the_swift_file/directory",
             "In: the template directory: Foo.swift/assets/.", ("Foo.swift",)),
        ]
        exclusions = [
            ("a_dotfile_path_keeps_its_leading_dot", "`.env.py`.", False, {".env.py"}),
            ("a_without_clause_inside_an_out_section_stays_excluded",
             "In: src/a.py.\n\n## Out of scope\n- src/b.py, without changing src/c.py.\n", True,
             {"src/b.py", "src/c.py"}),
        ]
        permits = [
            ("a_dockerfile_variant_is_a_file_token",
             "In: the dashboard image copies the new module. Files: Dockerfile.dashboard",
             "Dockerfile.dashboard", "Dockerfile.dashboard"),
            # The shape of the ticket that found this: an iOS ticket declares the component it changes by its
            # bare name, and the changed path carries the package directory in front of it.
            ("a_ticket_can_name_a_swift_file",
             "## Scope and non-goals\n\n"
             "Change only the platform option list in TRSourceImportSheet.swift and record "
             "the deliberate Studio departure in docs/DESIGN.md.",
             "TRSourceImportSheet.swift",
             "Packages/TuneriseDesign/Sources/TuneriseDesign/Components/TRSourceImportSheet.swift"),
        ]
        for label, text, names in includes:
            with self.subTest(table="includes", case=label):
                tokens = check.scope_tokens(text)
                for name in names:
                    self.assertIn(name, tokens)
        for label, text, expected in equals:
            with self.subTest(table="equals", case=label):
                self.assertEqual(check.scope_tokens(text), expected)
        for label, ticket, names in excludes:
            with self.subTest(table="excludes", case=label):
                tokens = check.scope_tokens(ticket)
                for name in names:
                    self.assertNotIn(name, tokens)
        for label, text, split, expected in exclusions:
            with self.subTest(table="exclusion_tokens", case=label):
                if split:
                    _, text = check.scope_texts(text)
                self.assertEqual(check.exclusion_tokens(text), expected)
        for label, text, token, path in permits:
            with self.subTest(table="permits", case=label):
                tokens = check.scope_tokens(text)
                self.assertIn(token, tokens)
                self.assertTrue(check.names_a_scope(tokens))
                ok, _ = check.in_scope(path, tokens)
                self.assertTrue(ok)

    def test_in_scope(self):
        check = close_check()
        cb = ["coordinator/bin/close_check.py"]
        cases = [
            ("a_named_file_is_in_scope", ("coordinator/overnight/lane_driver.py", {"lane_driver.py"}), {}, True),
            ("a_named_directory_holds_its_files", ("coordinator/bin/ticket", {"coordinator/bin"}), {}, True),
            ("a_glob_matches", ("coordinator/mods/herdr/x.js", {"coordinator/mods/herdr/*"}), {}, True),
            ("a_file_the_ticket_never_names_is_out_of_scope",
             ("coordinator/mods/cockpit/ui.js", {"lane_driver.py"}), {}, False),
            ("evidence_travels_with_the_change",
             ("evidence/MO-1077/check-proof.md", set()), {"evidence": "evidence/MO-1077"}, True),
            # A pull request adds evidence of its own ticket only. A change scoped to one file cannot rewrite
            # another ticket's proof file and still pass the scope item, so the automatic allowance is the
            # ticket's own evidence directory and nothing wider.
            ("another_tickets_evidence_is_out_of_scope/other",
             ("evidence/MO-521/check-proof.md", set()), {"evidence": "evidence/MO-524"}, False),
            ("another_tickets_evidence_is_out_of_scope/own",
             ("evidence/MO-524/check-proof.md", set()), {"evidence": "evidence/MO-524"}, True),
            # With no ticket there is no evidence directory. A pull request with no ticket has its proof file
            # at the default path, so `evidence/` as a whole is never the ticket's own.
            ("a_ticket_that_names_no_evidence_authorizes_no_evidence_directory",
             ("evidence/MO-521/check-proof.md", set()), {"evidence": ""}, False),
            ("a_test_of_a_changed_file_is_in_scope", ("tests/test_close_check.py", set(), cb), {}, True),
            ("a_test_of_something_else_is_out_of_scope", ("tests/test_alarm_panel.py", set(), cb), {}, False),
            # A pull request cannot supply the file that ties its own test. Adding `evidence/alarm_panel.md`
            # and `tests/test_alarm_panel.py` to a change scoped to `close_check.py` must fail: evidence is
            # not a source, and the test names nothing the change touches.
            ("evidence_cannot_authorize_a_test_change",
             ("tests/test_alarm_panel.py", {"close_check.py"}, cb + ["evidence/alarm_panel.md"]), {}, False),
            # A shared prefix is not a relationship.
            ("a_test_with_a_similar_name_is_out_of_scope",
             ("tests/test_close_window.py", {"close_check.py"}, cb), {}, False),
            ("a_test_with_the_same_name_is_in_scope",
             ("tests/test_close_check.py", {"close_check.py"}, cb), {}, True),
            # A fixture that carries the name of a source is not its test.
            ("the_inferred_test_allowance_reaches_test_files_only/fixture",
             ("tests/fixtures/close_check.json", {"close_check.py"}, ["src/close_check.py"]), {}, False),
            ("the_inferred_test_allowance_reaches_test_files_only/test",
             ("tests/test_close_check.py", {"close_check.py"}, ["src/close_check.py"]), {}, True),
            ("the_base_dockerfile_does_not_cover_a_variant",
             ("Dockerfile.dashboard", {"Dockerfile"}), {}, False),
        ]
        evidence_dirs = [
            ("a_ticket_that_names_no_evidence_authorizes_no_evidence_directory/default_path",
             "evidence/check-proof.md", ""),
            ("a_ticket_that_names_no_evidence_authorizes_no_evidence_directory/ticket_path",
             "evidence/MO-524/check-proof.md", "evidence/MO-524"),
        ]
        for label, args, kwargs, expected in cases:
            with self.subTest(table="in_scope", case=label):
                ok, _ = check.in_scope(*args, **kwargs)
                if expected:
                    self.assertTrue(ok)
                else:
                    self.assertFalse(ok)
        for label, path, expected in evidence_dirs:
            with self.subTest(table="evidence_dir", case=label):
                self.assertEqual(check.evidence_dir(path), expected)

    def test_item_scope(self):
        check = close_check()
        clause = "In: close_check.py. Existing tests that pin it may change only as far as this needs."
        close_path = "coordinator/bin/close_check.py"
        policy = "coordinator/bin/gate_policy.py"
        driver = "coordinator/overnight/lane_driver.py"
        alarm = "tests/test_alarm_panel.py"
        cases = [
            # The clause keeps its restriction. "Existing tests ... may change only as far as this needs"
            # allows the tests that pin what the change changes. A test of something else is out of scope even
            # with the clause, and the ticket has to name that test for it to be in scope.
            ("the_ticket_clause_does_not_allow_an_unrelated_test", clause, [alarm], check.FAIL, (alarm,)),
            ("a_ticket_that_names_the_test_puts_it_in_scope",
             "In: close_check.py and tests/test_alarm_panel.py.", [close_path, alarm], check.PASS, ()),
            # An exclusion is not permission.
            ("a_file_the_ticket_excludes_is_out_of_scope",
             "In: `close_check.py`. Out of scope: `gate_policy.py`.", [close_path, policy],
             check.FAIL, (policy,)),
            ("a_markdown_list_under_an_exclusion_heading_is_excluded",
             "Change `close_check.py`.\n\n## Out of scope:\n- `gate_policy.py`\n- `ticket`\n",
             [close_path, policy], check.FAIL, (policy,)),
            ("a_heading_does_not_widen_a_declared_scope",
             "## Scope and non-goals\nIn: `close_check.py`. Out: `gate_policy.py`\n\n"
             "## Files\n`close_check.py` and `lane_driver.py`.\n", [close_path, driver], check.FAIL, (driver,)),
            ("a_background_reference_is_not_a_permission",
             "In: src/parser.py\n\n## Context\nsrc/legacy.py calls the parser\n",
             ["src/parser.py", "src/legacy.py"], check.FAIL, ("src/legacy.py",)),
            ("a_top_level_directory_declaration_bounds_the_scope/inside",
             "In: src/\n", ["src/parser.py"], check.PASS, ()),
            ("a_top_level_directory_declaration_bounds_the_scope/outside",
             "In: src/\n", ["src/parser.py", "srcfoo/other.py"], check.FAIL, ("srcfoo/other.py",)),
            # A rename cannot carry an out-of-scope file into scope. The file a rename came from is judged as
            # well as the file it is now.
            ("a_rename_is_judged_on_both_paths", "In: src/new.py\n\n## Out of scope\nlegacy/old.py\n",
             ["src/new.py", "legacy/old.py"], check.FAIL, ("legacy/old.py",)),
            ("a_declared_directory_bounds_the_scope/inside",
             "In: coordinator/bin/\n", ["coordinator/bin/ticket"], check.PASS, ()),
            ("a_declared_directory_bounds_the_scope/outside",
             "In: coordinator/bin/\n", ["coordinator/bin/ticket", driver], check.FAIL, (driver,)),
            ("a_prohibition_of_a_change_excludes_that_change",
             "Change close_check.py. Must not change coordinator/bin/gate_policy.py.",
             [close_path, policy], check.FAIL, (policy,)),
            ("a_without_clause_excludes_from_without_on",
             "In:\n- `src/a.py`: move it without changing its behavior.\n", ["src/a.py"], check.PASS, ()),
            # No string ties a test to a change. A pull request can add a value to a file the ticket allows
            # and the same value to an unrelated test. The test is still out of scope: a test changes when the
            # ticket names it, or when it is the test of a file the change touches.
            ("a_copied_string_does_not_tie_a_test", clause, [close_path, alarm], check.FAIL, (alarm,)),
            # The gate's counterexample, verbatim. The ticket names `close_check.py` and allows its existing
            # tests to change. The change adds `UNUSED = "alarm-panel-value"` to the allowed file, and an
            # unrelated test carries that string. The test is still out of scope: a string is not a
            # relationship, whether the change introduced it or not.
            ("a_copied_value_in_an_allowed_file_authorizes_no_test", clause, [close_path, alarm], check.FAIL,
             (alarm,)),
            # An exclusion written inline holds under a heading beneath it. "Out of scope:" inside "## Scope"
            # excludes what follows, and the "### Protected files" heading under it does not end that.
            ("an_inline_exclusion_survives_a_child_heading",
             "## Scope\nIn: src/\nOut of scope:\n### Protected files\nsrc/private.py\n",
             ["src/parser.py", "src/private.py"], check.FAIL, ("src/private.py",)),
            # An "In:" bullet under an exclusion does not permit the file. The exclusion holds throughout its
            # section: a marker written inside it cannot turn the file it names into a permission.
            ("an_inline_marker_does_not_lift_the_enclosing_exclusion",
             "In: src/\n## Out of scope\n- In: legacy/config.py\n",
             ["src/parser.py", "legacy/config.py"], check.FAIL, ("legacy/config.py",)),
            # A heading under an exclusion cannot permit what it holds. "### Scope" inside "## Out of scope"
            # does not make the files beneath it permitted: the exclusion holds until a sibling or a higher
            # heading ends it.
            ("a_nested_scope_heading_does_not_lift_the_exclusion",
             "In: src/\n## Out of scope\n### Scope\nsrc/legacy.py\n",
             ["src/parser.py", "src/legacy.py"], check.FAIL, ("src/legacy.py",)),
            # A subsection does not take the enclosing section's intent away. "### Non-goals" and "###
            # Protected files" are siblings inside "## Out of scope", so the second one is still excluded.
            ("a_sibling_heading_restores_the_enclosing_exclusion",
             "In: src/\n## Out of scope\n### Non-goals\nsrc/old.py\n### Protected files\nsrc/legacy.py\n",
             ["src/parser.py", "src/legacy.py"], check.FAIL, ("src/legacy.py",)),
            # A heading under a section belongs to that section. "### Protected files" sits inside "## Out of
            # scope", so the file it names stays excluded even though the declared directory would otherwise
            # cover it.
            ("a_nested_heading_keeps_the_enclosing_exclusion",
             "## Scope\nIn: coordinator/bin/\n## Out of scope\n### Protected files\n"
             "coordinator/bin/gate_policy.py\n", ["coordinator/bin/ticket", policy], check.FAIL, (policy,)),
            ("a_scope_heading_declares_the_scope",
             "## Scope\nOnly src/parser.py.\n\n## Context\nsrc/legacy.py calls the parser.\n",
             ["src/parser.py", "src/legacy.py"], check.FAIL, ("src/legacy.py",)),
            # A ticket that declares no scope cannot be judged, so it fails.
            ("a_ticket_without_a_declaration_fails_closed",
             "## Context\nsrc/legacy.py calls the parser.\n", ["src/legacy.py"], check.FAIL,
             ("cannot be judged",)),
            ("the_scope_item_fails_and_names_the_file", "In: lane_driver.py.",
             [driver, "coordinator/mods/cockpit/ui.js"], check.FAIL, ("coordinator/mods/cockpit/ui.js",)),
            ("a_ticket_that_names_no_path_cannot_be_judged_and_fails",
             "Nothing here names a file.", ["a.py"], check.FAIL, ("cannot be judged",)),
            # A qualified exclusion names one file, not every file of its name. A ticket that permits
            # `src/config.py` and excludes `legacy/config.py` keeps its permission: the two paths differ, so
            # the exclusion reaches only the file it names.
            ("a_qualified_exclusion_does_not_reach_another_directory/inside",
             "In: src/config.py. Out: legacy/config.py.", ["src/config.py"], check.PASS, ()),
            ("a_qualified_exclusion_does_not_reach_another_directory/outside",
             "In: src/config.py. Out: legacy/config.py.", ["legacy/config.py"], check.FAIL, ()),
            # A bare name carries no directory, so it names every file of it.
            ("a_bare_exclusion_still_reaches_a_qualified_path",
             "In: src/config.py. Out: config.py.", ["src/config.py"], check.FAIL, ()),
            ("a_home_path_is_not_a_path_in_this_repository",
             "Source: ~/Code/inbox/2026-11-17-ideas.md, requested by Shyam.", [close_path], check.FAIL, ()),
            ("a_ticket_that_names_only_a_directory_cannot_be_judged",
             "The change lands in coordinator/overnight and anthropics/claude-cookbooks.",
             [close_path], check.FAIL, ()),
            ("a_ticket_that_names_a_file_in_another_directory_still_judges",
             "The board's state is decisions.json.", [driver], check.FAIL, ()),
            ("a_swift_file_the_ticket_never_names_stays_out",
             "In: the add-source sheet: TRSourceImportSheet.swift.",
             ["App/Shared/HomeView.swift", "TRSourceImportSheet.swift"], check.FAIL,
             ("App/Shared/HomeView.swift",)),
            ("an_excluded_swift_file_is_not_a_permission",
             "In: the sources list: src/. Out: HomeView.swift.", ["src/HomeView.swift"], check.FAIL,
             ("the ticket excludes it",)),
            ("a_longer_name_does_not_permit_the_swift_file/template",
             "In: the new template: Foo.swift.template.", ["App/Foo.swift"], check.FAIL, ()),
            ("a_longer_name_does_not_permit_the_swift_file/directory",
             "In: the template directory: Foo.swift/assets/.", ["App/Foo.swift"], check.FAIL, ()),
            ("a_url_query_does_not_permit_the_swift_file",
             "In: the issue: https://example.org/?file=Foo.swift", ["App/Foo.swift"], check.FAIL, ()),
            ("a_bold_name_still_permits_the_file",
             "In: **Foo.swift** and docs/x.md", ["App/Foo.swift", "docs/x.md"], check.PASS, ()),
        ]
        for label, ticket, changed, status, detail_in in cases:
            with self.subTest(case=label):
                item = check.item_scope(ticket, changed)
                self.assertEqual(item["status"], status)
                if status == check.FAIL:
                    self.assertNotIn("pass", item["status"])
                for text in detail_in:
                    self.assertIn(text, item["detail"])

    def test_fetch_files(self):
        check = close_check()
        page = [{"filename": f"src/file{index}.py"} for index in range(100)]
        cases = [
            {"case": "the_files_of_a_rename_carry_both_paths",
             "gh": {"return_value": [{"filename": "src/new.py", "previous_filename": "legacy/old.py"},
                                     {"filename": "src/other.py"}]},
             "changed": ["src/new.py", "src/other.py"],
             "scope": ["src/new.py", "legacy/old.py", "src/other.py"]},
            # A pull request with more files than a page holds is read whole.
            {"case": "the_files_are_read_past_the_first_page",
             "gh": {"side_effect": [page, [{"filename": "src/last.py"}]]},
             "changed_count": 101, "scope_has": "src/last.py", "calls": 2},
            # The pages that end early are not the whole diff. A pull request that changes more files than the
            # pages hold has a diff nobody read, so the scope cannot be judged.
            {"case": "the_files_read_are_compared_with_the_files_the_pull_request_changes",
             "gh": {"side_effect": [page, []]}, "kwargs": {"expected": 101},
             "unread": True, "error_in": ("101",), "detail_in": ()},
            # The diff is not known when its pages are not read to the end. A page that times out must not
            # read as the end of the diff, or a file on the page that was not read would never be judged.
            {"case": "a_page_that_cannot_be_read_fails_the_scope",
             "gh": {"side_effect": [page, RuntimeError("the read timed out")]},
             "unread": True, "error_in": (), "detail_in": ("not read to the end",)},
        ]
        for case in cases:
            with self.subTest(case=case["case"]):
                with patch.object(check, "gh_json", **case["gh"]) as reader:
                    changed, scope, error = check.fetch_files("a/b", 12, **case.get("kwargs", {}))
                if case.get("unread"):
                    self.assertNotEqual(error, "")
                    for text in case["error_in"]:
                        self.assertIn(text, error)
                    item = check.item_scope("In: src/", scope, "evidence/MO-524", error)
                    self.assertEqual(item["status"], check.FAIL)
                    for text in case["detail_in"]:
                        self.assertIn(text, item["detail"])
                    continue
                self.assertEqual(error, "")
                if "changed" in case:
                    self.assertEqual(changed, case["changed"])
                    self.assertEqual(scope, case["scope"])
                if "changed_count" in case:
                    self.assertEqual(len(changed), case["changed_count"])
                    self.assertIn(case["scope_has"], scope)
                    self.assertEqual(reader.call_count, case["calls"])


class DiffValuesTest(unittest.TestCase):
    """The values a change sets come from its own added lines."""

    def test_proof(self):
        check = close_check()
        header = "| Check | Command | Result | Detail |\n| --- | --- | --- | --- |\n"
        short_header = "| Check | Command | Result |\n| --- | --- | --- |\n"
        rows = [
            ("the_proof_rows_carry_the_result",
             "| Check | Command | Result | Detail |\n"
             "| --- | --- | --- | --- |\n"
             "| lane selection | `python3 x` | passed |  |\n"
             "| heavy help | `python3 y` | failed | boom |\n",
             [("lane selection", "passed"), ("heavy help", "failed")]),
            # An incomplete row is a check, not a line to drop.
            ("a_check_row_that_omits_its_result_is_carried",
             "| Check | Command | Result | Detail |\n"
             "| --- | --- | --- | --- |\n"
             "| lane selection | `python3 x` | passed |  |\n"
             "| heavy help | `python3 y` |\n",
             [("lane selection", "passed"), ("heavy help", "")]),
        ]
        checks = [
            # The header is the whole header row, so a first row that is not one is a check. A proof file with
            # no header, whose first row reads `| check | command | failed | compiler error |`, records a
            # failure. It must not be read as a header and dropped.
            ("a_headerless_proof_keeps_its_failed_row",
             "| check | command | failed | compiler error |\n| lint  | make lint | passed | |\n",
             check.FAIL, ("failed",)),
            # Every header cell counts, the detail cell too. A proof file with no header, whose first row
            # reads `| check | command | result | compiler error |`, records a check whose result is not
            # passed. It must not be read as a header and dropped, which would report that every check passed.
            ("a_row_that_only_starts_like_the_header_is_a_check",
             "| check | command | result | compiler error |\n| lint  | make lint | passed | |\n",
             check.FAIL, ("check",)),
            # A command can hold a pipe, and the result column is the third. `make build \| tee build.log` is
            # one command cell, so the row reads as a passing check rather than as a check whose result is
            # "tee build.log".
            ("an_escaped_pipe_stays_in_the_command",
             header + "| build | make build \\| tee build.log | passed | |\n", check.PASS, ()),
            # A Markdown row does not have to carry its outer pipes. A row that starts `build | make build |
            # failed | compiler error` records a failure, and the table cannot lose it because the row has no
            # leading pipe.
            ("a_row_without_its_outer_pipes_is_a_row",
             header + "| lint | make lint | passed | |\nbuild | make build | failed | compiler error\n",
             check.FAIL, ("failed",)),
            ("a_line_inside_the_table_that_is_not_a_row_blocks_the_close",
             header + "| lint | make lint | passed | |\nthe build failed\n", check.FAIL, ()),
            # A result outside the table is a check too.
            ("a_failure_written_outside_the_table_still_fails",
             header + "| lane selection | `x` | passed | |\nheavy help: failed\n", check.FAIL, ("failed",)),
            # A separator is a row of separators, not a row whose name is one. A proof file with one passing
            # row and `| - | make check | failed | compiler error |` must not read as if the failure were not
            # there.
            ("a_row_that_only_looks_like_a_separator_is_a_check",
             header + "| lane selection | `x` | passed | |\n| - | make check | failed | compiler error |\n",
             check.FAIL, ("failed",)),
            # The header is recognized once; a later "check" row is a check. A proof file with one passing row
            # and a row named `check` that failed must not report that every check passed.
            ("a_row_named_check_is_a_check",
             header + "| lane selection | `x` | passed | |\n| check | make check | failed | compiler error |\n",
             check.FAIL, ("failed",)),
            ("a_check_row_that_omits_its_result_is_carried",
             header + "| lane selection | `python3 x` | passed |  |\n| heavy help | `python3 y` |\n",
             check.FAIL, ("heavy help", "no result recorded")),
            ("an_empty_result_cell_blocks_the_item",
             short_header + "| lane selection | `x` | passed |\n| heavy help | `y` |  |",
             check.FAIL, ("heavy help",)),
            ("every_check_must_have_passed/all_passed",
             short_header + "| lane selection | `x` | passed |", check.PASS, ()),
            ("every_check_must_have_passed/one_not_run",
             short_header + "| lane selection | `x` | passed |\n| heavy help | `y` | not run |",
             check.FAIL, ("heavy help",)),
            ("a_proof_file_without_a_check_fails", "# Check proof\n\nNo table here.\n", check.FAIL, ()),
        ]
        path = "evidence/MO-524/check-proof.md"
        # A proof file on the base branch is an earlier run's proof. The checklist reads the proof of the
        # change in front of it, so the proof path has to be among the files the pull request changes.
        changed_proofs = [
            ("a_proof_file_the_pull_request_does_not_change_is_not_accepted/absent",
             ["coordinator/bin/close_check.py"], False),
            ("a_proof_file_the_pull_request_does_not_change_is_not_accepted/present",
             ["coordinator/bin/close_check.py", path], True),
        ]
        missing_proofs = [
            ("a_missing_proof_file_fails_the_item", ("missing", "evidence/MO-1077/check-proof.md"),
             "no proof file"),
            ("a_proof_file_that_cannot_be_read_fails_the_item", ("unreadable", "evidence/MO-1077/check-proof.md"),
             "could not be read"),
            ("a_proof_file_the_pull_request_does_not_change_is_not_accepted/item",
             (check.proof_file.MISSING, path, f"the proof file at {path} is not part of this change"),
             "not part of this change"),
        ]
        for label, text, expected in rows:
            with self.subTest(table="proof_rows", case=label):
                self.assertEqual(check.proof_rows(text), expected)
        for label, text, status, detail_in in checks:
            with self.subTest(table="item_checks", case=label):
                item = check.item_checks("found", text)
                self.assertEqual(item["status"], status)
                for part in detail_in:
                    self.assertIn(part, item["detail"])
        for label, changed, expected in changed_proofs:
            with self.subTest(table="changed_proof", case=label):
                if expected:
                    self.assertTrue(check.changed_proof(changed, path))
                else:
                    self.assertFalse(check.changed_proof(changed, path))
        for label, args, detail in missing_proofs:
            with self.subTest(table="item_proof", case=label):
                item = check.item_proof(*args)
                self.assertEqual(item["status"], check.FAIL)
                self.assertIn(detail, item["detail"])


class CostNoteTest(unittest.TestCase):
    """The cost note, and the lookup of the cost report, which has three answers, not two."""

    class Result:
        def __init__(self, returncode, stderr=""):
            self.returncode = returncode
            self.stdout = ""
            self.stderr = stderr

    def lookup(self, result=None, raises=None):
        check = close_check()
        with patch("subprocess.run", side_effect=raises) as runner:
            if result is not None:
                runner.side_effect = None
                runner.return_value = result
            return check.report_state("shyamsivakumar/mac-ops", "a" * 40)

    def test_cost_note(self):
        check = close_check()
        notes = [
            ("the_item_is_skipped_until_the_report_exists", ("Cost: 12 minutes", "absent"), check.SKIPPED, ()),
            ("a_lookup_that_did_not_answer_fails_the_item",
             ("Cost: 12 minutes", "unknown", "the read timed out"), check.FAIL, ("did not answer",)),
            ("the_report_makes_the_note_needed", ("Nothing about cost here.", "exists"), check.FAIL, ()),
            ("a_cost_note_passes_the_item", ("Cost: 12 minutes, $0.40", "exists"), check.PASS, ()),
            # A cost note carries a value; the label alone is not a note.
            ("an_empty_cost_note_waives_nothing/label_alone", ("Cost:", "exists"), check.FAIL, ()),
            ("an_empty_cost_note_waives_nothing/with_value", ("Cost: 12 minutes", "exists"), check.PASS, ()),
        ]
        lookups = [
            ("a_found_report_exists", {"result": self.Result(0)}, "exists"),
            ("a_404_is_a_confirmed_absence", {"result": self.Result(1, "gh: Not Found (HTTP 404)")}, "absent"),
            ("a_service_error_is_not_a_confirmed_absence",
             {"result": self.Result(1, "gh: could not connect")}, "unknown"),
            ("a_timeout_is_not_a_confirmed_absence",
             {"raises": subprocess.TimeoutExpired("gh", 60)}, "unknown"),
        ]
        for label, args, status, detail_in in notes:
            with self.subTest(table="item_cost", case=label):
                item = check.item_cost(*args)
                self.assertEqual(item["status"], status)
                if status == check.SKIPPED:
                    self.assertFalse(item["required"])
                for text in detail_in:
                    self.assertIn(text, item["detail"])
        for label, kwargs, expected in lookups:
            with self.subTest(table="report_state", case=label):
                state, _ = self.lookup(**kwargs)
                self.assertEqual(state, expected)


class ChecklistTest(unittest.TestCase):
    def test_checklist(self):
        check = close_check()
        proof = ("| Check | Command | Result |\n| --- | --- | --- |\n"
                 "| lane selection | `x` | passed |")
        cb = "coordinator/bin/close_check.py"
        cases = [
            {"case": "the_checklist_reads_four_items_in_order", "ticket": "In: close_check.py.",
             "pull_request": "Cost: 1 minute", "changed": [cb], "blocking": [],
             "order": ["scope", "proof file", "checks", "cost note"], "failures": []},
            {"case": "a_scope_that_cannot_be_judged_stops_the_close", "ticket": "Nothing here names a file.",
             "changed": ["a.py"], "blocking": ["scope"]},
            {"case": "a_cost_note_before_the_report_does_not_stop_the_close", "ticket": "In: close_check.py.",
             "changed": [cb], "blocking": []},
            # The checklist lets through the evidence of its own ticket only. The same pull request with the
            # same diff fails the scope item when the diff rewrites the proof file of another ticket.
            {"case": "a_checklist_reads_the_proof_path_for_the_evidence_it_allows/own",
             "ticket": "In: close_check.py.", "changed": [cb, "evidence/MO-1077/check-proof.md"], "blocking": []},
            {"case": "a_checklist_reads_the_proof_path_for_the_evidence_it_allows/other",
             "ticket": "In: close_check.py.", "changed": [cb, "evidence/MO-521/check-proof.md"],
             "blocking": ["scope"]},
            # The ticket is the only authority for the scope. A ticket limited to one file plus a pull request
            # that declares a second file must not let that second file through: nothing in the pull request
            # is read for the scope, so the change the pull request declares is judged against the ticket and
            # fails.
            {"case": "the_pull_request_cannot_widen_the_scope", "ticket": "In: lane_driver.py.",
             "pull_request": "**Scope.** `coordinator/overnight/lane_driver.py`, `coordinator/unrelated.py`.",
             "changed": ["coordinator/overnight/lane_driver.py", "coordinator/unrelated.py"],
             "blocking": ["scope"], "scope_in": ("coordinator/unrelated.py",),
             "scope_not_in": ("lane_driver.py, ",)},
            {"case": "the_report_ends_with_the_result", "ticket": "nothing", "pull_request": "nothing",
             "changed": ["a.py"], "proof_state": "missing", "proof": None,
             "report_in": "proof file: fail", "report_end": "RESULT: FAIL shyamsivakumar/mac-ops#524"},
        ]
        refs = [
            ("the_issue_of_a_pull_request_body/refs", check.issue_of, "Refs #524\n", 524),
            ("the_issue_of_a_pull_request_body/none", check.issue_of, "no issue here", None),
            ("the_ticket_key_of_a_title", check.ticket_key, "MO-1077 · Evaluator checklist", "MO"),
        ]
        for case in cases:
            with self.subTest(table="checklist", case=case["case"]):
                items = check.checklist(case["ticket"], case.get("pull_request", ""), case["changed"],
                                        case.get("proof_state", "found"), case.get("proof", proof),
                                        "evidence/MO-1077/check-proof.md", "absent")
                if "order" in case:
                    self.assertEqual([item["item"] for item in items], case["order"])
                if "failures" in case:
                    self.assertEqual(check.failures(items), case["failures"])
                if "scope_in" in case:
                    scope = items[0]
                    self.assertEqual(scope["status"], check.FAIL)
                    for text in case["scope_in"]:
                        self.assertIn(text, scope["detail"])
                    for text in case["scope_not_in"]:
                        self.assertNotIn(text, scope["detail"])
                if "blocking" in case:
                    self.assertEqual([item["item"] for item in check.blocking(items)], case["blocking"])
                if "report_in" in case:
                    text = check.report(items, "shyamsivakumar/mac-ops#524")
                    self.assertIn(case["report_in"], text)
                    self.assertTrue(text.endswith(case["report_end"]))
        for label, read, text, expected in refs:
            with self.subTest(table="refs", case=label):
                if expected is None:
                    self.assertIsNone(read(text))
                else:
                    self.assertEqual(read(text), expected)

    def test_partial_pr_auto_closing_keywords_block_close(self):
        check = close_check()
        proof = ("| Check | Command | Result |\n| --- | --- | --- |\n"
                 "| lane selection | `x` | passed |")
        cb = "coordinator/bin/close_check.py"
        for label, pr_body, pr_title, expect_fail, token in (
            ("partial_yes_closes", "Closes #524\nPartial: yes\n## Left for later\n- part 2", "", True, "Closes #524"),
            ("partial_word_fixes", "Fixes #524\nPartial. Part 1.\n## Left for later\n- part 2", "", True, "Fixes #524"),
            ("partial_title_resolves", "Resolves #524", "MO-524 slice 1 (partial)", True, "Resolves #524"),
            ("left_for_later_only_closes", "Closes #524\n## Left for later\n- wire live order path", "", True, "Closes #524"),
            ("partial_refs_passes", "Refs #524\nPartial: yes\n## Left for later\n- part 2", "", False, ""),
            ("partial_fenced_and_comment_closes_passes", "Refs #524\nPartial: yes\n<!-- Closes #524 -->\n~~~\nFixes #524\n~~~", "", False, ""),
            ("non_partial_closes_passes", "Closes #524\n## Left for later\nNone.", "MO-524 full change", False, ""),
        ):
            with self.subTest(case=label):
                items = check.checklist("In: close_check.py.", pr_body, [cb], "found", proof,
                                        "evidence/MO-524/check-proof.md", "absent", pr_title=pr_title)
                self.assertEqual([item["item"] for item in items], ["scope", "proof file", "checks", "cost note"])
                blocked = [item["item"] for item in check.blocking(items)]
                if expect_fail:
                    self.assertEqual(blocked, ["scope"])
                    self.assertIn(token, items[0]["detail"])
                    self.assertIn("Refs #N", items[0]["detail"])
                else:
                    self.assertEqual(blocked, [])
        # run_check passes the PR title (not the overwritten ticket title) into checklist.
        head = "a" * 40
        def fake_gh(args, timeout=check.GH_TIMEOUT):
            if args[:2] == ["pr", "view"]:
                return {"state": "MERGED", "baseRefOid": "0" * 40, "headRefOid": head,
                        "body": f"Resolves #524\nBuilder check: PASS {head}",
                        "mergeCommit": {"oid": head}, "title": "SRW-524 first slice (partial)", "changedFiles": 1}
            if args[:2] == ["issue", "view"]:
                return {"title": "SRW-524 · Full feature", "body": "In: src/app.py"}
            return [{"filename": "src/app.py"}]
        with patch.object(check, "gh_json", side_effect=fake_gh):
            res = check.run_check("shyamsivakumar/alpha-agent", 900, 524)
        self.assertEqual([item["item"] for item in check.blocking(res["items"])], ["scope"])
        self.assertIn("Resolves #524", res["items"][0]["detail"])


class CloseStepTest(unittest.TestCase):
    """The ticket CLI closes only when the checklist passes."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        board = Path(self._tmp.name) / "decisions.json"
        board.write_text('{"items": []}\n')
        env_patch = patch.dict(os.environ, {
            "COORDINATOR_DECISIONS": str(board),
            "COORDINATOR_OWNER_BOARD": str(Path(self._tmp.name) / "mac-ops-owner.json"),
            "COORD_JOURNAL_DIR": str(Path(self._tmp.name) / "journal"),
        })
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.check = close_check()
        sys.modules["close_check"] = self.check
        self.ticket = load(BIN / "ticket", "ticket")

    def close(self, items, expect_refuse=True):
        head = "b" * 40
        calls = []

        def fake_gh(args, stdin=None):
            calls.append(args)
            return ""

        def fake_gh_json(args):
            return {"state": "MERGED", "headRefOid": head, "body": "Refs #524",
                    "mergeCommit": {"oid": "c" * 40}}

        def fake_t3_call(tool, args):
            return {"items": [{"type": "assistant_message",
                               "text": f"PROVIDES: PASS {head}\nCHECK: PASS {head}\nVERDICT: PASS"}]}

        args = SimpleNamespace(ref="shyamsivakumar/mac-ops#524", pr=12, head=head,
                               gate_thread="gate-thread")
        with patch.object(self.ticket, "gh", fake_gh), \
             patch.object(self.ticket, "gh_json", fake_gh_json), \
             patch.object(self.ticket, "t3_call", fake_t3_call), \
             patch.object(self.check, "run_check", lambda *a, **k: {"items": items}):
            if expect_refuse:
                with self.assertRaises(self.ticket.Refuse):
                    self.ticket.cmd_close(args)
            else:
                self.ticket.cmd_close(args)
        return calls

    def test_a_passing_checklist_closes_the_ticket(self):
        items = [{"item": "proof file", "status": "pass", "detail": "present"}]
        calls = self.close(items, expect_refuse=False)
        self.assertTrue(any(args[:2] == ["issue", "close"] for args in calls))

    def test_a_failing_checklist_leaves_the_ticket_open(self):
        items = [{"item": "proof file", "status": "fail",
                  "detail": "the pull request carries no proof file at evidence/MO-524/check-proof.md"}]
        calls = self.close(items)
        self.assertFalse(any(args[:2] == ["issue", "close"] for args in calls))
        self.assertTrue(any(args[:2] == ["issue", "comment"] for args in calls))


class GateBriefTest(unittest.TestCase):
    def test_the_gate_brief_runs_the_checklist_before_the_close(self):
        gate_policy = load(BIN / "gate_policy.py", "gate_policy")
        brief = gate_policy.build_gate_brief({"key": "MO"}, "shyamsivakumar/fixture", 524, 12,
                                             "a" * 40, False)
        self.assertIn("close_check.py", brief)
        self.assertLess(brief.index("close_check.py"), brief.index("gh issue close"))



def load_tests(loader, standard_tests, pattern):
    from tests import (
        case_builder_evidence_proof,
        case_cap_300_move_aware,
        case_cell_rule_function_aware,
        case_check_proof,
        case_check_python_pinned_proof,
        case_close_check_inline_code_scope_proof,
        case_close_check_isolation_proof,
        case_close_check_owner_route,
        case_deletion_only_proof,
        case_deletion_only_wire_proof,
        case_prompt_paths,
        case_proof_rescope_proof,
        case_provides_files_proof,
        case_pure_revert_scope_proof,
        case_revert_to_red_overlay,
        case_revert_to_red_proof,
        case_size_scoped_edits,
        case_size_status,
        case_standing_instruction_proof,
    )
    from tests._support import domain_load_tests

    return domain_load_tests(
        __name__,
        "CloseCheckDomainTests",
        [
            case_builder_evidence_proof,
            case_cap_300_move_aware,
            case_cell_rule_function_aware,
            case_check_proof,
            case_check_python_pinned_proof,
            case_close_check_inline_code_scope_proof,
            case_close_check_isolation_proof,
            case_close_check_owner_route,
            case_deletion_only_proof,
            case_deletion_only_wire_proof,
            case_prompt_paths,
            case_proof_rescope_proof,
            case_provides_files_proof,
            case_pure_revert_scope_proof,
            case_revert_to_red_overlay,
            case_revert_to_red_proof,
            case_size_scoped_edits,
            case_size_status,
            case_standing_instruction_proof,
        ],
        groups=12,
    )(loader, standard_tests, pattern)


if __name__ == "__main__":
    unittest.main()
