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
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN_DIR = str(ROOT / "coordinator/bin")
if BIN_DIR not in sys.path:
    sys.path.insert(0, BIN_DIR)

from coordinator.bin import close_check, core_policy  # noqa: E402
from scripts import design_matrix  # noqa: E402

MIGRATED_CONSTANTS = (
    "MAC_OPS_REPO",
    "MAC_OPS_MODULE_REGISTRIES",
    "_NOT_IN_PATH",
    "_FILE_END",
    "FILE_TOKEN",
    "DOCKERFILE_TOKEN",
)
MIGRATED_FUNCTIONS = (
    "token_matches_any",
    "evidence_dir",
    "in_evidence",
    "in_scope",
    "is_test_file",
    "named_sources",
    "token_matches",
    "names_a_scope",
    "_is_coordinator_bin_module",
)
BACKEND_RE = re.compile(r"(?i)\b(?:amp|t3|claude|codex|orb|pi)\b")
BASE_TS = 1795600000.0


def _write_jsonl(path: Path, rows: list[dict[str, object]]) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")


class CorePolicyCloseCheckADelegationAndPurityProof(unittest.TestCase):
    def test_close_check_reexports_slice3a_and_has_no_local_defs(self) -> None:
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

        body = "## Scope\nIn:\n- `coordinator/bin/core_policy.py`\nOut:\n- `scripts/design_matrix.py`\n"
        with patch.object(core_policy, "evaluate_scope", wraps=core_policy.evaluate_scope) as mock_eval:
            res = close_check.item_scope(
                body,
                ["coordinator/bin/core_policy.py", "evidence/MO-1/check-proof.md"],
                evidence="evidence/MO-1",
            )
        self.assertEqual(res["status"], close_check.PASS)
        mock_eval.assert_called_once_with(
            ["coordinator/bin/core_policy.py", "evidence/MO-1/check-proof.md"],
            {"coordinator/bin/core_policy.py"},
            {"scripts/design_matrix.py"},
            "evidence/MO-1",
            "",
            strict=True,
            added=(),
            repo=close_check.MAC_OPS_REPO,
        )

        with patch.object(core_policy, "evaluate_scope", wraps=core_policy.evaluate_scope) as mock_err:
            err_res = close_check.item_scope(body, [], error="502")
        self.assertEqual(err_res["status"], close_check.FAIL)
        self.assertTrue(err_res.get("unknown"))
        mock_err.assert_called_once_with(
            [], (), (), "", "502", strict=True, added=(), repo=close_check.MAC_OPS_REPO
        )

    def test_script_mode_and_source_file_loader_imports(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONPATH"] = BIN_DIR
        probe = (
            "import core_policy, close_check; "
            "names = ('token_matches_any', 'evidence_dir', 'in_evidence', 'in_scope', "
            "'is_test_file', 'named_sources', 'token_matches', 'names_a_scope', '_is_coordinator_bin_module'); "
            "assert all(getattr(close_check, n) is getattr(core_policy, n) for n in names); "
            "res = close_check.item_scope('In: src/app.py', ['src/app.py']); "
            "print(res['status'], core_policy.token_matches('src/app.py', './src/app.py'))"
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
        self.assertEqual(result.stdout.strip(), "pass True")

        loader = importlib.machinery.SourceFileLoader(
            "close_check_loaded_direct", str(ROOT / "coordinator/bin/close_check.py")
        )
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        self.assertTrue(mod.token_matches("src/a.py", "./src/"))
        self.assertEqual(mod.item_scope("In: src/a.py", ["src/a.py"])["status"], "pass")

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


class CorePolicyReadSourcesPathLikeProof(unittest.TestCase):
    def test_read_sources_and_verify_fix_accept_path_and_str_identically(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jdir = root / "journal[1]"
            jdir.mkdir()
            _write_jsonl(
                jdir / "events-2026-12.jsonl",
                [
                    {"v": 1, "ts": BASE_TS - 24 * 3600, "event": "scope_fail"},
                    {"v": 1, "ts": BASE_TS - 12 * 3600, "event": "scope_fail"},
                ],
            )
            single = root / "extra.jsonl"
            _write_jsonl(single, [{"v": 1, "ts": BASE_TS - 6 * 3600, "event": "other"}])
            empty = root / "empty"
            empty.mkdir()
            missing = root / "missing.jsonl"

            res_str = core_policy.read_sources([str(jdir), str(single)])
            res_path = core_policy.read_sources([jdir, single])
            res_slash = core_policy.read_sources([str(jdir) + "/", str(single)])
            self.assertEqual(res_path, res_str)
            self.assertEqual(res_slash, res_str)
            self.assertEqual((len(res_path[0]), res_path[1], res_path[2]), (3, 0, []))

            self.assertEqual(core_policy.read_sources([empty]), core_policy.read_sources([str(empty)]))
            self.assertEqual(core_policy.read_sources([missing]), core_policy.read_sources([str(missing)]))

            vf_str = core_policy.verify_fix("scope_fail", [], BASE_TS, sources=[str(jdir)], now=BASE_TS + 24 * 3600)
            vf_path = core_policy.verify_fix("scope_fail", [], BASE_TS, sources=[jdir], now=BASE_TS + 24 * 3600)
            self.assertEqual(vf_path, vf_str)
            self.assertEqual(vf_path["verdict"], core_policy.FIXED)


class CorePolicyScopeMatcherBehaviorProof(unittest.TestCase):
    def test_token_matches_and_token_matches_any_edge_cases(self) -> None:
        # Exact paths, bare filenames, and qualified mismatch
        self.assertTrue(core_policy.token_matches("src/app.py", "src/app.py"))
        self.assertTrue(core_policy.token_matches("src/app.py", "app.py"))
        self.assertFalse(core_policy.token_matches("src/app.py", "other/app.py"))

        # Normalized ./ prefixes and trailing /
        self.assertTrue(core_policy.token_matches("src/app.py", "./src/app.py"))
        self.assertTrue(core_policy.token_matches("src/app.py", "././src/app.py"))
        self.assertFalse(core_policy.token_matches("src/app.py", "./app.py"))
        self.assertFalse(core_policy.token_matches("src/app.py", "./"))
        self.assertTrue(core_policy.token_matches("src/sub/app.py", "src/"))
        self.assertTrue(core_policy.token_matches("src/sub/app.py", "./src/"))
        self.assertTrue(core_policy.token_matches("src/sub/app.py", "src/sub"))
        self.assertFalse(core_policy.token_matches("src_extra/app.py", "src/"))
        self.assertFalse(core_policy.token_matches("src/app.py", "src", match_dir=False))
        self.assertTrue(core_policy.token_matches("src/app.py", "src", match_dir=True))
        self.assertFalse(core_policy.token_matches("src_extra/app.py", "src", match_dir=True))

        # Globs, wildcards, and literal bracket escaping
        self.assertTrue(core_policy.token_matches("coordinator/mods/herdr/x.js", "coordinator/mods/herdr/*"))
        self.assertTrue(core_policy.token_matches("src/app.py", "*.py"))
        self.assertTrue(core_policy.token_matches("src/a1.py", "src/a?.py"))
        self.assertTrue(core_policy.token_matches("src/a[1]x.py", "src/a[1]*.py"))
        self.assertFalse(core_policy.token_matches("src/a1x.py", "src/a[1]*.py"))

        # token_matches_any
        self.assertTrue(core_policy.token_matches_any("./src/a.py", {"src/a.py"}))
        self.assertTrue(core_policy.token_matches_any("a.py", {"src/a.py"}))
        self.assertTrue(core_policy.token_matches_any("src/a.py", {"a.py"}))
        self.assertFalse(core_policy.token_matches_any("legacy/a.py", {"src/a.py"}))

    def test_evidence_helpers_in_scope_and_names_a_scope(self) -> None:
        self.assertEqual(core_policy.evidence_dir(""), "")
        self.assertEqual(core_policy.evidence_dir(None), "")
        self.assertEqual(core_policy.evidence_dir(core_policy.DEFAULT_PROOF), "")
        self.assertEqual(core_policy.evidence_dir("evidence/MO-42/check-proof.md"), "evidence/MO-42")
        self.assertEqual(core_policy.evidence_dir("evidence/MO-42/sub/"), "evidence/MO-42")

        self.assertTrue(core_policy.in_evidence("evidence/MO-42/check-proof.md", "evidence/MO-42/"))
        self.assertFalse(core_policy.in_evidence("evidence/MO-99/check-proof.md", "evidence/MO-42"))
        self.assertFalse(core_policy.in_evidence("docs/MO-42/note.md", "docs/MO-42"))
        self.assertFalse(core_policy.in_evidence("evidence/MO-42/check-proof.md", ""))

        self.assertTrue(core_policy.is_test_file("test_alpha.py"))
        self.assertFalse(core_policy.is_test_file("alpha_test.py"))
        self.assertFalse(core_policy.is_test_file("test_alpha.json"))
        self.assertEqual(
            core_policy.named_sources(["src/a.py", "tests/test_a.py", "evidence/MO-1/check-proof.md"]),
            ["src/a.py"],
        )

        self.assertTrue(core_policy.in_scope("tests/test_a.py", set(), ["src/a.py"])[0])
        self.assertFalse(core_policy.in_scope("tests/fixtures/a.json", {"a.py"}, ["src/a.py"])[0])
        self.assertFalse(core_policy.in_scope("tests/test_b.py", {"a.py"}, ["src/a.py", "evidence/b.md"])[0])
        self.assertFalse(core_policy.in_scope("src/a.py", set())[0])

        self.assertFalse(core_policy.names_a_scope(set()))
        self.assertFalse(core_policy.names_a_scope({"plain", "words"}))
        self.assertTrue(core_policy.names_a_scope({"src/"}))
        self.assertTrue(core_policy.names_a_scope({"*.py"}))
        self.assertTrue(core_policy.names_a_scope({"app.py"}))
        self.assertTrue(core_policy.names_a_scope({"Dockerfile.web"}))

    def test_evaluate_scope_strict_non_strict_exclusions_and_registry_allowance(self) -> None:
        # Error short-circuit
        err = core_policy.evaluate_scope([], set(), error="timeout")
        self.assertEqual(err["status"], "fail")
        self.assertTrue(err["unknown"])

        # Empty / missing scope
        self.assertEqual(core_policy.evaluate_scope(["src/a.py"], set(), strict=True)["status"], "fail")
        self.assertEqual(core_policy.evaluate_scope(["src/a.py"], set(), strict=False)["status"], "pass")

        # Explicit exclusion wins even under non-strict
        blocked = core_policy.evaluate_scope(["src/a.py"], {"src/"}, excluded={"src"}, strict=False)
        self.assertEqual(blocked["status"], "fail")
        self.assertIn("src/a.py", blocked["detail"])

        # Out-of-scope handling
        self.assertEqual(core_policy.evaluate_scope(["src/a.py", "src/b.py"], {"src/a.py"}, strict=True)["status"], "fail")
        non_strict = core_policy.evaluate_scope(["src/a.py", "src/b.py"], {"src/a.py"}, strict=False)
        self.assertEqual(non_strict["status"], "pass")
        self.assertIn("src/b.py", non_strict["detail"])

        # New coordinator/bin/*.py module registry allowance
        registries = sorted(core_policy.MAC_OPS_MODULE_REGISTRIES)
        allowed = core_policy.evaluate_scope(
            ["coordinator/bin/new_mod.py", *registries],
            {"coordinator/bin/new_mod.py"},
            added={"coordinator/bin/new_mod.py"},
            repo=core_policy.MAC_OPS_REPO,
        )
        self.assertEqual(allowed["status"], "pass")

        # Non-mac-ops repo or non-.py / nested / dotfile does not allow registries
        for repo, mod_path in (
            ("shyamsivakumar/other", "coordinator/bin/new_mod.py"),
            (core_policy.MAC_OPS_REPO, "coordinator/bin/sub/new_mod.py"),
            (core_policy.MAC_OPS_REPO, "coordinator/bin/.hidden.py"),
            (core_policy.MAC_OPS_REPO, "coordinator/bin/helper.sh"),
        ):
            with self.subTest(repo=repo, mod_path=mod_path):
                denied = core_policy.evaluate_scope(
                    [mod_path, *registries],
                    {mod_path},
                    added={mod_path},
                    repo=repo,
                )
                self.assertEqual(denied["status"], "fail")


if __name__ == "__main__":
    unittest.main()
