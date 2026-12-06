from __future__ import annotations

import ast
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN_DIR = str(ROOT / "coordinator/bin")
if BIN_DIR not in sys.path:
    sys.path.insert(0, BIN_DIR)

from coordinator.bin import core_policy, gate_policy  # noqa: E402
from scripts import design_matrix  # noqa: E402

MIGRATED_CONSTANTS = (
    "PARTIAL_LINE",
    "PARTIAL_WORD",
    "PARTIAL_TITLE",
    "LEFT_HEADING",
    "NEXT_HEADING",
    "ACCEPTANCE_HEADING",
    "ACCEPTANCE_ITEM",
    "CLOSING_WORD",
    "CLOSING_URL",
    "SIZE_EXCLUDED_PREFIXES",
    "RECUT_LINES",
    "PARTIAL_MIN_LINES",
    "DELETION_ONLY_UNWIRE_MAX",
    "STRICT_SIZE_REPOS",
    "_EMPTY_LEFT",
    "_TILDE_BLOCK",
    "_UNCLOSED_TICK",
    "_HTML_COMMENT",
)
MIGRATED_FUNCTIONS = (
    "acceptance_items",
    "partial_claim",
    "_left_for_later_section",
    "closing_issue_refs",
    "partial_closing_refs",
    "counted_code_file",
    "_patch_lines",
    "moved_lines",
    "code_size",
    "size_numbers",
    "deletion_only_summary",
    "is_deletion_only",
    "_is_size_meta",
    "is_new_web_only",
    "size_text",
    "edited_proof_or_test",
    "partial_state",
    "thread_is_gone",
    "pass_lines",
)
BACKEND_RE = re.compile(r"(?i)\b(?:amp|t3|claude|codex|orb|pi)\b")
HEAD = "a" * 40


def _file(
    filename: str,
    *,
    status: str = "modified",
    additions: int = 0,
    deletions: int = 0,
    patch_text: str | None = None,
    **extra: object,
) -> dict[str, object]:
    entry: dict[str, object] = {
        "filename": filename,
        "status": status,
        "additions": additions,
        "deletions": deletions,
        **extra,
    }
    if patch_text is not None:
        entry["patch"] = patch_text
    return entry


class CorePolicyGatePolicyADelegationAndPurityProof(unittest.TestCase):
    def test_gate_policy_reexports_slice1a_and_has_no_local_defs(self) -> None:
        for name in MIGRATED_CONSTANTS:
            with self.subTest(constant=name):
                self.assertEqual(getattr(gate_policy, name), getattr(core_policy, name))

        for name in MIGRATED_FUNCTIONS:
            with self.subTest(function=name):
                self.assertIs(getattr(gate_policy, name), getattr(core_policy, name))

        self.assertIs(gate_policy.is_test_file, core_policy.is_test_file_entry)
        self.assertIsNot(core_policy.is_test_file, core_policy.is_test_file_entry)
        self.assertTrue(core_policy.is_test_file("test_alpha.py"))
        self.assertFalse(core_policy.is_test_file("alpha_test.py"))
        self.assertTrue(core_policy.is_test_file_entry({"filename": "pkg/alpha_test.py"}))
        self.assertTrue(gate_policy.is_test_file({"filename": "tests/helper.py"}))

        tree = ast.parse((ROOT / "coordinator/bin/gate_policy.py").read_text(encoding="utf-8"))
        local_defs = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
        for absorbed in (*MIGRATED_FUNCTIONS, "is_test_file"):
            self.assertNotIn(absorbed, local_defs, f"gate_policy.py must not locally define {absorbed}")
        for kept in ("merge_repos", "diff_files", "recorded_pass"):
            self.assertIn(kept, local_defs, f"gate_policy.py must keep IO helper {kept}")

    def test_strict_size_repos_monkeypatch_seam_isolated_on_gate_policy(self) -> None:
        original_core = core_policy.STRICT_SIZE_REPOS
        with patch.object(gate_policy, "STRICT_SIZE_REPOS", frozenset({"owner/patched"})):
            self.assertEqual(gate_policy.STRICT_SIZE_REPOS, frozenset({"owner/patched"}))
            self.assertEqual(core_policy.STRICT_SIZE_REPOS, original_core)
        self.assertEqual(gate_policy.STRICT_SIZE_REPOS, original_core)

    def test_script_mode_and_source_file_loader_imports(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONPATH"] = BIN_DIR
        probe = (
            "import core_policy, gate_policy; "
            f"names = {MIGRATED_FUNCTIONS!r}; "
            "assert all(getattr(gate_policy, n) is getattr(core_policy, n) for n in names); "
            "assert gate_policy.is_test_file is core_policy.is_test_file_entry; "
            "print(gate_policy.code_size([{'filename': 'src/a.py', 'status': 'added', 'additions': 7, 'deletions': 0}]), "
            "gate_policy.partial_closing_refs('Partial: yes\\nCloses #9'))"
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
        self.assertEqual(result.stdout.strip(), "(7, 1) ['Closes #9']")

        loader = importlib.machinery.SourceFileLoader(
            "gate_policy_slice1a_direct", str(ROOT / "coordinator/bin/gate_policy.py")
        )
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        self.assertEqual(mod.acceptance_items("## Acceptance\n- one\n2. two\n## Notes\n- ignored"), ["one", "two"])
        self.assertTrue(mod.thread_is_gone({"error": "thread_not_found"}))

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
            "pr_refs", "core_store", "gate_policy", "gate_reply", "journal", "proof_file",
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
            ("import", Path("coordinator/bin/gate_policy.py"), Path("coordinator/bin/core_policy.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/bin/gate_policy.py -> coordinator/bin/core_policy.py", findings)


class CorePolicySizeAndDeletionOnlyProof(unittest.TestCase):
    def test_file_classification_move_counting_and_iterator_safety(self) -> None:
        self.assertTrue(core_policy.is_test_file_entry(_file("a/test_x.py")))
        self.assertTrue(core_policy.is_test_file_entry(_file("a/x_test.py")))
        self.assertTrue(core_policy.is_test_file_entry(_file("scripts/selftest_run.py")))
        self.assertTrue(core_policy.is_test_file_entry(_file("pkg/tests/helpers.py")))
        self.assertFalse(core_policy.is_test_file_entry(_file("coordinator/bin/core_policy.py")))

        self.assertFalse(core_policy.counted_code_file(_file("evidence/MO-1/proof.md", status="added")))
        self.assertFalse(core_policy.counted_code_file(_file("docs/guide.txt", status="added")))
        self.assertFalse(core_policy.counted_code_file(_file("evals/harbor/tasks/t1.py", status="added")))
        self.assertFalse(core_policy.counted_code_file(_file("README.md", status="modified")))
        self.assertFalse(core_policy.counted_code_file(_file("tests/fixtures/data.json", status="added")))
        self.assertFalse(core_policy.counted_code_file(_file("tests/test_x_proof.py", status="added")))
        self.assertFalse(core_policy.counted_code_file(_file("tests/test_x.py", status="modified")))
        self.assertTrue(core_policy.counted_code_file(_file("tests/test_x.py", status="added")))

        src = _file(
            "src/a.py",
            additions=1,
            deletions=3,
            patch_text="--- a/src/a.py\n+++ b/src/a.py\n@@ -1,3 +1,1 @@\n-dup\n-dup\n-   \n-uniq\n+new_line\n",
        )
        dst = _file(
            "src/b.py",
            status="added",
            additions=4,
            deletions=0,
            patch_text="--- /dev/null\n+++ b/src/b.py\n@@ -0,0 +1,4 @@\n+dup\n+dup\n+dup\n+   \n",
        )
        no_patch = _file("src/c.py", status="added", additions=5, deletions=0)
        proof_f = _file("tests/test_x_proof.py", status="added", additions=12, deletions=0)
        docs_f = _file("docs/note.md", status="modified", additions=20, deletions=5)
        ev_f = _file("evidence/MO-1/check-proof.md", status="added", additions=8, deletions=0)
        files = [src, dst, no_patch, proof_f, docs_f, ev_f]

        # Only 2 of the 3 "+dup" lines match the 2 "-dup" lines; blank lines and +++/--- headers are ignored.
        self.assertEqual(core_policy.moved_lines(iter(files)), 2)
        self.assertEqual(core_policy.code_size(iter(files)), (7, 3))
        self.assertEqual(core_policy.size_numbers(iter(files)), {"runtime": 7, "proof": 20, "files": 3})

    def test_deletion_only_new_web_only_size_text_and_edited_tests(self) -> None:
        del_files = [
            _file("old/a.py", status="removed", deletions=120),
            _file("tests/test_old.py", status="removed", deletions=40),
            _file("src/kept.py", status="modified", additions=10, deletions=20),
            _file("evidence/MO-1/check-proof.md", status="added", additions=15),
        ]
        self.assertEqual(
            core_policy.deletion_only_summary(iter(del_files), max_unwire=30),
            {"deleted_files": 2, "deleted_lines": 160, "kept_files": 1, "kept_lines": 30},
        )
        self.assertIsNone(core_policy.deletion_only_summary(del_files, max_unwire=29))
        self.assertTrue(core_policy.is_deletion_only(del_files, max_unwire=30))
        self.assertEqual(core_policy.edited_proof_or_test(iter(del_files), max_unwire=30), [])
        self.assertEqual(core_policy.edited_proof_or_test(del_files, max_unwire=29), ["tests/test_old.py"])

        with_mod_test = [*del_files, _file("tests/test_kept.py", status="modified", additions=1, deletions=1)]
        self.assertEqual(core_policy.edited_proof_or_test(with_mod_test, max_unwire=35), ["tests/test_kept.py"])
        self.assertIsNone(core_policy.deletion_only_summary([_file("tests/test_only.py", status="removed", deletions=10)]))
        self.assertIsNone(core_policy.deletion_only_summary([*del_files, _file("src/b.bin", status="modified", binary=True)]))
        self.assertIsNone(core_policy.deletion_only_summary([*del_files, _file("src/new.py", status="added", additions=1)]))

        web_files = [
            _file("apps/web/Page.tsx", status="added", additions=220),
            _file("docs/ui.md", status="added", additions=10),
        ]
        self.assertTrue(core_policy.is_new_web_only(iter(web_files)))
        self.assertFalse(core_policy.is_new_web_only([*web_files, _file("docs/moved.md", status="renamed")]))
        self.assertFalse(
            core_policy.is_new_web_only([*web_files, _file("docs/x.md", status="renamed", previous_filename="src/x.py")])
        )
        self.assertTrue(
            core_policy.is_new_web_only([*web_files, _file("docs/b.md", status="renamed", previous_filename="docs/a.md")])
        )

        guided = core_policy.size_text(iter(web_files), 150, 3, guidance=True)
        strict = core_policy.size_text(web_files, 150, 3, guidance=False)
        self.assertIn("guidance 150 lines, 3 files", guided)
        self.assertIn("never re-cut for size", guided)
        self.assertIn("caps 150 lines, 3 files", strict)
        self.assertNotIn("never re-cut for size", strict)

        del_text = core_policy.size_text(iter(del_files), 30, 3)
        self.assertIn("Deletion-only exception (preliminary count match: 2 deleted files, 160 deleted lines", del_text)
        self.assertIn("30 changed lines in 1 kept files <= 30 unwiring cap", del_text)


class CorePolicyPartialClosingAndReplyProof(unittest.TestCase):
    def test_acceptance_partial_claim_closing_refs_and_partial_state(self) -> None:
        self.assertEqual(core_policy.acceptance_items(None), [])
        self.assertEqual(
            core_policy.acceptance_items("## Acceptance criteria\r\n- first\r\n2) second\r\n## Next\r\n- third"),
            ["first", "second"],
        )

        self.assertIsNone(core_policy.partial_claim("Refs #1", "partial-check"))
        self.assertEqual(core_policy.partial_claim("Refs #1", "Slice 1 (partial)"), "")
        self.assertEqual(
            core_policy.partial_claim("```\nPartial: yes\n```\n> **Partial: yes**.\r\n### Left for later:\r\n- rest\r\n### Done\r\n- x"),
            "- rest",
        )
        self.assertEqual(core_policy._left_for_later_section("## Left for later\n- None.\n## Left for later\n- real item"), "- real item")
        self.assertEqual(core_policy._left_for_later_section("## Left for later\n- n/a\n- no remaining work"), "")

        rich_body = "\n".join([
            "Partial: yes",
            "Closes #10, #11 and owner/repo#12",
            "Fixes: https://github.com/acme/app/issues/42",
            "Refs other/fix#99",
            'Quoted "Closes #100" and `Fixes #101`',
            "<!-- Resolves #102 -->",
            "~~~",
            "Closes #103",
            "~~~",
            "```",
            "Fixes #104",
            "```",
            "A bug fix. (#105)",
            "```",
            "Resolves #106",
        ])
        self.assertEqual(
            core_policy.closing_issue_refs(rich_body),
            ["Closes #10", "Closes #11", "Closes owner/repo#12", "Fixes acme/app#42"],
        )
        self.assertEqual(core_policy.partial_closing_refs(rich_body), core_policy.closing_issue_refs(rich_body))
        # Non-empty Left for later section triggers closing ref check even without Partial: yes
        self.assertEqual(
            core_policy.partial_closing_refs("Closes #7\n## Left for later\n- remaining task"),
            ["Closes #7"],
        )
        self.assertEqual(core_policy.partial_closing_refs("Closes #7\n## Left for later\nNone."), [])

        calls = 0

        def read_files(n: int) -> list[dict[str, object]]:
            nonlocal calls
            calls += 1
            return [_file("src/a.py", status="added", additions=n)]

        self.assertIsNone(core_policy.partial_state("Refs #1", lambda: read_files(250)))
        self.assertFalse(core_policy.partial_state("Partial: yes", lambda: read_files(250)))
        self.assertEqual(calls, 0, "read_files must not be called when claim is missing or empty")
        self.assertFalse(core_policy.partial_state("Partial: yes\n## Left for later\n- rest", lambda: read_files(199)))
        self.assertTrue(core_policy.partial_state("Partial: yes\n## Left for later\n- rest", lambda: read_files(200)))
        self.assertTrue(core_policy.partial_state("Partial: yes\n## Left for later\n- rest", lambda: read_files(300)))
        self.assertFalse(core_policy.partial_state("Partial: yes\n## Left for later\n- rest", lambda: read_files(301)))

    def test_thread_is_gone_and_pass_lines_edge_cases(self) -> None:
        self.assertTrue(core_policy.thread_is_gone("error: thread_not_found"))
        self.assertTrue(core_policy.thread_is_gone({"detail": "Thread not found".lower()}))
        self.assertFalse(core_policy.thread_is_gone({"status": "ok"}))

        self.assertEqual(core_policy.pass_lines(None), "")
        minor_json = json.dumps({
            "verdict": "FAIL",
            "findings": [{"severity": "minor", "path": "a.py", "line": 3, "text": "nit"}],
        })
        reply = "\n".join([
            "```text",
            f"CHECK: FAIL {HEAD}",
            "```",
            f"```json\n{minor_json}\n```",
            f"CHECK RECORD: {HEAD} unit_test_suite | passed",
            f"**PROVIDES: PASS {HEAD}**",
            f"`CHECK: PASS {HEAD}`",
            "**VERDICT: FAIL**",
        ])
        self.assertEqual(
            core_policy.pass_lines(reply, HEAD),
            "\n".join([
                f"CHECK RECORD: {HEAD} unit_test_suite | passed",
                f"PROVIDES: PASS {HEAD}",
                f"CHECK: PASS {HEAD}",
                "VERDICT: PASS",
            ]),
        )


if __name__ == "__main__":
    unittest.main()
