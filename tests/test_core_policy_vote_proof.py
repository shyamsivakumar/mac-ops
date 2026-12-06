from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN_DIR = str(ROOT / "coordinator/bin")
if BIN_DIR not in sys.path:
    sys.path.insert(0, BIN_DIR)

from coordinator.bin import core_policy, gate_policy, gate_vote
from scripts import design_matrix

HEAD = "a" * 40
HEAD_2 = "b" * 40


def make_report(
    verdict: str = "PASS",
    findings: list[dict[str, object]] | None = None,
    *,
    head: str = HEAD,
    provides: str = "PASS",
    check: str = "PASS",
    extra: str = "",
) -> str:
    block = json.dumps({"verdict": verdict, "findings": list(findings or [])})
    parts = [f"```json\n{block}\n```"]
    if extra:
        parts.append(extra)
    parts.append(f"PROVIDES: {provides} {head}")
    parts.append(f"CHECK: {check} {head}")
    parts.append(f"VERDICT: {verdict}")
    return "\n".join(parts)


class CorePolicyVoteDelegationProof(unittest.TestCase):
    def test_gate_vote_constants_aliases_and_delegation_to_core_policy(self) -> None:
        self.assertEqual(gate_vote.VOTERS, core_policy.VOTERS)
        self.assertEqual(gate_vote.AGREE, core_policy.AGREE)
        self.assertEqual(gate_vote.LINE_WINDOW, core_policy.LINE_WINDOW)
        self.assertEqual(gate_vote.VOTER_WAIT_HOURS, core_policy.VOTER_WAIT_HOURS)
        self.assertEqual(gate_vote.BLOCKING, core_policy.BLOCKING)
        self.assertEqual(gate_vote.JSON_VERDICT_ASK, core_policy.JSON_VERDICT_ASK)
        self.assertEqual(core_policy.JSON_VERDICT_ASK, gate_policy.JSON_VERDICT_ASK)
        self.assertEqual(core_policy.CHECK_RECORD.pattern, gate_policy.CHECK_RECORD.pattern)

        for name in (
            "check_record_count",
            "evidence_lines",
            "parse_verdict",
            "read_verdict",
            "replied_epoch",
            "vote_threads",
            "own_line",
            "counts",
        ):
            with self.subTest(symbol=name):
                self.assertIs(getattr(gate_vote, name), getattr(core_policy, name))

        base_args = {"message": "review", "title": "MO-1", "clientRequestId": "gate:r#1:h"}
        with patch.object(core_policy, "voter_args", wraps=core_policy.voter_args) as mock_va:
            ballots = gate_vote.voter_args(base_args, "gate:r#1:h", ["a.py", "b.py"])
        self.assertEqual(len(ballots), 3)
        mock_va.assert_called_once_with(
            base_args, "gate:r#1:h", ["a.py", "b.py"],
            voters=gate_vote.VOTERS, json_verdict_ask=gate_vote.JSON_VERDICT_ASK,
        )

        with patch.object(gate_vote.time, "time", return_value=10000.0), \
             patch.object(core_policy, "overdue", wraps=core_policy.overdue) as mock_overdue:
            self.assertTrue(gate_vote.overdue(2800.0))
        mock_overdue.assert_called_once_with(2800.0, now=10000.0, wait_hours=gate_vote.VOTER_WAIT_HOURS)

        f1 = {"severity": "major", "path": "a.py", "line": 10, "text": "x"}
        f2 = {"severity": "major", "path": "a.py", "line": 14, "text": "y"}
        with patch.object(core_policy, "same", wraps=core_policy.same) as mock_same:
            self.assertTrue(gate_vote.same(f1, f2))
        mock_same.assert_called_once_with(f1, f2, line_window=gate_vote.LINE_WINDOW)

        with patch.object(core_policy, "survivors", wraps=core_policy.survivors) as mock_surv:
            self.assertEqual(gate_vote.survivors([[f1], [f2]]), [f1])
        mock_surv.assert_called_once_with([[f1], [f2]], agree=gate_vote.AGREE, line_window=gate_vote.LINE_WINDOW)

        reports = [make_report("PASS"), make_report("PASS")]
        with patch.object(core_policy, "merge_reports", wraps=core_policy.merge_reports) as mock_merge:
            merged = gate_vote.merge_reports(reports, HEAD, check_names=None)
        self.assertIn("VERDICT: PASS", merged)
        mock_merge.assert_called_once_with(
            reports, HEAD, check_names=None,
            agree=gate_vote.AGREE, line_window=gate_vote.LINE_WINDOW, blocking=gate_vote.BLOCKING,
        )

    def test_dynamic_monkeypatch_seams_on_gate_vote_are_honored(self) -> None:
        base_args = {"message": "m", "title": "T", "clientRequestId": "gate:k"}
        with patch.object(gate_vote, "VOTERS", 2), patch.object(gate_vote, "JSON_VERDICT_ASK", "CUSTOM"):
            ballots = gate_vote.voter_args(base_args, "gate:k", [])
        self.assertEqual(len(ballots), 2)
        self.assertTrue(all(b["message"].endswith("\nCUSTOM") for b in ballots))

        with patch.object(gate_vote.time, "time", return_value=3600.0), \
             patch.object(gate_vote, "VOTER_WAIT_HOURS", 1):
            self.assertTrue(gate_vote.overdue(0.0))
            self.assertFalse(gate_vote.overdue(1.0))

        f1 = {"severity": "minor", "path": "a.py", "line": 10, "text": "one"}
        f2 = {"severity": "minor", "path": "a.py", "line": 12, "text": "two"}
        with patch.object(gate_vote, "LINE_WINDOW", 1):
            self.assertFalse(gate_vote.same(f1, f2))
            self.assertEqual(gate_vote.survivors([[f1], [f2]]), [])

        r1 = make_report("FAIL", [f1])
        r2 = make_report("FAIL", [f2])
        with patch.object(gate_vote, "BLOCKING", ("critical", "major", "minor")):
            self.assertTrue(gate_vote.merge_reports([r1, r2], HEAD).endswith("VERDICT: FAIL"))
        with patch.object(gate_vote, "AGREE", 3):
            self.assertIn("only 2 carried", gate_vote.merge_reports([r1, r2], HEAD))


class CorePolicyVoteConsensusBehaviorProof(unittest.TestCase):
    def test_voter_args_replied_epoch_overdue_and_vote_threads(self) -> None:
        args = {"message": "body", "title": "PR #1", "clientRequestId": "gate:r#1:h"}
        ballots = core_policy.voter_args(args, "gate:r#1:h", ["a.py", "b.py", "c.py"])
        self.assertEqual(len(ballots), 3)
        self.assertEqual(ballots[0]["clientRequestId"], "gate:r#1:h")
        self.assertEqual(ballots[0]["title"], "PR #1")
        self.assertEqual(ballots[1]["clientRequestId"], "vote:r#1:h:2")
        self.assertEqual(ballots[1]["title"], "PR #1 vote 2")
        self.assertEqual(ballots[2]["clientRequestId"], "vote:r#1:h:3")
        self.assertIn("Review the changed files in this order:", ballots[0]["message"])
        self.assertNotIn("Review the changed files in this order:", core_policy.voter_args(args, "gate:r#1:h", [])[0]["message"])

        self.assertIsNone(core_policy.replied_epoch(None))
        self.assertIsNone(core_policy.replied_epoch(""))
        self.assertEqual(
            core_policy.replied_epoch("2026-12-06T01:00:00Z"),
            core_policy.replied_epoch("2026-12-06T01:00:00+00:00"),
        )
        self.assertTrue(core_policy.overdue(100.0, now=100.0 + 2 * 3600))
        self.assertFalse(core_policy.overdue(100.0, now=100.0 + 2 * 3600 - 1))

        key = f"gate:o/r#1:{HEAD}"
        receipts = {
            key: "t1",
            f"vote:o/r#1:{HEAD}:3": "t3",
            f"vote:o/r#1:{HEAD}:2": "t2",
            f"vote:o/r#1:{HEAD}:4": "t2",
            "base:t2": "main",
            "base:t3": "other",
        }
        self.assertEqual(core_policy.vote_threads(receipts, key), ["t2", "t3", "t2"])
        self.assertEqual(core_policy.vote_threads(receipts, key, base="main"), ["t2"])
        retried = {**receipts, f"{key}:retry:1": "t1"}
        self.assertEqual(core_policy.vote_threads(retried, key, base="main"), [])

    def test_same_survivors_check_record_count_and_merge_reports_edge_cases(self) -> None:
        none_a = {"severity": "major", "path": "n/a", "line": None, "text": "missing proof"}
        none_b = {"severity": "major", "path": "n/a", "line": None, "text": "missing proof 2"}
        zero = {"severity": "major", "path": "n/a", "line": 0, "text": "line zero"}
        self.assertTrue(core_policy.same(none_a, none_b))
        self.assertFalse(core_policy.same(none_a, zero))
        self.assertTrue(core_policy.same(
            {"severity": "major", "path": "a.py", "line": 10, "text": "a"},
            {"severity": "major", "path": "a.py", "line": 15, "text": "b"},
        ))
        self.assertFalse(core_policy.same(
            {"severity": "major", "path": "a.py", "line": 10, "text": "a"},
            {"severity": "major", "path": "a.py", "line": 16, "text": "b"},
        ))

        check_samples = [
            f"CHECK RECORD: {HEAD} unit | passed\nCHECK RECORD: {HEAD} lint | passed",
            f"CHECK RECORD: {HEAD} unit | passed\nCHECK RECORD: {HEAD} unit | passed",
            f"CHECK RECORD: {HEAD_2} unit | passed",
            f"CHECK RECORD: {HEAD} unit | failed",
            f"```text\nCHECK RECORD: {HEAD} unit | failed\n```\nCHECK RECORD: {HEAD} unit | passed",
        ]
        for sample in check_samples:
            for names in (None, {"unit"}, {"unit", "lint"}):
                with self.subTest(sample=sample, names=names):
                    self.assertEqual(
                        core_policy.check_record_count(sample, HEAD, names),
                        gate_policy.check_record_count(sample, HEAD, names),
                    )

        # Fewer than AGREE counted reports
        self.assertTrue(core_policy.merge_reports([make_report("PASS"), "no json"], HEAD).endswith("VERDICT: FAIL"))
        self.assertEqual(core_policy.merge_reports([make_report("PASS"), "no json"], HEAD, check_names={"unit"}), "")

        # 2-of-3 blocking finding with line=None formats path without :None and fails
        merged_none = core_policy.merge_reports([make_report("FAIL", [none_a]), make_report("FAIL", [none_b]), make_report("PASS")], HEAD)
        self.assertIn("[major] n/a missing proof", merged_none)
        self.assertNotIn(":None", merged_none)
        self.assertTrue(merged_none.endswith("VERDICT: FAIL"))

        # 2-of-3 minor finding stays in output and passes
        minor_a = {"severity": "minor", "path": "x.py", "line": 4, "text": "nit"}
        minor_b = {"severity": "minor", "path": "x.py", "line": 8, "text": "nit 2"}
        merged_minor = core_policy.merge_reports([make_report("FAIL", [minor_a]), make_report("FAIL", [minor_b]), make_report("PASS")], HEAD)
        self.assertIn("[minor] x.py:4 nit", merged_minor)
        self.assertTrue(merged_minor.endswith("VERDICT: PASS"))

        # 2+ unparsed FAIL reports (empty findings) fail with unparsed message
        merged_unparsed = core_policy.merge_reports([make_report("FAIL", []), make_report("FAIL", []), make_report("PASS")], HEAD)
        self.assertIn("2 reports ended FAIL without a finding line", merged_unparsed)
        self.assertTrue(merged_unparsed.endswith("VERDICT: FAIL"))

        # Mechanical majority: 2 PASS + 1 CHECK FAIL -> PASS; 1 PASS + 2 CHECK FAIL -> FAIL
        r_pass = make_report("PASS")
        r_chk_fail = make_report("PASS", check="FAIL")
        # Note: r_chk_fail has CHECK: FAIL + VERDICT: PASS => CONFLICT => excluded, so use FAIL verdict with CHECK: FAIL
        r_chk_fail_valid = make_report("FAIL", check="FAIL")
        self.assertTrue(core_policy.merge_reports([r_pass, r_pass, r_chk_fail_valid], HEAD).endswith("VERDICT: PASS"))
        self.assertTrue(core_policy.merge_reports([r_pass, r_chk_fail_valid, r_chk_fail_valid], HEAD).endswith("VERDICT: FAIL"))
        self.assertTrue(core_policy.merge_reports([r_pass, r_chk_fail, ""], HEAD).endswith("VERDICT: FAIL"))

        # check_names enforcement on PASS: requires >= AGREE valid CHECK RECORD citations
        rec_a = f"CHECK RECORD: {HEAD} unit | passed"
        rec_b = f"CHECK RECORD: {HEAD} lint | passed"
        cited_1 = make_report("PASS", extra=rec_a)
        cited_2 = make_report("PASS", extra=rec_b)
        self.assertEqual(core_policy.merge_reports([cited_1, r_pass, ""], HEAD, check_names={"unit", "lint"}), "")
        merged_cited = core_policy.merge_reports([cited_1, cited_2, ""], HEAD, check_names={"unit", "lint"})
        self.assertIn(rec_a, merged_cited)
        self.assertIn(rec_b, merged_cited)
        self.assertTrue(merged_cited.endswith("VERDICT: PASS"))


class CorePolicyVoteDesignMatrixAndScriptModeProof(unittest.TestCase):
    def test_design_matrix_shows_gate_vote_depends_on_core_policy_without_violations(self) -> None:
        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/bin/gate_vote.py"), Path("coordinator/bin/core_policy.py")),
            rows,
        )
        self.assertNotIn(
            ("import", Path("coordinator/bin/gate_vote.py"), Path("coordinator/bin/gate_policy.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/bin/gate_vote.py -> coordinator/bin/core_policy.py", findings)

    def test_script_mode_import_works_for_gate_vote(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONPATH"] = BIN_DIR
        probe = (
            "import core_policy, gate_vote; "
            "assert gate_vote.vote_threads is core_policy.vote_threads; "
            "assert gate_vote.read_verdict is core_policy.read_verdict; "
            "assert gate_vote.check_record_count is core_policy.check_record_count; "
            "head = 'a' * 40; "
            "rep = '```json\\n{\"verdict\": \"PASS\", \"findings\": []}\\n```\\n'"
            " + f'PROVIDES: PASS {head}\\nCHECK: PASS {head}\\nVERDICT: PASS'; "
            "merged = gate_vote.merge_reports([rep, rep], head); "
            "print(gate_vote.VOTERS, merged.splitlines()[-1])"
        )
        result = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=BIN_DIR,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "3 VERDICT: PASS")


if __name__ == "__main__":
    unittest.main()
