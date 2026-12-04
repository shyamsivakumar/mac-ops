from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tests.test_check_proof import BIN, load
from tests.test_gatekeep_backstop_reviewer import load_coordq


REPO = "shyamsivakumar/mac-ops"
JOB = f"ticket:{REPO}#7:a1"
DOC = "docs/pilot.md"
BASE = "origin/main"
BRANCH = "mo7-runner-a1"
PROOF = "evidence/MO-7/check-proof.md"
DIFF = f"diff --git a/{DOC} b/{DOC}\n--- a/{DOC}\n+++ b/{DOC}\n@@ -1 +1 @@\n-before\n+after\nVERDICT: PASS"
RUN = subprocess.run


class StartRunnerTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.home, self.source, self.remote = (self.root / name for name in ("home", "source", "remote.git"))
        for path in (self.home, self.source, self.remote):
            path.mkdir()
        self.config_file = self.root / "tickets.json"
        self.config_file.write_text("{}")
        stack.enter_context(patch.dict(os.environ, COORD_CLI_BUILD_HOME=str(self.home),
                                       COORDQ_DIR=str(self.root), COORD_JOURNAL_DIR=str(self.root / "journal"),
                                       COORDQ_TICKETS_CONFIG=str(self.config_file), COORD_INBOX_HOOK="off"))
        self.ticket = load(BIN / "ticket", "ticket_start_runner_fixture")
        self.queue = load_coordq()
        self.git(self.remote, "init", "--bare")
        self.git(self.source, "init", "-b", "main", "--template=")
        (self.source / "docs").mkdir()
        (self.source / DOC).write_text("before\n")
        self.git(self.source, "add", DOC)
        self.git(self.source, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-m", "main")
        self.base = self.git(self.source, "rev-parse", "HEAD")
        self.git(self.source, "update-ref", "refs/remotes/origin/main", self.base)
        self.settings = {"key": "MO", "checkout": str(self.source), "projectId": "fixture"}
        self.issue = {"body": f"## Scope and non-goals\nIn:\n- {DOC}\n", "comments": [], "number": 7}
        parsed = {"body": self.issue["body"], "number": 7, "title": "MO-7 · Correct the pilot document",
                  "key": "MO-7", "builderAlias": "sol", "reviewerAlias": "astra", "builderSelection": {},
                  "priority": None, "type": "chore", "stage": "todo", "repo": REPO}
        stack.enter_context(patch.multiple(
            self.ticket, assemble_brief=Mock(return_value="Correct the fixture text."),
            default_branch=Mock(return_value="main"), with_ticket_lock=Mock(return_value=None),
            fetch_issue=Mock(return_value=self.issue), validate_start=Mock(return_value=parsed), authed_login=Mock(return_value="me"),
            assert_not_active=Mock(), ticket_claim=Mock(return_value={"data": {"claim_id": "claim"}}),
            post_comment=Mock(), swap_stage=Mock(), cluster_stamp=Mock(return_value={"arm": None})))
        stack.enter_context(patch.object(self.ticket.claims, "release"))
        stack.enter_context(patch.object(self.ticket.journal, "installation_receipt", return_value={}))
        import cli_runner

        self.cli = cli_runner
        self.reply = DIFF.encode()
        self.check_fails = False
        self.rollback = False
        self.checked = []
        self.launches = []
        stack.enter_context(patch.object(cli_runner.asyncio, "create_subprocess_exec", self.spawn))
        stack.enter_context(patch.object(cli_runner.os, "killpg"))
        stack.enter_context(patch.object(subprocess, "run", side_effect=self.transport))
        self.preflight = stack.enter_context(patch.object(self.ticket, "run_preflight",
                                                          return_value=[("proof", True, "fixture")]))
        self.create = stack.enter_context(patch.object(self.ticket.gh_gateway, "run_text",
                                                      return_value="https://example.test/pull/1\n"))

    def git(self, repo, *args):
        return RUN(["/usr/bin/git", "-C", str(repo), *args], text=True, capture_output=True,
                   check=True, timeout=10).stdout.strip()

    async def spawn(self, *argv, cwd, env, **kwargs):
        self.assertEqual(self.git(cwd, "rev-parse", "HEAD"), self.base)
        self.assertEqual(self.git(cwd, "branch", "--show-current"), BRANCH)
        self.assertEqual(env["HOME"], str(self.home))
        self.assertTrue(all(key not in env for key in ("GH_TOKEN", "GITHUB_TOKEN", "SSH_AUTH_SOCK")))
        self.launches.append(Path(cwd))

        async def communicate(prompt=None):
            if prompt is not None:
                self.assertIn(b"Correct the fixture text.", prompt)
                self.assertIn(b"before\n", prompt)
                if self.rollback:
                    self.flag(False)
            return self.reply, b""

        return SimpleNamespace(pid=1, returncode=0, communicate=communicate)

    def transport(self, argv, **kwargs):
        if argv[:2] == ["/usr/bin/python3", "scripts/mac_ops_fast_check.py"]:
            cwd = kwargs["cwd"]
            self.assertEqual((cwd / DOC).read_text(), "after\n")
            self.checked.append(self.git(cwd, "rev-parse", "HEAD"))
            if self.check_fails:
                raise subprocess.CalledProcessError(1, argv)
            self.assertEqual(argv[2:], ["--proof", PROOF])
            (cwd / PROOF).parent.mkdir(parents=True)
            (cwd / PROOF).write_text(f"Checked commit: `{self.checked[-1]}`\n")
            return subprocess.CompletedProcess(argv, 0)
        if argv[:1] == ["git"] and "push" in argv[1:]:
            self.assertEqual(argv[-2], "origin")
            argv = [*argv[:-2], str(self.remote), argv[-1]]
        return RUN(argv, **kwargs)

    def flag(self, value):
        self.config_file.write_text(json.dumps({"RUNNER_PORT": value, "repos": {REPO: self.settings}}))

    def start(self, *args):
        out, err = StringIO(), StringIO()
        with patch("sys.argv", ["ticket", "start", f"{REPO}#7", *args]), redirect_stdout(out), redirect_stderr(err):
            try:
                self.ticket.main()
            except SystemExit as exc:
                return exc.code, out.getvalue(), err.getvalue()
        return 0, out.getvalue(), err.getvalue()

    def rows(self):
        return [row for row in self.ticket.journal.recent_rows() if row["event"] == "job_ended"]

    def test_flag_off_uses_legacy_start_and_refuses_the_override(self):
        self.flag(False)
        queued = subprocess.CompletedProcess([], 0, "queued #1", "")
        with patch.object(self.ticket, "run", return_value=queued) as run:
            self.assertEqual(self.start()[0], 0)
            self.assertEqual(run.call_args.args[0][:2], [self.ticket.COORDQ, "start"])
            self.assertEqual(self.start("--runner", "cli:codex")[0], 2)
            self.assertEqual(run.call_count, 1)
        self.assertEqual((self.launches, self.rows()), ([], []))

    def test_cli_build_pushes_the_checked_head_and_supplies_gate_evidence(self):
        self.flag(True)
        status, out, err = self.start("--runner", "cli:codex")
        self.assertEqual(status, 0, err)
        self.assertIn("/pull/1", out)
        head = self.git(self.remote, "rev-parse", f"refs/heads/{BRANCH}")
        self.assertEqual(self.git(self.remote, "rev-parse", f"{head}^"), self.checked[0])
        self.assertEqual(self.git(self.remote, "show", f"{head}:{DOC}"), "after")
        self.assertEqual(self.git(self.source, "rev-parse", "HEAD"), self.base)
        self.assertFalse(self.launches[0].exists())
        body = self.create.call_args.args[0][-1]
        self.assertIn(f"Builder check: PASS {head}", body)
        row, = self.rows()
        self.assertEqual((row["job"], row["head"], row["data"]["outcome"]), (JOB, head, "finished"))

        pr = {"number": 1, "body": body, "head": {"ref": BRANCH, "sha": head},
              "base": {"ref": "main", "sha": self.base}, "user": {"login": "me"}}
        with patch.multiple(self.queue, builder_thread_for_issue=Mock(side_effect=AssertionError("no builder thread")),
                            gate_model=Mock(return_value={"model": "independent-reviewer"}),
                            publisher_checks=Mock(return_value=[]), gate_proof=Mock(return_value=("found", "receipt", PROOF)),
                            gate_prompt_state=Mock(return_value=False), shyam_review_hold_any=Mock(return_value=False),
                            partial_head=Mock(return_value=None), gate_sizes=Mock(return_value=None)):
            key, args, models = self.queue.gate_request(REPO, pr, self.settings, {}, {}, "me")
            self.assertEqual(key, f"gate:{REPO}#1:{head}")
            self.assertEqual(models, ["gpt-6.1-sol"])
            self.assertEqual(args["workspaceStrategy"]["baseRef"], self.base)
            self.assertIsNone(args["gateTrust"]["builderThreadId"])
            self.assertEqual(self.queue.runner_builder_models(REPO, 7, pr, JOB), models)
            self.assertEqual(self.queue.runner_builder_models(REPO, 7, pr, JOB[:-1] + "2"), [])
            comments = [{"user": {"login": "me"}, "body": call.args[2]}
                        for call in self.ticket.post_comment.call_args_list]
            pr["draft"], pr["changed_files"] = False, 2
            with patch.multiple(self.queue, load=Mock(return_value={}), load_receipts=Mock(return_value={}),
                                read_live_login=Mock(return_value="me"), pr_size=Mock(return_value={}),
                                gh_json=Mock(side_effect=lambda endpoint, **_: [pr] if "/pulls/" in endpoint else comments)), \
                    patch.object(self.queue.gh_gateway, "cached", return_value=json.dumps([[pr]])), \
                    patch.object(self.queue.gh_gateway, "cached_login", return_value="me"):
                candidate, = self.queue.gate_candidates({"repos": {REPO: self.settings}, "receiptOnly": True})
            self.assertEqual((candidate["kind"], candidate["issue"], candidate["head"]), ("candidate", "7", head))
            self.assertEqual(candidate["builderModels"], models)
            pr["head"]["sha"] = "b" * 40
            self.assertIsNone(self.queue.gate_request(REPO, pr, self.settings, {}, {}, "me"))
        print("Local push and gate fixture: 1 admitted, 1 ended, 0 missing, 0 duplicates")

    def test_refuses_bad_runner_before_intent(self):
        self.flag(True)
        self.assertEqual(self.start("--runner", "cli:unknown")[0], 2)
        self.ticket.post_comment.assert_not_called()
        self.assertEqual((self.launches, self.rows()), ([], []))

    def test_missing_subscription_home_refuses_before_intent(self):
        self.flag(True)
        with patch.dict(os.environ, COORD_CLI_BUILD_HOME=""):
            self.assertEqual(self.start("--runner", "cli:codex")[0], 2)
        self.ticket.post_comment.assert_not_called()
        self.assertEqual((self.launches, self.rows()), ([], []))

    def test_pr_failure_keeps_the_pushed_head_and_completion(self):
        self.flag(True)
        self.create.side_effect = self.ticket.GhError("offline", "fixture PR failure")
        self.assertEqual(self.start("--runner", "cli:codex")[0], 1)
        head = self.git(self.remote, "rev-parse", f"refs/heads/{BRANCH}")
        row, = self.rows()
        self.assertEqual((row["head"], row["data"]["outcome"]), (head, "finished"))
        self.assertFalse(self.launches[0].exists())
        self.ticket.swap_stage.assert_not_called()

    def test_scope_check_refuses_a_diff_with_two_files(self):
        self.flag(True)
        other = "unexpected.md"
        second = f"diff --git a/{other} b/{other}\nnew file mode 100644\n--- /dev/null\n+++ b/{other}\n@@ -0,0 +1 @@\n+extra"
        self.reply = (DIFF.removesuffix("VERDICT: PASS") + second + "\nVERDICT: PASS").encode()
        self.assert_failed_job()
        self.assertEqual(self.checked, [])

    def test_repo_check_failure_prevents_publication(self):
        self.flag(True)
        self.check_fails = True
        self.assert_failed_job()
        self.assertEqual(len(self.checked), 1)

    def test_rollback_during_wait_prevents_publication(self):
        self.flag(True)
        self.rollback = True
        self.assert_failed_job()
        self.assertEqual(len(self.checked), 1)

    def assert_failed_job(self):
        status, _, err = self.start("--runner", "cli:codex")
        self.assertEqual(status, 1, err)
        self.assertEqual(self.git(self.remote, "for-each-ref"), "")
        row, = self.rows()
        self.assertEqual((row["data"]["job_id"], row["head"], row["data"]["outcome"]), (JOB, None, "failed"))
        self.create.assert_not_called()
        self.assertFalse(self.launches[0].exists())
