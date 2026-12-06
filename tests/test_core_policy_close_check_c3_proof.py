from __future__ import annotations

import ast
import contextlib
import importlib.machinery
import importlib.util
import io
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

MIGRATED_CONSTANTS = ("FILE_PAGES",)
REEXPORTED_FUNCTIONS = ("_tree_delta",)
DELEGATED_CORE_HELPERS = (
    "collect_pr_files",
    "validate_full_sha",
    "merge_base_sha",
    "tree_delta",
    "evaluate_inverse_revert",
    "extract_pr_metadata",
    "extract_ticket_metadata",
    "classify_check_repo",
    "resolve_repo_proof",
    "resolve_proof_change",
    "reader_report_state",
    "revert_scope_override",
    "finalize_check_result",
    "render_close_check_output",
    "render_close_check_error",
)
BACKEND_RE = re.compile(r"(?i)\b(?:amp|t3|claude|codex|orb|pi)\b")
SHA_1 = "1" * 40
SHA_2 = "2" * 40
SHA_3 = "3" * 40
SHA_4 = "4" * 40
SHA_5 = "5" * 40


def _blob(char: str, mode: str = "100644") -> tuple[str, str, str]:
    return ("blob", mode, char * 40)


def _tree_listing(entries: dict[str, tuple[str, str, str]]) -> dict[str, object]:
    return {
        "truncated": False,
        "tree": [
            {"path": path, "type": kind, "mode": mode, "sha": sha}
            for path, (kind, mode, sha) in entries.items()
        ],
    }


class CorePolicyCloseCheckC3DelegationAndPurityProof(unittest.TestCase):
    def test_close_check_delegates_slice3c3_without_duplicate_bodies(self) -> None:
        for name in MIGRATED_CONSTANTS:
            with self.subTest(constant=name):
                self.assertEqual(getattr(close_check, name), getattr(core_policy, name))

        self.assertIs(close_check._tree_delta, core_policy.tree_delta)

        for name in DELEGATED_CORE_HELPERS:
            with self.subTest(core_helper=name):
                self.assertTrue(callable(getattr(core_policy, name)))

        tree = ast.parse((ROOT / "coordinator/bin/close_check.py").read_text(encoding="utf-8"))
        local_defs = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        self.assertNotIn("_tree_delta", local_defs, "close_check.py must re-export _tree_delta, not define it")

        for wrapper_name in ("fetch_files", "_merge_base", "_inverse_revert"):
            fn = local_defs[wrapper_name]
            non_doc = [
                stmt for stmt in fn.body
                if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str))
            ]
            self.assertEqual(len(non_doc), 1, f"{wrapper_name} must be a single-statement delegator")
            self.assertIsInstance(non_doc[0], ast.Return)

        # Live wrap verification for fetch_files, _merge_base, _inverse_revert, run_check, and main.
        with patch.object(close_check, "gh_json", return_value=[{"filename": "src/a.py", "status": "added"}]), \
             patch.object(core_policy, "collect_pr_files", wraps=core_policy.collect_pr_files) as mock_collect:
            added: set[str] = set()
            changed, scope, err = close_check.fetch_files("o/r", 7, expected=1, added=added)
        self.assertEqual((changed, scope, err, added), (["src/a.py"], ["src/a.py"], "", {"src/a.py"}))
        mock_collect.assert_called_once()

        with patch.object(close_check, "_revert_api", return_value={"merge_base_commit": {"sha": SHA_1}}), \
             patch.object(core_policy, "merge_base_sha", wraps=core_policy.merge_base_sha) as mock_mb:
            self.assertEqual(close_check._merge_base("o/r", SHA_2, SHA_3), SHA_1)
        mock_mb.assert_called_once()

        with patch.object(core_policy, "evaluate_inverse_revert", wraps=core_policy.evaluate_inverse_revert) as mock_inv:
            self.assertIsNone(close_check._inverse_revert({"title": "Normal PR"}, "o/r"))
        mock_inv.assert_called_once()

        proof_md = "| Check | Command | Result |\n| --- | --- | --- |\n| unit | `ok` | passed |"
        proof_path = "evidence/MO-9/check-proof.md"

        def fake_gh(args: list[str], **_kwargs: object) -> object:
            if args[:2] == ["pr", "view"]:
                return {
                    "state": "MERGED", "baseRefOid": SHA_1, "headRefOid": SHA_2,
                    "body": "Refs #9", "mergeCommit": {"oid": SHA_3},
                    "title": "MO-9 · Check", "changedFiles": 2,
                }
            if args[:2] == ["issue", "view"]:
                return {"title": "MO-9 · Check", "body": "In: `src/a.py`"}
            return [{"filename": "src/a.py"}, {"filename": proof_path}]

        def fake_reader(path: str, _ref: str) -> tuple[str, str | None]:
            return (close_check.proof_file.FOUND, proof_md) if path == proof_path else (close_check.proof_file.MISSING, None)

        with patch.object(close_check, "gh_json", side_effect=fake_gh), \
             patch.object(core_policy, "extract_pr_metadata", wraps=core_policy.extract_pr_metadata) as mock_pr_meta, \
             patch.object(core_policy, "extract_ticket_metadata", wraps=core_policy.extract_ticket_metadata) as mock_t_meta, \
             patch.object(core_policy, "classify_check_repo", wraps=core_policy.classify_check_repo) as mock_repo, \
             patch.object(core_policy, "resolve_repo_proof", wraps=core_policy.resolve_repo_proof) as mock_rp, \
             patch.object(core_policy, "resolve_proof_change", wraps=core_policy.resolve_proof_change) as mock_pc, \
             patch.object(core_policy, "reader_report_state", wraps=core_policy.reader_report_state) as mock_rrs, \
             patch.object(core_policy, "revert_scope_override", wraps=core_policy.revert_scope_override) as mock_rso, \
             patch.object(core_policy, "finalize_check_result", wraps=core_policy.finalize_check_result) as mock_fin:
            res = close_check.run_check(close_check.MAC_OPS_REPO, 10, reader=fake_reader)
        self.assertEqual(close_check.blocking(res["items"]), [])
        for mock_fn in (mock_pr_meta, mock_t_meta, mock_rp, mock_pc, mock_rrs, mock_rso, mock_fin):
            mock_fn.assert_called_once()
        self.assertGreaterEqual(mock_repo.call_count, 1)

        buf = io.StringIO()
        with patch.object(close_check, "run_check", return_value=res), \
             patch.object(core_policy, "render_close_check_output", wraps=core_policy.render_close_check_output) as mock_out, \
             contextlib.redirect_stdout(buf):
            code = close_check.main(["--repo", close_check.MAC_OPS_REPO, "--pr", "10"])
        self.assertEqual(code, 0)
        self.assertIn("RESULT: PASS", buf.getvalue())
        mock_out.assert_called_once()

        err_buf = io.StringIO()
        with patch.object(close_check, "run_check", side_effect=RuntimeError("gh failed")), \
             patch.object(core_policy, "render_close_check_error", wraps=core_policy.render_close_check_error) as mock_err, \
             contextlib.redirect_stdout(err_buf):
            err_code = close_check.main(["--repo", close_check.MAC_OPS_REPO, "--pr", "10"])
        self.assertEqual(err_code, 1)
        self.assertIn("gh failed", err_buf.getvalue())
        mock_err.assert_called_once()

    def test_close_check_monkeypatch_seams_preserved(self) -> None:
        # FILE_PAGES + gh_json seam in fetch_files
        full_page = [{"filename": f"src/f{i}.py"} for i in range(100)]
        with patch.object(close_check, "FILE_PAGES", 1), \
             patch.object(close_check, "gh_json", return_value=full_page) as mock_gh:
            changed, _, err = close_check.fetch_files("o/r", 3)
        self.assertEqual(len(changed), 100)
        self.assertEqual(err, "")
        mock_gh.assert_called_once()

        # _merge_base and _tree_delta seams in _inverse_revert
        before = {"src/a.py": _blob("a")}
        after = {"src/a.py": _blob("b")}
        responses = {
            "pulls/12": {"merged": True, "merge_commit_sha": SHA_1},
            f"git/commits/{SHA_1}": {"parents": [{"sha": SHA_2}]},
            f"git/trees/{SHA_1}?recursive=1": _tree_listing(after),
            f"git/trees/{SHA_2}?recursive=1": _tree_listing(before),
            f"git/trees/{SHA_3}?recursive=1": _tree_listing(before),
        }
        with patch.object(close_check, "_revert_api", side_effect=lambda _r, ep: responses[ep]), \
             patch.object(close_check, "_merge_base", return_value=SHA_1) as mock_mb, \
             patch.object(close_check, "_tree_delta", wraps=core_policy.tree_delta) as mock_td:
            inv = close_check._inverse_revert(
                {"title": "Revert #12", "baseRefOid": SHA_1, "headRefOid": SHA_3},
                close_check.MAC_OPS_REPO,
            )
        self.assertIsNotNone(inv)
        assert inv is not None
        self.assertEqual(inv[0], 12)
        mock_mb.assert_called_once()
        self.assertEqual(mock_td.call_count, 2)

        # blocking seam in main
        fake_res = {
            "repo": "o/r", "pr": 5, "issue": 9, "merge": SHA_1, "files": [],
            "items": [{"item": "scope", "status": close_check.PASS, "required": True, "detail": "ok"}],
        }
        buf = io.StringIO()
        with patch.object(close_check, "run_check", return_value=fake_res), \
             patch.object(close_check, "blocking", return_value=[fake_res["items"][0]]) as mock_blk, \
             contextlib.redirect_stdout(buf):
            code = close_check.main(["--repo", "o/r", "--pr", "5"])
        self.assertEqual(code, 1)
        self.assertIn("RESULT: FAIL o/r#9", buf.getvalue())
        mock_blk.assert_called_once()

        # changed_proof and issue_of seams in run_check
        def fake_gh_non_mac(args: list[str], **_kwargs: object) -> object:
            if args[:2] == ["pr", "view"]:
                return {
                    "state": "MERGED", "baseRefOid": SHA_1, "headRefOid": SHA_2,
                    "body": f"Builder check: PASS {SHA_2}", "mergeCommit": {"oid": SHA_2},
                    "title": "Misc change", "changedFiles": 1,
                }
            if args[:2] == ["issue", "view"]:
                return {"title": "PROJ-77 · Work", "body": "In: `src/a.py`"}
            return [{"filename": "src/a.py"}]

        with patch.object(close_check, "gh_json", side_effect=fake_gh_non_mac), \
             patch.object(close_check, "issue_of", return_value=77) as mock_iof:
            res = close_check.run_check("shyamsivakumar/other", 4)
        self.assertEqual(res["issue"], 77)
        mock_iof.assert_called_once()

    def test_script_mode_package_mode_and_source_file_loader_parity(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONPATH"] = BIN_DIR
        probe = (
            "import core_policy, close_check; "
            "assert close_check.FILE_PAGES == core_policy.FILE_PAGES == 30; "
            "assert close_check._tree_delta is core_policy.tree_delta; "
            "delta = close_check._tree_delta({'a': 1}, {'a': 2, 'b': 3}); "
            "lines, code = core_policy.render_close_check_error('boom'); "
            "print(sorted(delta.keys()), code, lines[-1])"
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=BIN_DIR, env=env, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "['a', 'b'] 1 RESULT: FAIL")

        loader = importlib.machinery.SourceFileLoader(
            "close_check_slice3c3_direct", str(ROOT / "coordinator/bin/close_check.py")
        )
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        self.assertEqual(mod.FILE_PAGES, core_policy.FILE_PAGES)
        self.assertEqual(mod._tree_delta({"x": 1}, {"y": 2}), {"x": (1, None), "y": (None, 2)})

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


class CorePolicyCloseCheckC3FunctionalProof(unittest.TestCase):
    def test_collect_pr_files_pagination_renames_added_and_errors(self) -> None:
        page1 = [{"filename": f"src/f{i}.py", "status": "added" if i == 0 else "modified"} for i in range(100)]
        page2 = [
            {"filename": "src/new.py", "previous_filename": "legacy/old.py", "status": "renamed"},
            "ignored-non-mapping",
            {"filename": "", "previous_filename": "legacy/only_prev.py"},
        ]
        added: set[str] = set()
        changed, scope, err = core_policy.collect_pr_files(
            lambda p: page1 if p == 1 else page2, expected=101, added=added,
        )
        self.assertEqual(err, "")
        self.assertEqual(len(changed), 101)
        self.assertEqual(added, {"src/f0.py"})
        self.assertIn("legacy/old.py", scope)
        self.assertIn("legacy/only_prev.py", scope)

        # Expected mismatch triggers refusal message.
        _, _, mismatch = core_policy.collect_pr_files(lambda _p: [{"filename": "a.py"}], expected=2)
        self.assertEqual(mismatch, "the pull request changes 2 files and 1 were read")

        # RuntimeError mid-pagination stops and preserves error without overwriting by expected mismatch.
        def flaky(page: int) -> list[dict[str, str]]:
            if page == 1:
                return page1
            raise RuntimeError("API 503")

        partial, _, fail_err = core_policy.collect_pr_files(flaky, expected=150)
        self.assertEqual(len(partial), 100)
        self.assertEqual(fail_err, "API 503")

        # Non-list response stops cleanly; max_pages caps reads.
        self.assertEqual(core_policy.collect_pr_files(lambda _p: {"error": "nope"}), ([], [], ""))
        calls: list[int] = []
        core_policy.collect_pr_files(lambda p: (calls.append(p), page1)[1], max_pages=2)
        self.assertEqual(calls, [1, 2])

    def test_sha_validation_merge_base_tree_delta_and_entries(self) -> None:
        self.assertEqual(core_policy.validate_full_sha(SHA_1), SHA_1)
        for bad in (None, 123, "abc", "A" * 40, SHA_1 + "0", SHA_1 + "\n"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    core_policy.validate_full_sha(bad, "bad ref")

        seen: list[str] = []
        mb = core_policy.merge_base_sha(SHA_1, SHA_2, lambda ep: (seen.append(ep), {"merge_base_commit": {"sha": SHA_3}})[1])
        self.assertEqual(mb, SHA_3)
        self.assertEqual(seen, [f"compare/{SHA_1}...{SHA_2}?per_page=1"])

        with self.assertRaises(ValueError):
            core_policy.merge_base_sha(SHA_1, SHA_2, lambda _ep: {"merge_base_commit": {"sha": None}})

        # tree_delta preserves sorted order and distinguishes missing key from None value.
        delta = core_policy.tree_delta(
            {"b": _blob("b"), "same": _blob("s"), "gone": None},
            {"a": _blob("a"), "same": _blob("s")},
        )
        self.assertEqual(list(delta.keys()), ["a", "b", "gone"])
        self.assertEqual(delta["a"], (None, _blob("a")))
        self.assertEqual(delta["b"], (_blob("b"), None))
        self.assertEqual(delta["gone"], (None, None))

        # _tree_entries_from_listing handles valid, truncated, and malformed listings.
        good = _tree_listing({"src/a.py": _blob("a")})
        good["tree"].append({"path": "src", "type": "tree", "mode": "040000", "sha": SHA_1})  # type: ignore[union-attr]
        self.assertEqual(core_policy._tree_entries_from_listing(good), {"src/a.py": _blob("a")})
        self.assertIsNone(core_policy._tree_entries_from_listing({"truncated": True, "tree": []}))
        self.assertIsNone(core_policy._tree_entries_from_listing({"truncated": False, "tree": [{"type": "blob", "path": ""}]}))
        self.assertIsNone(core_policy._tree_entries_from_listing("not-a-mapping"))

    def test_evaluate_inverse_revert_exact_receipt_and_failure_edges(self) -> None:
        proof = "evidence/MO-12/check-proof.md"
        parent_tree = {"src/a.py": _blob("a")}
        merged_tree = {"src/a.py": _blob("b"), proof: _blob("c")}
        revert_tree = dict(parent_tree)
        receipt_tree = {**parent_tree, proof: _blob("d")}

        trees = {
            SHA_1: parent_tree,
            SHA_2: merged_tree,
            SHA_3: revert_tree,
            SHA_4: receipt_tree,
        }
        calls: list[str] = []

        def api(ep: str) -> object:
            calls.append(ep)
            if ep == "pulls/12":
                return {"merged": True, "merge_commit_sha": SHA_2}
            if ep == f"git/commits/{SHA_2}":
                return {"parents": [{"sha": SHA_1}]}
            if ep == f"compare/{SHA_2}...{SHA_3}?per_page=1":
                return {"merge_base_commit": {"sha": SHA_2}}
            if ep == f"compare/{SHA_2}...{SHA_4}?per_page=1":
                return {"merge_base_commit": {"sha": SHA_2}}
            if ep == f"compare/{SHA_3}...{SHA_4}?per_page=1":
                return {"merge_base_commit": {"sha": SHA_3}}
            if ep.startswith("git/trees/"):
                ref = ep.split("/")[-1].split("?")[0]
                return _tree_listing(trees[ref])
            raise RuntimeError(f"unexpected {ep}")

        # Non-revert title makes zero API calls.
        self.assertIsNone(core_policy.evaluate_inverse_revert({"title": "Normal PR"}, api))
        self.assertEqual(calls, [])

        # Exact inverse revert without matching checked SHA.
        res = core_policy.evaluate_inverse_revert(
            {"title": "Revert #12: rollback", "baseRefOid": SHA_2, "headRefOid": SHA_3}, api,
        )
        assert res is not None
        self.assertEqual(res[0], 12)
        self.assertEqual(res[2], False)
        # SHA_2 tree is cached and fetched only once even though used as both merged and merge_base.
        self.assertEqual(calls.count(f"git/trees/{SHA_2}?recursive=1"), 1)

        # Exact inverse revert with checked == head.
        res_checked = core_policy.evaluate_inverse_revert(
            {"title": "Revert #12", "baseRefOid": SHA_2, "headRefOid": SHA_3}, api, checked=SHA_3,
        )
        assert res_checked is not None
        self.assertTrue(res_checked[2])

        # Exact revert followed by a receipt-only commit on proof_path.
        res_receipt = core_policy.evaluate_inverse_revert(
            {"title": "Revert #12", "baseRefOid": SHA_2, "headRefOid": SHA_4},
            api, proof_path=proof, checked=SHA_3,
        )
        assert res_receipt is not None
        self.assertEqual((res_receipt[0], res_receipt[2]), (12, True))

        # Executable mode on proof_path disqualifies receipt-only commit.
        trees[SHA_4] = {**parent_tree, proof: _blob("d", "100755")}
        self.assertIsNone(core_policy.evaluate_inverse_revert(
            {"title": "Revert #12", "baseRefOid": SHA_2, "headRefOid": SHA_4},
            api, proof_path=proof, checked=SHA_3,
        ))

        # Unmerged original PR returns None.
        self.assertIsNone(core_policy.evaluate_inverse_revert(
            {"title": "Revert #12", "baseRefOid": SHA_2, "headRefOid": SHA_3},
            lambda ep: {"merged": False, "merge_commit_sha": SHA_2} if ep == "pulls/12" else api(ep),
        ))

    def test_metadata_repo_classification_proof_resolution_and_rendering(self) -> None:
        # extract_pr_metadata & extract_ticket_metadata & classify_check_repo
        self.assertEqual(
            core_policy.extract_pr_metadata({"headRefOid": SHA_1, "body": "Refs #42", "title": "Fix"}),
            (SHA_1, SHA_1, 42, "Fix"),
        )
        self.assertEqual(
            core_policy.extract_pr_metadata({"headRefOid": SHA_1, "mergeCommit": {"oid": SHA_2}, "body": "Refs #42"}, issue=99),
            (SHA_1, SHA_2, 99, ""),
        )
        self.assertEqual(core_policy.extract_ticket_metadata(None, "Fallback"), ("", "Fallback"))
        self.assertEqual(core_policy.extract_ticket_metadata({"body": None, "title": ""}, "Fallback"), ("", "Fallback"))
        self.assertEqual(core_policy.extract_ticket_metadata({"body": "In: a.py", "title": "MO-1"}, "Fallback"), ("In: a.py", "MO-1"))
        self.assertEqual(core_policy.classify_check_repo("SHYAMSIVAKUMAR/MAC-OPS"), (True, False))
        self.assertEqual(core_policy.classify_check_repo("ShyamSivakumar/Strategy-Replay-Workbench"), (False, True))
        self.assertEqual(core_policy.classify_check_repo(None), (False, False))

        # resolve_repo_proof: non-mac-ops SRW vs third-party
        status_calls = 0

        def read_statuses() -> list[dict[str, str]]:
            nonlocal status_calls
            status_calls += 1
            return [{"context": core_policy.SRW_CHECK_CONTEXT, "state": "success"}]

        st, txt, rev, items = core_policy.resolve_repo_proof(
            core_policy.SRW_REPO, {"body": ""}, SHA_1, SHA_1, "p.md", [], "",
            read_proof=lambda *_: self.fail("should not read proof"),
            inverse_revert_fn=lambda *_: self.fail("should not check revert"),
            revert_proof_fn=lambda *_: self.fail("should not build revert proof"),
            read_statuses=read_statuses,
        )
        self.assertEqual((st, txt, rev, status_calls), (core_policy.PROOF_MISSING, None, None, 1))
        assert items is not None
        self.assertEqual(items[0]["status"], core_policy.PASS)

        # Third-party repo never reads statuses.
        core_policy.resolve_repo_proof(
            "o/other", {"body": f"Builder check: PASS {SHA_1}"}, SHA_1, SHA_1, "p.md", [], "",
            read_proof=lambda *_: self.fail("should not read proof"),
            inverse_revert_fn=lambda *_: None,
            revert_proof_fn=lambda *_: self.fail("unused"),
            read_statuses=lambda: self.fail("should not read statuses"),
        )

        # mac-ops revert candidate whose inverse keys mismatch scope_files falls back to merge proof.
        reads: list[tuple[str, str]] = []
        st2, txt2, rev2, items2 = core_policy.resolve_repo_proof(
            core_policy.MAC_OPS_REPO, {"title": "Revert #9"}, SHA_1, SHA_2, "evidence/MO-1/check-proof.md",
            ["src/a.py"], "",
            read_proof=lambda p, ref: (reads.append((p, ref)), (core_policy.PROOF_FOUND, f"at:{ref}"))[1],
            inverse_revert_fn=lambda _ch: (9, {"src/other.py": (_blob("a"), None)}, False),
            revert_proof_fn=lambda *_: self.fail("mismatch must reject revert"),
            read_statuses=lambda: [],
        )
        self.assertIsNone(rev2)
        self.assertIsNone(items2)
        self.assertEqual(txt2, f"at:{SHA_2}")
        self.assertEqual(reads, [("evidence/MO-1/check-proof.md", SHA_1), ("evidence/MO-1/check-proof.md", SHA_2)])

        # resolve_proof_change
        s_m, t_m, detail, unk = core_policy.resolve_proof_change(
            core_policy.PROOF_FOUND, "body", ["src/a.py"], "evidence/MO-1/check-proof.md", files_error="timeout",
        )
        self.assertEqual((s_m, t_m, unk), (core_policy.PROOF_MISSING, None, True))
        self.assertIn("earlier run's proof", detail)
        self.assertEqual(
            core_policy.resolve_proof_change(core_policy.PROOF_FOUND, "body", ["evidence/MO-1/check-proof.md"], "evidence/MO-1/check-proof.md"),
            (core_policy.PROOF_FOUND, "body", "", False),
        )

        # reader_report_state, revert_scope_override, finalize_check_result
        self.assertEqual(core_policy.reader_report_state("found"), ("exists", ""))
        self.assertEqual(core_policy.reader_report_state("missing"), ("absent", ""))
        self.assertEqual(core_policy.reader_report_state("unreadable"), ("unknown", ""))
        self.assertIsNone(core_policy.revert_scope_override(None))
        override = core_policy.revert_scope_override((123, {}, False))
        assert override is not None
        self.assertIn("PR #123", override["detail"])

        out_items = [
            {"item": "scope", "status": core_policy.PASS, "required": True, "detail": "ok"},
            {"item": "proof file", "status": core_policy.FAIL, "required": True, "detail": "missing"},
            {"item": "checks", "status": core_policy.SKIPPED, "required": False, "detail": "skipped"},
            {"item": "cost note", "status": core_policy.SKIPPED, "required": False, "detail": "skipped"},
        ]
        final = core_policy.finalize_check_result("o/r", 8, 9, SHA_1, ["src/a.py"], out_items, proof_unknown=True)
        self.assertNotIn("unknown", final["items"][0])
        self.assertTrue(final["items"][1]["unknown"])
        self.assertTrue(final["items"][2]["unknown"])
        self.assertNotIn("unknown", final["items"][3])

        # render_close_check_output & render_close_check_error
        pass_lines, pass_code = core_policy.render_close_check_output(
            "o/r", 8,
            {"merge": SHA_1, "issue": 9, "items": [{"item": "scope", "status": core_policy.PASS, "required": True, "detail": "ok"}]},
        )
        self.assertEqual(pass_code, 0)
        self.assertEqual(pass_lines, [f"close check: o/r#8 (merge {SHA_1[:12]})", "scope: pass - ok", "RESULT: PASS o/r#9"])

        fail_lines, fail_code = core_policy.render_close_check_output(
            "o/r", 8,
            {"merge": SHA_1, "issue": None, "items": [{"item": "scope", "status": core_policy.FAIL, "required": True, "detail": "bad"}]},
        )
        self.assertEqual(fail_code, 1)
        self.assertEqual(fail_lines[-1], "RESULT: FAIL")

        err_lines, err_code = core_policy.render_close_check_error(RuntimeError("api down"))
        self.assertEqual((err_lines, err_code), (["close check: could not read the pull request: api down", "RESULT: FAIL"], 1))


if __name__ == "__main__":
    unittest.main()
