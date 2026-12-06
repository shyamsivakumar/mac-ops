from __future__ import annotations

import ast
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
BIN_DIR = str(ROOT / "coordinator/bin")
if BIN_DIR not in sys.path:
    sys.path.insert(0, BIN_DIR)

from coordinator.bin import close_check, core_policy  # noqa: E402
from scripts import design_matrix  # noqa: E402

MIGRATED_CONSTANTS = (
    "SRW_REPO",
    "SRW_CHECK_CONTEXT",
    "PASS",
    "FAIL",
    "SKIPPED",
    "CHECKED_COMMIT",
    "COST_REPORT",
    "COST_NOTE",
    "TICKET_KEY",
    "ISSUE_REF",
    "PIPE_SPLIT",
    "PROOF_HEADERS",
    "REVERT_PROOF_HEADERS",
    "RESULT_LINE",
)
MIGRATED_FUNCTIONS = (
    "changed_proof",
    "item_proof",
    "latest_status",
    "item_agent_check",
    "item_checks_skipped",
    "split_cells",
    "proof_rows",
    "item_checks",
    "item_cost",
    "failures",
    "blocking",
    "report",
    "ticket_key",
    "issue_of",
    "_revert_receipt",
)
BACKEND_RE = re.compile(r"(?i)\b(?:amp|t3|claude|codex|orb|pi)\b")
SHA_A = "a" * 40
SHA_B = "b" * 40


class CorePolicyCloseCheckBDelegationAndPurityProof(unittest.TestCase):
    def test_close_check_reexports_slice3b_and_has_no_local_defs(self) -> None:
        for name in MIGRATED_CONSTANTS:
            with self.subTest(constant=name):
                self.assertEqual(getattr(close_check, name), getattr(core_policy, name))

        for name in MIGRATED_FUNCTIONS:
            with self.subTest(function=name):
                self.assertIs(getattr(close_check, name), getattr(core_policy, name))

        tree = ast.parse((ROOT / "coordinator/bin/close_check.py").read_text(encoding="utf-8"))
        local_defs = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
        for absorbed in MIGRATED_FUNCTIONS:
            self.assertNotIn(absorbed, local_defs, f"close_check.py must not locally define {absorbed}")

    def test_script_mode_and_source_file_loader_imports(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONPATH"] = BIN_DIR
        probe = (
            "import core_policy, close_check; "
            f"names = {MIGRATED_FUNCTIONS!r}; "
            "assert all(getattr(close_check, n) is getattr(core_policy, n) for n in names); "
            "rows = close_check.proof_rows('| Check | Command | Result |\\n| --- | --- | --- |\\n| unit | `pytest` | passed |'); "
            "print(rows[0][0], rows[0][1], close_check.issue_of('Refs #42'), close_check.ticket_key('MO-42 · x'))"
        )
        result = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=BIN_DIR,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "unit passed 42 MO")

        loader = importlib.machinery.SourceFileLoader(
            "close_check_slice3b_direct", str(ROOT / "coordinator/bin/close_check.py")
        )
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        self.assertEqual(mod.split_cells(r"| a | x \| y | passed |"), ["a", "x | y", "passed"])
        self.assertEqual(mod.issue_of("Fixes #99"), 99)

    def test_core_policy_purity_no_forbidden_imports_or_backend_strings_and_design_matrix(self) -> None:
        source = (ROOT / "coordinator/bin/core_policy.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                if node.module:
                    imported.add(node.module.split(".")[0])
        forbidden = {
            "os", "pathlib", "subprocess", "socket", "urllib", "http", "shutil", "tempfile",
            "close_check", "proof_file", "gate_policy", "gh_gateway",
        }
        self.assertFalse(imported & forbidden, f"forbidden imports: {sorted(imported & forbidden)}")
        for name in sorted(imported):
            if name == "__future__":
                continue
            spec = importlib.util.find_spec(name)
            self.assertIsNotNone(spec)
            if spec and spec.origin and spec.origin not in ("built-in", "frozen"):
                origin = str(Path(spec.origin).resolve())
                self.assertFalse(origin.startswith(str(ROOT.resolve())), f"repo-local import: {name}")
                self.assertNotIn("site-packages", origin, f"third-party import: {name}")

        self.assertEqual(BACKEND_RE.findall(source), [], "core_policy.py must contain zero backend strings")

        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/bin/close_check.py"), Path("coordinator/bin/core_policy.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/bin/close_check.py -> coordinator/bin/core_policy.py", findings)


class CorePolicyProofTableBehaviorProof(unittest.TestCase):
    def test_split_cells_and_proof_rows_edge_cases(self) -> None:
        self.assertEqual(core_policy.split_cells(r"| check | `a \| b` | passed |"), ["check", "`a | b`", "passed"])
        self.assertEqual(core_policy.split_cells("  | only |  "), ["only"])
        self.assertEqual(core_policy.split_cells("|"), [""])
        self.assertEqual(core_policy.split_cells("||"), [""])

        text = "\n".join([
            "# Proof",
            "- pre-check: PASSED",
            "",
            "| Check | Command | Result | Detail | Seconds |",
            "| :--- | --- | ---: | --- | --- |",
            r"| pipe test | `echo a \| wc -c` | Passed | ok | 0.2 |",
            "| check | command | failed | second header-like row | 0.1 |",
            "| short row | only two cells |",
            "|  | `cmd` | passed |",
            "malformed line inside table",
            "",
            "post-table check: not run",
        ])
        self.assertEqual(
            core_policy.proof_rows(text),
            [
                ("pre-check", "passed"),
                ("pipe test", "passed"),
                ("check", "failed"),
                ("short row", ""),
                ("(unnamed row)", "passed"),
                ("malformed line inside table", ""),
                ("post-table check", "not run"),
            ],
        )
        self.assertEqual(core_policy.proof_rows(None), [])
        self.assertEqual(core_policy.proof_rows(""), [])

        # Custom headers argument works and REVERT_PROOF_HEADERS equals PROOF_HEADERS
        self.assertEqual(core_policy.REVERT_PROOF_HEADERS, core_policy.PROOF_HEADERS)
        custom = "| Name | Cmd | Outcome |\n| --- | --- | --- |\n| smoke | `x` | passed |"
        self.assertEqual(
            core_policy.proof_rows(custom, headers=(("name", "cmd", "outcome"),)),
            [("smoke", "passed")],
        )

    def test_item_checks_and_item_proof_states(self) -> None:
        self.assertTrue(core_policy.changed_proof(["a.py", "evidence/MO-1/check-proof.md"], "evidence/MO-1/check-proof.md"))
        self.assertFalse(core_policy.changed_proof(["a.py"], "evidence/MO-1/check-proof.md"))

        found = core_policy.item_proof("found", "evidence/MO-1/check-proof.md")
        self.assertEqual(found["status"], core_policy.PASS)
        missing_default = core_policy.item_proof("missing", "evidence/MO-1/check-proof.md")
        self.assertEqual(missing_default["status"], core_policy.FAIL)
        self.assertNotIn("unknown", missing_default)
        missing_custom = core_policy.item_proof("missing", "p.md", "custom detail")
        self.assertEqual(missing_custom["detail"], "custom detail")
        unreadable = core_policy.item_proof("unreadable", "p.md")
        self.assertEqual(unreadable["status"], core_policy.FAIL)
        self.assertTrue(unreadable["unknown"])

        chk_missing = core_policy.item_checks("missing", None)
        self.assertEqual(chk_missing["status"], core_policy.SKIPPED)
        self.assertTrue(chk_missing["required"])
        self.assertNotIn("unknown", chk_missing)

        chk_unreadable = core_policy.item_checks("unreadable", None)
        self.assertEqual(chk_unreadable["status"], core_policy.SKIPPED)
        self.assertTrue(chk_unreadable["unknown"])

        chk_empty = core_policy.item_checks("found", "# Empty proof\n")
        self.assertEqual(chk_empty["status"], core_policy.FAIL)
        self.assertIn("no check", chk_empty["detail"])

        chk_fail = core_policy.item_checks(
            "found",
            "| Check | Command | Result |\n| --- | --- | --- |\n"
            "| a | `x` | passed |\n| b | `y` | failed |\n| c | `z` |  |",
        )
        self.assertEqual(chk_fail["status"], core_policy.FAIL)
        self.assertIn("b (failed)", chk_fail["detail"])
        self.assertIn("c (no result recorded)", chk_fail["detail"])

        chk_pass = core_policy.item_checks(
            "found",
            "| Check | Command | Result |\n| --- | --- | --- |\n| a | `x` | passed |\n| b | `y` | passed |",
        )
        self.assertEqual(chk_pass["status"], core_policy.PASS)
        self.assertIn("2 checks", chk_pass["detail"])

    def test_agent_check_cost_report_refs_and_revert_receipt(self) -> None:
        # latest_status + item_agent_check
        statuses = [
            {"context": "other", "state": "failure"},
            {"context": core_policy.SRW_CHECK_CONTEXT, "state": "success"},
            {"context": core_policy.SRW_CHECK_CONTEXT, "state": "failure"},
        ]
        self.assertEqual(core_policy.latest_status(statuses, core_policy.SRW_CHECK_CONTEXT), statuses[1])
        self.assertIsNone(core_policy.latest_status(statuses, "absent"))

        srw_ok = core_policy.item_agent_check(core_policy.SRW_REPO.upper(), SHA_A, "", statuses)
        self.assertEqual(srw_ok["status"], core_policy.PASS)
        srw_missing = core_policy.item_agent_check(core_policy.SRW_REPO, SHA_A, "", [])
        self.assertEqual(srw_missing["status"], core_policy.FAIL)
        self.assertIn("missing", srw_missing["detail"])

        other_ok = core_policy.item_agent_check("owner/other", SHA_A, f"Notes\n  Builder check: PASS {SHA_A}  \n", [])
        self.assertEqual(other_ok["status"], core_policy.PASS)
        other_bad = core_policy.item_agent_check("owner/other", SHA_A, f"Builder check: PASS {SHA_B}", [])
        self.assertEqual(other_bad["status"], core_policy.FAIL)

        skipped = core_policy.item_checks_skipped("owner/other")
        self.assertEqual(skipped["status"], core_policy.SKIPPED)
        self.assertFalse(skipped["required"])

        # item_cost
        self.assertEqual(core_policy.item_cost("", "absent")["status"], core_policy.SKIPPED)
        self.assertFalse(core_policy.item_cost("", "absent")["required"])
        unknown_cost = core_policy.item_cost("Cost: 1m", "unknown", "timeout")
        self.assertEqual(unknown_cost["status"], core_policy.FAIL)
        self.assertTrue(unknown_cost["unknown"])
        self.assertIn("timeout", unknown_cost["detail"])
        for ok_body in ("Cost: 5m", "> Cost note - $0.10", "- Kosten: 2m"):
            self.assertEqual(core_policy.item_cost(ok_body, "exists")["status"], core_policy.PASS)
        for bad_body in (None, "", "Cost:   ", "No note here"):
            self.assertEqual(core_policy.item_cost(bad_body, "exists")["status"], core_policy.FAIL)

        # failures, blocking, report (including single-pass iterator)
        items = [
            {"item": "scope", "status": core_policy.PASS, "required": True, "detail": "ok"},
            {"item": "proof file", "status": core_policy.SKIPPED, "required": True, "detail": "missing"},
            {"item": "cost note", "status": core_policy.SKIPPED, "required": False, "detail": "waived"},
        ]
        self.assertEqual(core_policy.failures(items), [])
        self.assertEqual([i["item"] for i in core_policy.blocking(items)], ["proof file"])
        rep_fail = core_policy.report(iter(items), "owner/repo#7")
        self.assertIn("scope: pass - ok", rep_fail)
        self.assertTrue(rep_fail.endswith("RESULT: FAIL owner/repo#7"))
        rep_pass = core_policy.report([items[0], items[2]])
        self.assertTrue(rep_pass.endswith("RESULT: PASS"))

        # ticket_key and issue_of
        self.assertEqual(core_policy.ticket_key("MO-1964 · Title"), "MO")
        self.assertEqual(core_policy.ticket_key("SRW2-9 fix"), "SRW2")
        self.assertIsNone(core_policy.ticket_key("no key here"))
        self.assertIsNone(core_policy.ticket_key(None))
        for body, expected in (
            ("Refs #12", 12),
            ("fixes #34", 34),
            ("CLOSES #56", 56),
            ("Resolves\t#78", 78),
            ("no ref", None),
            (None, None),
        ):
            self.assertEqual(core_policy.issue_of(body), expected)

        # _revert_receipt
        valid_receipt = "\n".join([
            f"Checked commit: `{SHA_A}`",
            "Command: `python3 scripts/mac_ops_fast_check.py`",
            "Working tree clean when the checks ran: yes",
            "Run result: passed",
            "",
            "| Check | Command | Result | Detail | Seconds |",
            "| --- | --- | --- | --- | --- |",
            "| fast | `python3 scripts/mac_ops_fast_check.py` | passed | ok | 1.0 |",
            "",
        ])
        sha, checks = core_policy._revert_receipt(valid_receipt)
        self.assertEqual(sha, SHA_A)
        assert checks is not None
        self.assertEqual(checks["status"], core_policy.PASS)

        self.assertEqual(core_policy._revert_receipt(None), (None, None))
        self.assertEqual(core_policy._revert_receipt("no checked commit"), (None, None))
        bad_receipt = valid_receipt.replace("Run result: passed", "Run result: failed")
        self.assertEqual(core_policy._revert_receipt(bad_receipt), (SHA_A, None))
        failing_row = valid_receipt.replace("| passed |", "| failed |")
        self.assertEqual(core_policy._revert_receipt(failing_row), (SHA_A, None))


if __name__ == "__main__":
    unittest.main()
