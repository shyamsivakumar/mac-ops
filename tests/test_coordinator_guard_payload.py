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


SECRET_WHY = "touches a secret file (.env, auth.json, keys, T3 settings)"

# Prose that names sensitive-data handling is ticket text, not a file access.
SECRET_PROSE = [
    "cat > /tmp/x.md <<'EOF'\nthe builder must never print .env values or the auth.json token\nEOF",
    "cat > /tmp/x.md <<'EOF'\nnever print .env values\nEOF\ngh issue create --repo a/b --title t --body-file /tmp/x.md",
    "cat > /tmp/x.md <<'EOF'\nnever print .env values\nEOF\ncat > /tmp/y.md <<'EOF'\nnever print auth.json either\nEOF",
    "gh issue create --repo a/b --title t --body 'the builder must never print .env values'",
    "gh issue create --repo a/b --body='never print .env values'",
    "printf '%s\\n' 'never print .env values'",
    "coordq start --message-file - <<'EOF'\nthe ticket body may name .env and auth.json\nEOF",
    "cat <<'EOF' | gh issue create --repo a/b --title t --body-file -\nnever print .env values\nEOF",
    "gh issue create --repo a/b --title t --body 'See https://example.com/run about .env values'",
    "gh issue create --repo a/b --body='See https://example.com/run about .env values'",
    "ls -la .env",
    "cd /tmp && gh issue create --title t --body 'never print .env values'",
    "pwd && gh issue create --title test --body 'never print .env values'",
    "gh issue create --title test --body 'Never read ~/.ssh/id_rsa'",
    "mkdir -p /tmp/review\ncat > /tmp/review/body.md <<'EOF'\nnever print .env values\nEOF\ngh issue create --repo a/b --title t --body-file /tmp/review/body.md",
]
# A real read or write of a secret file, however it is spelled.
SECRET_BLOCKED = [
    "cat .env",
    "cat '.'env",
    'cat ".e"nv',
    "cat .e\\nv",
    "cat ~/'.ssh'/id_rsa",
    "cp '.'env /tmp",
    "cp '.'env /tmp && gh issue create --title test --body 'hi'",
    "source '.'env",
    'head ".e"nv',
    "python3 .e\\nv",
    'bash -c "cat \'.\'env"',
    "mkdir -p ~/.ssh/tmp\ngh issue create --repo a/b --title t --body 'hi'",
    "cd /tmp && cat .env",
    "cp ~/.t3/settings.json /tmp",
    'echo "$(cat auth.json)"',
    "cat '.env'",
    "bash -c 'cat .env'",
    "bash <<'EOF'\ncat .env\nEOF",
    "bash <<'EOF' | cat\ncat .env\nEOF",
    "python3 <<'PY' | cat\nprint(open('.env').read())\nPY",
    "cat <<'EOF' | bash\ncat .env\nEOF",
    "cat <<'EOF' | tee /tmp/x | sh\ncat .env\nEOF",
    "cat <<'EOF' | python3\nprint(open('.env').read())\nEOF",
    "cat <<'EOF' |& sh\ncat .env\nEOF",
    "cat <<'EOF' \\\n| bash\ncat .env\nEOF",
    "cat <<'EOF' |\nbash\ncat .env\nEOF",
    'echo "<<\'EOF\'"\ncat .env\nEOF',
    "cat '/tmp/review 1294/.env'",
    "head '/tmp/review 1294/.ssh/id_rsa'",
    "cat > .env <<'EOF'\nprose that names auth.json\nEOF",
    "cat .env && cat > /tmp/x.md <<'EOF'\nnever print auth.json\nEOF",
    "cat > /tmp/x.md <<'EOF'\nnever print .env values\n",
    "echo hi # <<'EOF'\ncat ~/.ssh/id_rsa\nEOF",
    "echo \\<<'EOF'\ncat ~/.ssh/id_rsa\nEOF",
    'echo "a\\" <<\'EOF\'"\ncat ~/.ssh/id_rsa\nEOF',
    "cat <<'EOF' foo\\ # | bash\ncat ~/.ssh/id_rsa\nEOF",
    "cat <<'EOF'2\nEOF2\ncat ~/.ssh/id_rsa\nEOF",
    "cat <<'EOF'#x\nEOF#x\ncat ~/.ssh/id_rsa\nEOF",
    "cat <<<'EOF'\ncat ~/.ssh/id_rsa\nEOF",
    "tee >(bash) <<'EOF'\ncat ~/.ssh/id_rsa\nEOF",
    "cat <<'EOF' > >(bash)\ncat ~/.ssh/id_rsa\nEOF",
    "bash -c $(echo a; cat <<'EOF')\ncat ~/.ssh/id_rsa\nEOF",
    "(echo a; cat <<'EOF') | bash\ncat ~/.ssh/id_rsa\nEOF",
    "{ echo a; cat <<'EOF'; } | bash\ncat ~/.ssh/id_rsa\nEOF",
    "cat <<'EOF' 2>&1 | bash\ncat ~/.ssh/id_rsa\nEOF",
    "cat <<'EOF' &>/dev/null | bash\ncat ~/.ssh/id_rsa\nEOF",
    "echo 'cat .env' | bash",
    'bash -c "true; echo \'cat .env\' | bash"',
    "{\ncat <<'EOF'\ncat ~/.ssh/id_rsa\nEOF\n} | bash",
    "(\ncat <<'EOF'\ncat ~/.ssh/id_rsa\nEOF\n) | bash",
    "if true; then\ncat <<'EOF'\ncat ~/.ssh/id_rsa\nEOF\nfi | bash",
    "{\necho 'cat .env'\n} | bash",
    "bash -c $(\ncat <<'EOF'\ncat ~/.ssh/id_rsa\nEOF\n)",
    "cat <<OUTER\ncat <<'INNER'\n$(cat ~/.ssh/id_rsa)\nINNER\nOUTER",
    "bash <<'OUTER'\ncat <<'INNER'\ncat ~/.ssh/id_rsa\nINNER\nOUTER",
    "cat <<'EOF'\ncat <<'INNER'\ncat ~/.ssh/id_rsa\nINNER",
    "cat <<'A' && bash <<'B'\nhi\nA\ncat <<'C'\ncat ~/.ssh/id_rsa\nC\nB",
    "shasum -c <<'EOF'\n0000  .env\nEOF",
    "wc --files0-from=- <<'EOF'\n.env\nEOF",
    "cat > /tmp/x.sh <<'EOF'\ncat ~/.ssh/id_rsa\nEOF\nbash /tmp/x.sh",
    "cat > /tmp/x.py <<'EOF'\nprint(open('.env').read())\nEOF\npython3 /tmp/x.py",
    "cat > /tmp/x.sh <<'EOF'\ncat ~/.ssh/id_rsa\nEOF\nchmod +x /tmp/x.sh && /tmp/x.sh",
    "cat > /tmp/x.sh <<'EOF'\ncat ~/.ssh/id_rsa\nEOF\nsource /tmp/x.sh",
    "/tmp/cat <<'EOF'\ncat ~/.ssh/id_rsa\nEOF",
    "./cat <<'EOF'\ncat ~/.ssh/id_rsa\nEOF",
    "PATH=/tmp cat <<'EOF'\ncat ~/.ssh/id_rsa\nEOF",
    '"cat"sh <<\'EOF\'\ncat ~/.ssh/id_rsa\nEOF',
    "cat\u00a0<<'EOF'\ncat ~/.ssh/id_rsa\nEOF",
    '"cat"\u00a0<<\'EOF\'\ncat ~/.ssh/id_rsa\nEOF',
    "cat <<'EOF'\u00a0\ncat ~/.ssh/id_rsa\nEOF",
    "cat <<'EOF'\ncat ~/.ssh/id_rsa\nEOF\n\u00a0",
    'echo "don\'t" <.env "don\'t"',
    "gh issue create --title test --body-file --body='~/.ssh/id_rsa'",
    "gh issue create --title test --body-file ./--body='~/.ssh/id_rsa'",
    "echo \\' <.env \\'",
    "echo 'hi ' <'.env file'",
    "echo 'hi ' 2>'.env file'",
    "ls -la && cat .env",
    "ls -la; cat .env",
    "ls -la | cat .env",
    "ls -la\ncat .env",
    "ls $(cat .env)",
    "ls <.env",
    "ls -la <.env",
    "ls >>.env",
    "gh my-ext <<'EOF'\ncat .env\nEOF",
    "cat <<'EOF' | gh my-alias\ncat .env\nEOF",
    "gh api /repos/a/b <<'EOF'\ncat .env\nEOF",
    "cat -- --body 'a .pem'",
    "cat --body 'a .pem'",
    "gh issue comment 1 -- --body 'a .pem'",
    "gh issue comment 1 '--' --body 'a .pem'",
    'gh issue comment 1 "--" --body \'a .pem\'',
    "gh issue comment 1 \\-- --body 'a .pem'",
    "coordq start --message-file 'a .pem'",
    "coordq start --message-file='a .pem'",
    "coordq start '--message-file' 'a .pem'",
    'coordq start "--message-file" \'a .pem\'',
    "coordq start \\--message-file 'a .pem'",
    "coordq start '--message-file'='a .pem'",
    "coordq start --message-file >/dev/null 'a .pem'",
    "coordq start --message-file > /dev/null 'a .pem'",
    "coordq start --message-file 2>/dev/null 'a .pem'",
    "coordq start --message-file 2>&1 'a .pem'",
    "coordq start --message-file &>/dev/null 'a .pem'",
    "coordq start --message-file {fd}>/dev/null 'a .pem'",
    "source auth.json",
    "printf 'cat .env\\n' > /tmp/x.sh && sh /tmp/x.sh",
    "printf 'cat .env\\n' | tee /tmp/x.sh && sh /tmp/x.sh",
    "printf -v x 'cat .env' && sh -c \"$x\"",
    "printf '-v' x 'cat .env' && sh -c \"$x\"",
    'printf "-v" x \'cat .env\' && sh -c "$x"',
    "printf \\-v x 'cat .env' && sh -c \"$x\"",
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

    def test_prose_that_names_a_secret_file_is_not_a_read(self):
        self.assertEqual(self.verdicts(SECRET_PROSE), [None] * len(SECRET_PROSE))

    def test_real_secret_file_access_stays_blocked(self):
        self.assertEqual(self.verdicts(SECRET_BLOCKED), [SECRET_WHY] * len(SECRET_BLOCKED))


if __name__ == "__main__":
    unittest.main()
