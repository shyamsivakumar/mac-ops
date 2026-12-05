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


class TradingPathReadinessTest(unittest.TestCase):
    def _trading_body(self, scope_in, acceptance, empirical=None, proof_cmd="`pytest tests/test_e2e.py`"):
        emp = empirical or (
            f"{LINE} `python3 scripts/replay_recorded_posts.py data/recorded-posts.jsonl` "
            "prints 10 orders and 2 named refusals."
        )
        return (
            "## Goal and why\nTighten trading path.\n\n"
            "## Context\nReal posts must map cleanly.\n\n"
            f"## Scope and non-goals\nIn:\n{scope_in}\nOut:\n- live keys.\n\n"
            "## Design fit\nFits executor.\n\n"
            "## Blocked by\nNone.\n\n"
            f"## Acceptance and proof\n{acceptance}\nProof command: {proof_cmd}\n\n"
            f"## Empirical proof\n{emp}\n\n"
            "## CI\n`pytest`\n\n"
            "## Must not cause\nUnintended orders.\n\n"
            "## Data/secrets and stop conditions\nRecorded posts only.\n\n"
            "## Failure behavior\nFail safe with named refusal.\n\n"
            "## Rollback\nRevert PR.\n\n"
            "## Gate\nStandard.\n\n"
            "## Finish\nRefs #1.\n"
        )

    def test_trading_path_detection_repos_and_scope_paths(self):
        self.assertTrue(ticket.touches_trading_path(
            self._trading_body("- `src/ingest.py`: parse alert", "- ok"),
            repo="shyamsivakumar/alpha-agent",
        ))
        self.assertTrue(ticket.touches_trading_path(
            self._trading_body("- `src/replay.py`: replay fills", "- ok"),
            repo="shyamsivakumar/strategy-replay-workbench",
        ))
        for path in ("bot1/executor.js", "src/orders/router.py", "src/execution/fill.py",
                     "src/exit/stop_loss.py", "src/sizing/risk.py", "src/copy/trader.py",
                     "live/runner.py", "shadow/copy_check.py"):
            with self.subTest(path=path):
                self.assertTrue(ticket.touches_trading_path(
                    self._trading_body(f"- `{path}`: update", "- ok"), repo=None,
                ))
        self.assertTrue(ticket.touches_trading_path(
            self._trading_body("- `docs/runbooks/bot1.md` and bot1/executor.js", "- ok"),
            repo="shyamsivakumar/alpha-agent",
        ))
        self.assertFalse(ticket.touches_trading_path(
            self._trading_body("- `docs/runbooks/bot1.md`: notes", "- ok"),
            repo="shyamsivakumar/alpha-agent",
        ))
        self.assertFalse(ticket.touches_trading_path(
            self._trading_body("- `web/src/Dashboard.tsx`: chart", "- ok"),
            repo="shyamsivakumar/alpha-agent",
        ))
        self.assertFalse(ticket.touches_trading_path(
            self._trading_body("- `coordinator/overnight/live_smoke.py`: timeout", "- ok"),
            repo="shyamsivakumar/mac-ops",
        ))
        self.assertFalse(ticket.touches_trading_path(
            self._trading_body("- `Sources/ReaderView.swift`: view", "- ok"),
            repo="shyamsivakumar/scripture-scroll",
        ))

    def test_accepts_recorded_production_shaped_e2e_item_and_waiver(self):
        full_cfg = json.loads((ROOT / "coordinator" / "config" / "tickets.json").read_text())
        good = ticket.fill_standing_instruction(full_cfg, self._trading_body(
            "- `bot1/executor.js`: update stop check",
            "- Unit test with `tests/fixtures/zero_qty.json`.\n"
            "- Run recorded production-shaped posts from `tests/fixtures/prod_capture.jsonl`\n"
            "  end to end through Bot 1 to an order or named refusal.",
        ))
        self.assertIsNone(ticket.check_body(full_cfg, good, [], repo="shyamsivakumar/alpha-agent"))
        self.assertIsNone(ticket.check_body(full_cfg, good, [], repo=None))

        waived = ticket.fill_standing_instruction(full_cfg, self._trading_body(
            "- `src/orders/schema.py`: rename docstring key",
            "- Schema unit test passes.\n"
            "- Waiver: recorded production-shaped posts — pure schema field rename, no order path change.",
        ))
        self.assertIsNone(ticket.check_body(full_cfg, waived, [], repo="shyamsivakumar/alpha-agent"))

        item = "Run recorded production-shaped posts end to end to an order or named refusal."
        emp_cmd = "`python3 scripts/replay.py data/recorded.jsonl` emits an order or named refusal."
        mixed = self._trading_body(
            "- `bot1/executor.js`",
            "- " + item,
            emp_cmd + " Run builder-written fixtures for boundary cases too.",
        )
        self.assertIsNone(ticket.trading_readiness_gap({}, mixed, repo="alpha-agent"))

        scoped = self._trading_body(
            "- `bot1/executor.js`",
            "- " + item,
            emp_cmd + " Use fixtures only for malformed inputs.",
        )
        self.assertIsNone(ticket.trading_readiness_gap({}, scoped, repo="alpha-agent"))

    def test_refuses_fixture_only_and_incomplete_trading_tickets(self):
        full_cfg = json.loads((ROOT / "coordinator" / "config" / "tickets.json").read_text())
        cases = [
            (
                "fixture_only",
                "- Run builder-written fixtures in `tests/fixtures/orders.json` and assert order output.",
                None,
                "fixture-only",
            ),
            (
                "builder_written_disguised_e2e",
                "- Run builder-written production-shaped fixture posts end to end to an order or named refusal.",
                None,
                "fixture-only",
            ),
            (
                "no_recorded_posts_negated",
                "- Run synthetic fixtures (no recorded production posts) end to end to an order or named refusal.",
                None,
                "fixture-only",
            ),
            (
                "missing_e2e_and_named_refusal",
                "- Parse recorded production-shaped posts and verify JSON fields.",
                None,
                "end to end",
            ),
            (
                "unrelated_waiver_does_not_bypass",
                "- Run builder-written fixtures.\n- Waiver: live broker fill — paper account only.",
                None,
                "fixture-only",
            ),
            (
                "unrelated_posts_waiver_does_not_bypass",
                "- Run builder-written fixtures only.\n- Waiver: duplicate posts — deduplication is unchanged.",
                None,
                "fixture-only",
            ),
            (
                "unrelated_dashboard_e2e_waiver_does_not_bypass",
                "- Run builder-written fixtures only.\n- Waiver: dashboard e2e — browser unavailable.",
                None,
                "fixture-only",
            ),
            (
                "waiver_without_reason_refused",
                "- Run builder-written fixtures.\n- Waiver: recorded production-shaped posts",
                None,
                "fixture-only",
            ),
            (
                "waiver_hyphen_in_phrase_not_reason",
                "- Run builder-written fixtures.\n- Waiver: recorded production-shaped posts — ---",
                None,
                "fixture-only",
            ),
            (
                "negated_skip_recorded_replay_refused",
                "- Skip recorded production posts end to end to an order or named refusal.",
                None,
                "recorded production-shaped posts",
            ),
            (
                "split_sentence_recorded_and_fixture_e2e_refused",
                "- Recorded production posts are archived. Run builder-written fixtures end to end to an order or named refusal.",
                None,
                "fixture-only",
            ),
            (
                "fixture_only_empirical_proof",
                "- Run recorded production-shaped posts end to end to an order or named refusal.",
                f"{LINE} `pytest tests/test_order_fixture.py` using builder-written fixtures only.",
                "fixture-only",
            ),
        ]
        for name, acceptance, empirical, expected in cases:
            with self.subTest(case=name):
                b = ticket.fill_standing_instruction(
                    full_cfg,
                    self._trading_body("- `bot1/executor.js`: change exit", acceptance, empirical=empirical),
                )
                refusal = ticket.check_body(full_cfg, b, [], repo="shyamsivakumar/alpha-agent")
                self.assertIsNotNone(refusal)
                self.assertIn(expected, refusal)

    def test_cmd_open_refuses_fixture_only_trading_ticket(self):
        import argparse
        import contextlib
        import io
        from unittest.mock import patch

        full_cfg = json.loads((ROOT / "coordinator" / "config" / "tickets.json").read_text())
        full_cfg["repos"]["shyamsivakumar/alpha-agent"] = {"key": "AT"}
        bad = self._trading_body(
            "- `bot1/executor.js`: update stop",
            "- Run unit tests with builder-written fixtures only.",
        )
        args = argparse.Namespace(
            repo="shyamsivakumar/alpha-agent", title="Update stop check", body=bad,
            body_file=None, label="", require_key=False, dry_run=True, repo_dir=None,
        )
        err = io.StringIO()
        with patch.object(ticket, "load_config", return_value=full_cfg), contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as cm:
                ticket.cmd_open(args)
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("recorded production-shaped posts", err.getvalue())

    def test_prereview_edge_cases(self):
        full_cfg = json.loads((ROOT / "coordinator" / "config" / "tickets.json").read_text())
        for bad_acc, bad_emp, expected in (
            (
                "- Run recorded production posts end to end without checking the order or named refusal.",
                None,
                "end to end",
            ),
            (
                "- Run unit tests.\n- Waiver: recorded screenshots — x",
                None,
                "end to end",
            ),
            (
                "- Run recorded production-shaped posts end to end to an order or named refusal.",
                f"{LINE} `pytest tests/test_order_fixture.py`",
                "recorded replay command",
            ),
            (
                "- Verify recorded production posts are archived. Run fixtures only end to end to an order or named refusal.",
                None,
                "fixture-only",
            ),
            (
                "- If recorded production posts become available, run them end to end to an order or named refusal.",
                None,
                "end to end",
            ),
            (
                "- Run recorded production-shaped posts end to end to an order or named refusal.",
                f"{LINE} Run recorded samples. Count order files. `echo ok`",
                "recorded replay command",
            ),
            (
                "- Run unit tests.\n- Waiver: dashboard golden path — browser is unavailable in CI.",
                None,
                "end to end",
            ),
            (
                "- Run unit tests.\n- Waiver: recorded posts — reason to follow after staging check.",
                None,
                "end to end",
            ),
            (
                "- Replay recorded production posts end to end and assert an order.",
                f"{LINE} Replay recorded posts end to end and assert an order (`note`).",
                "recorded replay command",
            ),
        ):
            with self.subTest(bad_acc=bad_acc, bad_emp=bad_emp):
                b = ticket.fill_standing_instruction(
                    full_cfg,
                    self._trading_body("- `bot1/executor.js`: update", bad_acc, empirical=bad_emp),
                )
                refusal = ticket.check_body(full_cfg, b, [], repo="shyamsivakumar/alpha-agent")
                self.assertIsNotNone(refusal)
                self.assertIn(expected, refusal)
        for good_acc in (
            "- Run recorded production posts end to end. Assert an order or named refusal.",
            "- Run recorded production-shaped posts end to end to an order or named refusal, using synthetic fixtures for a separate control.",
            "- Run recorded production posts end to end to an order or named refusal without live order submission.",
            "- Replay recorded production posts end to end and assert an order.",
            "- Replay recorded production posts end to end and assert a named refusal.",
            "- Replay recorded production posts end to end to an order or named refusal. Optionally archive logs.",
        ):
            with self.subTest(good_acc=good_acc):
                b = ticket.fill_standing_instruction(
                    full_cfg,
                    self._trading_body("- `bot1/executor.js`: update", good_acc),
                )
                self.assertIsNone(ticket.check_body(full_cfg, b, [], repo="shyamsivakumar/alpha-agent"))
        self.assertFalse(ticket._has_empirical_replay_proof("Replay recorded posts end to end and assert an order."))
        self.assertFalse(ticket._has_recorded_e2e_clause("Replay recorded production-shaped order messages end to end and count parsed messages."))
        self.assertFalse(ticket._has_empirical_replay_proof("Run python3 --version before the recorded order replay."))
        self.assertFalse(ticket._has_empirical_replay_proof("Run `pytest --version` before discussing recorded order failures."))
        self.assertFalse(ticket._has_empirical_replay_proof("Run `python3 scripts/replay.py` on recorded posts and assert a refusal."))
        self.assertFalse(ticket._valid_trading_waiver("Waiver: recorded posts — --- abc def ghi"))
        self.assertTrue(ticket._has_recorded_e2e_clause("Replay recorded production posts end to end and assert a named refusal without checking live fills."))
        self.assertFalse(ticket._has_empirical_replay_proof("Run python3 scripts/lint.py before comparing recorded posts to an order."))
        self.assertFalse(ticket._has_recorded_e2e_clause("Replay recorded production posts end to end and assert zero orders."))
        self.assertFalse(ticket._valid_trading_waiver("Waiver: recorded posts — No reason has been supplied."))
        self.assertFalse(ticket._has_empirical_replay_proof("Run ./replay on recorded posts and assert order output when the file can be read."))
        self.assertTrue(ticket._has_recorded_e2e_clause("Replay recorded production posts end to end and assert an order. Skip replay of synthetic controls."))
        self.assertTrue(ticket.touches_trading_path(self._trading_body("- `web/src/OrderEntry.tsx`: order entry", "- ok"), repo="shyamsivakumar/alpha-agent"))
        self.assertFalse(ticket.touches_trading_path(self._trading_body("- `web/src/Dashboard.tsx` — handle input/output errors", "- ok"), repo="shyamsivakumar/alpha-agent"))
        prose_trading = self._trading_body("- update the executor stop logic", "- ok", proof_cmd="none (prose)")
        self.assertTrue(ticket.touches_trading_path(prose_trading, repo="shyamsivakumar/alpha-agent"))
        ambiguous = self._trading_body("- `src/ingest.py`: parse alert", "- Unit tests.")
        self.assertIsNone(ticket.touches_trading_path(ambiguous, repo=None))
        self.assertIn("repository identity is required", ticket.trading_readiness_gap(full_cfg, ambiguous, repo=None))


if __name__ == "__main__":
    unittest.main()
