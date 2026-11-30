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
        self.assertIn("be empirical, prove it empirically", bar)
        self.assertIn("with no command and output is a major finding", bar)
        self.assertIn("Beyond that, missing proof does not block.", bar)

    def test_the_builder_rules_carry_the_line(self):
        self.assertIn(LINE, (ROOT / "coordinator" / "config" / "AGENT-RULES.md").read_text())


if __name__ == "__main__":
    unittest.main()
