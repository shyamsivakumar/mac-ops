from __future__ import annotations

import ast
import asyncio
import fcntl
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from coordinator.bin import core_runner, core_store, journal, runner

ROOT = Path(__file__).resolve().parents[1]
BIN_DIR = ROOT / "coordinator" / "bin"
HEAD_A = "a" * 40
HEAD_B = "b" * 40


def _fake_backend(name: str, *, with_send: bool = True, with_workspace: bool = False) -> SimpleNamespace:
    reply: asyncio.Future[object] = asyncio.Future()
    attrs: dict[str, object] = {"name": name, "run": lambda head, prompt: reply}
    if with_send:
        attrs["send"] = lambda task, prompt: reply.set_result((prompt, {"outcome": "completed"}))
    if with_workspace:
        attrs["run_workspace"] = lambda job_id, base_ref, branch, prompt: reply
    attrs["future"] = reply
    return SimpleNamespace(**attrs)


class RunnerShimIdentityAndStructureProof(unittest.TestCase):
    def test_runner_reexports_core_runner_identically(self) -> None:
        self.assertIs(getattr(runner, "core_runner", None), core_runner)
        self.assertIs(runner.Runner, core_runner.Runner)
        self.assertIs(runner._workspace_enabled, core_runner._workspace_enabled)
        self.assertIs(runner.journal, core_runner.journal)
        self.assertIs(runner.journal, journal)
        self.assertIs(runner.sqlite3, core_runner.sqlite3)
        self.assertIs(runner.sqlite3, sqlite3)
        self.assertIs(core_runner.core_store, core_store)

    def test_runner_py_is_a_thin_shim_with_no_local_runner_or_tickets_config(self) -> None:
        source = (BIN_DIR / "runner.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        defined_classes = [node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
        defined_funcs = [node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
        self.assertEqual(defined_classes, [])
        self.assertEqual(defined_funcs, [])
        self.assertNotIn("tickets_config", source)
        non_blank = [line for line in source.splitlines() if line.strip()]
        self.assertLessEqual(len(non_blank), 20)


class WorkspaceEnabledCoreStoreProof(unittest.TestCase):
    def test_workspace_enabled_delegates_to_core_store_load_tickets_config(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cr-ws-cfg-") as tmp:
            config = Path(tmp) / "tickets.json"
            with patch.dict(os.environ, {"COORDQ_TICKETS_CONFIG": str(config)}):
                with patch.object(
                    core_runner.core_store,
                    "load_tickets_config",
                    wraps=core_store.load_tickets_config,
                ) as loader:
                    config.write_text('{"RUNNER_PORT": true}', encoding="utf-8")
                    self.assertTrue(runner._workspace_enabled())
                    loader.assert_called_once_with(core_runner.__file__)

                    for raw, expected in (
                        ('{"RUNNER_PORT": false}', False),
                        ('{"RUNNER_PORT": "true"}', False),
                        ("{}", False),
                        ("not-json", False),
                        ("[]", False),
                    ):
                        with self.subTest(raw=raw):
                            config.write_text(raw, encoding="utf-8")
                            self.assertIs(core_runner._workspace_enabled(), expected)

            for exc in (OSError("unreadable"), ValueError("bad"), RecursionError("deep")):
                with self.subTest(exc=type(exc).__name__):
                    with patch.object(core_runner.core_store, "load_tickets_config", side_effect=exc):
                        self.assertFalse(core_runner._workspace_enabled())


class ShadowRunnerBehaviorProof(unittest.IsolatedAsyncioTestCase):
    async def test_shadow_journal_isolation_start_read_and_job_ended(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cr-shadow-") as tmp:
            root = Path(tmp)
            jdir = root / "journal"
            jdir.mkdir()
            config = root / "tickets.json"
            config.write_text('{"RUNNER_PORT": true}', encoding="utf-8")

            with patch.dict(os.environ, {"COORD_INBOX_HOOK": "off"}, clear=False):
                os.environ.pop("COORD_JOURNAL_DIR", None)
                with self.assertRaisesRegex(ValueError, "isolated shadow journal"):
                    core_runner.Runner()

            with patch.dict(os.environ, {"COORD_JOURNAL_DIR": journal.DEFAULT_DIR, "COORD_INBOX_HOOK": "off"}):
                with self.assertRaisesRegex(ValueError, "isolated shadow journal"):
                    core_runner.Runner()

            with patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(root / "missing"), "COORD_INBOX_HOOK": "off"}):
                with self.assertRaisesRegex(ValueError, "isolated shadow journal"):
                    core_runner.Runner()

            with patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(jdir), "COORD_INBOX_HOOK": "on"}):
                with self.assertRaisesRegex(ValueError, "isolated shadow journal"):
                    core_runner.Runner()

            env = {
                "COORD_JOURNAL_DIR": str(jdir),
                "COORD_INBOX_HOOK": "off",
                "COORDQ_TICKETS_CONFIG": str(config),
            }
            with patch.dict(os.environ, env):
                port = runner.Runner()
                self.assertIsInstance(port, core_runner.Runner)

                # Start, idempotency, running read, send seam, journal emit failure & retry.
                ok_backend = _fake_backend("alpha")
                job_id = port.start(ok_backend, repo="owner/repo", pr=11, head=HEAD_A, prompt="check")
                self.assertEqual(job_id, f"gate:owner/repo#11:{HEAD_A}:alpha")
                self.assertEqual(port.start(ok_backend, repo="owner/repo", pr=11, head=HEAD_A, prompt="check"), job_id)
                self.assertEqual(port.backend_of(job_id), "alpha")
                self.assertIsNone(port.backend_of("unknown"))
                self.assertEqual((await port.read(job_id, wait=0))["state"], "running")

                with patch.object(runner.journal, "emit", return_value=None):
                    port.send(job_id, "VERDICT: PASS")
                    with self.assertRaisesRegex(OSError, "not journaled"):
                        await port.read(job_id, wait=1)

                ended = await port.read(job_id, wait=1)
                self.assertEqual(ended, {"state": "ended", "final": "VERDICT: PASS", "head": HEAD_A, "evidence": {"outcome": "completed"}})

                # Calling job_ended again dedupes against journaled row without emitting twice.
                with patch.object(runner.journal, "emit", side_effect=AssertionError("duplicate emit")):
                    self.assertEqual(port.job_ended(job_id), ended)

                # One-prompt backend raises NotImplementedError on send; stop produces stopped outcome.
                one_shot = _fake_backend("beta", with_send=False)
                stopped_id = port.start(one_shot, repo="owner/repo", pr=12, head=HEAD_A, prompt="check")
                with self.assertRaises(NotImplementedError):
                    port.send(stopped_id, "follow-up")
                self.assertTrue(port.stop(stopped_id))
                self.assertEqual((await port.read(stopped_id, wait=1))["evidence"], {"outcome": "stopped"})

                # Managed workspace validation + invalid completion tuple handling.
                ws_backend = _fake_backend("gamma", with_workspace=True)
                ws_id = port.start(
                    ws_backend, repo="owner/repo", pr=13, head=HEAD_A, prompt="work",
                    base_ref="origin/main", branch="feat/test",
                )
                with self.assertRaisesRegex(ValueError, "different workspace"):
                    port.start(
                        ws_backend, repo="owner/repo", pr=13, head=HEAD_A, prompt="work",
                        base_ref="origin/main", branch="feat/other",
                    )
                ws_backend.future.set_result(("done", {"outcome": "completed"}, None))
                ws_res = await port.read(ws_id, wait=1)
                self.assertEqual(ws_res["head"], None)
                self.assertEqual(ws_res["evidence"], {"outcome": "failed", "reason": "invalid_workspace_completion"})

                # Spooled completion is visible via sqlite3 seam and deduped on repeat job_ended.
                spooled_backend = _fake_backend("delta")
                spooled_id = port.start(spooled_backend, repo="owner/repo", pr=14, head=HEAD_B, prompt="check")
                spooled_backend.future.set_result(("OK", {"outcome": "completed"}))
                with open(journal.journal_path(time.time()), "a", encoding="utf-8") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    first_res = await port.read(spooled_id, wait=1)
                    self.assertEqual(first_res["state"], "ended")
                    with patch.object(runner.sqlite3, "connect", wraps=sqlite3.connect) as conn_spy:
                        self.assertEqual(port.job_ended(spooled_id), first_res)
                        self.assertGreaterEqual(conn_spy.call_count, 1)


class RunnerImportModesParityProof(unittest.TestCase):
    def test_package_script_and_source_file_loader_parity(self) -> None:
        pkg_probe = (
            "import sqlite3; "
            "from coordinator.bin import core_runner, core_store, journal, runner; "
            "assert runner.core_runner is core_runner; "
            "assert runner.Runner is core_runner.Runner; "
            "assert runner._workspace_enabled is core_runner._workspace_enabled; "
            "assert runner.journal is core_runner.journal is journal; "
            "assert runner.sqlite3 is core_runner.sqlite3 is sqlite3; "
            "assert core_runner.core_store is core_store; "
            "print('package-ok')"
        )
        clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        res_pkg = subprocess.run(
            [sys.executable, "-B", "-c", pkg_probe],
            cwd=str(ROOT), env=clean_env, capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
        )
        self.assertEqual(res_pkg.returncode, 0, res_pkg.stderr)
        self.assertEqual(res_pkg.stdout.strip(), "package-ok")

        script_probe = (
            "import sqlite3, core_runner, core_store, journal, runner; "
            "assert runner.core_runner is core_runner; "
            "assert runner.Runner is core_runner.Runner; "
            "assert runner._workspace_enabled is core_runner._workspace_enabled; "
            "assert runner.journal is core_runner.journal is journal; "
            "assert runner.sqlite3 is core_runner.sqlite3 is sqlite3; "
            "assert core_runner.core_store is core_store; "
            "print('script-ok')"
        )
        script_env = {**clean_env, "PYTHONPATH": str(BIN_DIR)}
        res_script = subprocess.run(
            [sys.executable, "-B", "-c", script_probe],
            cwd=str(ROOT), env=script_env, capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
        )
        self.assertEqual(res_script.returncode, 0, res_script.stderr)
        self.assertEqual(res_script.stdout.strip(), "script-ok")

        loader_probe = (
            "from importlib.machinery import SourceFileLoader; "
            f"r = SourceFileLoader('runner_direct', {str(BIN_DIR / 'runner.py')!r}).load_module(); "
            "import core_runner, core_store, journal, sqlite3; "
            "assert r.core_runner is core_runner; "
            "assert r.Runner is core_runner.Runner; "
            "assert r._workspace_enabled is core_runner._workspace_enabled; "
            "assert r.journal is core_runner.journal is journal; "
            "assert r.sqlite3 is core_runner.sqlite3 is sqlite3; "
            "assert core_runner.core_store is core_store; "
            "print('loader-ok')"
        )
        res_loader = subprocess.run(
            [sys.executable, "-B", "-c", loader_probe],
            cwd=str(ROOT), env=clean_env, capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
        )
        self.assertEqual(res_loader.returncode, 0, res_loader.stderr)
        self.assertEqual(res_loader.stdout.strip(), "loader-ok")


if __name__ == "__main__":
    unittest.main()
