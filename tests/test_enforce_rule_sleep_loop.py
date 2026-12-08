"""Proof for MO-2125 (#2186): block sleep polling loops in agent shell commands.

Verifies the `sleep_loop` deny family in runtime/agents/deny-rules.json and
runtime/agents/deny-merge-guard.py (Claude Code PreToolUse hook; pi delegates
Bash here via deny-guard.ts).
"""

import importlib.util
import io
import json
import os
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


hook_module = _load_module("deny_merge_guard_sleep_loop_proof", HOOK_PATH)
SPEC = json.loads(SPEC_PATH.read_text())

# Evidence from seshi:0dab449b / 2977bcdf (rule-sleep-loop lesson).
DENIED_COMMANDS = (
    "for i in $(seq 1 58); do if ssh m1 'grep -q FINAL_DONE /tmp/x'; then break; fi; sleep 10; done",
    "F=/tmp/x; for i in $(seq 1 55); do [ -s $F ] && break; sleep 10; done; tail -30 $F",
    "until [ -s /tmp/x ]; do sleep 10; done; tail -30 /tmp/x",
    "while true; do sleep 15; done",
    "sleep 240; cat /tmp/x",
    "sleep 60; ssh m1 'tail -2 log'",
    "sleep 10",
    "sleep 10s",
    "sleep 1m",
    "sleep 5 5",
    "bash -c 'sleep 30; echo done'",
    "heavy sleep 20",
    "timeout 600 sleep 12",
)

ALLOWED_COMMANDS = (
    "sleep 1; echo started",
    "sleep 2; echo ok",
    "sleep 9",
    "until [ -s /tmp/x ]; do sleep 5; done",
    "until [ -s /tmp/x ]; do sleep 2; done; tail -1 /tmp/x",
    'echo "sleep 10"',
    "git commit -m 'avoid sleep 10 loops'",
    "python3 -c 'import time; time.sleep(30)'",
    "ls /tmp",
)


class SleepLoopGuardProofTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="deny-sleep-loop-", dir=TMP))
        self.addCleanup(__import__("shutil").rmtree, self.home, True)

    def _run_hook(self, payload):
        output = io.StringIO()
        env = {"HOME": str(self.home), "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        cwd = os.getcwd()
        try:
            os.chdir(self.home)
            with (
                mock.patch.dict(os.environ, env, clear=True),
                mock.patch("sys.stdin", io.StringIO(json.dumps(payload))),
                mock.patch("sys.stdout", output),
            ):
                self.assertEqual(hook_module.main(), 0)
        finally:
            os.chdir(cwd)
        text = output.getvalue().strip()
        return json.loads(text)["hookSpecificOutput"] if text else None

    def test_spec_and_hook_register_sleep_loop_family(self):
        self.assertEqual(SPEC["families"]["sleep_loop"]["mode"], "deny")
        self.assertEqual(hook_module.FAMILY_MODES["sleep_loop"], "deny")
        self.assertEqual(hook_module.SLEEP_MIN_SECONDS, 10)

    def test_denies_sleep_polling_loops_and_long_sleeps(self):
        for cmd in DENIED_COMMANDS:
            with self.subTest(cmd=cmd):
                res = self._run_hook(
                    {"tool_name": "Bash", "tool_input": {"command": cmd}, "permission_mode": "default"}
                )
                self.assertIsNotNone(res, cmd)
                self.assertEqual(res["permissionDecision"], "deny", cmd)
                self.assertIn("[sleep_loop]", res["permissionDecisionReason"], cmd)
                self.assertIn("Monitor", res["permissionDecisionReason"], cmd)
        audit_path = self.home / ".local/state/mac-ops/deny-audit.jsonl"
        rows = [json.loads(line) for line in audit_path.read_text().splitlines()]
        self.assertTrue(any(r["family"] == "sleep_loop" and r["decision"] == "deny" for r in rows))

    def test_allows_brief_sleep_and_prose(self):
        for cmd in ALLOWED_COMMANDS:
            with self.subTest(cmd=cmd):
                self.assertIsNone(
                    self._run_hook({"tool_name": "Bash", "tool_input": {"command": cmd}}),
                    cmd,
                )

    def test_decide_matches_learner_threshold(self):
        deny = hook_module.decide("for i in $(seq 1 58); do sleep 10; done", ".", None, "default")
        self.assertEqual(deny["decision"], "deny")
        self.assertIn("sleep_loop", deny["families"])
        self.assertIsNone(hook_module.decide("sleep 9", ".", None, "default"))
        self.assertIsNone(hook_module.decide('echo "sleep 99"', ".", None, "default"))


if __name__ == "__main__":
    unittest.main()
