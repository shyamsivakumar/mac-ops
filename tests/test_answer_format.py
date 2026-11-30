"""The answer format for a question to Shyam, in every agent prompt.

The board's Needs-you cards read this format as buttons, so the builder
brief, the gate brief and the reviewer prompt have to carry the same
wording. The text lives once in `coordinator/bin/answer_format.py`; the
reviewer prompt is Markdown and cannot import it, so that copy is
asserted here instead.
"""
import sys
import unittest
from pathlib import Path

from tests.test_gatekeep_backstop_reviewer import load_coordq
from tests.test_check_proof import load

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "coordinator" / "bin"
REVIEWER_PROMPT = ROOT / "coordinator" / "config" / "agents" / "code-reviewer.md"
# `ticket` and `gate_policy` import their neighbours by bare name, the way
# they run from the installed bin directory.
if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))
RECOMMENDED = "(Recommended: <option text word for word>)"
OPTION_ONE = "`1. <option>`"


def flat(text):
    return " ".join(text.split())


class AnswerFormatTests(unittest.TestCase):
    def setUp(self):
        self.answer_format = load(BIN / "answer_format.py", "answer_format").ANSWER_FORMAT
        self.ticket = load(BIN / "ticket", "ticket")

    def test_the_rule_carries_the_approved_shape(self):
        self.assertIn(OPTION_ONE, self.answer_format)
        self.assertIn(RECOMMENDED, self.answer_format)
        self.assertIn("2 to 4 options", self.answer_format)

    def test_the_builder_brief_carries_the_rule(self):
        brief = self.ticket.assemble_brief({},
                                           {"body": "Do the work.", "url": "https://fixture/1", "reviewerAlias": "astra-api"},
                                           "fixture-run", {"comments": []})
        self.assertIn(self.answer_format, brief)

    def test_the_gate_brief_carries_the_rule(self):
        message = load_coordq().gate_args({"key": "MO", "projectId": "P"},
                                          "shyamsivakumar/mac-ops", 539, 540,
                                          "a" * 40, publisher=False, model={})["message"]
        self.assertIn(self.answer_format, message)

    def test_the_reviewer_prompt_carries_the_same_sentence(self):
        self.assertIn(flat(self.answer_format), flat(REVIEWER_PROMPT.read_text()))


class StandbyWatcherTests(unittest.TestCase):
    def run_cli(self, *args):
        import subprocess
        return subprocess.run(
            [sys.executable, str(BIN / "standby_watcher.py"), *args],
            capture_output=True, text=True, check=False,
        )

    def test_status_reads_zero_hc_and_merge_proposal_is_strict(self):
        import json
        import tempfile
        fdir = ROOT / "tests/fixtures/sum3"
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "store"
            proof = Path(tmp) / "proof.json"
            self.assertEqual(self.run_cli("ingest", "--tab", "A", "--turn", "1", "--user", "land it",
                                          "--reply-file", str(fdir / "a-merged.txt"), "--store", str(store)).returncode, 0)
            self.assertEqual(self.run_cli("ingest", "--tab", "B", "--turn", "1", "--user", "wait",
                                          "--reply-file", str(fdir / "b-waiting.txt"), "--store", str(store)).returncode, 0)
            st = self.run_cli("status", "--tabs", "A,B", "--store", str(store))
            self.assertEqual(st.returncode, 0)
            sdata = json.loads(st.stdout)
            self.assertEqual(sdata["hc_reads"], 0)
            self.assertTrue(sdata["tabs"]["A"]["merged"])
            dry = self.run_cli("check-merge", "--after-tab", "A", "--waiting-tab", "B",
                               "--store", str(store), "--proof-out", str(proof), "--dry-run")
            self.assertEqual(dry.returncode, 0)
            self.assertFalse(proof.exists())
            live = self.run_cli("check-merge", "--after-tab", "A", "--waiting-tab", "B",
                                "--store", str(store), "--proof-out", str(proof))
            self.assertEqual(live.returncode, 0)
            pdata = json.loads(proof.read_text())
            self.assertEqual(pdata["proposed_send_to"], "B")
            self.assertEqual(pdata["trigger"], "A_merge_sentence")
            self.assertEqual(pdata["merge_polls"], 0)
            self.assertEqual(pdata["live_sends"], 0)
            self.assertIn("start waiting tab B", pdata["proposed_text"])

    def test_opened_pr_and_negated_merge_propose_nothing(self):
        import json
        import tempfile
        fdir = ROOT / "tests/fixtures/sum3"
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "store"
            self.assertEqual(self.run_cli("ingest", "--tab", "A", "--turn", "1", "--user", "go",
                                          "--reply-file", str(fdir / "a-opened-pr.txt"), "--store", str(store)).returncode, 0)
            res = self.run_cli("check-merge", "--after-tab", "A", "--waiting-tab", "B", "--store", str(store))
            self.assertEqual(res.returncode, 0)
            pdata = json.loads(res.stdout)
            self.assertIsNone(pdata["proposed_send_to"])
            self.assertEqual(pdata["merge_polls"], 0)
            self.assertEqual(pdata["live_sends"], 0)
            for idx, reply in enumerate((
                "I have not yet merged the changes.",
                "If I merged PR #42, tell B.",
                "Have the changes been merged?",
            ), 2):
                self.assertEqual(self.run_cli("ingest", "--tab", "A", "--turn", str(idx), "--user", "go",
                                              "--reply", reply, "--store", str(store)).returncode, 0)
                neg = json.loads(self.run_cli("check-merge", "--after-tab", "A", "--waiting-tab", "B", "--store", str(store)).stdout)
                self.assertIsNone(neg["proposed_send_to"], reply)
            miss = self.run_cli("check-merge", "--after-tab", "NOPE", "--waiting-tab", "B", "--store", str(store))
            self.assertNotEqual(miss.returncode, 0)
            self.assertNotIn("Traceback", miss.stderr)
            bad_tab = self.run_cli("status", "--tabs", "../evil", "--store", str(store))
            self.assertNotEqual(bad_tab.returncode, 0)
            self.assertNotIn("Traceback", bad_tab.stderr)
            bad_utf8 = Path(tmp) / "bad.bin"
            bad_utf8.write_bytes(b"\xff\xfe\x00")
            ures = self.run_cli("ingest", "--tab", "A", "--turn", "9", "--user", "go",
                                "--reply-file", str(bad_utf8), "--store", str(store))
            self.assertNotEqual(ures.returncode, 0)
            self.assertEqual(len(ures.stderr.strip().splitlines()), 1)
            self.assertNotIn("Traceback", ures.stderr)
