"""Compare one plain Codex build with one ELLIS session."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from coordinator.bin.proof_run import _execute, _git
from coordinator.bin.runner import Runner

ELLIS_HEAD = "6b2bd22cea31b8fba112f86e9be634b48b0acd52"
TASK = ("Reduce wall time of coordinator/overnight/selftest.py liveness_cases by shortening its ~1 second alarm test while still exercising the actual signal. "
        "Keep all assertions. Edit only that function. Run only the liveness fixture, not the whole overnight suite. Leave the edit in the working copy.")
SCORE = """import json, sys, time
sys.path[:0] = ["coordinator/overnight", "coordinator/bin", "coordinator"]
import selftest
selftest.EVALS = {"inbox-liveness": selftest.liveness_cases}
start = time.monotonic()
passed = selftest.main() == 0
print(json.dumps({"checks": {"selftest": passed}, "metrics": {"selftest_seconds": time.monotonic() - start}}))"""


def parse(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--ellis-root", type=Path)
    parser.add_argument("--no-ellis", action="store_true")
    args = parser.parse_args(argv)
    if not args.no_ellis and (not args.ellis_root or args.ellis_root.resolve().parent != Path("/private/tmp")):
        parser.error("--ellis-root must be a dedicated directory in /private/tmp outside the real checkout")
    return args


def snapshot(head, target):
    if target.resolve().is_relative_to(ROOT):
        raise ValueError("snapshot must be outside the real checkout")
    if any(line.startswith((b"120000 ", b"160000 ")) for line in _git(str(ROOT), "ls-tree", "-rz", head).split(b"\0")):
        raise ValueError("snapshot contains a link or submodule")
    target.mkdir(parents=True)
    archive = _git(str(ROOT), "archive", head, "--", ".", ":(exclude,glob)**/.env*")
    subprocess.run(["/usr/bin/tar", "-xf", "-", "-C", str(target)], input=archive, check=True, timeout=15)


async def execute(argv, cwd, env, timeout=15):
    status, output, _ = await asyncio.to_thread(_execute, shlex.join(map(str, argv)), str(cwd), env, timeout)
    if status:
        print(f"{Path(argv[0]).name} exited {status}", file=sys.stderr)
        raise RuntimeError("trial command failed")
    return output


class Trial:
    def __init__(self, name, scratch, upstream):
        self.name, self.scratch, self.upstream = name, scratch, upstream
        self.env = dict(HOME=str(scratch), TMPDIR=str(scratch), PATH="/opt/homebrew/bin:/usr/bin:/bin",
                        GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", PYTHONSAFEPATH="1")
        self.score = [sys.executable, "-I", str(scratch / "evaluate.py")]

    async def codex(self, work, prompt):
        home = Path.home()
        executable = shutil.which("codex")
        env = dict(self.env, HOME=str(home), TMPDIR=str(work), PATH=f"{Path(executable).parent}:{self.env['PATH']}")
        paths = {":minimal": "read", str(home): "deny", str(ROOT): "deny", str(work): "write"}
        profile = "permissions.trial.filesystem={" + ", ".join(f"{json.dumps(p)} = {json.dumps(m)}" for p, m in paths.items()) + "}"
        argv = shlex.split("""-a never exec --ignore-user-config --ephemeral --json
            -c 'default_permissions="trial"' -c 'forced_login_method="chatgpt"' -c 'web_search="disabled"'
            -c project_doc_max_bytes=0 -m gpt-6.1-sol -c 'model_reasoning_effort="medium"'
            --disable apps --disable plugins --disable hooks --disable browser_use --disable computer_use""")
        return await execute([executable, *argv, "-c", profile, "--", prompt], work, env, 160)

    def sandbox(self, address):
        network = f"(allow network-outbound (remote unix-socket (literal {json.dumps(str(address))})))" if address else ""
        library = f"(subpath {json.dumps(str(self.upstream))})" if self.upstream else ""
        return ["/usr/bin/sandbox-exec", "-p", f"""(version 1)(allow default)(deny network*){network}
(deny file-read-data (subpath {json.dumps(str(Path.home()))}) (subpath "/private/tmp") (subpath "/private/var/folders"))
(allow file-read-data (subpath {json.dumps(str(self.scratch))}) {library})
(deny file-write*)(allow file-write* (literal "/dev/null") (subpath {json.dumps(str(self.scratch))}))"""]

    async def ellis(self, task, prompt):
        address = self.scratch / "agent"
        sessions = task / "runs/default/tasks/selftest/sessions"
        response = None

        async def connect(_, writer):
            nonlocal response
            try:
                if response is None:
                    response = asyncio.get_running_loop().create_future()
                    work = sessions / "s001/work"
                    request = sessions / "s001/input/prompt.md"
                    if work.resolve() != work or request.resolve() != request:
                        raise ValueError("unexpected ELLIS work path")
                    output = await self.codex(work, request.read_text())
                    writer.write(output.encode())
                    await writer.drain()
                    response.set_result(output)
            except Exception as exc:
                response.set_exception(exc)
            finally:
                writer.close()

        (task / "task.yaml").write_text(json.dumps(dict(instruction=prompt, evaluate=self.score,
            metric=dict(name="selftest_seconds", direction="min"), time_limit_seconds=170, evaluate_timeout_seconds=15)))
        async with await asyncio.start_unix_server(connect, path=str(address)):
            await execute([*self.sandbox(address), self.upstream / "venv/bin/python", "-I", "-m", "ellis.cli",
                           "run", task, "--sessions", "1", "--agent-command", shlex.join(["/usr/bin/nc", "-dU", str(address)])],
                          self.upstream / "upstream", self.env, 215)
        if response is None:
            raise ValueError("ELLIS did not request an agent")
        before, after = (json.loads((sessions / sid / "raw/result.json").read_text())["row"] for sid in ("s000", "s001"))
        return before, after, await response

    async def run(self, head, prompt):
        start = time.monotonic()
        task = self.scratch / "selftest"
        work = task / "workspace"
        snapshot(head, work)
        (self.scratch / "evaluate.py").write_text(SCORE)
        if self.name == "ellis":
            before, after, output = await self.ellis(task, prompt)
        else:
            await execute(["git", "init", "-q"], work, self.env)
            before = json.loads((await execute([*self.sandbox(None), *self.score], work, self.env)).splitlines()[-1])
            output = await self.codex(work, prompt)
            after = json.loads((await execute([*self.sandbox(None), *self.score], work, self.env)).splitlines()[-1])
        if not all(row["checks"] == {"selftest": True} and row["metrics"]["selftest_seconds"] > 0 for row in (before, after)):
            raise ValueError("selftest did not pass")
        usage = next((json.loads(line).get("usage") for line in reversed(output.splitlines())
                      if line.startswith('{"type":"turn.completed"')), None)
        return None, dict(outcome="completed", before=before, after=after, attempts=1, tokens=usage,
                          wall_seconds=time.monotonic() - start)


async def run_trials(args):
    head = _git(str(ROOT), "rev-parse", "HEAD").decode().strip()
    upstream = args.ellis_root.resolve() if args.ellis_root and not args.no_ellis else None
    if upstream and _git(str(upstream / "upstream"), "rev-parse", "HEAD").decode().strip() != ELLIS_HEAD:
        raise ValueError("ELLIS checkout must match the pinned revision")
    with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="mo1713-") as temp:
        scratch = Path(temp)
        config = dict(version=1, RUNNER_PORT=True, runner="ellis" if upstream else "plain")
        (scratch / "runners.json").write_text(json.dumps(config))
        os.environ.update(COORDQ_TICKETS_CONFIG=f"{temp}/runners.json", COORD_JOURNAL_DIR=temp, COORD_INBOX_HOOK="off")
        port = Runner()
        job = port.start(Trial(config["runner"], scratch, upstream), head=head, prompt=TASK,
                         request_id="ticket:shyamsivakumar/mac-ops#1713:a1")
        result = await port.read(job, wait=270)
        print(json.dumps(dict(runner=config["runner"], **result)), flush=True)
        return result["evidence"].get("outcome") != "completed"


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(run_trials(parse(None))))
    except (OSError, ValueError, subprocess.SubprocessError) as failure:
        sys.exit(f"ELLIS trial stopped ({type(failure).__name__})")
