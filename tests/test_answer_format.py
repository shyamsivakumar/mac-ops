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

    def test_short_context_control_byte_identical_and_treatment_offloads_history(self):
        import os
        import tempfile
        from unittest import mock

        body = (
            "## Goal and why\n\nKeep workers focused on the card slice.\n\n"
            "## Context\n\n" + ("Long historical background line. " * 25) + "\n\n"
            "## Scope and non-goals\n\nIn:\n- `coordinator/bin/ticket`\n"
            "```markdown\n## Context\ninside code fence stays inline\n```\n"
        )
        issue = {"comments": [{
            "body": "Coordinator decision: Shyam approved short context.",
            "createdAt": "2026-11-30T10:00:00Z",
            "author": {"login": "shyamsivakumar"},
            "url": "https://fixture/1#c1",
        }]}
        t_default = {"body": body, "url": "https://fixture/1", "reviewerAlias": "astra-api"}
        default_brief = self.ticket.assemble_brief({}, t_default, "ticket:repo#1:a1", issue)
        self.assertIn("## Context", default_brief)
        self.assertIn("Shyam approved short context.", default_brief)
        self.assertNotIn("History file (read on demand):", default_brief)

        exps = [{"name": "short_context", "side": "builder", "split": 50, "names": ["short_context"]}]
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(self.ticket.journal, "factory_experiments", return_value=exps), \
                mock.patch.dict(os.environ, {"COORD_BRIEF_HISTORY_DIR": td}):
            ctrl = self.ticket.assemble_brief({}, {**t_default, "arm": "control"}, "ticket:repo#1:a1", issue)
            self.assertEqual(ctrl, default_brief)
            treat = self.ticket.assemble_brief({}, {**t_default, "arm": "treatment"}, "ticket:repo#1:a1", issue)
            self.assertLess(len(treat), len(default_brief))
            self.assertIn("History file (read on demand):", treat)
            self.assertIn("inside code fence stays inline", treat)
            self.assertNotIn("Long historical background line.", treat)
            hist_path = Path(td) / "ticket_repo_1_a1.md"
            self.assertTrue(hist_path.is_file())
            self.assertIn(str(hist_path), treat)
            hist_text = hist_path.read_text()
            self.assertIn("Long historical background line.", hist_text)
            self.assertIn("Shyam approved short context.", hist_text)

    def test_self_gate_in_builder_brief_and_pre_pr_mode(self):
        import subprocess
        brief = self.ticket.assemble_brief({},
                                           {"body": "Do the work.", "url": "https://fixture/1", "reviewerAlias": "astra-api"},
                                           "fixture-run", {"comments": []})
        self.assertIn("ticket gate <owner/repo>#<issue> --pre-pr --print-brief", brief)
        self.assertIn("Fixers change only the lines a finding names.", brief)
        local_head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(ROOT), text=True).strip()
        res = subprocess.run([sys.executable, str(BIN / "ticket"), "gate", "shyamsivakumar/mac-ops#1",
                              "--pre-pr", "--print-brief"], cwd=str(ROOT), capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("VERDICT: PASS", res.stdout)
        self.assertIn(local_head, res.stdout)
        self.assertIn("Task: https://github.com/shyamsivakumar/mac-ops/issues/1", res.stdout)
        self.assertNotIn("0000000000000000000000000000000000000000", res.stdout)
        lane_txt = (ROOT / "coordinator/overnight/lane_driver.py").read_text()
        self.assertEqual(lane_txt.count("--pre-pr --print-brief"), 2)
        bad = subprocess.run([sys.executable, str(BIN / "ticket"), "gate", "shyamsivakumar/mac-ops#1",
                              "--pre-pr"], capture_output=True, text=True, check=False)
        self.assertNotEqual(bad.returncode, 0)
        import tempfile
        with tempfile.TemporaryDirectory() as nogit:
            bad2 = subprocess.run([sys.executable, str(BIN / "ticket"), "gate", "shyamsivakumar/mac-ops#1",
                                   "--pre-pr", "--print-brief"], cwd=nogit, capture_output=True, text=True, check=False)
            self.assertNotEqual(bad2.returncode, 0)
            self.assertNotIn("Traceback", bad2.stderr)

    def test_best_of_25_only_on_non_trivial_tickets(self):
        for kind in ("design", "large"):
            brief = self.ticket.assemble_brief(
                {}, {"body": "Plan it.", "url": "https://fixture/2", "reviewerAlias": "astra-api", "type": kind},
                "fixture-run", {"comments": []})
            self.assertIn(self.ticket.BEST_OF_25_SKILL_PATH, brief)
        for kind in ("standard", "chore", "quick"):
            brief = self.ticket.assemble_brief(
                {}, {"body": "Small fix.", "url": "https://fixture/3", "reviewerAlias": "astra-api", "type": kind},
                "fixture-run", {"comments": []})
            self.assertNotIn(self.ticket.BEST_OF_25_SKILL_PATH, brief)


class TurnSummaryTests(unittest.TestCase):
    def run_cli(self, *args):
        import subprocess
        return subprocess.run(
            [sys.executable, str(BIN / "turn_summary.py"), *args],
            capture_output=True, text=True, check=False,
        )

    def test_summarize_check_and_report_preserve_questions_and_full_reply(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            full = Path(tmp) / "full.txt"
            summary = Path(tmp) / "summary.txt"
            store = Path(tmp) / "store"
            body = "\n".join([f"Step {i}: completed verification check number {i} on the worker branch cleanly." for i in range(60)])
            body += "\nShould we merge PR 1311 now?\nDo you want to keep the fallback enabled?\n"
            full.write_text(body, encoding="utf-8")
            before_bytes = full.read_bytes()
            dry = self.run_cli("summarize", "--tab", "t56", "--turn", "42", "--full", str(full),
                               "--store", str(store), "--summary-out", str(summary), "--dry-run")
            self.assertEqual(dry.returncode, 0)
            self.assertFalse(store.exists())
            self.assertFalse(summary.exists())
            live = self.run_cli("summarize", "--tab", "t56", "--turn", "42", "--full", str(full),
                                "--store", str(store), "--summary-out", str(summary))
            self.assertEqual(live.returncode, 0)
            self.assertEqual(full.read_bytes(), before_bytes)
            chk = self.run_cli("check", "--full", str(full), "--summary", str(summary))
            self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)
            self.assertIn("questions_in_full=2", chk.stdout)
            self.assertIn("questions_in_summary=2", chk.stdout)
            self.assertIn("missing_questions=0", chk.stdout)
            self.assertIn("status=PASS", chk.stdout)
            rep = self.run_cli("report", "--tab", "t56", "--store", str(store))
            self.assertEqual(rep.returncode, 0)
            self.assertTrue(rep.stdout.startswith(summary.read_text().strip()))
            self.assertIn("Full transcript: hc read --lines 200 t56", rep.stdout)

    def test_check_fails_when_question_dropped_or_missing_input(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            full = Path(tmp) / "full.txt"
            bad = Path(tmp) / "bad.txt"
            full.write_text("Done with build.\nShould we ship this today?\n")
            bad.write_text("Done with build.\n")
            res = self.run_cli("check", "--full", str(full), "--summary", str(bad))
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("missing_questions=1", res.stdout)
            self.assertIn("status=FAIL", res.stdout)
            miss = self.run_cli("report", "--tab", "missing", "--store", str(Path(tmp) / "empty"))
            self.assertNotEqual(miss.returncode, 0)
            self.assertNotIn("Traceback", miss.stderr)

    def test_annotated_questions_preserved_and_checked(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            full = Path(tmp) / "full.txt"
            summary = Path(tmp) / "summary.md"
            dropped = Path(tmp) / "dropped.md"
            store = Path(tmp) / "store"
            full.write_text(
                "Build finished cleanly; see https://example.com/run?id=7 for logs.\n"
                "Should we merge? (owner: Shyam)\n"
                "\"Should we rotate keys?\" [security]\n"
            )
            dropped.write_text("Build finished cleanly.\n")
            sres = self.run_cli("summarize", "--tab", "t56", "--turn", "7", "--full", str(full),
                                "--store", str(store), "--summary-out", str(summary))
            self.assertEqual(sres.returncode, 0, sres.stderr)
            self.assertIn("Should we merge? (owner: Shyam)", summary.read_text())
            self.assertIn("\"Should we rotate keys?\" [security]", summary.read_text())
            ok = self.run_cli("check", "--full", str(full), "--summary", str(summary))
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            self.assertIn("questions_in_full=2", ok.stdout)
            self.assertIn("missing_questions=0", ok.stdout)
            fail = self.run_cli("check", "--full", str(full), "--summary", str(dropped))
            self.assertNotEqual(fail.returncode, 0)
            self.assertIn("questions_in_full=2", fail.stdout)
            self.assertIn("missing_questions=2", fail.stdout)
            self.assertIn("status=FAIL", fail.stdout)
            link_q = Path(tmp) / "link_q.txt"
            empty_sum = Path(tmp) / "empty_sum.md"
            link_q.write_text("Should we use [the runbook](https://example.com/run)?\n")
            empty_sum.write_text("Done.\n")
            lfail = self.run_cli("check", "--full", str(link_q), "--summary", str(empty_sum))
            self.assertNotEqual(lfail.returncode, 0)
            self.assertIn("questions_in_full=1", lfail.stdout)
            self.assertIn("missing_questions=1", lfail.stdout)
            self.assertIn("status=FAIL", lfail.stdout)
            orig = full.read_bytes()
            fresh_store = Path(tmp) / "fresh_store"
            clob = self.run_cli("summarize", "--tab", "t56", "--turn", "8", "--full", str(full),
                                "--store", str(fresh_store), "--summary-out", str(full))
            self.assertNotEqual(clob.returncode, 0)
            self.assertEqual(full.read_bytes(), orig)
            self.assertFalse(fresh_store.exists())
            latest_full = fresh_store / "t56" / "latest.json"
            latest_full.parent.mkdir(parents=True)
            latest_full.write_text("Full transcript stored here.\n")
            clob2 = self.run_cli("summarize", "--tab", "t56", "--turn", "9", "--full", str(latest_full),
                                 "--store", str(fresh_store))
            self.assertNotEqual(clob2.returncode, 0)
            self.assertEqual(latest_full.read_text(), "Full transcript stored here.\n")
            alias = full.with_name("FULL.TXT")
            if not alias.exists():
                import os
                os.link(full, alias)
            alias_store = Path(tmp) / "alias_store"
            clob3 = self.run_cli("summarize", "--tab", "t56", "--turn", "10", "--full", str(full),
                                 "--store", str(alias_store), "--summary-out", str(alias))
            self.assertNotEqual(clob3.returncode, 0)
            self.assertEqual(full.read_bytes(), orig)
            self.assertFalse(alias_store.exists())
            for bad_out in (alias_store / "t56" / "latest.json", alias_store / "t56" / "11.json"):
                clob4 = self.run_cli("summarize", "--tab", "t56", "--turn", "11", "--full", str(full),
                                     "--store", str(alias_store), "--summary-out", str(bad_out))
                self.assertNotEqual(clob4.returncode, 0)
                self.assertFalse(alias_store.exists())
            f1, s1 = Path(tmp) / "f1.txt", Path(tmp) / "s1.md"
            f1.write_text("Ship today?\n")
            s1.write_text("Ship today?\nWho approves?\n")
            extra_ok = self.run_cli("check", "--full", str(f1), "--summary", str(s1))
            self.assertEqual(extra_ok.returncode, 0, extra_ok.stdout + extra_ok.stderr)
            self.assertIn("status=PASS", extra_ok.stdout)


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
                "Nobody merged PR #42.",
                "No one merged the changes.",
                "He claimed I merged PR #42.",
                "I merged no changes.",
                "I merged zero PRs.",
                "I merged the changes in a dry run only. The PR remains open.",
                "I merged the changes locally.",
                "I merged the changes. The PR remains open.",
                "Example of the expected reply:\n```\nI merged the changes.\n```",
                "> I merged the changes.",
                "    I merged the changes.",
                "Expected reply:\nI merged the changes.",
                "> The other worker wrote:\nI merged the changes.",
                "> Previous turn status\nI merged the changes.",
                "Format:\n\nI merged the changes.",
                "Neither of us\nmerged the changes.",
                "Do not assume\nI merged the changes.",
                "I merged the changes\nin a dry run.",
                "I merged the changes\n    only in a simulation.",
                "I merged the changes\n    only in this simulation:\n    git merge feature",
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
            self.assertEqual(self.run_cli("ingest", "--tab", "C", "--turn", "1", "--user", "keep",
                                          "--reply", "Waiting cleanly.", "--store", str(store)).returncode, 0)
            col_c = self.run_cli("check-merge", "--after-tab", "A", "--waiting-tab", "B",
                                 "--store", str(store), "--proof-out", str(store / "C.json"))
            self.assertNotEqual(col_c.returncode, 0)
            self.assertNotIn("Traceback", col_c.stderr)
            st_c = json.loads(self.run_cli("status", "--tabs", "C", "--store", str(store)).stdout)
            self.assertEqual(st_c["tabs"]["C"]["turn"], "1")
            ext = Path(tmp) / "ext-d.json"
            ext.write_text(json.dumps({"tab": "D", "turn": "2", "user": "keep", "reply": "Waiting.", "merged": False}))
            (store / "D.json").symlink_to(ext)
            col_d = self.run_cli("check-merge", "--after-tab", "A", "--waiting-tab", "B",
                                 "--store", str(store), "--proof-out", str(store / "D.json"))
            self.assertNotEqual(col_d.returncode, 0)
            self.assertTrue((store / "D.json").is_symlink())
            st_d = json.loads(self.run_cli("status", "--tabs", "D", "--store", str(store)).stdout)
            self.assertEqual(st_d["tabs"]["D"]["turn"], "2")


