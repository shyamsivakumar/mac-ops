"""Proof tests for manifesto Shipped status and evidence validation (Refs #1413)."""
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_manifesto_status as cms  # noqa: E402


def _build_manifesto(overrides=None):
    overrides = overrides or {}
    lines = [
        "# Personal agent harness manifesto",
        "",
        "| ID | Principle | Status | Ticket | Evidence |",
        "| --- | --- | --- | --- | --- |",
    ]
    for idx in range(1, 28):
        pid = f"P{idx}"
        status, ticket, evidence = overrides.get(pid, ("Planned" if idx <= 13 else "Idea", f"`mac-ops#{1000 + idx}`", "—"))
        lines.append(f"| {pid} | Principle {idx} | {status} | {ticket} | {evidence} |")
    return "\n".join(lines) + "\n"


def _run_cli(path, pr_merged=None):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        if pr_merged is not None:
            with patch.object(cms, "is_pr_merged", side_effect=pr_merged):
                rc = cms.main([str(path)])
        else:
            rc = cms.main([str(path)])
    return rc, out.getvalue(), err.getvalue()


class ManifestoShippedProofTests(unittest.TestCase):
    def _write_manifesto(self, tmpdir, overrides=None):
        path = Path(tmpdir) / "harness-manifesto.md"
        path.write_text(_build_manifesto(overrides), encoding="utf-8")
        return path

    def test_shipped_row_with_pr_and_proof_variants_passes(self):
        overrides = {
            "P1": ("Shipped", "`mac-ops#1001`", "`mac-ops#1328`, `evidence/MO-1001/check-proof.md`"),
            "P2": ("Shipped", "`mac-ops#1002`", "shyamsivakumar/mac-ops#1329, ./evidence/MO-1002/runs.md"),
            "P3": (
                "Shipped",
                "`mac-ops#1003`",
                "[mac-ops#1330](https://github.com/shyamsivakumar/mac-ops/pull/1330), "
                "[proof](evidence/MO-1003/check-proof.md)",
            ),
            "P4": (
                "Shipped",
                "`mac-ops#1004`",
                "https://github.com/shyamsivakumar/mac-ops/pull/1331 "
                "https://github.com/shyamsivakumar/mac-ops/blob/main/evidence/MO-1004/check-proof.md",
            ),
            "P5": ("Shipped", "`mac-ops#1005`", "(`mac-ops#1332`.),evidence/check-proof.md."),
            "P6": (
                "Shipped",
                "`mac-ops#1006`",
                "`mac-ops#1333`, `shyamsivakumar/mac-ops#1334`, "
                "`evidence/MO-1006/check-proof.md`, `evidence/MO-1006/unmerged-pr-fix.md`",
            ),
            "P7": ("Shipped", "`mac-ops#1007`", "`mac-ops#1335` `evidence/LICENSE` (supersedes unmerged PR)"),
            "P8": ("Shipped", "`mac-ops#1008`", "`mac-ops#1336`, open PR `mac-ops#1421`, `evidence/MO-224/armed`"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_manifesto(tmp, overrides)
            rc, out, err = _run_cli(path, pr_merged=lambda owner, repo, num: True)
        self.assertEqual(rc, 0, err)
        self.assertEqual(err, "")
        self.assertEqual(out.strip(), "MANIFESTO_OK: 8 Shipped, 5 Planned, 14 Idea")
        self.assertNotIn("Proven", out)

    def test_shipped_missing_pr_or_proof_reports_line_number_and_reason(self):
        # Header is 4 lines, so P1 is line 5, P2 is line 6, P3 is line 7.
        overrides = {
            "P1": ("Shipped", "`mac-ops#1001`", "`evidence/MO-1001/check-proof.md`"),
            "P2": ("Shipped", "`mac-ops#1002`", "`mac-ops#1328`"),
            "P3": ("Shipped", "`mac-ops#1003`", "—"),
            "P4": ("Shipped", "`mac-ops#1004`", "`mac-ops#1329`, `evidence/MO-1004/check-proof.md`"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_manifesto(tmp, overrides)
            rc, out, err = _run_cli(path, pr_merged=lambda owner, repo, num: True)
        self.assertEqual(rc, 1)
        self.assertEqual(out, "")
        self.assertIn("MANIFESTO_FAIL: 4 Shipped, 9 Planned, 14 Idea", err)
        self.assertIn("line 5: P1 marked Shipped without merged PR reference", err)
        self.assertNotIn("line 5: P1 marked Shipped without merged PR reference, proof path", err)
        self.assertIn("line 6: P2 marked Shipped without proof path under evidence/", err)
        self.assertIn("line 7: P3 marked Shipped without merged PR reference, proof path under evidence/", err)
        self.assertNotIn("P4", err)

    def test_shipped_rejects_bad_pr_and_unmerged_inputs(self):
        bad_pr_evidences = [
            "#1328, evidence/MO-1001/check-proof.md",
            "PR#1328, evidence/MO-1001/check-proof.md",
            "issue#1328, evidence/MO-1001/check-proof.md",
            "mac-ops#0, evidence/MO-1001/check-proof.md",
            "https://github.com/shyamsivakumar/mac-ops/issues/1328, evidence/MO-1001/check-proof.md",
            "[mac-ops#1328](https://github.com/shyamsivakumar/mac-ops/issues/1328), evidence/MO-1001/check-proof.md",
            "https://evil.com/shyamsivakumar/mac-ops/pull/1328, evidence/MO-1001/check-proof.md",
            "evidence/check-proof.md#1, evidence/MO-1001/check-proof.md",
            "unmerged mac-ops#1328, evidence/MO-1001/check-proof.md",
            "mac-ops#1328 (not merged), evidence/MO-1001/check-proof.md",
            "mac-ops#1328 (not yet merged), evidence/MO-1001/check-proof.md",
            "open PR mac-ops#1421 evidence/a.md",
            "pending PR mac-ops#1421, evidence/a.md",
            "draft PR mac-ops#1328, evidence/MO-1001/check-proof.md",
            "mac-ops#1328 (PR is open), evidence/MO-1001/check-proof.md",
            "mac-ops#1328 (closed without merging), evidence/MO-1001/check-proof.md",
            "[unmerged PR](https://github.com/shyamsivakumar/mac-ops/pull/1328), evidence/MO-1001/check-proof.md",
            "issue mac-ops#1413, evidence/a.md",
            "issue `mac-ops#1413`, evidence/a.md",
            "ticket mac-ops#1413, evidence/a.md",
            "supersedes unmerged PR mac-ops#1300, evidence/a.md",
        ]
        for ev in bad_pr_evidences:
            with self.subTest(evidence=ev):
                self.assertFalse(cms.has_shipped_pr(ev, pr_merged=lambda o, r, n: True))

    def test_shipped_rejects_ticket_issue_ref_and_open_pr_in_manifesto(self):
        overrides = {
            "P1": ("Shipped", "`mac-ops#1413`", "mac-ops#1413 evidence/a.md"),
            "P2": ("Shipped", "`mac-ops#877`–`#883`", "shyamsivakumar/mac-ops#880, evidence/a.md"),
            "P3": ("Shipped", "`mac-ops#1413`", "open PR mac-ops#1421 evidence/a.md"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_manifesto(tmp, overrides)
            rc, out, err = _run_cli(path, pr_merged=lambda o, r, n: True)
        self.assertEqual(rc, 1)
        self.assertEqual(out, "")
        self.assertIn("line 5: P1 marked Shipped without merged PR reference", err)
        self.assertIn("line 6: P2 marked Shipped without merged PR reference", err)
        self.assertIn("line 7: P3 marked Shipped without merged PR reference", err)

    def test_shipped_verifies_merge_state_and_rejects_bare_open_pr_and_issue(self):
        calls = []

        def fake_gh(argv, **kwargs):
            calls.append(argv)
            endpoint = argv[-1]
            if endpoint == "repos/shyamsivakumar/mac-ops/pulls/1414":
                return SimpleNamespace(
                    returncode=0,
                    stdout=json.dumps({"number": 1414, "state": "closed", "merged": True, "merged_at": "2026-12-01T23:09:50Z"}),
                )
            if endpoint == "repos/shyamsivakumar/mac-ops/pulls/1421":
                return SimpleNamespace(
                    returncode=0,
                    stdout=json.dumps({"number": 1421, "state": "open", "merged": False, "merged_at": None}),
                )
            if endpoint == "repos/shyamsivakumar/mac-ops/pulls/1420":
                return SimpleNamespace(
                    returncode=0,
                    stdout=json.dumps({"number": 1420, "state": "closed", "merged": False, "merged_at": None}),
                )
            return SimpleNamespace(returncode=1, stdout="")

        overrides = {
            "P1": ("Shipped", "`mac-ops#1413`", "mac-ops#1421 evidence/MO-1413/check-proof.md"),
            "P2": ("Shipped", "`mac-ops#1002`", "mac-ops#1413 evidence/MO-1413/check-proof.md"),
            "P3": ("Shipped", "`mac-ops#1003`", "mac-ops#1420 evidence/MO-1413/check-proof.md"),
            "P4": ("Shipped", "`mac-ops#1004`", "mac-ops#1414 evidence/MO-1413/check-proof.md"),
            "P5": ("Shipped", "`mac-ops#1005`", "shyamsivakumar/mac-ops#1414 evidence/MO-1413/check-proof.md"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_manifesto(tmp, overrides)
            with patch.object(cms.subprocess, "run", side_effect=fake_gh):
                rc, out, err = _run_cli(path)
        self.assertEqual(rc, 1)
        self.assertEqual(out, "")
        self.assertIn("line 5: P1 marked Shipped without merged PR reference", err)
        self.assertIn("line 6: P2 marked Shipped without merged PR reference", err)
        self.assertIn("line 7: P3 marked Shipped without merged PR reference", err)
        self.assertNotIn("P4", err)
        self.assertNotIn("P5", err)
        # Same merged PR referenced twice is queried only once.
        self.assertEqual(calls.count(["gh", "api", "repos/shyamsivakumar/mac-ops/pulls/1414"]), 1)

    def test_is_pr_merged_fails_closed_on_errors_and_bad_payloads(self):
        with patch.object(cms.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="{bad")):
            self.assertFalse(cms.is_pr_merged("shyamsivakumar", "mac-ops", 1414))
        with patch.object(cms.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=json.dumps({"number": 999, "merged": True}))):
            self.assertFalse(cms.is_pr_merged("shyamsivakumar", "mac-ops", 1414))
        with patch.object(cms.subprocess, "run", side_effect=OSError("gh missing")):
            self.assertFalse(cms.is_pr_merged("shyamsivakumar", "mac-ops", 1414))
        with patch.object(cms.subprocess, "run", side_effect=subprocess.TimeoutExpired(["gh"], 15)):
            self.assertFalse(cms.is_pr_merged("shyamsivakumar", "mac-ops", 1414))

    def test_shipped_rejects_bad_proof_paths(self):
        bad_proof_evidences = [
            "mac-ops#1328, evidence/",
            "mac-ops#1328, evidence/MO-1001/",
            "mac-ops#1328, evidence/.",
            "mac-ops#1328, evidence/..",
            "mac-ops#1328, evidence/../README.md",
            "mac-ops#1328, evidence/MO-1001/../README.md",
            "mac-ops#1328, docs/MO-1001/check-proof.md",
            "mac-ops#1328, https://github.com/shyamsivakumar/mac-ops/tree/main/evidence/MO-1001",
            "mac-ops#1328, https://evil.com/shyamsivakumar/mac-ops/blob/main/evidence/MO-1001/check-proof.md",
            "mac-ops#1328, [evidence/MO-1001/check-proof.md](https://evil.com/x)",
        ]
        for ev in bad_proof_evidences:
            with self.subTest(evidence=ev):
                self.assertFalse(cms.has_proof_path(ev))

    def test_proven_stays_readable_and_appears_in_summary_only_when_present(self):
        proven_ev = (
            "#844 [runs](evidence/MO-844/runs.md): held-out lift +4.2 (+/- 1.1); "
            "judge validated against Shyam labels"
        )
        overrides = {
            "P1": ("Shipped", "`mac-ops#1001`", "`mac-ops#1328`, `evidence/MO-1001/check-proof.md`"),
            "P2": ("Proven", "`mac-ops#1002`", proven_ev),
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_manifesto(tmp, overrides)
            rc, out, err = _run_cli(path, pr_merged=lambda o, r, n: True)
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.strip(), "MANIFESTO_OK: 1 Shipped, 11 Planned, 14 Idea, 1 Proven")

    def test_missing_and_unreadable_manifesto_fail_with_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does-not-exist.md"
            rc, _, err = _run_cli(missing)
            self.assertEqual(rc, 1)
            self.assertIn(str(missing), err)
            self.assertIn("MANIFESTO_FAIL:", err)

            bad_utf8 = Path(tmp) / "bad-utf8.md"
            bad_utf8.write_bytes(b"\xff\xfe\x00\x00")
            rc, _, err = _run_cli(bad_utf8)
            self.assertEqual(rc, 1)
            self.assertIn(str(bad_utf8), err)
            self.assertIn("unreadable", err)

            if os.geteuid() != 0:
                locked = Path(tmp) / "locked.md"
                locked.write_text(_build_manifesto(), encoding="utf-8")
                locked.chmod(0)
                try:
                    rc, _, err = _run_cli(locked)
                finally:
                    locked.chmod(stat.S_IRUSR | stat.S_IWUSR)
                self.assertEqual(rc, 1)
                self.assertIn(str(locked), err)
                self.assertIn("unreadable", err)


if __name__ == "__main__":
    unittest.main()
