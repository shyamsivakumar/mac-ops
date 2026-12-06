"""Proof tests for Stage 2 P2.5a: prompt_paths Slice 1a consolidation into Tier-0 core_gh."""
from __future__ import annotations

import ast
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from coordinator.bin import core_gh, prompt_paths
from scripts import design_matrix

ROOT = Path(__file__).resolve().parents[1]
PROMPT_PATHS_FILE = ROOT / "coordinator" / "bin" / "prompt_paths.py"

SLICE_1A_CONSTANTS = (
    "PROMPT_FILE_NAMES",
    "PROMPT_DIRS",
    "HOLD",
    "CLEAR",
    "UNKNOWN",
    "LOOP_HOLD",
    "DEFAULT_BASE",
)
SLICE_1A_FUNCS = (
    "is_prompt_path",
    "is_loop_path",
    "scan_diff",
    "entry_paths",
    "entries_paths",
    "page_entries",
    "prompt_change",
    "list_is_complete",
    "prompt_scan",
    "one_object",
)
SLICE_1A_ALL = SLICE_1A_CONSTANTS + SLICE_1A_FUNCS
SLICE_1B_FUNCS = {
    "tree_entries",
    "tree_paths",
    "parse_listing",
    "read_listing",
    "walked_changes",
    "changed_paths",
    "tree_diff",
}
PINNED_PROMPT_FILE_NAMES = (
    "agent-rules.md",
    "answer_format.py",
    "gate_bar.py",
    "gate_policy.py",
    "lane_briefs.py",
    "playbook.md",
    "code-reviewer.md",
    "skill.md",
)


class PromptPathsSlice1aDelegationProof(unittest.TestCase):
    def test_all_17_slice_1a_symbols_delegate_directly_to_core_gh(self) -> None:
        self.assertEqual(len(SLICE_1A_ALL), 17)
        for name in SLICE_1A_ALL:
            with self.subTest(symbol=name):
                self.assertTrue(hasattr(core_gh, name), f"core_gh missing {name}")
                self.assertIs(getattr(prompt_paths, name), getattr(core_gh, name))
        self.assertEqual(prompt_paths.PROMPT_FILE_NAMES, PINNED_PROMPT_FILE_NAMES)
        self.assertEqual(core_gh.PROMPT_FILE_NAMES, PINNED_PROMPT_FILE_NAMES)
        self.assertEqual(core_gh.PROMPT_DIRS, ("skills", "prompts"))
        self.assertEqual(
            (core_gh.HOLD, core_gh.CLEAR, core_gh.UNKNOWN, core_gh.LOOP_HOLD, core_gh.DEFAULT_BASE),
            ("hold", "clear", "unknown", "loop_hold", "main"),
        )

    def test_no_local_defs_remain_in_prompt_paths_for_slice_1a(self) -> None:
        tree = ast.parse(PROMPT_PATHS_FILE.read_text(encoding="utf-8"), filename=str(PROMPT_PATHS_FILE))
        top_defs = {
            node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.assertEqual(top_defs & set(SLICE_1A_FUNCS), set())
        self.assertEqual(top_defs, SLICE_1B_FUNCS)

    def test_design_matrix_records_prompt_paths_to_core_gh_without_violation(self) -> None:
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_gh.py")), 0)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/prompt_paths.py")), 0)
        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/bin/prompt_paths.py"), Path("coordinator/bin/core_gh.py")),
            rows,
        )
        self.assertNotIn(
            ("import", Path("coordinator/bin/core_gh.py"), Path("coordinator/bin/prompt_paths.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertEqual([item for item in findings if "core_gh.py" in item or "prompt_paths.py" in item], [])


class PromptPathsSlice1aBehaviorProof(unittest.TestCase):
    def test_is_prompt_path_and_is_loop_path(self) -> None:
        for path in (
            "AGENT-RULES.md",
            "coordinator/config/AGENT-RULES.md",
            "coordinator/bin/answer_format.py",
            "coordinator/bin/gate_bar.py",
            "coordinator/bin/gate_policy.py",
            "coordinator/bin/lane_briefs.py",
            "coordinator/overnight/playbook.md",
            "coordinator/config/agents/code-reviewer.md",
            "skills/x/SKILL.md",
            "runtime/codex/skills/x/notes.txt",
            "prompts/reviewer.md",
            "/PROMPTS/foo.txt",
        ):
            with self.subTest(prompt_path=path):
                self.assertTrue(core_gh.is_prompt_path(path))

        for path in ("tools/ticket", "coordinator/bin/core_gh.py", "skills", "prompts", "", None):
            with self.subTest(non_prompt_path=path):
                self.assertFalse(core_gh.is_prompt_path(path))

        for path in (
            "coordinator/bin/core_gh.py",
            "COORDINATOR/overnight/lane_driver.py",
            "bin/heavy",
            "scripts/heavy_runner.py",
            "install_coordinator.py",
            "tools/INSTALL_COORDINATOR.PY",
        ):
            with self.subTest(loop_path=path):
                self.assertTrue(core_gh.is_loop_path(path))

        for path in ("scripts/part_map_check.py", "tests/test_core_gh_proof.py", "docs/heavy-notes.md", "", None):
            with self.subTest(non_loop_path=path):
                if path == "docs/heavy-notes.md":
                    self.assertTrue(core_gh.is_loop_path(path))
                else:
                    self.assertFalse(core_gh.is_loop_path(path))

    def test_entry_paths_entries_paths_page_entries(self) -> None:
        rename = {"filename": "archive/reviewer.md", "previous_filename": "prompts/reviewer.md"}
        self.assertEqual(core_gh.entry_paths(rename), ["archive/reviewer.md", "prompts/reviewer.md"])
        self.assertEqual(core_gh.entry_paths({"filename": "a.py", "previous_filename": ""}), ["a.py"])
        self.assertEqual(core_gh.entry_paths(None), [])
        self.assertEqual(core_gh.entry_paths("bad"), [])

        self.assertEqual(
            core_gh.entries_paths([rename, {"filename": "b.py"}, "ignored"]),
            ["archive/reviewer.md", "prompts/reviewer.md", "b.py"],
        )
        self.assertEqual(core_gh.entries_paths(None), [])

        pages = [[{"filename": "a.py"}, "skip"], [{"filename": "prompts/x.md"}]]
        self.assertEqual(core_gh.page_entries(pages), [{"filename": "a.py"}, {"filename": "prompts/x.md"}])
        self.assertIsNone(core_gh.page_entries([{"filename": "a.py"}]))
        self.assertIsNone(core_gh.page_entries(None))
        self.assertIsNone(core_gh.page_entries("bad"))

    def test_prompt_change_list_is_complete_prompt_scan_one_object(self) -> None:
        self.assertTrue(core_gh.prompt_change(["README.md", "prompts/a.md"]))
        self.assertFalse(core_gh.prompt_change(["README.md", "scripts/check.py"]))
        with self.assertRaises(ValueError):
            core_gh.prompt_change(None)

        self.assertTrue(core_gh.list_is_complete([{"filename": "a.py"}], 1))
        self.assertFalse(core_gh.list_is_complete([{"filename": "a.py"}], 2))
        self.assertFalse(core_gh.list_is_complete([{"filename": "a.py"}], None))
        self.assertFalse(core_gh.list_is_complete([{"filename": "a.py"}], "1"))
        self.assertFalse(core_gh.list_is_complete([{}], 1))
        self.assertFalse(core_gh.list_is_complete([{"filename": ""}], 1))
        self.assertFalse(core_gh.list_is_complete([{"filename": 123}], 1))

        self.assertEqual(core_gh.prompt_scan(None), core_gh.UNKNOWN)
        self.assertEqual(core_gh.prompt_scan([]), core_gh.CLEAR)
        self.assertEqual(core_gh.prompt_scan(["README.md"]), core_gh.CLEAR)
        self.assertEqual(core_gh.prompt_scan(["coordinator/config/AGENT-RULES.md"]), core_gh.HOLD)
        self.assertEqual(
            core_gh.prompt_scan(["skills/x/SKILL.md", "coordinator/overnight/lane_driver.py"]),
            core_gh.LOOP_HOLD,
        )
        self.assertEqual(core_gh.prompt_scan(["coordinator/bin/core_gh.py"]), core_gh.LOOP_HOLD)

        self.assertEqual(core_gh.one_object({"a": 1}), {"a": 1})
        self.assertEqual(core_gh.one_object(["skip", {"a": 2}, {"b": 3}]), {"a": 2})
        self.assertIsNone(core_gh.one_object([]))
        self.assertIsNone(core_gh.one_object(["only-str"]))
        self.assertIsNone(core_gh.one_object(None))

    def test_scan_diff_retries_classifies_and_honors_tree_diff(self) -> None:
        def fake_fetch(endpoint: str) -> dict[str, object]:
            if "/compare/" in endpoint:
                return {"merge_base_commit": {"sha": "base"}}
            if endpoint.endswith("/git/trees/base?recursive=1"):
                return {"tree": [{"type": "blob", "path": "a.py", "sha": "1"}]}
            return {
                "tree": [
                    {"type": "blob", "path": "a.py", "sha": "1"},
                    {"type": "blob", "path": "prompts/reviewer.md", "sha": "2"},
                ]
            }

        self.assertEqual(prompt_paths.scan_diff(fake_fetch, "o/r", "main", "head"), core_gh.HOLD)
        self.assertEqual(core_gh.scan_diff(fake_fetch, "o/r", "main", "head"), core_gh.HOLD)

        calls: list[int] = []

        def flaky_diff(fetch: object, repo: str, base: str, head: str) -> list[str] | None:
            calls.append(len(calls) + 1)
            if len(calls) == 1:
                raise RuntimeError("transient")
            if len(calls) == 2:
                raise subprocess.TimeoutExpired(["gh"], 10)
            return ["README.md"]

        self.assertEqual(core_gh.scan_diff(fake_fetch, "o/r", "main", "head", attempts=3, diff_fn=flaky_diff), core_gh.CLEAR)
        self.assertEqual(calls, [1, 2, 3])

        self.assertEqual(
            core_gh.scan_diff(fake_fetch, "o/r", "main", "head", attempts=2, diff_fn=lambda *a: None),
            core_gh.UNKNOWN,
        )
        self.assertEqual(
            core_gh.scan_diff(
                fake_fetch, "o/r", "main", "head", attempts=0, diff_fn=lambda *a: ["coordinator/bin/core_gh.py"]
            ),
            core_gh.LOOP_HOLD,
        )
        with patch.object(prompt_paths, "tree_diff", return_value=["README.md"]) as patched_diff:
            self.assertEqual(prompt_paths.scan_diff(fake_fetch, "o/r", "main", "head"), core_gh.CLEAR)
        patched_diff.assert_called_once_with(fake_fetch, "o/r", "main", "head")

        with patch.object(core_gh, "_tree_diff", None):
            self.assertEqual(core_gh.scan_diff(fake_fetch, "o/r", "main", "head"), core_gh.UNKNOWN)


class PromptPathsImportModeProof(unittest.TestCase):
    def _run_python(self, code: str, pythonpath: Path | None) -> None:
        env = dict(os.environ)
        if pythonpath is None:
            env.pop("PYTHONPATH", None)
        else:
            env["PYTHONPATH"] = str(pythonpath)
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_script_mode_import_parity(self) -> None:
        names = repr(SLICE_1A_ALL)
        code = (
            "import core_gh, prompt_paths; "
            f"assert all(getattr(prompt_paths, n) is getattr(core_gh, n) for n in {names}); "
            "f = lambda ep: {'merge_base_commit': {'sha': 'b'}} if '/compare/' in ep "
            "else ({'tree': []} if 'b?recursive=1' in ep else {'tree': [{'type': 'blob', 'path': 'prompts/x.md', 'sha': '1'}]}); "
            "assert prompt_paths.scan_diff(f, 'o/r', 'main', 'h') == core_gh.HOLD"
        )
        self._run_python(code, ROOT / "coordinator" / "bin")

    def test_package_mode_import_parity(self) -> None:
        names = repr(SLICE_1A_ALL)
        code = (
            "from coordinator.bin import core_gh, prompt_paths; "
            f"assert all(getattr(prompt_paths, n) is getattr(core_gh, n) for n in {names}); "
            "assert prompt_paths.prompt_scan(['skills/a/SKILL.md']) == core_gh.HOLD"
        )
        self._run_python(code, ROOT)

    def test_source_file_loader_import_parity_without_bin_on_sys_path(self) -> None:
        names = repr(SLICE_1A_ALL)
        path = repr(str(PROMPT_PATHS_FILE))
        code = (
            "import sys; from importlib.machinery import SourceFileLoader; "
            "sys.path = [p for p in sys.path if not p.endswith('coordinator/bin')]; "
            f"pp = SourceFileLoader('prompt_paths_loaded', {path}).load_module(); "
            "import core_gh; "
            f"assert all(getattr(pp, n) is getattr(core_gh, n) for n in {names}); "
            "f = lambda ep: {'merge_base_commit': {'sha': 'b'}} if '/compare/' in ep "
            "else ({'tree': []} if 'b?recursive=1' in ep else {'tree': [{'type': 'blob', 'path': 'README.md', 'sha': '1'}]}); "
            "assert pp.scan_diff(f, 'o/r', 'main', 'h') == core_gh.CLEAR"
        )
        self._run_python(code, None)


if __name__ == "__main__":
    unittest.main()
