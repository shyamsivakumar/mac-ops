from __future__ import annotations

import ast
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coordinator.bin import core_policy, proof_run  # noqa: E402
from scripts import design_matrix, part_map_check  # noqa: E402

SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_C = "c" * 40
BACKEND_RE = re.compile(r"(?i)\b(?:amp|t3|claude|codex|orb|pi|sqlite3?|t3_state_db|verdict_reviewer|threadId)\b")

KEPT_IO_FUNCTIONS = (
    "_resolve",
    "_execute",
    "_checkout",
    "run",
    "_git",
    "test_command",
    "revert_changed_tests",
    "_test_exit",
    "revert_to_red",
    "finding_test_red",
    "main",
)
DELEGATED_HELPERS = (
    "parse_proof_body",
    "classify_proof_run",
    "format_proof_record",
    "proof_test_command",
    "parse_name_status_z",
    "select_changed_proof_tests",
    "build_head_only_outcomes",
    "proof_test_timeout",
    "classify_test_exit",
    "build_revert_overlay",
    "evaluate_revert_tests",
    "validate_finding_test",
    "build_finding_sandbox_argv",
    "classify_finding_test_output",
)


class CorePolicyProofRunADelegationAndPurityProof(unittest.TestCase):
    def test_proof_run_delegates_slice_a_and_deduplicates_ast(self) -> None:
        self.assertIs(proof_run.SHA, core_policy.PROOF_SHA)
        self.assertEqual(proof_run.TIMEOUT, core_policy.PROOF_TIMEOUT)
        self.assertIs(proof_run.PROOF_LINE, core_policy.PROOF_LINE)
        self.assertIs(proof_run.SELFTEST_PATHS, core_policy.SELFTEST_PATHS)
        self.assertIs(proof_run.parse_body, core_policy.parse_proof_body)

        for name in DELEGATED_HELPERS:
            with self.subTest(helper=name):
                self.assertTrue(callable(getattr(core_policy, name)))

        source = (ROOT / "coordinator/bin/proof_run.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        local_defs = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        self.assertNotIn("parse_body", local_defs, "proof_run.py must re-export parse_body, not define it")
        for kept in KEPT_IO_FUNCTIONS:
            self.assertIn(kept, local_defs, f"proof_run.py must keep I/O wrapper {kept}")

        cmd_fn = local_defs["test_command"]
        self.assertEqual(len(cmd_fn.body), 1)
        self.assertIsInstance(cmd_fn.body[0], ast.Return)

        top_imports = {
            alias.name
            for node in tree.body
            if isinstance(node, ast.Import)
            for alias in node.names
        }
        self.assertFalse(top_imports & {"re", "shlex"}, f"unexpected pure imports left in proof_run.py: {top_imports & {'re', 'shlex'}}")

        strings = [
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        ]
        for moved_literal in (
            "unittest.loader._FailedTest",
            "expected path, content and command for one new unittest module",
            "/usr/bin/sandbox-exec",
            "RLIMIT_FSIZE",
            "base_no_tests",
            "base_all_skipped",
            "unsupported_test",
            "overlay_failed",
        ):
            self.assertNotIn(moved_literal, strings, f"proof_run.py must not duplicate moved literal {moved_literal!r}")

    def test_live_delegation_wraps_every_core_policy_helper(self) -> None:
        @contextmanager
        def fake_checkout(repo_dir: str, sha: str):
            with tempfile.TemporaryDirectory() as tmp:
                checkout = Path(tmp) / "checkout"
                (checkout / "tests").mkdir(parents=True)
                tmpdir = Path(tmp) / "tmp"
                tmpdir.mkdir()
                yield str(checkout), {"TMPDIR": str(tmpdir)}

        # 1. run -> classify_proof_run + format_proof_record
        with tempfile.TemporaryDirectory() as tmp:
            record_path = Path(tmp) / "proof.md"
            with patch.object(proof_run, "_resolve", return_value=SHA_A), \
                 patch.object(proof_run, "_checkout", side_effect=fake_checkout), \
                 patch.object(proof_run, "_execute", return_value=(1, "boom: signature", False)), \
                 patch.object(core_policy, "classify_proof_run", wraps=core_policy.classify_proof_run) as mock_cls, \
                 patch.object(core_policy, "format_proof_record", wraps=core_policy.format_proof_record) as mock_fmt:
                res = proof_run.run("red", "/repo", "HEAD", "false", signature="boom", record=str(record_path))
            self.assertEqual(res, {"state": "red", "exit": 1, "matched": True, "ref": SHA_A})
            mock_cls.assert_called_once()
            mock_fmt.assert_called_once()
            self.assertIn(f"## Proof run: red {SHA_A}", record_path.read_text(encoding="utf-8"))

        # 2. test_command -> proof_test_command
        with patch.object(core_policy, "proof_test_command", wraps=core_policy.proof_test_command) as mock_cmd:
            cmd = proof_run.test_command("tests/test_sample.py")
        self.assertIsNotNone(cmd)
        mock_cmd.assert_called_once()

        # 3. _test_exit -> proof_test_timeout + classify_test_exit (normal and OSError)
        with patch.object(proof_run, "_execute", return_value=(0, "Ran 1 test in 0.001s\nOK\n", False)), \
             patch.object(core_policy, "proof_test_timeout", wraps=core_policy.proof_test_timeout) as mock_to, \
             patch.object(core_policy, "classify_test_exit", wraps=core_policy.classify_test_exit) as mock_exit:
            self.assertEqual(proof_run._test_exit("tests/test_sample.py", "cmd", "/c", {}), 0)
        mock_to.assert_called_once()
        mock_exit.assert_called_once()

        with patch.object(proof_run, "_execute", side_effect=OSError("spawn failed")), \
             patch.object(core_policy, "classify_test_exit", wraps=core_policy.classify_test_exit) as mock_exit_err:
            self.assertEqual(proof_run._test_exit("tests/test_sample.py", "cmd", "/c", {}, reverted=True), "base_crash")
        mock_exit_err.assert_called_once()

        # 4. revert_changed_tests (head-only branch) -> validate_full_sha, parse_name_status_z, select_changed_proof_tests, build_head_only_outcomes
        git_replies = [b"", f"{SHA_A}\n".encode(), b"M\0tests/test_only.py\0"]
        with patch.object(proof_run, "_git", side_effect=git_replies), \
             patch.object(proof_run, "_resolve", return_value=SHA_B), \
             patch.object(proof_run, "_checkout", side_effect=fake_checkout), \
             patch.object(proof_run, "_test_exit", return_value=0), \
             patch.object(core_policy, "validate_full_sha", wraps=core_policy.validate_full_sha) as mock_sha, \
             patch.object(core_policy, "parse_name_status_z", wraps=core_policy.parse_name_status_z) as mock_ns, \
             patch.object(core_policy, "select_changed_proof_tests", wraps=core_policy.select_changed_proof_tests) as mock_sel, \
             patch.object(core_policy, "build_head_only_outcomes", wraps=core_policy.build_head_only_outcomes) as mock_ho:
            mb, out = proof_run.revert_changed_tests("/repo", SHA_A, SHA_B)
        self.assertEqual(mb, SHA_A)
        self.assertEqual(out, {"red": [], "green": [], "skipped": [], "head_only": ["tests/test_only.py"]})
        for mock_fn in (mock_sha, mock_ns, mock_sel, mock_ho):
            mock_fn.assert_called_once()

        # 5. revert_to_red -> build_revert_overlay + evaluate_revert_tests (normal + overlay failure)
        with patch.object(proof_run, "_resolve", side_effect=[SHA_A, SHA_B]), \
             patch.object(proof_run, "_checkout", side_effect=fake_checkout), \
             patch.object(proof_run, "_git", side_effect=[b"tests/test_a.py\0", b""]), \
             patch.object(proof_run, "_test_exit", side_effect=[0, 1]), \
             patch.object(core_policy, "build_revert_overlay", wraps=core_policy.build_revert_overlay) as mock_ov, \
             patch.object(core_policy, "evaluate_revert_tests", wraps=core_policy.evaluate_revert_tests) as mock_ev:
            r2r = proof_run.revert_to_red("/repo", SHA_A, SHA_B, ["tests/test_a.py"])
        self.assertEqual(r2r, {"red": ["tests/test_a.py"], "green": [], "skipped": []})
        mock_ov.assert_called_once()
        mock_ev.assert_called_once()

        with patch.object(proof_run, "_resolve", side_effect=[SHA_A, SHA_B]), \
             patch.object(proof_run, "_checkout", side_effect=fake_checkout), \
             patch.object(proof_run, "_git", side_effect=[b"tests/test_a.py\0", subprocess.CalledProcessError(1, ["git"])]), \
             patch.object(core_policy, "evaluate_revert_tests", wraps=core_policy.evaluate_revert_tests) as mock_ev_fail:
            r2r_fail = proof_run.revert_to_red("/repo", SHA_A, SHA_B, ["tests/test_a.py"])
        self.assertEqual(r2r_fail["skip_reasons"], {"tests/test_a.py": "overlay_failed"})
        mock_ev_fail.assert_called_once()

        # 6. finding_test_red -> validate_finding_test, build_finding_sandbox_argv, classify_finding_test_output
        def fake_sandbox_run(argv, **kwargs):
            stream = kwargs["stdout"]
            stream.write(b"Ran 1 test in 0.001s\n\nFAILED (failures=1)\n")
            return SimpleNamespace(returncode=1)

        attachment = {
            "path": "tests/test_sample_finding.py",
            "content": "import unittest\nclass T(unittest.TestCase):\n    def test_x(self): self.fail()\n",
            "command": "python3 -m unittest tests.test_sample_finding",
        }
        with patch.object(proof_run, "_checkout", side_effect=fake_checkout), \
             patch.object(proof_run.subprocess, "run", side_effect=fake_sandbox_run), \
             patch.object(core_policy, "validate_finding_test", wraps=core_policy.validate_finding_test) as mock_val, \
             patch.object(core_policy, "build_finding_sandbox_argv", wraps=core_policy.build_finding_sandbox_argv) as mock_argv, \
             patch.object(core_policy, "classify_finding_test_output", wraps=core_policy.classify_finding_test_output) as mock_cls_out:
            finding_res = proof_run.finding_test_red("/repo", SHA_A, attachment)
        self.assertEqual(finding_res["state"], "red")
        mock_val.assert_called_once()
        mock_argv.assert_called_once()
        mock_cls_out.assert_called_once()

    def test_core_policy_purity_zero_backend_tokens_tier0_and_part_map(self) -> None:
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
            "os", "pathlib", "subprocess", "sqlite3", "fcntl", "urllib", "http", "socket",
            "sys", "tempfile", "shutil", "signal", "proof_run", "coordq", "coord_logs",
        }
        self.assertFalse(imported & forbidden, f"forbidden imports in core_policy: {sorted(imported & forbidden)}")
        coordinator_stems = {p.stem for p in (ROOT / "coordinator").rglob("*") if p.is_file()}
        self.assertFalse(imported & coordinator_stems, f"coordinator imports in core_policy: {sorted(imported & coordinator_stems)}")
        self.assertEqual(BACKEND_RE.findall(source), [], "core_policy.py must contain zero backend strings")

        self.assertEqual(design_matrix.TIER["core_policy"], 0)
        self.assertGreater(design_matrix.TIER["proof_run"], design_matrix.TIER["core_policy"])
        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/bin/proof_run.py"), Path("coordinator/bin/core_policy.py")),
            rows,
        )
        self.assertFalse(
            any(kind == "writer" and path == Path("coordinator/bin/core_policy.py") for kind, path, _ in rows),
            "core_policy.py must never register as a state writer",
        )
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/bin/proof_run.py -> coordinator/bin/core_policy.py", findings)
        self.assertEqual(part_map_check.main([]), 0)

    def test_import_modes_package_flat_and_source_file_loader(self) -> None:
        base_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}

        # 1. Package import
        pkg_probe = (
            "from coordinator.bin import core_policy, proof_run; "
            "assert proof_run.parse_body is core_policy.parse_proof_body; "
            "assert proof_run.SHA is core_policy.PROOF_SHA; "
            "print(proof_run.parse_body('Proof command: `echo ok`')['cmd'])"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", pkg_probe],
            cwd=str(ROOT), env=base_env, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "echo ok")

        # 2. Flat ~/.local/bin/-style directory
        with tempfile.TemporaryDirectory() as tmp:
            flat = Path(tmp) / "bin"
            flat.mkdir()
            shutil.copy2(ROOT / "coordinator/bin/core_policy.py", flat / "core_policy.py")
            shutil.copy2(ROOT / "coordinator/bin/proof_run.py", flat / "proof_run.py")
            flat_env = {**base_env, "PYTHONPATH": str(flat)}
            flat_probe = (
                "import core_policy, proof_run; "
                "assert proof_run.parse_body is core_policy.parse_proof_body; "
                "assert proof_run.SELFTEST_PATHS is core_policy.SELFTEST_PATHS; "
                "print(bool(proof_run.test_command('tests/test_x.py')))"
            )
            res = subprocess.run(
                [sys.executable, "-B", "-c", flat_probe],
                cwd=str(flat), env=flat_env, capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout.strip(), "True")

        # 3. SourceFileLoader with clean sys.path
        pr_path = str(ROOT / "coordinator/bin/proof_run.py")
        loader_probe = (
            "import importlib.machinery; "
            f"mod = importlib.machinery.SourceFileLoader('proof_run_isolated', {pr_path!r}).load_module(); "
            "assert mod.parse_body('Proof command: echo hi')['cmd'] == 'echo hi'; "
            "assert mod.test_command('tests/test_a.py') is not None; "
            "print('loader-ok')"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", loader_probe],
            cwd="/tmp", env=base_env, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "loader-ok")

    def test_proof_run_monkeypatch_seams_preserved(self) -> None:
        with patch.object(proof_run, "TIMEOUT", 42), \
             patch.object(proof_run, "_execute", return_value=(0, "Ran 1 test in 0.001s\nOK\n", False)) as mock_exec:
            self.assertEqual(proof_run._test_exit("tests/test_seam.py", "cmd", "/c", {}), 0)
        self.assertEqual(mock_exec.call_args.kwargs["timeout"], 42)

        custom_selftests = frozenset({"tests/test_custom_selftest.py"})
        with patch.object(proof_run, "SELFTEST_PATHS", custom_selftests), \
             patch.object(proof_run, "_execute", return_value=(0, "PASS case\n", False)) as mock_st:
            self.assertEqual(proof_run._test_exit("tests/test_custom_selftest.py", "cmd", "/c", {}), 0)
        self.assertEqual(mock_st.call_args.kwargs["timeout"], 180)


class CorePolicyProofRunABehaviorProof(unittest.TestCase):
    def test_parse_proof_body_inline_fenced_multiline_meta_and_errors(self) -> None:
        inline = core_policy.parse_proof_body(
            "1. Proof command: `pytest -q`\n"
            "Expected on main: fail with exit 1\n"
            "Expected on the head: pass with exit 0\n"
            "Expected red signature: AssertionError: expected 2\n"
        )
        self.assertEqual(inline, {
            "cmd": "pytest -q",
            "expected_main": "fail with exit 1",
            "expected_head": "pass with exit 0",
            "signature": "AssertionError: expected 2",
        })
        self.assertEqual(proof_run.parse_body("1. Proof command: `pytest -q`\n"), {
            "cmd": "pytest -q", "expected_main": None, "expected_head": None, "signature": None,
        })

        fenced = core_policy.parse_proof_body(
            "Intro\n"
            "  PROOF COMMAND:\n"
            "```sh\n"
            "echo step1\n"
            "echo step2\n"
            "```\n"
            "Expected red signature:   \n"
            "Expected on main:\n"
            "Expected on the head:\n"
        )
        self.assertEqual(fenced, {
            "cmd": "echo step1\necho step2",
            "expected_main": "",
            "expected_head": "",
            "signature": None,
        })

        # Single backtick is not stripped; space before colon does not match metadata key.
        edge = core_policy.parse_proof_body(
            "Proof command: `\n"
            "Expected on main : ignored\n"
            "Expected on the head: ok\n"
        )
        self.assertEqual(edge["cmd"], "`")
        self.assertIsNone(edge["expected_main"])
        self.assertEqual(edge["expected_head"], "ok")

        # Metadata beyond 6 lines after end of command block is ignored.
        far_meta = core_policy.parse_proof_body(
            "Proof command:\n```\necho hi\n```\n" + "\n" * 6 + "Expected on main: too far\n"
        )
        self.assertIsNone(far_meta["expected_main"])

        for bad in ("No command here", "Proof command:   \n```\n```\n", "Proof command:\nExpected on main: fail\n"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "no proof command"):
                core_policy.parse_proof_body(bad)

    def test_classify_proof_run_and_format_proof_record(self) -> None:
        self.assertEqual(
            core_policy.classify_proof_run("red", SHA_A, 1, "err", False),
            {"state": "red", "exit": 1, "matched": None, "ref": SHA_A},
        )
        self.assertEqual(
            core_policy.classify_proof_run("red", SHA_A, 1, "err: boom", False, "boom"),
            {"state": "red", "exit": 1, "matched": True, "ref": SHA_A},
        )
        self.assertEqual(
            core_policy.classify_proof_run("red", SHA_A, 1, "err: nope", False, "boom"),
            {"state": "unresolved", "exit": 1, "matched": False, "ref": SHA_A},
        )
        self.assertEqual(
            core_policy.classify_proof_run("red", SHA_A, 1, "err", False, ""),
            {"state": "unresolved", "exit": 1, "matched": None, "ref": SHA_A},
        )
        self.assertEqual(
            core_policy.classify_proof_run("red", SHA_A, 0, "boom", False, "boom")["state"],
            "unresolved",
        )
        self.assertEqual(
            core_policy.classify_proof_run("red", SHA_A, 124, "boom", True, "boom")["state"],
            "unresolved",
        )
        self.assertEqual(
            core_policy.classify_proof_run("green", SHA_B, 0, "ok", False),
            {"state": "green", "exit": 0, "matched": None, "ref": SHA_B},
        )
        self.assertEqual(
            core_policy.classify_proof_run("green", SHA_B, 1, "fail", False)["state"],
            "unresolved",
        )
        self.assertEqual(
            core_policy.classify_proof_run("green", SHA_B, 0, "ok", True)["state"],
            "unresolved",
        )

        long_out = "x" * 4500 + "TAIL"
        result = {"state": "green", "exit": 0, "matched": None, "ref": SHA_B}
        block = core_policy.format_proof_record("green", SHA_B, "echo ok", long_out, result)
        self.assertTrue(block.startswith(f"## Proof run: green {SHA_B}\n\n```sh\necho ok\n```\n\n```\n"))
        self.assertIn("x" * 3996 + "TAIL", block)
        self.assertNotIn("x" * 3997 + "TAIL", block)
        self.assertTrue(block.endswith(f"\n```\n\n{json.dumps(result)}\n"))

    def test_proof_test_command_name_status_selection_and_head_only(self) -> None:
        self.assertEqual(
            core_policy.proof_test_command("tests/test_alpha.py", "/opt/my py/python3"),
            "'/opt/my py/python3' -m unittest tests/test_alpha.py",
        )
        self.assertIsNone(core_policy.proof_test_command("tests/sub/test_alpha.py"))
        self.assertIsNone(core_policy.proof_test_command("tests/case_alpha.py"))
        self.assertIsNone(core_policy.proof_test_command("coordinator/bin/proof_run.py"))
        for st_path in core_policy.SELFTEST_PATHS:
            self.assertEqual(
                core_policy.proof_test_command(st_path, "py3"),
                "py3 coordinator/overnight/overnight selftest",
            )
        self.assertEqual(
            core_policy.proof_test_command("custom/selftest.py", "py3", selftest_paths={"custom/selftest.py"}),
            "py3 coordinator/overnight/overnight selftest",
        )

        parsed = core_policy.parse_name_status_z("A\0tests/test_a.py\0M\0docs/x.md\0D\0tests/test_old.py\0")
        self.assertEqual(parsed, {"tests/test_a.py": "A", "docs/x.md": "M", "tests/test_old.py": "D"})
        self.assertEqual(core_policy.parse_name_status_z(""), {})
        self.assertEqual(core_policy.parse_name_status_z("A\0tests/test_a.py\0STRAY\0"), {"tests/test_a.py": "A"})

        tests_ho, is_ho = core_policy.select_changed_proof_tests(
            {"tests/test_a.py": "A", "evidence/f": "M", "README.md": "M", "coordinator/overnight/selftest.py": "M"},
            core_policy.proof_test_command,
        )
        self.assertTrue(is_ho)
        self.assertEqual(set(tests_ho), {"tests/test_a.py", "coordinator/overnight/selftest.py"})

        tests_rt, is_rt_ho = core_policy.select_changed_proof_tests(
            {"tests/test_a.py": "M", "coordinator/bin/core_policy.py": "D"},
            core_policy.proof_test_command,
        )
        self.assertFalse(is_rt_ho)
        self.assertEqual(list(tests_rt), ["tests/test_a.py"])

        tests_none, is_none_ho = core_policy.select_changed_proof_tests(
            {"tests/test_deleted.py": "D", "README.md": "M"},
            core_policy.proof_test_command,
        )
        self.assertFalse(is_none_ho)
        self.assertEqual(tests_none, {})

        self.assertEqual(
            core_policy.build_head_only_outcomes({"tests/test_a.py": 0}),
            {"red": [], "green": [], "skipped": [], "head_only": ["tests/test_a.py"]},
        )
        self.assertEqual(
            core_policy.build_head_only_outcomes({
                "tests/test_ok.py": 0,
                "tests/test_fail.py": 1,
                "tests/test_to.py": "head_timeout",
            }),
            {
                "red": [],
                "green": [],
                "skipped": ["tests/test_fail.py", "tests/test_to.py"],
                "head_only": ["tests/test_ok.py"],
                "skip_reasons": {"tests/test_fail.py": "head_not_green", "tests/test_to.py": "head_timeout"},
            },
        )

    def test_proof_test_timeout_and_classify_test_exit(self) -> None:
        self.assertEqual(core_policy.proof_test_timeout("tests/test_a.py"), 120)
        self.assertEqual(core_policy.proof_test_timeout("tests/test_a.py", default_timeout=45), 45)
        self.assertEqual(core_policy.proof_test_timeout("tests/overnight_selftest_proof.py"), 180)
        self.assertEqual(core_policy.proof_test_timeout("coordinator/overnight/selftest.py"), 180)
        self.assertEqual(core_policy.proof_test_timeout("scripts/check.py"), 180)

        # Timeouts & abnormal exit codes
        self.assertEqual(core_policy.classify_test_exit("tests/test_a.py", 124, "", True, reverted=False), "head_timeout")
        self.assertEqual(core_policy.classify_test_exit("tests/test_a.py", 124, "", True, reverted=True), "base_timeout")
        self.assertEqual(core_policy.classify_test_exit("tests/test_a.py", None, "", False, reverted=False), "head_not_green")
        self.assertEqual(core_policy.classify_test_exit("tests/test_a.py", None, "", False, reverted=True), "base_crash")
        self.assertEqual(core_policy.classify_test_exit("tests/test_a.py", 2, "Ran 1 test in 0.001s", False, reverted=True), "base_crash")

        # Unittest paths
        ok_out = "Ran 2 tests in 0.001s\nOK (skipped=1)\n"
        self.assertEqual(core_policy.classify_test_exit("tests/test_a.py", 0, ok_out, False), 0)
        self.assertEqual(core_policy.classify_test_exit("tests/test_a.py", 1, "Ran 1 test in 0.001s\nFAILED (failures=1)", False, reverted=True), 1)
        self.assertEqual(core_policy.classify_test_exit("tests/test_a.py", 1, "unittest.loader._FailedTest", False, reverted=True), 1)
        self.assertEqual(core_policy.classify_test_exit("tests/test_a.py", 1, "unittest.loader._FailedTest", False, reverted=False), "head_not_green")
        self.assertEqual(core_policy.classify_test_exit("tests/test_a.py", 0, "Ran 0 tests in 0.000s\nOK", False, reverted=True), "base_no_tests")
        self.assertEqual(core_policy.classify_test_exit("tests/test_a.py", 0, "Ran 0 tests in 0.000s\nOK", False, reverted=False), "head_not_green")
        self.assertEqual(core_policy.classify_test_exit("tests/test_a.py", 1, "no summary", False, reverted=True), "base_crash")
        self.assertEqual(core_policy.classify_test_exit("tests/test_a.py", 0, "Ran 2 tests in 0.001s\nOK (skipped=2)", False, reverted=True), "base_all_skipped")
        self.assertEqual(core_policy.classify_test_exit("tests/test_a.py", 0, "Ran 2 tests in 0.001s\nOK (skipped=2)", False, reverted=False), "head_not_green")

        # Selftest paths
        st = "tests/overnight_selftest_proof.py"
        self.assertEqual(core_policy.classify_test_exit(st, 0, "PASS case_one\n", False), 0)
        self.assertEqual(core_policy.classify_test_exit(st, 1, "FAIL case_one\n", False, reverted=True), 1)
        for err in ("ImportError: missing", "ModuleNotFoundError: nope", "AttributeError: gone"):
            self.assertEqual(core_policy.classify_test_exit(st, 1, err, False, reverted=True), 1)
            self.assertEqual(core_policy.classify_test_exit(st, 1, err, False, reverted=False), "head_not_green")
        self.assertEqual(core_policy.classify_test_exit(st, 1, "RuntimeError: boom", False, reverted=True), "base_crash")

    def test_build_revert_overlay_and_evaluate_revert_tests(self) -> None:
        overlay = core_policy.build_revert_overlay(
            {"tests/test_b.py": "cmd_b", "tests/skip.py": None, "tests/test_a.py": "cmd_a"},
            "evidence/helper.py\0tests/test_a.py\0\0",
        )
        self.assertEqual(overlay, [
            ":(literal)evidence/helper.py",
            ":(literal)tests/test_a.py",
            ":(literal)tests/test_b.py",
        ])

        self.assertEqual(
            core_policy.evaluate_revert_tests({"a": "cmd", "b": None}, overlay_failed=True),
            {"red": [], "green": [], "skipped": ["a", "b"], "skip_reasons": {"a": "overlay_failed", "b": "overlay_failed"}},
        )
        self.assertEqual(
            core_policy.evaluate_revert_tests({}, overlay_failed=True),
            {"red": [], "green": [], "skipped": []},
        )

        # Clean run without skips omits skip_reasons
        seq = iter([0, 1, 0, 0])
        clean = core_policy.evaluate_revert_tests(
            {"tests/test_red.py": "c1", "tests/test_green.py": "c2"},
            lambda _p, _c, _rev: next(seq),
        )
        self.assertEqual(clean, {"red": ["tests/test_red.py"], "green": ["tests/test_green.py"], "skipped": []})

        # Mixed skips: unsupported, head int fail, head string reason, base string reason
        responses = {
            ("tests/test_head_fail.py", False): 1,
            ("tests/test_head_to.py", False): "head_timeout",
            ("tests/test_base_crash.py", False): 0,
            ("tests/test_base_crash.py", True): "base_crash",
            ("tests/test_red.py", False): 0,
            ("tests/test_red.py", True): 1,
        }
        mixed = core_policy.evaluate_revert_tests(
            {
                "tests/unsupported.py": None,
                "tests/test_head_fail.py": "c",
                "tests/test_head_to.py": "c",
                "tests/test_base_crash.py": "c",
                "tests/test_red.py": "c",
            },
            lambda p, _c, rev: responses[(p, rev)],
        )
        self.assertEqual(mixed, {
            "red": ["tests/test_red.py"],
            "green": [],
            "skipped": ["tests/unsupported.py", "tests/test_head_fail.py", "tests/test_head_to.py", "tests/test_base_crash.py"],
            "skip_reasons": {
                "tests/unsupported.py": "unsupported_test",
                "tests/test_head_fail.py": "head_not_green",
                "tests/test_head_to.py": "head_timeout",
                "tests/test_base_crash.py": "base_crash",
            },
        })

        with self.assertRaisesRegex(ValueError, "run_test"):
            core_policy.evaluate_revert_tests({"tests/test_a.py": "c"})

    def test_validate_finding_test_sandbox_argv_and_classify_output(self) -> None:
        good = {
            "path": "tests/test_foo_1.py",
            "content": "import unittest\n",
            "command": "python3 -m unittest tests.test_foo_1",
        }
        self.assertEqual(
            core_policy.validate_finding_test("/repo", SHA_A, good),
            ("tests/test_foo_1.py", "import unittest\n", "tests.test_foo_1"),
        )

        bad_cases = [
            ("/repo", SHA_A, "not-a-dict", "expected path, content and command"),
            ("/repo", SHA_A, {"path": "tests/test_a.py", "content": "x"}, "expected path, content and command"),
            ("/repo", SHA_A, {**good, "path": "../test_a.py"}, "tests/test_*.py"),
            ("/repo", SHA_A, {**good, "path": "tests/sub/test_a.py"}, "tests/test_*.py"),
            ("/repo", SHA_A, {**good, "content": "   \n"}, "at most 16000"),
            ("/repo", SHA_A, {**good, "content": "a" * 16001}, "at most 16000"),
            ("/repo", SHA_A, {**good, "command": "python3 -m unittest wrong"}, "expected python3 -m unittest tests.test_foo_1"),
            ("", SHA_A, good, "full commit SHA"),
            ("/repo", "main", good, "full commit SHA"),
            ("/repo", SHA_A.upper(), good, "full commit SHA"),
        ]
        for repo_dir, head, payload, fragment in bad_cases:
            with self.subTest(head=head, fragment=fragment):
                err = core_policy.validate_finding_test(repo_dir, head, payload)
                self.assertIsInstance(err, dict)
                assert isinstance(err, dict)
                self.assertEqual(err["state"], "error")
                self.assertIn(fragment, err["output"])

        scratch_dir = '/tmp/scratch "dir"'
        argv = core_policy.build_finding_sandbox_argv(
            "/usr/bin/python3", "/base/prefix", scratch_dir, "/tmp/checkout/.git", "tests.test_foo_1",
        )
        self.assertEqual(argv[:2], ["/usr/bin/sandbox-exec", "-p"])
        self.assertEqual(argv[3:], ["/usr/bin/python3", "-I", "-c", core_policy.SANDBOX_RLIMIT_SCRIPT, "-m", "unittest", "tests.test_foo_1"])
        profile = argv[2]
        self.assertIn("(version 1)(deny default)(deny network*)(allow file-read-metadata sysctl-read)", profile)
        self.assertIn('(allow process-exec (literal "/usr/bin/python3"))', profile)
        self.assertIn('(subpath "/base/prefix")', profile)
        for lib in core_policy.SANDBOX_LIBRARIES:
            self.assertIn(f"(subpath {json.dumps(lib)})", profile)
        self.assertIn(f"(subpath {json.dumps(scratch_dir)})", profile)
        self.assertIn('(deny file-write* (literal "/tmp/checkout/.git"))', profile)

        self.assertEqual(
            core_policy.classify_finding_test_output(0, "Ran 1 test in 0.001s\nOK\n"),
            ("green", "Ran 1 test in 0.001s\nOK\n"),
        )
        self.assertEqual(
            core_policy.classify_finding_test_output(1, "Ran 1 test in 0.001s\n\nFAILED (failures=1)\n"),
            ("red", "Ran 1 test in 0.001s\n\nFAILED (failures=1)\n"),
        )
        self.assertEqual(
            core_policy.classify_finding_test_output(1, "Ran 1 test in 0.001s\n\nFAILED (failures=1, errors=1)\n")[0],
            "error",
        )
        self.assertEqual(
            core_policy.classify_finding_test_output(1, "Ran 1 test in 0.001s\n\nFAILED (errors=1)\n")[0],
            "error",
        )
        self.assertEqual(
            core_policy.classify_finding_test_output(0, "Ran 1 test in 0.001s\nOK (skipped=1)\n")[0],
            "error",
        )
        self.assertEqual(
            core_policy.classify_finding_test_output(2, "Ran 1 test in 0.001s\n")[0],
            "error",
        )
        self.assertEqual(
            core_policy.classify_finding_test_output(1, ""),
            ("error", "test exited 1 without output"),
        )


if __name__ == "__main__":
    unittest.main()
