from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import unittest

from coordinator.bin import core_store, pr_refs
from scripts import design_matrix

ROOT = Path(__file__).resolve().parents[1]

EXPECTED_CONSTANTS = (
    "PR_REF_WORDS",
    "PR_REF_WORD",
    "PR_REF_NUMBER",
    "PR_REF_OPEN",
    "PR_REF_SEPARATOR",
    "FENCED_BLOCK",
)
EXPECTED_FUNCTIONS = (
    "same_repo",
    "reference_numbers",
    "line_references",
    "references_issue",
    "pr_ticket_refs",
)
ALL_SYMBOLS = EXPECTED_CONSTANTS + EXPECTED_FUNCTIONS


class PrRefsShimIdentityProof(unittest.TestCase):
    def test_constants_and_functions_alias_core_store(self) -> None:
        for name in ALL_SYMBOLS:
            with self.subTest(symbol=name):
                self.assertTrue(hasattr(core_store, name), f"core_store missing {name}")
                self.assertTrue(hasattr(pr_refs, name), f"pr_refs missing {name}")
                self.assertIs(getattr(pr_refs, name), getattr(core_store, name))

        self.assertEqual(set(pr_refs.__all__), set(ALL_SYMBOLS))

    def test_design_matrix_records_tier0_shim_edge_without_violation(self) -> None:
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/pr_refs.py")), 0)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_store.py")), 0)

        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/bin/pr_refs.py"), Path("coordinator/bin/core_store.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/bin/pr_refs.py -> coordinator/bin/core_store.py", findings)


class PrRefsBehaviorProof(unittest.TestCase):
    def test_same_repo_cases(self) -> None:
        self.assertTrue(core_store.same_repo("Owner/Repo", "owner/repo"))
        self.assertTrue(core_store.same_repo("https://github.com/Owner/Repo", "owner/repo"))
        self.assertFalse(core_store.same_repo("owner/repo", "owner/other"))
        self.assertFalse(core_store.same_repo("other/repo", "owner/repo"))
        self.assertFalse(core_store.same_repo(None, "owner/repo"))
        self.assertFalse(core_store.same_repo("owner/repo", None))
        self.assertFalse(core_store.same_repo("", "owner/repo"))
        self.assertEqual(
            pr_refs.same_repo("Owner/Repo", "owner/repo"),
            core_store.same_repo("Owner/Repo", "owner/repo"),
        )

    def test_reference_numbers_separators_and_prose_stop(self) -> None:
        line = "Refs: #10, #11 and #12 & #13, and #14, & #15 #16 owner/repo#17 prose #18"
        start = len("Refs")
        expected = [
            (None, 10),
            (None, 11),
            (None, 12),
            (None, 13),
            (None, 14),
            (None, 15),
            (None, 16),
            ("owner/repo", 17),
        ]
        self.assertEqual(core_store.reference_numbers(line, start), expected)
        self.assertEqual(pr_refs.reference_numbers(line, start), expected)

        prose = "a defect fix. It belongs with the gallery ticket (#82)"
        self.assertEqual(core_store.reference_numbers(prose, prose.index("fix") + 3), [])

    def test_line_references_verbs_qualified_repo_and_quotes(self) -> None:
        for verb in core_store.PR_REF_WORDS:
            with self.subTest(verb=verb):
                self.assertEqual(list(core_store.line_references(f"{verb.upper()} #42")), [(None, 42)])

        self.assertEqual(
            list(core_store.line_references("Refs other/fix#12")),
            [("other/fix", 12)],
        )
        self.assertEqual(list(core_store.line_references('Mentioned "Fixes #12"', quoted=False)), [(None, 12)])
        self.assertEqual(list(core_store.line_references('Mentioned "Fixes #12"', quoted=True)), [])
        self.assertEqual(list(core_store.line_references("Mentioned 'Refs #12'", quoted=True)), [])
        self.assertEqual(list(core_store.line_references("Mentioned `Closes #12`", quoted=True)), [])
        self.assertEqual(list(core_store.line_references("Fixes #12", quoted=True)), [(None, 12)])

    def test_references_issue_edge_cases(self) -> None:
        self.assertTrue(core_store.references_issue("Refs #160, #161", 161))
        self.assertFalse(core_store.references_issue("Refs #160, #161", 162))
        self.assertFalse(
            core_store.references_issue("a defect fix. It belongs with the gallery ticket (#82)", 82)
        )
        self.assertTrue(core_store.references_issue("Fixes Owner/App#7", 7, repo="owner/app"))
        self.assertFalse(core_store.references_issue("Fixes other/app#7", 7, repo="owner/app"))
        self.assertTrue(core_store.references_issue("Fixes other/app#7", 7, repo=None))
        self.assertFalse(core_store.references_issue(None, 7, repo="owner/app"))

    def test_pr_ticket_refs_filters_code_quotes_and_foreign_repos(self) -> None:
        title = "Fixes #10, #11 and 'Refs #99'"
        body = (
            "Refs #11, #12\n"
            "Inline `Closes #88` and \"Resolves #77\" ignored.\n"
            "```python\n"
            "Fixes #66\n"
            "```\n"
            "Closes Owner/Repo#13, other/repo#14, other/fix#15\n"
        )
        self.assertEqual(
            core_store.pr_ticket_refs(title, body, repo="owner/repo"),
            ["10", "11", "12", "13"],
        )
        self.assertEqual(
            core_store.pr_ticket_refs(title, body, repo=None),
            ["10", "11", "12"],
        )
        self.assertEqual(core_store.pr_ticket_refs(None, None, repo="owner/repo"), [])
        self.assertEqual(
            pr_refs.pr_ticket_refs(title, body, repo="owner/repo"),
            core_store.pr_ticket_refs(title, body, repo="owner/repo"),
        )


class PrRefsImportModeProof(unittest.TestCase):
    def _run_python(self, code: str, pythonpath: Path) -> None:
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(ROOT),
            env={**os.environ, "PYTHONPATH": str(pythonpath)},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_script_mode_import_resolves_core_store(self) -> None:
        checks = "; ".join(f"assert pr_refs.{name} is core_store.{name}" for name in ALL_SYMBOLS)
        code = (
            f"import core_store, pr_refs; {checks}; "
            "assert pr_refs.pr_ticket_refs('Fixes #1', 'Refs owner/repo#2', 'owner/repo') == ['1', '2']"
        )
        self._run_python(code, ROOT / "coordinator" / "bin")

    def test_package_mode_import_resolves_core_store(self) -> None:
        checks = "; ".join(f"assert pr_refs.{name} is core_store.{name}" for name in ALL_SYMBOLS)
        code = (
            f"from coordinator.bin import core_store, pr_refs; {checks}; "
            "assert pr_refs.references_issue('Closes owner/repo#9', 9, 'owner/repo') is True"
        )
        self._run_python(code, ROOT)


if __name__ == "__main__":
    unittest.main()
