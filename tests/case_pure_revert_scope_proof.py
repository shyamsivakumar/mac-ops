import unittest
from unittest.mock import Mock, patch

from tests.test_close_check import close_check

REPO = "shyamsivakumar/mac-ops"
PROOF = "evidence/MO-1530/check-proof.md"
SOURCE = "coordinator/bin/route.py"
OLD_BINARY = "assets/before.bin"
NEW_BINARY = "assets/after.bin"
PARENT, MERGED, REVERT, WITH_RECEIPT, OTHER = (str(i) * 40 for i in range(1, 6))


def blob(value, mode="100644"):
    return ("blob", mode, value * 40)


def receipt(checked):
    return (
        "Command: `python3 scripts/mac_ops_fast_check.py`\n"
        f"Checked commit: `{checked}`\n"
        "Working tree clean when the checks ran: yes\n"
        "Run result: passed\n\n"
        "| Check | Command | Result | Detail | Seconds |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| Full check | python3 -m unittest | passed |  | 1.1 |\n"
    )


class _PureRevertFixture(unittest.TestCase):
    ticket_body = "In: unrelated.py"

    def setUp(self):
        self.check = close_check()
        self.pull = {"title": "Revert #1543: main red", "state": "OPEN", "body": "Refs #1530",
                     "baseRefOid": MERGED, "headRefOid": REVERT, "changedFiles": 3}
        self.original = {"merged": True, "merge_commit_sha": MERGED}
        before = {SOURCE: blob("a"), OLD_BINARY: blob("b")}
        self.trees = {
            PARENT: before,
            MERGED: {SOURCE: blob("c"), PROOF: blob("d"), NEW_BINARY: blob("b")},
            REVERT: dict(before),
            WITH_RECEIPT: {**before, PROOF: blob("e")},
        }
        self.paths = [SOURCE, PROOF, OLD_BINARY]
        self.scope_paths = self.paths + [NEW_BINARY]
        self.statuses = Mock(return_value=[{"context": "mo/agent-check", "state": "success"}])
        self.read = Mock(return_value=("missing", None))
        self.api = Mock(side_effect=self.github)
        self.patch_api = patch.object(self.check, "gh_json", self.api)
        self.patch_api.start()
        self.addCleanup(self.patch_api.stop)

    def github(self, args):
        if args[:2] == ["pr", "view"]:
            return self.pull
        if args[:2] == ["issue", "view"]:
            return {"title": "MO-1530 · Routing", "body": self.ticket_body}
        path = args[1].removeprefix(f"repos/{REPO}/")
        if path == "pulls/1543":
            return self.original
        if path == f"git/commits/{MERGED}":
            return {"parents": [{"sha": PARENT}, {"sha": OTHER}]}
        if path.startswith("compare/"):
            base, head = path.split("/")[-1].split("?")[0].split("...")
            if (base, head) == (REVERT, WITH_RECEIPT):
                return {"merge_base_commit": {"sha": REVERT}}
            return {"merge_base_commit": {"sha": MERGED}}
        if path.startswith("git/trees/"):
            ref = path.split("/")[-1].split("?")[0]
            if ref not in self.trees:
                raise RuntimeError("GitHub could not read the commit tree")
            return {"truncated": False, "tree": [
                {"path": name, "type": kind, "mode": mode, "sha": sha}
                for name, (kind, mode, sha) in self.trees[ref].items()
            ]}
        self.fail(f"Unexpected GitHub read {args}")

    def items(self):
        with patch.object(self.check, "fetch_files", return_value=(self.paths, self.scope_paths, "")):
            result = self.check.run_check(REPO, 1552, reader=self.read, status_reader=self.statuses)
        return {item["item"]: item for item in result["items"]}


class PureRevertScopeProof(_PureRevertFixture):
    def test_pure_revert_passes_scope_and_uses_the_revert_commit_status(self):
        items = self.items()
        self.assertEqual(items["scope"]["status"], "pass", self.check.report(list(items.values())))
        self.assertEqual(items["proof file"]["status"], "pass")
        self.assertEqual(items["checks"]["status"], "pass")
        self.statuses.assert_called_once_with(REPO, REVERT)
        self.assertEqual(self.check.pure_revert_of(self.pull), 1543)
        self.trees[REVERT][SOURCE] = blob("f")
        self.assertIsNone(self.check.pure_revert_of(self.pull))

    def test_exact_revert_followed_by_its_own_receipt_passes(self):
        self.pull["headRefOid"] = WITH_RECEIPT
        self.read.side_effect = lambda path, ref: (
            ("found", receipt(REVERT)) if (path, ref) == (PROOF, WITH_RECEIPT) else ("missing", None)
        )
        items = self.items()
        self.assertEqual(items["scope"]["status"], "pass")
        self.assertEqual(items["proof file"]["status"], "pass")
        self.assertEqual(items["checks"]["status"], "pass")
        self.assertIsNone(self.check.pure_revert_of(self.pull))
        self.statuses.assert_not_called()

    def test_receipt_requires_a_check_row(self):
        self.pull["headRefOid"] = WITH_RECEIPT
        complete = receipt(REVERT)
        for trimmed in (complete.split("\n\n")[0], complete.rsplit("\n| Full check", 1)[0]):
            with self.subTest(receipt=trimmed):
                self.read.side_effect = lambda path, ref, text=trimmed: (
                    ("found", text) if path == PROOF else ("missing", None)
                )
                items = self.items()
                self.assertEqual(items["scope"]["status"], "pass")
                self.assertEqual(items["proof file"]["status"], "fail")
                self.assertTrue(self.check.blocking(list(items.values())))

    def test_receipt_commit_must_only_change_the_proof(self):
        self.pull["headRefOid"] = WITH_RECEIPT
        self.trees[WITH_RECEIPT][SOURCE] = blob("a", "100755")
        self.read.side_effect = lambda path, ref: (
            ("found", receipt(REVERT)) if path == PROOF else ("missing", None)
        )
        self.assertEqual(self.items()["scope"]["status"], "fail")

    def test_unrelated_edit_on_a_reverted_file_fails_scope(self):
        self.trees[REVERT][SOURCE] = blob("f")
        self.assertEqual(self.items()["scope"]["status"], "fail")
        self.statuses.assert_not_called()

    def test_ordinary_title_uses_normal_scope_and_proof_rules(self):
        self.pull["title"] = "Adjust routing"
        self.assertEqual(self.items()["scope"]["status"], "fail")
        self.assertEqual(self.items()["proof file"]["status"], "fail")
        self.assertFalse(any(call.args[0][0] == "api" for call in self.api.call_args_list))
        self.statuses.assert_not_called()

    def test_unmerged_source_or_unreadable_diff_uses_normal_scope(self):
        self.original["merged"] = False
        self.assertEqual(self.items()["scope"]["status"], "fail")
        self.original["merged"] = True
        del self.trees[PARENT]
        self.assertEqual(self.items()["scope"]["status"], "fail")
        self.statuses.assert_not_called()

    def test_scope_passes_while_check_is_pending_then_proof_uses_success(self):
        self.statuses.return_value = [
            {"context": "mac-ops/size", "state": "success"},
            {"context": "mo/agent-check", "state": "pending"},
            {"context": "mo/agent-check", "state": "success"},
        ]
        items = self.items()
        self.assertEqual(items["scope"]["status"], "pass")
        self.assertEqual(items["proof file"]["status"], "fail")
        self.assertTrue(items["proof file"]["unknown"])
        self.statuses.return_value.pop(1)
        self.assertEqual(self.items()["proof file"]["status"], "pass")

    def test_size_status_alone_does_not_pass_proof(self):
        self.statuses.return_value = [{"context": "mac-ops/size", "state": "success"}]
        self.assertEqual(self.items()["proof file"]["status"], "fail")

    def test_status_lookup_failure_does_not_pass_proof(self):
        self.statuses.side_effect = RuntimeError("GitHub timed out")
        items = self.items()
        self.assertEqual(items["scope"]["status"], "pass")
        self.assertEqual(items["proof file"]["status"], "fail")

    def test_status_cannot_replace_a_receipt_if_the_revert_keeps_the_path(self):
        self.trees[PARENT][PROOF] = blob("e")
        self.trees[REVERT][PROOF] = blob("e")
        self.read.side_effect = lambda path, ref: (
            ("found", receipt(PARENT)) if path == PROOF else ("missing", None)
        )
        items = self.items()
        self.assertEqual(items["scope"]["status"], "pass")
        self.assertEqual(items["proof file"]["status"], "fail")
        self.statuses.assert_not_called()


class PureRevertOpenQuestions(_PureRevertFixture):
    def setUp(self):
        super().setUp()
        paths = ", ".join(f"`{path}`" for path in self.scope_paths)
        self.ticket_body = (
            f"In: {paths}\n\n"
            "## Standing instruction\n\n"
            "List each open question and assumption in the PR under 'Open questions and assumptions'."
        )

    def assert_section_required(self):
        scope = self.items()["scope"]
        self.assertEqual(scope["status"], "fail", scope)
        self.assertIn("Open questions and assumptions", scope["detail"])

    def test_exact_revert_passes_without_the_section(self):
        items = list(self.items().values())
        self.assertEqual(self.check.blocking(items), [], self.check.report(items))

    def test_exact_revert_with_its_own_receipt_passes_without_the_section(self):
        self.pull["headRefOid"] = WITH_RECEIPT
        self.read.side_effect = lambda path, ref: (
            ("found", receipt(REVERT)) if (path, ref) == (PROOF, WITH_RECEIPT) else ("missing", None)
        )
        items = list(self.items().values())
        self.assertEqual(self.check.blocking(items), [], self.check.report(items))

    def test_non_revert_requires_the_section(self):
        self.pull["title"] = "Adjust routing"
        self.assert_section_required()

    def test_modified_revert_requires_the_section(self):
        self.trees[REVERT][SOURCE] = blob("f")
        self.assert_section_required()

    def test_unmerged_source_requires_the_section(self):
        self.original["merged"] = False
        self.assert_section_required()

    def test_unreadable_source_tree_requires_the_section(self):
        del self.trees[PARENT]
        self.assert_section_required()

    def test_mismatched_changed_paths_require_the_section(self):
        self.scope_paths.remove(NEW_BINARY)
        self.assert_section_required()
