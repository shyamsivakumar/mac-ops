"""Proof tests for Tier-0 GitHub CLI parser core module (coordinator/bin/core_gh_cli.py)."""
from __future__ import annotations

import ast
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest

from coordinator.bin import core_gh_cli
from scripts import mac_ops_fast_check, part_map_check
from tests.case_core_names_no_backend import BACKEND

ROOT = Path(__file__).resolve().parents[1]
BIN_DIR = str(ROOT / "coordinator/bin")
if BIN_DIR not in sys.path:
    sys.path.insert(0, BIN_DIR)

import gh_gateway  # noqa: E402


class CoreGhCliPurityAndRegistrationProof(unittest.TestCase):
    def test_tier0_purity_stdlib_only_no_local_imports_or_backend_names(self) -> None:
        source = (ROOT / "coordinator/bin/core_gh_cli.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "Tier-0 module must not use relative imports")
                if node.module:
                    imported.add(node.module.split(".")[0])
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "zip":
                for kw in node.keywords:
                    self.assertNotEqual(kw.arg, "strict", "Python 3.9 compatibility forbids strict keyword on zip")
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
                self.assertFalse(origin.startswith(str(ROOT.resolve())), f"repo-local import not allowed: {name}")
                self.assertNotIn("site-packages", origin, f"third-party import not allowed: {name}")
        self.assertIsNone(BACKEND.search(source), "Tier-0 core_gh_cli must contain zero backend strings")

    def test_script_mode_import_and_registrations(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONPATH"] = str(ROOT / "coordinator/bin")
        probe = (
            "import core_gh_cli; "
            "assert core_gh_cli.IMMUTABLE_TTL == 2592000; "
            "assert core_gh_cli.has_body(['gh', 'api', '-f', 'a=1']); "
            "assert core_gh_cli._per_page(['gh', 'api', 'repos/o/r/issues?per_page=50']) == 50; "
            "print('ok')"
        )
        result = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=str(ROOT / "coordinator/bin"),
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "ok")
        self.assertIn("coordinator/bin/core_gh_cli.py", mac_ops_fast_check.MYPY_TARGETS)
        self.assertIn("coordinator/bin/core_gh_cli.py", part_map_check.ADDITIONAL_FILES["Schedule"])
        self.assertEqual(part_map_check.main([]), 0)


class CoreGhCliTablesAndTokenizerParityProof(unittest.TestCase):
    def test_all_extracted_tables_and_patterns_match_gh_gateway(self) -> None:
        names = (
            "COLLECTION_ROUTES", "IMMUTABLE_TTL", "SHA", "IMMUTABLE_ROUTES",
            "READ_COMMANDS", "CREDENTIAL_FLAGS", "CACHEABLE_COMMANDS", "GROUPS",
            "SEARCH", "CORE", "GRAPHQL", "REST_GROUPS", "REPO_GRAPHQL_VERBS",
            "REPO_REST_VERBS", "GRAPHQL_GROUPS", "VALUE_FLAGS", "BODY_FLAGS",
            "KNOWN_FLAGS", "OUTPUT_FILTER_FLAGS",
        )
        for name in names:
            with self.subTest(symbol=name):
                self.assertEqual(getattr(core_gh_cli, name), getattr(gh_gateway, name))
        for pat_name in ("_HEADER_CANDIDATE", "_GITHUB_HEADER"):
            with self.subTest(pattern=pat_name):
                c_pat = getattr(core_gh_cli, pat_name)
                g_pat = getattr(gh_gateway, pat_name)
                self.assertEqual(c_pat.pattern, g_pat.pattern)
                self.assertEqual(c_pat.flags, g_pat.flags)
        sha = "a" * 40
        self.assertTrue(any(re.fullmatch(p, "repos/o/r/pulls") for p in core_gh_cli.COLLECTION_ROUTES))
        self.assertFalse(any(re.fullmatch(p, "repos/o/r/pulls/7") for p in core_gh_cli.COLLECTION_ROUTES))
        self.assertTrue(re.fullmatch(core_gh_cli.SHA, sha))
        self.assertFalse(re.fullmatch(core_gh_cli.SHA, "main"))

    def test_tokens_and_significant_parity_with_gh_gateway(self) -> None:
        cases: list[list[object] | None] = [
            None,
            [],
            ["gh"],
            ["gh", "pr", "list", "--state", "open"],
            ["gh", "api", "-X", "POST", "--template", "-XGET", "repos/o/r/issues"],
            ["gh", "api", "-H", "Accept: application/json", "-f", "title=hi", "-F", "n=1", "repos/o/r"],
            ["gh", "api", "--jq", ".[]", "--hostname", "ghe.local", "--cache", "60s", "repos/o/r"],
            ["gh", "api", "-X"],
            ["gh", "api", "-X", "-f", "repos/o/r"],
            [Path("/opt/homebrew/bin/gh"), "api", "--raw-field", "a=1", "--input", "body.json", "repos/o/r"],
            ["gh", "api", 123, "--field", 456],
        ]
        for argv in cases:
            with self.subTest(argv=argv):
                self.assertEqual(core_gh_cli.tokens(argv), gh_gateway.tokens(argv))
                self.assertEqual(core_gh_cli.significant(argv), gh_gateway.significant(argv))

    def test_has_body_parity_with_gh_gateway(self) -> None:
        cases: list[tuple[list[object] | None, bool]] = [
            (None, False),
            ([], False),
            (["gh", "api", "repos/o/r/issues"], False),
            (["gh", "api", "-X", "GET", "repos/o/r/issues"], False),
            (["gh", "api", "--jq", "-f", "repos/o/r/issues"], False),
            (["gh", "api", "--template", "--raw-field=x=1", "repos/o/r/issues"], False),
            (["gh", "api", "-f", "title=hi", "repos/o/r/issues"], True),
            (["gh", "api", "-F", "count=2", "repos/o/r/issues"], True),
            (["gh", "api", "--field", "a=1", "repos/o/r/issues"], True),
            (["gh", "api", "--raw-field", "a=1", "repos/o/r/issues"], True),
            (["gh", "api", "--input", "-", "repos/o/r/issues"], True),
            (["gh", "api", "--field=a=1", "repos/o/r/issues"], True),
            (["gh", "api", "--raw-field=a=1", "repos/o/r/issues"], True),
            (["gh", "api", "--input=body.json", "repos/o/r/issues"], True),
            (["gh", "api", "-ftitle=hi", "repos/o/r/issues"], True),
            (["gh", "api", "-Fcount=2", "repos/o/r/issues"], True),
            (["gh", "api", "-f"], True),
        ]
        for argv, expected in cases:
            with self.subTest(argv=argv):
                self.assertEqual(core_gh_cli.has_body(argv), expected)
                self.assertEqual(core_gh_cli.has_body(argv), gh_gateway.has_body(argv))


class CoreGhCliHeadersAndPaginationParityProof(unittest.TestCase):
    def test_split_headers_and_status_parity_with_gh_gateway(self) -> None:
        split_cases = [
            "HTTP/2.0 200 OK\r\nX-GitHub-Request-Id: abc\r\n\r\n{\"ok\":true}",
            "HTTP/1.1 304 Not Modified\nETag: \"v1\"\n\n",
            "no-blank-line-body-only",
            "",
            "HTTP/1.1 200 OK\nX-Test: 1\n\nline1\n\nline2",
        ]
        for text in split_cases:
            with self.subTest(text=text):
                self.assertEqual(core_gh_cli._split_headers(text), gh_gateway._split_headers(text))

        status_cases: list[tuple[str | None, int | None]] = [
            (None, None),
            ("", None),
            ("HTTP/2.0 200 OK\nX-GitHub-Request-Id: 1", 200),
            ("HTTP/1.1 301 Moved\nLocation: /new\nHTTP/2 200 OK\nX-RateLimit-Remaining: 4999", 200),
            ("HTTP/1.1 304 Not Modified", 304),
            ("body mentions 304 and HTTP/1.1 200 inline", None),
        ]
        for headers, expected in status_cases:
            with self.subTest(headers=headers):
                self.assertEqual(core_gh_cli._status(headers), expected)
                self.assertEqual(core_gh_cli._status(headers), gh_gateway._status(headers))

    def test_per_page_parity_with_gh_gateway(self) -> None:
        cases: list[tuple[list[object], int]] = [
            ([], 30),
            (["gh"], 30),
            (["gh", "pr", "list"], 30),
            (["gh", "api", "repos/o/r/issues"], 30),
            (["gh", "api", "repos/o/r/issues?per_page=100"], 100),
            (["gh", "api", "repos/o/r/issues?state=all&per_page=50&page=2"], 50),
            (["gh", "api", "-X", "GET", "--jq", "?per_page=99", "repos/o/r/issues?per_page=25"], 25),
            (["gh", "api", "-X", "GET", "--jq", "?per_page=99", "repos/o/r/issues"], 30),
            (["gh", "api", "--paginate", "repos/o/r/pulls?per_page=10"], 10),
            (["gh", "api", "-X"], 30),
            ([Path("/usr/local/bin/gh"), "api", "repos/o/r/issues?per_page=75"], 75),
        ]
        for argv, expected in cases:
            with self.subTest(argv=argv):
                self.assertEqual(core_gh_cli._per_page(argv), expected)
                self.assertEqual(core_gh_cli._per_page(argv), gh_gateway._per_page(argv))
        self.assertEqual(core_gh_cli._per_page(None), 30)

    def test_header_blocks_status_lines_and_strip_headers_parity_with_gh_gateway(self) -> None:
        real_1 = "HTTP/2.0 200 OK\nX-GitHub-Request-Id: aaa\nContent-Type: application/json\n\n"
        real_2 = "HTTP/1.1 200 OK\nx-ratelimit-remaining: 4800\n\n"
        spoof_no_hdr = "HTTP/1.1 200 OK\n\nuser text"
        spoof_other_hdr = "HTTP/1.1 200 OK\nContent-Type: text/plain\n\nuser body"
        samples: list[tuple[str | None, int, str]] = [
            (None, 0, ""),
            ("", 0, ""),
            ("plain body", 0, "plain body"),
            (f"{real_1}[1,2]\n", 1, "[1,2]\n"),
            (f"{real_1}[1]\n{real_2}[2]\n", 2, "[1]\n[2]\n"),
            (spoof_no_hdr, 0, spoof_no_hdr),
            (spoof_other_hdr, 0, spoof_other_hdr),
            (f"{real_1}{spoof_no_hdr}\n{real_2}{spoof_other_hdr}", 2, f"{spoof_no_hdr}\n{spoof_other_hdr}"),
        ]
        for text, expected_count, expected_stripped in samples:
            with self.subTest(text=text):
                self.assertEqual(core_gh_cli.status_lines(text), expected_count)
                self.assertEqual(core_gh_cli.status_lines(text), gh_gateway.status_lines(text))
                self.assertEqual(core_gh_cli.strip_headers(text), expected_stripped)
                self.assertEqual(core_gh_cli.strip_headers(text), gh_gateway.strip_headers(text))
                self.assertEqual(
                    [(m.start(), m.end()) for m in core_gh_cli._header_blocks(text)],
                    [(m.start(), m.end()) for m in gh_gateway._header_blocks(text)],
                )

    def test_requests_parity_with_gh_gateway(self) -> None:
        cases: list[tuple[list[object] | None, str | None]] = [
            (None, ""),
            ([], ""),
            (["git", "status"], ""),
            (["/usr/bin/gh/", "api", "repos/o/r"], ""),
            (["gh", "pr", "list"], "[]"),
            (["/opt/homebrew/bin/gh", "api", "repos/o/r/issues"], "[1,2]"),
            (["gh", "pr", "list", "--paginate"], "[1][2]"),
            (["gh", "api", "--paginate=false", "repos/o/r/issues"], "[1]\n[2]\n[3]"),
            (["gh", "api", "--paginate", "repos/o/r/issues"], "[1]\n[2]\n[3]"),
            (["gh", "api", "--paginate=true", "repos/o/r/issues"], '{"a":1} {"b":2}'),
            (["gh", "api", "--paginate=yes", "repos/o/r/issues"], ""),
            (["gh", "api", "--paginate=1", "repos/o/r/issues"], None),
            (["gh", "api", "--paginate=on", "repos/o/r/issues"], "[1] not-json"),
            (["gh", "api", "--paginate", "--slurp", "repos/o/r/issues"], "[[1], [2], [3]]"),
            (["gh", "api", "--paginate", "--slurp=true", "repos/o/r/issues"], "[]"),
            (["gh", "api", "--paginate", "--slurp", "repos/o/r/issues"], ""),
            (["gh", "api", "--paginate", "--slurp", "repos/o/r/issues"], None),
            (["gh", "api", "--paginate", "--slurp", "repos/o/r/issues"], '{"single": true}'),
            (["gh", "api", "--paginate", "--slurp", "repos/o/r/issues"], "[1] [2]"),
            (["gh", "api", "--paginate", "--slurp=false", "repos/o/r/issues"], "[[1], [2], [3]]"),
            ([Path("/opt/homebrew/bin/gh"), "api", "--paginate", "repos/o/r/issues"], "[1]\n[2]"),
        ]
        for argv, stdout in cases:
            for floor in (True, False):
                with self.subTest(argv=argv, stdout=stdout, floor=floor):
                    self.assertEqual(
                        core_gh_cli.requests(argv, stdout, floor=floor),
                        gh_gateway.requests(argv, stdout, floor=floor),
                    )


if __name__ == "__main__":
    unittest.main()
