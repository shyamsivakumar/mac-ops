"""Empirical proof tests for #1386: guard checks commands, not coordq/t3mcp payload prose."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / "coordinator/pi/extensions/coordinator.ts"
BUN = shutil.which("bun")

DEPLOY_WHY = "deploys and infra go through T3 threads under an approval"

ALLOWED_DISPATCH_PROSE = [
    # Single-quoted JSON payloads mentioning hosting CLIs, deploy, and other prose keywords
    'coordq start \'{"taskType": "rca", "message": "Read-only RCA: why did `vercel` deploy fail and why did fly.io time out?"}\'',
    'coordq start \'{"taskType": "rca", "message": "Check \\"vercel\\" and \\"flyctl\\" logs; don\'\\\'\'t run deploy or npm install or rm -rf dist"}\'',
    '~/.local/bin/coordq start \'{"taskType": "rca", "message": "Compare railway, netlify, heroku, wrangler, terraform, pulumi, alchemy configs"}\'',
    "t3mcp call t3_thread_send '{\"threadId\": \"t1\", \"message\": \"Read-only RCA of `vercel` deploy and `fly` status (do not sudo or rm /tmp/x)\"}'",
    "hc send t56 'vercel deploy RCA queued; no deploy executed'",
    "coordq start --message='Read-only RCA of `vercel` deploy logs' --priority 800",
    # Multiline single-quoted payload (bash expands nothing inside '...')
    "coordq start '{\"taskType\": \"rca\", \"message\": \"line 1: check `vercel` logs\nline 2: do not run fly deploy\"}'",
    # Quoted heredoc dispatch payload
    "coordq start --message-file - <<'EOF'\nRead-only RCA: inspect why `vercel` deploy failed.\nDo not run `fly deploy`, `npx vercel`, `rm -rf`, `sudo`, or `npm install`.\nEOF",
    # Combined multiline --message= arg + quoted heredoc
    "coordq start --message='note:\nvercel' --message-file - <<'EOF'\ninspect flyctl logs\nEOF",
    "coordq start --message 'Read-only RCA: inspect `vercel` and `fly` logs'",
    "hc send t56 'do not use --force or -f origin or vercel'",
    "${HOME}/.local/bin/hc send t56 'Read-only RCA of `vercel` deploy logs'",
    "$HOME/.local/bin/hc send t56 'Read-only RCA of `flyctl` deploy logs'",
    # Trailing newline after closing heredoc delimiter or single-line command
    "coordq start --message-file - <<'EOF'\nRead-only RCA: inspect `vercel` deploy failure.\nEOF\n",
    "coordq start '{\"taskType\": \"rca\", \"message\": \"check `vercel` logs\"}'\n",
]

BLOCKED_DEPLOY_COMMANDS = [
    "vercel",
    "vercel --prod",
    "npx vercel deploy",
    "bunx flyctl status",
    "fly deploy",
    "terraform apply",
    "coordq start '{}' ; vercel deploy",
    "coordq start '{}' && fly deploy",
    "coordq start '{}' | vercel",
    'coordq start "$(vercel deploy)"',
    'coordq start "vercel deploy"',
    "bash -c 'vercel deploy'",
    "coordq start 'ok'\nvercel deploy",
    "coordq start --message-file - <<'EOF'\nbody\nEOF\nvercel deploy\nEOF",
    "coordq start --message-file - <<'EOF'\nbody\nEOF\nvercel deploy\n",
    "coordq start --message-file - <<-'EOF'\nbody\n\tEOF\nfly deploy\nEOF",
    "coordq start #x <<'EOF'\nvercel deploy\nEOF",
    "coordq start a#b <<'EOF'\nvercel deploy\nEOF",
]


@unittest.skipIf(BUN is None, "bun is not installed")
class GuardDeployProseProofTest(unittest.TestCase):
    def verdicts(self, commands):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "probe.ts"
            script.write_text(
                'import { checkBash } from "%s";\n'
                "const cmds = JSON.parse(process.argv[2]);\n"
                "console.log(JSON.stringify(cmds.map((c: string) => checkBash(c) ?? null)));\n" % EXTENSION
            )
            out = subprocess.run(
                [BUN, "run", str(script), json.dumps(commands)],
                capture_output=True, text=True, timeout=60, check=True,
            )
        return json.loads(out.stdout.strip().splitlines()[-1])

    def test_dispatch_payload_prose_mentioning_hosting_clis_is_allowed(self):
        self.assertEqual(self.verdicts(ALLOWED_DISPATCH_PROSE), [None] * len(ALLOWED_DISPATCH_PROSE))

    def test_real_hosting_cli_commands_and_shell_escapes_stay_blocked(self):
        self.assertEqual(self.verdicts(BLOCKED_DEPLOY_COMMANDS), [DEPLOY_WHY] * len(BLOCKED_DEPLOY_COMMANDS))

    def test_force_flags_quoted_or_unquoted_and_rm_outside_payload_stay_blocked(self):
        force_cmds = [
            "coordq start --force '{\"message\": \"hi\"}'",
            "coordq start '--force' '{\"message\": \"hi\"}'",
            "coordq start --'force' '{\"message\": \"hi\"}'",
            "coordq start '--for'ce '{\"message\": \"hi\"}'",
            "coordq start ''--force '{\"message\": \"hi\"}'",
            "coordq start '--admin' '{\"message\": \"hi\"}'",
            "coordq start '--no-verify' '{\"message\": \"hi\"}'",
            "coordq start '--no-verify=1' '{\"message\": \"hi\"}'",
            "coordq start '-f' origin '{\"message\": \"hi\"}'",
            "coordq start -f 'origin' '{\"message\": \"hi\"}'",
            "coordq start '-f' 'origin' '{\"message\": \"hi\"}'",
            "coordq start -f o'rigin' '{\"message\": \"hi\"}'",
            "coordq start -f 'ori'gin '{\"message\": \"hi\"}'",
            "coordq start -f 'origin/main' '{\"message\": \"hi\"}'",
            "coordq start '+refs/heads/main' '{\"message\": \"hi\"}'",
            "coordq start 'x+refs/heads/main' '{\"message\": \"hi\"}'",
            "hc send t56 '-f' 'origin'",
            "hc send t56 '--force'",
            "hc send t56 '+refs/heads/main'",
        ]
        res = self.verdicts(force_cmds + [
            "coordq start '{\"message\": \"hi\"}' && rm /etc/hosts",
            "rm ~/Code/coordinator/state.json",
        ])
        for i, cmd in enumerate(force_cmds):
            self.assertEqual(res[i], "no --no-verify, --admin or force flags", f"failed on: {cmd}")
        self.assertIn("rm outside temp dirs", res[-2])
        self.assertIn("rm outside temp dirs", res[-1])


if __name__ == "__main__":
    unittest.main()
