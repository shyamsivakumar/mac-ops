"""Proof tests for Stage 2 P1.3c: proof_file consolidation into Tier-0 core_gh."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from coordinator.bin import core_gh, proof_file
from scripts import design_matrix

ROOT = Path(__file__).resolve().parents[1]

DIRECT_CONSTANTS = (
    "PROOF_NAME",
    "DEFAULT_PROOF",
    "FOUND",
    "MISSING",
    "UNREADABLE",
    "gh_gateway",
)
EXPECTED_ALL = {
    "DEFAULT_PROOF",
    "FOUND",
    "MISSING",
    "PROOF_NAME",
    "UNREADABLE",
    "fetch",
    "gh_gateway",
    "path_for",
    "section",
}


class ProofFileShimDelegationProof(unittest.TestCase):
    def test_symbols_delegate_to_core_gh(self) -> None:
        for name in DIRECT_CONSTANTS:
            with self.subTest(symbol=name):
                self.assertTrue(hasattr(core_gh, name), f"core_gh missing {name}")
                self.assertIs(getattr(proof_file, name), getattr(core_gh, name))

        self.assertIs(proof_file.path_for, core_gh.proof_path_for)
        self.assertIs(proof_file.section, core_gh.proof_section)
        self.assertEqual(set(proof_file.__all__), EXPECTED_ALL)

    def test_fetch_delegates_to_core_gh_and_honors_gh_gateway_patch(self) -> None:
        payload = json.dumps({
            "content": base64.b64encode(b"| syntax | passed |\n").decode("ascii"),
            "encoding": "base64",
        })
        ok = subprocess.CompletedProcess(["gh"], 0, payload, "")

        with patch.object(core_gh, "fetch_proof", wraps=core_gh.fetch_proof) as spy, \
                patch.object(subprocess, "run", return_value=ok):
            state, text = proof_file.fetch("o/demo", "evidence/MO-7/check-proof.md", "a" * 40)
        spy.assert_called_once_with("o/demo", "evidence/MO-7/check-proof.md", "a" * 40)
        self.assertEqual(state, core_gh.FOUND)
        self.assertEqual(text, "| syntax | passed |\n")

        fake_gateway = Mock()
        fake_gateway.run.return_value = ok
        with patch.object(proof_file, "gh_gateway", fake_gateway):
            patched_state, patched_text = proof_file.fetch("o/demo", "evidence/MO-7/check-proof.md", "b" * 40)
        self.assertEqual((patched_state, patched_text), (core_gh.FOUND, "| syntax | passed |\n"))
        fake_gateway.run.assert_called_once_with(
            ["gh", "api", f"repos/o/demo/contents/evidence/MO-7/check-proof.md?ref={'b' * 40}"],
            timeout=60,
        )

    def test_design_matrix_records_proof_file_to_core_gh_without_violation(self) -> None:
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_gh.py")), 0)
        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/bin/proof_file.py"), Path("coordinator/bin/core_gh.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/bin/proof_file.py -> coordinator/bin/core_gh.py", findings)
        self.assertEqual([item for item in findings if "core_gh.py" in item], [])


class ProofFileBehaviorProof(unittest.TestCase):
    def test_path_for_edge_cases(self) -> None:
        self.assertEqual(core_gh.proof_path_for("MO", 501), "evidence/MO-501/check-proof.md")
        self.assertEqual(core_gh.proof_path_for("MO", "501"), "evidence/MO-501/check-proof.md")
        self.assertEqual(core_gh.proof_path_for("MO", 0), "evidence/MO-0/check-proof.md")
        self.assertEqual(core_gh.proof_path_for("MO", None), core_gh.DEFAULT_PROOF)
        self.assertEqual(core_gh.proof_path_for(None, 501), core_gh.DEFAULT_PROOF)
        self.assertEqual(core_gh.proof_path_for("", 501), core_gh.DEFAULT_PROOF)
        self.assertEqual(core_gh.proof_path_for(None, None), core_gh.DEFAULT_PROOF)

    def test_fetch_proof_states_and_error_handling(self) -> None:
        head = "a" * 40
        path = "evidence/MO-501/check-proof.md"

        never_called = Mock(side_effect=AssertionError("run should not be called for empty path"))
        self.assertEqual(core_gh.fetch_proof("o/demo", "", head, run=never_called), (core_gh.MISSING, None))
        self.assertEqual(core_gh.fetch_proof("o/demo", None, head, run=never_called), (core_gh.MISSING, None))

        def timeout_run(cmd: list[str], timeout: int = 60) -> subprocess.CompletedProcess[str]:
            raise subprocess.TimeoutExpired(cmd, timeout)

        def oserror_run(cmd: list[str], timeout: int = 60) -> subprocess.CompletedProcess[str]:
            raise OSError("gh missing")

        self.assertEqual(
            core_gh.fetch_proof("o/demo", path, head, run=timeout_run),
            (core_gh.UNREADABLE, "the read timed out"),
        )
        self.assertEqual(
            core_gh.fetch_proof("o/demo", path, head, run=oserror_run),
            (core_gh.UNREADABLE, "gh missing"),
        )

        wrapped_b64 = base64.b64encode(b"line one\nline two\n").decode("ascii")
        wrapped_b64 = wrapped_b64[:8] + "\n" + wrapped_b64[8:]
        cases: list[tuple[str, subprocess.CompletedProcess[str], tuple[str, str | None]]] = [
            ("404", subprocess.CompletedProcess(["gh"], 1, "", "gh: HTTP 404"), (core_gh.MISSING, None)),
            ("not_found", subprocess.CompletedProcess(["gh"], 1, "", "gh: Not Found"), (core_gh.MISSING, None)),
            (
                "stderr_multiline",
                subprocess.CompletedProcess(["gh"], 1, "", "rate limited\nmore details"),
                (core_gh.UNREADABLE, "rate limited"),
            ),
            (
                "stderr_empty",
                subprocess.CompletedProcess(["gh"], 1, "", "   "),
                (core_gh.UNREADABLE, "GitHub returned an error"),
            ),
            (
                "bad_json",
                subprocess.CompletedProcess(["gh"], 0, "{not json", ""),
                (core_gh.UNREADABLE, "GitHub returned no JSON"),
            ),
            (
                "no_content",
                subprocess.CompletedProcess(["gh"], 0, "{}", ""),
                (core_gh.UNREADABLE, "GitHub returned no content for the file"),
            ),
            (
                "non_mapping_json",
                subprocess.CompletedProcess(["gh"], 0, "null", ""),
                (core_gh.UNREADABLE, "GitHub returned no content for the file"),
            ),
            (
                "unsupported_encoding",
                subprocess.CompletedProcess(["gh"], 0, json.dumps({"content": "aGk=", "encoding": "none"}), ""),
                (core_gh.UNREADABLE, "GitHub returned a file this reader cannot decode"),
            ),
            (
                "invalid_base64",
                subprocess.CompletedProcess(["gh"], 0, json.dumps({"content": "a", "encoding": "base64"}), ""),
                (core_gh.UNREADABLE, "GitHub returned a file this reader cannot decode"),
            ),
            (
                "non_string_content",
                subprocess.CompletedProcess(["gh"], 0, json.dumps({"content": 123, "encoding": "base64"}), ""),
                (core_gh.UNREADABLE, "GitHub returned a file this reader cannot decode"),
            ),
            (
                "empty_content",
                subprocess.CompletedProcess(["gh"], 0, json.dumps({"content": "", "encoding": "base64"}), ""),
                (core_gh.UNREADABLE, "the file is empty"),
            ),
            (
                "whitespace_content",
                subprocess.CompletedProcess(
                    ["gh"], 0, json.dumps({"content": base64.b64encode(b"  \n\t ").decode("ascii")}), ""
                ),
                (core_gh.UNREADABLE, "the file is empty"),
            ),
            (
                "found_wrapped_base64",
                subprocess.CompletedProcess(
                    ["gh"], 0, json.dumps({"content": wrapped_b64, "encoding": "base64"}), ""
                ),
                (core_gh.FOUND, "line one\nline two\n"),
            ),
            (
                "found_default_encoding",
                subprocess.CompletedProcess(["gh"], 0, json.dumps({"content": "aGk="}), ""),
                (core_gh.FOUND, "hi"),
            ),
        ]

        for label, result, expected in cases:
            with self.subTest(case=label):
                seen: list[tuple[list[str], int]] = []

                def fake_run(
                    cmd: list[str],
                    timeout: int = 60,
                    _res: subprocess.CompletedProcess[str] = result,
                    _seen: list[tuple[list[str], int]] = seen,
                ) -> subprocess.CompletedProcess[str]:
                    _seen.append((cmd, timeout))
                    return _res

                self.assertEqual(core_gh.fetch_proof("o/demo", path, head, run=fake_run), expected)
                self.assertEqual(seen, [(["gh", "api", f"repos/o/demo/contents/{path}?ref={head}"], 60)])

    def test_proof_section_formats_all_states(self) -> None:
        path = "evidence/MO-501/check-proof.md"
        found = core_gh.proof_section(core_gh.FOUND, "  | syntax | passed |\n", path)
        self.assertIn(f"Proof file `{path}` at this head:", found)
        self.assertIn("```\n| syntax | passed |\n```", found)
        self.assertIn("Every check it lists must be `passed`", found)

        unreadable = core_gh.proof_section(core_gh.UNREADABLE, "the read timed out", path)
        self.assertIn(f"Proof file `{path}` could not be read (the read timed out).", unreadable)
        self.assertNotIn("carries none", unreadable)

        missing = core_gh.proof_section(core_gh.MISSING, None, path)
        self.assertIn(f"carries none at `{path}`", missing)
        self.assertIn("does not block", missing)


class ProofFileImportModeProof(unittest.TestCase):
    def _run_python(self, code: str, pythonpath: Path) -> None:
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(ROOT),
            env={**os.environ, "PYTHONPATH": str(pythonpath)},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_script_mode_import_resolves_core_gh(self) -> None:
        code = (
            "import core_gh, proof_file; "
            "assert proof_file.PROOF_NAME is core_gh.PROOF_NAME; "
            "assert proof_file.DEFAULT_PROOF is core_gh.DEFAULT_PROOF; "
            "assert proof_file.FOUND is core_gh.FOUND; "
            "assert proof_file.MISSING is core_gh.MISSING; "
            "assert proof_file.UNREADABLE is core_gh.UNREADABLE; "
            "assert proof_file.gh_gateway is core_gh.gh_gateway; "
            "assert proof_file.path_for is core_gh.proof_path_for; "
            "assert proof_file.section is core_gh.proof_section; "
            "assert proof_file.path_for('MO', 9) == 'evidence/MO-9/check-proof.md'"
        )
        self._run_python(code, ROOT / "coordinator" / "bin")

    def test_package_mode_import_resolves_core_gh(self) -> None:
        code = (
            "from coordinator.bin import core_gh, proof_file; "
            "assert proof_file.PROOF_NAME is core_gh.PROOF_NAME; "
            "assert proof_file.path_for is core_gh.proof_path_for; "
            "assert proof_file.section is core_gh.proof_section"
        )
        self._run_python(code, ROOT)


if __name__ == "__main__":
    unittest.main()
