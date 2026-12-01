"""The gate bar carries the convergence rule, and the prompts carry the rule.

The convergence rule (Shyam, 2026-11-18) is one text: the merge bar that
both gate brief builders read carries it, so the brief a reviewer gets
carries it too. The question rule for Shyam is one sentence as well, and
the builder rules, the reviewer prompt and the gate bar all carry it.
"""

import sys
import unittest
from pathlib import Path

from coordinator.bin import gate_bar

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "coordinator" / "bin"
# `gate_policy` imports its neighbours by bare name, the way it runs from
# the installed bin directory.
if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))

CONVERGENCE = (
    "Round 1 must list every critical and major found, not just the first.",
    "Round 2 and later: raise only findings in lines changed since the previous reviewed head, "
    "plus any earlier critical or major still open. Anything else you notice is a minor under "
    "'Left for later'.",
    "Every round lists all blocking findings it can find on the allowed lines, most severe first, "
    "and never stops at the first. End the findings with a `Failure paths checked:` line naming "
    "the failure paths you walked.",
    "Earlier findings: confirm each is fixed; an unfixed earlier major still blocks.",
    "After 3 review rounds without PASS, the PR is re-cut into smaller PRs or brought to Shyam; "
    "no 4th review as is.",
)
SEVERITY = (
    "A finding is critical or major only when it is likely to happen in this fleet's real use, "
    "or would cause harm that is hard to undo: data loss, a merge or push that should not happen, "
    "a lane or queue that stays stuck, a secret leak, a wrong trade or exit. State in one sentence "
    "how it happens in practice: who or what triggers it, and how often.",
    "A case that needs an unlikely sequence of events, an attacker inside our own agents, or input "
    "our own tools never produce is minor. Minors never fail a PR.",
    "If every remaining finding is minor, the verdict is PASS.",
)
SHYAM = ("When a question is for Shyam, start it with 'Shyam,' so the board routes it to "
         "Needs you; otherwise the question goes to the coordinator.")


def flat(text):
    return " ".join(text.split())


class GateBarTests(unittest.TestCase):
    def test_the_bar_carries_every_line_of_the_convergence_rule(self):
        for line in CONVERGENCE:
            self.assertIn(line, gate_bar.GATE_BAR)

    def test_the_gate_brief_carries_the_convergence_rule(self):
        import gate_policy
        brief = gate_policy.build_gate_brief({"key": "MO", "projectId": "fixture"},
                                              "shyamsivakumar/mac-ops", 554, 554,
                                              "a" * 40, publisher=False, base="main")
        for line in CONVERGENCE:
            self.assertIn(line, brief)

    def test_the_bar_carries_the_severity_bar(self):
        for line in SEVERITY:
            self.assertIn(line, gate_bar.GATE_BAR)

    def test_the_reviewer_prompt_carries_the_severity_bar(self):
        prompt = flat((ROOT / "coordinator" / "config" / "agents" / "code-reviewer.md").read_text())
        for phrase in ("likely to happen in this fleet's real use",
                       "State in one sentence how it happens in practice",
                       "an attacker inside our own agents",
                       "they never fail a PR",
                       "since the previous reviewed head",
                       "a report with only minors passes"):
            self.assertIn(phrase, prompt)

    def test_the_bar_accepts_a_named_waiver_and_still_demands_an_unnamed_case(self):
        bar = flat(gate_bar.GATE_BAR)
        for phrase in ("A case that names a fixture (a path in the repo) is proved with that fixture.",
                       "A case with a `Waiver: <case> \u2014 <reason>` line in the ticket counts as met",
                       "you may still reject one whose reason does not hold",
                       "A case that names neither a fixture nor a waiver is still required"):
            self.assertIn(phrase, bar)

    def test_the_bar_carries_the_question_rule_for_shyam(self):
        self.assertIn(SHYAM, gate_bar.GATE_BAR)

    def test_the_builder_rules_say_push_early(self):
        rules = flat((ROOT / "coordinator" / "config" / "AGENT-RULES.md").read_text())
        for phrase in ("Push early. The turn cap can stop your turn at 45 minutes",
                       "open a normal pull request (not a draft)",
                       "run `coordq gatekeep` only after the fast-check passes",
                       "Add the `Builder check: PASS <full head sha>` line and run `coordq gatekeep` only after the fast-check passes",
                       "As the last step once the fast-check has passed on the head you report and its `Builder check: PASS` line is in the PR body"):
            self.assertIn(phrase, rules)
        # No line may still say to gate right after opening or pushing.
        self.assertNotIn("As the last step after opening a pull request or pushing a new head", rules)

    def test_the_builder_rules_carry_the_question_rule_for_shyam(self):
        rules = (ROOT / "coordinator" / "config" / "AGENT-RULES.md").read_text()
        self.assertIn(SHYAM, rules)

    def test_the_reviewer_prompt_carries_the_question_rule_for_shyam(self):
        prompt = (ROOT / "coordinator" / "config" / "agents" / "code-reviewer.md").read_text()
        self.assertIn(flat(SHYAM), flat(prompt))


if __name__ == "__main__":
    unittest.main()
