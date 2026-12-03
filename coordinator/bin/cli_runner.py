import asyncio
from contextlib import contextmanager, suppress
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess
from tempfile import TemporaryDirectory

from .proof_run import _checkout

COMMANDS = {
    "codex": shlex.split("""codex exec --sandbox read-only --ephemeral --ignore-user-config
        --disable shell_tool --disable unified_exec --disable apps --disable plugins --disable hooks
        --disable browser_use --disable computer_use -c 'web_search="disabled"' -c 'forced_login_method="chatgpt"'
        -m gpt-6.1-sol -c 'model_reasoning_effort="medium"' -"""),
    "claude": shlex.split("""claude -p --permission-mode plan --safe-mode --setting-sources ""
        --tools "" --strict-mcp-config --mcp-config '{"mcpServers":{}}' --no-session-persistence
        --model claude-opus-5-5 --effort medium"""),
    "pi": ["npx", "-y", "pi-acp@0.0.35"],
}
QUOTA = re.compile(rb"quota|usage limit|rate.limit|billing|auth.required|log in|not logged in", re.I)


def sandbox(scratch, home):
    def literal(p):
        return json.dumps(str(Path(p).resolve()))

    host = Path.home()
    return ["/usr/bin/sandbox-exec", "-p", rf"""(version 1)(allow default)
(deny process-exec (regex #"/(git|gh|ssh)(-[^/]*)?$"))
(deny file-read-data (subpath {literal(host)}) (subpath "/private/tmp") (subpath "/private/var/folders"))
(allow file-read-data (subpath {literal(home)}) (subpath {literal(scratch)})
  (subpath {literal(host / ".local/lib/node_modules")}) (subpath {literal(host / ".local/share/claude/versions")})
  (subpath {literal(host / ".hermes/node")}))
(deny file-read* (regex #"/(\.ssh|\.git-credentials|\.netrc|gh|\.aws)(/|$)"))
(deny file-write*)(allow file-write* (subpath {literal(scratch)}))
(deny file-write* (subpath {literal(Path(scratch) / "checkout")}))"""]


async def exchange(process, cwd, prompt):
    chunks = []

    async def call(number, method, **params):
        process.stdin.write(json.dumps(dict(jsonrpc="2.0", id=number, method=method, params=params)).encode() + b"\n")
        await process.stdin.drain()
        while line := await process.stdout.readline():
            message = json.loads(line)
            if not message.get("method") and message.get("id") == number:
                if message.get("error", {}).get("code") == -32000:
                    return None
                return message["result"]
            update = message.get("params", {}).get("update", {})
            if update.get("sessionUpdate") == "agent_message_chunk":
                chunks.append(update["content"]["text"])
        raise EOFError(method)

    if (await call(1, "initialize", protocolVersion=1, clientCapabilities={}))["protocolVersion"] != 1:
        raise ValueError("unsupported ACP version")
    session = await call(2, "session/new", cwd=cwd, mcpServers=[])
    if session is None:
        return None
    key = session["sessionId"]
    try:
        result = await call(3, "session/prompt", sessionId=key, prompt=[dict(type="text", text=prompt)])
    except asyncio.CancelledError:
        with suppress(OSError):
            process.stdin.write(json.dumps(dict(jsonrpc="2.0", method="session/cancel", params=dict(sessionId=key))).encode() + b"\n")
            await process.stdin.drain()
        raise
    return ("".join(chunks) if result["stopReason"] == "end_turn" else "") if result else None


class CliRunner:
    def __init__(self, name, checkout, subscription_home, *, included_only=False):
        self.name, self.checkout, self.home = name, checkout, Path(subscription_home).resolve()
        self.included_only = included_only

    async def run(self, head, prompt):
        return await self._run(_checkout(self.checkout, head), prompt)

    async def run_workspace(self, job_id, base_ref, branch, prompt):
        head = None

        @contextmanager
        def workspace():
            nonlocal head
            key = hashlib.sha256(job_id.encode()).hexdigest()[:16]
            with TemporaryDirectory(prefix=f"runner-{key}-") as scratch:
                cwd = Path(scratch) / "checkout"
                env = {"PATH": os.pathsep.join(p for p in os.get_exec_path() if os.path.isabs(p)),
                       "LANG": "C", "HOME": scratch, "TMPDIR": scratch,
                       "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

                def git(directory, *args):
                    return subprocess.check_output(["git", "-C", directory, *args], env=env,
                                                   stderr=subprocess.PIPE, text=True, timeout=15).strip()

                source = Path(self.checkout).resolve()
                base = git(source, "rev-parse", "--verify", "--end-of-options", f"{base_ref}^{{commit}}")
                git(scratch, "clone", "--shared", "--no-checkout", "--template=", "--", source, cwd)
                git(cwd, "switch", "-C", branch, base, "--")
                yield str(cwd), env
                head = git(cwd, "rev-parse", "--verify", "HEAD")

        try:
            final, evidence = await self._run(workspace(), prompt)
        except subprocess.SubprocessError as exc:
            return None, {"outcome": "failed", "reason": type(exc).__name__}, None
        return final, evidence, head

    async def _run(self, checkout, prompt):
        if self.included_only is not True:
            return None, dict(outcome="refused", kind="quota_or_billing")
        if not self.home.is_dir() or Path.home().resolve().is_relative_to(self.home):
            return None, dict(outcome="failed", reason="isolated_subscription_home_required")
        try:
            with checkout as (cwd, env):
                scratch = Path(cwd).parent
                env["PATH"] = os.pathsep.join(p for p in env["PATH"].split(os.pathsep) if os.path.isabs(p))
                env.update(HOME=str(self.home), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
                if self.name == "pi":
                    wrapper = scratch / "pi-shadow"
                    wrapper.write_text("#!/bin/sh\nexec pi --no-tools --no-extensions --no-mcp --no-skills --no-context-files "
                                       '--offline --model openai-codex/gpt-6.1-sol "$@"\n')
                    wrapper.chmod(0o700)
                    env.update(PI_ACP_PI_COMMAND=str(wrapper), PI_ACP_DIR=str(scratch / "acp"),
                               PI_CODING_AGENT_SESSION_DIR=env["TMPDIR"], npm_config_cache=str(scratch / "npm"),
                               npm_config_ignore_scripts="true", npm_config_userconfig=os.devnull)
                process = await asyncio.create_subprocess_exec(
                    *sandbox(scratch, self.home), *COMMANDS[self.name], cwd=cwd, env=env, start_new_session=True,
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL if self.name == "pi" else asyncio.subprocess.PIPE,
                )
                try:
                    if self.name == "pi":
                        final = await asyncio.wait_for(exchange(process, cwd, prompt), 120)
                    else:
                        out, err = await asyncio.wait_for(process.communicate(prompt.encode()), 120)
                        if process.returncode and not QUOTA.search(out + err):
                            return None, dict(outcome="failed", reason="process_exit", returncode=process.returncode)
                        final = None if process.returncode else out.decode(errors="replace")
                finally:
                    with suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                    await process.communicate()
        except (OSError, ValueError, KeyError, TypeError, AttributeError, EOFError, asyncio.TimeoutError) as exc:
            return None, dict(outcome="failed", reason=type(exc).__name__)
        if final is None:
            return None, dict(outcome="refused", kind="quota_or_billing")
        verdict = re.search(r"^VERDICT: (PASS|FAIL)\Z", final.strip(), re.M)
        return final, (dict(outcome="completed", verdict=verdict[1]) if verdict
                       else dict(outcome="failed", reason="missing_verdict"))
