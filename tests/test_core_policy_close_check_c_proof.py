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
    "PATH_TOKEN",
    "URL_SPAN",
    "SENTENCE",
    "CODE_FENCE",
    "DOTFILE_TOKEN",
    "EXT_EXCLUSION",
    "BACKTICK_TOKEN",
    "BARE_EXCLUSION_FILE",
    "STANDALONE_EXCLUSION",
    "EXCLUSION_NOOPS",
    "_REMOVE_BEFORE",
    "_REMOVE_AFTER",
    "_PATH_PART",
)
MIGRATED_FUNCTIONS = (
    "token_text",
    "markdown_section",
    "_inline_code_spans",
    "_in_spans",
    "_split_sentences",
    "strip_token",
    "_provides_tokens",
    "exclusion_tokens",
)
BACKEND_RE = re.compile(r"(?i)\b(?:amp|t3|claude|codex|orb|pi)\b")


class CorePolicyCloseCheckCDelegationAndPurityProof(unittest.TestCase):
    def test_close_check_reexports_slice3c1_and_has_no_local_defs(self) -> None:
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

    def test_close_check_monkeypatch_seams_remain_intact(self) -> None:
        body = "## Scope\nIn: `src/app.py`\n## Standing instruction\nList under 'Open questions and assumptions'.\n"
        proof = "| Check | Command | Result |\n| --- | --- | --- |\n| unit | `ok` | passed |"
        with patch.object(close_check, "markdown_section", return_value=None) as mock_sec:
            items = close_check.checklist(
                body,
                "Refs #1",
                ["src/app.py"],
                "found",
                proof,
                "evidence/MO-1/check-proof.md",
                "absent",
            )
        self.assertEqual(items[0]["status"], close_check.PASS)
        mock_sec.assert_called_once_with(body, close_check.STANDING_INSTRUCTION)

        with patch.object(close_check, "exclusion_tokens", return_value={"src/app.py"}) as mock_excl:
            item = close_check.item_scope("In: `src/app.py`\n", ["src/app.py"])
        self.assertEqual(item["status"], close_check.FAIL)
        self.assertGreaterEqual(mock_excl.call_count, 1)

        scope = {"item": "scope", "status": close_check.PASS, "required": True, "detail": "ok"}
        with patch.object(close_check, "_provides_tokens", return_value=set()) as mock_prov:
            close_check._check_provided_files(scope, "## Provides\n- `src/app.py`", close_check.MAC_OPS_REPO, "a" * 40)
        mock_prov.assert_called_once()
        self.assertEqual(scope["status"], close_check.PASS)

    def test_script_mode_and_source_file_loader_imports(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONPATH"] = BIN_DIR
        probe = (
            "import core_policy, close_check; "
            f"names = {MIGRATED_FUNCTIONS!r}; "
            "assert all(getattr(close_check, n) is getattr(core_policy, n) for n in names); "
            "sec = close_check.markdown_section('## Provides\\n- `src/a.py`', 'Provides'); "
            "print(sec[0], sorted(close_check._provides_tokens('## Provides\\n- `src/a.py`')))"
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
        self.assertEqual(result.stdout.strip(), "0 ['src/a.py']")

        loader = importlib.machinery.SourceFileLoader(
            "close_check_slice3c1_direct", str(ROOT / "coordinator/bin/close_check.py")
        )
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        self.assertEqual(mod.strip_token("(src/a.py)."), "src/a.py")
        self.assertEqual(mod.exclusion_tokens("- `src/x.py` and `src/y.py`"), {"src/x.py", "src/y.py"})

    def test_core_policy_purity_no_forbidden_imports_writers_or_backend_strings(self) -> None:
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


class CorePolicyMarkdownSentenceAndTokenBehaviorProof(unittest.TestCase):
    def test_token_text_and_strip_token(self) -> None:
        self.assertEqual(core_policy.token_text(None), "")
        self.assertEqual(core_policy.token_text(""), "")
        cleaned = core_policy.token_text("See https://example.org/a/b.py?file=Foo.swift and src/app.py")
        self.assertNotIn("Foo.swift", cleaned)
        self.assertIn("src/app.py", cleaned)

        self.assertEqual(core_policy.strip_token("([src/app.py]).,:;"), "src/app.py")
        self.assertEqual(core_policy.strip_token(".env.py."), ".env.py")
        self.assertEqual(core_policy.strip_token("src/"), "src/")

    def test_markdown_section_fences_comments_and_heading_levels(self) -> None:
        self.assertIsNone(core_policy.markdown_section(None, "Provides"))
        self.assertIsNone(core_policy.markdown_section(123, "Provides"))
        self.assertIsNone(core_policy.markdown_section("## Other\ntext", "Provides"))

        doc = "\n".join([
            "<!--",
            "## Provides",
            "- `hidden/comment.py`",
            "-->",
            "```markdown",
            "## Provides",
            "- `hidden/fence.py`",
            "```",
            "## provides: ##",
            "- `src/real.py`",
            "### Sub-heading",
            "- `src/nested.py`",
            "<!-- inline comment --> keep",
            "~~~md",
            "## Ignored inside tilde fence",
            "~~~",
            "## Next sibling",
            "- `src/outside.py`",
        ])
        sec = core_policy.markdown_section(doc, "Provides")
        self.assertIsNotNone(sec)
        assert sec is not None
        self.assertEqual(sec[0], 8)
        self.assertIn("src/real.py", sec[1])
        self.assertIn("src/nested.py", sec[1])
        self.assertIn("keep", sec[1])
        self.assertNotIn("hidden/comment.py", sec[1])
        self.assertNotIn("hidden/fence.py", sec[1])
        self.assertNotIn("src/outside.py", sec[1])

    def test_inline_code_spans_in_spans_and_split_sentences(self) -> None:
        line = "Update `a; b. c` and ``x ` y; z``; then `unclosed; tail. Done"
        spans = core_policy._inline_code_spans(line)
        self.assertEqual(len(spans), 2)
        self.assertEqual(line[spans[0][0]:spans[0][1]], "`a; b. c`")
        self.assertEqual(line[spans[1][0]:spans[1][1]], "``x ` y; z``")

        self.assertTrue(core_policy._in_spans(spans[0][0] + 1, spans[0][0] + 2, spans))
        self.assertFalse(core_policy._in_spans(0, spans[0][0], spans))
        self.assertFalse(core_policy._in_spans(spans[0][1], spans[0][1] + 1, spans))

        parts = core_policy._split_sentences(line)
        self.assertEqual(
            parts,
            [
                "Update `a; b. c` and ``x ` y; z``",
                " then `unclosed",
                " tail",
                "Done",
            ],
        )

    def test_provides_tokens_filtering_and_removal_clauses(self) -> None:
        self.assertEqual(core_policy._provides_tokens(None), set())
        self.assertEqual(core_policy._provides_tokens("## Scope\n- `src/a.py`"), set())

        body = "\n".join([
            "## Provides",
            "- Add `src/new.py`, `./bin/tool`, and `Makefile`.",
            "- Removes `src/old.py`, `src/older.py`, and `src/oldest.py`.",
            "- `src/legacy.py` is deleted and `src/gone.py` will be removed.",
            "- Skip `-R`, `https://example.org/a.py`, `src/*.py`, `../escape.py`, and `run check`.",
        ])
        self.assertEqual(
            core_policy._provides_tokens(body),
            {"src/new.py", "./bin/tool", "Makefile"},
        )

    def test_exclusion_tokens_backticks_standalone_prose_and_noops(self) -> None:
        self.assertEqual(core_policy.exclusion_tokens(None), set())
        self.assertEqual(core_policy.exclusion_tokens("none, nothing, TBD, e.g., i.e., and, or, /"), set())

        text = "\n".join([
            "- `src/quoted.py` and `none`",
            "- **bold/file.py**, (parenthesized.py), `https://example.org/skip.py`",
            "- Leave Makefile, .env.local, Dockerfile.worker, and docs/guide.md untouched.",
            "- Ignore link https://example.org/?file=Nope.swift in prose.",
        ])
        tokens = core_policy.exclusion_tokens(text)
        self.assertEqual(
            tokens,
            {
                "src/quoted.py",
                "none",
                "bold/file.py",
                "parenthesized.py",
                "Makefile",
                ".env.local",
                "Dockerfile.worker",
                "docs/guide.md",
            },
        )


if __name__ == "__main__":
    unittest.main()
