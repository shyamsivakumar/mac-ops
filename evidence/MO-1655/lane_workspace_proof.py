import json
import os
import runpy
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tests.test_builder_branch_match_proof import lane


REPO = "shyamsivakumar/mac-ops"
BRANCH = "proof/lane-fix"
MODEL = {"instanceId": "proof", "model": "proof"}
GIT = runpy.run_path(str(Path(__file__).with_name("fixer_workspace_proof.py")))["git"]


def run():
    with TemporaryDirectory() as directory:
        root = Path(directory) / "repo"
        root.mkdir()
        worktree = root.parent / "worker"
        config = root.parent / "tickets.json"
        GIT(root, "init", "--template=")
        GIT(root, "commit", "--allow-empty", "-m", "reviewed head")
        head = GIT(root, "rev-parse", "HEAD")
        GIT(root, "worktree", "add", "-b", BRANCH, str(worktree), head)
        thread = {"threadId": "thread", "projectId": "proof", "status": "completed", "worktreePath": str(worktree)}
        pull = {"number": 1, "headRefOid": head, "headRefName": BRANCH}
        fresh = {"type": "worktree", "baseRef": f"origin/{BRANCH}", "startFromOrigin": True}
        reuse = {"type": "existing_worktree", "worktreePath": str(worktree)}
        reserved = set()
        launches = []
        refuse = False

        def command(args, **kwargs):
            if args[0] == "git":
                return GIT(args[2], *args[3:])
            assert args[:2] == [lane.COORDQ, "start"]
            if refuse:
                raise subprocess.CalledProcessError(1, args, stderr="fixture queue failure")
            launches.append(json.loads(args[2])["workspaceStrategy"])
            return "queued #1"

        def send():
            lane.send("thread", "fix", "fixture", {}, "proof", repo=REPO, pr_number=1, force_fresh=True)
            return launches[-1]

        with patch.dict(os.environ, COORDQ_TICKETS_CONFIG=str(config)), \
                patch.multiple(lane, CFG={REPO: {"projectId": "proof"}}, DRY=False, PASS_WORKTREES=reserved), \
                patch.object(lane, "pr_action_skip", return_value=(pull, None)), \
                patch.object(lane, "t3", return_value={"thread": thread}), \
                patch.object(lane, "run", side_effect=command), \
                patch.object(lane.model_list, "first_available", return_value={"selection": MODEL}):
            for settings in ({}, {"RUNNER_PORT": True}):
                config.write_text(json.dumps(settings))
                reserved.clear()
                assert send() == reuse
                assert send() == fresh
                strangers = [{"threadId": "wrong-project", "projectId": "elsewhere", "branch": BRANCH}, thread]
                assert lane.find_builder_by_branch(REPO, pull, strangers, project_id="proof") == "thread"

            reserved.clear()
            refuse = True
            try:
                send()
            except subprocess.CalledProcessError:
                pass
            else:
                raise AssertionError("expected the fixture queue failure to propagate")
            assert not reserved
            refuse = False
            assert send() == reuse

            reserved.clear()
            GIT(worktree, "commit", "--allow-empty", "-m", "head changed after read")
            assert send() == fresh
            pull["headRefOid"] = GIT(worktree, "rev-parse", "HEAD")
            subdir = worktree / "nested"
            subdir.mkdir()
            for path in (None, str(root), str(root.parent / "missing"), str(subdir)):
                thread["worktreePath"] = path
                assert send() == fresh, f"unsafe workspace was reused: {path}"

        for name in ("lane_driver.py", "lane_fix.py"):
            source = Path(lane.__file__).with_name(name)
            assert "worktreePath" not in source.read_text(), f"{name} reads the adapter workspace field"
    print("lane workspace: flag parity, multi-thread match, repeat and failed dispatch, changed HEAD, invalid paths, 0 raw field sites")


if __name__ == "__main__":
    run()
