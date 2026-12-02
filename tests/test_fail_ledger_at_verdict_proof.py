import importlib
import io
import json
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tests.test_fail_ledger_proof import REPO, FIRST, NEXT, fail_ledger, journal, lane

gym = importlib.import_module("gym")
THREAD = "gate-at-verdict"
MODEL = "gpt-6.2-sol"
STRUCTURED = [
    {"severity": "major", "path": "src/worker.py", "line": 42,
     "text": "The wait drops state in `src/worker.py:42`.\n\nRetry calls `src/retry.py` with an empty queue."},
    {"severity": "minor", "path": "n/a", "line": None, "text": "The receipt has no run key."},
]
REPORT = "```json\n" + json.dumps({"verdict": "FAIL", "findings": STRUCTURED}) + "\n```\nVERDICT: FAIL"


class FailLedgerAtVerdictProof(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        enter = stack.enter_context
        self.root = Path(enter(tempfile.TemporaryDirectory()))
        self.journal_dir = self.root / "journal"
        self.receipts = self.root / "receipts.json"
        self.receipts.write_text(json.dumps({f"gate:{REPO}#7:{FIRST}": THREAD, f"builder_model:{THREAD}": MODEL}))
        enter(patch.dict("os.environ", {"COORD_JOURNAL_DIR": str(self.journal_dir), "COORD_INBOX_HOOK": "off"}))
        enter(patch.object(journal, "installation_receipt", return_value={}))
        enter(patch.object(lane, "RECEIPTS", str(self.receipts)))
        enter(patch.object(lane, "SNAPSHOT", {"repos": {REPO: {"prs": [{"number": 7, "body": "Refs #1594"}]}}}))
        enter(patch.object(lane, "DRY", False))
        enter(patch.object(lane, "gate_score_on", return_value=False))
        self.settle = enter(patch.object(lane, "settle_dead_run", return_value=True))

    def record(self, report, head=FIRST, ledger=None):
        lane.journal_verdict(REPO, 7, head, "FAIL", {"threadId": THREAD}, {} if ledger is None else ledger, report=report)

    def rows(self):
        return list(fail_ledger.read_rows()) if self.journal_dir.exists() else []

    def journal_file(self):
        return next(self.journal_dir.glob("events-*.jsonl"))

    def test_finished_gate_is_captured_before_settlement_and_gym_reads_it(self):
        ledger = {}
        reply = {"items": [{"type": "assistant_message", "text": REPORT}]}
        with patch.object(lane, "read_thread", side_effect=[{"thread": {"status": "running"}},
                                                           {"thread": {"status": "completed"}}, reply]) as read:
            self.assertEqual(lane.gate_verdict(REPO, 7, FIRST, "main", ledger)[0], "running")
            self.assertEqual(self.rows(), [])
            verdict, gate, report = lane.gate_verdict(REPO, 7, FIRST, "main", ledger)
            self.assertEqual(verdict, "FAIL")

            def settle(thread):
                self.assertEqual(thread, THREAD)
                rows = self.rows()
                self.assertEqual(len(rows), 2)
                self.assertEqual([r["data"]["text"] for r in rows], [f["text"] for f in STRUCTURED])
                self.assertEqual([r["data"].get("paths") for r in rows], [["src/worker.py", "src/retry.py"], []])
                self.assertEqual([(r["repo"], r["pr"], r["head"], r["ticket"], r["data"].get("builder_model"))
                                  for r in rows], [(REPO, 7, FIRST, 1594, MODEL)] * 2)
                return True

            self.settle.side_effect = settle
            lane.journal_verdict(REPO, 7, FIRST, verdict, gate, ledger, report=report)
            self.assertEqual(read.call_count, 3)
        self.settle.side_effect = None
        self.settle.assert_called_once_with(THREAD)
        with patch.object(lane, "read_thread", side_effect=OSError("thread is no longer readable")) as read:
            saved = self.journal_file().read_bytes()
            self.record(report, ledger=ledger)
            self.assertEqual(self.journal_file().read_bytes(), saved)
            self.record(report)
            self.assertEqual(len(self.rows()), 2)
            self.record(report, head=NEXT)
            proposals = list(gym.candidates(gym.read_rows(), "2026-12-03"))
            self.assertEqual(len(proposals), 2)
            self.assertTrue(all({r["head"] for r in p["evidence_refs"]} == {FIRST, NEXT} for p in proposals))
            read.assert_not_called()

    def test_prose_keeps_paragraphs_and_paths(self):
        text = ("[coordinator/bin/coordq:10](/checkout/coordinator/bin/coordq:10) drops the receipt.\n\n"
                "### Why this fails\n\n`bin/coordq` calls `queue.pop()` and `journal.emit`. "
                "See [driver.py](src/driver.py) and docs/recovery.md.")
        self.record(f"Major: {text}\n\nCHECK: FAIL {FIRST}\nVERDICT: FAIL")
        row, = self.rows()
        self.assertEqual(row["data"]["text"], text)
        self.assertEqual(row["data"].get("paths"),
                         ["coordinator/bin/coordq", "bin/coordq", "src/driver.py", "docs/recovery.md"])
        self.assertEqual(row["data"]["fingerprint"], "drops the receipt")

    def test_malformed_or_empty_fail_still_records_raw_report(self):
        self.receipts.write_text("{broken receipt")
        ledger = {f"journal-verdict:{THREAD}:{FIRST}:FAIL": "gate_verdict"}
        malformed = [{"severity": s, "path": "n/a", "line": None, "text": "The queue drops state."}
                     for s in ("major", "unknown")]
        mixed = "```json\n" + json.dumps({"verdict": "FAIL", "findings": malformed}) + "\n```\nVERDICT: FAIL"
        for head, report in ((FIRST, "\n```json\n{broken}\n```\nVERDICT: FAIL\n"), (NEXT, ""), ("c" * 40, mixed)):
            with self.subTest(head=head):
                self.record(report, head=head, ledger=ledger)
                self.record(report, head=head, ledger=ledger)
                row, = (r for r in self.rows() if r["head"] == head)
                self.assertEqual((row["data"]["mode"], row["data"]["text"], row["data"]["paths"]),
                                 ("unparsed", report, []))
                self.assertIsNone(row["data"]["builder_model"])

    def test_partial_append_retries_only_the_missing_row(self):
        ledger = {}
        emit = journal.emit

        def partial(event, actor, **fields):
            if event == "gate_finding" and fields["finding_index"] == 2:
                return None
            return emit(event, actor, **fields)

        with patch.object(journal, "emit", side_effect=partial), redirect_stdout(io.StringIO()) as output, \
                patch.object(lane, "merge_candidates", return_value=[(7, FIRST, THREAD, "main")]), \
                patch.object(lane, "gate_verdict", return_value=("FAIL", {"threadId": THREAD}, REPORT)):
            lane.merge_pass(REPO, ledger)
        self.assertEqual(ledger[f"merge-pass:{REPO}#7:{FIRST}:{THREAD}"], "FAIL")
        self.settle.assert_not_called()
        self.assertIn("skipped=1", output.getvalue())
        before = self.journal_file().read_bytes()
        self.assertEqual([r["data"]["finding_index"] for r in self.rows()], [1])
        ledger = json.loads(json.dumps(ledger))
        with patch.object(lane, "read_thread", side_effect=OSError("prior gate was archived")) as read:
            lane.journal_verdict(REPO, 7, NEXT, "PASS", {"threadId": "later-pass"}, ledger)
            read.assert_not_called()
        self.assertTrue(self.journal_file().read_bytes().startswith(before))
        self.assertEqual([(r["head"], r["data"]["text"], r["data"]["builder_model"]) for r in self.rows()],
                         [(FIRST, f["text"], MODEL) for f in STRUCTURED])
        events = [r["event"] for r in fail_ledger.read_rows(self.journal_file())]
        self.assertEqual(events, ["gate_finding", "gate_verdict", "gate_finding", "gate_verdict"])
        self.assertNotIn(f"pending-gate-findings:{REPO}", ledger)
        self.settle.assert_called_once_with("later-pass")
