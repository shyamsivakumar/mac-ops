"""Run a ticket's proof command against a ref in a throwaway worktree."""
import argparse, json, os, re, shlex, shutil, signal, subprocess, sys, tempfile
from contextlib import contextmanager, suppress

SHA = re.compile(r"^[0-9a-f]{40}$")
TIMEOUT = 120
PROOF_LINE = re.compile(r"^\s*(?:\d+\.\s*)?proof command:[ \t]*(.*)$", re.I | re.M)


def parse_body(text):
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if PROOF_LINE.match(line)), None)
    if start is None:
        raise ValueError("the ticket body carries no proof command")
    inline = PROOF_LINE.match(lines[start]).group(1).strip()
    if len(inline) > 1 and inline.startswith("`") and inline.endswith("`"):
        inline = inline.strip("`").strip()
    cmd_lines = [inline] if inline else []
    i = start + 1
    if not cmd_lines and i < len(lines) and lines[i].strip().startswith("```"):
        i += 1
    while i < len(lines):
        line = lines[i]
        if line.strip().startswith("```") or line.strip().lower().startswith(("expected on", "expected red signature")):
            break
        cmd_lines.append(line)
        i += 1
    cmd = "\n".join(cmd_lines).strip()
    if not cmd:
        raise ValueError("the ticket body carries no proof command")
    expected_main = expected_head = signature = None
    for line in lines[i:i + 6]:
        low = line.strip().lower()
        if low.startswith("expected red signature:"):
            signature = line.split(":", 1)[1].strip() or None
        elif low.startswith("expected on main:"):
            expected_main = line.split(":", 1)[1].strip()
        elif low.startswith("expected on the head:"):
            expected_head = line.split(":", 1)[1].strip()
    return {"cmd": cmd, "expected_main": expected_main, "expected_head": expected_head,
            "signature": signature}


def _resolve(repo_dir, ref):
    proc = subprocess.run(["git", "-C", repo_dir, "rev-parse", "--verify", "--end-of-options",
                           f"{ref}^{{commit}}"], capture_output=True, text=True)
    sha = proc.stdout.strip()
    if proc.returncode or not SHA.match(sha):
        print(f"proof_run: cannot resolve {ref!r} to a commit in {repo_dir}", file=sys.stderr)
        raise SystemExit(2)
    return sha


def _execute(cmd, cwd, env, timeout=TIMEOUT):
    proc = subprocess.Popen(["sh", "-c", cmd], cwd=cwd, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, start_new_session=True)
    try:
        output, _ = proc.communicate(timeout=timeout)
        return proc.returncode, output, False
    except subprocess.TimeoutExpired:
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        output, _ = proc.communicate()
        return 124, output, True


@contextmanager
def _checkout(repo_dir, sha):
    tmp = tempfile.mkdtemp(prefix="proof-run-")
    checkout = os.path.join(tmp, "checkout")
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C"}
    for name, key in (("home", "HOME"), ("coordq", "COORDQ_DIR"),
                      ("journal", "COORD_JOURNAL_DIR"), ("tmp", "TMPDIR")):
        env[key] = os.path.join(tmp, name)
        os.makedirs(env[key], exist_ok=True)
    try:
        subprocess.run(["git", "-C", repo_dir, "worktree", "add", "--detach", checkout, sha],
                       check=True, capture_output=True, text=True, timeout=30)
        yield checkout, env
    finally:
        subprocess.run(["git", "-C", repo_dir, "worktree", "remove", "--force", checkout],
                       capture_output=True, text=True)
        shutil.rmtree(tmp, ignore_errors=True)

def run(mode, repo_dir, ref, cmd, signature=None, record=None):
    sha = _resolve(repo_dir, ref)
    with _checkout(repo_dir, sha) as (checkout, env):
        code, output, timed_out = _execute(cmd, checkout, env)
    matched = bool(re.search(signature, output)) if signature else None
    if timed_out:
        state = "unresolved"
    elif mode == "red":
        state = "red" if code != 0 and (signature is None or matched) else "unresolved"
    else:
        state = "green" if code == 0 else "unresolved"
    result = {"state": state, "exit": code, "matched": matched, "ref": sha}
    if record:
        block = (f"## Proof run: {mode} {sha}\n\n```sh\n{cmd}\n```\n\n"
                 f"```\n{output[-4000:]}\n```\n\n{json.dumps(result)}\n")
        with open(record, "a", encoding="utf-8") as handle:
            handle.write(block)
    return result


def _git(repo_dir, *args):
    return subprocess.check_output(["git", "-C", repo_dir, *args], stderr=subprocess.PIPE, timeout=30)


def test_command(path):
    if re.fullmatch(r"tests/test[^/]*\.py", path):
        return shlex.join([sys.executable, "-m", "unittest", path])
    if path == "coordinator/overnight/selftest.py":
        return shlex.join([sys.executable, "coordinator/overnight/overnight", "selftest"])
    return None


def revert_changed_tests(repo_dir, base, head):
    if not isinstance(base, str) or not SHA.fullmatch(base):
        raise ValueError("the pull request base SHA is missing or invalid")
    try:
        _git(repo_dir, "cat-file", "-e", f"{base}^{{commit}}")
    except subprocess.CalledProcessError:
        _git(repo_dir, "fetch", "--no-write-fetch-head", "origin", base)
    merge_base = _git(repo_dir, "merge-base", base, head).decode().strip()
    changed = _git(repo_dir, "diff", "--name-only", "--diff-filter=AMT", "--no-renames", "-z", merge_base, head)
    tests = [path for path in os.fsdecode(changed).split("\0") if test_command(path)]
    return merge_base, revert_to_red(repo_dir, merge_base, head, tests)


def _test_exit(path, command, checkout, env, *, reverted=False):
    timeout = TIMEOUT if path.startswith("tests/") else 180
    code, output, timed_out = _execute(command, checkout, env, timeout=timeout)
    if timed_out or code not in (0, 1):
        return None
    if path.startswith("tests/"):
        ran = re.search(r"^Ran ([1-9]\d*) tests? in ", output, re.M)
        skipped = re.search(r"\bskipped=(\d+)", output)
        if "unittest.loader._FailedTest" in output:
            return 1 if reverted and code == 1 else None
        if not ran or (skipped and skipped[1] == ran[1]):
            return None
    elif not re.search(r"^(PASS|FAIL) ", output, re.M):
        import_failure = re.search(r"^(?:ImportError|ModuleNotFoundError|AttributeError):", output, re.M)
        return 1 if reverted and code == 1 and import_failure else None
    return code


def revert_to_red(repo_dir, base, head, tests):
    outcomes = {"red": [], "green": [], "skipped": []}
    if not tests:
        return outcomes
    base_sha, head_sha = _resolve(repo_dir, base), _resolve(repo_dir, head)
    changed = _git(repo_dir, "diff", "--name-only", "--no-renames", "-z", base_sha, head_sha, "--", "tests/")
    overlay = sorted(set(tests).union(filter(None, os.fsdecode(changed).split("\0"))))
    with _checkout(repo_dir, head_sha) as (fixed, fixed_env), _checkout(repo_dir, base_sha) as (reverted, reverted_env):
        _git(reverted, "restore", f"--source={head_sha}", "--worktree", "--",
             *(f":(literal){path}" for path in overlay))
        for path in tests:
            command = test_command(path)
            before = None
            if command and _test_exit(path, command, fixed, fixed_env) == 0:
                before = _test_exit(path, command, reverted, reverted_env, reverted=True)
            outcomes[{0: "green", 1: "red", None: "skipped"}[before]].append(path)
    return outcomes


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("red", "green"))
    parser.add_argument("--repo-dir", required=True)
    parser.add_argument("--ref", required=True)
    parser.add_argument("--cmd", required=True)
    parser.add_argument("--signature")
    parser.add_argument("--record")
    args = parser.parse_args(argv)
    result = run(args.mode, args.repo_dir, args.ref, args.cmd, args.signature, args.record)
    print(json.dumps(result))
    return 0 if result["state"] == args.mode else 1


if __name__ == "__main__":
    sys.exit(main())
