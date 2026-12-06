"""Proof tests for Stage 2 P2.5b: prompt_paths Slice 1b consolidation into Tier-0 core_gh."""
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

SLICE_1B_FUNCS = (
    "tree_entries",
    "tree_paths",
    "parse_listing",
    "read_listing",
    "walked_changes",
    "changed_paths",
    "tree_diff",
)


class PromptPathsSlice1bDelegationProof(unittest.TestCase):
    def test_all_slice_1b_symbols_live_in_core_gh_and_prompt_paths_delegates(self) -> None:
        self.assertEqual(core_gh.TREE_REQUESTS, 5000)
        self.assertEqual(prompt_paths.TREE_REQUESTS, core_gh.TREE_REQUESTS)
        for name in SLICE_1B_FUNCS:
            with self.subTest(symbol=name):
                self.assertTrue(callable(getattr(core_gh, name, None)), f"core_gh missing {name}")
                self.assertTrue(callable(getattr(prompt_paths, name, None)), f"prompt_paths missing {name}")

        simple_tree = {"tree": [{"type": "blob", "path": "a.py", "mode": "100644", "sha": "1"}]}
        with patch.object(core_gh, "tree_entries", wraps=core_gh.tree_entries) as spy:
            self.assertEqual(prompt_paths.tree_entries(simple_tree, "p/"), {"p/a.py": ("blob", "100644", "1")})
            spy.assert_called_once_with(simple_tree, "p/")

        with patch.object(core_gh, "parse_listing", wraps=core_gh.parse_listing) as spy:
            self.assertEqual(prompt_paths.parse_listing(simple_tree), ({"a.py": ("blob", "100644", "1")}, {}))
            spy.assert_called_once_with(simple_tree)

        with patch.object(core_gh, "changed_paths", wraps=core_gh.changed_paths) as spy:
            self.assertEqual(prompt_paths.changed_paths({"a.py": 1}, {"a.py": 2}), ["a.py"])
            spy.assert_called_once_with({"a.py": 1}, {"a.py": 2})

        def fake_fetch(endpoint: str) -> dict[str, object]:
            if "/compare/" in endpoint:
                return {"merge_base_commit": {"sha": "base"}}
            if endpoint.endswith("base?recursive=1"):
                return {"tree": [{"type": "blob", "path": "a.py", "mode": "100644", "sha": "1"}]}
            return {"tree": [{"type": "blob", "path": "a.py", "mode": "100644", "sha": "2"}]}

        with patch.object(core_gh, "tree_paths", wraps=core_gh.tree_paths) as spy:
            self.assertEqual(prompt_paths.tree_paths(fake_fetch, "o/r", "base"), {"a.py": ("blob", "100644", "1")})
            spy.assert_called_once_with(fake_fetch, "o/r", "base", None)

        with patch.object(core_gh, "read_listing", wraps=core_gh.read_listing) as spy:
            self.assertEqual(
                prompt_paths.read_listing(fake_fetch, "o/r", "base", [5], True),
                ({"a.py": ("blob", "100644", "1")}, {}),
            )
            spy.assert_called_once_with(fake_fetch, "o/r", "base", [4], True)

        with patch.object(core_gh, "walked_changes", wraps=core_gh.walked_changes) as spy:
            before = ({"a.py": ("blob", "100644", "1")}, {})
            after = ({"a.py": ("blob", "100644", "2")}, {})
            self.assertEqual(prompt_paths.walked_changes(fake_fetch, "o/r", before, "base", after, "head", [5]), ["a.py"])
            spy.assert_called_once_with(fake_fetch, "o/r", before, "base", after, "head", [5])

        with patch.object(core_gh, "tree_diff", wraps=core_gh.tree_diff) as spy:
            self.assertEqual(prompt_paths.tree_diff(fake_fetch, "o/r", "main", "head"), ["a.py"])
            spy.assert_called_once_with(fake_fetch, "o/r", "main", "head", None)

    def test_prompt_paths_shrunk_to_thin_shim_with_no_full_implementations(self) -> None:
        source = PROMPT_PATHS_FILE.read_text(encoding="utf-8")
        self.assertLessEqual(len(source.splitlines()), 55)
        tree = ast.parse(source, filename=str(PROMPT_PATHS_FILE))
        defs = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
        self.assertEqual({node.name for node in defs}, set(SLICE_1B_FUNCS))
        for node in defs:
            with self.subTest(func=node.name):
                self.assertEqual(len(node.body), 1, f"{node.name} has non-shim body")
                stmt = node.body[0]
                self.assertIsInstance(stmt, ast.Return)
                assert isinstance(stmt, ast.Return)
                self.assertIsInstance(stmt.value, ast.Call)
                assert isinstance(stmt.value, ast.Call)
                self.assertIsInstance(stmt.value.func, ast.Attribute)
                assert isinstance(stmt.value.func, ast.Attribute)
                self.assertIsInstance(stmt.value.func.value, ast.Name)
                assert isinstance(stmt.value.func.value, ast.Name)
                self.assertEqual(stmt.value.func.value.id, "core_gh")
                self.assertEqual(stmt.value.func.attr, node.name)

    def test_design_matrix_tier_zero_clean_and_no_reverse_edge(self) -> None:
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


class PromptPathsSlice1bBehaviorProof(unittest.TestCase):
    def test_tree_entries_and_parse_listing_edge_cases(self) -> None:
        payload = [
            {
                "tree": [
                    {"type": "blob", "path": "a.py", "mode": "100644", "sha": "1"},
                    {"type": "commit", "path": "skills/sub", "mode": "160000", "sha": "s1"},
                    {"type": "tree", "path": "dir", "sha": "d1"},
                ]
            }
        ]
        self.assertEqual(
            core_gh.tree_entries(payload, prefix="pre/"),
            {
                "pre/a.py": ("blob", "100644", "1"),
                "pre/skills/sub": ("commit", "160000", "s1"),
            },
        )
        self.assertEqual(
            core_gh.parse_listing(payload),
            (
                {
                    "a.py": ("blob", "100644", "1"),
                    "skills/sub": ("commit", "160000", "s1"),
                },
                {"dir": "d1"},
            ),
        )
        # tree_entries ignores non-dict entries; parse_listing rejects them.
        mixed = {"tree": ["noise", {"type": "blob", "path": "x.py", "mode": "100644", "sha": "9"}]}
        self.assertEqual(core_gh.tree_entries(mixed), {"x.py": ("blob", "100644", "9")})
        self.assertIsNone(core_gh.parse_listing(mixed))

        for bad in (
            None,
            [],
            {"truncated": True, "tree": []},
            {"tree": "not-a-list"},
            {"tree": [{"type": "blob", "path": "", "sha": "1"}]},
            {"tree": [{"type": "blob", "sha": "1"}]},
        ):
            with self.subTest(bad=bad):
                self.assertIsNone(core_gh.tree_entries(bad))
                self.assertIsNone(core_gh.parse_listing(bad))

        self.assertIsNone(core_gh.parse_listing({"tree": [{"type": "tree", "path": "d", "sha": ""}]}))
        self.assertIsNone(core_gh.parse_listing({"tree": [{"type": "tree", "path": "d"}]}))

    def test_read_listing_and_tree_paths_budget_and_truncation_fallback(self) -> None:
        calls: list[str] = []

        def fetch(endpoint: str) -> dict[str, object]:
            calls.append(endpoint)
            if endpoint.endswith("/git/trees/h?recursive=1"):
                return {"truncated": True, "tree": []}
            if endpoint.endswith("/git/trees/h"):
                return {
                    "tree": [
                        {"type": "blob", "path": "root.md", "mode": "100644", "sha": "r1"},
                        {"type": "tree", "path": "skills", "sha": "dir1"},
                    ]
                }
            if endpoint.endswith("/git/trees/dir1"):
                return {"tree": [{"type": "blob", "path": "SKILL.md", "mode": "100644", "sha": "k1"}]}
            raise AssertionError(endpoint)

        self.assertIsNone(core_gh.read_listing(fetch, "o/r", "h", [0], recursive=True))
        self.assertEqual(calls, [])

        budget = [10]
        self.assertEqual(
            core_gh.tree_paths(fetch, "o/r", "h", requests=budget),
            {
                "root.md": ("blob", "100644", "r1"),
                "skills/SKILL.md": ("blob", "100644", "k1"),
            },
        )
        self.assertEqual(budget, [7])

        # Exhausting budget mid-walk returns None.
        self.assertIsNone(core_gh.tree_paths(fetch, "o/r", "h", requests=[2]))
        # Non-truncated malformed root returns None without walking.
        self.assertIsNone(core_gh.tree_paths(lambda _ep: {"tree": "bad"}, "o/r", "h", requests=[5]))
        # Truncated subdir returns None.
        self.assertIsNone(
            core_gh.tree_paths(
                lambda ep: {"truncated": True, "tree": []},
                "o/r",
                "h",
                requests=[5],
            )
        )

    def test_changed_paths_walked_changes_and_tree_diff(self) -> None:
        self.assertIsNone(core_gh.changed_paths(None, {}))
        self.assertIsNone(core_gh.changed_paths({}, None))
        self.assertEqual(
            core_gh.changed_paths(
                {"same.py": ("blob", "100644", "1"), "del.py": ("blob", "100644", "2"), "mode.py": ("blob", "100644", "3")},
                {"same.py": ("blob", "100644", "1"), "add.py": ("blob", "100644", "4"), "mode.py": ("blob", "100755", "3")},
            ),
            ["add.py", "del.py", "mode.py"],
        )

        reads: list[str] = []

        def truncated_fetch(endpoint: str) -> object:
            reads.append(endpoint)
            if "/compare/" in endpoint:
                return [{"merge_base_commit": {"sha": "base"}}]
            if endpoint.endswith("?recursive=1"):
                return {"truncated": True, "tree": []}
            if endpoint.endswith("/git/trees/base"):
                return {
                    "tree": [
                        {"type": "blob", "path": "removed.txt", "mode": "100644", "sha": "r0"},
                        {"type": "tree", "path": "unchanged", "sha": "same-sha"},
                        {"type": "tree", "path": "changed", "sha": "old-dir"},
                    ]
                }
            if endpoint.endswith("/git/trees/head"):
                return {
                    "tree": [
                        {"type": "tree", "path": "unchanged", "sha": "same-sha"},
                        {"type": "tree", "path": "changed", "sha": "new-dir"},
                        {"type": "tree", "path": "added_dir", "sha": "brand-new"},
                    ]
                }
            if endpoint.endswith("/git/trees/old-dir"):
                return {"tree": [{"type": "blob", "path": "f.py", "mode": "100644", "sha": "1"}]}
            if endpoint.endswith("/git/trees/new-dir"):
                return {"tree": [{"type": "blob", "path": "f.py", "mode": "100644", "sha": "2"}]}
            if endpoint.endswith("/git/trees/brand-new"):
                return {"tree": [{"type": "blob", "path": "SKILL.md", "mode": "100644", "sha": "3"}]}
            raise AssertionError(endpoint)

        diff = core_gh.tree_diff(truncated_fetch, "o/r", "main", "head")
        self.assertEqual(diff, ["added_dir/SKILL.md", "changed/f.py", "removed.txt"])
        self.assertTrue(all("same-sha" not in ep for ep in reads))

        # Missing merge base returns None.
        self.assertIsNone(core_gh.tree_diff(lambda _ep: {}, "o/r", "main", "head"))
        # Exhausted request budget returns None.
        self.assertIsNone(core_gh.tree_diff(truncated_fetch, "o/r", "main", "head", requests=[3]))

    def test_scan_diff_honors_both_prompt_paths_and_core_gh_tree_diff_patches(self) -> None:
        def unused_fetch(endpoint: str) -> object:
            raise AssertionError(f"unexpected fetch: {endpoint}")

        with patch.object(prompt_paths, "tree_diff", return_value=["prompts/a.md"]) as pp_mock:
            self.assertEqual(prompt_paths.scan_diff(unused_fetch, "o/r", "main", "head"), core_gh.HOLD)
        pp_mock.assert_called_once_with(unused_fetch, "o/r", "main", "head")

        with patch.object(core_gh, "tree_diff", return_value=["README.md"]) as cg_mock:
            self.assertEqual(core_gh.scan_diff(unused_fetch, "o/r", "main", "head"), core_gh.CLEAR)
        self.assertEqual(cg_mock.call_count, 1)


class PromptPathsSlice1bImportModeProof(unittest.TestCase):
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

    def test_core_gh_scan_diff_works_standalone_without_importing_prompt_paths(self) -> None:
        code = (
            "import sys; from coordinator.bin import core_gh; "
            "assert 'prompt_paths' not in sys.modules and 'coordinator.bin.prompt_paths' not in sys.modules; "
            "assert core_gh._tree_diff is core_gh.tree_diff; "
            "f = lambda ep: {'merge_base_commit': {'sha': 'b'}} if '/compare/' in ep "
            "else ({'tree': []} if 'b?recursive=1' in ep else {'tree': [{'type': 'blob', 'path': 'prompts/x.md', 'sha': '1'}]}); "
            "assert core_gh.scan_diff(f, 'o/r', 'main', 'h') == core_gh.HOLD"
        )
        self._run_python(code, ROOT)

    def test_script_mode_and_source_file_loader_parity(self) -> None:
        script_code = (
            "import core_gh, prompt_paths; "
            "assert prompt_paths.TREE_REQUESTS == core_gh.TREE_REQUESTS == 5000; "
            "assert prompt_paths.changed_paths({'a': 1}, {'a': 2}) == ['a']"
        )
        self._run_python(script_code, ROOT / "coordinator" / "bin")

        path = repr(str(PROMPT_PATHS_FILE))
        loader_code = (
            "import sys; from importlib.machinery import SourceFileLoader; "
            "sys.path = [p for p in sys.path if not p.endswith('coordinator/bin')]; "
            f"pp = SourceFileLoader('prompt_paths_loaded', {path}).load_module(); "
            "import core_gh; "
            "assert pp.TREE_REQUESTS == core_gh.TREE_REQUESTS == 5000; "
            "assert pp.changed_paths({'x': 1}, {'y': 2}) == ['x', 'y']"
        )
        self._run_python(loader_code, None)


if __name__ == "__main__":
    unittest.main()
