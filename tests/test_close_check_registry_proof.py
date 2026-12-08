"""Proof tests for automatic mac-ops module registry allowance in close_check."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN = str(ROOT / "coordinator/tools")
if BIN not in sys.path:
    sys.path.insert(0, BIN)

import close_check  # noqa: E402

HEAD = "a" * 40
MERGE = "b" * 40
PROOF_PATH = "evidence/MO-1999/check-proof.md"
PROOF_TEXT = (
    "| Check | Command | Result |\n"
    "| --- | --- | --- |\n"
    "| registry proof | `python3 -m unittest` | passed |\n"
)
REGISTRIES = [
    "coordinator/PARTS.md",
    "policy/fr_dp.json",
    "scripts/design_matrix.py",
]


def _run_pr_check(repo, ticket_body, pr_files, *, pr_body=None, issue=1999):
    pull = {
        "state": "MERGED",
        "baseRefOid": "0" * 40,
        "headRefOid": HEAD,
        "body": pr_body if pr_body is not None else f"Refs #{issue}\nBuilder check: PASS {HEAD}\n",
        "mergeCommit": {"oid": MERGE},
        "title": f"MO-{issue} · add coordinator module",
        "changedFiles": len(pr_files),
    }
    ticket = {"title": f"MO-{issue} · add coordinator module", "body": ticket_body}

    def fake_gh(args, timeout=close_check.GH_TIMEOUT):
        if args[:2] == ["pr", "view"]:
            return pull
        if args[:2] == ["issue", "view"]:
            return ticket
        if args[0] == "api" and f"/pulls/{issue}/files" in args[1]:
            return pr_files
        raise AssertionError(f"unexpected gh_json call: {args}")

    def fake_reader(path, ref):
        if path == PROOF_PATH:
            return close_check.proof_file.FOUND, PROOF_TEXT
        if path == close_check.COST_REPORT:
            return "missing", None
        return close_check.proof_file.MISSING, None

    with patch.object(close_check, "gh_json", side_effect=fake_gh):
        return close_check.run_check(repo, issue, issue, reader=fake_reader)


class CloseCheckRegistryProofTest(unittest.TestCase):
    def test_mac_ops_new_bin_module_allows_three_mandatory_registries(self):
        ticket_body = "## Scope\nIn:\n- `coordinator/tools/foo_bar.py`\n"
        pr_files = [
            {"filename": "coordinator/tools/foo_bar.py", "status": "added"},
            {"filename": "coordinator/PARTS.md", "status": "modified"},
            {"filename": "policy/fr_dp.json", "status": "modified"},
            {"filename": "scripts/design_matrix.py", "status": "modified"},
            {"filename": "tests/test_foo_bar.py", "status": "added"},
            {"filename": PROOF_PATH, "status": "added"},
        ]
        result = _run_pr_check(close_check.MAC_OPS_REPO, ticket_body, pr_files)
        self.assertEqual(close_check.blocking(result["items"]), [])
        scope = result["items"][0]
        self.assertEqual(scope["status"], close_check.PASS)

    def test_modifying_existing_bin_module_does_not_allow_registries(self):
        ticket_body = "## Scope\nIn:\n- `coordinator/tools/close_check.py`\n"
        pr_files = [
            {"filename": "coordinator/tools/close_check.py", "status": "modified"},
            {"filename": "coordinator/PARTS.md", "status": "modified"},
            {"filename": "policy/fr_dp.json", "status": "modified"},
            {"filename": "scripts/design_matrix.py", "status": "modified"},
            {"filename": PROOF_PATH, "status": "added"},
        ]
        result = _run_pr_check(close_check.MAC_OPS_REPO, ticket_body, pr_files)
        scope = result["items"][0]
        self.assertEqual(scope["status"], close_check.FAIL)
        for reg in REGISTRIES:
            self.assertIn(reg, scope["detail"])

    def test_editing_registries_without_adding_bin_py_module_still_fails(self):
        cases = [
            (
                "no_bin_module_changed",
                "In: `scripts/check.sh`\n",
                [
                    {"filename": "scripts/check.sh", "status": "modified"},
                    {"filename": "coordinator/PARTS.md", "status": "modified"},
                    {"filename": PROOF_PATH, "status": "added"},
                ],
                ("coordinator/PARTS.md",),
            ),
            (
                "added_non_py_under_bin",
                "In: `coordinator/tools/helper.sh`\n",
                [
                    {"filename": "coordinator/tools/helper.sh", "status": "added"},
                    {"filename": "policy/fr_dp.json", "status": "modified"},
                    {"filename": PROOF_PATH, "status": "added"},
                ],
                ("policy/fr_dp.json",),
            ),
            (
                "renamed_into_bin_py",
                "In: `coordinator/tools/foo_bar.py`, `coordinator/tools/old_bar.py`\n",
                [
                    {
                        "filename": "coordinator/tools/foo_bar.py",
                        "previous_filename": "coordinator/tools/old_bar.py",
                        "status": "renamed",
                    },
                    {"filename": "scripts/design_matrix.py", "status": "modified"},
                    {"filename": PROOF_PATH, "status": "added"},
                ],
                ("scripts/design_matrix.py",),
            ),
            (
                "added_bin_py_out_of_scope",
                "In: `coordinator/tools/other.py`\n",
                [
                    {"filename": "coordinator/tools/other.py", "status": "modified"},
                    {"filename": "coordinator/tools/sneaky.py", "status": "added"},
                    {"filename": "policy/fr_dp.json", "status": "modified"},
                    {"filename": PROOF_PATH, "status": "added"},
                ],
                ("coordinator/tools/sneaky.py", "policy/fr_dp.json"),
            ),
            (
                "added_in_scope_bin_py_does_not_allow_registry_test_or_unrelated_file",
                "In: `coordinator/tools/foo_bar.py`\n",
                [
                    {"filename": "coordinator/tools/foo_bar.py", "status": "added"},
                    {"filename": "scripts/design_matrix.py", "status": "modified"},
                    {"filename": "tests/test_design_matrix.py", "status": "modified"},
                    {"filename": "policy/fr_dp_baseline.json", "status": "modified"},
                    {"filename": PROOF_PATH, "status": "added"},
                ],
                ("tests/test_design_matrix.py", "policy/fr_dp_baseline.json"),
            ),
        ]
        for label, body, pr_files, expected_outside in cases:
            with self.subTest(case=label):
                result = _run_pr_check(close_check.MAC_OPS_REPO, body, pr_files)
                scope = result["items"][0]
                self.assertEqual(scope["status"], close_check.FAIL)
                for path in expected_outside:
                    self.assertIn(path, scope["detail"])

    def test_explicit_exclusions_never_overridden(self):
        cases = [
            (
                "out_inline",
                "## Scope\nIn: `coordinator/tools/foo_bar.py`\nOut: `policy/fr_dp.json`\n",
                "policy/fr_dp.json",
            ),
            (
                "must_not_touch",
                "In: `coordinator/tools/foo_bar.py`. Must not touch `scripts/design_matrix.py`.\n",
                "scripts/design_matrix.py",
            ),
            (
                "out_section",
                "## Scope\nIn: `coordinator/tools/foo_bar.py`\n\n## Out of scope\n- `coordinator/PARTS.md`\n",
                "coordinator/PARTS.md",
            ),
        ]
        pr_files = [
            {"filename": "coordinator/tools/foo_bar.py", "status": "added"},
            {"filename": "coordinator/PARTS.md", "status": "modified"},
            {"filename": "policy/fr_dp.json", "status": "modified"},
            {"filename": "scripts/design_matrix.py", "status": "modified"},
            {"filename": PROOF_PATH, "status": "added"},
        ]
        for label, body, excluded_path in cases:
            with self.subTest(case=label):
                result = _run_pr_check(close_check.MAC_OPS_REPO, body, pr_files)
                scope = result["items"][0]
                self.assertEqual(scope["status"], close_check.FAIL)
                self.assertIn("the ticket excludes it", scope["detail"])
                self.assertIn(excluded_path, scope["detail"])

    def test_non_mac_ops_repos_are_unaffected(self):
        ticket_body = "## Scope\nIn:\n- `coordinator/tools/foo_bar.py`\n"
        other_repo = "shyamsivakumar/alpha-agent"
        # 1. Direct strict item_scope with a non-mac-ops repo still refuses the 3 files.
        item = close_check.item_scope(
            ticket_body,
            ["coordinator/tools/foo_bar.py", *REGISTRIES],
            strict=True,
            added={"coordinator/tools/foo_bar.py"},
            repo=other_repo,
        )
        self.assertEqual(item["status"], close_check.FAIL)
        for reg in REGISTRIES:
            self.assertIn(reg, item["detail"])

        # 2. run_check on a non-mac-ops repo still reports them as additional product-repo files,
        # never treating them as in-scope mac-ops registries.
        pr_files = [
            {"filename": "coordinator/tools/foo_bar.py", "status": "added"},
            {"filename": "coordinator/PARTS.md", "status": "modified"},
            {"filename": "policy/fr_dp.json", "status": "modified"},
            {"filename": "scripts/design_matrix.py", "status": "modified"},
        ]
        result = _run_pr_check(other_repo, ticket_body, pr_files)
        scope = result["items"][0]
        self.assertEqual(scope["status"], close_check.PASS)
        self.assertIn("additional files:", scope["detail"])
        for reg in REGISTRIES:
            self.assertIn(reg, scope["detail"])


if __name__ == "__main__":
    unittest.main()
