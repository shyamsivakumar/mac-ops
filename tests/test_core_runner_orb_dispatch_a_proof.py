from __future__ import annotations

import ast
import hashlib
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
BIN_DIR = str(ROOT / "coordinator/bin")
if BIN_DIR not in sys.path:
    sys.path.insert(0, BIN_DIR)

from coordinator.bin import core_runner, orb_dispatch  # noqa: E402
from scripts import design_matrix, part_map_check  # noqa: E402
from tests import case_core_names_no_backend  # noqa: E402

SLICE_A_SYMBOLS = (
    "TRUTHY_VALUES",
    "RUNNER_JOB_RE",
    "VERDICT_LINE_RE",
    "RATE_LIMIT_RE",
    "QUOTA_REFUSAL_RE",
    "DEFINITE_LAUNCH_REFUSAL_RE",
    "env_flag_enabled",
    "placement_provider",
    "is_runner_job",
    "job_tag",
    "select_kind_model",
    "build_executor_launch_args",
    "parse_quota_reset",
    "format_launch_errors",
    "classify_export_stderr",
    "classify_executor_exit",
    "final_text",
    "classify_transcript_text",
    "parse_verdict_lines",
    "build_launch_refusal",
    "matches_refusal_row",
)
STRICT_BACKEND_RE = re.compile(r"(?i)\b(?:amp|t3|claude|codex|orb|pi|t3mcp|threadId)\b")
VALID_JOB = "runner:" + "a" * 64
VALID_SHA = "b" * 40


class CoreRunnerOrbDispatchAPurityAndDelegationProof(unittest.TestCase):
    def test_reexports_and_delegation_surface(self) -> None:
        for name in SLICE_A_SYMBOLS:
            with self.subTest(symbol=name):
                self.assertTrue(hasattr(core_runner, name), f"core_runner missing {name}")

        self.assertIs(orb_dispatch.VERDICT_LINE, core_runner.VERDICT_LINE_RE)
        self.assertIs(orb_dispatch.RATE_LIMIT, core_runner.RATE_LIMIT_RE)
        self.assertIs(orb_dispatch.QUOTA_REFUSAL, core_runner.QUOTA_REFUSAL_RE)
        self.assertIs(orb_dispatch.DEFINITE_LAUNCH_REFUSAL, core_runner.DEFINITE_LAUNCH_REFUSAL_RE)
        self.assertIs(orb_dispatch.job_tag, core_runner.job_tag)
        self.assertIs(orb_dispatch.parse_quota_reset, core_runner.parse_quota_reset)
        self.assertIs(orb_dispatch.final_text, core_runner.final_text)
        self.assertIs(orb_dispatch.is_runner_job, core_runner.is_runner_job)

        self.assertIsInstance(orb_dispatch.TRUTHY, set)
        self.assertIsInstance(orb_dispatch.FALSY, set)
        self.assertEqual(orb_dispatch.TRUTHY, set(core_runner.TRUTHY_VALUES))
        self.assertEqual(orb_dispatch.FALSY, set(core_runner.OFF_VALUES))

        tree = ast.parse((ROOT / "coordinator/bin/orb_dispatch.py").read_text(encoding="utf-8"))
        local_defs = {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        for alias_name in ("parse_quota_reset", "final_text", "is_runner_job", "job_tag"):
            self.assertNotIn(alias_name, local_defs)

    def test_tier0_purity_design_matrix_and_part_map(self) -> None:
        source = (ROOT / "coordinator/bin/core_runner.py").read_text(encoding="utf-8")
        self.assertIsNone(STRICT_BACKEND_RE.search(source))
        self.assertIsNone(case_core_names_no_backend.BACKEND.search(source))
        self.assertEqual(case_core_names_no_backend.added_backend_names(ROOT), [])
        for writer_name in design_matrix.WRITE_CALLS:
            self.assertNotIn(writer_name, source)

        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/bin/orb_dispatch.py"), Path("coordinator/bin/core_runner.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/bin/orb_dispatch.py -> coordinator/bin/core_runner.py", findings)
        self.assertEqual(part_map_check.main([]), 0)

    def test_package_script_and_direct_loader_import_parity(self) -> None:
        clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}

        pkg_probe = (
            "from coordinator.bin import core_runner, orb_dispatch; "
            "assert orb_dispatch.core_runner is core_runner; "
            "assert orb_dispatch.parse_quota_reset is core_runner.parse_quota_reset; "
            "assert orb_dispatch.final_text is core_runner.final_text; "
            "assert orb_dispatch.is_runner_job is core_runner.is_runner_job; "
            "print('pkg-ok')"
        )
        res_pkg = subprocess.run(
            [sys.executable, "-B", "-c", pkg_probe],
            cwd=str(ROOT), env=clean_env, capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
        )
        self.assertEqual(res_pkg.returncode, 0, res_pkg.stderr)
        self.assertEqual(res_pkg.stdout.strip(), "pkg-ok")

        script_env = {**clean_env, "PYTHONPATH": BIN_DIR}
        script_probe = (
            "import core_runner, orb_dispatch; "
            "assert orb_dispatch.core_runner is core_runner; "
            "assert orb_dispatch.job_tag is core_runner.job_tag; "
            "assert orb_dispatch.RATE_LIMIT is core_runner.RATE_LIMIT_RE; "
            "print('script-ok')"
        )
        res_script = subprocess.run(
            [sys.executable, "-B", "-c", script_probe],
            cwd=BIN_DIR, env=script_env, capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
        )
        self.assertEqual(res_script.returncode, 0, res_script.stderr)
        self.assertEqual(res_script.stdout.strip(), "script-ok")

        direct_probe = (
            "import importlib.util; "
            f"spec = importlib.util.spec_from_file_location('od_direct', {str(ROOT / 'coordinator/bin/orb_dispatch.py')!r}); "
            "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); "
            "import core_runner; "
            "assert mod.core_runner is core_runner; "
            "assert mod.parse_quota_reset is core_runner.parse_quota_reset; "
            "print('direct-ok')"
        )
        res_direct = subprocess.run(
            [sys.executable, "-B", "-c", direct_probe],
            cwd=str(ROOT), env=clean_env, capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
        )
        self.assertEqual(res_direct.returncode, 0, res_direct.stderr)
        self.assertEqual(res_direct.stdout.strip(), "direct-ok")

        loader = importlib.machinery.SourceFileLoader(
            "orb_dispatch_slice_a_loader", str(ROOT / "coordinator/bin/orb_dispatch.py")
        )
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        loaded = importlib.util.module_from_spec(spec)
        loader.exec_module(loaded)
        self.assertEqual(loaded.VERDICT_LINE.pattern, core_runner.VERDICT_LINE_RE.pattern)
        self.assertTrue(callable(loaded.parse_quota_reset))


class CoreRunnerEnvConfigAndCommandShapingProof(unittest.TestCase):
    def test_env_flag_placement_runner_job_and_model_selection(self) -> None:
        self.assertFalse(core_runner.env_flag_enabled("FLAG_X", {}, default=False))
        self.assertTrue(core_runner.env_flag_enabled("FLAG_X", {"FLAG_X": " YES "}, default=False))
        self.assertTrue(core_runner.env_flag_enabled("FLAG_X", {}, default=True))
        self.assertFalse(core_runner.env_flag_enabled("FLAG_X", {"FLAG_X": " Off "}, default=True))
        self.assertFalse(orb_dispatch.enabled({}))
        self.assertTrue(orb_dispatch.enabled({"ORB_DISPATCH": "true"}))
        self.assertTrue(orb_dispatch.launch_recovery_on({}))
        self.assertFalse(orb_dispatch.launch_recovery_on({"ORB_LAUNCH_RECOVERY": "0"}))

        self.assertEqual(core_runner.placement_provider(None, "p", "fallback"), "fallback")
        self.assertEqual(core_runner.placement_provider({"placement": {"providers": {"p": "  custom  "}}}, "p", "fallback"), "custom")
        self.assertEqual(core_runner.placement_provider({"placement": {"providers": {"p": "   "}}}, "p", "fallback"), "fallback")
        self.assertEqual(orb_dispatch.overflow_provider({}), "amp")
        self.assertEqual(orb_dispatch.overflow_provider({"placement": {"providers": {"amp": "pool-2"}}}), "pool-2")

        self.assertTrue(core_runner.is_runner_job(VALID_JOB))
        self.assertEqual(core_runner.job_tag(VALID_JOB), "req:" + "a" * 12)
        for bad in (None, "", "runner:short", "runner:" + "A" * 64, "other:" + "a" * 64):
            self.assertFalse(core_runner.is_runner_job(bad))
            self.assertIsNone(core_runner.job_tag(bad))

        self.assertEqual(core_runner.select_kind_model("review", build_model="b", gate_model="g", preread_model="p"), "g")
        self.assertEqual(core_runner.select_kind_model(" GATE ", build_model="b", gate_model="g", preread_model="p"), "g")
        self.assertEqual(core_runner.select_kind_model("pre-check", build_model="b", gate_model="g", preread_model="p"), "p")
        self.assertEqual(core_runner.select_kind_model("preread", build_model="b", gate_model="g", preread_model="p"), "p")
        self.assertEqual(core_runner.select_kind_model(None, build_model="b", gate_model="g", preread_model="p"), "b")

    def test_executor_launch_arg_builder(self) -> None:
        argv, err, mode = core_runner.build_executor_launch_args(
            "run brief", "m/1", default_executor="pool", title_tag="req:123456789012"
        )
        self.assertEqual((err, mode), (None, "default"))
        self.assertEqual(argv, ["--executor", "pool", "--model", "m/1", "--title", "req:123456789012", "-x", "run brief"])

        argv_ios, err_ios, mode_ios = core_runner.build_executor_launch_args(
            "build", "m/1", default_executor="pool", platform="ios", repo="owner/ios-app",
            runner="m1", runner_dir="/Users/dev/ios-app", use_runner_settings=True, title_tag="req:ignored",
        )
        self.assertEqual((err_ios, mode_ios), (None, "runner"))
        self.assertEqual(argv_ios, ["--executor", "runner:m1", "--runner-dir", "/Users/dev/ios-app", "--model", "m/1", "-x", "build"])

        for bad_kwargs in (
            dict(runner="m2", runner_dir="/Users/dev/ios-app", repo="owner/ios-app"),
            dict(runner="m1", runner_dir="relative/ios-app", repo="owner/ios-app"),
            dict(runner="m1", runner_dir="/Users/dev/../ios-app", repo="owner/ios-app"),
            dict(runner="m1", runner_dir="/Users/dev/other-app", repo="owner/ios-app"),
            dict(runner="m1", runner_dir="/Users/dev/ios-app\n", repo="owner/ios-app"),
            dict(runner="m1", runner_dir="/Users/dev/ios-app", repo=None),
        ):
            with self.subTest(bad_kwargs=bad_kwargs):
                bad_argv, bad_err, bad_mode = core_runner.build_executor_launch_args(
                    "build", "m/1", default_executor="pool", platform="ios", use_runner_settings=True, **bad_kwargs
                )
                self.assertEqual((bad_argv, bad_err, bad_mode), ([], "ios_runner_invalid", "runner"))

        argv_prov, err_prov, mode_prov = core_runner.build_executor_launch_args(
            "build", "m/1", default_executor="pool", platform="ios", provider="self-host.1",
            provider_flags=("--exec-flag", "--prov-flag"), title_tag="req:ignored",
        )
        self.assertEqual((err_prov, mode_prov), (None, "provider"))
        self.assertEqual(argv_prov, ["--executor", "pool", "--model", "m/1", "--exec-flag", "--prov-flag", "self-host.1", "-x", "build"])

        for bad_provider in (None, "", "builtin", "BuiltIn", "aop_hosted", "AOP_1", "-bad", "bad space"):
            with self.subTest(bad_provider=bad_provider):
                bad_argv, bad_err, bad_mode = core_runner.build_executor_launch_args(
                    "build", "m/1", default_executor="pool", platform="ios", provider=bad_provider
                )
                self.assertEqual((bad_argv, bad_err, bad_mode), ([], "ios_provider_invalid", "provider"))


class CoreRunnerQuotaRefusalAndErrorParsingProof(unittest.TestCase):
    def test_parse_quota_reset_iso_clock_retry_and_invalid_inputs(self) -> None:
        now = 1_700_000_000.0
        self.assertGreater(core_runner.parse_quota_reset("resets on 2030-01-02", now=now) or 0, now)
        self.assertGreater(core_runner.parse_quota_reset("resets at 2030-01-02T03:04:05.123Z", now=now) or 0, now)
        self.assertGreater(core_runner.parse_quota_reset("resets at 2030-01-02 03:04:05+02:00", now=now) or 0, now)
        self.assertIsNone(core_runner.parse_quota_reset("resets at 2020-01-02T00:00:00Z", now=now))
        self.assertIsNone(core_runner.parse_quota_reset("resets at 2030-01-02T03:04:05", now=now))
        self.assertIsNone(core_runner.parse_quota_reset("resets on 2030-02-30", now=now))

        midnight = 1_700_006_400.0  # 2023-11-15T00:00:00Z
        self.assertEqual(core_runner.parse_quota_reset("resets at 02:30 UTC", now=midnight), midnight + 9000)
        self.assertEqual(core_runner.parse_quota_reset("resets at 00:00 UTC", now=midnight), midnight + 86400)
        self.assertEqual(core_runner.parse_quota_reset("requested 45s retry delay", now=now), now + 45)
        self.assertIsNone(core_runner.parse_quota_reset("requested 0s retry delay", now=now))
        self.assertIsNone(core_runner.parse_quota_reset(None, now=now))

    def test_format_launch_errors(self) -> None:
        self.assertEqual(core_runner.format_launch_errors([]), "launch exited 1")
        self.assertEqual(core_runner.format_launch_errors([], empty_message="custom empty"), "custom empty")
        self.assertEqual(core_runner.format_launch_errors([("v/m1", "x" * 20)], max_len=10), "x" * 10)
        self.assertEqual(
            core_runner.format_launch_errors([("v/m1", "exec exited 1: bad model"), ("v/m2", "exec exited 1: bad model")]),
            "exec exited 1 (m1, m2): bad model",
        )
        mixed = core_runner.format_launch_errors(
            [("v/m1", "exec exited 1: err-a"), ("v/m2", "exec exited 2: err-b")],
            mixed_head="mixed",
        )
        self.assertTrue(mixed.startswith("mixed: "))
        self.assertIn("err-a", mixed)
        self.assertIn("err-b", mixed)

    def test_classify_export_and_executor_exit(self) -> None:
        self.assertEqual(core_runner.classify_export_stderr("Too Many Full Reads"), "read_throttled")
        self.assertEqual(
            core_runner.classify_export_stderr("Error: thread https://host/t/ID-9 does not exist.", "ID-9", url_prefix="https://host/t/"),
            "not_found",
        )
        self.assertIsNone(core_runner.classify_export_stderr("other failure", "ID-9"))

        kind, msg, reset = core_runner.classify_executor_exit(
            1, ["--executor", "pool"], recovery_on=True, has_thread_ref=False,
            scrub_lines=["Error: monthly limit reached; requested 30s retry delay"], prefix="tool",
            reset_parser=lambda _: 999.0,
        )
        self.assertEqual((kind, reset), ("quota", 999.0))
        self.assertTrue(msg.startswith("tool --executor exited 1: Error: monthly limit"))

        self.assertEqual(
            core_runner.classify_executor_exit(1, ["--executor", "pool"], recovery_on=False, has_thread_ref=False, scrub_lines=["Error: monthly limit"]),
            ("launch_refused", "executor --executor exited 1", None),
        )
        self.assertEqual(
            core_runner.classify_executor_exit(1, ["--executor", "pool"], recovery_on=True, has_thread_ref=False, scrub_lines=["Error: connection reset"])[0],
            "error",
        )
        self.assertEqual(
            core_runner.classify_executor_exit(1, ["--executor", "runner:m1"], recovery_on=True, has_thread_ref=False, scrub_lines=["Error: unknown model"])[0],
            "error",
        )
        self.assertEqual(
            core_runner.classify_executor_exit(1, ["--executor", "runner:m1"], recovery_on=True, has_thread_ref=False, scrub_lines=["429 rate limit exceeded"])[0],
            "rate_limit",
        )
        self.assertEqual(
            core_runner.classify_executor_exit(1, ["--executor", "pool"], recovery_on=True, has_thread_ref=False, scrub_lines=["Error: invalid api key"])[0],
            "launch_refused",
        )
        self.assertEqual(
            core_runner.classify_executor_exit(1, ["--executor", "pool"], recovery_on=True, has_thread_ref=True, scrub_lines=["Error: invalid api key"])[0],
            "error",
        )

    def test_build_launch_refusal_and_matches_refusal_row(self) -> None:
        req = f"gate:owner/repo#9:{VALID_SHA}:attempt1"
        job = {
            "clientRequestId": req,
            "modelSelection": {"instanceId": "prov", "model": "m-1"},
            "workspaceStrategy": {"baseRef": VALID_SHA},
        }
        parsed_fields = {"kind": "gate", "repo": "owner/repo", "ticket": 9, "pr": 9, "head": None}

        rec = core_runner.build_launch_refusal(
            job, "raw", 100.0,
            lambda _r, _n: ({"error": {"message": "requested 60s retry delay", "code": "insufficient_quota"}}, 402, None),
            lambda _req: parsed_fields,
        )
        assert rec is not None
        expected_hash = hashlib.sha256(json.dumps([req, "prov", "m-1"]).encode()).hexdigest()[:24]
        expected_job_id = f"gate:owner/repo#9:{VALID_SHA}:refused-{expected_hash}"
        self.assertEqual(rec["head"], VALID_SHA)
        self.assertEqual(rec["data"]["job_id"], expected_job_id)
        self.assertEqual(rec["data"]["kind"], "quota_or_billing")
        self.assertEqual(rec["data"]["reset"], 160.0)

        self.assertTrue(core_runner.matches_refusal_row(
            {"event": "job_ended", "head": VALID_SHA, "data": {"job_id": expected_job_id, "outcome": "refused"}},
            VALID_SHA, expected_job_id,
        ))
        self.assertFalse(core_runner.matches_refusal_row(
            {"event": "job_ended", "head": VALID_SHA, "data": {"job_id": expected_job_id, "outcome": "completed"}},
            VALID_SHA, expected_job_id,
        ))

        self.assertIsNone(core_runner.build_launch_refusal(
            job, "raw", 100.0,
            lambda _r, _n: ({"error": {"message": "bad request"}}, 400, None),
            lambda _req: parsed_fields,
        ))
        self.assertIsNone(core_runner.build_launch_refusal(
            {"clientRequestId": req, "modelSelection": "not-a-dict"}, "raw", 100.0,
            lambda _r, _n: ({}, 429, None),
            lambda _req: parsed_fields,
        ))
        rl = core_runner.build_launch_refusal(
            job, "raw", 100.0,
            lambda _r, _n: ({"error": "429 rate limit exceeded"}, 429, 250.0),
            lambda _req: {**parsed_fields, "kind": "build"},
        )
        assert rl is not None
        self.assertEqual(rl["data"]["kind"], "rate_limit")
        self.assertEqual(rl["data"]["reset"], 250.0)
        self.assertTrue(rl["data"]["job_id"].startswith(f"{req}:refused-"))


class CoreRunnerResultNormalizationAndSeamsProof(unittest.TestCase):
    def test_final_text_transcript_and_verdict(self) -> None:
        self.assertEqual(core_runner.final_text(None), "")
        self.assertEqual(core_runner.final_text({"messages": [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]}), "")
        self.assertEqual(core_runner.final_text({"messages": [{"role": "assistant", "content": [{"type": "text", "text": "a"}, {"type": "tool_use"}]}]}), "")
        self.assertEqual(core_runner.final_text({"messages": [{"role": "assistant", "content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}]}), "a\nb")

        self.assertEqual(core_runner.classify_transcript_text(""), ("ok", {"state": "running", "text": ""}, None))
        self.assertEqual(core_runner.classify_transcript_text("all good"), ("ok", {"state": "done", "text": "all good"}, None))
        self.assertEqual(core_runner.classify_transcript_text("Error: boom"), ("ok", {"state": "failed", "text": "Error: boom"}, None))
        self.assertEqual(core_runner.classify_transcript_text("429 Too Many Requests")[0], "rate_limited")

        verdicts = core_runner.parse_verdict_lines("PROVIDES: PASS a\nCHECK: FAIL b\nVERDICT: FAIL")
        self.assertEqual(verdicts, {"provides": "PROVIDES: PASS a", "check": "CHECK: FAIL b", "verdict": "VERDICT: FAIL"})
        self.assertEqual(core_runner.parse_verdict_lines(None), {})

    def test_orb_dispatch_monkeypatch_seams_remain_intact(self) -> None:
        with patch.object(orb_dispatch, "BUILD_MODELS", ("custom/build",)), \
                patch.object(orb_dispatch, "GATE_MODEL", "custom/gate"), \
                patch.object(orb_dispatch, "PREREAD_MODEL", "custom/pre"):
            self.assertEqual(orb_dispatch.model_for("build"), "custom/build")
            self.assertEqual(orb_dispatch.model_for("gate"), "custom/gate")
            self.assertEqual(orb_dispatch.model_for("preread"), "custom/pre")

        with patch.object(orb_dispatch, "VERDICT_LINE", re.compile(r"(?m)^CUSTOM:\s*OK$")):
            self.assertEqual(orb_dispatch.verdict("CUSTOM: OK"), {"custom": "CUSTOM: OK"})

        with patch.object(orb_dispatch, "RATE_LIMIT", re.compile(r"CUSTOM_LIMIT")), \
                patch.object(orb_dispatch, "_run", return_value=json.dumps({"messages": [{"role": "assistant", "content": [{"type": "text", "text": "CUSTOM_LIMIT"}]}]})):
            with self.assertRaises(orb_dispatch.RateLimited):
                orb_dispatch.transcript("T-1")

        with patch.dict(os.environ, {"AMP_BIN": "/bin/echo", "ORB_LAUNCH_RECOVERY": "1"}), \
                patch.object(orb_dispatch, "QUOTA_REFUSAL", re.compile(r"CUSTOM_QUOTA")), \
                patch.object(orb_dispatch, "parse_quota_reset", return_value=777.0), \
                patch.object(orb_dispatch.subprocess, "run", return_value=Mock(returncode=1, stdout="", stderr="Error: CUSTOM_QUOTA")):
            with self.assertRaises(orb_dispatch.QuotaRefused) as err:
                orb_dispatch._run(["--executor", "orb", "-x", "go"])
            self.assertEqual(err.exception.reset_at, 777.0)

        with patch.object(orb_dispatch, "_LIST_PAGE_SIZE", 1), \
                patch.object(orb_dispatch, "_LIST_MAX_PAGES", 1), \
                patch.object(orb_dispatch, "_run", return_value="Title Thread URL\nreq:other https://ampcode.com/threads/T-1"):
            with self.assertRaisesRegex(orb_dispatch.OrbError, "truncated"):
                orb_dispatch.find_thread_by_title("req:missing")


if __name__ == "__main__":
    unittest.main()
