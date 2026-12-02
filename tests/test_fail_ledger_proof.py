import importlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "coordinator" / directory) for directory in ("bin", "overnight")]
fail_ledger = importlib.import_module("fail_ledger")
journal = importlib.import_module("journal")
lane = importlib.import_module("lane_driver")

REPO = "shyamsivakumar/mac-ops"
FIRST, NEXT = "a" * 40, "b" * 40
REPORT = """Major — [worker.py:10](/checkout/worker.py:10). State is lost.
The next tick reads an empty queue.

- **Minor:** The gate reached the round cap.
Critical, `worker.py:5` is outside the declared scope.

CHECK: FAIL {head}
VERDICT: FAIL
"""


class FailLedgerProof(unittest.TestCase):
    def setUp(self):
        folder = self.enter_folder()
        self.root = Path(folder)
        env = patch.dict(os.environ, COORD_JOURNAL_DIR=folder, COORD_INBOX_HOOK="off")
        env.start()
        self.addCleanup(env.stop)

    def enter_folder(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return temp.name

    def capture(self, head, thread, ledger, report, verdict="FAIL", dry=False):
        snapshot = {"repos": {REPO: {"prs": [{"number": 7, "body": "Refs #42"}]}}}
        with patch.object(lane, "DRY", dry), patch.object(lane, "SNAPSHOT", snapshot), patch.object(lane, "settle_read_gate"):
            lane.journal_verdict(REPO, 7, head, verdict, {"threadId": thread}, ledger, report=report)

    def cli(self, *args):
        output = io.StringIO()
        with patch.object(sys, "argv", ["fail_ledger.py", *args]), redirect_stdout(output), redirect_stderr(output):
            try:
                fail_ledger.main()
            except SystemExit as exc:
                self.assertEqual(exc.code, 1)
        return output.getvalue()

    def verdict(self, thread, head=FIRST, pr=7):
        return journal.emit("gate_verdict", "test", repo=REPO, pr=pr, head=head, thread=thread,
                            verdict="FAIL", **{"class": "logic"})

    @staticmethod
    def reply(head, report):
        prompt = f"Task: https://github.com/{REPO}/issues/42\nRead the diff on head {head}."
        items = [{"type": "user_message", "position": 0, "text": prompt},
                 {"type": "assistant_message", "position": 2, "text": report}]
        return subprocess.CompletedProcess([], 0, json.dumps({"items": items}).encode())

    def test_live_fail_survives_pass_merge_and_is_idempotent(self):
        ledger = {}
        report = REPORT.format(head=FIRST)
        self.capture(FIRST, "dry", ledger, report, dry=True)
        self.assertEqual(list(self.root.iterdir()), [])
        self.capture(FIRST, "gate", ledger, report)
        self.capture(FIRST, "gate", ledger, report)
        self.capture(FIRST, "gate", {}, report)
        rows = list(fail_ledger.read_rows())
        self.assertEqual([r["data"]["severity"] for r in rows], ["major", "minor", "critical"])
        self.assertEqual([r["data"]["mode"] for r in rows], ["unlabeled", "ROUND_CAP", "POLICY_SCOPE"])
        self.assertEqual(rows[0]["ticket"], 42)
        self.assertEqual(rows[0]["data"]["reason"], "logic")
        self.assertIn("The next tick", rows[0]["data"]["text"])
        before = Path(journal.journal_path(time.time())).read_bytes()
        self.capture(NEXT, "fix-gate", ledger, f"CHECK: PASS {NEXT}\nVERDICT: PASS", verdict="PASS")
        journal.emit("merged", "test", repo=REPO, pr=7, ticket=42, head=NEXT)
        self.assertEqual(list(fail_ledger.read_rows()), rows)
        self.assertTrue(Path(journal.journal_path(time.time())).read_bytes().startswith(before))

    def test_backfill_skips_unreadable_threads_and_deduplicates_later_head(self):
        self.verdict("first")
        self.verdict("next", NEXT)
        self.verdict("gone")
        self.verdict("malformed")
        self.verdict("changed")
        with open(journal.journal_path(time.time()), "a") as handle:
            handle.write("not json\n")
        responses = {
            "first": self.reply(FIRST, REPORT.format(head=FIRST)),
            "next": self.reply(NEXT, REPORT.replace("worker.py:10", "worker.py:99").format(head=NEXT)),
            "gone": subprocess.TimeoutExpired("t3mcp", 10),
            "malformed": subprocess.CompletedProcess([], 0, b'{"items":42}'),
            "changed": self.reply(FIRST, REPORT.format(head=NEXT)),
        }

        def read(argv, **kwargs):
            self.assertEqual(argv[:3], ["t3mcp", "call", "t3_thread_read"])
            reply = responses[json.loads(argv[3])["threadId"]]
            if isinstance(reply, Exception):
                raise reply
            return reply

        with patch.object(fail_ledger.subprocess, "run", side_effect=read):
            self.assertEqual(self.cli("backfill"), "verdicts=5 added=6 skipped=4\n")
            self.assertEqual(self.cli("backfill"), "verdicts=5 added=0 skipped=4\n")
        rows = self.cli("repeats").splitlines()
        self.assertEqual(rows[-1], "repeats=3")
        self.assertTrue(all(json.loads(row)["count"] == 2 for row in rows[:-1]))
        self.assertEqual({row["ticket"] for row in list(fail_ledger.read_rows())}, {42})
        self.assertEqual(self.cli("repeats", "--since", "2999-01-01"), "repeats=0\n")

    def test_structured_findings_and_hand_labels(self):
        structured = {"verdict": "FAIL", "findings": [
            {"severity": "major", "path": "proof.md", "line": None, "text": "Invalid proof receipt"},
            {"severity": "critical", "path": "work.py", "line": 12, "text": "Exceeds the 150-line cap"},
            {"severity": "minor", "path": "work.py", "line": None, "text": "The caller can use an empty result"},
        ]}
        report = f"```json\n{json.dumps(structured)}\n```\nVERDICT: FAIL"
        self.capture(FIRST, "first", {}, report)
        self.capture(NEXT, "next", {}, report)
        original = list(fail_ledger.read_rows())
        labels = self.root / "labels.csv"
        labels.write_text(f"repo,pr,head,finding_index,mode\n{REPO},7,{NEXT},3,LOGIC_STATE\n{REPO},7,{FIRST},3,GUESS\n")
        self.assertEqual(self.cli("label", str(labels)), "added=1 skipped=1\n")
        self.assertEqual(list(fail_ledger.read_rows())[:-1], original)
        self.assertEqual([row["data"]["mode"] for row in original[:3]], ["PROOF_RECEIPT", "SIZE_CAP", "unlabeled"])
        finding = next(json.loads(row) for row in self.cli("repeats").splitlines()[:-1] if "empty result" in row)
        self.assertEqual([r[-1] for r in finding["occurrences"]], ["unlabeled", "LOGIC_STATE"])

    def test_two_writers_append_one_copy(self):
        source = self.verdict("first")
        rows = list(fail_ledger.findings(source, REPORT.format(head=FIRST)))
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(fail_ledger.append_findings, [rows, rows]))
        self.assertEqual(sorted(results), [(0, 0), (3, 0)])
        self.assertEqual(len(list(fail_ledger.read_rows())), 3)

    def test_repeat_counts_distinct_pr_heads(self):
        reply = "Major: Queue state is lost.\nVERDICT: FAIL"
        self.capture(FIRST, "trial", {}, reply)
        self.capture(FIRST, "retry", {}, reply)
        self.assertEqual(len(list(fail_ledger.read_rows())), 2)
        self.assertEqual(self.cli("repeats"), "repeats=0\n")
        other_pr = self.verdict("other-pr", FIRST, pr=9)
        fail_ledger.append_findings(fail_ledger.findings(other_pr, reply))
        findings, summary = self.cli("repeats").splitlines()
        self.assertEqual(summary, "repeats=1")
        self.assertEqual(json.loads(findings)["count"], 2)

    def test_unreadable_journal_counts_one_skip(self):
        self.assertEqual(self.cli("backfill"), "skipped=1 (journal or label file unreadable)\n")
        self.verdict("first")
        with patch.object(Path, "read_bytes", side_effect=PermissionError):
            self.assertEqual(self.cli("backfill"), "skipped=1 (journal or label file unreadable)\n")
        self.assertEqual(list(fail_ledger.read_rows()), [])
