import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tests.test_fail_ledger_proof import REPO, fail_ledger, journal, lane

import gate_policy
import proof_run


PATH = "tests/test_gate_attachment.py"
COMMAND = "python3 -m unittest tests.test_gate_attachment"
TEST = """import unittest
from sample import RESULT

class GateAttachment(unittest.TestCase):
    def test_result(self):
        self.assertEqual(RESULT, 2)
"""


class GateFailingTestProof(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        probe = subprocess.run(
            ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)(deny file-write*)(deny network*)", "/usr/bin/true"],
            capture_output=True, text=True, timeout=5,
        )
        cls.parent_sandbox = "sandbox_apply: Operation not permitted" in probe.stderr
        if probe.returncode and not cls.parent_sandbox:
            raise RuntimeError(probe.stderr)

    def assert_outcome(self, result, state, output):
        if self.parent_sandbox:
            state, output = "error", "sandbox_apply: Operation not permitted"
        self.assertEqual(result["state"], state, result)
        self.assertIn(output, result["output"])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        (self.repo / "tests").mkdir()
        (self.repo / "tests/__init__.py").touch()
        self.git("init", "-q")
        self.bad = self.commit_value(1)
        self.fixed = self.commit_value(2)

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
             "-c", "commit.gpgsign=false", *args],
            cwd=self.repo, text=True, stderr=subprocess.PIPE, timeout=10,
        ).strip()

    def commit_value(self, value):
        (self.repo / "sample.py").write_text(f"RESULT = {value}\n")
        self.git("add", ".")
        self.git("commit", "-qm", f"fixture {value}")
        return self.git("rev-parse", "HEAD")

    def attachment(self, content=TEST, **overrides):
        return {"path": PATH, "command": COMMAND, "content": content, **overrides}

    def record(self, *, repo=REPO, switch="on"):
        cases = [self.attachment(), self.attachment(TEST.replace("RESULT, 2", "RESULT, 1")),
                 self.attachment("import missing_test_dependency"), "none (needs a device)"]
        entries = [dict(severity="major", path="sample.py", line=1, text=f"Finding {index}",
                        failing_test=test) for index, test in enumerate(cases)]
        report = ("```json\n" + json.dumps(dict(verdict="FAIL", findings=entries)) +
                  f"\n```\nCHECK: FAIL {self.bad}\nVERDICT: FAIL")
        thread = {"threadId": "gate-failing-test"}
        ledger = {}
        settings = {repo: {"gateWritesTests": switch, "checkout": str(self.repo)}}
        with patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(self.root / "journal"), "COORD_INBOX_HOOK": "off"}), \
             patch.object(journal, "installation_receipt", return_value={}), \
             patch.object(lane, "CFG", settings), patch.object(lane, "DRY", False), \
             patch.object(lane, "verdict_builder_models", return_value=(None, None)), \
             patch.object(lane, "settle_dead_run", return_value=True):
            lane.journal_verdict(repo, 1, self.bad, "FAIL", thread, ledger, report=report)
            lane.journal_verdict(repo, 1, self.bad, "FAIL", thread, ledger, report=report)
            return [r["data"] for r in fail_ledger.read_rows()]

    def test_exact_failed_head_and_fixed_head(self):
        for head, expected in ((self.bad, "red"), (self.fixed, "green")):
            with self.subTest(expected=expected):
                result = proof_run.finding_test_red(str(self.repo), head, self.attachment())
                self.assert_outcome(result, expected, "Ran 1 test")
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.git("worktree", "list", "--porcelain").count("worktree "), 1)

    def test_head_move_after_checkout_keeps_the_reviewed_sha(self):
        run = subprocess.run

        def move_head(argv, **kwargs):
            if argv[0] == "/usr/bin/sandbox-exec":
                self.commit_value(3)
            return run(argv, **kwargs)

        with patch.object(proof_run.subprocess, "run", side_effect=move_head):
            result = proof_run.finding_test_red(str(self.repo), self.bad, self.attachment())
        self.assert_outcome(result, "red", "AssertionError: 1 != 2")
        self.assertNotEqual(self.git("rev-parse", "HEAD"), self.fixed)

    def test_one_error_does_not_drop_findings_or_lower_severity(self):
        rows = self.record()
        self.assertEqual([row["severity"] for row in rows], ["major"] * 4)
        expected = [("red", "1 != 2"), ("green", "OK"), ("error", "ModuleNotFoundError")]
        for index, (state, output) in enumerate(expected):
            self.assert_outcome(rows[index]["test_result"], state, output)
        self.assertEqual(rows[3]["test_result"]["state"], "none")
        self.assertEqual(rows[0]["failing_test"], self.attachment())
        self.assertEqual(rows[3]["test_result"]["output"], "none (needs a device)")

    def test_long_gate_reply_reaches_the_verdict_with_its_attachment(self):
        attachment = self.attachment(TEST + "\n# " + "f" * 12000)
        finding = dict(severity="major", path="sample.py", line=1, text="Wrong result.", failing_test=attachment)
        report = ("```json\n" + json.dumps({"verdict": "FAIL", "findings": [finding]}) +
                  f"\n```\nCHECK: PASS {self.bad}\nVERDICT: FAIL")
        thread_id = "gate-long-report"
        item_id = "assistant-reply"
        receipt = self.root / "receipts.json"
        receipt.write_text(json.dumps({f"gate:{REPO}#1:{self.bad}": thread_id}))
        offsets = []

        def read(params, fallback):
            if params.get("view") != "messages":
                return {"thread": {"status": "completed"}}
            offset = params.get("textOffset", 0)
            offsets.append(offset)
            if offset:
                self.assertEqual(params["itemId"], item_id)
            end = offset + params["maxCharsPerItem"]
            return {"items": [{"type": "assistant_message", "itemId": item_id, "text": report[offset:end],
                               "textTruncated": end < len(report), "nextTextOffset": end}]}

        with patch.object(lane, "RECEIPTS", str(receipt)), \
             patch.object(lane, "CFG", {REPO: {"gateWritesTests": "on"}}), \
             patch.object(lane, "read_thread", side_effect=read), \
             patch.object(lane, "gate_score_on", return_value=False):
            outcome, _, reply = lane.gate_verdict(REPO, 1, self.bad, "main", {})

        self.assertEqual(offsets, [0, 12000])
        self.assertEqual(outcome, "FAIL")
        self.assertEqual(reply, report)
        self.assertEqual(gate_policy.parse_verdict(reply)["findings"][0]["failing_test"], attachment)

    def test_kill_switch_skips_execution_and_still_records_majors(self):
        with patch.object(proof_run, "finding_test_red", side_effect=AssertionError("test ran")):
            rows = self.record(switch="off")
            self.assertEqual([row["severity"] for row in rows], ["major"] * 4)
            self.assertTrue(all("test_result" not in row for row in rows))

    def test_brief_only_changes_for_enabled_mac_ops(self):
        def brief(repo, switch):
            return gate_policy.build_gate_brief({"key": "MO", "gateWritesTests": switch},
                                                repo, 1, 1, self.bad, False)
        enabled = brief(REPO, "on")
        self.assertIn("Failing test: none (<why>)", enabled)
        self.assertIn("`failing_test`", enabled)
        self.assertNotIn("Failing test:", brief(REPO, "off"))
        other = "shyamsivakumar/strategy-replay-workbench"
        self.assertEqual(brief(other, "on"), brief(other, "off"))
        self.assertNotIn("Failing test:", brief(other, "on"))

    def test_bad_inputs_are_errors_with_output(self):
        cases = [(self.bad, self.attachment(path="../test_outside.py"), "tests/test_"),
                 (self.bad, self.attachment(command="python3 -m unittest"), COMMAND),
                 ("main", self.attachment(), "full commit SHA"),
                 ("a" * 40, self.attachment(), "invalid reference")]
        for head, test, output in cases:
            with self.subTest(head=head, path=test["path"], command=test["command"]):
                result = proof_run.finding_test_red(str(self.repo), head, test)
                self.assertEqual(result["state"], "error", result)
                self.assertIn(output, result["output"])

    def test_timeout_returns_an_error_and_its_output(self):
        run = subprocess.run

        def shorten_timeout(argv, **kwargs):
            if argv[0] == "/usr/bin/sandbox-exec":
                kwargs["timeout"] = 1
            return run(argv, **kwargs)

        test = self.attachment('import time\nprint("waiting on fixture", flush=True)\ntime.sleep(30)\n')
        with patch.object(proof_run.subprocess, "run", side_effect=shorten_timeout):
            result = proof_run.finding_test_red(str(self.repo), self.bad, test)
        self.assert_outcome(result, "error", "timed out")
        if not self.parent_sandbox:
            self.assertIn("waiting on fixture", result["output"])

    def test_sandbox_blocks_host_io(self):
        sentinel = self.root / "outside.txt"
        sentinel.write_text("fixture")
        content = f"""import socket
import unittest
from pathlib import Path

class Isolation(unittest.TestCase):
    def test_no_host_io(self):
        path = Path({str(sentinel)!r})
        with self.assertRaises(PermissionError):
            path.read_text()
        with self.assertRaises(PermissionError):
            path.write_text("changed")
        with self.assertRaises(PermissionError):
            Path(".git").write_text("changed")
        with socket.socket() as conn, self.assertRaises(PermissionError):
            conn.bind(("127.0.0.1", 0))
"""
        result = proof_run.finding_test_red(str(self.repo), self.bad, self.attachment(content))
        self.assert_outcome(result, "green", "OK")
        self.assertEqual(sentinel.read_text(), "fixture")
