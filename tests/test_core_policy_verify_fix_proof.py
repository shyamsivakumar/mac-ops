from __future__ import annotations

import ast
import importlib.machinery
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
BIN_DIR = str(ROOT / "coordinator/bin")
if BIN_DIR not in sys.path:
    sys.path.insert(0, BIN_DIR)

from coordinator.bin import core_policy, verify_fix
from scripts import design_matrix

BASE_TS = 1795600000.0


def _write_jsonl(path: Path, rows: list[object]) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write((row if isinstance(row, str) else json.dumps(row)) + "\n")


def _row(ts: float, event: str = "close_failed", **data: object) -> dict[str, object]:
    return {"v": 1, "ts": ts, "event": event, "repo": "shyamsivakumar/mac-ops", "data": data}


class CorePolicyVerifyFixDelegationAndPurityProof(unittest.TestCase):
    def test_verify_fix_reexports_and_has_no_local_pure_helper_defs(self) -> None:
        self.assertEqual(verify_fix.FIXED, core_policy.FIXED)
        self.assertEqual(verify_fix.NOT_FIXED, core_policy.NOT_FIXED)
        self.assertEqual(verify_fix.TOO_EARLY, core_policy.TOO_EARLY)
        for name in (
            "REPO_RE",
            "EVENT_RE",
            "SIG_RE",
            "parse_ts",
            "parse_ticket",
            "parse_signature",
            "extract_signature",
            "_lookup",
            "matches",
            "format_reopen_comment",
        ):
            with self.subTest(symbol=name):
                self.assertIs(getattr(verify_fix, name), getattr(core_policy, name))

        tree = ast.parse((ROOT / "coordinator/bin/verify_fix.py").read_text(encoding="utf-8"))
        local_defs = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
        for absorbed in (
            "parse_ts",
            "parse_ticket",
            "parse_signature",
            "extract_signature",
            "_lookup",
            "matches",
            "format_reopen_comment",
        ):
            self.assertNotIn(absorbed, local_defs, f"verify_fix.py must not locally define {absorbed}")

    def test_core_policy_remains_stdlib_only_and_design_matrix_clean(self) -> None:
        tree = ast.parse((ROOT / "coordinator/bin/core_policy.py").read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                if node.module:
                    imported.add(node.module.split(".")[0])
        forbidden = {"os", "pathlib", "subprocess", "journal", "gh_gateway", "verify_fix"}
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

        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/bin/verify_fix.py"), Path("coordinator/bin/core_policy.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/bin/verify_fix.py -> coordinator/bin/core_policy.py", findings)

    def test_verify_fix_wrappers_delegate_to_core_policy_with_journal_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            jdir = Path(tmp) / "journal"
            jdir.mkdir()
            _write_jsonl(
                jdir / "events-2026-11.jsonl",
                [
                    _row(BASE_TS - 24 * 3600, "round_cap"),
                    _row(BASE_TS - 12 * 3600, "round_cap"),
                ],
            )
            with patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(jdir)}):
                with patch.object(core_policy, "read_sources", wraps=core_policy.read_sources) as mock_rs:
                    rows, bad, errors = verify_fix.read_sources()
                mock_rs.assert_called_once_with([str(jdir)])
                self.assertEqual((len(rows), bad, errors), (2, 0, []))

                with patch.object(core_policy, "verify_fix", wraps=core_policy.verify_fix) as mock_vf:
                    res = verify_fix.verify_fix("round_cap", [], BASE_TS, now=BASE_TS + 24 * 3600)
                mock_vf.assert_called_once_with(
                    "round_cap",
                    [],
                    BASE_TS,
                    sources=[str(jdir)],
                    now=BASE_TS + 24 * 3600,
                    window_hours=72.0,
                    min_window_hours=12.0,
                    max_ratio=0.25,
                    loaded=None,
                )
                self.assertEqual(res["verdict"], core_policy.FIXED)

                loaded = (rows, bad, errors)
                with patch.object(core_policy, "verify_fix", wraps=core_policy.verify_fix) as mock_vf_loaded:
                    res_loaded = verify_fix.verify_fix(
                        "round_cap", [], BASE_TS, now=BASE_TS + 24 * 3600, loaded=loaded
                    )
                mock_vf_loaded.assert_called_once_with(
                    "round_cap",
                    [],
                    BASE_TS,
                    sources=None,
                    now=BASE_TS + 24 * 3600,
                    window_hours=72.0,
                    min_window_hours=12.0,
                    max_ratio=0.25,
                    loaded=loaded,
                )
                self.assertEqual(res_loaded["verdict"], core_policy.FIXED)

        calls: list[list[str]] = []

        def fake_runner(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        not_fixed_res = {
            "verdict": core_policy.NOT_FIXED,
            "event": "round_cap",
            "fields": ["check=scope"],
            "window_hours": 72.0,
            "elapsed_hours": 100.0,
            "after_hours": 72.0,
            "before_count": 3,
            "before_rate": 1.0,
            "after_count": 3,
            "after_rate": 1.0,
            "reason": "fault rate did not drop",
            "bad_lines": 1,
        }
        with patch.object(
            core_policy, "format_reopen_comment", wraps=core_policy.format_reopen_comment
        ) as mock_fmt:
            comment = verify_fix.reopen_ticket("shyamsivakumar/mac-ops", 42, not_fixed_res, runner=fake_runner)
        mock_fmt.assert_called_once_with(not_fixed_res)
        self.assertIn("After (72.0h): 3 (1.00/d)", comment)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:5], ["gh", "issue", "reopen", "42", "-R"])

    def test_script_mode_and_source_file_loader_imports(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONPATH"] = BIN_DIR
        probe = (
            "import core_policy, verify_fix; "
            "assert verify_fix.parse_ts is core_policy.parse_ts; "
            "assert verify_fix.parse_signature is core_policy.parse_signature; "
            "assert verify_fix.matches is core_policy.matches; "
            "assert verify_fix.format_reopen_comment is core_policy.format_reopen_comment; "
            "print(verify_fix.FIXED, verify_fix.NOT_FIXED, verify_fix.TOO_EARLY)"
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
        self.assertEqual(result.stdout.strip(), "fixed not fixed too early")

        loader = importlib.machinery.SourceFileLoader(
            "verify_fix_loaded_direct", str(ROOT / "coordinator/bin/verify_fix.py")
        )
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        self.assertEqual(mod.parse_ticket("99"), 99)
        self.assertEqual(mod.parse_signature("round_cap a=1"), ("round_cap", [("a", "=", "1")]))


class CorePolicyVerifyFixBehaviorProof(unittest.TestCase):
    def test_parsing_and_matching_primitives(self) -> None:
        self.assertEqual(core_policy.parse_ts("2026-11-25T10:00:00Z"), core_policy.parse_ts("2026-11-25T10:00:00"))
        self.assertEqual(core_policy.parse_ts(BASE_TS), BASE_TS)
        for bad_ts in (None, True, False, "not-a-ts", float("nan"), float("inf")):
            with self.subTest(bad_ts=bad_ts), self.assertRaises(ValueError):
                core_policy.parse_ts(bad_ts)

        self.assertIsNone(core_policy.parse_ticket(None))
        self.assertEqual(core_policy.parse_ticket(12), 12)
        self.assertEqual(core_policy.parse_ticket("42"), 42)
        for bad_t in (0, -3, True, 12.5, "abc", "0"):
            with self.subTest(bad_t=bad_t), self.assertRaises(ValueError):
                core_policy.parse_ticket(bad_t)

        self.assertEqual(
            core_policy.parse_signature("event=close_failed check=scope msg~='rate limit'"),
            ("close_failed", [("check", "=", "scope"), ("msg", "~=", "rate limit")]),
        )
        self.assertEqual(
            core_policy.extract_signature("## Goal\nFault signature: launch_failed error~=thread_not_found\n"),
            ("launch_failed", [("error", "~=", "thread_not_found")]),
        )
        with self.assertRaises(ValueError):
            core_policy.extract_signature("no signature header here")
        with self.assertRaises(ValueError):
            core_policy.parse_signature("bad!event")
        with self.assertRaises(ValueError):
            core_policy.parse_signature("ok_event =missing_key")

        row = {"event": "close_failed", "data": {"check": "scope", "nested": {"code": 502}}}
        self.assertEqual(core_policy._lookup(row, "check"), "scope")
        self.assertEqual(core_policy._lookup(row, "data.nested.code"), 502)
        self.assertIsNone(core_policy._lookup({"event": "x", "data": []}, "check"))
        self.assertTrue(core_policy.matches(row, "close_failed", [("check", "=", "scope"), ("data.nested.code", "~=", "50")]))
        self.assertTrue(core_policy.matches({"cls": "CONTEXT_OVERFLOW", "src": "session"}, "CONTEXT_OVERFLOW", [("src", "=", "session")]))
        self.assertFalse(core_policy.matches(row, "close_failed", [("check", "=", "other")]))

    def test_verify_fix_verdicts_read_sources_and_format_reopen_comment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jdir = root / "journal[1]"
            jdir.mkdir()
            _write_jsonl(
                jdir / "events-2026-11.jsonl",
                [
                    "{broken json",
                    json.dumps({"event": "round_cap", "ts": True}),
                    *[_row(BASE_TS - (i + 1) * 3600, "round_cap") for i in range(8)],
                    _row(BASE_TS + 10 * 3600, "round_cap"),
                    _row(BASE_TS + 20 * 3600, "round_cap"),
                ],
            )
            single = root / "incidents.jsonl"
            _write_jsonl(single, [_row(BASE_TS - 12 * 3600, "other_evt")])

            rows, bad, errors = core_policy.read_sources([str(jdir) + "/", str(single)])
            self.assertEqual(len(rows), 11)
            self.assertEqual(bad, 2)
            self.assertEqual(errors, [])

            # Exact 0.25 ratio (2/8) over equal 72h windows -> FIXED
            fixed = core_policy.verify_fix("round_cap", [], BASE_TS, sources=[str(jdir)], now=BASE_TS + 172 * 3600)
            self.assertEqual(fixed["verdict"], core_policy.FIXED)
            self.assertEqual(fixed["after_hours"], 72.0)
            self.assertEqual(fixed["bad_lines"], 2)

            # Under min_window_hours -> TOO_EARLY
            early = core_policy.verify_fix("round_cap", [], BASE_TS, sources=[str(jdir)], now=BASE_TS + 2 * 3600)
            self.assertEqual(early["verdict"], core_policy.TOO_EARLY)

            # Missing source -> read error -> TOO_EARLY
            missing = core_policy.verify_fix(
                "round_cap", [], BASE_TS, sources=[str(jdir), str(root / "missing.jsonl")], now=BASE_TS + 72 * 3600
            )
            self.assertEqual(missing["verdict"], core_policy.TOO_EARLY)
            self.assertTrue(missing["read_errors"])

            # Empty source dir -> read error -> TOO_EARLY
            empty = root / "empty"
            empty.mkdir()
            empty_res = core_policy.verify_fix("round_cap", [], BASE_TS, sources=[str(empty)], now=BASE_TS + 72 * 3600)
            self.assertEqual(empty_res["verdict"], core_policy.TOO_EARLY)
            self.assertTrue(empty_res["read_errors"])

        # Pure in-memory loaded= verification (zero filesystem I/O)
        no_baseline = core_policy.verify_fix("round_cap", [], BASE_TS, now=BASE_TS + 24 * 3600, loaded=([], 0, []))
        self.assertEqual(no_baseline["verdict"], core_policy.TOO_EARLY)
        self.assertIn("no baseline events", no_baseline["reason"])

        not_fixed = core_policy.verify_fix(
            "round_cap",
            [("check", "=", "scope")],
            BASE_TS,
            now=BASE_TS + 96 * 3600,
            loaded=(
                [
                    {"ts": BASE_TS - 24 * 3600, "event": "round_cap", "data": {"check": "scope"}},
                    {"ts": BASE_TS + 24 * 3600, "event": "round_cap", "data": {"check": "scope"}},
                ],
                1,
                [],
            ),
        )
        self.assertEqual(not_fixed["verdict"], core_policy.NOT_FIXED)
        comment = core_policy.format_reopen_comment(not_fixed)
        self.assertIn("**not fixed** for `round_cap check=scope`", comment)
        self.assertIn("Before (72.0h): 1 (0.33/d)", comment)
        self.assertIn("After (72.0h): 1 (0.33/d)", comment)
        self.assertIn("unreadable lines skipped: 1", comment)

        # format_reopen_comment guardrails
        with self.assertRaises(ValueError):
            core_policy.format_reopen_comment({**not_fixed, "verdict": core_policy.TOO_EARLY})
        with self.assertRaises(ValueError):
            core_policy.format_reopen_comment({**not_fixed, "before_count": None})
        with self.assertRaises(ValueError):
            core_policy.format_reopen_comment({**not_fixed, "after_count": True})

        # Invalid window/ratio params
        with self.assertRaises(ValueError):
            core_policy.verify_fix("round_cap", [], BASE_TS, window_hours=0, loaded=([], 0, []))
        with self.assertRaises(ValueError):
            core_policy.verify_fix("round_cap", [], BASE_TS, max_ratio=1.5, loaded=([], 0, []))


if __name__ == "__main__":
    unittest.main()
