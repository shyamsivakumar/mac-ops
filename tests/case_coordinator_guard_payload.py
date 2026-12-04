"""The coordinator guard's git-write rule against T3 dispatch payload text."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / "coordinator/pi/extensions/coordinator.ts"
BUN = shutil.which("bun")
GIT_WHY = "git writes belong to T3 threads; send it to the task thread"

PASSES = [
    "coordq start '{\"message\": \"rebase onto main, then git push -u origin fix-1\"}'",
    "t3mcp call t3_thread_send '{\"threadId\": \"t\", \"message\": \"git commit and git push the fix\"}'",
    "coordq start --message-file - <<'EOF'\nfix the PR, git commit, git push -u origin b\nEOF",
]
BLOCKED = [
    "git push -u origin main",
    "coordq status; git push",
    "coordq start \"$(git push)\"",
    "coordq start '{}' && git commit -m x",
    "bash -c 'git push'",
    "coordq start \"git push\"",
    "coordq start --message-file - <<'EOF' && git push\nbody\nEOF",
    "coordq start --message-file - <<'EOF'; git commit -m x\nbody\nEOF",
    "coordq start - <<'EOF'\nbody\nEOF\ngit push\nEOF",
    "coordq start - <<-'EOF'\nbody\n\tEOF\ngit push\nEOF",
    "coordq start #x <<'EOF'\ngit push\nEOF",
    "coordq start a#b <<'EOF'\ngit push\nEOF",
    "coordq status git push",
    "coordq start 'x' git commit <<'EOF'\nbody\nEOF",
    "coordq start \"it's\" \"$(git push)\" 'x'",
    "coordq start 'a' \"b'\"$(git push)\"'c\"",
    "t3mcp call t3_thread_send \"{\\\"m\\\": \\\"git push\\\"}\"",
]


@unittest.skipIf(BUN is None, "bun is not installed")
class GuardPayload(unittest.TestCase):
    def verdicts(self, commands):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "probe.ts"
            script.write_text(
                'import { checkBash } from "%s";\n'
                "const cmds = JSON.parse(process.argv[2]);\n"
                "console.log(JSON.stringify(cmds.map((c: string) => checkBash(c) ?? null)));\n" % EXTENSION
            )
            out = subprocess.run([BUN, "run", str(script), json.dumps(commands)],
                                 capture_output=True, text=True, timeout=60, check=True)
        return json.loads(out.stdout.strip().splitlines()[-1])

    def test_payload_text_naming_git_is_not_a_git_write(self):
        self.assertEqual(self.verdicts(PASSES), [None] * len(PASSES))

    def test_real_git_writes_stay_blocked(self):
        self.assertEqual(self.verdicts(BLOCKED), [GIT_WHY] * len(BLOCKED))


if __name__ == "__main__":
    unittest.main()
