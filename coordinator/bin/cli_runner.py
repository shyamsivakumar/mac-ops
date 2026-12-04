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

if __package__:
    from . import journal
    from .proof_run import _checkout
else:
    import journal
    from proof_run import _checkout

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


def environment(keychain, job_id):
    if keychain:
        try:
            found = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", keychain, "-w"],
                                   capture_output=True, text=True, timeout=10)
        except (subprocess.SubprocessError, OSError):
            found = None
        if found and found.returncode == 0 and found.stdout.strip():
            return {"GH_TOKEN": found.stdout.strip()}
    journal.emit("reviewer_token_missing", "cli-runner", job_id=job_id, keychain=keychain)
    return {}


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
(deny file-write*)(allow file-write* (subpath {literal(scratch)}) (subpath {literal(Path(home) / ".codex")}))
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

    def start(self, job, **options):
        trust = job["gateTrust"]
        extra = environment(trust.get("tokenKeychain"), job["clientRequestId"])
        final, evidence = asyncio.run(self._run(_checkout(self.checkout, trust["head"]["sha"]), job["message"], extra_env=extra))
        return (0, final) if evidence["outcome"] == "completed" else (1, json.dumps(evidence))

    async def run_workspace(self, job_id, base_ref, branch, prompt, *, deliver=None):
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
            final, evidence = await self._run(workspace(), prompt, deliver=deliver)
        except subprocess.SubprocessError as exc:
            return None, {"outcome": "failed", "reason": type(exc).__name__}, None
        return final, evidence, head

    async def _run(self, checkout, prompt, *, deliver=None, extra_env=None):
        if self.included_only is not True:
            return None, dict(outcome="refused", kind="quota_or_billing")
        if not self.home.is_dir() or Path.home().resolve().is_relative_to(self.home):
            return None, dict(outcome="failed", reason="isolated_subscription_home_required")
        try:
            with checkout as (cwd, env):
                scratch = Path(cwd).parent
                env["PATH"] = os.pathsep.join(p for p in env["PATH"].split(os.pathsep) if os.path.isabs(p))
                # Codex writes its own state under CODEX_HOME; without it the app-server fails with EPERM (#1660, 2026-12-04).
                env.update(HOME=str(self.home), CODEX_HOME=str(self.home / ".codex"), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
                env.update(extra_env or {})
                if self.name == "pi":
                    wrapper = scratch / "pi-shadow"
                    wrapper.write_text("#!/bin/sh\nexec pi --no-tools --no-extensions --no-mcp --no-skills --no-context-files "
                                       '--offline --model openai-codex/gpt-6.1-sol "$@"\n')
                    wrapper.chmod(0o700)
                    env.update(PI_ACP_PI_COMMAND=str(wrapper), PI_ACP_DIR=str(scratch / "acp"),
                               PI_CODING_AGENT_SESSION_DIR=env["TMPDIR"], npm_config_cache=str(scratch / "npm"),
                               npm_config_ignore_scripts="true", npm_config_userconfig=os.devnull)
                if callable(prompt):
                    prompt = prompt(Path(cwd))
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
                if deliver and final and final.rstrip().endswith("\nVERDICT: PASS"):
                    deliver(Path(cwd), final.rstrip().removesuffix("\nVERDICT: PASS"))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, EOFError, asyncio.TimeoutError) as exc:
            return None, dict(outcome="failed", reason=type(exc).__name__)
        if final is None:
            return None, dict(outcome="refused", kind="quota_or_billing")
        verdict = re.search(r"^VERDICT: (PASS|FAIL)\Z", final.strip(), re.M)
        return final, (dict(outcome="completed", verdict=verdict[1]) if verdict
                       else dict(outcome="failed", reason="missing_verdict"))


def ticket_builder(selection, repo, settings, ticket):
    import close_check
    import gh_gateway
    import journal
    from proof_file import path_for

    home = os.environ.get("COORD_CLI_BUILD_HOME")
    if selection != "cli:codex" or repo != close_check.MAC_OPS_REPO or ticket["builderAlias"] != "sol":
        raise ValueError("the pilot requires cli:codex on a mac-ops ticket assigned to sol")
    if not home or not Path(home).is_absolute() or not Path(home).is_dir() or Path.home().resolve().is_relative_to(Path(home).resolve()):
        raise ValueError("an isolated subscription home must be set in COORD_CLI_BUILD_HOME")
    paths = close_check.scope_tokens(ticket["body"])
    docs = [p for p in paths if re.fullmatch(r"docs/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+[.]md", p)]
    if len(docs) != 1 or ticket.get("stackedOn") or not settings.get("checkout"):
        raise ValueError("the pilot needs one existing document under docs/ and an unstacked checkout")
    path, number, title = docs[0], ticket["number"], ticket["title"]
    proof = path_for(settings["key"], number)
    backend = CliRunner("codex", Path(settings["checkout"]).expanduser(), home, included_only=True)

    def launch(payload, preflight, may_publish):
        job = payload["clientRequestId"]
        attempt = journal.parse_request_id(job)["attempt"]
        branch = f"mo{number}-runner-a{attempt}"
        base = payload["workspaceStrategy"]["baseRef"]
        pushed = None

        def prompt(cwd):
            file = cwd.resolve() / path
            if file.resolve() != file or not file.is_file() or file.stat().st_size > 24_000:
                raise ValueError("the pilot document must be a small regular file")
            return (f"{payload['message']}\n\nEdit only {path}. Return a raw Git unified diff followed by "
                    f"VERDICT: PASS on its own line. The current file follows.\n\n{file.read_text()}")

        def deliver(cwd, diff):
            nonlocal pushed
            env = {"PATH": os.defpath, "HOME": str(cwd.parent), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
            def git(*args, stdin=None):
                return subprocess.run(["git", *args], cwd=cwd, env=env, timeout=30, check=True,
                                      input=stdin, capture_output=True, text=True).stdout.strip()
            if len(diff) > 32_000 or not diff.startswith(f"diff --git a/{path} b/{path}\n"):
                raise ValueError("missing or oversized pilot patch")
            git("apply", "--index", "--whitespace=error", "-", stdin=diff + "\n")
            if git("diff", "--cached", "--name-status", "--no-renames") != f"M\t{path}" or not git("ls-files", "-s", "--", path).startswith("100644 "):
                raise ValueError("patch must only edit the pilot document")
            git("remote", "set-url", "origin", f"https://github.com/{repo}.git")
            git("update-ref", "refs/remotes/origin/main", "HEAD")
            git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
            commit = ("-c", "user.name=mac-ops", "-c", "user.email=mac-ops@users.noreply.github.com", "commit")
            git(*commit, "-m", f"Update {path} (Refs #{number})")
            subprocess.run(["/usr/bin/python3", "scripts/mac_ops_fast_check.py", "--proof", proof],
                           cwd=cwd, env={**env, "PATH": os.environ["PATH"], "HOME": str(Path.home()), "UV_OFFLINE": "true"},
                           check=True, timeout=270, capture_output=True)
            git("add", "--", proof)
            git(*commit, "-m", f"Record builder checks (Refs #{number})")
            if not all(ok for _, ok, _ in preflight(repo_dir=cwd)) or not may_publish():
                raise ValueError("preflight failed or publication paused")
            pushed = gh_gateway.push_branch(cwd, branch)

        try:
            _, evidence, head = asyncio.run(backend.run_workspace(job, base, branch, prompt, deliver=deliver))
            finished = pushed is not None and pushed == head and evidence.get("outcome") == "completed"
        except KeyboardInterrupt:
            evidence, finished = {"outcome": "stopped"}, False
        outcome = "finished" if finished else evidence["outcome"].replace("completed", "failed")
        if not journal.emit("job_ended", "ticket-runner", job_id=job, outcome=outcome, head=pushed,
                            repo=repo, ticket=number, attempt=job, kind="build", model=COMMANDS["codex"][COMMANDS["codex"].index("-m") + 1]):
            return subprocess.CompletedProcess([], 1, "", "refused: builder completion could not be recorded")
        if not finished:
            return subprocess.CompletedProcess([], 1, "", f"refused: builder {outcome} ({evidence.get('reason', 'no checked patch')})")
        output = gh_gateway.run_text(["pr", "create", "-R", repo, "--base", "main", "--head", branch,
                                      "--title", f"{title} (Refs #{number})", "--body",
                                      f"Refs #{number}\n\nBuilder check: PASS {head}\n\n## Proof\n\n{proof}"], timeout=40)
        return subprocess.CompletedProcess([], 0, output, "")

    return launch
