import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "coordinator" / "bin"))
sys.path.insert(0, str(ROOT / "coordinator" / "overnight"))

import gate_policy
import lane_driver as lane
import turn_cap

HEAD = "a" * 40


def _verdict_reply(verdict_str, findings, *, check=f"CHECK: PASS {HEAD}", provides=f"PROVIDES: PASS {HEAD}", prose_verdict=None):
    block = json.dumps({"verdict": verdict_str, "findings": findings})
    parts = ["Summary."]
    parts.append(f"```json\n{block}\n```")
    if provides:
        parts.append(provides)
    if check:
        parts.append(check)
    parts.append(f"VERDICT: {prose_verdict or verdict_str}")
    return "\n".join(parts)


class HarnessSpeedRulesSlice1ProofTests(unittest.TestCase):
    def test_turn_cap_uses_progress_silence_and_backstop(self):
        self.assertFalse(hasattr(turn_cap, "CAP_SECONDS"))
        self.assertEqual(turn_cap.MODEL_SILENCE_SECONDS, 600)
        self.assertEqual(turn_cap.TOOL_SILENCE_SECONDS, 3000)
        self.assertEqual(turn_cap.BACKSTOP_SECONDS, 8100)

    def test_minor_only_fail_passes_gate_and_normalizes_durable_pass_lines(self):
        minor = [{"id": "F1", "severity": "minor", "bar_clause": "style", "path": "a.py", "line": 10, "text": "nit", "fixed_when": "n/a"}]
        reply = _verdict_reply("FAIL", minor)
        self.assertTrue(gate_policy.minor_only_pass(reply, HEAD))
        self.assertTrue(gate_policy.complete_pass(reply, HEAD))
        lines = gate_policy.pass_lines(reply, HEAD)
        self.assertIn(f"PROVIDES: PASS {HEAD}", lines)
        self.assertIn(f"CHECK: PASS {HEAD}", lines)
        self.assertTrue(lines.endswith("VERDICT: PASS"))
        self.assertTrue(gate_policy.complete_pass(lines, HEAD))

        with tempfile.TemporaryDirectory() as tmp:
            receipts = Path(tmp) / "receipts.json"
            receipts.write_text(json.dumps({
                f"gate:shyamsivakumar/alpha-agent#10:{HEAD}": "t-gate",
                "base:t-gate": "main",
            }))
            with patch.object(lane, "RECEIPTS", str(receipts)), \
                 patch.object(lane, "gate_in_flight", return_value=False), \
                 patch.object(lane, "last_reply", return_value=reply), \
                 patch.object(lane, "gate_score_on", return_value=False):
                verdict, gate, _ = lane.gate_verdict("shyamsivakumar/alpha-agent", 10, HEAD, "main", {})
        self.assertEqual(verdict, "PASS")
        self.assertEqual(gate["threadId"], "t-gate")

    def test_minor_only_pass_rejects_majors_missing_check_missing_provides_empty_and_conflicts(self):
        major = [{"id": "F1", "severity": "major", "bar_clause": "bug", "path": "a.py", "line": 10, "text": "bug", "fixed_when": "test"}]
        minor = [{"id": "F1", "severity": "minor", "bar_clause": "style", "path": "a.py", "line": 10, "text": "nit", "fixed_when": "n/a"}]
        cases = [
            _verdict_reply("FAIL", major),
            _verdict_reply("FAIL", minor + major),
            _verdict_reply("FAIL", []),
            _verdict_reply("FAIL", minor, check=f"CHECK: FAIL {HEAD}"),
            _verdict_reply("FAIL", minor, provides=f"PROVIDES: FAIL {HEAD}"),
            _verdict_reply("FAIL", minor, provides=""),
            _verdict_reply("FAIL", minor, prose_verdict="PASS"),
            f"Major bug\nPROVIDES: PASS {HEAD}\nCHECK: PASS {HEAD}\nVERDICT: FAIL",
        ]
        for reply in cases:
            self.assertFalse(gate_policy.minor_only_pass(reply, HEAD), f"unexpected minor_only_pass for: {reply}")
            self.assertFalse(gate_policy.complete_pass(reply, HEAD), f"unexpected complete_pass for: {reply}")

        # F1 probe: truncated reply with JSON PASS + CHECK/PROVIDES PASS but missing final VERDICT: PASS
        truncated = (
            "Summary.\n"
            f"```json\n{json.dumps({'verdict': 'PASS', 'findings': []})}\n```\n"
            f"PROVIDES: PASS {HEAD}\n"
            f"CHECK: PASS {HEAD}"
        )
        self.assertFalse(gate_policy.complete_pass(truncated, HEAD))
        self.assertFalse(gate_policy.complete_pass(gate_policy.pass_lines(truncated, HEAD), HEAD))
        complete_ok = _verdict_reply("PASS", [])
        with tempfile.TemporaryDirectory() as tmp:
            receipts = Path(tmp) / "receipts.json"
            receipts.write_text(json.dumps({
                f"gate:shyamsivakumar/alpha-agent#11:{HEAD}": "t-v1",
                f"vote:shyamsivakumar/alpha-agent#11:{HEAD}:2": "t-v2",
                f"vote:shyamsivakumar/alpha-agent#11:{HEAD}:3": "t-v3",
                "voters:t-v1": 3,
                "base:t-v1": "main",
            }))
            with patch.object(lane, "RECEIPTS", str(receipts)), \
                 patch.object(lane, "gate_in_flight", return_value=False), \
                 patch.object(lane, "gate_score_on", return_value=False):
                with patch.object(lane, "last_reply", return_value=truncated):
                    v_trunc, _, rep_trunc = lane.gate_verdict("shyamsivakumar/alpha-agent", 11, HEAD, "main", {})
                with patch.object(lane, "last_reply", return_value=complete_ok):
                    v_ok, _, rep_ok = lane.gate_verdict("shyamsivakumar/alpha-agent", 11, HEAD, "main", {})
        self.assertEqual(v_trunc, "FAIL")
        self.assertIn("only 0 carried", rep_trunc)
        self.assertEqual(v_ok, "PASS")
        self.assertIn("Merged gate review of 3 reports", rep_ok)

    def test_new_web_only_exempt_from_size_recut_and_strict_on_existing_changes(self):
        new_web = [
            {"filename": "web/src/Dashboard.tsx", "status": "added", "additions": 250, "deletions": 0},
            {"filename": "apps/web/src/Card.tsx", "status": "added", "additions": 180, "deletions": 0},
            {"filename": "tests/test_web_proof.py", "status": "added", "additions": 40, "deletions": 0},
            {"filename": "evidence/AT-99/check-proof.md", "status": "added", "additions": 20, "deletions": 0},
        ]
        self.assertTrue(gate_policy.is_new_web_only(new_web))
        self.assertIn("never re-cut for size", gate_policy.size_text(new_web, 150, 3, guidance=True))
        self.assertIn("guidance 150 lines, 3 files", gate_policy.size_text(new_web, 150, 3, guidance=True))
        # F2 probe: strict (mac-ops) size brief does NOT claim web/ exemption
        strict_text = gate_policy.size_text(new_web, 150, 3, guidance=False)
        self.assertIn("caps 150 lines, 3 files", strict_text)
        self.assertNotIn("never re-cut for size", strict_text)

        modified_web = [*new_web, {"filename": "web/src/App.tsx", "status": "modified", "additions": 3, "deletions": 1}]
        self.assertFalse(gate_policy.is_new_web_only(modified_web))
        mixed_backend = [*new_web, {"filename": "src/api.py", "status": "added", "additions": 10, "deletions": 0}]
        self.assertFalse(gate_policy.is_new_web_only(mixed_backend))
        docs_only = [{"filename": "docs/ui.md", "status": "added", "additions": 50, "deletions": 0}]
        self.assertFalse(gate_policy.is_new_web_only(docs_only))
        # F3 probe: runtime file renamed into docs/ or rename without previous_filename fails closed
        renamed_runtime = [*new_web, {"filename": "docs/retired.py", "previous_filename": "src/worker.py",
                                      "status": "renamed", "additions": 0, "deletions": 0}]
        self.assertFalse(gate_policy.is_new_web_only(renamed_runtime))
        renamed_unknown_src = [*new_web, {"filename": "docs/retired.md", "status": "renamed", "additions": 0, "deletions": 0}]
        self.assertFalse(gate_policy.is_new_web_only(renamed_unknown_src))

        report = "Major: PR is 430 lines, over the 150-line size cap.\n\nVERDICT: FAIL"
        with patch.object(lane, "SNAPSHOT", {"repos": {"shyamsivakumar/alpha-agent": {"prs": [{"number": 601, "body": "Refs #600", "labels": []}]}}}), \
             patch.object(lane, "run", return_value=json.dumps([new_web])):
            self.assertEqual(lane.fail_size("shyamsivakumar/alpha-agent", 601, HEAD, {}, report), "ok")
        # mac-ops cap lifted (Shyam, 2026-12-06): the same oversized web/ addition is ok there too
        with patch.object(lane, "SNAPSHOT", {"repos": {"shyamsivakumar/mac-ops": {"prs": [{"number": 602, "body": "Refs #600", "labels": []}]}}}), \
             patch.object(lane, "run", return_value=json.dumps([new_web])):
            self.assertEqual(lane.fail_size("shyamsivakumar/mac-ops", 602, HEAD, {}, report), "ok")

    def test_fixer_prompts_and_agent_rules_reflect_45m_and_single_round_push(self):
        src = (ROOT / "coordinator" / "overnight" / "lane_driver.py").read_text()
        self.assertNotIn("20 minutes at most", src)
        self.assertIn("45 minutes at most", src)
        self.assertIn("Push fixes in this single round", src)
        self.assertNotIn("run the self-gate (`ticket gate", src)

        rules = (ROOT / "coordinator" / "config" / "AGENT-RULES.md").read_text()
        self.assertIn("Stop runs past 45 minutes", rules)
        self.assertIn("Size guidance (Shyam, 2026-12-01)", rules)
        self.assertIn("new files under `web/`", rules)
        self.assertIn("A gate round with only minor findings passes", rules)
        self.assertIn("Fixers push fixes in one round", rules)


if __name__ == "__main__":
    unittest.main()
