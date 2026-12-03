import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tests.test_gatekeep_backstop_reviewer import load_coordq

REPO = "shyamsivakumar/mac-ops"
BRANCH = "proof/repair"
BUILDER = "builder-proof"
FRESH = {"type": "worktree", "baseRef": "origin/" + BRANCH, "startFromOrigin": True}


def git(path, *args):
    return subprocess.check_output(
        ["git", "-C", str(path), "-c", "user.name=Proof", "-c", "user.email=proof@example.invalid",
         "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
        env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"},
        stderr=subprocess.PIPE, text=True, timeout=15,
    ).strip()


def run():
    q = load_coordq()
    from orb_dispatch import LiveRunner

    with TemporaryDirectory() as directory:
        root = Path(directory) / "source"
        root.mkdir()
        worktree = root.parent / "worker"
        git(root, "init", "--template=")
        git(root, "commit", "--allow-empty", "-m", "reviewed")
        head = git(root, "rev-parse", "HEAD")
        git(root, "worktree", "add", "-b", BRANCH, str(worktree), head)
        config = root.parent / "tickets.json"
        config_base = {"repos": {REPO: {"key": "MO", "projectId": "project"}}}
        pr = {"head": {"ref": BRANCH}}
        thread = dict(status="completed", worktreePath=str(worktree), providerInstanceId="codex", model="example")

        def call(tool, args):
            assert (tool, args) == ("t3_thread_read", {"threadId": BUILDER, "limit": 1})
            return 0, json.dumps({"thread": thread})

        def resolve(expected_model="example"):
            args, _ = q._fresh_fix_args(REPO, 20, head, pr, BUILDER, "Repair", "proof-job")
            if expected_model:
                assert args["modelSelection"] == {"instanceId": "codex", "model": expected_model}
            else:
                assert "modelSelection" not in args
            return args["workspaceStrategy"]

        with patch.dict(os.environ, COORDQ_TICKETS_CONFIG=str(config)), \
                patch.object(q, "TICKETS_CONFIG", str(config)), patch.object(q, "call", side_effect=call) as transport, \
                patch.object(q, "amp_allow", return_value=None), \
                patch.object(q, "_usable_builder_selection", side_effect=lambda selection, *a, **kw: selection if selection.get("model") else None), \
                patch.object(q, "with_model", side_effect=lambda launch: (launch, None)), \
                patch.object(LiveRunner, "read", autospec=True, side_effect=LiveRunner.read) as port_read:
            config.write_text(json.dumps(config_base))
            assert resolve() == {"type": "existing_worktree", "worktreePath": str(worktree)}
            assert port_read.call_count == 0
            config.write_text(json.dumps({**config_base, "RUNNER_PORT": True}))
            assert resolve() == {"type": "existing_worktree", "worktreePath": str(worktree)}
            assert port_read.call_count == 1, "flag-on bypassed the runner port"

            def move_head_during_read(tool, args):
                reply = call(tool, args)
                git(worktree, "commit", "--allow-empty", "-m", "moved during read")
                return reply

            transport.side_effect = move_head_during_read
            assert resolve() == FRESH
            transport.side_effect = call
            git(worktree, "switch", "-c", "other-branch", head)
            assert resolve() == FRESH
            git(worktree, "switch", BRANCH)
            git(worktree, "reset", "--hard", head)
            standalone = root.parent / "standalone"
            git(root, "clone", "--branch", BRANCH, str(root), str(standalone))
            for path, status in ((None, "completed"), (str(standalone), "completed"), (str(worktree), "running"),
                                 (str(root.parent / "missing"), "completed")):
                thread.update(worktreePath=path, status=status)
                assert resolve() == FRESH, (path, status)
            transport.side_effect = None
            for response in ((1, "unavailable"), (0, "{malformed")):
                transport.return_value = response
                assert resolve(expected_model=None) == FRESH, response
        print("fixer workspace: both routes reuse exact linked checkout; moved HEAD or branch, unsafe workspace, and bad read use fresh checkout")


if __name__ == "__main__":
    run()
