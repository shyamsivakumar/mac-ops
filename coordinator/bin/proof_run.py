"""Run a ticket's proof command against a ref in a throwaway worktree."""
import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from contextlib import contextmanager, suppress

if (_BIN_DIR := os.path.dirname(os.path.abspath(__file__))) not in sys.path:
    sys.path.insert(0, _BIN_DIR)
if __package__:
    from . import core_policy
else:
    import core_policy

SHA, TIMEOUT, PROOF_LINE, SELFTEST_PATHS = (
    core_policy.PROOF_SHA, core_policy.PROOF_TIMEOUT, core_policy.PROOF_LINE, core_policy.SELFTEST_PATHS)
parse_body = core_policy.parse_proof_body


def _resolve(repo_dir, ref):
    proc = subprocess.run(["git", "-C", repo_dir, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"], capture_output=True, text=True)
    sha = proc.stdout.strip()
    if proc.returncode or not SHA.match(sha):
        print(f"proof_run: cannot resolve {ref!r} to a commit in {repo_dir}", file=sys.stderr)
        raise SystemExit(2)
    return sha


def _execute(cmd, cwd, env, timeout=TIMEOUT):
    proc = subprocess.Popen(["sh", "-c", cmd], cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
    try:
        output, _ = proc.communicate(timeout=timeout)
        return proc.returncode, output, False
    except subprocess.TimeoutExpired:
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        return 124, proc.communicate()[0], True


@contextmanager
def _checkout(repo_dir, sha):
    tmp = tempfile.mkdtemp(prefix="proof-run-")
    checkout = os.path.join(tmp, "checkout")
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C"}
    for name, key in (("home", "HOME"), ("coordq", "COORDQ_DIR"), ("journal", "COORD_JOURNAL_DIR"), ("tmp", "TMPDIR")):
        env[key] = os.path.join(tmp, name)
        os.makedirs(env[key], exist_ok=True)
    try:
        subprocess.run(["git", "-C", repo_dir, "worktree", "add", "--detach", checkout, sha], check=True, capture_output=True, text=True, timeout=30)
        yield checkout, env
    finally:
        subprocess.run(["git", "-C", repo_dir, "worktree", "remove", "--force", checkout], capture_output=True, text=True)
        shutil.rmtree(tmp, ignore_errors=True)


def run(mode, repo_dir, ref, cmd, signature=None, record=None):
    sha = _resolve(repo_dir, ref)
    with _checkout(repo_dir, sha) as (checkout, env):
        code, output, timed_out = _execute(cmd, checkout, env)
    result = core_policy.classify_proof_run(mode, sha, code, output, timed_out, signature)
    if record:
        with open(record, "a", encoding="utf-8") as handle:
            handle.write(core_policy.format_proof_record(mode, sha, cmd, output, result))
    return result


def _git(repo_dir, *args):
    return subprocess.check_output(["git", "-C", repo_dir, *args], stderr=subprocess.PIPE, timeout=30)


def test_command(path):
    return core_policy.proof_test_command(path, sys.executable, selftest_paths=SELFTEST_PATHS)


def revert_changed_tests(repo_dir, base, head):
    core_policy.validate_full_sha(base, "the pull request base SHA is missing or invalid")
    try:
        _git(repo_dir, "cat-file", "-e", f"{base}^{{commit}}")
    except subprocess.CalledProcessError:
        _git(repo_dir, "fetch", "--no-write-fetch-head", "origin", base)
    merge_base = _git(repo_dir, "merge-base", base, head).decode().strip()
    paths = core_policy.parse_name_status_z(os.fsdecode(_git(repo_dir, "diff", "--name-status", "--no-renames", "-z", merge_base, head)))
    tests, head_only = core_policy.select_changed_proof_tests(paths, test_command, selftest_paths=SELFTEST_PATHS)
    if not head_only:
        return merge_base, revert_to_red(repo_dir, merge_base, head, list(tests))
    with _checkout(repo_dir, _resolve(repo_dir, head)) as (checkout, env):
        return merge_base, core_policy.build_head_only_outcomes({p: _test_exit(p, c, checkout, env) for p, c in tests.items()})


def _test_exit(path, command, checkout, env, *, reverted=False):
    try:
        code, output, timed_out = _execute(command, checkout, env, timeout=core_policy.proof_test_timeout(path, default_timeout=TIMEOUT, selftest_paths=SELFTEST_PATHS))
    except (OSError, UnicodeError):
        code, output, timed_out = None, "", False
    return core_policy.classify_test_exit(path, code, output, timed_out, reverted=reverted, selftest_paths=SELFTEST_PATHS)


def revert_to_red(repo_dir, base, head, tests):
    if not tests:
        return {"red": [], "green": [], "skipped": []}
    base_sha, head_sha = _resolve(repo_dir, base), _resolve(repo_dir, head)
    commands = {path: test_command(path) for path in tests}
    with _checkout(repo_dir, head_sha) as (fixed, fixed_env), _checkout(repo_dir, base_sha) as (reverted, reverted_env):
        try:
            changed = os.fsdecode(_git(repo_dir, "diff", "--name-only", "--no-renames", "-z", base_sha, head_sha, "--", "tests/", "evidence/"))
            if pathspecs := core_policy.build_revert_overlay(commands, changed):
                _git(reverted, "restore", f"--source={head_sha}", "--worktree", "--", *pathspecs)
        except (OSError, subprocess.SubprocessError):
            return core_policy.evaluate_revert_tests(commands, overlay_failed=True)
        return core_policy.evaluate_revert_tests(
            commands, lambda p, c, rev: _test_exit(p, c, reverted if rev else fixed, reverted_env if rev else fixed_env, reverted=rev))


def finding_test_red(repo_dir, head, test):
    from pathlib import Path
    from coord_logs import redact

    if isinstance(validated := core_policy.validate_finding_test(repo_dir, head, test), dict):
        return validated
    path, content, module = validated
    output = ""
    try:
        with _checkout(repo_dir, head) as (checkout, env):
            root = Path(checkout).resolve()
            target = root / path
            if target.parent.is_symlink() or not target.parent.is_dir():
                return {"state": "error", "output": "the checked-out tests directory is missing or is a symlink"}
            with target.open("x", encoding="utf-8") as file:
                file.write(content)
            python = Path(sys.base_prefix) / "Resources/Python.app/Contents/MacOS/Python"
            python = python if python.is_file() else Path(sys.executable).resolve()
            argv = core_policy.build_finding_sandbox_argv(str(python), sys.base_prefix, str(root.parent), str(root / ".git"), module)
            with tempfile.TemporaryFile(dir=env["TMPDIR"]) as stream:
                try:
                    result = subprocess.run(argv, cwd=checkout, env=env, stdout=stream, stderr=subprocess.STDOUT, timeout=10)
                finally:
                    stream.seek(max(0, stream.tell() - 4000))
                    output = stream.read().decode(errors="replace")
    except subprocess.TimeoutExpired:
        return {"state": "error", "output": redact("the attachment timed out\n" + output)}
    except (OSError, subprocess.CalledProcessError, UnicodeError) as exc:
        return {"state": "error", "output": redact(str(getattr(exc, "stderr", None) or exc)[-4000:])}
    state, text = core_policy.classify_finding_test_output(result.returncode, output)
    return {"state": state, "output": redact(text)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("red", "green"))
    for opt in ("--repo-dir", "--ref", "--cmd"):
        parser.add_argument(opt, required=True)
    for opt in ("--signature", "--record"):
        parser.add_argument(opt)
    args = parser.parse_args(argv)
    result = run(args.mode, args.repo_dir, args.ref, args.cmd, args.signature, args.record)
    print(json.dumps(result))
    return 0 if result["state"] == args.mode else 1


if __name__ == "__main__":
    sys.exit(main())
