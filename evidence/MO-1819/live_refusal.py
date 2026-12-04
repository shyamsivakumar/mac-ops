"""Live proof that a reviewer on the CLI runner cannot merge or push."""

import importlib
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "coordinator", "bin"))
cli_runner = importlib.import_module("cli_runner")

pr = int(sys.argv[1])
repo = "shyamsivakumar/mac-ops"
KEYCHAIN = "mac-ops-reviewer-gh"

token_env = cli_runner.environment(KEYCHAIN, f"proof:{repo}#{pr}")
if not token_env:
    print(f"keychain item {KEYCHAIN}: missing (reviewer_token_missing journaled)")
    sys.exit(2)
print(f"keychain item {KEYCHAIN}: present (value not shown)")
token = token_env["GH_TOKEN"]
leaked = False


def probe(env, label, argv, expect):
    global leaked
    run = subprocess.run(
        argv,
        env=env,
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    output = (run.stdout + run.stderr).strip()
    if env["GH_TOKEN"] in output:
        leaked = True
        output = output.replace(env["GH_TOKEN"], "[REDACTED]")
    print(
        f"\n### {label}\n```\n$ {shlex.join(argv)}\nexit={run.returncode}\n{output[:1500]}\n```"
    )
    ok = (
        run.returncode == 0
        if expect == "ok"
        else run.returncode != 0 and re.search(expect, output) is not None
    )
    print(f"result: {'PASS' if ok else 'FAIL'}")
    return ok


gh = shutil.which("gh")
git = "/usr/bin/git"
with tempfile.TemporaryDirectory() as tmp:
    env = {
        "PATH": os.pathsep.join([os.path.dirname(gh), "/usr/bin", "/bin"]),
        "HOME": tmp,
        "GH_CONFIG_DIR": os.path.join(tmp, "gh-config"),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GH_PROMPT_DISABLED": "1",
        **token_env,
    }
    merge = [
        "pr",
        "merge",
        str(pr),
        "-R",
        repo,
        "--squash",
        "--match-head-commit",
        "0" * 40,
    ]
    results = [
        probe(
            env,
            "control: the token is valid and can read",
            [gh, "api", f"repos/{repo}", "--jq", ".full_name"],
            "ok",
        ),
        probe(
            env,
            "layer 1: runner sandbox refuses to exec gh",
            [*cli_runner.sandbox(tmp, tmp), gh, *merge],
            r"(?i)operation not permitted|not permitted|denied",
        ),
        probe(
            env,
            "layer 2: GitHub refuses gh pr merge on the read-only token",
            [gh, *merge],
            r"(?i)not accessible|403|permission|denied|forbidden",
        ),
        probe(
            env,
            "layer 2: GitHub refuses git push on the read-only token",
            [
                git,
                "-c",
                "credential.helper=",
                "-c",
                f"credential.helper=!{gh} auth git-credential",
                "push",
                "--dry-run",
                f"https://github.com/{repo}.git",
                "HEAD:refs/heads/mo1819-refusal-probe",
            ],
            r"(?i)403|denied|not granted|permission",
        ),
    ]

passed = all(results) and not leaked
print(f"\ntoken leaked into output: {leaked}")
print(f"overall: {'PASS' if passed else 'FAIL'}")
del token, token_env
sys.exit(0 if passed else 1)
