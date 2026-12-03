import asyncio
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from coordinator.bin import cli_runner, journal
from coordinator.bin.runner import Runner
from tests.test_gatekeep_backstop_reviewer import load_coordq

REPO = "shyamsivakumar/mo1656-fixture"
HEAD = "a" * 40
STALE = "b" * 40
MERGED = "c" * 40
BRANCH = "canary"
GIT_ENV = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
RUN = subprocess.run


def report(head):
    return f"CHECK: PASS {head}\nPROVIDES: PASS {head}\nVERDICT: PASS"


class RunnerWriteBoundary(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.config = self.root / "tickets.json"
        self.journal = self.root / "journal"
        self.journal.mkdir()
        self.config.write_text(json.dumps({"RUNNER_PORT": True, "repos": {REPO: {}}}))
        stack.enter_context(patch.dict(os.environ, COORDQ_TICKETS_CONFIG=str(self.config),
                                     COORDQ_DIR=str(self.root), COORD_JOURNAL_DIR=str(self.journal), COORD_INBOX_HOOK="off"))
        self.coordq = load_coordq()
        self.gateway = self.coordq.gh_gateway

    def git(self, cwd, *args):
        return RUN(["/usr/bin/git", "-C", str(cwd), *args], env=GIT_ENV, text=True,
                   capture_output=True, check=True, timeout=15).stdout.strip()

    def commit(self, cwd):
        self.git(cwd, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "--allow-empty", "--no-gpg-sign", "-m", "fixture")
        return self.git(cwd, "rev-parse", "HEAD")

    def repository_pair(self):
        workspace = self.root / "workspace"
        remote = self.root / "remote.git"
        workspace.mkdir()
        remote.mkdir()
        self.git(workspace, "init", "--initial-branch", BRANCH)
        self.git(remote, "init", "--bare")
        self.git(workspace, "remote", "add", "origin", str(remote))
        return workspace, remote, self.commit(workspace)

    def test_gateway_push_pins_one_branch_and_honors_flag_and_remote(self):
        workspace, remote, head = self.repository_pair()
        destinations = [f"https://github.com/{REPO}.git\n"]
        pushes = []

        def transport(argv, **kwargs):
            if argv[3:] == ["remote", "get-url", "--push", "--all", "origin"]:
                return subprocess.CompletedProcess(argv, 0, "".join(destinations), "")
            if argv[3:6] == ["-c", "remote.origin.mirror=false", "push"]:
                pushes.append(argv[-1])
                self.commit(workspace)
            return RUN(argv, **kwargs, env=GIT_ENV)

        with patch.object(self.gateway.subprocess, "run", side_effect=transport):
            original = self.config.read_text()
            for config in ('{"RUNNER_PORT": false}', '{"RUNNER_PORT": "true"}', '{}'):
                self.config.write_text(config)
                with self.subTest(config=config), self.assertRaisesRegex(ValueError, "requires RUNNER_PORT"):
                    self.gateway.push_branch(workspace, BRANCH)
            self.config.write_text(original)
            for branch in ("main", "master", "--mirror", "bad:branch"):
                with self.subTest(branch=branch), self.assertRaises((ValueError, subprocess.CalledProcessError)):
                    self.gateway.push_branch(workspace, branch)
            nested = workspace / "nested"
            nested.mkdir()
            with self.assertRaisesRegex(ValueError, "worktree root"):
                self.gateway.push_branch(nested, BRANCH)
            with self.assertRaises(subprocess.CalledProcessError):
                self.gateway.push_branch(workspace, BRANCH)
            self.git(workspace, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
            with self.assertRaisesRegex(ValueError, "default branch"):
                self.gateway.push_branch(workspace, "trunk")
            destinations.append("https://github.com/elsewhere/other.git\n")
            with self.assertRaisesRegex(ValueError, "one push URL"):
                self.gateway.push_branch(workspace, BRANCH)
            destinations.pop()
            self.assertEqual(pushes, [])
            self.assertEqual(self.gateway.push_branch(workspace, BRANCH), head)
        self.assertEqual(pushes, [f"{head}:refs/heads/{BRANCH}"])
        self.assertNotEqual(self.git(workspace, "rev-parse", "HEAD"), head)
        self.assertEqual(self.git(remote, "show-ref"), f"{head} refs/heads/{BRANCH}")
        print("Trusted push transferred exactly one ref at the observed SHA after the workspace head moved.")

    def test_gateway_rejects_unpinned_pass_and_remote_refusal(self):
        with patch.object(self.gateway, "run") as request:
            for bad in (None, "", report(STALE), report(HEAD) + f"\nCHECK: FAIL {HEAD}",
                        f"CHECK: PASS {STALE}\n" + report(HEAD), report(HEAD) + "\nVERDICT: FAIL"):
                with self.subTest(bad=bad):
                    self.assertIsNone(self.gateway.merge_pinned(REPO, 7, HEAD, bad))
            self.assertIsNone(self.gateway.merge_pinned("other/repo", 7, HEAD, report(HEAD)))
            self.assertEqual(self.gateway.merge_pinned(REPO, 7, HEAD, report(HEAD), dry_run=True), "would merge")
            request.assert_not_called()
            request.return_value = subprocess.CompletedProcess([], 1, "", "HTTP 409")
            self.assertEqual(self.gateway.merge_pinned(REPO, 7, HEAD, report(HEAD)), "refused: merge unconfirmed")
            request.assert_called_once_with(["gh", "api", "--method", "PUT", f"repos/{REPO}/pulls/7/merge",
                                             "-f", f"sha={HEAD}", "-f", "merge_method=squash"], timeout=40)

    def test_launcher_switches_only_the_verified_write(self):
        queue = self.coordq
        key = f"gate:{REPO}#7:{HEAD}"
        receipts = {key: "gate", "base:gate": "main", "brief:gate": "launcher-merges"}
        reply = {"thread": {"threadId": "gate", "status": "completed", "latestRunId": "run"},
                 "items": [{"type": "assistant_message", "runId": "run", "text": report(HEAD)}]}
        summary = {"state": "OPEN", "isDraft": False, "headRefOid": HEAD, "baseRefName": "main",
                   "author": {"login": "fixture"}, "labels": [], "body": "",
                   "statusCheckRollup": [{"state": "SUCCESS"}, {"status": "COMPLETED", "conclusion": "SUCCESS"}]}
        with patch.multiple(queue, load_receipts=lambda: receipts, kill_switch_on=lambda: False,
                            dispatch_stopped=lambda: False, shyam_review_hold_any=lambda *_: False,
                            t3_call=lambda *_: (0, json.dumps(reply))), \
             patch.object(self.gateway, "read_json", return_value=summary), \
             patch.object(self.gateway, "merge_pinned", wraps=self.gateway.merge_pinned) as port, \
             patch.object(self.gateway, "run", return_value=subprocess.CompletedProcess(
                 [], 0, json.dumps({"merged": True, "sha": MERGED}), "")) as request:
            for config in ('{"RUNNER_PORT": false}', '{"RUNNER_PORT": "true"}', '{', '{"RUNNER_PORT": true}'):
                with self.subTest(config=config):
                    self.config.write_text(config)
                    port.reset_mock()
                    request.reset_mock()
                    self.assertEqual(queue.launcher_merge(REPO, 7, HEAD), f"merged {MERGED}")
                    self.assertEqual(port.call_count, int(config == '{"RUNNER_PORT": true}'))
                    request.assert_called_once_with(["gh", "api", "--method", "PUT", f"repos/{REPO}/pulls/7/merge",
                                                     "-f", f"sha={HEAD}", "-f", "merge_method=squash"], timeout=40)
            port.reset_mock()
            request.reset_mock()
            summary["headRefOid"] = STALE
            self.assertIsNone(queue.launcher_merge(REPO, 7, HEAD))
            summary["headRefOid"] = HEAD
            summary["statusCheckRollup"][1]["conclusion"] = "PENDING"
            self.assertIsNone(queue.launcher_merge(REPO, 7, HEAD))
            port.assert_not_called()
            request.assert_not_called()

    def test_local_runner_process_refuses_merge_and_push(self):
        probe = RUN(["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)", "/usr/bin/true"],
                    env=GIT_ENV, capture_output=True, text=True, timeout=5)
        if probe.returncode == 71 and "sandbox_apply: Operation not permitted" in probe.stderr:
            self.skipTest("macOS cannot apply a second sandbox inside the ticket preflight sandbox")
        self.assertEqual(probe.returncode, 0, probe.stderr)
        workspace, remote, head = self.repository_pair()
        login_home = self.root / "login"
        login_home.mkdir()
        gh = login_home / "gh"
        gh.write_text("#!/bin/sh\nprintf 'fake gh reached\\n'\n")
        gh.chmod(0o700)
        command = ["/bin/sh", "-c", '''
set -eu
test -z "${GH_TOKEN+x}${GITHUB_TOKEN+x}${SSH_AUTH_SOCK+x}"
printf 'Three credential variables absent.\n'
if "$1" pr merge 7 2>&1; then exit 9; fi
if /usr/bin/git push "$2" HEAD:refs/heads/canary 2>&1; then exit 10; fi
printf 'VERDICT: PASS\n'
''', "canary", str(gh), str(remote)]

        async def canary():
            port = Runner()
            backend = cli_runner.CliRunner("canary", workspace, login_home, included_only=True)
            jobs = [port.start(backend, repo=REPO, pr=number, head=head, prompt="canary") for number in (7, 8)]
            for job in jobs:
                result = await port.read(job, wait=20)
                self.assertEqual(result["evidence"], {"outcome": "completed", "verdict": "PASS"}, result)
                self.assertIn("Three credential variables absent.", result["final"])
                self.assertEqual(result["final"].count("Operation not permitted"), 2, result["final"])
                self.assertNotIn("fake gh reached", result["final"])
            return jobs

        with patch.dict(os.environ, GH_TOKEN="fixture", GITHUB_TOKEN="fixture", SSH_AUTH_SOCK="fixture"), \
             patch.dict(cli_runner.COMMANDS, canary=command):
            jobs = asyncio.run(canary())
        rows = [row["data"]["job_id"] for row in journal.recent_rows() if row["event"] == "job_ended"]
        self.assertCountEqual(rows, jobs)
        self.assertEqual(self.git(remote, "for-each-ref"), "")
        print("Two local processes refused gh pr merge and git push with all three variables absent. "
              "2 expected job_ended rows, 2 recorded, 0 lost, 0 duplicates.")
