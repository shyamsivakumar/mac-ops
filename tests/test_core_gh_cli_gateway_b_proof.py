"""Proof tests for Stage 2 W5-2: gh_gateway Slice 2 consolidated into Tier-0 core_gh_cli."""
from __future__ import annotations

import ast
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coordinator.bin import core_gh_cli, gh_gateway  # noqa: E402
from scripts import design_matrix  # noqa: E402
from tests.case_core_names_no_backend import BACKEND  # noqa: E402

CORE_PATH = ROOT / "coordinator/bin/core_gh_cli.py"
GW_PATH = ROOT / "coordinator/bin/gh_gateway.py"

SLICE2_FUNCTIONS = (
    "cacheable",
    "single_object",
    "conditional",
    "_token_id",
    "argv_host",
    "quota_key",
    "remaining_or_none",
    "guard_floor",
    "below_floor",
    "priority",
)
SLICE2_CONSTANTS = ("DEFAULT_FLOOR", "TOKEN_VARS", "ApiBudgetExhausted")


class CoreGhCliGatewayBDelegationAndPurityProof(unittest.TestCase):
    def test_reexports_and_gh_gateway_ast_delegation(self) -> None:
        for name in SLICE2_CONSTANTS:
            with self.subTest(symbol=name):
                self.assertIs(getattr(gh_gateway, name), getattr(core_gh_cli, name))

        gw_source = GW_PATH.read_text(encoding="utf-8")
        gw_tree = ast.parse(gw_source, filename=str(GW_PATH))
        top_classes = {n.name for n in gw_tree.body if isinstance(n, ast.ClassDef)}
        self.assertNotIn("ApiBudgetExhausted", top_classes)
        top_imports = {
            alias.name
            for n in gw_tree.body
            if isinstance(n, ast.ImportFrom) and n.module == "bisect"
            for alias in n.names
        }
        self.assertNotIn("bisect_left", top_imports)

        defs = {n.name: n for n in gw_tree.body if isinstance(n, ast.FunctionDef)}
        for name in SLICE2_FUNCTIONS:
            with self.subTest(delegator=name):
                self.assertIn(name, defs)
                self.assertIn(f"core_gh_cli.{name}", ast.unparse(defs[name]))
        self.assertIn("core_gh_cli.merge_scores", ast.unparse(defs["_merge_scores"]))

        for node in gw_tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == "TOKEN_VARS":
                        self.assertNotIsInstance(node.value, ast.Tuple)

    def test_tier0_purity_zero_backend_and_zero_design_matrix_writers(self) -> None:
        source = CORE_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(CORE_PATH))

        imported: set[str] = set()
        defined_funcs: set[str] = set()
        called_names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "Tier-0 module must not use relative imports")
                if node.module:
                    imported.add(node.module.split(".")[0])
            elif isinstance(node, ast.FunctionDef):
                defined_funcs.add(node.name)
            elif isinstance(node, ast.Call):
                called_names.add(ast.unparse(node.func))

        forbidden = {
            "subprocess", "urllib", "http", "socket", "os", "pathlib", "shutil", "tempfile", "fcntl",
            "gh_gateway", "core_gh", "core_store", "core_policy", "core_runner", "journal", "coordq",
        }
        self.assertFalse(imported & forbidden, f"forbidden imports: {sorted(imported & forbidden)}")
        coordinator_stems = {p.stem for p in (ROOT / "coordinator").rglob("*") if p.is_file()}
        self.assertFalse(imported & coordinator_stems, f"coordinator imports: {sorted(imported & coordinator_stems)}")
        for name in sorted(imported):
            if name == "__future__":
                continue
            spec = importlib.util.find_spec(name)
            self.assertIsNotNone(spec, f"cannot locate imported module {name}")
            if spec and spec.origin and spec.origin not in ("built-in", "frozen"):
                origin = str(Path(spec.origin).resolve())
                self.assertFalse(origin.startswith(str(ROOT.resolve())), f"repo-local import: {name}")
                self.assertNotIn("site-packages", origin, f"third-party import: {name}")

        self.assertIsNone(BACKEND.search(source), "core_gh_cli.py must contain zero backend names")

        writer_names = {method for methods in design_matrix.WRITES.values() for method in methods.split()}
        writer_bare_names = {method.rsplit(".", 1)[-1] for method in writer_names}
        state_files = {state for state in design_matrix.WRITES if "." in state}
        for token in sorted(writer_names | state_files):
            with self.subTest(writer_token=token):
                self.assertNotIn(token, source)
        self.assertFalse(defined_funcs & writer_bare_names, f"writer defs: {defined_funcs & writer_bare_names}")
        self.assertFalse(called_names & writer_names, f"writer calls: {called_names & writer_names}")

        rows = design_matrix.measure()
        self.assertIn(("import", Path("coordinator/bin/gh_gateway.py"), Path("coordinator/bin/core_gh_cli.py")), rows)
        findings = design_matrix.violations(rows)
        self.assertEqual([item for item in findings if "core_gh_cli.py" in item], [])

    def test_script_mode_and_isolated_loader_imports(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONPATH"] = str(ROOT / "coordinator/bin")
        probe = (
            "import core_gh_cli, gh_gateway; "
            "assert gh_gateway.ApiBudgetExhausted is core_gh_cli.ApiBudgetExhausted; "
            "assert gh_gateway.TOKEN_VARS is core_gh_cli.TOKEN_VARS; "
            "assert core_gh_cli.argv_host(['gh', 'pr', 'list', '-R', 'ghe.local/o/r']) == 'ghe.local'; "
            "assert core_gh_cli.below_floor(1500, remaining={'core': 1400, 'graphql': 5000}); "
            "print('script-ok')"
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "script-ok")

        loader_probe = (
            "from importlib.machinery import SourceFileLoader; "
            f"gw = SourceFileLoader('gh_gateway_w52_iso', {str(GW_PATH)!r}).load_module(); "
            "assert gw.argv_host(['gh', 'pr', 'list', '--hostname', 'h.example']) == 'h.example'; "
            "assert gw.below_floor(1500, remaining={'core': 100}) is True; "
            "print('loader-ok')"
        )
        clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        with tempfile.TemporaryDirectory() as scratch:
            proc2 = subprocess.run(
                [sys.executable, "-B", "-I", "-c", loader_probe],
                cwd=scratch,
                env=clean_env,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertEqual(proc2.stdout.strip(), "loader-ok")


class CoreGhCliCacheabilityAndConditionalProof(unittest.TestCase):
    def test_cacheable_edge_cases_and_gateway_parity(self) -> None:
        sha = "a" * 40
        cases = [
            (None, False),
            ([], False),
            (["git", "status"], False),
            (["gh"], False),
            (["gh", "pr", "list"], True),
            (["gh", "search", "issues", "bug"], True),
            (["gh", "pr", "list", "--web"], False),
            (["gh", "pr", "list", "-w"], False),
            (["gh", "pr", "list", "--web=true"], False),
            (["gh", "api", "-iXPOST", "repos/o/r/pulls?state=open"], False),
            (["gh", "auth", "status", "--show-token"], False),
            (["gh", "api", "-f", "title=hi", "repos/o/r/issues?state=open"], False),
            (["gh", "pr", "view", "1"], False),
            (["gh", "api", f"repos/o/r/git/trees/{sha}?recursive=1"], True),
            (["gh", "api", f"repos/o/r/compare/{sha}...{'b' * 40}"], True),
            (["gh", "api", f"repos/o/r/contents/a/b.py?ref={sha}"], True),
            (["gh", "api", "-X", "POST", "repos/o/r/pulls?state=open"], False),
            (["gh", "api", "repos/o/r/pulls"], False),
            (["gh", "api", "repos/o/r/pulls?state=open"], True),
            (["gh", "api", "/repos/o/r/pulls/?state=open&per_page=100"], True),
            (["gh", "api", "repos/o/r/git/ref/heads/main?per_page=1"], False),
            (["gh", "api", "repos/o/r/pulls/42?per_page=1"], False),
        ]
        env = {gh_gateway.CACHE_ON: "1", "COORDINATOR_GH_ACCOUNT": "octocat"}
        with patch.dict(os.environ, env, clear=True):
            for argv, expected in cases:
                with self.subTest(argv=argv):
                    self.assertEqual(core_gh_cli.cacheable(argv, enabled=True, account="octocat"), expected)
                    self.assertEqual(gh_gateway.cacheable(argv), expected)

        self.assertFalse(core_gh_cli.cacheable(["gh", "pr", "list"], enabled=False, account="octocat"))
        self.assertFalse(core_gh_cli.cacheable(["gh", "pr", "list"], enabled=True, account=""))

        account_probe = Mock(return_value="octocat")
        enabled_probe = Mock(return_value=True)
        self.assertFalse(core_gh_cli.cacheable(["git", "status"], enabled=enabled_probe, account=account_probe))
        enabled_probe.assert_not_called()
        account_probe.assert_not_called()

        self.assertFalse(core_gh_cli.cacheable(["gh", "api", "-f", "a=1", "repos/o/r/pulls?s=1"],
                                               enabled=True, account=account_probe))
        account_probe.assert_not_called()

    def test_single_object_and_conditional_parity(self) -> None:
        single_cases = [
            (None, False),
            (["git", "api", "repos/o/r/pulls/1"], False),
            (["gh", "api", "repos/o/r/pulls/1"], True),
            (["gh", "api", "/repos/o/r/issues/99"], True),
            (["gh", "api", "repos/o/r/git/ref/heads/main"], True),
            (["gh", "api", "repos/o/r/pulls/1?per_page=1"], False),
            (["gh", "api", "-X", "PATCH", "repos/o/r/pulls/1"], False),
            (["gh", "api", "-f", "title=x", "repos/o/r/pulls/1"], False),
            (["gh", "api", "-iXPOST", "repos/o/r/pulls/1"], False),
            (["gh", "api", "repos/o/r/pulls"], False),
            (["gh", "pr", "view", "1"], False),
        ]
        env = {gh_gateway.CACHE_ON: "1", "COORDINATOR_GH_ACCOUNT": "octocat"}
        with patch.dict(os.environ, env, clear=True):
            for argv, expected in single_cases:
                with self.subTest(single=argv):
                    self.assertEqual(core_gh_cli.single_object(argv, enabled=True, account="octocat"), expected)
                    self.assertEqual(gh_gateway.single_object(argv), expected)

        self.assertFalse(core_gh_cli.single_object(["gh", "api", "repos/o/r/pulls/1"], enabled=False, account="octocat"))
        self.assertFalse(core_gh_cli.single_object(["gh", "api", "repos/o/r/pulls/1"], enabled=True, account=""))

        cond_cases = [
            (["gh", "api", "repos/o/r/pulls?state=open"], True),
            (["gh", "api", "repos/o/r/pulls/1"], True),
            (["gh", "api", "--paginate", "--slurp", "repos/o/r/pulls?state=open"], True),
            (["gh", "api", "--paginate=true", "repos/o/r/pulls?state=open"], False),
            (["gh", "api", "--slurp", "repos/o/r/pulls?state=open"], False),
            (["gh", "api", "-i", "repos/o/r/pulls?state=open"], False),
            (["gh", "api", "--include=true", "repos/o/r/pulls/1"], False),
            (["gh", "api", "-X", "GET", "repos/o/r/pulls/1"], False),
            (["gh", "api", "--method", "GET", "repos/o/r/pulls?state=open"], False),
            (["gh", "pr", "list"], False),
            (["gh", "api", "repos/o/r/pulls"], False),
        ]
        with patch.dict(os.environ, env, clear=True):
            for argv, expected in cond_cases:
                with self.subTest(cond=argv):
                    self.assertEqual(core_gh_cli.conditional(argv, enabled=True, account="octocat"), expected)
                    self.assertEqual(gh_gateway.conditional(argv), expected)

        # Monkeypatching gh_gateway.cacheable / single_object continues to affect gh_gateway.conditional.
        with patch.object(gh_gateway, "cacheable", return_value=True), \
             patch.object(gh_gateway, "single_object", return_value=False):
            self.assertTrue(gh_gateway.conditional(["gh", "api", "repos/o/r/custom"]))


class CoreGhCliIdentityHostAndQuotaKeyProof(unittest.TestCase):
    def test_token_id_and_argv_host_and_quota_key_parity(self) -> None:
        self.assertEqual(core_gh_cli._token_id(None), "")
        self.assertEqual(core_gh_cli._token_id({}), "")
        self.assertEqual(core_gh_cli._token_id({"OTHER": "secret"}), "")

        t1 = core_gh_cli._token_id({"GH_TOKEN": "tok-a"})
        t2 = core_gh_cli._token_id({"GH_TOKEN": "tok-b"})
        t3 = core_gh_cli._token_id({"GH_TOKEN": "tok-a", "GITHUB_TOKEN": "fallback"})
        self.assertEqual(len(t1), 16)
        self.assertNotEqual(t1, t2)
        self.assertNotEqual(t1, t3)
        with patch.dict(os.environ, {"GH_TOKEN": "tok-a"}, clear=True):
            self.assertEqual(gh_gateway._token_id(), t1)
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(gh_gateway._token_id(), "")

        host_cases = [
            (None, "", ""),
            ([], "ghe.local/o/r", "ghe.local"),
            (["gh", "pr", "list", "--hostname", "h.example"], "", "h.example"),
            (["gh", "pr", "list", "--hostname=h2.example", "-R", "r.example/o/r"], "", "h2.example"),
            (["gh", "pr", "list", "--hostname=", "-R", "r.example/o/r"], "", ""),
            (["gh", "pr", "list", "-R", "ent.example/o/r"], "", "ent.example"),
            (["gh", "pr", "list", "--repo", "ent2.example/o/r"], "", "ent2.example"),
            (["gh", "pr", "list", "--repo=ent3.example/o/r"], "", "ent3.example"),
            (["gh", "pr", "list", "-R", "o/r"], "ent.example/o/r", ""),
            (["gh", "pr", "list", "-R", "/o/r"], "", ""),
            (["gh", "pr", "list"], "o/r", ""),
        ]
        for argv, gh_repo, expected in host_cases:
            with self.subTest(argv=argv, gh_repo=gh_repo):
                self.assertEqual(core_gh_cli.argv_host(argv, default_repo=gh_repo), expected)
                with patch.dict(os.environ, {"GH_REPO": gh_repo} if gh_repo else {}, clear=True):
                    self.assertEqual(gh_gateway.argv_host(argv), expected)

        lookup = Mock(side_effect=lambda h: "alice" if h == "github.com" else "")
        tok_probe = Mock(return_value="deadbeef")
        self.assertEqual(
            core_gh_cli.quota_key(None, env={"GH_CONFIG_DIR": "/cfg"}, account_lookup=lookup, token_id=tok_probe),
            "github.com|alice|/cfg|deadbeef",
        )
        tok_probe.reset_mock()
        self.assertEqual(
            core_gh_cli.quota_key("unknown.example", env={}, account_lookup=lookup, token_id=tok_probe),
            "",
        )
        tok_probe.assert_not_called()

        with patch.dict(os.environ, {"GH_HOST": "ghe.local", "COORDINATOR_GH_ACCOUNT": "bob",
                                     "GH_CONFIG_DIR": "/tmp/gh", "GH_TOKEN": "tok-a"}, clear=True):
            self.assertEqual(
                gh_gateway.quota_key(),
                f"ghe.local|bob|/tmp/gh|{t1}",
            )
            self.assertEqual(
                gh_gateway.quota_key("override.local"),
                f"override.local|bob|/tmp/gh|{t1}",
            )


class CoreGhCliBudgetAndPriorityProof(unittest.TestCase):
    def test_remaining_or_none_guard_floor_and_below_floor(self) -> None:
        ok_reader = Mock(return_value={"core": 4200, "graphql": 4900})
        self.assertEqual(core_gh_cli.remaining_or_none(ok_reader, timeout=15, host="ghe.local"),
                         {"core": 4200, "graphql": 4900})
        ok_reader.assert_called_once_with(timeout=15, host="ghe.local")

        exhausted_reader = Mock(side_effect=core_gh_cli.ApiBudgetExhausted("down"))
        self.assertIsNone(core_gh_cli.remaining_or_none(exhausted_reader))

        broken_reader = Mock(side_effect=ValueError("unexpected"))
        with self.assertRaises(ValueError):
            core_gh_cli.remaining_or_none(broken_reader)

        with patch.object(gh_gateway, "api_remaining", side_effect=gh_gateway.ApiBudgetExhausted("nope")):
            self.assertIsNone(gh_gateway.remaining_or_none(timeout=5, host="h"))

        # guard_floor pure cases
        self.assertEqual(core_gh_cli.guard_floor(1500, remaining={"core": 1500, "graphql": 5000}),
                         {"core": 1500, "graphql": 5000})
        self.assertIsNone(core_gh_cli.guard_floor(1500, remaining=None))
        self.assertEqual(core_gh_cli.guard_floor(1500, remaining={}), {})
        with self.assertRaisesRegex(core_gh_cli.ApiBudgetExhausted, "optional reads stopped:.*floor=1500"):
            core_gh_cli.guard_floor(remaining={"core": 1499, "graphql": 5000})

        never_called = Mock(side_effect=AssertionError("must not read under priority"))
        self.assertIsNone(core_gh_cli.guard_floor(1500, reader=never_called, priority_active=True))

        # gh_gateway.guard_floor + priority_reads + monkeypatched remaining_or_none
        with patch.object(gh_gateway, "remaining_or_none", return_value={"core": 1200, "graphql": 5000}):
            with self.assertRaises(gh_gateway.ApiBudgetExhausted):
                gh_gateway.guard_floor()
            with gh_gateway.priority_reads():
                self.assertIsNone(gh_gateway.guard_floor())

        # below_floor pure + gateway parity
        self.assertTrue(core_gh_cli.below_floor(remaining={"core": 1499, "graphql": 5000}))
        self.assertTrue(core_gh_cli.below_floor(2000, remaining={"core": 3000, "graphql": 1999}))
        self.assertFalse(core_gh_cli.below_floor(1500, remaining={"core": 1500, "graphql": 1500}))
        self.assertFalse(core_gh_cli.below_floor(1500, remaining=None))
        self.assertFalse(core_gh_cli.below_floor(1500, remaining={}))
        floor_probe = Mock(return_value=1500)
        self.assertFalse(core_gh_cli.below_floor(remaining={}, default_floor=floor_probe))
        floor_probe.assert_not_called()

        with patch.object(gh_gateway, "remaining_or_none", return_value={"core": 1400, "graphql": 5000}):
            self.assertTrue(gh_gateway.below_floor())
            self.assertFalse(gh_gateway.below_floor(1000))
            self.assertFalse(gh_gateway.below_floor(remaining={"core": 2000, "graphql": 2000}))

    def test_merge_scores_and_priority_boundaries_and_gateway_integration(self) -> None:
        h1, h2, h3 = "a" * 40, "b" * 40, "c" * 40
        pull = ["gh", "api", "repos/example/repo/pulls/1"]
        board = ["gh", "api", "repos/example/repo/pulls"]
        pull_route = core_gh_cli.route(pull)
        board_route = core_gh_cli.route(board)

        journal_rows = [
            "not-a-dict",
            # Invalid PR bool and invalid ts bool must be ignored.
            {"event": "merged", "actor": "lane", "repo": "example/repo", "pr": True, "head": h1, "ts": 110},
            {"event": "merged", "actor": "lane", "repo": "example/repo", "pr": 1, "head": h1, "ts": True},
            # Valid head 1: gate_queued at 100, merged at 110.
            {"event": "gate_queued", "actor": "gatekeep", "repo": "example/repo", "pr": 1, "head": h1, "ts": 100},
            {"event": "merged", "actor": "lane", "repo": "example/repo", "pr": 1, "head": h1, "ts": 110},
            # Valid head 2: gate_queued at 200, merged at 210 (earliest of 210 and 220).
            {"event": "gate_queued", "actor": "gatekeep", "repo": "example/repo", "pr": 2, "head": h2, "ts": 200},
            {"event": "merged", "actor": "lane", "repo": "example/repo", "pr": 2, "head": h2, "ts": 220},
            {"event": "merged", "actor": "lane", "repo": "example/repo", "pr": 2, "head": h2, "ts": 210},
            # Head 3 never merged -> ignored.
            {"event": "gate_queued", "actor": "gatekeep", "repo": "example/repo", "pr": 3, "head": h3, "ts": 250},
            # Future event > now -> ignored.
            {"event": "merged", "actor": "lane", "repo": "example/repo", "pr": 4, "head": h3, "ts": 999},
        ]
        log_lines = [
            "{bad json",
            "[]",
            # Exact boundary ts=70 -> [70, 100) excludes anchor at 100!
            json.dumps({"caller": "coordq", "route": board_route, "ts": 70}),
            # Free call (cost=0) must be ignored.
            json.dumps({"caller": "coordq", "route": board_route, "ts": 95, "cost": 0}),
            # Two paid pull calls hitting h1 (ts=100 included at ts=100 and ts=95 -> counts h1 once).
            json.dumps({"caller": "coordq", "route": pull_route, "ts": 95}),
            json.dumps({"caller": "coordq", "route": pull_route, "ts": 100}),
            # Second distinct head h2 hit at ts=171 ([171, 201) includes 200).
            json.dumps({"caller": "coordq", "route": pull_route, "ts": 171}),
            # lane_driver call before merge at 110.
            json.dumps({"caller": "lane_driver", "route": pull_route, "ts": 90}),
        ]

        scores = core_gh_cli.merge_scores(300, journal_rows, log_lines)
        self.assertEqual(core_gh_cli.priority(pull, scores, caller_name="coordq"), 2)
        self.assertEqual(core_gh_cli.priority(board, scores, caller_name="coordq"), 0)
        self.assertEqual(core_gh_cli.priority(pull, scores, caller_name="lane_driver"), 1)

        # End-to-end gh_gateway.priority with rotated .1 log + unreadable USAGE_LOG fallback.
        gh_gateway._merge_scores.cache_clear()
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "gh-usage.jsonl"
            rotated = log.with_suffix(log.suffix + ".1")
            rotated.write_text("\n".join(log_lines[:5]) + "\n", encoding="utf-8")
            log.write_text("\n".join(log_lines[5:]) + "\n", encoding="utf-8")
            def rows_fn(_now: object = None) -> list[object]:
                return journal_rows
            with patch.object(gh_gateway, "USAGE_LOG", log):
                self.assertEqual(gh_gateway.priority(pull, journal_rows=rows_fn, caller_name="coordq", now=300), 2)
                self.assertEqual(gh_gateway.priority(board, journal_rows=rows_fn, caller_name="coordq", now=300), 0)
            with patch.object(gh_gateway, "USAGE_LOG", Path(tmp)):
                self.assertEqual(gh_gateway.priority(pull, journal_rows=rows_fn, caller_name="coordq", now=300), 0)


if __name__ == "__main__":
    unittest.main()
