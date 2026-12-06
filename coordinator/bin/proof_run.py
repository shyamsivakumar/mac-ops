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


SELFTEST_PATHS = frozenset({"coordinator/overnight/selftest.py", "tests/overnight_selftest_proof.py"})


def test_command(path):
    if re.fullmatch(r"tests/test[^/]*\.py", path):
        return shlex.join([sys.executable, "-m", "unittest", path])
    if path in SELFTEST_PATHS:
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
    changed = _git(repo_dir, "diff", "--name-status", "--no-renames", "-z", merge_base, head)
    fields = os.fsdecode(changed).split("\0")[:-1]
    paths = {fields[index + 1]: fields[index] for index in range(0, len(fields), 2)}
    tests = {path: command for path, status in paths.items()
             if status in ("A", "M", "T") and (command := test_command(path))}
    if not tests or any(not (path.startswith(("tests/", "evidence/")) or path.endswith(".md")
                            or path in SELFTEST_PATHS) for path in paths):
        return merge_base, revert_to_red(repo_dir, merge_base, head, list(tests))

    outcomes = {"red": [], "green": [], "skipped": [], "head_only": []}
    with _checkout(repo_dir, _resolve(repo_dir, head)) as (checkout, env):
        for path, command in tests.items():
            result = _test_exit(path, command, checkout, env)
            if result == 0:
                outcomes["head_only"].append(path)
            else:
                outcomes["skipped"].append(path)
                outcomes.setdefault("skip_reasons", {})[path] = result if isinstance(result, str) else "head_not_green"
    return merge_base, outcomes


def _test_exit(path, command, checkout, env, *, reverted=False):
    is_selftest = path in SELFTEST_PATHS
    timeout = 180 if is_selftest else (TIMEOUT if path.startswith("tests/") else 180)
    failed_run = "base_crash" if reverted else "head_not_green"
    try:
        code, output, timed_out = _execute(command, checkout, env, timeout=timeout)
    except (OSError, UnicodeError):
        return failed_run
    if timed_out:
        return "base_timeout" if reverted else "head_timeout"
    if code not in (0, 1):
        return failed_run
    if path.startswith("tests/") and not is_selftest:
        ran = re.search(r"^Ran ([1-9]\d*) tests? in ", output, re.M)
        skipped = re.search(r"\bskipped=(\d+)", output)
        if "unittest.loader._FailedTest" in output:
            return 1 if reverted and code == 1 else failed_run
        if not ran:
            return "base_no_tests" if reverted and code == 0 else failed_run
        if skipped and skipped[1] == ran[1]:
            return "base_all_skipped" if reverted else failed_run
    elif not re.search(r"^(PASS|FAIL) ", output, re.M):
        import_failure = re.search(r"^(?:ImportError|ModuleNotFoundError|AttributeError):", output, re.M)
        return 1 if reverted and code == 1 and import_failure else failed_run
    return code


def revert_to_red(repo_dir, base, head, tests):
    outcomes = {"red": [], "green": [], "skipped": []}
    if not tests:
        return outcomes
    base_sha, head_sha = _resolve(repo_dir, base), _resolve(repo_dir, head)
    commands = {path: test_command(path) for path in tests}
    skip_reasons = {}
    with _checkout(repo_dir, head_sha) as (fixed, fixed_env), _checkout(repo_dir, base_sha) as (reverted, reverted_env):
        try:
            changed = _git(repo_dir, "diff", "--name-only", "--no-renames", "-z", base_sha, head_sha,
                           "--", "tests/", "evidence/")
            overlay = {path for path, command in commands.items() if command}
            overlay.update(filter(None, os.fsdecode(changed).split("\0")))
            if overlay:
                _git(reverted, "restore", f"--source={head_sha}", "--worktree", "--",
                     *(f":(literal){path}" for path in sorted(overlay)))
        except (OSError, subprocess.SubprocessError):
            skip_reasons = dict.fromkeys(commands, "overlay_failed")
        else:
            for path, command in commands.items():
                if not command:
                    skip_reasons[path] = "unsupported_test"
                    continue
                after = _test_exit(path, command, fixed, fixed_env)
                if after != 0:
                    skip_reasons[path] = after if isinstance(after, str) else "head_not_green"
                    continue
                before = _test_exit(path, command, reverted, reverted_env, reverted=True)
                if isinstance(before, str):
                    skip_reasons[path] = before
                else:
                    outcomes["red" if before else "green"].append(path)
    if skip_reasons:
        return {**outcomes, "skipped": list(skip_reasons), "skip_reasons": skip_reasons}
    return outcomes


def finding_test_red(repo_dir, head, test):
    from pathlib import Path
    from coord_logs import redact

    state, output = "error", "expected path, content and command for one new unittest module"
    if not isinstance(test, dict) or not all(isinstance(test.get(k), str) for k in ("path", "content", "command")):
        return {"state": state, "output": output}
    path, content = test["path"], test["content"]
    if not re.fullmatch(r"tests/test_[a-zA-Z0-9_]+\.py", path) or not content.strip() or len(content) > 16000:
        return {"state": state, "output": "expected a non-empty tests/test_*.py attachment (at most 16000 characters)"}
    module = path[:-3].replace("/", ".")
    if test["command"] != f"python3 -m unittest {module}":
        return {"state": state, "output": f"expected python3 -m unittest {module}"}
    if not repo_dir or not isinstance(head, str) or not SHA.fullmatch(head):
        return {"state": state, "output": "a repository checkout and full commit SHA are required"}

    try:
        with _checkout(repo_dir, head) as (checkout, env):
            root = Path(checkout).resolve()
            target = root / path
            if target.parent.is_symlink() or not target.parent.is_dir():
                return {"state": state, "output": "the checked-out tests directory is missing or is a symlink"}
            with target.open("x", encoding="utf-8") as file:
                file.write(content)
            python = Path(sys.base_prefix) / "Resources/Python.app/Contents/MacOS/Python"
            if not python.is_file():
                python = Path(sys.executable).resolve()
            scratch = json.dumps(str(root.parent))
            libraries = " ".join(f"(subpath {json.dumps(str(p))})" for p in (
                sys.base_prefix, "/System/Library", "/usr/lib", "/usr/share", "/opt/homebrew/Cellar",
            ))
            profile = f"""(version 1)(deny default)(deny network*)(allow file-read-metadata sysctl-read)
(allow process-exec (literal {json.dumps(str(python))}))
(allow file-read* file-map-executable {libraries} (subpath {scratch})
  (literal "/") (literal "/dev/null") (literal "/dev/urandom"))
(allow file-write* (subpath {scratch}))
(deny file-write* (literal {json.dumps(str(root / ".git"))}))"""
            limit = ("import os, resource, sys\n"
                     "resource.setrlimit(resource.RLIMIT_FSIZE, (1048576, 1048576))\n"
                     "os.execv(sys.executable, [sys.executable, *sys.argv[1:]])")
            argv = ["/usr/bin/sandbox-exec", "-p", profile, str(python), "-I", "-c", limit, "-m", "unittest", module]
            with tempfile.TemporaryFile(dir=env["TMPDIR"]) as stream:
                try:
                    result = subprocess.run(argv, cwd=checkout, env=env, stdout=stream,
                                            stderr=subprocess.STDOUT, timeout=10)
                finally:
                    stream.seek(max(0, stream.tell() - 4000))
                    output = stream.read().decode(errors="replace")
    except subprocess.TimeoutExpired:
        return {"state": state, "output": redact("the attachment timed out\n" + output)}
    except (OSError, subprocess.CalledProcessError, UnicodeError) as exc:
        return {"state": state, "output": redact(str(getattr(exc, "stderr", None) or exc)[-4000:])}

    ran = re.search(r"^Ran ([1-9]\d*) tests? in ", output, re.M)
    skipped = re.search(r"\bskipped=(\d+)", output)
    if ran and not (skipped and skipped[1] == ran[1]):
        if result.returncode == 0:
            state = "green"
        elif result.returncode == 1:
            summary = re.search(r"^FAILED \((.*)\)$", output, re.M)
            if summary and "failures=" in summary[1] and "errors=" not in summary[1]:
                state = "red"
    return {"state": state, "output": redact(output or f"test exited {result.returncode} without output")}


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
