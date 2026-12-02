import contextlib
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest.mock import patch

BIN = Path(__file__).resolve().parents[1] / "coordinator" / "bin"
REPO = "shyamsivakumar/mac-ops"
ISSUE = 951
A = "test -f original"
B = "test -f replacement || { echo 'replacement missing'; exit 1; }"
C = "test -s replacement || { echo 'replacement empty'; exit 1; }"


def sha(cmd):
    return hashlib.sha256(cmd.encode()).hexdigest()


class ProofRescopeTest(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        directory = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.repo = directory / "checkout"
        self.repo.mkdir()
        self.settings = {"key": "MO", "proofOnOpen": True, "proofRequired": True, "checkout": str(self.repo)}
        self.issue = {"user": {"login": "me"}}
        self.journal = directory / "journal"
        (directory / "queue").mkdir()
        (directory / "queue" / "config.json").write_text('{"proofsPerRun": 1}')
        stack.enter_context(patch.dict(os.environ, {
            "COORD_JOURNAL_DIR": str(self.journal),
            "COORD_INBOX_HOOK": "off",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        }))
        self.git("init", "-qb", "main")
        self.git("commit", "-q", "--allow-empty", "-m", "baseline")
        self.git("remote", "add", "origin", str(self.repo))
        self.git("switch", "-qc", "build")
        (self.repo / "original").write_text("implemented")
        (self.repo / "replacement").write_text("implemented")
        self.git("add", "original", "replacement")
        self.git("commit", "-qm", "implementation")
        head = self.git("rev-parse", "HEAD")
        self.git("update-ref", "refs/pull/7/head", head)
        self.key = f"gate:{REPO}#7:{head}"
        self.event = {"pr": f"{REPO}#7", "head": head, "scopeIssue": str(ISSUE), "login": "me", "prAuthor": "me"}

        loader = SourceFileLoader("ticket_rescope_fixture", str(BIN / "ticket"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        self.ticket = importlib.util.module_from_spec(spec)
        loader.exec_module(self.ticket)
        import orb_bridge

        self.coordq = orb_bridge._coordq()
        self.set_body(B)
        for patcher in (
            patch.object(self.ticket, "CACHE_DIR", str(directory / "cache")),
            patch.object(self.ticket, "load_config", return_value={"repos": {REPO: self.settings}}),
            patch.object(self.ticket, "gh_json", return_value=self.issue),
            patch.object(self.ticket, "gh", return_value="me\n"),
            patch.object(self.coordq, "DIR", str(directory / "queue")),
            patch.object(self.coordq, "REPLAY_DIR", str(directory / "replay")),
            patch.object(self.coordq, "gh_json", return_value=[self.issue]),
            patch.object(self.coordq, "load_receipts", return_value={}),
            patch.object(self.ticket.journal, "assigned_arm", return_value=None),
            patch.object(self.ticket.journal, "installation_receipt", return_value={}),
        ):
            stack.enter_context(patcher)
        self.card = stack.enter_context(patch.object(self.coordq.alarms, "route_update", return_value="wrote"))
        self.ticket.journal.emit("ticket_opened", "ticket", repo=REPO, ticket=ISSUE, proof="red", proofSha=sha(A))

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.repo), "-c", "user.name=fixture", "-c", "user.email=fixture@example.com", *args],
            check=True, capture_output=True, text=True, timeout=10,
        ).stdout.strip()

    def set_body(self, command, signature="replacement missing"):
        self.issue["body"] = f"Proof command: {command}\nExpected red signature: {signature}\n"

    def rows(self):
        return [json.loads(line) for file in sorted(self.journal.glob("events-*.jsonl"))
                for line in file.read_text().splitlines() if line]

    def rescope(self):
        output = io.StringIO()
        with patch.object(sys, "argv", ["ticket", "rescope", f"{REPO}#{ISSUE}"]), \
             contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            try:
                self.ticket.main()
            except SystemExit as exc:
                return exc.code, output.getvalue()
        return 0, output.getvalue()

    def gate(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return self.coordq.proof_gate(self.settings, REPO, "7", self.event, self.key, False, set())

    def assert_refused(self, reason):
        before = self.rows()
        status, output = self.rescope()
        self.assertEqual(status, 2, output)
        self.assertIn(reason, output)
        self.assertNotIn("Traceback", output)
        self.assertEqual(self.rows(), before)

    def test_rescope_unblocks_the_cached_changed_head(self):
        self.assertIsNone(self.gate())
        self.assertIsNone(self.gate())
        self.assertEqual(self.coordq.load()["proofHeads"][self.key]["state"], "changed")
        self.assertIn(f"ticket rescope {REPO}#{ISSUE}", self.card.call_args.args[3]["why"])
        self.assertEqual(self.card.call_count, 1)

        status, output = self.rescope()
        self.assertEqual(status, 0, output)
        rows = [row for row in self.rows() if row["event"] in ("ticket_opened", "proof_rescoped")]
        self.assertEqual([row["event"] for row in rows], ["ticket_opened", "proof_rescoped"])
        self.assertEqual(rows[0]["data"]["proofSha"], sha(A))
        self.assertEqual(rows[1]["ticket"], ISSUE)
        self.assertEqual(rows[1]["data"]["previousSha"], sha(A))
        self.assertEqual(rows[1]["data"]["proofSha"], sha(B))

        proof = self.gate()
        self.assertIn("this head (green)", proof)
        self.assertIn(B, proof)
        self.assertEqual(self.card.call_args.args[2], "remove")
        self.assertEqual(self.gate(), proof)

    def test_rescope_invalidates_a_cached_green_proof_before_dispatch(self):
        self.set_body(A)
        self.assertIn(A, self.gate())
        replacement = "test -f missing-on-head || { echo 'replacement unavailable'; exit 1; }"
        self.set_body(replacement, "replacement unavailable")
        status, output = self.rescope()
        self.assertEqual(status, 0, output)

        self.assertIsNone(self.gate())
        kept = self.coordq.load()["proofHeads"][self.key]
        self.assertEqual(kept["state"], "unresolved")
        self.assertIn(replacement, kept["tail"])

    def test_latest_rescope_keeps_each_previous_sha(self):
        self.assertEqual(self.rescope()[0], 0)
        self.set_body(C, "replacement empty")
        self.assertEqual(self.rescope()[0], 0)
        self.assertEqual(self.coordq.opened_proof(REPO, ISSUE), (True, sha(C)))
        self.assertEqual(self.rescope()[0], 0)
        rescopes = [row["data"] for row in self.rows() if row["event"] == "proof_rescoped"]
        self.assertEqual([(row["previousSha"], row["proofSha"]) for row in rescopes], [(sha(A), sha(B)), (sha(B), sha(C))])

    def test_refuses_a_proof_that_passes_on_main(self):
        self.set_body("true")
        self.assert_refused("proof passes on main")

    def test_refuses_a_red_run_with_the_wrong_signature(self):
        self.set_body(B, "a different failure")
        self.assert_refused("signature matched: False")

    def test_refuses_if_main_cannot_be_fetched(self):
        self.git("remote", "set-url", "origin", str(self.repo / "missing"))
        self.assert_refused("cannot fetch origin/main")

    def test_refuses_if_the_red_runner_cannot_run(self):
        error = subprocess.CalledProcessError(128, ["git", "worktree", "add"], stderr="fixture worktree unavailable")
        with patch.object(self.ticket.proof_run, "run", side_effect=error):
            self.assert_refused("fixture worktree unavailable")

    def test_refuses_if_the_shell_cannot_execute_the_proof(self):
        for cmd, signature, code in (
            ("./", r"\./", 126),
            ("mo1550-missing-proof-fixture", "mo1550-missing-proof-fixture", 127),
        ):
            with self.subTest(code=code):
                self.set_body(cmd, signature)
                self.assert_refused(f"cannot run proof on origin/main (exit {code})")

    def test_refuses_an_issue_by_another_account(self):
        self.issue["user"]["login"] = "another"
        with patch.object(self.ticket.proof_run, "run") as runner:
            self.assert_refused("signed-in account")
        runner.assert_not_called()
