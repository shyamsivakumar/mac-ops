"""--quick is the iteration check: fast, writes no proof, and never passes when a check could not run."""
from __future__ import annotations
import ast
import json
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from coordinator.tools import core_runner
from scripts import bloat_ledger, isolation_probe

ROOT = Path(__file__).resolve().parents[1]


FIXTURE_FILES = ("scripts/mac_ops_fast_check.py", "coordinator/tools/gh_isolation.py", "scripts/ruff-baseline.txt",
                 "tests/__init__.py")


def proofs(root):
    return {p: p.read_bytes() for p in root.glob("evidence/**/check-proof.md")}


@unittest.skipIf(os.environ.get("MAC_OPS_FAST_CHECK_QUICK"), "started by --quick itself")
class Quick(unittest.TestCase):
    """--quick runs in a small git checkout: one changed module and its test differ from origin/main."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="fast-check-quick-")
        cls.root = Path(cls.tmp.name) / "repo"
        cls.tmpdir = Path(cls.tmp.name) / "tmp"
        cls.tmpdir.mkdir()
        for name in FIXTURE_FILES:
            (cls.root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, cls.root / name)
        for name in ("evidence/check-proof.md", "evidence/old/check-proof.md"):
            (cls.root / name).parent.mkdir(parents=True, exist_ok=True)
            (cls.root / name).write_bytes(f"# proof {name}\n".encode())

        def git(*args):
            subprocess.run(["git", "-C", str(cls.root), "-c", "user.name=t", "-c", "user.email=t@t",
                            "-c", "commit.gpgsign=false", *args], check=True, capture_output=True,
                           stdin=subprocess.DEVNULL)
        git("init", "-q", "-b", "main")
        git("add", "-A")
        git("commit", "-q", "-m", "base")
        git("update-ref", "refs/remotes/origin/main", "HEAD")
        (cls.root / "tiny.py").write_text("def double(n):\n    return n * 2\n")
        (cls.root / "tests/test_tiny.py").write_text(
            "import unittest\n\nimport tiny\n\n\nclass Tiny(unittest.TestCase):\n"
            "    def test_double(self):\n        self.assertEqual(tiny.double(2), 4)\n")
        git("add", "-A")
        git("commit", "-q", "-m", "change")
        cls.proofs, cls.live_proofs = proofs(cls.root), proofs(ROOT)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_quick(self, path):
        env = {**os.environ, "PATH": path, "TMPDIR": str(self.tmpdir)}
        return subprocess.run([sys.executable, "scripts/mac_ops_fast_check.py", "--quick"], cwd=self.root, env=env,
                              capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)

    def test_a_missing_tool_fails_quick(self):
        result = self.run_quick("/usr/bin:/bin")  # no uvx, so Ruff is `not run`
        self.assertEqual(result.returncode, 1, result.stdout[-400:])
        self.assertIn("not run", result.stdout)
        self.assertIn("quick: failed", result.stdout)

    def test_quick_writes_no_proof_file(self):
        """Neither a failing nor a passing --quick run changes any proof file's bytes."""
        self.assertEqual(len(self.proofs), 2)
        failing = self.run_quick("/usr/bin:/bin")
        passing = self.run_quick(os.environ["PATH"])
        self.assertEqual(failing.returncode, 1)
        self.assertEqual(passing.returncode, 0, passing.stdout[-400:])
        self.assertIn("quick: passed", passing.stdout)
        self.assertRegex(passing.stdout, r"passed .*tests: tests/test_tiny\.py")
        self.assertRegex(passing.stdout, r"passed .*python syntax: tiny\.py")
        self.assertEqual(proofs(self.root), self.proofs)
        self.assertEqual(proofs(ROOT), self.live_proofs)


def load_script():
    spec = importlib.util.spec_from_file_location("mac_ops_fast_check", ROOT / "scripts/mac_ops_fast_check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Sharding(unittest.TestCase):
    def test_real_modules_split_evenly_with_heavy_ones_apart(self):
        script = load_script()
        modules = sorted(f"tests.{p.stem}" for p in (ROOT / "tests").glob("test*.py"))
        shards = script.shard_modules(modules, shards=8)
        flat = [m for shard in shards for m in shard]
        self.assertEqual(len(shards), 8)
        self.assertTrue(all(shards))
        self.assertEqual(sorted(flat), modules)
        self.assertLessEqual(max(map(len, shards)) - min(map(len, shards)), 1)
        homes = {next(i for i, s in enumerate(shards) if m in s) for m in script.HEAVY_MODULES[:8]}
        self.assertEqual(len(homes), 8)

    def test_shards_clamp_to_module_count(self):
        script = load_script()
        self.assertEqual(len(script.shard_modules(["a", "b", "c"], shards=8)), 3)

    def test_env_overrides_shard_count(self):
        script = load_script()
        with mock.patch.dict(os.environ, {"MAC_OPS_UNITTEST_SHARDS": "3"}):
            self.assertEqual(len(script.shard_modules(list("abcdef"))), 3)


class StdinClosed(unittest.TestCase):
    def test_every_subprocess_run_gets_devnull_stdin(self):
        tree = ast.parse((ROOT / "scripts/mac_ops_fast_check.py").read_text())
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and ast.unparse(n.func) == "subprocess.run"]
        self.assertTrue(calls)
        for call in calls:
            stdin = {k.arg: ast.unparse(k.value) for k in call.keywords}.get("stdin")
            self.assertEqual(stdin, "subprocess.DEVNULL", f"line {call.lineno}")


class FindingRulesSecrets(unittest.TestCase):
    def test_catches_dynamically_constructed_secrets(self):
        script = load_script()
        with tempfile.TemporaryDirectory(prefix="finding-secrets-") as td:
            tmp_root = Path(td)
            (tmp_root / "scripts").mkdir(parents=True)
            shutil.copy2(ROOT / "scripts/finding_rules.json", tmp_root / "scripts/finding_rules.json")
            cases = [
                ("pat.py", "token = " + repr("ghp_" + "A" * 36), "no-github-pat:"),
                ("api.py", "key = " + repr("sk-" + "ant-" + "A" * 24), "no-api-key-literal:"),
                ("pem.py", "pem = " + repr("-----BEGIN " + "RSA PRIVATE KEY-----"), "no-private-key-block:"),
            ]
            with mock.patch.object(script, "ROOT", tmp_root):
                for name, source, expected_prefix in cases:
                    (tmp_root / name).write_text(source + "\n")
                    found = script.check_finding_rules([name])
                    self.assertTrue(any(item.startswith(expected_prefix) for item in found), (name, found))
                (tmp_root / "clean.py").write_text("value = 42\n")
                self.assertEqual(script.check_finding_rules(["clean.py"]), [])


class RuffSecurityRules(unittest.TestCase):
    def test_ruff_catches_s602_and_s307(self):
        script = load_script()
        rules = set(script.RUFF_RULES.split(","))
        self.assertTrue({"S602", "S307"} <= rules)
        with tempfile.TemporaryDirectory(prefix="ruff-sec-") as td:
            bad_py = Path(td) / "planted.py"
            bad_py.write_text(
                "import subprocess\n"
                "subprocess.run('echo ok', shell=True, check=False)\n"
                "eval('1 + 1')\n"
            )
            cmd = script.uvx_command("ruff", "check", "--select", script.RUFF_RULES,
                                     "--output-format", "json", str(bad_py))
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
            self.assertEqual(res.returncode, 1, res.stderr or res.stdout)
            codes = {item["code"] for item in json.loads(res.stdout)}
            self.assertTrue({"S602", "S307"} <= codes, codes)


class SandboxProfile(unittest.TestCase):
    def test_flags_toggle_checkout_write_and_git_exec(self):
        with tempfile.TemporaryDirectory(prefix="sb-str-") as td:
            base = Path(td).resolve()
            scratch, home = base / "scratch", base / "home"
            default_prof = core_runner.sandbox_profile(scratch, home, host=base)[2]
            self.assertIn('(deny process-exec (regex #"/(git|gh|ssh)(-[^/]*)?$"))', default_prof)
            self.assertIn('(deny file-write* (subpath ', default_prof)
            self.assertIn(r'(deny file-read* (regex #"/(\.ssh|\.git-credentials|\.netrc|gh|\.aws)(/|$)"))', default_prof)

            builder_prof = core_runner.sandbox_profile(
                scratch, home, host=base, allow_checkout_write=True, allow_git_exec=True
            )[2]
            self.assertIn('(deny process-exec (regex #"/(gh|ssh)(-[^/]*)?$"))', builder_prof)
            self.assertNotIn("(deny file-write* (subpath ", builder_prof)
            self.assertIn(r'(deny file-read* (regex #"/(\.ssh|\.git-credentials|\.netrc|gh|\.aws)(/|$)"))', builder_prof)

    def test_real_sandbox_exec_probe(self):
        if not Path("/usr/bin/sandbox-exec").is_file():
            self.skipTest("/usr/bin/sandbox-exec unavailable")
        probe = subprocess.run(
            ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)", "/usr/bin/true"],
            capture_output=True, text=True, stdin=subprocess.DEVNULL,
        )
        if probe.returncode != 0 and "sandbox" in (probe.stderr or "").lower():
            self.skipTest(f"nested sandbox prevents sandbox-exec: {probe.stderr.strip()}")
        self.assertEqual(probe.returncode, 0, probe.stderr)

        with tempfile.TemporaryDirectory(prefix="sb-probe-") as td:
            base = Path(td).resolve()
            scratch = base / "scratch"
            checkout = scratch / "checkout"
            home = base / "home"
            host_home = base / "host_home"
            ssh_dir = host_home / ".ssh"
            outside = base / "outside"
            for directory in (checkout, home, ssh_dir, outside):
                directory.mkdir(parents=True)
            secret_file = ssh_dir / "id_test"
            secret_file.write_text("fixture-key\n")

            def run_sb(cmd_prefix, sh_body, target):
                return subprocess.run(
                    [*cmd_prefix, "/bin/sh", "-c", sh_body, "_", str(target)],
                    capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
                )

            default_cmd = core_runner.sandbox_profile(scratch, home, host=host_home)
            res_def_checkout = run_sb(default_cmd, 'printf ok > "$1"', checkout / "probe.txt")
            self.assertNotEqual(res_def_checkout.returncode, 0)
            self.assertFalse((checkout / "probe.txt").exists())

            res_def_outside = run_sb(default_cmd, 'printf ok > "$1"', outside / "probe.txt")
            self.assertNotEqual(res_def_outside.returncode, 0)
            self.assertFalse((outside / "probe.txt").exists())

            builder_cmd = core_runner.sandbox_profile(scratch, home, host=host_home, allow_checkout_write=True)
            res_bld_checkout = run_sb(builder_cmd, 'printf ok > "$1"', checkout / "probe.txt")
            self.assertEqual(res_bld_checkout.returncode, 0, res_bld_checkout.stderr)
            self.assertEqual((checkout / "probe.txt").read_text(), "ok")

            res_bld_outside = run_sb(builder_cmd, 'printf ok > "$1"', outside / "probe.txt")
            self.assertNotEqual(res_bld_outside.returncode, 0)
            self.assertFalse((outside / "probe.txt").exists())

            res_bld_ssh = run_sb(builder_cmd, '/bin/cat "$1"', secret_file)
            self.assertNotEqual(res_bld_ssh.returncode, 0)
            self.assertNotIn("fixture-key", res_bld_ssh.stdout)


class IsolationProbeSuite(unittest.TestCase):
    def test_strip_secret_env_removes_secrets_and_keeps_standard_vars(self):
        fake_pat = "gh" + "p_" + "X" * 36
        fake_api = "sk-" + "ant-" + "Y" * 24
        fake_val = "canary-" + "tok"
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": "/tmp/clean-home",
            "LANG": "en_US.UTF-8",
            "TMPDIR": "/tmp/scratch",
            "GITHUB_TOKEN": fake_pat,
            "ANTHROPIC_API_KEY": fake_api,
            "OPENAI_ORG_KEY": fake_val,
            "CODEX_API_TOKEN": fake_val,
            "SERVICE_SECRET": fake_val,
            "CUSTOM_API_KEY": fake_val,
        }
        cleaned = isolation_probe.strip_secret_env(env)
        self.assertEqual(
            cleaned,
            {
                "PATH": "/usr/bin:/bin",
                "HOME": "/tmp/clean-home",
                "LANG": "en_US.UTF-8",
                "TMPDIR": "/tmp/scratch",
            },
        )

    def test_paired_canary_probes_pass_without_vacuous_results(self):
        report = isolation_probe.run_probes()
        if report["status"] == "SKIP":
            self.skipTest(report.get("reason", "sandbox-exec unavailable"))
        self.assertEqual(report["status"], "PASS", report)
        probes = report["probes"]
        self.assertEqual(len(probes), 5, probes)
        self.assertFalse(any(p["status"] == "VACUOUS" for p in probes), probes)
        for probe in probes:
            self.assertEqual(probe["status"], "PASS", probe)


class BloatLedgerSuite(unittest.TestCase):
    def test_analyze_classifies_live_active_and_no_duplicates(self):
        report = bloat_ledger.analyze(ROOT)
        self.assertLess(report["elapsed_ms"], 2000.0, report["elapsed_ms"])
        cats = report["categories"]
        live = {r["path"] for r in cats["LIVE_V2"]["items"]}
        active = {r["path"] for r in cats["ACTIVE_TOOLING"]["items"]}
        dead = {r["path"] for r in cats["DEAD_V1_CANDIDATE"]["items"]}
        core_ts = {r["path"] for r in cats["CORE_TS"]["items"]}
        self.assertIn("install_coordinator.py", live)
        self.assertIn("scripts/isolation_probe.py", active)
        self.assertIn("coordinator/core-ts/src/tick.ts", core_ts)
        self.assertNotIn("coordinator/v2/tick.py", live)
        self.assertEqual(len(live) + len(active) + len(dead) + len(core_ts), len(live | active | dead | core_ts))

    def test_analyze_hermetic_temp_repo_excludes_retired_paths(self):
        with tempfile.TemporaryDirectory(prefix="bloat-ledger-") as td:
            tmp = Path(td)
            files = {
                "coordinator/v2/tick.py": "from coordinator.tools import kept\n",
                "coordinator/tools/kept.py": "X = 1\n",
                "coordinator/tools/dead_v1.py": "Y = 2\n",
                "scripts/isolation_probe.py": "Z = 3\n",
                "install_coordinator.py": "OLD = \"coordinator/overnight/dead_v1.py\"\n",
                "evals/harbor/tasks/t1/ignored.py": "W = 4\n",
            }
            for rel, body in files.items():
                (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
                (tmp / rel).write_text(body, encoding="utf-8")
            report = bloat_ledger.analyze(tmp)
            cats = report["categories"]
            live = {r["path"] for r in cats["LIVE_V2"]["items"]}
            active = {r["path"] for r in cats["ACTIVE_TOOLING"]["items"]}
            dead = {r["path"] for r in cats["DEAD_V1_CANDIDATE"]["items"]}
            self.assertEqual(live, {"coordinator/v2/tick.py", "coordinator/tools/kept.py", "install_coordinator.py"})
            self.assertEqual(active, {"scripts/isolation_probe.py"})
            self.assertEqual(dead, {"coordinator/tools/dead_v1.py"})
            self.assertNotIn("evals/harbor/tasks/t1/ignored.py", live | active | dead)

if __name__ == "__main__":
    unittest.main()
