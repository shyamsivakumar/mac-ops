"""Proof tests for Stage 2 W6-4: gh_gateway Slice 3 consolidated into Tier-0 core_gh_cli."""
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
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coordinator.bin import core_gh_cli, gh_gateway  # noqa: E402
from scripts import design_matrix  # noqa: E402
from tests.case_core_names_no_backend import BACKEND  # noqa: E402

CORE_PATH = ROOT / "coordinator/bin/core_gh_cli.py"
GW_PATH = ROOT / "coordinator/bin/gh_gateway.py"

SLICE3_REEXPORTS = ("LIST_TTL", "GhError", "decode_json")
SLICE3_DELEGATIONS = (
    ("floor", ("core_gh_cli.parse_floor",)),
    ("_read_etag", ("core_gh_cli.parse_etag_text",)),
    ("_one_page", ("core_gh_cli.one_page_stdout",)),
    ("_conditional_run", ("core_gh_cli.conditional_command", "core_gh_cli.extract_etag")),
    ("_hosts_account", ("core_gh_cli.parse_hosts_account",)),
    ("_key", ("core_gh_cli.cache_key",)),
    ("cached", ("core_gh_cli.parse_cache_entry",)),
    ("store", ("core_gh_cli.encode_cache_entry",)),
    ("record", ("core_gh_cli.usage_row",)),
    ("api_remaining", ("core_gh_cli.parse_rate_limit",)),
    ("below_floor_report", ("core_gh_cli.below_floor_report",)),
    ("usage_rows", ("core_gh_cli.usage_rows",)),
    ("usage_report", ("core_gh_cli.format_usage_report",)),
)


class CoreGhCliGatewayCDelegationAndPurityProof(unittest.TestCase):
    def test_reexports_and_gh_gateway_ast_delegation(self) -> None:
        for name in SLICE3_REEXPORTS:
            with self.subTest(symbol=name):
                self.assertIs(getattr(gh_gateway, name), getattr(core_gh_cli, name))

        gw_source = GW_PATH.read_text(encoding="utf-8")
        gw_tree = ast.parse(gw_source, filename=str(GW_PATH))

        top_classes = {n.name for n in gw_tree.body if isinstance(n, ast.ClassDef)}
        self.assertNotIn("GhError", top_classes)

        defs = {n.name: n for n in gw_tree.body if isinstance(n, ast.FunctionDef)}
        self.assertNotIn("decode_json", defs)

        imported_names = {
            alias.name
            for node in ast.walk(gw_tree)
            if isinstance(node, (ast.Import, ast.ImportFrom))
            for alias in node.names
        }
        self.assertNotIn("defaultdict", imported_names)
        self.assertNotIn("hashlib", imported_names)

        for fn_name, expected_calls in SLICE3_DELEGATIONS:
            with self.subTest(delegator=fn_name):
                self.assertIn(fn_name, defs)
                unparsed = ast.unparse(defs[fn_name])
                for expected_call in expected_calls:
                    self.assertIn(expected_call, unparsed)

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
            "assert gh_gateway.GhError is core_gh_cli.GhError; "
            "assert gh_gateway.decode_json is core_gh_cli.decode_json; "
            "assert gh_gateway.LIST_TTL is core_gh_cli.LIST_TTL; "
            "assert core_gh_cli.extract_etag('ETag: W/\"v1\"\\n') == 'W/\"v1\"'; "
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
            f"gw = SourceFileLoader('gh_gateway_w64_iso', {str(GW_PATH)!r}).load_module(); "
            "assert gw.decode_json('[1, 2]') == [1, 2]; "
            "assert gw.LIST_TTL == 120; "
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


class CoreGhCliErrorFloorAndEtagProof(unittest.TestCase):
    def test_decode_json_gh_error_and_parse_floor_parity(self) -> None:
        self.assertEqual(core_gh_cli.decode_json('{"ok": true}'), {"ok": True})
        with self.assertRaises(core_gh_cli.GhError) as err:
            core_gh_cli.decode_json("{broken")
        self.assertEqual(err.exception.kind, "error")
        self.assertIn("gh returned invalid JSON:", str(err.exception))

        self.assertEqual(core_gh_cli.parse_floor("2200"), 2200)
        self.assertEqual(core_gh_cli.parse_floor(1800), 1800)
        self.assertEqual(core_gh_cli.parse_floor(None), core_gh_cli.DEFAULT_FLOOR)
        self.assertEqual(core_gh_cli.parse_floor(True, 900), 900)
        self.assertEqual(core_gh_cli.parse_floor("not-a-number", 900), 900)

        with patch.dict(os.environ, {"COORDINATOR_GH_FLOOR": "1750"}, clear=True):
            self.assertEqual(gh_gateway.floor(), 1750)
        with patch.dict(os.environ, {"COORDINATOR_GH_FLOOR": "bad"}, clear=True), \
             patch.object(gh_gateway, "DEFAULT_FLOOR", 1234):
            self.assertEqual(gh_gateway.floor(), 1234)

    def test_etag_one_page_and_conditional_command_parity(self) -> None:
        self.assertEqual(core_gh_cli.parse_etag_text('{"etag": "\\"v1\\"", "stdout": "[]"}'),
                         ({"etag": '"v1"', "stdout": "[]"}, False))
        self.assertEqual(core_gh_cli.parse_etag_text("{broken"), (None, False))
        self.assertEqual(core_gh_cli.parse_etag_text('{"etag": 1, "stdout": "[]"}'), (None, True))
        self.assertEqual(core_gh_cli.parse_etag_text("[]"), (None, True))

        argv_pag = ["gh", "api", "--paginate", "--slurp", "repos/o/r/pulls?per_page=2"]
        self.assertEqual(core_gh_cli.one_page_stdout(argv_pag, ' [{"id": 1}] \n'), '[[{"id": 1}]]')
        self.assertIsNone(core_gh_cli.one_page_stdout(argv_pag, '[{"id": 1}, {"id": 2}]'))
        self.assertIsNone(core_gh_cli.one_page_stdout(argv_pag, '{"not": "a list"}'))
        self.assertIsNone(core_gh_cli.one_page_stdout(argv_pag, "{bad"))

        self.assertEqual(
            core_gh_cli.conditional_command(argv_pag, 'W/"abc"'),
            ["gh", "api", "repos/o/r/pulls?per_page=2", "--include", "-H", 'If-None-Match: W/"abc"'],
        )
        self.assertEqual(
            core_gh_cli.conditional_command(["gh", "api", "repos/o/r/pulls/1"]),
            ["gh", "api", "repos/o/r/pulls/1", "--include"],
        )
        self.assertEqual(core_gh_cli.extract_etag("HTTP/2 200 OK\r\nETag: W/\"e1\"\r\n"), 'W/"e1"')
        self.assertEqual(core_gh_cli.extract_etag("HTTP/2 200 OK\nContent-Type: application/json\n"), "")
        self.assertEqual(core_gh_cli.extract_etag(None), "")

        # End-to-end gh_gateway._read_etag / _conditional_run / _one_page parity.
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "cache"
            usage_log = Path(tmp) / "usage.jsonl"
            env = {gh_gateway.CACHE_ON: "1", "COORDINATOR_GH_ACCOUNT": "octocat"}
            with patch.dict(os.environ, env, clear=True), \
                 patch.multiple(gh_gateway, CACHE_DIR=cache_dir, _ETAG_DIR=None, USAGE_LOG=usage_log, _RUNNER=None):
                etag_file = gh_gateway._etag_path(argv_pag)
                etag_file.parent.mkdir(parents=True, exist_ok=True)
                etag_file.write_text('{"etag": 99}', encoding="utf-8")
                self.assertIsNone(gh_gateway._read_etag(argv_pag))
                self.assertFalse(etag_file.exists())

                etag_file.write_text("{broken", encoding="utf-8")
                self.assertIsNone(gh_gateway._read_etag(argv_pag))
                self.assertTrue(etag_file.exists())
                etag_file.unlink()

                seen: list[list[str]] = []
                replies = [
                    subprocess.CompletedProcess(
                        argv_pag, 0,
                        'HTTP/2 200 OK\nX-GitHub-Request-Id: 1\nETag: "t1"\n\n[{"id": 1}]',
                        "",
                    ),
                    subprocess.CompletedProcess(
                        argv_pag, 0,
                        "HTTP/2 304 Not Modified\nX-GitHub-Request-Id: 2\n\n",
                        "",
                    ),
                    subprocess.CompletedProcess(
                        argv_pag, 0,
                        'HTTP/2 200 OK\nX-GitHub-Request-Id: 3\nETag: "t2"\n\n[{"id": 1}, {"id": 2}]',
                        "",
                    ),
                ]

                def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
                    seen.append(cmd)
                    return replies.pop(0)

                with patch.object(subprocess, "run", side_effect=fake_run):
                    first = gh_gateway._conditional_run(argv_pag, 10, caller_name="probe")
                    self.assertIsNotNone(first)
                    assert first is not None
                    self.assertEqual(first.stdout, '[[{"id": 1}]]')

                    second = gh_gateway._conditional_run(argv_pag, 10, caller_name="probe")
                    self.assertIsNotNone(second)
                    assert second is not None
                    self.assertEqual(second.stdout, '[[{"id": 1}]]')

                    third = gh_gateway._conditional_run(argv_pag, 10, caller_name="probe")
                    self.assertIsNone(third)
                    self.assertFalse(etag_file.exists())

                self.assertEqual(seen[0][-1], "--include")
                self.assertEqual(seen[1][-2:], ["-H", 'If-None-Match: "t1"'])


class CoreGhCliHostsCacheAndRateLimitProof(unittest.TestCase):
    def test_parse_hosts_account_and_gateway_parity(self) -> None:
        hosts_yml = """
# Comment line
github.com:
    oauth_token: secret
    users:
        inactive_a:
            user: nested_only
    user: octocat
ghe.local:
    user: first
    user: second
empty.local:
    oauth_token: only_token
"""
        self.assertEqual(core_gh_cli.parse_hosts_account(hosts_yml, "github.com"), "octocat")
        self.assertEqual(core_gh_cli.parse_hosts_account(hosts_yml, "ghe.local"), "")
        self.assertEqual(core_gh_cli.parse_hosts_account(hosts_yml, "empty.local"), "")
        self.assertEqual(core_gh_cli.parse_hosts_account(hosts_yml, "missing.local"), "")

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "hosts.yml").write_text(hosts_yml, encoding="utf-8")
            with patch.dict(os.environ, {"GH_CONFIG_DIR": tmp}, clear=True):
                self.assertEqual(gh_gateway._hosts_account("github.com"), "octocat")
                self.assertEqual(gh_gateway._hosts_account("ghe.local"), "")
            with patch.dict(os.environ, {"GH_CONFIG_DIR": str(Path(tmp) / "missing")}, clear=True):
                self.assertEqual(gh_gateway._hosts_account("github.com"), "")

    def test_cache_key_entry_codec_and_rate_limit_parser(self) -> None:
        argv = ["gh", "api", "repos/o/r/pulls?state=open"]
        sha = "a" * 40
        imm_argv = ["gh", "api", f"repos/o/r/git/trees/{sha}?recursive=1"]

        k1 = core_gh_cli.cache_key(("github.com", "alice", "/repo", "", "tok1"), argv)
        k2 = core_gh_cli.cache_key(("github.com", "bob", "/repo", "", "tok1"), argv)
        self.assertEqual(len(k1), 64)
        self.assertNotEqual(k1, k2)

        raw_list = core_gh_cli.encode_cache_entry(argv, "[]", now=1000.0)
        self.assertEqual(json.loads(raw_list)["expiry"], 1120.0)
        raw_imm = core_gh_cli.encode_cache_entry(imm_argv, "{}", now=1000.0)
        self.assertEqual(json.loads(raw_imm)["expiry"], 1000.0 + core_gh_cli.IMMUTABLE_TTL)

        self.assertEqual(core_gh_cli.parse_cache_entry(raw_list, now=1119.0), "[]")
        self.assertIsNone(core_gh_cli.parse_cache_entry(raw_list, now=1121.0))
        self.assertEqual(core_gh_cli.parse_cache_entry(raw_list, now=1121.0, allow_stale=True), "[]")
        self.assertIsNone(core_gh_cli.parse_cache_entry("{bad", now=1000.0))
        self.assertIsNone(core_gh_cli.parse_cache_entry('{"expiry": 2000, "stdout": 42}', now=1000.0))

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "cache"
            env = {gh_gateway.CACHE_ON: "1", "COORDINATOR_GH_ACCOUNT": "alice"}
            with patch.dict(os.environ, env, clear=True), \
                 patch.multiple(gh_gateway, CACHE_DIR=cache_dir, LIST_TTL=10):
                with patch.object(gh_gateway.time, "time", return_value=500.0):
                    gh_gateway.store(argv, '[{"id": 7}]')
                with patch.object(gh_gateway.time, "time", return_value=505.0):
                    self.assertEqual(gh_gateway.cached(argv), '[{"id": 7}]')
                with patch.object(gh_gateway.time, "time", return_value=511.0):
                    self.assertIsNone(gh_gateway.cached(argv))
                    self.assertEqual(gh_gateway.cached(argv, allow_stale=True), '[{"id": 7}]')

        valid_rl = json.dumps({"resources": {"core": {"remaining": 4900}, "graphql": {"remaining": "4800"}}})
        self.assertEqual(core_gh_cli.parse_rate_limit(valid_rl), {"core": 4900, "graphql": 4800})
        for bad in ("{bad", "{}", '{"resources": {"core": {"remaining": 1}}}', '{"resources": {"core": {"remaining": "x"}, "graphql": {"remaining": 1}}}'):
            with self.subTest(bad_rate_limit=bad), self.assertRaisesRegex(core_gh_cli.ApiBudgetExhausted, "quota response is invalid"):
                core_gh_cli.parse_rate_limit(bad)


class CoreGhCliTelemetryAndReportingProof(unittest.TestCase):
    def test_usage_row_and_gateway_record_parity(self) -> None:
        pag_argv = ["gh", "api", "--paginate", "repos/acme/app/pulls"]
        row = core_gh_cli.usage_row(
            pag_argv, ts=1234.5678, caller_name="coordq", call_id="abc123def456",
            free="hit", pid=4242, argv0="/usr/local/bin/coordq", cwd="/work",
        )
        self.assertEqual(row, {
            "ts": 1234.568,
            "caller": "coordq",
            "resource": "core",
            "verb": "api",
            "route": "repos/*/*/pulls",
            "call": "abc123def456",
            "pid": 4242,
            "parent_command": "coordq",
            "cwd": "/work",
            "cost": 0,
            "cache": "hit",
            "pages": "unknown",
        })

        shim_row = core_gh_cli.usage_row(
            ["gh", "pr", "view", "5"], ts=100.0, caller_name="fallback_caller", call_id="c1",
            via="shim", env={"COORDINATOR_GH_PARENT_PID": "9876", "COORDINATOR_GH_PARENT_COMMAND": "bash"},
            shim_caller=None,
        )
        self.assertEqual(shim_row["pid"], 9876)
        self.assertEqual(shim_row["parent_command"], "bash")
        self.assertEqual(shim_row["via"], "shim")

        shim_bad_pid = core_gh_cli.usage_row(
            ["gh", "pr", "view", "5"], ts=100.0, caller_name="fallback_caller", call_id="c2",
            via="shim", env={"COORDINATOR_GH_PARENT_PID": "00bad"}, shim_caller=None,
        )
        self.assertIsNone(shim_bad_pid["pid"])
        self.assertEqual(shim_bad_pid["parent_command"], "unknown")

        dash_argv0 = core_gh_cli.usage_row(
            ["gh", "api", "user"], ts=100.0, caller_name="worker", call_id="c3",
            pid=7, argv0="-c",
        )
        self.assertEqual(dash_argv0["parent_command"], "python")
        self.assertNotIn("pages", dash_argv0)

        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "usage.jsonl"
            with patch.object(gh_gateway, "USAGE_LOG", log):
                gh_gateway.record(["gh", "api", "repos/o/r/pulls/1"], count=2, caller_name="tester", free="304")
            written = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(written), 2)
            self.assertEqual(written[0]["caller"], "tester")
            self.assertEqual(written[0]["cost"], 0)
            self.assertEqual(written[0]["cache"], "304")
            self.assertEqual(written[0]["call"], written[1]["call"])

    def test_below_floor_report_usage_rows_and_format_usage_report_parity(self) -> None:
        now = 10_000.0
        lines = [
            "{broken",
            json.dumps({"resource": "core", "ts": now - 10, "caller": "coordq", "cost": 0, "route": "repos/*/*/pulls"}),
            json.dumps({"resource": "core", "ts": now - 4000, "caller": "old_caller", "route": "repos/*/*/pulls"}),
            json.dumps({"resource": "core", "ts": now - 50, "caller": "beta", "call": "c1", "route": "repos/*/*/pulls"}),
            json.dumps({"resource": "core", "ts": now - 40, "caller": "alpha", "call": "c2", "route": "repos/*/*/pulls"}),
            json.dumps({"resource": "core", "ts": now - 30, "caller": "alpha", "call": "c2", "route": "repos/*/*/pulls"}),
            json.dumps({"resource": "core", "ts": now - 20, "caller": "gamma", "route": "repos/*/*/issues", "via": "shim"}),
            json.dumps({"resource": "core", "ts": now - 10, "caller": "delta", "route": "repos/*/*/issues"}),
            json.dumps({"resource": "core", "ts": now - 5, "caller": "bad_bool", "ts_extra": True}),
            json.dumps({"resource": "core", "ts": True, "caller": "bool_ts"}),
        ]

        self.assertEqual(core_gh_cli.below_floor_report({"core": 1600}, lines, limit=1500, now=now), "")
        report_text = core_gh_cli.below_floor_report(
            {"core": 1200, "graphql": 4900}, lines, limit=1500, now=now, unavailable=("gh-usage.jsonl.1",),
        )
        self.assertTrue(report_text.startswith("GitHub callers below the API floor "))
        payload = json.loads(report_text.removeprefix("GitHub callers below the API floor "))
        self.assertEqual(payload["core"]["remaining"], 1200)
        self.assertEqual(payload["core"]["paid_calls"], [["alpha", 2], ["bad_bool", 1], ["beta", 1]])
        self.assertNotIn("graphql", payload)
        self.assertEqual(payload["unreadable_logs"], ["gh-usage.jsonl.1"])

        valid_lines = [
            json.dumps({"ts": now - 100, "caller": "coordq", "resource": "core", "route": "repos/*/*/pulls", "call": "c1"}),
            json.dumps({"ts": now - 99, "caller": "coordq", "resource": "core", "route": "repos/*/*/pulls", "call": "c1"}),
            json.dumps({"ts": now - 90, "caller": "coordq", "resource": "core", "route": "repos/*/*/pulls", "cost": 0}),
            json.dumps({"ts": now - 80, "caller": "lane", "resource": "search", "route": "search/issues", "via": "shim"}),
            json.dumps({"ts": now - 7200, "caller": "stale", "resource": "core", "route": "old"}),
        ]
        by_caller = core_gh_cli.usage_rows([(), valid_lines], 1.0, now=now, by="caller", format_hour=lambda _ts: "2026-12-06 06:00")
        self.assertEqual([k for k, _ in by_caller], [("2026-12-06 06:00", "coordq"), ("2026-12-06 06:00", "lane")])
        coordq_cell = dict(by_caller)[("2026-12-06 06:00", "coordq")]
        self.assertEqual((len(coordq_cell["calls"]), coordq_cell["pages"], coordq_cell["free"]), (1, 2, 1))
        lane_cell = dict(by_caller)[("2026-12-06 06:00", "lane")]
        self.assertEqual(lane_cell["calls"], {"1:3": ("other", True)})

        by_route = core_gh_cli.usage_rows([(), valid_lines], 1.0, now=now, by="route", format_hour=lambda _ts: "2026-12-06 06:00")
        self.assertEqual(len(by_route), 2)
        caller_table = core_gh_cli.format_usage_report(by_caller, by="caller")
        self.assertIn("via shim (bypassed the gateway)", caller_table)
        self.assertIn("coordq", caller_table)
        route_table = core_gh_cli.format_usage_report(by_route, by="route")
        self.assertIn("repos/*/*/pulls", route_table)
        self.assertIn("search/issues", route_table)

        # End-to-end gh_gateway.below_floor_report, usage_rows, and usage_report with rotated .1 file.
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "gh-usage.jsonl"
            rotated = log.with_suffix(log.suffix + ".1")
            rotated.write_text(valid_lines[0] + "\n", encoding="utf-8")
            log.write_text("\n".join(valid_lines[1:]) + "\n", encoding="utf-8")
            with patch.object(gh_gateway, "USAGE_LOG", log), patch.object(gh_gateway, "floor", return_value=1500):
                gw_report = gh_gateway.below_floor_report({"core": 1000}, now=now)
                self.assertIn("coordq", gw_report)
                self.assertEqual(gh_gateway.below_floor_report({"core": 2000}, now=now), "")

                gw_rows = gh_gateway.usage_rows(1.0, now=now, by="route")
                self.assertEqual({k[0]: (len(c["calls"]), c["free"]) for k, c in gw_rows},
                                 {"repos/*/*/pulls": (1, 1), "search/issues": (1, 0)})
                with patch.object(gh_gateway, "usage_rows", return_value=gw_rows):
                    self.assertEqual(gh_gateway.usage_report(1.0, by="route"),
                                     core_gh_cli.format_usage_report(gw_rows, by="route"))


if __name__ == "__main__":
    unittest.main()
