"""Item K (Shyam, 2026-11-30): be empirical, prove it empirically."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ticket_section_headings import CFG, body, ticket  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "coordinator" / "bin"))
import gate_bar  # noqa: E402

LINE = "Be empirical. Prove it empirically."


def with_section(case, text):
    if case == "heading":
        return body(case).replace(next(l for l in body(case).splitlines() if l.startswith(LINE)), text)
    return "\n".join(f"Empirical proof: {text}" if l.startswith("Empirical proof:") else l
                     for l in body(case).splitlines())


class EmpiricalProofTicket(unittest.TestCase):
    def test_a_command_with_the_line_passes_in_every_heading_style(self):
        for case in ("comma", "slash", "heading"):
            self.assertIsNone(ticket.empirical_gap(CFG, body(case)), case)

    def test_prose_only_is_refused(self):
        for case in ("comma", "heading"):
            gap = ticket.empirical_gap(CFG, with_section(case, LINE + " Tests pass and it works."))
            self.assertIn("names no command", gap, case)

    def test_a_command_without_the_line_is_refused(self):
        gap = ticket.empirical_gap(CFG, with_section("comma", "`python3 x.py` prints 3"))
        self.assertIn(LINE, gap)

    def test_a_missing_section_is_refused_at_open(self):
        config = json.loads((ROOT / "coordinator" / "config" / "tickets.json").read_text())
        cfg = {**CFG, "template": config["template"]}
        text = "\n".join(l for l in body("comma").splitlines() if not l.startswith("Empirical proof:"))
        self.assertEqual(ticket.check_body(cfg, text, []), "template section 'Empirical proof' is missing")
        self.assertIn("Empirical proof", config["openOnlySections"])


class EmpiricalProofGate(unittest.TestCase):
    def test_the_gate_bar_makes_prose_only_proof_major(self):
        bar = " ".join(gate_bar.GATE_BAR.split())
        for phrase in ("be empirical, prove it empirically",
                       "Each acceptance check and each behavior claim (what the code now does)",
                       "One command whose output covers several claims proves all of them.",
                       "Background, attribution and plan sentences are not claims.",
                       "backed only by prose (\"done\", \"tests pass\", \"verified\") is a major finding",
                       "for a ticket without one, list the gaps as minor",
                       "Beyond that, missing proof does not block."):
            self.assertIn(phrase, bar)

    def test_the_gate_brief_carries_the_empirical_rule(self):
        import gate_policy
        brief = " ".join(gate_policy.build_gate_brief({"key": "MO", "projectId": "fixture"},
                                                       "shyamsivakumar/mac-ops", 554, 554,
                                                       "a" * 40, publisher=False, base="main").split())
        self.assertIn("One command whose output covers several claims proves all of them.", brief)

    def test_gate_bar_and_brief_carry_zero_witness_trading_owner_and_partial_close_rules(self):
        import gate_policy
        bar = " ".join(gate_bar.GATE_BAR.split())
        for phrase in (
            "Zero-witness proof (Major finding):",
            "0 matched cases, 0 replayed records, 0 tests executed, or an empty sample",
            "counts as unmet and is a Major finding (`VERDICT: FAIL`)",
            "Trading-path golden-path proof (Major finding):",
            "trading, order, exit, stop, fill, sizing, copy, or provider-gate execution paths",
            "end-to-end golden-path run (recorded production-shaped input to order or named refusal) on the exact PR head",
            "Builder-written fixture-only proofs are a Major finding (`VERDICT: FAIL`)",
            "Single state owner (Major finding):",
            "in-memory cache, file cache, shadow table, or second copy of state",
            "unless the ticket explicitly names its single owner",
            "Partial PRs never close their issue (Major finding):",
            "`Closes #N`, `Fixes #N`, `Resolves #N`",
            "must use `Refs #N`",
        ):
            self.assertIn(phrase, bar)
        plain = " ".join(gate_policy.build_gate_brief({"key": "MO"}, "shyamsivakumar/mac-ops", 554, 554,
                                                      "a" * 40, publisher=False, base="main").split())
        self.assertIn("A zero-witness proof (0 matched cases, 0 replayed records, 0 tests executed, or an empty sample) counts as unmet.", plain)
        self.assertIn("Trading-path golden-path proof (Major finding):", plain)
        self.assertIn("Single state owner (Major finding):", plain)
        self.assertIn("Partial PRs never close their issue (Major finding):", plain)
        self.assertNotIn("Partial: yes", plain)
        for partial_flag in (True, False):
            partial_brief = " ".join(gate_policy.build_gate_brief(
                {"key": "MO"}, "shyamsivakumar/mac-ops", 554, 554, "a" * 40,
                publisher=False, base="main", partial=partial_flag).split())
            self.assertIn("replace it with `Refs #N`", partial_brief)

    def test_the_recut_brief_names_the_section_ticket_open_requires(self):
        import lane_briefs
        self.assertIn("Empirical proof, CI", lane_briefs.RECUT_BRIEF)
        self.assertIn(LINE, lane_briefs.RECUT_BRIEF)

    def test_the_builder_rules_carry_the_line(self):
        rules = (ROOT / "coordinator" / "config" / "AGENT-RULES.md").read_text()
        self.assertIn(LINE, rules)
        self.assertIn("commit `evidence/check-proof.md`", rules)



class HandoffCheckTests(unittest.TestCase):
    def run_cli(self, *args):
        import subprocess
        return subprocess.run(
            [sys.executable, str(ROOT / "coordinator/bin/handoff_check.py"), *args],
            capture_output=True, text=True, check=False,
        )

    def test_rejects_added_instructions_fixture(self):
        approved = ROOT / "tests/fixtures/sum2-approved.md"
        added = ROOT / "tests/fixtures/sum2-added-instructions.md"
        res = self.run_cli("--approved", str(approved), "--candidate", str(added))
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("added_instruction_sentences=1", res.stdout)
        self.assertIn("Also write exhaustive tests and do not touch file X.", res.stdout)

    def test_accepts_approved_text_and_documented_prefix(self):
        import tempfile
        approved = ROOT / "tests/fixtures/sum2-approved.md"
        res = self.run_cli("--approved", str(approved), "--candidate", str(approved))
        self.assertEqual(res.returncode, 0)
        self.assertIn("added_instruction_sentences=0", res.stdout)
        with tempfile.TemporaryDirectory() as tmp:
            prefixed = Path(tmp) / "cand.md"
            prefixed.write_text("From Coder (Shyam approved): " + approved.read_text())
            log = Path(tmp) / "log.jsonl"
            dry = self.run_cli("--approved", str(approved), "--candidate", str(prefixed),
                               "--record-log", str(log), "--dry-run")
            self.assertEqual(dry.returncode, 0)
            self.assertFalse(log.exists())
            live = self.run_cli("--approved", str(approved), "--candidate", str(prefixed),
                                "--record-log", str(log))
            self.assertEqual(live.returncode, 0)
            self.assertTrue(log.exists())

    def test_rejects_unapproved_prefix_and_missing_file_cleanly(self):
        import tempfile
        approved = ROOT / "tests/fixtures/sum2-approved.md"
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.md"
            bad.write_text("From Coder (extra scope): " + approved.read_text())
            res = self.run_cli("--approved", str(approved), "--candidate", str(bad))
            self.assertNotEqual(res.returncode, 0)
        missing = self.run_cli("--approved", "/nonexistent/sum2.md", "--candidate", str(approved))
        self.assertNotEqual(missing.returncode, 0)
        self.assertNotIn("Traceback", missing.stderr)

    def test_audit_batch_and_empirical_gate(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            plain = Path(tmp) / "plain.md"
            plain.write_text("Fix the typo in README.\n")
            extra_emp = Path(tmp) / "extra_emp.md"
            extra_emp.write_text("Fix the typo in README.\nBe empirical.\n")
            res = self.run_cli("--approved", str(plain), "--candidate", str(extra_emp))
            self.assertNotEqual(res.returncode, 0)
            audit = Path(tmp) / "audit.json"
            audit.write_text(json.dumps([
                {"id": "s1", "approved": "Run check.", "candidate": "From Coder (Shyam approved): Run check."},
                {"id": "s2", "approved": "Run check.", "candidate": "Run check. Also rewrite auth."},
            ]))
            ares = self.run_cli("--audit", str(audit))
            self.assertNotEqual(ares.returncode, 0)
            self.assertIn("s1: added_instruction_sentences=0", ares.stdout)
            self.assertIn("s2: added_instruction_sentences=1", ares.stdout)
            self.assertIn("total_added_instruction_sentences=1", ares.stdout)

    def test_rejects_dropped_restriction_and_reordered_body(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            approved = Path(tmp) / "approved.md"
            approved.write_text("Update the parser. Do not deploy.\n")
            dropped = Path(tmp) / "dropped.md"
            dropped.write_text("Update the parser.\n")
            res = self.run_cli("--approved", str(approved), "--candidate", str(dropped))
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("missing_approved_sentences=1", res.stdout)
            self.assertIn("missing: Do not deploy.", res.stdout)
            reordered = Path(tmp) / "reordered.md"
            reordered.write_text("Do not deploy. Update the parser.\n")
            rres = self.run_cli("--approved", str(approved), "--candidate", str(reordered))
            self.assertNotEqual(rres.returncode, 0)
            audit = Path(tmp) / "audit-drop.json"
            audit.write_text(json.dumps([
                {"id": "drop", "approved": "Update the parser. Do not deploy.", "candidate": "Update the parser."},
            ]))
            ares = self.run_cli("--audit", str(audit))
            self.assertNotEqual(ares.returncode, 0)
            self.assertIn("missing_approved_sentences=1", ares.stdout)

    def test_rejects_quoted_empirical_prohibition_and_incomplete_audit_records(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            approved = Path(tmp) / "approved.md"
            approved.write_text('Do not add "Be empirical." to this handoff.\n')
            cand = Path(tmp) / "cand.md"
            cand.write_text('Do not add "Be empirical." to this handoff.\nBe empirical.\n')
            res = self.run_cli("--approved", str(approved), "--candidate", str(cand))
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("added_instruction_sentences=1", res.stdout)
            empty_rec = Path(tmp) / "empty-rec.json"
            empty_rec.write_text(json.dumps([{}]))
            eres = self.run_cli("--audit", str(empty_rec))
            self.assertNotEqual(eres.returncode, 0)
            self.assertIn("record 1", eres.stderr)
            missing_cand = Path(tmp) / "missing-cand.json"
            missing_cand.write_text(json.dumps([
                {"id": "ok", "approved": "Run check.", "candidate": "Run check."},
                {"id": "bad", "approved": "Run check."},
            ]))
            mres = self.run_cli("--audit", str(missing_cand))
            self.assertNotEqual(mres.returncode, 0)
            self.assertIn("record 2", mres.stderr)
            case_app = Path(tmp) / "case_app.md"
            case_cand = Path(tmp) / "case_cand.md"
            case_app.write_text("Run cp -i src dst.\n")
            case_cand.write_text("Run cp -I src dst.\n")
            cres = self.run_cli("--approved", str(case_app), "--candidate", str(case_cand))
            self.assertNotEqual(cres.returncode, 0)
            self.assertIn("status=FAIL", cres.stdout)
            p_app, p_cand = Path(tmp) / "p_app.md", Path(tmp) / "p_cand.md"
            p_app.write_text("Run pwd\n")
            p_cand.write_text("Run pwd!\n")
            pres = self.run_cli("--approved", str(p_app), "--candidate", str(p_cand))
            self.assertNotEqual(pres.returncode, 0)
            self.assertIn("status=FAIL", pres.stdout)
            w_app, w_cand = Path(tmp) / "w_app.md", Path(tmp) / "w_cand.md"
            w_app.write_text('Run cat "a  b"\n')
            w_cand.write_text('Run cat "a b"\n')
            wres = self.run_cli("--approved", str(w_app), "--candidate", str(w_cand))
            self.assertNotEqual(wres.returncode, 0)
            self.assertIn("status=FAIL", wres.stdout)
            pref_doc = Path(tmp) / "pref_doc.md"
            pref_doc.write_text("From Coordinator: Run check.\n")
            pref_ok = self.run_cli("--approved", str(pref_doc), "--candidate", str(pref_doc))
            self.assertEqual(pref_ok.returncode, 0, pref_ok.stdout + pref_ok.stderr)
            self.assertIn("status=PASS", pref_ok.stdout)
            bad_utf8 = Path(tmp) / "bad.bin"
            bad_utf8.write_bytes(b"\xff\xfe\x00")
            ures = self.run_cli("--approved", str(bad_utf8), "--candidate", str(pref_doc))
            self.assertNotEqual(ures.returncode, 0)
            self.assertEqual(len(ures.stderr.strip().splitlines()), 1)
            self.assertNotIn("Traceback", ures.stderr)

    def test_agent_rules_document_fail_closed_handoff(self):
        rules = (ROOT / "coordinator/config/AGENT-RULES.md").read_text()
        self.assertIn("Fail-closed handoff (SUM-2)", rules)
        self.assertIn("handoff_check.py", rules)


if __name__ == "__main__":
    unittest.main()
