"""Regression proofs for #1913 fast_core self-review hardening (Refs #1913)."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/mac_ops_fast_check.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("mac_ops_fast_check_hardening_proof", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class FastCoreHardeningTests(unittest.TestCase):
    def test_wall_clock_deadline_kills_delayed_tool_process_group_and_fails(self):
        mod = _load_script()
        with tempfile.TemporaryDirectory(prefix="fast-core-budget-") as tmp:
            tmp_dir = Path(tmp)
            shell_pid_file = tmp_dir / "shell.pid"
            sleep_pid_file = tmp_dir / "sleep.pid"
            slow_uvx = tmp_dir / "uvx"
            slow_uvx.write_text(
                "#!/bin/sh\n"
                f"echo $$ > {shell_pid_file}\n"
                "sleep 30 &\n"
                f"echo $! > {sleep_pid_file}\n"
                "wait\n",
                encoding="utf-8",
            )
            slow_uvx.chmod(0o755)

            def fast_run(cmd, timeout=300, check=True, capture=False, child_env=None):
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            t0 = time.monotonic()
            with mock.patch.dict(os.environ, {"PATH": f"{tmp_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}"}), \
                    mock.patch.object(mod, "check_mypy", return_value="ok"), \
                    mock.patch.object(mod, "check_finding_rules", return_value=[]):
                ok, proof = mod.fast_core(
                    "0" * 40, set(), [], [], [], fast_run, {}, started=t0, budget=1.0
                )
            elapsed = time.monotonic() - t0
            self.assertFalse(ok)
            self.assertLess(elapsed, 8.0)
            ruff_row = next(row for row in proof.rows if row[0].startswith("ruff"))
            self.assertEqual(ruff_row[2], "failed")
            self.assertIn("timed out", ruff_row[3])
            for pid_file in (shell_pid_file, sleep_pid_file):
                if pid_file.is_file():
                    pid = int(pid_file.read_text(encoding="utf-8").strip())
                    self.assertFalse(_pid_alive(pid), f"leaked process {pid} from {pid_file.name}")

        # Pre-expired deadline (e.g. discovery consumed entire budget) fails before running workers.
        called = []
        with mock.patch.object(mod, "check_ruff", side_effect=lambda **kw: called.append("ruff")), \
                mock.patch.object(mod, "check_mypy", side_effect=lambda **kw: called.append("mypy")), \
                mock.patch.object(mod, "check_finding_rules", return_value=[]):
            ok, proof = mod.fast_core(
                "0" * 40, set(), [], [], [],
                lambda *a, **kw: called.append("run"),
                {}, started=time.monotonic() - 125.0, budget=120.0,
            )
        self.assertFalse(ok)
        self.assertEqual(called, [])
        self.assertTrue(any(row[0] == "wall budget" and row[2] == "failed" for row in proof.rows))

    def test_single_file_changes_select_worktree_pool_tests(self):
        mod = _load_script()
        tracked = [p for p in mod.git("ls-files", "-z").decode().split("\0") if p]
        untracked = [p for p in mod.git("ls-files", "--others", "--exclude-standard", "-z").decode().split("\0") if p]
        py_files = sorted(ROOT / p for p in set(tracked) | set(untracked)
                          if p.endswith(".py") and (ROOT / p).is_file())
        modules = {mod.module_name(p): p for p in py_files}
        deps = {name: mod.imports(p) for name, p in modules.items()}

        def selected_tests_for(single_path: str) -> list[str]:
            affected = {mod.module_name(ROOT / single_path)}
            while True:
                nxt = affected | {
                    name for name, ds in deps.items()
                    if any(d == c or d.startswith(c + ".") for d in ds for c in affected)
                }
                if nxt == affected:
                    break
                affected = nxt
            return sorted(
                str(p.relative_to(ROOT)) for name, p in modules.items()
                if name in affected and p.parent == ROOT / "tests"
                and p.name.startswith("test_") and p.name.endswith(".py")
            )

        for target in (
            "scripts/mac_ops_fast_check.py",
            "evidence/MO-1913/fast_core_proof.py",
            "evidence/MO-1913/fast_core_hardening_proof.py",
            "coordinator/bin/worktree_pool.py",
        ):
            tests = selected_tests_for(target)
            self.assertIn("tests/test_worktree_pool.py", tests, f"{target} -> {tests}")
        self.assertIn("tests/test_fast_check_quick.py", selected_tests_for("scripts/mac_ops_fast_check.py"))

    def test_flag_off_sets_recursion_guard_propagates_status_and_preserves_proofs(self):
        mod = _load_script()
        before = {p: p.read_bytes() for p in ROOT.glob("evidence/**/check-proof.md")}
        real_run = subprocess.run
        seen_envs = []

        def fake_isolation(run, isolation, entry_env):
            seen_envs.append(("entry", dict(entry_env)))
            return "ok"

        def guarded_run(cmd, *args, **kwargs):
            if cmd and cmd[0] == "git":
                return real_run(cmd, *args, **kwargs)
            if kwargs.get("env") is not None:
                seen_envs.append(("run", dict(kwargs["env"])))
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with mock.patch.object(sys, "argv", ["mac_ops_fast_check.py", "--core"]), \
                mock.patch.dict(os.environ, {mod.FAST_CORE_FLAG: "0"}), \
                mock.patch.object(mod, "check_isolation", side_effect=fake_isolation), \
                mock.patch.object(mod, "installed_selftest", return_value=(True, "ok")), \
                mock.patch.object(mod, "check_ruff", return_value="ok"), \
                mock.patch.object(mod, "check_mypy", return_value="ok"), \
                mock.patch.object(mod, "check_finding_rules", return_value=[]), \
                mock.patch.object(mod.subprocess, "run", side_effect=guarded_run):
            mod.main()
        self.assertTrue(any(kind == "entry" and e.get("MAC_OPS_FAST_CHECK_CORE") == "1" for kind, e in seen_envs), [(kind, sorted(e)) for kind, e in seen_envs])
        self.assertTrue(any(kind == "run" and e.get("MAC_OPS_FAST_CHECK_CORE") == "1" for kind, e in seen_envs), [(kind, sorted(e)) for kind, e in seen_envs])
        self.assertEqual({p: p.read_bytes() for p in ROOT.glob("evidence/**/check-proof.md")}, before)

        # Failing fallback propagates nonzero exit code and still writes no proof.
        with mock.patch.object(sys, "argv", ["mac_ops_fast_check.py", "--core"]), \
                mock.patch.dict(os.environ, {mod.FAST_CORE_FLAG: "0"}), \
                mock.patch.object(mod, "check_isolation", side_effect=AssertionError("boom")), \
                mock.patch.object(mod, "installed_selftest", return_value=(True, "ok")), \
                mock.patch.object(mod, "check_ruff", return_value="ok"), \
                mock.patch.object(mod, "check_mypy", return_value="ok"), \
                mock.patch.object(mod, "check_finding_rules", return_value=[]), \
                mock.patch.object(mod.subprocess, "run", side_effect=guarded_run):
            with self.assertRaises(SystemExit) as raised:
                mod.main()
        self.assertEqual(raised.exception.code, 1)
        self.assertEqual({p: p.read_bytes() for p in ROOT.glob("evidence/**/check-proof.md")}, before)

    def test_concurrent_shards_receive_distinct_isolation_queue_and_journal_dirs(self):
        mod = _load_script()
        isolation = mod.load_isolation()
        shard_envs = []

        def fake_run(cmd, timeout=300, check=True, capture=False, child_env=None):
            if cmd[:3] == ["python3", "-m", "unittest"]:
                shard_envs.append(dict(child_env))
                return SimpleNamespace(returncode=0, stdout="", stderr="Ran 1 test in 0.01s\n\nOK\n")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with mock.patch.object(mod, "check_ruff", return_value="ok"), \
                mock.patch.object(mod, "check_mypy", return_value="ok"), \
                mock.patch.object(mod, "check_finding_rules", return_value=[]), \
                mock.patch.dict(os.environ, {"MAC_OPS_UNITTEST_SHARDS": "2"}):
            ok, _ = mod.fast_core(
                "0" * 40, set(), ["tests/test_a.py", "tests/test_b.py"], [], [],
                fake_run, {}, isolation=isolation,
            )
        self.assertTrue(ok)
        self.assertEqual(len(shard_envs), 2)
        for key in (isolation.ROOT_VAR, "COORDQ_DIR", "COORD_JOURNAL_DIR", "COORDINATOR_GH_REFUSALS"):
            self.assertNotEqual(shard_envs[0][key], shard_envs[1][key], key)
        for s_env in shard_envs:
            self.assertFalse(Path(s_env[isolation.ROOT_VAR]).exists())

    def test_conflicting_modes_rejected_before_dispatch_with_no_writes(self):
        baseline_path = ROOT / "scripts/ruff-baseline.txt"
        baseline_before = baseline_path.read_bytes()
        for bad_args in (
            ["--core", "--lane-selection"],
            ["--core", "--write-ruff-baseline"],
            ["--core", "--quick"],
            ["--core", "--proof", "evidence/tmp.md"],
        ):
            res = subprocess.run(
                [sys.executable, str(SCRIPT), *bad_args],
                cwd=ROOT,
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=30,
            )
            self.assertEqual(res.returncode, 2, f"{bad_args}: {res.stdout} {res.stderr}")
            self.assertIn("--core", res.stderr)
            self.assertNotIn("PASS lane-one-active", res.stdout)
        self.assertEqual(baseline_path.read_bytes(), baseline_before)
