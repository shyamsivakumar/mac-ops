import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(os.environ.get("TMPDIR", tempfile.gettempdir()))
HOOK = ROOT / "runtime/agents/deny-merge-guard.py"
SPEC = json.loads((ROOT / "runtime/agents/deny-rules.json").read_text())


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


install_mod = _load("install_deny_rules_gh_pr", ROOT / "scripts/install_deny_rules.py")
hook_mod = _load("deny_merge_guard_gh_pr", HOOK)

DENIED_BASH = (
    "gh pr view 1938 --json body,comments,reviews",
    "gh -R shyamsivakumar/mac-ops pr list",
    "gh --repo=shyamsivakumar/mac-ops pr checks 1938",
    "gh --hostname github.com pr diff 1938",
    "gh pr create --title T --body B",
    "gh pr edit 1938 --title T",
    "gh pr comment 1938 -b ok",
    "gh pr review 1938 --approve",
    "gh pr merge 1938 --squash",
    "gh co 1938",
    "gh run view 99 --log-failed",
    "gh -R shyamsivakumar/mac-ops run list",
    "gh run watch 99",
    "gh run rerun 99 --failed",
    "heavy gh pr checks 1938",
    "timeout 30 gh run view 99",
    "GH_PAGER=cat env gh pr view 1938",
    "/opt/homebrew/bin/gh pr view 1938",
    "bash -lc 'gh pr view 1938'",
    'eval "gh run view 99"',
    'echo "$(gh pr view 1938)"',
    "cd /tmp && gh pr view 1938",
)
ALLOWED_BASH = (
    "gh issue view 2185",
    "gh -R shyamsivakumar/mac-ops issue list",
    "gh api repos/shyamsivakumar/mac-ops/pulls/1938",
    "gh repo view",
    "gh auth status",
    'git commit -m "block gh pr view and gh run view"',
    'echo "gh pr view 1938"',
    "cat <<'EOF'\ngh pr view 1938\ngh run view 99\nEOF",
)
SESHI_EXEC_WITNESSES = (
    {
        "input": (
            "text((await tools.exec_command({cmd:`gh pr view 1938 --json "
            "body,comments,reviews,latestReviews,reviewDecision,statusCheckRollup,"
            "headRefOid,headRefName,baseRefName,state,mergeStateStatus,labels,title,url`}))"
            ".structuredContent.output)"
        )
    },
    {
        "input": (
            "const cmds = [\n"
            "  `gh pr view 1941 -R shyamsivakumar/mac-ops --json number,title,state,reviews`,\n"
            "  `git status -sb && git log --oneline -n 5`\n"
            "];\n"
            "const outs = await Promise.all(cmds.map(cmd => tools.exec_command({ cmd })));"
        )
    },
    {"input": 'await tools.exec_command({cmd: "echo ok\\ngh run view 99 --log-failed"})'},
    {"command": ["gh", "pr", "view", "1944", "-R", "shyamsivakumar/mac-ops"]},
    {"input": 'await tools.exec_command({cmd: "gh " + "pr view 1938"})'},
    {"input": "await tools.exec_command({cmd: `gh ${'pr'} view 1938`})"},
    {"input": 'execFile("gh", ["-R", "shyamsivakumar/mac-ops", "run", "list"])'},
    {"input": 'await tools.exec_command({cmd: ["gh", "pr", "view", "1"].join(" ")})'},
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
    sessionManager: { getSessionId: () => "s1" },
  };
  const decision = await handler({ toolName: "bash", input: { command: item.cmd } }, ctx);
  out.push(decision ? decision.reason : null);
}
console.log(JSON.stringify(out));
"""


class EnforceRuleGhPrCliTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="gh-pr-cli-test-", dir=TMP))
        self.wt = self.home / ".t3/worktrees/mac-ops/t3-witness"
        self.plain = self.home / "Code/mac-ops"
        self.wt.mkdir(parents=True)
        self.plain.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def base_env(self, **extra):
        drop = {
            "MAC_OPS_ROLE",
            "CLAUDE_PROJECT_DIR",
            "MAC_OPS_PR_MCP_TOOLS",
            "MAC_OPS_DENY_RUNTIME",
            "COORDINATOR_TEST_ISOLATION_DIR",
            *hook_mod.T3_MCP_ENVS,
        }
        env = {k: v for k, v in os.environ.items() if k not in drop}
        env["HOME"] = str(self.home)
        env.update(extra)
        return env

    def run_hook(self, payload, **env_extra):
        out = io.StringIO()
        prev = os.getcwd()
        try:
            os.chdir(self.plain)
            with mock.patch.dict(os.environ, self.base_env(**env_extra), clear=True), \
                    mock.patch("sys.stdin", io.StringIO(json.dumps(payload))), \
                    mock.patch("sys.stdout", out):
                self.assertEqual(hook_mod.main(), 0)
        finally:
            os.chdir(prev)
        return json.loads(out.getvalue())["hookSpecificOutput"] if out.getvalue().strip() else None

    def test_spec_and_matcher_register_gh_pr_cli_and_exec(self):
        self.assertEqual(SPEC["families"]["gh_pr_cli"]["mode"], "deny")
        self.assertEqual(hook_mod.FAMILY_MODES["gh_pr_cli"], "deny")
        matcher = re.compile(SPEC["claude_code"]["hook"]["matcher"])
        for tool in ("Bash", "exec", "mcp__executor__exec", "Read", "mcp__XcodeBuildMCP__build"):
            self.assertTrue(matcher.search(tool), tool)
        self.assertFalse(matcher.search("WebFetch"))

    def test_active_pr_mcp_blocks_bash_and_seshi_exec_witnesses(self):
        for cmd in DENIED_BASH:
            payload = {
                "tool_name": "Bash",
                "tool_input": {"command": cmd},
                "cwd": str(self.wt),
                "permission_mode": "default",
            }
            res = self.run_hook(payload)
            self.assertEqual((res or {}).get("permissionDecision"), "deny", cmd)
            reason = res["permissionDecisionReason"]
            for token in ("[gh_pr_cli]", "pull_request_read", "ci_logs"):
                self.assertIn(token, reason)
        for idx, tool_input in enumerate(SESHI_EXEC_WITNESSES):
            tool = "mcp__executor__run" if idx == 3 else "exec"
            res = self.run_hook({"tool_name": tool, "tool_input": tool_input, "cwd": str(self.wt)})
            self.assertEqual((res or {}).get("permissionDecision"), "deny", tool_input)
        cli_payload = {
            "tool_name": "Bash",
            "tool_input": {"command": "gh pr view 1938"},
            "cwd": str(self.wt),
        }
        proc = subprocess.run(
            [sys.executable, str(HOOK)],
            input=json.dumps(cli_payload),
            text=True,
            capture_output=True,
            env=self.base_env(),
            cwd=self.plain,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_activation_signals_and_allowed_commands(self):
        active_cases = (
            (
                {
                    "tool_name": "Bash",
                    "tool_input": {"command": "gh pr view 1"},
                    "cwd": str(self.plain),
                    "mcp_tools": ["mcp__t3-code__pull_request_read"],
                },
                {},
            ),
            (
                {
                    "tool_name": "Bash",
                    "tool_input": {"command": "gh run view 1"},
                    "cwd": str(self.plain),
                    "mcp_servers": {"t3-code": {}},
                },
                {},
            ),
            (
                {"tool_name": "Bash", "tool_input": {"command": "gh pr view 1"}, "cwd": str(self.plain)},
                {"T3_ACP_MCP_ENDPOINT": "http://127.0.0.1:9/mcp"},
            ),
            (
                {"tool_name": "Bash", "tool_input": {"command": "gh pr view 1"}, "cwd": "/tmp"},
                {"CLAUDE_PROJECT_DIR": str(self.wt)},
            ),
            (
                {
                    "tool_name": "Bash",
                    "tool_input": {"command": f"cd {self.wt} && gh pr view 1"},
                    "cwd": str(self.plain),
                },
                {},
            ),
        )
        for payload, env in active_cases:
            self.assertEqual(self.run_hook(payload, **env)["permissionDecision"], "deny")
        for cmd in ALLOWED_BASH:
            self.assertIsNone(
                self.run_hook({"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(self.wt)}),
                cmd,
            )
        benign_exec = {
            "tool_name": "exec",
            "tool_input": {
                "input": (
                    '// avoid gh pr view here\n'
                    'await tools.exec_command({cmd: "git commit -m \'block gh pr view\' && gh issue view 2185"})'
                )
            },
            "cwd": str(self.wt),
        }
        self.assertIsNone(self.run_hook(benign_exec))
        self.assertIsNone(
            self.run_hook(
                {
                    "tool_name": "exec",
                    "tool_input": {"input": 'execFile("gh", ["issue", "view", "2185"])'},
                    "cwd": str(self.wt),
                }
            )
        )
        shutil.rmtree(self.home / ".t3")
        for cmd in ("gh pr view 1938", "gh run view 99"):
            self.assertIsNone(
                self.run_hook({"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(self.plain)}),
                cmd,
            )
        self.assertIsNone(
            self.run_hook(
                {"tool_name": "Bash", "tool_input": {"command": "gh pr view 1938"}, "cwd": str(self.wt)},
                MAC_OPS_PR_MCP_TOOLS="0",
            )
        )

    def test_malformed_inputs_fail_closed_and_pi_guard_enforces(self):
        bad_cases = (
            (
                {"tool_name": "Bash", "tool_input": {"command": "gh pr view 1"}, "cwd": str(self.plain)},
                {"MAC_OPS_PR_MCP_TOOLS": "bogus"},
            ),
            (
                {
                    "tool_name": "Bash",
                    "tool_input": {"command": "gh pr view 1"},
                    "cwd": str(self.plain),
                    "pr_mcp_active": "maybe",
                },
                {},
            ),
            (
                {
                    "tool_name": "Bash",
                    "tool_input": {"command": "gh pr view 1"},
                    "cwd": str(self.plain),
                    "mcp_tools": "pull_request_read",
                },
                {},
            ),
            (
                {
                    "tool_name": "Bash",
                    "tool_input": {"command": "gh pr view 1"},
                    "cwd": str(self.plain),
                    "mcp_servers": 42,
                },
                {},
            ),
            (
                {
                    "tool_name": "exec",
                    "tool_input": {"input": "await tools.exec_command({cmd: `gh pr view 1938})"},
                    "cwd": str(self.wt),
                },
                {},
            ),
            ({"tool_name": "exec", "tool_input": {"command": 123}, "cwd": str(self.wt)}, {}),
        )
        for payload, env in bad_cases:
            self.assertEqual(self.run_hook(payload, **env)["permissionDecision"], "deny")
        bun = Path.home() / ".bun/bin/bun"
        if not bun.is_file():
            return
        (self.home / ".claude").mkdir(parents=True)
        (self.home / ".claude/settings.json").write_text("{}")
        for name in ("agent-openai-api", "agent-anthropic-api"):
            agent_dir = self.home / ".pi" / name
            agent_dir.mkdir(parents=True)
            (agent_dir / "AGENTS.md").write_text("")
        installer = install_mod.Installer(self.home)
        installer.install(SPEC)
        (self.home / "harness.ts").write_text(PI_HARNESS)
        events = [
            {"cmd": "gh pr view 1938", "cwd": str(self.wt)},
            {"cmd": "gh run view 99", "cwd": str(self.wt)},
            {"cmd": "gh pr view 1938", "cwd": str(self.plain)},
        ]
        proc = subprocess.run(
            [
                str(bun),
                str(self.home / "harness.ts"),
                str(installer.guard_targets(SPEC)[0]),
                json.dumps(events),
            ],
            text=True,
            capture_output=True,
            env=self.base_env(),
            cwd=self.plain,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        r0, r1, r2 = json.loads(proc.stdout)
        self.assertIn("pull_request_read", r0)
        self.assertIn("ci_logs", r1)
        self.assertIsNone(r2)
