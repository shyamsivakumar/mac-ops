"""Proof tests for Stage 2 P2.6b: gh_gateway shim onto Tier-0 core_gh_cli and core_store."""
from __future__ import annotations

import ast
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coordinator.bin import core_gh_cli, core_store, gh_gateway
from scripts import design_matrix

GH_GATEWAY_PATH = ROOT / "coordinator/bin/gh_gateway.py"

MIGRATED_CONSTANTS: tuple[str, ...] = (
    "COLLECTION_ROUTES", "IMMUTABLE_TTL", "SHA", "IMMUTABLE_ROUTES", "SINGLE_OBJECT_ROUTES",
    "READ_COMMANDS", "CREDENTIAL_FLAGS", "CACHEABLE_COMMANDS", "GROUPS",
    "SEARCH", "CORE", "GRAPHQL", "REST_GROUPS", "REPO_GRAPHQL_VERBS",
    "REPO_REST_VERBS", "GRAPHQL_GROUPS", "VALUE_FLAGS", "BODY_FLAGS",
    "KNOWN_FLAGS", "OUTPUT_FILTER_FLAGS", "_HEADER_CANDIDATE", "_GITHUB_HEADER",
)
MIGRATED_FUNCTIONS: tuple[tuple[str, str], ...] = (
    ("tokens", "tokens"),
    ("significant", "significant"),
    ("has_body", "has_body"),
    ("_gh", "_is_gh"),
    ("verb", "verb"),
    ("endpoint", "endpoint"),
    ("graphql_operation", "graphql_operation"),
    ("route", "route"),
    ("unknown_short_flag", "unknown_short_flag"),
    ("method", "method"),
    ("resource", "resource"),
    ("has_flag", "has_flag"),
    ("paginated", "paginated"),
    ("include_requested", "include_requested"),
    ("immutable", "immutable"),
    ("filtered", "filtered"),
    ("_split_headers", "_split_headers"),
    ("_status", "_status"),
    ("_last_status", "_last_status"),
    ("_per_page", "_per_page"),
    ("_header_blocks", "_header_blocks"),
    ("status_lines", "status_lines"),
    ("strip_headers", "strip_headers"),
    ("requests", "requests"),
    ("_failed_request", "_failed_request"),
    ("settle", "settle"),
    ("pages_unknown", "pages_unknown"),
    ("classify", "classify"),
)


class GhGatewayShimDelegationProof(unittest.TestCase):
    def test_all_migrated_symbols_delegate_directly_to_core_gh_cli(self) -> None:
        for name in MIGRATED_CONSTANTS:
            with self.subTest(constant=name):
                self.assertIs(getattr(gh_gateway, name), getattr(core_gh_cli, name))
        for gw_name, core_name in MIGRATED_FUNCTIONS:
            with self.subTest(func=gw_name):
                self.assertIs(getattr(gh_gateway, gw_name), getattr(core_gh_cli, core_name))
        self.assertIs(core_gh_cli._endpoint, core_gh_cli.endpoint)
        self.assertIs(core_gh_cli._has_flag, core_gh_cli.has_flag)
        self.assertIs(core_gh_cli._last_status, core_gh_cli._status)

    def test_duplicate_bodies_and_tables_removed_from_gh_gateway_ast(self) -> None:
        tree = ast.parse(GH_GATEWAY_PATH.read_text(encoding="utf-8"), filename=str(GH_GATEWAY_PATH))
        defined_funcs = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
        migrated_gw_funcs = {gw_name for gw_name, _ in MIGRATED_FUNCTIONS}
        self.assertEqual(defined_funcs & migrated_gw_funcs, set())

        literal_tables = {
            "COLLECTION_ROUTES", "IMMUTABLE_ROUTES", "SINGLE_OBJECT_ROUTES",
            "READ_COMMANDS", "GROUPS", "VALUE_FLAGS", "BODY_FLAGS",
            "KNOWN_FLAGS", "OUTPUT_FILTER_FLAGS", "_HEADER_CANDIDATE", "_GITHUB_HEADER",
        }
        for node in tree.body:
            if not isinstance(node, ast.Assign):
                continue
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in literal_tables:
                    self.assertNotIsInstance(node.value, (ast.Tuple, ast.List, ast.Call),
                                             f"{target.id} must delegate to core_gh_cli, not redefine locally")

        atomic_node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_atomic_write")
        atomic_src = ast.unparse(atomic_node)
        self.assertIn("core_store.atomic_write_text", atomic_src)
        self.assertNotIn("NamedTemporaryFile", atomic_src)

    def test_script_mode_and_source_file_loader_imports(self) -> None:
        script_probe = (
            "import core_gh_cli, core_store, gh_gateway; "
            "assert gh_gateway.tokens is core_gh_cli.tokens; "
            "assert gh_gateway._gh is core_gh_cli._is_gh; "
            "assert gh_gateway.route is core_gh_cli.route; "
            "assert gh_gateway.settle is core_gh_cli.settle; "
            "assert gh_gateway.classify is core_gh_cli.classify; "
            "assert gh_gateway.core_store is core_store; "
            "print('script-ok')"
        )
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONPATH"] = str(ROOT / "coordinator/bin")
        proc = subprocess.run(
            [sys.executable, "-B", "-c", script_probe],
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
            f"gw = SourceFileLoader('gh_gateway_isolated', {str(GH_GATEWAY_PATH)!r}).load_module(); "
            "assert gw.route(['gh', 'api', 'repos/acme/app/pulls/12']) == 'repos/*/*/pulls/*'; "
            "assert gw.classify('HTTP 401: Bad credentials') == 'auth'; "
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


class CoreGhCliTier0DesignMatrixProof(unittest.TestCase):
    def test_core_gh_cli_registered_in_tier_zero_with_zero_violations(self) -> None:
        self.assertIn("core_gh_cli", design_matrix.TIERS[0].split())
        self.assertEqual(design_matrix.TIER.get("core_gh_cli"), 0)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_gh_cli.py")), 0)

        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/bin/gh_gateway.py"), Path("coordinator/bin/core_gh_cli.py")),
            rows,
        )
        self.assertIn(
            ("import", Path("coordinator/bin/gh_gateway.py"), Path("coordinator/bin/core_store.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertEqual([item for item in findings if "core_gh_cli.py" in item], [])
        self.assertNotIn("import coordinator/bin/gh_gateway.py -> coordinator/bin/core_store.py", findings)


class CoreGhCliSlice2bFunctionalAndAtomicWriteProof(unittest.TestCase):
    def test_verb_endpoint_graphql_operation_and_route(self) -> None:
        self.assertEqual(gh_gateway.verb(["gh"]), "")
        self.assertEqual(gh_gateway.verb(["gh", "pr", "list"]), "list")
        self.assertEqual(gh_gateway.verb(["gh", "search", "issues"]), "search")
        self.assertEqual(gh_gateway.verb(["gh", "api", "user"]), "api")
        self.assertEqual(gh_gateway.verb(["gh", "status"]), "status")

        self.assertEqual(gh_gateway.endpoint(["gh", "api", "-X", "GET", "--jq", "fake/ep", "repos/o/r/issues"]), "repos/o/r/issues")
        self.assertEqual(gh_gateway.endpoint(["gh", "pr", "list"]), "")
        self.assertEqual(gh_gateway.endpoint(["gh", "api", "-X"]), "")

        gql_argv = ["gh", "api", "graphql", "-f", "query=query OpenPulls($n: Int!) { viewer { login } }"]
        self.assertEqual(gh_gateway.graphql_operation(gql_argv), "OpenPulls")
        self.assertEqual(gh_gateway.route(gql_argv), "graphql OpenPulls")
        self.assertEqual(gh_gateway.graphql_operation(["gh", "api", "graphql", "-F", "query=mutation MergePr { id }"]), "MergePr")
        self.assertEqual(gh_gateway.graphql_operation(["gh", "api", "graphql", "-f", "query={ viewer { login } }"]), "")

        sha = "a" * 40
        self.assertEqual(gh_gateway.route(["gh", "api", f"/repos/acme/demo/pulls/42/commits/{sha}?per_page=100"]), "repos/*/*/pulls/*/commits/*")
        self.assertEqual(gh_gateway.route(["gh", "api", "orgs/acme/repos"]), "orgs/*/repos")
        self.assertEqual(gh_gateway.route(["gh", "api", "users/alice/events"]), "users/*/events")
        self.assertEqual(gh_gateway.route(["gh", "pr", "view", "42"]), "pr view")
        self.assertEqual(gh_gateway.route(["gh"]), "")

    def test_flags_method_resource_immutable_and_single_object_routes(self) -> None:
        self.assertTrue(gh_gateway.unknown_short_flag(["gh", "api", "-iXPOST", "repos/o/r"]))
        self.assertTrue(gh_gateway.unknown_short_flag(["gh", "api", "-fa=1", "repos/o/r"]))
        self.assertFalse(gh_gateway.unknown_short_flag(["gh", "api", "-i", "-X", "POST", "repos/o/r"]))
        self.assertFalse(gh_gateway.unknown_short_flag(["gh", "api", "--method=POST", "repos/o/r"]))

        self.assertEqual(gh_gateway.method(["gh", "api", "repos/o/r/issues"]), "GET")
        self.assertEqual(gh_gateway.method(["gh", "api", "-f", "title=hi", "repos/o/r/issues"]), "POST")
        self.assertEqual(gh_gateway.method(["gh", "api", "-X", "GET", "-f", "q=1", "repos/o/r/issues"]), "GET")
        self.assertEqual(gh_gateway.method(["gh", "api", "-X", "GET", "-X", "POST", "repos/o/r/issues"]), "POST")
        self.assertEqual(gh_gateway.method(["gh", "api", "--method=delete", "repos/o/r/issues/1"]), "DELETE")
        self.assertEqual(gh_gateway.method(["gh", "api", "-iXpatch", "repos/o/r/issues/1"]), "PATCH")
        self.assertEqual(gh_gateway.method(["gh", "api", "--template", "-XPOST", "repos/o/r/issues"]), "GET")

        self.assertEqual(gh_gateway.resource(["gh"]), "core")
        self.assertEqual(gh_gateway.resource(["gh", "search", "issues"]), "search")
        self.assertEqual(gh_gateway.resource(["gh", "api", "search/issues?q=bug"]), "search")
        self.assertEqual(gh_gateway.resource(["gh", "api", "repos/acme/search/issues"]), "core")
        self.assertEqual(gh_gateway.resource(["gh", "api", "graphql"]), "graphql")
        self.assertEqual(gh_gateway.resource(["gh", "api", "--jq", "graphql", "repos/o/r/issues"]), "core")
        self.assertEqual(gh_gateway.resource(["gh", "repo", "list"]), "graphql")
        self.assertEqual(gh_gateway.resource(["gh", "repo", "create"]), "core")
        self.assertEqual(gh_gateway.resource(["gh", "repo", "unknown"]), "other")
        self.assertEqual(gh_gateway.resource(["gh", "run", "list"]), "core")
        self.assertEqual(gh_gateway.resource(["gh", "pr", "view", "1"]), "graphql")
        self.assertEqual(gh_gateway.resource(["gh", "pr", "comment", "1"]), "other")
        self.assertEqual(gh_gateway.resource(["gh", "org", "list"]), "graphql")
        self.assertEqual(gh_gateway.resource(["gh", "extension", "list"]), "other")

        self.assertTrue(gh_gateway.has_flag(["gh", "api", "--paginate=yes"], "--paginate"))
        self.assertFalse(gh_gateway.has_flag(["gh", "api", "--paginate=false"], "--paginate"))
        self.assertTrue(gh_gateway.include_requested(["gh", "api", "-i=true", "user"]))
        self.assertFalse(gh_gateway.include_requested(["gh", "api", "-i=0", "user"]))
        self.assertTrue(gh_gateway.paginated(["gh", "api", "--paginate", "repos/o/r/issues"]))

        sha1, sha2 = "a" * 40, "b" * 40
        self.assertTrue(gh_gateway.immutable(["gh", "api", f"repos/o/r/git/trees/{sha1}?recursive=1"]))
        self.assertTrue(gh_gateway.immutable(["gh", "api", f"repos/o/r/compare/{sha1}...{sha2}"]))
        self.assertTrue(gh_gateway.immutable(["gh", "api", f"repos/o/r/contents/a/b.py?ref={sha1}"]))
        self.assertFalse(gh_gateway.immutable(["gh", "api", "repos/o/r/git/trees/main"]))
        self.assertFalse(gh_gateway.immutable(["gh", "api", "-X", "POST", f"repos/o/r/git/trees/{sha1}"]))

        self.assertTrue(any(re.fullmatch(p, "repos/o/r/pulls/7") for p in gh_gateway.SINGLE_OBJECT_ROUTES))
        self.assertTrue(any(re.fullmatch(p, "repos/o/r/git/ref/heads/main") for p in gh_gateway.SINGLE_OBJECT_ROUTES))
        self.assertFalse(any(re.fullmatch(p, "repos/o/r/pulls") for p in gh_gateway.SINGLE_OBJECT_ROUTES))

    def test_filtered_settle_pages_unknown_and_classify(self) -> None:
        self.assertTrue(gh_gateway.filtered(["gh", "api", "--jq=.[]", "repos/o/r/issues"]))
        self.assertTrue(gh_gateway.filtered(["gh", "api", "-q.login", "user"]))
        self.assertTrue(gh_gateway.filtered(["gh", "api", "--silent", "repos/o/r/issues"]))
        self.assertFalse(gh_gateway.filtered(["gh", "api", "repos/o/r/issues"]))

        hdr_ok = "HTTP/2.0 200 OK\nX-GitHub-Request-Id: 1\n\n"
        hdr_err = "HTTP/2.0 500 Internal Server Error\nX-GitHub-Request-Id: 2\n\n"
        pag_api = ["gh", "api", "--paginate", "repos/o/r/issues"]
        slurp_api = ["gh", "api", "--paginate", "--slurp", "repos/o/r/issues"]

        self.assertEqual(gh_gateway.settle(pag_api, f"{hdr_ok}[1]\n", True, failed=True), ("[1]\n", 2))
        self.assertEqual(gh_gateway.settle(pag_api, f"{hdr_ok}[1]\n{hdr_err}", True, failed=True), ("[1]\n", 2))
        self.assertEqual(gh_gateway.settle([*pag_api, "--jq", ".[].id"], "1\n2\n3\n", False), ("1\n2\n3\n", 1))
        self.assertEqual(gh_gateway.settle([*pag_api, "-i"], f"{hdr_ok}[1]\n", False, failed=True), (f"{hdr_ok}[1]\n", 2))
        self.assertEqual(gh_gateway.settle(slurp_api, "[[1]]", False, failed=True), ("[[1]]", 2))
        self.assertEqual(gh_gateway.settle(slurp_api, "", False, failed=True), ("", 1))
        self.assertEqual(gh_gateway._failed_request(["gh", "api", "--paginate", "search/issues"], True, 1), 0)

        self.assertFalse(gh_gateway.pages_unknown(["git", "status"]))
        self.assertTrue(gh_gateway.pages_unknown(["gh", "pr", "list"]))
        self.assertTrue(gh_gateway.pages_unknown(pag_api))
        self.assertTrue(gh_gateway.pages_unknown([*slurp_api, "--jq", "."]))
        self.assertFalse(gh_gateway.pages_unknown(slurp_api))
        self.assertFalse(gh_gateway.pages_unknown([*pag_api, "-i"]))

        self.assertEqual(gh_gateway.classify("HTTP 403: secondary rate limit"), "rate_limit")
        self.assertEqual(gh_gateway.classify("HTTP 403: exceeded limit"), "rate_limit")
        self.assertEqual(gh_gateway.classify("HTTP 401: Bad credentials"), "auth")
        self.assertEqual(gh_gateway.classify("dial tcp: lookup api.github.com: no such host"), "offline")
        self.assertEqual(gh_gateway.classify("HTTP 404: Not Found"), "error")

    def test_atomic_write_delegates_to_core_store_and_preserves_bool_contract(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            target = Path(scratch) / "nested" / "entry.json"
            with patch.object(core_store, "atomic_write_text", wraps=core_store.atomic_write_text) as spy:
                self.assertTrue(gh_gateway._atomic_write(target, '{"ok": true}'))
            spy.assert_called_once_with(target, '{"ok": true}')
            self.assertEqual(target.read_text(encoding="utf-8"), '{"ok": true}')
            self.assertEqual([p.name for p in target.parent.iterdir()], ["entry.json"])

            # Overwrite succeeds atomically with no leftover temp files.
            self.assertTrue(gh_gateway._atomic_write(target, '{"ok": 2}'))
            self.assertEqual(target.read_text(encoding="utf-8"), '{"ok": 2}')
            self.assertEqual([p.name for p in target.parent.iterdir()], ["entry.json"])

            # OSError returns False rather than raising (required by gh_gateway & gym callers).
            with patch.object(core_store, "atomic_write_text", side_effect=OSError("disk full")):
                self.assertFalse(gh_gateway._atomic_write(target, '{"ok": 3}'))
            self.assertEqual(target.read_text(encoding="utf-8"), '{"ok": 2}')


if __name__ == "__main__":
    unittest.main()
