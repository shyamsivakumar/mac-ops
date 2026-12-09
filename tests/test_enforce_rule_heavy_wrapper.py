"""Proof for MO-2126 (#2187): require heavy wrapper for xcodebuild, run-m1-e2e, and mac_ops_fast_check.py."""

import importlib.util
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(os.environ.get("TMPDIR", tempfile.gettempdir()))
SPEC_PATH = ROOT / "runtime/agents/deny-rules.json"
HOOK_PATH = ROOT / "runtime/agents/deny-merge-guard.py"


def _load_module(name, path):
    loader = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(module)
    return module


install_mod = _load_module("install_deny_rules_heavy_wrapper_proof", ROOT / "scripts/install_deny_rules.py")
hook_module = _load_module("deny_merge_guard_heavy_wrapper_proof", HOOK_PATH)
SPEC = json.loads(SPEC_PATH.read_text())

DENIED_COMMANDS = (
    "xcodebuild test -project App.xcodeproj -scheme App",
    "xcodebuild -scheme MacApp build",
    "/usr/bin/xcodebuild -destination 'platform=macOS' test",
    "xcrun --sdk macosx xcodebuild build",
    "run-m1-e2e",
    "./run-m1-e2e --smoke",
    "/usr/local/bin/run-m1-e2e --lane all",
    "bash ./run-m1-e2e",
    "python3 scripts/mac_ops_fast_check.py",
    "python3 scripts/mac_ops_fast_check.py --quick",
    "./scripts/mac_ops_fast_check.py --proof evidence/MO-2187/check-proof.md",
    "python3 -m scripts.mac_ops_fast_check",
    "timeout 300 python3 scripts/mac_ops_fast_check.py",
    "bash -c 'xcodebuild test -scheme Foo'",
    "ssh m1 'xcodebuild test -scheme Foo'",
    "ssh m1 'cd ~/Code && ./run-m1-e2e'",
    "ssh -p 2222 m1 'cd ~/Code && ./run-m1-e2e'",
    "ssh -i ~/.ssh/id_ed25519 m1 'cd ~/Code && ./run-m1-e2e'",
    "ssh m1 'python3 scripts/mac_ops_fast_check.py --quick'",
    "heavy ssh m1 'xcodebuild test -scheme Foo'",
)

ALLOWED_COMMANDS = (
    "heavy xcodebuild test -project App.xcodeproj -scheme App",
    "~/.local/bin/heavy xcodebuild -scheme MacApp build",
    "python3 ~/.local/bin/heavy.py xcodebuild test -scheme Foo",
    "heavy -n python3 scripts/mac_ops_fast_check.py --quick",
    "heavy python3 scripts/mac_ops_fast_check.py --proof evidence/MO-2187/check-proof.md",
    "heavy ./scripts/mac_ops_fast_check.py --quick",
    "heavy ./run-m1-e2e",
    "heavy bash -c 'xcodebuild test -scheme Foo'",
    "env FOO=1 heavy xcodebuild test -scheme Foo",
    "ssh m1 'heavy xcodebuild test -scheme Foo'",
    "ssh m1 'heavy xcodebuild -sdk iphonesimulator build'",
    "ssh m1 'heavy python3 scripts/mac_ops_fast_check.py --quick'",
    'ssh m1 \'uptime; ps aux | grep -E "run-m1-e2e|xcodebuild" | grep -v grep | wc -l\'',
    'ps aux | grep -E "run-m1-e2e|xcodebuild" | grep -v grep | wc -l',
    "xcrun --find xcodebuild",
    'git commit -m "require heavy for xcodebuild, run-m1-e2e, mac_ops_fast_check.py"',
    'echo "xcodebuild test && ./run-m1-e2e"',
    "cat <<'EOF'\nxcodebuild test\npython3 scripts/mac_ops_fast_check.py\nEOF",
)

PI_HARNESS = """
const guard = await import(process.argv[2]);
let handler;
guard.default({ on: (name, fn) => { if (name === "tool_call") handler = fn; } });
const events = JSON.parse(process.argv[3]);
const out = [];
for (const item of events) {
  const ctx = {
    cwd: item.cwd,
    mode: "print",
    ui: { confirm: async () => true },
    sessionManager: { getSessionId: () => "s-heavy" },
  };
  const decision = await handler({ toolName: "bash", input: { command: item.cmd } }, ctx);
  out.push(decision ? decision.reason : null);
}
console.log(JSON.stringify(out));
"""


class HeavyWrapperGuardProofTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="deny-heavy-wrapper-", dir=TMP))
        self.addCleanup(shutil.rmtree, self.home, True)

    def _run_hook(self, payload, *, chip="Apple M4 Pro"):
        output = io.StringIO()
        env = {"HOME": str(self.home), "PATH": os.environ.get("PATH", "/usr/bin:/bin")}

        def fake_run(argv, **kwargs):
            if argv and argv[0] == hook_module.SYSCTL_BIN:
                return subprocess.CompletedProcess(argv, 0, chip + "\n", "")
            return subprocess.run(argv, **kwargs)

        cwd = os.getcwd()
        try:
            os.chdir(self.home)
            with (
                mock.patch.dict(os.environ, env, clear=True),
                mock.patch.object(hook_module, "subprocess", mock.Mock(run=fake_run, SubprocessError=subprocess.SubprocessError)),
                mock.patch("sys.stdin", io.StringIO(json.dumps(payload))),
                mock.patch("sys.stdout", output),
            ):
                self.assertEqual(hook_module.main(), 0)
        finally:
            os.chdir(cwd)
        text = output.getvalue().strip()
        return json.loads(text)["hookSpecificOutput"] if text else None

    def test_spec_and_hook_register_heavy_wrapper_family(self):
        self.assertEqual(SPEC["families"]["heavy_wrapper"]["mode"], "deny")
        self.assertEqual(hook_module.FAMILY_MODES["heavy_wrapper"], "deny")

    def test_denies_unwrapped_commands_locally_and_over_ssh(self):
        for cmd in DENIED_COMMANDS:
            with self.subTest(cmd=cmd):
                res = self._run_hook(
                    {"tool_name": "Bash", "tool_input": {"command": cmd}, "permission_mode": "default"}
                )
                self.assertIsNotNone(res, cmd)
                self.assertEqual(res["permissionDecision"], "deny", cmd)
                self.assertIn("heavy_wrapper", res["permissionDecisionReason"], cmd)
                self.assertIn("heavy", res["permissionDecisionReason"], cmd)
        exec_cases = (
            {"tool_name": "exec", "tool_input": {"command": "xcodebuild test -scheme Foo"}},
            {
                "tool_name": "exec",
                "tool_input": {"input": "await tools.exec_command({cmd: \"ssh m1 'xcodebuild test -scheme Foo'\"})"},
            },
        )
        for payload in exec_cases:
            res = self._run_hook(payload)
            self.assertIsNotNone(res, payload)
            self.assertEqual(res["permissionDecision"], "deny", payload)
            self.assertIn("heavy_wrapper", res["permissionDecisionReason"], payload)
        audit_path = self.home / ".local/state/mac-ops/deny-audit.jsonl"
        rows = [json.loads(line) for line in audit_path.read_text().splitlines()]
        self.assertTrue(any(r["family"] == "heavy_wrapper" and r["decision"] == "deny" for r in rows))

    def test_allows_heavy_wrapped_and_readonly_ps_grep_commands(self):
        for cmd in ALLOWED_COMMANDS:
            with self.subTest(cmd=cmd):
                self.assertIsNone(
                    self._run_hook({"tool_name": "Bash", "tool_input": {"command": cmd}}),
                    cmd,
                )

    def test_preserves_ios_allowed_here_behavior(self):
        switch = self.home / ".local/state/mac-ops/ios-on-laptop"
        ios_wrapped = "heavy xcodebuild -sdk iphonesimulator build"
        ios_unwrapped = "xcodebuild -sdk iphonesimulator build"

        off = self._run_hook({"tool_name": "Bash", "tool_input": {"command": ios_wrapped}}, chip="Apple M4 Pro")
        self.assertIsNotNone(off)
        self.assertEqual(off["permissionDecision"], "deny")
        self.assertEqual(off["permissionDecisionReason"].split("]", 1)[0], "mac-ops deny rules (#530): [ios_on_m4")
        mcp_off = self._run_hook({"tool_name": "mcp__xcodebuildmcp__boot_sim", "tool_input": {}}, chip="Apple M4 Pro")
        self.assertEqual(mcp_off["permissionDecision"], "deny")
        self.assertIn("[ios_on_m4]", mcp_off["permissionDecisionReason"])

        switch.parent.mkdir(parents=True, exist_ok=True)
        switch.write_text("")
        self.assertIsNone(self._run_hook({"tool_name": "Bash", "tool_input": {"command": ios_wrapped}}, chip="Apple M4 Pro"))
        self.assertIsNone(self._run_hook({"tool_name": "mcp__xcodebuildmcp__boot_sim", "tool_input": {}}, chip="Apple M4 Pro"))
        unwrapped_on_switch = self._run_hook({"tool_name": "Bash", "tool_input": {"command": ios_unwrapped}}, chip="Apple M4 Pro")
        self.assertIsNotNone(unwrapped_on_switch)
        self.assertIn("[heavy_wrapper]", unwrapped_on_switch["permissionDecisionReason"])

        self.assertIsNone(self._run_hook({"tool_name": "Bash", "tool_input": {"command": ios_wrapped}}, chip="Apple M1 Max"))
        unwrapped_on_m1 = self._run_hook({"tool_name": "Bash", "tool_input": {"command": ios_unwrapped}}, chip="Apple M1 Max")
        self.assertIsNotNone(unwrapped_on_m1)
        self.assertIn("[heavy_wrapper]", unwrapped_on_m1["permissionDecisionReason"])

    def test_pi_guard_enforces_heavy_wrapper_when_bun_present(self):
        bun = shutil.which("bun") or str(Path.home() / ".bun/bin/bun")
        if not Path(bun).is_file():
            return
        (self.home / ".claude").mkdir(parents=True)
        (self.home / ".claude/settings.json").write_text("{}")
        for name in ("agent-openai-api", "agent-anthropic-api"):
            d = self.home / ".pi" / name
            d.mkdir(parents=True)
            (d / "AGENTS.md").write_text("")
        installer = install_mod.Installer(self.home)
        installer.install(SPEC)
        (self.home / "harness.ts").write_text(PI_HARNESS)
        events = [
            {"cmd": "xcodebuild test -scheme Foo", "cwd": str(self.home)},
            {"cmd": "ssh m1 'cd ~/Code && ./run-m1-e2e'", "cwd": str(self.home)},
            {"cmd": "python3 scripts/mac_ops_fast_check.py", "cwd": str(self.home)},
            {"cmd": "heavy xcodebuild -scheme MacApp build", "cwd": str(self.home)},
            {"cmd": 'ssh m1 \'uptime; ps aux | grep -E "run-m1-e2e|xcodebuild" | grep -v grep | wc -l\'', "cwd": str(self.home)},
        ]
        proc = subprocess.run(
            [str(bun), str(self.home / "harness.ts"), str(installer.guard_targets(SPEC)[0]), json.dumps(events)],
            text=True,
            capture_output=True,
            env={"HOME": str(self.home), "PATH": os.environ.get("PATH", "/usr/bin:/bin")},
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        r0, r1, r2, r3, r4 = json.loads(proc.stdout)
        for denied in (r0, r1, r2):
            self.assertIn("[heavy_wrapper]", denied or "")
        self.assertIsNone(r3)
        self.assertIsNone(r4)


if __name__ == "__main__":
    unittest.main()
