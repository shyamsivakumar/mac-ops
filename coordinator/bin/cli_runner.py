import asyncio
from contextlib import contextmanager, suppress
import os
from pathlib import Path
import shlex
import signal
import subprocess
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

if __package__:
    from . import journal
    from .proof_run import _checkout
else:
    import journal
    from proof_run import _checkout
if TYPE_CHECKING:
    import core_runner
elif __package__:
    from . import core_runner
else:
    import core_runner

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
QUOTA = core_runner.QUOTA
exchange = core_runner.exchange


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
    host = Path.home()
    return core_runner.sandbox_profile(
        scratch, home,
        extra_read_paths=(host / ".local/lib/node_modules", host / ".local/share/claude/versions", host / ".hermes/node"),
        extra_write_paths=(Path(home) / ".codex",), host=host,
    )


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
        return core_runner.format_start_result(final, evidence)

    async def run_workspace(self, job_id, base_ref, branch, prompt, *, deliver=None):
        head = None

        @contextmanager
        def workspace():
            nonlocal head
            with TemporaryDirectory(prefix=core_runner.workspace_prefix(job_id)) as scratch:
                cwd = Path(scratch) / "checkout"
                env = core_runner.workspace_git_env(scratch)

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
        if failure := core_runner.preflight_guard(self.included_only, self.home):
            return None, failure
        try:
            with checkout as (cwd, env):
                scratch = Path(cwd).parent
                env["PATH"] = core_runner.sanitize_path(env["PATH"])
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
                        final, exit_err = core_runner.classify_process_output(process.returncode, out, err, quota_re=QUOTA)
                        if exit_err:
                            return None, exit_err
                finally:
                    with suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                    await process.communicate()
                if deliver and (payload := core_runner.extract_pass_payload(final)) is not None:
                    deliver(Path(cwd), payload)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, EOFError, asyncio.TimeoutError) as exc:
            return None, dict(outcome="failed", reason=type(exc).__name__)
        return core_runner.classify_verdict(final)


def ticket_builder(selection, repo, settings, ticket):
    import close_check
    import gh_gateway
    import journal
    from proof_file import path_for

    home = os.environ.get("COORD_CLI_BUILD_HOME")
    if selection != "cli:codex" or repo != close_check.MAC_OPS_REPO or ticket["builderAlias"] != "sol":
        raise ValueError("the pilot requires cli:codex on a mac-ops ticket assigned to sol")
    if not core_runner.is_isolated_home(home, require_absolute=True):
        raise ValueError("an isolated subscription home must be set in COORD_CLI_BUILD_HOME")
    path = core_runner.select_pilot_doc(close_check.scope_tokens(ticket["body"]), stacked_on=ticket.get("stackedOn"), checkout=settings.get("checkout"))
    number, title = ticket["number"], ticket["title"]
    proof = path_for(settings["key"], number)
    backend = CliRunner("codex", Path(settings["checkout"]).expanduser(), home, included_only=True)

    def launch(payload, preflight, may_publish):
        job = payload["clientRequestId"]
        attempt = journal.parse_request_id(job)["attempt"]
        branch = core_runner.runner_branch_name(number, attempt)
        base = payload["workspaceStrategy"]["baseRef"]
        pushed = None

        def prompt(cwd):
            return core_runner.build_doc_edit_prompt(cwd, path, payload["message"])

        def deliver(cwd, diff):
            nonlocal pushed
            env = core_runner.deliver_git_env(cwd)
            def git(*args, stdin=None):
                return subprocess.run(["git", *args], cwd=cwd, env=env, timeout=30, check=True,
                                      input=stdin, capture_output=True, text=True).stdout.strip()
            core_runner.validate_single_file_patch(diff, path)
            git("apply", "--index", "--whitespace=error", "-", stdin=diff + "\n")
            core_runner.validate_staged_doc_change(git("diff", "--cached", "--name-status", "--no-renames"),
                                                   git("ls-files", "-s", "--", path), path)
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
            finished, outcome = core_runner.resolve_builder_outcome(pushed, head, evidence)
        except KeyboardInterrupt:
            evidence, finished, outcome = {"outcome": "stopped"}, False, "stopped"
        if not journal.emit("job_ended", "ticket-runner", job_id=job, outcome=outcome, head=pushed,
                            repo=repo, ticket=number, attempt=job, kind="build",
                            model=core_runner.command_flag_value(COMMANDS["codex"], "-m")):
            return subprocess.CompletedProcess([], 1, "", "refused: builder completion could not be recorded")
        if not finished:
            return subprocess.CompletedProcess([], 1, "", f"refused: builder {outcome} ({evidence.get('reason', 'no checked patch')})")
        output = gh_gateway.run_text(core_runner.build_pr_create_argv(repo, branch, title, number, head, proof), timeout=40)
        return subprocess.CompletedProcess([], 0, output, "")

    return launch
