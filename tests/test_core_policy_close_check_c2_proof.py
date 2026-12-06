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
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
BIN_DIR = str(ROOT / "coordinator/bin")
if BIN_DIR not in sys.path:
    sys.path.insert(0, BIN_DIR)

from coordinator.bin import close_check, core_policy  # noqa: E402
from scripts import design_matrix  # noqa: E402

MIGRATED_CONSTANTS = (
    "MAC_OPS_CHECK_CONTEXT",
    "REVERT_TITLE",
    "FULL_SHA",
    "STANDING_INSTRUCTION",
    "OPEN_QUESTIONS",
    "SEGMENT",
    "OUT_MARKERS",
    "PROHIBITION",
    "WITHOUT_CLAUSE",
    "HEADING",
    "SCOPE_HEADING",
    "EXCLUSION_HEADING",
)
REEXPORTED_FUNCTIONS = (
    "scope_texts",
    "scope_tokens",
)
DELEGATED_CORE_HELPERS = (
    "item_scope",
    "checklist",
    "classify_report_state",
    "commit_tree_is_complete",
    "revert_proof_items",
    "provided_file_targets",
    "validate_git_tree_listing",
    "missing_provided_files",
    "apply_provided_files_result",
)
BACKEND_RE = re.compile(r"(?i)\b(?:amp|t3|claude|codex|orb|pi)\b")
SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_C = "c" * 40


class CorePolicyCloseCheckC2DelegationAndPurityProof(unittest.TestCase):
    def test_close_check_reexports_slice3c2_and_has_no_duplicate_bodies(self) -> None:
        for name in MIGRATED_CONSTANTS:
            with self.subTest(constant=name):
                self.assertEqual(getattr(close_check, name), getattr(core_policy, name))

        for name in REEXPORTED_FUNCTIONS:
            with self.subTest(function=name):
                self.assertIs(getattr(close_check, name), getattr(core_policy, name))

        for name in DELEGATED_CORE_HELPERS:
            with self.subTest(core_helper=name):
                self.assertTrue(callable(getattr(core_policy, name)))

        tree = ast.parse((ROOT / "coordinator/bin/close_check.py").read_text(encoding="utf-8"))
        local_defs = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        for absorbed in REEXPORTED_FUNCTIONS:
            self.assertNotIn(absorbed, local_defs, f"close_check.py must not locally define {absorbed}")

        # Verify thin wrappers delegate directly to core_policy with no duplicated logic.
        for wrapper_name in ("item_scope", "checklist"):
            fn = local_defs[wrapper_name]
            non_doc_stmts = [
                stmt for stmt in fn.body
                if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str))
            ]
            self.assertEqual(len(non_doc_stmts), 1, f"{wrapper_name} should be a single-statement delegator")
            self.assertIsInstance(non_doc_stmts[0], ast.Return)

        with patch.object(core_policy, "item_scope", wraps=core_policy.item_scope) as mock_item_scope:
            res = close_check.item_scope("In: `src/app.py`\n", ["src/app.py"])
        self.assertEqual(res["status"], close_check.PASS)
        mock_item_scope.assert_called_once()

        proof = "| Check | Command | Result |\n| --- | --- | --- |\n| unit | `ok` | passed |"
        with patch.object(core_policy, "checklist", wraps=core_policy.checklist) as mock_checklist:
            items = close_check.checklist(
                "In: `src/app.py`\n", "Refs #1", ["src/app.py"], "found", proof,
                "evidence/MO-1/check-proof.md", "absent",
            )
        self.assertEqual([item["status"] for item in items], [close_check.PASS, close_check.PASS, close_check.PASS, close_check.SKIPPED])
        mock_checklist.assert_called_once()

        fake_proc = subprocess.CompletedProcess(["gh"], 1, "", "HTTP 404: Not Found")
        with patch.object(close_check.gh_gateway, "run", return_value=fake_proc), \
             patch.object(core_policy, "classify_report_state", wraps=core_policy.classify_report_state) as mock_cls:
            state, detail = close_check.report_state(close_check.MAC_OPS_REPO, SHA_A)
        self.assertEqual(state, "absent")
        self.assertIn("404", detail)
        mock_cls.assert_called_once_with(1, "HTTP 404: Not Found")

        with patch.object(close_check, "_revert_api", side_effect=[
            {"merged": True, "merge_commit_sha": SHA_A},
            {"parents": [{"sha": SHA_B}]},
            {"truncated": True, "tree": []},
        ]), patch.object(core_policy, "commit_tree_is_complete", wraps=core_policy.commit_tree_is_complete) as mock_complete:
            inv = close_check._inverse_revert(
                {"title": "Revert #12", "baseRefOid": SHA_B, "headRefOid": SHA_C},
                close_check.MAC_OPS_REPO,
            )
        self.assertIsNone(inv)
        mock_complete.assert_called_once()

        with patch.object(core_policy, "revert_proof_items", wraps=core_policy.revert_proof_items) as mock_rev:
            rev_items = close_check._revert_proof(
                close_check.MAC_OPS_REPO, SHA_A, "evidence/MO-1/check-proof.md",
                close_check.proof_file.MISSING, (("blob", "100644", SHA_B), None),
                lambda _repo, _head: [{"context": close_check.MAC_OPS_CHECK_CONTEXT, "state": "success"}],
            )
        self.assertEqual([i["status"] for i in rev_items], [close_check.PASS, close_check.PASS])
        mock_rev.assert_called_once()

        scope = {"item": "scope", "status": close_check.PASS, "required": True, "detail": "ok"}
        listing = {"truncated": False, "tree": [{"type": "blob", "path": "src/app.py"}]}
        with patch.object(close_check, "gh_json", return_value=listing), \
             patch.object(core_policy, "provided_file_targets", wraps=core_policy.provided_file_targets) as mock_targets, \
             patch.object(core_policy, "validate_git_tree_listing", wraps=core_policy.validate_git_tree_listing) as mock_val, \
             patch.object(core_policy, "missing_provided_files", wraps=core_policy.missing_provided_files) as mock_missing, \
             patch.object(core_policy, "apply_provided_files_result", wraps=core_policy.apply_provided_files_result) as mock_apply:
            close_check._check_provided_files(
                scope, "## Scope\nIn: `src/app.py`\n## Provides\n- `src/app.py`\n",
                close_check.MAC_OPS_REPO, SHA_A,
            )
        self.assertEqual(scope["status"], close_check.PASS)
        mock_targets.assert_called_once()
        mock_val.assert_called_once()
        mock_missing.assert_called_once()
        mock_apply.assert_called_once()

    def test_close_check_monkeypatch_seams_preserved(self) -> None:
        with patch.object(close_check, "scope_texts", return_value=("src/custom.py", "")) as mock_st:
            res = close_check.item_scope("ignored", ["src/custom.py"])
        self.assertGreaterEqual(mock_st.call_count, 1)
        self.assertEqual(res["status"], close_check.FAIL)

        with patch.object(close_check, "scope_tokens", return_value={"src/custom.py"}) as mock_tok:
            res = close_check.item_scope("ignored", ["src/custom.py"])
        self.assertEqual(res["status"], close_check.PASS)
        mock_tok.assert_called_once_with("ignored")

        with patch.object(close_check, "exclusion_tokens", return_value={"src/app.py"}) as mock_excl:
            res = close_check.item_scope("In: `src/app.py`\n", ["src/app.py"])
        self.assertEqual(res["status"], close_check.FAIL)
        mock_excl.assert_called_once()

        body = "## Scope\nIn: `src/app.py`\n## Standing instruction\nInclude 'Open questions and assumptions'.\n"
        proof = "| Check | Command | Result |\n| --- | --- | --- |\n| unit | `ok` | passed |"
        with patch.object(close_check, "markdown_section", return_value=None) as mock_sec:
            items = close_check.checklist(
                body, "Refs #1", ["src/app.py"], "found", proof, "evidence/MO-1/check-proof.md", "absent",
            )
        self.assertEqual(items[0]["status"], close_check.PASS)
        mock_sec.assert_called_once_with(body, close_check.STANDING_INSTRUCTION)

        with patch.object(close_check, "item_scope", return_value={"item": "scope", "status": close_check.PASS, "required": True, "detail": "mocked"}) as mock_is:
            items = close_check.checklist(
                "no scope", "Refs #1", ["src/anything.py"], "found", proof, "evidence/MO-1/check-proof.md", "absent",
            )
        self.assertEqual(items[0]["detail"], "mocked")
        mock_is.assert_called_once()

        with patch.object(close_check.gate_policy, "partial_closing_refs", return_value=["Closes #9"]) as mock_close:
            items = close_check.checklist(
                "In: `src/app.py`\n", "Refs #9", ["src/app.py"], "found", proof, "evidence/MO-1/check-proof.md", "absent",
            )
        self.assertEqual(items[0]["status"], close_check.FAIL)
        self.assertIn("Closes #9", items[0]["detail"])
        mock_close.assert_called_once()

        scope = {"item": "scope", "status": close_check.PASS, "required": True, "detail": "ok"}
        with patch.object(close_check, "_provides_tokens", return_value=set()) as mock_prov:
            close_check._check_provided_files(scope, "## Provides\n- `src/app.py`", close_check.MAC_OPS_REPO, SHA_A)
        mock_prov.assert_called_once()
        self.assertEqual(scope["status"], close_check.PASS)

    def test_script_mode_package_mode_and_source_file_loader_parity(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONPATH"] = BIN_DIR
        probe = (
            "import core_policy, close_check; "
            f"funcs = {REEXPORTED_FUNCTIONS!r}; "
            "assert all(getattr(close_check, n) is getattr(core_policy, n) for n in funcs); "
            f"consts = {MIGRATED_CONSTANTS!r}; "
            "assert all(getattr(close_check, n) == getattr(core_policy, n) for n in consts); "
            "toks = sorted(close_check.scope_tokens('## Scope\\nIn: `src/a.py`\\nOut: `src/b.py`')); "
            "print(toks, close_check.item_scope('In: `src/a.py`', ['src/a.py'])['status'])"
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
        self.assertEqual(result.stdout.strip(), "['src/a.py'] pass")

        loader = importlib.machinery.SourceFileLoader(
            "close_check_slice3c2_direct", str(ROOT / "coordinator/bin/close_check.py")
        )
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        self.assertEqual(mod.scope_tokens("## Scope\n- `src/x.py`\n## Out of scope\n- `src/y.py`"), {"src/x.py"})
        self.assertEqual(mod.item_scope("In: `src/x.py`", ["src/x.py"])["status"], close_check.PASS)

    def test_core_policy_purity_stdlib_only_no_writers_or_backend_strings(self) -> None:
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
            "close_check", "proof_file", "gate_policy", "gh_gateway", "prompt_paths",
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

        writer_names = {method.rsplit(".", 1)[-1] for method in design_matrix.WRITE_CALLS}
        defined_or_called = {
            node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
        } | {
            node.func.id if isinstance(node.func, ast.Name) else node.func.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, (ast.Name, ast.Attribute))
        }
        self.assertFalse(defined_or_called & writer_names, f"writer names in core_policy: {defined_or_called & writer_names}")

        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/bin/close_check.py"), Path("coordinator/bin/core_policy.py")),
            rows,
        )
        self.assertFalse(
            any(kind == "writer" and path == Path("coordinator/bin/core_policy.py") for kind, path, _ in rows),
            "core_policy.py must never register as a state writer",
        )
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/bin/close_check.py -> coordinator/bin/core_policy.py", findings)


class CorePolicyCloseCheckC2FunctionalProof(unittest.TestCase):
    def test_scope_texts_headings_fences_prohibitions_without_and_inline_code(self) -> None:
        self.assertEqual(core_policy.scope_texts(None), ("", ""))
        self.assertEqual(core_policy.scope_texts("Background only naming src/bg.py."), ("", ""))

        body = "\n".join([
            "Background mentions `src/bg.py`.",
            "## Scope",
            "Edit `src/main.py` without touching `src/frozen.py`.",
            "Do not edit `src/forbidden.py`.",
            "Never file follow-up issues for `src/ok.py`.",
            "Keep literal `must not change src/code.py` and `Out: src/in_code.py` in scope.",
            "```markdown",
            "## Out of scope",
            "- src/fenced_in_scope.py",
            "```",
            "## Out of scope",
            "- `src/excluded.py`",
            "### Scope",
            "In: `src/still_excluded.py`",
            "~~~md",
            "## Scope",
            "- src/fenced_excluded.py",
            "~~~",
            "## Scope",
            "Inside: `src/reopened.py`; except: `src/excepted.py`.",
        ])
        declared, excluded = core_policy.scope_texts(body)
        for token in ("src/main.py", "src/ok.py", "src/code.py", "src/in_code.py", "src/fenced_in_scope.py", "src/reopened.py"):
            self.assertIn(token, declared)
        for token in ("src/bg.py", "src/frozen.py", "src/forbidden.py", "src/excluded.py", "src/still_excluded.py", "src/fenced_excluded.py", "src/excepted.py"):
            self.assertNotIn(token, declared)
        for token in ("src/frozen.py", "src/forbidden.py", "src/excluded.py", "src/still_excluded.py", "src/fenced_excluded.py", "src/excepted.py"):
            self.assertIn(token, excluded)

    def test_scope_tokens_and_item_scope_edges(self) -> None:
        body = (
            "## Scope\n"
            "- Update `src/app.py`, Dockerfile.worker, and https://example.org/ignored.py.\n"
            "- Out: `src/drop.py`, `./src/rel.py`.\n"
            "- In: `src/drop.py`, `src/rel.py`.\n"
        )
        # Note: Out sets exclusion within the section; inline In cannot lift exclusion.
        self.assertEqual(core_policy.scope_tokens(body), {"src/app.py", "Dockerfile.worker"})

        err_item = core_policy.item_scope(body, ["src/app.py"], error="API 502")
        self.assertEqual(err_item["status"], core_policy.FAIL)
        self.assertTrue(err_item.get("unknown"))

        ok_item = core_policy.item_scope(body, ["src/app.py", "Dockerfile.worker"], evidence="evidence/MO-9")
        self.assertEqual(ok_item["status"], core_policy.PASS)

        excl_item = core_policy.item_scope(body, ["src/app.py", "src/rel.py"], strict=False)
        self.assertEqual(excl_item["status"], core_policy.FAIL)

    def test_checklist_standing_instruction_partial_closing_and_overrides(self) -> None:
        proof = "| Check | Command | Result |\n| --- | --- | --- |\n| unit | `ok` | passed |"
        ticket_body = (
            "## Scope\nIn: `src/app.py`\n\n"
            "## Standing instruction\n"
            "Always include 'Open questions and assumptions' in the PR body.\n"
        )
        missing_oq = core_policy.checklist(
            ticket_body, "Refs #1", ["src/app.py"], "found", proof, "evidence/MO-1/check-proof.md", "absent",
        )
        self.assertEqual(missing_oq[0]["status"], core_policy.FAIL)
        self.assertIn("Open questions and assumptions", missing_oq[0]["detail"])

        with_oq = core_policy.checklist(
            ticket_body,
            "Refs #1\n\n## Open questions and assumptions\nNone.\n",
            ["src/app.py"], "found", proof, "evidence/MO-1/check-proof.md", "absent",
        )
        self.assertEqual([i["status"] for i in with_oq], [core_policy.PASS, core_policy.PASS, core_policy.PASS, core_policy.SKIPPED])

        partial_closing = core_policy.checklist(
            "In: `src/app.py`\n",
            "Partial: yes\nCloses #7\n",
            ["src/outside.py"], "found", proof, "evidence/MO-1/check-proof.md", "absent",
        )
        self.assertEqual(partial_closing[0]["status"], core_policy.FAIL)
        self.assertIn("outside the ticket's stated scope", partial_closing[0]["detail"])
        self.assertIn("Closes #7", partial_closing[0]["detail"])

        override = {"item": "scope", "status": core_policy.PASS, "required": True, "detail": "revert override"}
        overridden = core_policy.checklist(
            ticket_body, "Refs #1", ["src/unlisted.py"], "missing", None, "evidence/MO-1/check-proof.md", "absent",
            scope_override=override,
            repo_items=(
                {"item": "proof file", "status": core_policy.PASS, "required": True, "detail": "ok"},
                {"item": "checks", "status": core_policy.PASS, "required": True, "detail": "ok"},
            ),
        )
        self.assertIs(overridden[0], override)
        self.assertEqual([i["status"] for i in overridden], [core_policy.PASS, core_policy.PASS, core_policy.PASS, core_policy.SKIPPED])

    def test_classify_report_state_commit_tree_and_revert_proof_items(self) -> None:
        self.assertEqual(core_policy.classify_report_state(0, "ignored"), ("exists", ""))
        self.assertEqual(core_policy.classify_report_state(1, "  gh: Not Found (HTTP 404)\n"), ("absent", "gh: Not Found (HTTP 404)"))
        self.assertEqual(core_policy.classify_report_state(1, "502 Bad Gateway\nsecond line"), ("unknown", "502 Bad Gateway"))
        self.assertEqual(core_policy.classify_report_state(2, "   "), ("unknown", "gh exited 2"))

        listing = {
            "truncated": False,
            "tree": [
                {"type": "tree", "path": "src"},
                {"type": "blob", "path": "src/a.py"},
            ],
        }
        valid_files = {"src/a.py": ("blob", "100644", SHA_A)}
        self.assertTrue(core_policy.commit_tree_is_complete(listing, valid_files))
        self.assertFalse(core_policy.commit_tree_is_complete(listing, None))
        self.assertFalse(core_policy.commit_tree_is_complete({**listing, "truncated": True}, valid_files))
        self.assertFalse(core_policy.commit_tree_is_complete({"truncated": False, "tree": [{"path": "src/a.py"}]}, valid_files))
        self.assertFalse(core_policy.commit_tree_is_complete(listing, {}))
        self.assertFalse(core_policy.commit_tree_is_complete(listing, {"src/a.py": ("blob", "100644", "short")}))
        self.assertFalse(core_policy.commit_tree_is_complete(listing, {"src/a.py": ("", "100644", SHA_A)}))

        ok_proof, ok_checks = core_policy.revert_proof_items(SHA_A, "evidence/MO-1/check-proof.md", core_policy.PROOF_MISSING, "success")
        self.assertEqual((ok_proof["status"], ok_checks["status"]), (core_policy.PASS, core_policy.PASS))
        self.assertFalse(ok_proof["unknown"])

        bad_proof, bad_checks = core_policy.revert_proof_items(SHA_A, "evidence/MO-1/check-proof.md", core_policy.PROOF_MISSING, "missing")
        self.assertEqual((bad_proof["status"], bad_checks["status"]), (core_policy.FAIL, core_policy.FAIL))
        self.assertTrue(bad_proof["unknown"])
        self.assertIn(core_policy.MAC_OPS_CHECK_CONTEXT, bad_proof["detail"])

        coerced_proof, coerced_checks = core_policy.revert_proof_items(SHA_A, "evidence/MO-1/check-proof.md", core_policy.PROOF_FOUND)
        self.assertEqual(coerced_proof["status"], core_policy.FAIL)
        self.assertIn("no passing full-check receipt", coerced_proof["detail"])
        self.assertEqual(coerced_checks["status"], core_policy.SKIPPED)
        self.assertNotIn("unknown", coerced_checks)

        unreadable_proof, unreadable_checks = core_policy.revert_proof_items(SHA_A, "evidence/MO-1/check-proof.md", core_policy.PROOF_UNREADABLE)
        self.assertTrue(unreadable_proof.get("unknown"))
        self.assertTrue(unreadable_checks.get("unknown"))

    def test_provided_files_targets_tree_validation_missing_and_apply(self) -> None:
        self.assertEqual(core_policy.provided_file_targets("no provides"), (set(), set()))

        body = "\n".join([
            "## Scope",
            "- `src/app.py`, `docs/`: update",
            "## Provides",
            "- Add `src/app.py`, `./bin/run`, `Makefile`, `Dockerfile.app`, `other/extra.py`, and `cmd_only`.",
        ])
        required, unscoped = core_policy.provided_file_targets(body)
        self.assertEqual(required, {"src/app.py", "./bin/run", "Makefile", "Dockerfile.app"})
        self.assertEqual(unscoped, {"other/extra.py"})

        good_listing = {"truncated": False, "tree": [{"type": "blob", "path": "src/app.py"}]}
        self.assertIs(core_policy.validate_git_tree_listing(good_listing), good_listing)
        trunc_listing = {"truncated": True}
        self.assertIs(core_policy.validate_git_tree_listing(trunc_listing), trunc_listing)

        for bad in (
            None,
            "not-a-dict",
            {"truncated": "no"},
            {"truncated": False, "tree": "not-a-list"},
            {"truncated": False, "tree": [{"type": "weird", "path": "a.py"}]},
            {"truncated": False, "tree": [{"type": "blob", "path": ""}]},
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    core_policy.validate_git_tree_listing(bad)

        tree = {
            "src/app.py": ("blob", "100644", SHA_A),
            "nested/Makefile": ("blob", "100644", SHA_B),
            "other/existing.py": ("blob", "100644", SHA_C),
        }
        missing = core_policy.missing_provided_files(required, unscoped | {"absent_root/file.py"}, tree)
        self.assertEqual(missing, ["Dockerfile.app", "bin/run", "other/extra.py"])

        # Apply: unreadable tree flips PASS -> FAIL+unknown, leaves already-FAIL intact.
        s_pass = {"item": "scope", "status": core_policy.PASS, "required": True, "detail": "ok"}
        core_policy.apply_provided_files_result(s_pass, None)
        self.assertEqual(s_pass["status"], core_policy.FAIL)
        self.assertTrue(s_pass["unknown"])

        s_fail = {"item": "scope", "status": core_policy.FAIL, "required": True, "detail": "already failed"}
        core_policy.apply_provided_files_result(s_fail, None)
        self.assertEqual(s_fail["detail"], "already failed")

        core_policy.apply_provided_files_result(s_fail, ["bin/run"])
        self.assertEqual(s_fail["detail"], "already failed. missing Provides files at the PR head: bin/run")
        self.assertFalse(s_fail["unknown"])

        s_ok = {"item": "scope", "status": core_policy.PASS, "required": True, "detail": "ok"}
        core_policy.apply_provided_files_result(s_ok, [])
        self.assertEqual(s_ok["status"], core_policy.PASS)


if __name__ == "__main__":
    unittest.main()
