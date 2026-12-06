from __future__ import annotations

import ast
import asyncio
import hashlib
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
BIN_DIR = str(ROOT / "coordinator/bin")
if BIN_DIR not in sys.path:
    sys.path.insert(0, BIN_DIR)

from coordinator.bin import cli_runner, core_runner  # noqa: E402
from scripts import design_matrix, part_map_check  # noqa: E402
from tests import case_core_names_no_backend  # noqa: E402

SLICE_A_SYMBOLS = (
    "QUOTA",
    "VERDICT_RE",
    "PILOT_DOC_RE",
    "PASS_SUFFIX",
    "sandbox_profile",
    "acp_frame",
    "acp_step",
    "exchange",
    "sanitize_path",
    "workspace_prefix",
    "workspace_git_env",
    "deliver_git_env",
    "is_isolated_home",
    "preflight_guard",
    "classify_process_output",
    "extract_pass_payload",
    "classify_verdict",
    "format_start_result",
    "command_flag_value",
    "runner_branch_name",
    "select_pilot_doc",
    "build_doc_edit_prompt",
    "validate_single_file_patch",
    "validate_staged_doc_change",
    "resolve_builder_outcome",
    "build_pr_create_argv",
)
STRICT_BACKEND_RE = re.compile(r"(?i)\b(?:amp|t3|claude|codex|orb|pi|t3mcp|threadId)\b")


class _FakeStream:
    def __init__(self, lines: list[bytes]) -> None:
        self._lines = list(lines)

    async def readline(self) -> bytes:
        return self._lines.pop(0) if self._lines else b""


class _FakeStdin:
    def __init__(self) -> None:
        self.written: list[bytes] = []

    def write(self, data: bytes) -> None:
        self.written.append(data)

    async def drain(self) -> None:
        return None


class CoreRunnerCliRunnerADelegationAndPurityProof(unittest.TestCase):
    def test_reexports_and_no_local_exchange_in_cli_runner(self) -> None:
        for name in SLICE_A_SYMBOLS:
            with self.subTest(symbol=name):
                self.assertTrue(hasattr(core_runner, name), f"core_runner missing {name}")
        self.assertIs(cli_runner.QUOTA, core_runner.QUOTA)
        self.assertIs(cli_runner.exchange, core_runner.exchange)

        tree = ast.parse((ROOT / "coordinator/bin/cli_runner.py").read_text(encoding="utf-8"))
        local_defs = {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        self.assertNotIn("exchange", local_defs)

    def test_tier0_purity_no_backend_tokens_or_writers(self) -> None:
        source = (ROOT / "coordinator/bin/core_runner.py").read_text(encoding="utf-8")
        self.assertIsNone(STRICT_BACKEND_RE.search(source))
        self.assertIsNone(case_core_names_no_backend.BACKEND.search(source))
        self.assertEqual(case_core_names_no_backend.added_backend_names(ROOT), [])
        for writer_name in design_matrix.WRITE_CALLS:
            self.assertNotIn(writer_name, source)
        self.assertEqual(part_map_check.main([]), 0)

    def test_script_mode_and_source_file_loader_imports(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONPATH"] = BIN_DIR
        probe = (
            "import core_runner, cli_runner; "
            "assert cli_runner.QUOTA is core_runner.QUOTA; "
            "assert cli_runner.exchange is core_runner.exchange; "
            "print(core_runner.runner_branch_name(42, 2))"
        )
        result = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=BIN_DIR,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
            stdin=subprocess.DEVNULL,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "mo42-runner-a2")

        loader = importlib.machinery.SourceFileLoader(
            "cli_runner_slice_a_direct", str(ROOT / "coordinator/bin/cli_runner.py")
        )
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        self.assertEqual(mod.QUOTA.pattern, core_runner.QUOTA.pattern)
        self.assertTrue(callable(mod.exchange))


class CoreRunnerSandboxAndGuardProof(unittest.TestCase):
    def test_sandbox_profile_and_cli_runner_delegation(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cr-sb-") as tmp:
            base = Path(tmp).resolve()
            scratch, home, host = base / "scratch", base / "home", base / "host"
            for d in (scratch, home, host):
                d.mkdir()
            extra_r, extra_w = host / "extra-read", home / ".state"

            argv = core_runner.sandbox_profile(
                scratch, home, extra_read_paths=(extra_r,), extra_write_paths=(extra_w,), host=host,
            )
            self.assertEqual(argv[:2], ["/usr/bin/sandbox-exec", "-p"])
            profile = argv[2]
            self.assertIn(f'(subpath "{host}")', profile)
            self.assertIn(f'(subpath "{extra_r}")', profile)
            self.assertIn(f'(allow file-write* (subpath "{scratch}") (subpath "{extra_w}"))', profile)
            self.assertIn(f'(deny file-write* (subpath "{scratch / "checkout"}"))', profile)

            with patch.object(core_runner, "sandbox_profile", wraps=core_runner.sandbox_profile) as spy:
                cli_argv = cli_runner.sandbox(scratch, home)
            spy.assert_called_once()
            self.assertIn(f'(subpath "{home / ".codex"}")', cli_argv[2])

    def test_path_prefix_env_and_home_guards(self) -> None:
        self.assertEqual(core_runner.sanitize_path("/usr/bin:rel/path::/bin", pathsep=":"), "/usr/bin:/bin")
        self.assertEqual(core_runner.sanitize_path(["/opt/bin", "relative", "/usr/bin"], pathsep=":"), "/opt/bin:/usr/bin")

        job_id = "ticket:owner/repo#7:a1"
        expected_prefix = f"runner-{hashlib.sha256(job_id.encode()).hexdigest()[:16]}-"
        self.assertEqual(core_runner.workspace_prefix(job_id), expected_prefix)

        ws_env = core_runner.workspace_git_env("/tmp/s", exec_path=["/usr/bin", "rel", "/bin"])
        self.assertEqual(
            ws_env,
            {
                "PATH": os.pathsep.join(["/usr/bin", "/bin"]),
                "LANG": "C",
                "HOME": "/tmp/s",
                "TMPDIR": "/tmp/s",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_NOSYSTEM": "1",
            },
        )
        self.assertEqual(
            core_runner.deliver_git_env(Path("/tmp/s/checkout")),
            {"PATH": os.defpath, "HOME": "/tmp/s", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull},
        )

        with tempfile.TemporaryDirectory(prefix="cr-home-") as tmp:
            base = Path(tmp).resolve()
            host_home = base / "real-home" / "user"
            isolated = base / "isolated"
            host_home.mkdir(parents=True)
            isolated.mkdir()

            self.assertTrue(core_runner.is_isolated_home(isolated, require_absolute=True, host_home=host_home))
            self.assertFalse(core_runner.is_isolated_home(None, host_home=host_home))
            self.assertFalse(core_runner.is_isolated_home("", host_home=host_home))
            self.assertFalse(core_runner.is_isolated_home("relative/dir", require_absolute=True, host_home=host_home))
            self.assertFalse(core_runner.is_isolated_home(base / "missing", host_home=host_home))
            self.assertFalse(core_runner.is_isolated_home(host_home, host_home=host_home))
            self.assertFalse(core_runner.is_isolated_home(host_home.parent, host_home=host_home))

            self.assertIsNone(core_runner.preflight_guard(True, isolated, host_home=host_home))
            self.assertEqual(
                core_runner.preflight_guard(False, isolated, host_home=host_home),
                {"outcome": "refused", "kind": "quota_or_billing"},
            )
            self.assertEqual(
                core_runner.preflight_guard("yes", isolated, host_home=host_home),
                {"outcome": "refused", "kind": "quota_or_billing"},
            )
            self.assertEqual(
                core_runner.preflight_guard(True, host_home, host_home=host_home),
                {"outcome": "failed", "reason": "isolated_subscription_home_required"},
            )


class CoreRunnerAcpExchangeProof(unittest.IsolatedAsyncioTestCase):
    def test_acp_frame_and_step(self) -> None:
        framed = core_runner.acp_frame("initialize", {"protocolVersion": 1}, 1)
        self.assertTrue(framed.endswith(b"\n"))
        self.assertEqual(json.loads(framed), {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1}})

        notif = core_runner.acp_frame("session/cancel", {"sessionId": "s1"})
        self.assertNotIn("id", json.loads(notif))

        self.assertEqual(core_runner.acp_step(b'{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":1}}\n', 1), ("reply", {"protocolVersion": 1}))
        self.assertEqual(core_runner.acp_step(b'{"jsonrpc":"2.0","id":2,"error":{"code":-32000}}\n', 2), ("reply", None))
        self.assertEqual(
            core_runner.acp_step(
                b'{"jsonrpc":"2.0","method":"session/update","params":{"update":{"sessionUpdate":"agent_message_chunk","content":{"text":"hi"}}}}\n',
                3,
            ),
            ("chunk", "hi"),
        )
        self.assertEqual(core_runner.acp_step(b'{"jsonrpc":"2.0","method":"session/update","params":{}}\n', 3), ("ignore", None))

    async def test_exchange_end_turn_non_end_turn_quota_errors_and_cancel(self) -> None:
        def make_proc(lines: list[dict[str, object]]) -> SimpleNamespace:
            return SimpleNamespace(
                stdin=_FakeStdin(),
                stdout=_FakeStream([json.dumps(line).encode() + b"\n" for line in lines]),
            )

        ok_proc = make_proc([
            {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": 1}},
            {"jsonrpc": "2.0", "id": 2, "result": {"sessionId": "sess-1"}},
            {"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"sessionUpdate": "agent_message_chunk", "content": {"text": "ok\n"}}}},
            {"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"sessionUpdate": "agent_message_chunk", "content": {"text": "VERDICT: PASS"}}}},
            {"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "end_turn"}},
        ])
        self.assertEqual(await core_runner.exchange(ok_proc, "/work", "check"), "ok\nVERDICT: PASS")

        trunc_proc = make_proc([
            {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": 1}},
            {"jsonrpc": "2.0", "id": 2, "result": {"sessionId": "sess-2"}},
            {"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"sessionUpdate": "agent_message_chunk", "content": {"text": "partial"}}}},
            {"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "max_tokens"}},
        ])
        self.assertEqual(await core_runner.exchange(trunc_proc, "/work", "check"), "")

        refused_proc = make_proc([
            {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": 1}},
            {"jsonrpc": "2.0", "id": 2, "error": {"code": -32000}},
        ])
        self.assertIsNone(await core_runner.exchange(refused_proc, "/work", "check"))

        bad_ver_proc = make_proc([{"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": 2}}])
        with self.assertRaisesRegex(ValueError, "unsupported ACP version"):
            await core_runner.exchange(bad_ver_proc, "/work", "check")

        eof_proc = make_proc([])
        with self.assertRaises(EOFError):
            await core_runner.exchange(eof_proc, "/work", "check")

        gate = asyncio.Event()
        class _BlockingStdout:
            def __init__(self) -> None:
                self._init = [
                    json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": 1}}).encode() + b"\n",
                    json.dumps({"jsonrpc": "2.0", "id": 2, "result": {"sessionId": "sess-cancel"}}).encode() + b"\n",
                ]

            async def readline(self) -> bytes:
                if self._init:
                    return self._init.pop(0)
                gate.set()
                await asyncio.Future()
                return b""

        cancel_proc = SimpleNamespace(stdin=_FakeStdin(), stdout=_BlockingStdout())
        task = asyncio.create_task(core_runner.exchange(cancel_proc, "/work", "check"))
        await asyncio.wait_for(gate.wait(), timeout=2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(json.loads(cancel_proc.stdin.written[-1]), {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "sess-cancel"}})

    async def test_cli_runner_monkeypatch_seams_remain_intact(self) -> None:
        from contextlib import contextmanager

        with tempfile.TemporaryDirectory(prefix="cr-seam-") as tmp:
            base = Path(tmp).resolve()
            home, scratch = base / "home", base / "scratch"
            checkout = scratch / "checkout"
            home.mkdir()
            checkout.mkdir(parents=True)

            @contextmanager
            def fake_checkout():
                yield str(checkout), {"PATH": "/usr/bin:/bin", "TMPDIR": str(scratch)}

            async def fake_spawn(*argv, **kwargs):
                async def communicate(data=None):
                    return (b"", b"custom-throttle-marker")
                return SimpleNamespace(pid=999, returncode=1, communicate=communicate)

            async def fake_exchange(process, cwd, prompt):
                return "VERDICT: PASS"

            runner_non_acp = cli_runner.CliRunner("codex", "/unused", home, included_only=True)
            with patch.object(cli_runner, "QUOTA", re.compile(rb"custom-throttle-marker")), \
                    patch.object(cli_runner.asyncio, "create_subprocess_exec", fake_spawn), \
                    patch.object(cli_runner.os, "killpg"):
                final, evidence = await runner_non_acp._run(fake_checkout(), "check")
            self.assertEqual((final, evidence), (None, {"outcome": "refused", "kind": "quota_or_billing"}))

            runner_acp = cli_runner.CliRunner("pi", "/unused", home, included_only=True)
            with patch.object(cli_runner, "exchange", fake_exchange), \
                    patch.object(cli_runner.asyncio, "create_subprocess_exec", fake_spawn), \
                    patch.object(cli_runner.os, "killpg"):
                final_acp, evidence_acp = await runner_acp._run(fake_checkout(), "check")
            self.assertEqual((final_acp, evidence_acp), ("VERDICT: PASS", {"outcome": "completed", "verdict": "PASS"}))


class CoreRunnerClassifiersAndBuilderHelpersProof(unittest.TestCase):
    def test_process_output_verdict_pass_payload_and_start_result(self) -> None:
        self.assertEqual(core_runner.classify_process_output(0, b"hello\xff", b""), ("hello\ufffd", None))
        self.assertEqual(
            core_runner.classify_process_output(2, b"", b"boom"),
            (None, {"outcome": "failed", "reason": "process_exit", "returncode": 2}),
        )
        self.assertEqual(core_runner.classify_process_output(1, b"", b"Usage Limit exceeded"), (None, None))

        self.assertEqual(core_runner.extract_pass_payload("diff\nVERDICT: PASS\n  "), "diff")
        self.assertEqual(core_runner.extract_pass_payload("\nVERDICT: PASS"), "")
        self.assertIsNone(core_runner.extract_pass_payload("diff\nVERDICT: FAIL"))
        self.assertIsNone(core_runner.extract_pass_payload(None))

        self.assertEqual(core_runner.classify_verdict(None), (None, {"outcome": "refused", "kind": "quota_or_billing"}))
        self.assertEqual(core_runner.classify_verdict("ok\nVERDICT: PASS\n"), ("ok\nVERDICT: PASS\n", {"outcome": "completed", "verdict": "PASS"}))
        self.assertEqual(core_runner.classify_verdict("bad\nVERDICT: FAIL"), ("bad\nVERDICT: FAIL", {"outcome": "completed", "verdict": "FAIL"}))
        self.assertEqual(core_runner.classify_verdict("VERDICT: PASS\ntrailing"), ("VERDICT: PASS\ntrailing", {"outcome": "failed", "reason": "missing_verdict"}))

        self.assertEqual(core_runner.format_start_result("final", {"outcome": "completed"}), (0, "final"))
        self.assertEqual(core_runner.format_start_result(None, {"outcome": "failed", "reason": "x"}), (1, '{"outcome": "failed", "reason": "x"}'))

    def test_pilot_doc_patch_outcome_flag_and_pr_argv_helpers(self) -> None:
        self.assertEqual(core_runner.command_flag_value(["tool", "-m", "demo-model", "-"], "-m"), "demo-model")
        with self.assertRaises(ValueError):
            core_runner.command_flag_value(["tool", "--other"], "-m")

        self.assertEqual(core_runner.select_pilot_doc(["README.md", "docs/sub/guide.md"], checkout="/repo"), "docs/sub/guide.md")
        for args in (
            (["README.md"], None, "/repo"),
            (["docs/a.md", "docs/b.md"], None, "/repo"),
            (["docs/a.md"], "stack-1", "/repo"),
            (["docs/a.md"], None, ""),
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                core_runner.select_pilot_doc(args[0], stacked_on=args[1], checkout=args[2])

        self.assertEqual(core_runner.runner_branch_name(12, 3), "mo12-runner-a3")

        with tempfile.TemporaryDirectory(prefix="cr-doc-") as tmp:
            cwd = Path(tmp).resolve()
            (cwd / "docs").mkdir()
            doc = cwd / "docs/note.md"
            doc.write_text("hello\n", encoding="utf-8")
            prompt = core_runner.build_doc_edit_prompt(cwd, "docs/note.md", "Fix typo.")
            self.assertIn("Fix typo.", prompt)
            self.assertIn("Edit only docs/note.md.", prompt)
            self.assertTrue(prompt.endswith("hello\n"))

            with self.assertRaises(ValueError):
                core_runner.build_doc_edit_prompt(cwd, "docs/note.md", "Fix", max_bytes=3)
            link = cwd / "docs/link.md"
            link.symlink_to(doc)
            with self.assertRaises(ValueError):
                core_runner.build_doc_edit_prompt(cwd, "docs/link.md", "Fix")

        core_runner.validate_single_file_patch("diff --git a/docs/note.md b/docs/note.md\n--- a/docs/note.md\n", "docs/note.md")
        with self.assertRaises(ValueError):
            core_runner.validate_single_file_patch("diff --git a/other.md b/other.md\n", "docs/note.md")
        with self.assertRaises(ValueError):
            core_runner.validate_single_file_patch("diff --git a/docs/note.md b/docs/note.md\n" + "x" * 20, "docs/note.md", max_bytes=10)

        core_runner.validate_staged_doc_change("M\tdocs/note.md", "100644 abc 0\tdocs/note.md", "docs/note.md")
        for status, stage in (
            ("A\tdocs/note.md", "100644 abc 0\tdocs/note.md"),
            ("M\tdocs/note.md\nM\tother.md", "100644 abc 0\tdocs/note.md"),
            ("M\tdocs/note.md", "100755 abc 0\tdocs/note.md"),
        ):
            with self.subTest(status=status, stage=stage), self.assertRaises(ValueError):
                core_runner.validate_staged_doc_change(status, stage, "docs/note.md")

        self.assertEqual(core_runner.resolve_builder_outcome("abc", "abc", {"outcome": "completed"}), (True, "finished"))
        self.assertEqual(core_runner.resolve_builder_outcome(None, "abc", {"outcome": "completed"}), (False, "failed"))
        self.assertEqual(core_runner.resolve_builder_outcome("def", "abc", {"outcome": "completed"}), (False, "failed"))
        self.assertEqual(core_runner.resolve_builder_outcome(None, None, {"outcome": "refused"}), (False, "refused"))

        argv = core_runner.build_pr_create_argv("o/r", "mo7-runner-a1", "Title", 7, "a" * 40, "evidence/MO-7/check-proof.md")
        self.assertEqual(
            argv,
            [
                "pr", "create", "-R", "o/r", "--base", "main", "--head", "mo7-runner-a1",
                "--title", "Title (Refs #7)",
                "--body", f"Refs #7\n\nBuilder check: PASS {'a' * 40}\n\n## Proof\n\nevidence/MO-7/check-proof.md",
            ],
        )


if __name__ == "__main__":
    unittest.main()
