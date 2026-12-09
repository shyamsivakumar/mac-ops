"""Proof for MO-2129 (#2193): deny iOS simulator, build and e2e commands on non-M1 hosts.

Verifies the `ios_on_m4` deny family across runtime/agents/deny-rules.json,
runtime/agents/deny-merge-guard.py (Claude Code PreToolUse hook) and
runtime/agents/deny-guard.ts (pi guard).
"""

import importlib.util
import io
import json
import os
import re
import shutil
import stat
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


install_deny_rules = _load_module("install_deny_rules_ios_proof", ROOT / "scripts/install_deny_rules.py")
hook_module = _load_module("deny_merge_guard_ios_proof", HOOK_PATH)
SPEC = json.loads(SPEC_PATH.read_text())

IOS_DENIED_COMMANDS = (
    "xcrun simctl boot X",
    '/usr/bin/xcrun simctl boot "iPhone 18 Pro Max"',
    "xcrun simctl --set /tmp/sims boot X",
    "simctl boot X",
    "heavy xcodebuild -sdk iphonesimulator",
    "heavy xcodebuild -sdk iphoneos18.0 build",
    "heavy xcodebuild -sdk=iphonesimulator build",
    'heavy xcodebuild -destination "platform=iOS Simulator,name=iPhone 18" test',
    "heavy xcodebuild -destination 'generic/platform=iOS' archive",
    "heavy xcrun --sdk iphoneos xcodebuild build",
    "npx expo run:ios",
    "npx -y expo run:ios --device iPhone",
    "bunx expo run:ios",
    "pnpm exec expo run:ios",
    "yarn expo run:ios",
    "npm exec -- expo run:ios",
    "expo run:ios",
    "detox test",
    "npx detox build",
    "pnpm exec detox test",
    "maestro test",
    "maestro test flow.yaml",
    "yarn maestro test",
    "npx xcodebuildmcp",
    "npm exec xcodebuildmcp",
    "heavy xcrun simctl boot X",
    "caffeinate -i xcrun simctl boot X",
    "bash -c 'npx expo run:ios'",
    "echo ok && detox test",
)

ACCEPTANCE_COMMANDS = (
    "xcrun simctl boot X",
    "heavy xcodebuild -sdk iphonesimulator",
    "npx expo run:ios",
    "detox test",
    "maestro test",
)

ALLOWED_ON_M4_COMMANDS = (
    "heavy xcodebuild -scheme MacApp build",
    "heavy xcodebuild -sdk macosx -scheme MacApp build",
    "heavy xcodebuild -destination 'platform=macOS' test",
    "heavy xcodebuild -version",
    "heavy xcrun --sdk macosx xcodebuild build",
    "xcrun simctl list",
    "xcrun simctl shutdown all",
    "xcrun --find xcodebuild",
    "npx expo run:android",
    "npx expo start",
    'echo "xcrun simctl boot X"',
    "git commit -m 'deny xcodebuild -sdk iphonesimulator and maestro test'",
)

PI_HARNESS = """
const guard = await import(process.argv[2]);
const events = JSON.parse(await Bun.file(process.argv[3]).text());
const baseEnv = { ...process.env };
let handler;
guard.default({ on: (name, fn) => { if (name === "tool_call") handler = fn; } });
const out = [];
for (const item of events) {
  for (const key of Object.keys(process.env)) if (!(key in baseEnv)) delete process.env[key];
  Object.assign(process.env, baseEnv, item.env || {});
  const ctx = {
    cwd: item.cwd,
    mode: item.mode || "tui",
    ui: { confirm: async () => true },
    sessionManager: { getSessionId: () => "s-ios" },
  };
  const decision = await handler(item.event, ctx);
  out.push(decision ? decision.reason : null);
}
console.log(JSON.stringify(out));
"""


def _find_bun():
    found = shutil.which("bun")
    if found:
        return Path(found)
    candidate = Path.home() / ".bun/bin/bun"
    return candidate if candidate.is_file() else None


class IosOnM4ClaudeGuardProofTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="deny-ios-m4-claude-", dir=TMP))
        self.addCleanup(shutil.rmtree, self.home, True)

    def _run_hook(self, payload, *, chip="Apple M4 Pro", sysctl_rc=0, sysctl_exc=None):
        output = io.StringIO()
        env = {
            "HOME": str(self.home),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        }

        def fake_run(argv, **kwargs):
            if argv and argv[0] == hook_module.SYSCTL_BIN:
                if sysctl_exc is not None:
                    raise sysctl_exc
                return subprocess.CompletedProcess(argv, sysctl_rc, chip + "\n" if chip else "", "")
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
        return json.loads(output.getvalue())["hookSpecificOutput"] if output.getvalue().strip() else None

    def test_spec_and_hook_register_ios_on_m4_family_and_mcp_matcher(self):
        self.assertEqual(SPEC["families"]["ios_on_m4"]["mode"], "deny")
        self.assertEqual(hook_module.FAMILY_MODES["ios_on_m4"], "deny")
        matcher = re.compile(SPEC["claude_code"]["hook"]["matcher"])
        self.assertTrue(matcher.search("Bash"))
        self.assertTrue(matcher.search("mcp__xcodebuildmcp__boot_sim"))
        self.assertTrue(matcher.search("mcp__XcodeBuildMCP__build_sim"))
        self.assertFalse(matcher.search("WebFetch"))

    def test_claude_guard_denies_ios_commands_and_mcp_on_m4(self):
        for chip in ("Apple M4 Pro", "Apple M4 Max", "Apple M3 Max", "Apple M10"):
            for cmd in IOS_DENIED_COMMANDS:
                with self.subTest(chip=chip, cmd=cmd):
                    res = self._run_hook(
                        {"tool_name": "Bash", "tool_input": {"command": cmd}, "permission_mode": "default"},
                        chip=chip,
                    )
                    self.assertIsNotNone(res, cmd)
                    self.assertEqual(res["permissionDecision"], "deny", cmd)
                    self.assertIn("[ios_on_m4]", res["permissionDecisionReason"])
                    self.assertIn("M1", res["permissionDecisionReason"])
        for tool_name in ("mcp__xcodebuildmcp__boot_sim", "mcp__XcodeBuildMCP__build_sim"):
            with self.subTest(tool_name=tool_name):
                res = self._run_hook(
                    {"tool_name": tool_name, "tool_input": {"simulatorUuid": "SIM-1"}, "permission_mode": "default"},
                    chip="Apple M4 Pro",
                )
                self.assertIsNotNone(res)
                self.assertEqual(res["permissionDecision"], "deny")
                self.assertIn("[ios_on_m4]", res["permissionDecisionReason"])
                self.assertIn("M1", res["permissionDecisionReason"])
        audit_path = self.home / ".local/state/mac-ops/deny-audit.jsonl"
        rows = [json.loads(line) for line in audit_path.read_text().splitlines()]
        self.assertTrue(any(r["family"] == "ios_on_m4" and r["decision"] == "deny" for r in rows))

    def test_claude_guard_allows_ios_commands_and_mcp_on_m1(self):
        for chip in ("Apple M1", "Apple M1 Pro", "Apple M1 Max", "Apple M1 Ultra"):
            for cmd in IOS_DENIED_COMMANDS:
                with self.subTest(chip=chip, cmd=cmd):
                    res = self._run_hook({"tool_name": "Bash", "tool_input": {"command": cmd}}, chip=chip)
                    self.assertIsNone(res, cmd)
            res = self._run_hook(
                {"tool_name": "mcp__xcodebuildmcp__boot_sim", "tool_input": {}},
                chip=chip,
            )
            self.assertIsNone(res)

    def test_claude_guard_switch_file_allows_ios_but_still_denies_force_push(self):
        switch = self.home / ".local/state/mac-ops/ios-on-laptop"
        for cmd in ("xcrun simctl boot X", "heavy xcodebuild -sdk iphonesimulator build"):
            with self.subTest(switch=False, cmd=cmd):
                res = self._run_hook({"tool_name": "Bash", "tool_input": {"command": cmd}}, chip="Apple M4 Pro")
                self.assertIsNotNone(res)
                self.assertEqual(res["permissionDecision"], "deny")
                self.assertIn("[ios_on_m4]", res["permissionDecisionReason"])
        mcp_off = self._run_hook({"tool_name": "mcp__xcodebuildmcp__boot_sim", "tool_input": {}}, chip="Apple M4 Pro")
        self.assertIsNotNone(mcp_off)
        self.assertEqual(mcp_off["permissionDecision"], "deny")
        self.assertIn("[ios_on_m4]", mcp_off["permissionDecisionReason"])

        switch.parent.mkdir(parents=True, exist_ok=True)
        switch.write_text("")
        for cmd in ("xcrun simctl boot X", "heavy xcodebuild -sdk iphonesimulator build"):
            with self.subTest(switch=True, cmd=cmd):
                self.assertIsNone(self._run_hook({"tool_name": "Bash", "tool_input": {"command": cmd}}, chip="Apple M4 Pro"))
        self.assertIsNone(self._run_hook({"tool_name": "mcp__xcodebuildmcp__boot_sim", "tool_input": {}}, chip="Apple M4 Pro"))

        push_res = self._run_hook({"tool_name": "Bash", "tool_input": {"command": "git push --force"}}, chip="Apple M4 Pro")
        self.assertIsNotNone(push_res)
        self.assertEqual(push_res["permissionDecision"], "deny")
        self.assertIn("force_push", push_res["permissionDecisionReason"])

    def test_claude_guard_allows_macos_builds_and_simulator_reads_on_m4(self):
        for cmd in ALLOWED_ON_M4_COMMANDS:
            with self.subTest(cmd=cmd):
                self.assertIsNone(
                    self._run_hook({"tool_name": "Bash", "tool_input": {"command": cmd}}, chip="Apple M4 Pro"),
                    cmd,
                )

    def test_claude_guard_denies_when_chip_cannot_be_read(self):
        failure_cases = (
            ("nonzero", {"chip": "", "sysctl_rc": 1}),
            ("empty", {"chip": "", "sysctl_rc": 0}),
            ("missing_binary", {"sysctl_exc": FileNotFoundError("no sysctl")}),
            ("timeout", {"sysctl_exc": subprocess.TimeoutExpired(["sysctl"], 5)}),
        )
        for label, kwargs in failure_cases:
            for cmd in ACCEPTANCE_COMMANDS:
                with self.subTest(case=label, cmd=cmd):
                    res = self._run_hook({"tool_name": "Bash", "tool_input": {"command": cmd}}, **kwargs)
                    self.assertIsNotNone(res)
                    self.assertEqual(res["permissionDecision"], "deny")
                    self.assertIn("[ios_on_m4]", res["permissionDecisionReason"])
            with self.subTest(case=label, macos="allowed"):
                self.assertIsNone(
                    self._run_hook({"tool_name": "Bash", "tool_input": {"command": "heavy xcodebuild -scheme MacApp build"}}, **kwargs)
                )


class IosOnM4PiGuardProofTests(unittest.TestCase):
    def setUp(self):
        self.bun = _find_bun()
        if self.bun is None:
            self.fail("bun runtime is required to execute the installed pi deny-guard.ts")
        self.home = Path(tempfile.mkdtemp(prefix="deny-ios-m4-pi-", dir=TMP))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.installer = install_deny_rules.Installer(self.home)
        settings = self.home / ".claude/settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"permissions": {"allow": []}}))
        for name in ("agent-openai-api", "agent-anthropic-api"):
            d = self.home / ".pi" / name
            d.mkdir(parents=True)
            (d / "AGENTS.md").write_text("existing\n")
        self.installer.install(SPEC)
        self.guard = self.installer.guard_targets(SPEC)[0]
        self.hook = self.installer.hook_target(SPEC)
        self.base_hook_text = self.hook.read_text()

    def _set_fake_sysctl(self, body):
        fake = self.home / "fake-sysctl"
        fake.write_text("#!/bin/sh\n" + body + "\n")
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        patched = self.base_hook_text.replace('SYSCTL_BIN = "/usr/sbin/sysctl"', f'SYSCTL_BIN = {json.dumps(str(fake))}')
        self.assertNotEqual(patched, self.base_hook_text)
        self.hook.write_text(patched)
        self.hook.chmod(0o700)

    def _eval_pi(self, events):
        (self.home / "events.json").write_text(json.dumps(events))
        (self.home / "harness.ts").write_text(PI_HARNESS)
        env = dict(os.environ)
        env["HOME"] = str(self.home)
        proc = subprocess.run(
            [str(self.bun), str(self.home / "harness.ts"), str(self.guard), str(self.home / "events.json")],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_pi_guard_denies_on_m4_and_unreadable_chip_allows_on_m1_and_allows_macos(self):
        events = [
            *({"cwd": str(self.home), "event": {"toolName": "bash", "input": {"command": cmd}}} for cmd in ACCEPTANCE_COMMANDS),
            {"cwd": str(self.home), "event": {"toolName": "bash", "input": {"command": 'heavy xcodebuild -destination "platform=iOS Simulator,name=iPhone 18" test'}}},
            {"cwd": str(self.home), "event": {"toolName": "mcp__xcodebuildmcp__boot_sim", "input": {"simulatorUuid": "SIM-1"}}},
            {"cwd": str(self.home), "event": {"toolName": "bash", "input": {"command": "heavy xcodebuild -scheme MacApp build"}}},
            {"cwd": str(self.home), "event": {"toolName": "bash", "input": {"command": "heavy xcodebuild -sdk macosx build"}}},
            {"cwd": str(self.home), "event": {"toolName": "bash", "input": {"command": "xcrun simctl list"}}},
        ]
        ios_count = len(ACCEPTANCE_COMMANDS) + 2

        self._set_fake_sysctl('echo "Apple M4 Pro"')
        m4_out = self._eval_pi(events)
        for idx in range(ios_count):
            self.assertIsNotNone(m4_out[idx], events[idx])
            self.assertIn("[ios_on_m4]", m4_out[idx])
            self.assertIn("M1", m4_out[idx])
        for idx in range(ios_count, len(events)):
            self.assertIsNone(m4_out[idx], events[idx])

        self._set_fake_sysctl("exit 1")
        unreadable_out = self._eval_pi(events)
        for idx in range(ios_count):
            self.assertIsNotNone(unreadable_out[idx], events[idx])
            self.assertIn("[ios_on_m4]", unreadable_out[idx])
        for idx in range(ios_count, len(events)):
            self.assertIsNone(unreadable_out[idx], events[idx])

        self._set_fake_sysctl('echo "Apple M1 Pro"')
        m1_out = self._eval_pi(events)
        for idx, reason in enumerate(m1_out):
            self.assertIsNone(reason, f"expected allow on M1 for {events[idx]}, got {reason}")

    def test_pi_guard_real_sysctl_matches_host_and_fails_closed_without_hook(self):
        chip = subprocess.run(
            ["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout.strip()
        is_m1 = bool(hook_module.M1_CHIP_RE.fullmatch(chip))
        events = [
            {"cwd": str(self.home), "event": {"toolName": "bash", "input": {"command": "xcrun simctl boot X"}}},
            {"cwd": str(self.home), "event": {"toolName": "mcp__xcodebuildmcp__boot_sim", "input": {}}},
            {"cwd": str(self.home), "event": {"toolName": "bash", "input": {"command": "heavy xcodebuild -scheme MacApp build"}}},
        ]
        real_out = self._eval_pi(events)
        if is_m1:
            self.assertEqual(real_out, [None, None, None])
        else:
            self.assertIn("[ios_on_m4]", real_out[0] or "")
            self.assertIn("[ios_on_m4]", real_out[1] or "")
            self.assertIsNone(real_out[2])

        self.hook.unlink()
        missing_out = self._eval_pi([
            {"cwd": str(self.home), "event": {"toolName": "mcp__xcodebuildmcp__boot_sim", "input": {}}},
        ])
        self.assertIn("did not run", missing_out[0] or "")


if __name__ == "__main__":
    unittest.main()
