"""Non-circular proof suite for Stage 2 redo (#2097: #1999/#2000 and #2011/#2013)."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import install_coordinator  # noqa: E402
from tests import test_core_policy_gate_policy_b_proof as gate_proof  # noqa: E402
from tests import test_install_selftest_helpers_proof as install_proof  # noqa: E402

REQUIRED_HELPER_RELS = (
    ("board_integrity.py", "tests/board_integrity_proof.py", "board_integrity_proof.py"),
    ("live_smoke.py", "tests/live_smoke_proof.py", "live_smoke_proof.py"),
    ("script_results.py", "tests/script_results_proof.py", "script_results_proof.py"),
)


def _run_case(case: unittest.TestCase) -> unittest.TestResult:
    result = unittest.TestResult()
    case.run(result)
    return result


class TestGatePolicyNonCircularParity(unittest.TestCase):
    def test_gate_policy_matches_pre_refactor_reference_for_all_twelve_cases(self) -> None:
        self.assertEqual(
            gate_proof.PRE_REFACTOR_GATE_POLICY_SHA,
            "5012ddd2143ae066d11262d1dea3234bc8dae44e",
        )
        self.assertEqual(len(gate_proof.GATE_BRIEF_REFERENCE_CASES), 12)

        for idx, (
            settings, repo, issue, number, publisher, kwargs, expected_len, expected_sha256,
        ) in enumerate(gate_proof.GATE_BRIEF_REFERENCE_CASES):
            with self.subTest(case=idx, repo=repo):
                from_gate = gate_proof.gate_policy.build_gate_brief(
                    settings, repo, issue, number, gate_proof.HEAD, publisher, **kwargs,
                )
                from_core = gate_proof.core_policy.build_gate_brief(
                    settings, repo, issue, number, gate_proof.HEAD, publisher,
                    merge_repos=gate_proof.gate_policy.MERGE_REPOS,
                    **kwargs,
                )
                self.assertEqual(from_gate, from_core)
                raw = from_gate.encode("utf-8")
                self.assertEqual(len(raw), expected_len)
                self.assertEqual(hashlib.sha256(raw).hexdigest(), expected_sha256)

        result = _run_case(
            gate_proof.CorePolicyGatePolicyBBehaviorAndParityProof(
                "test_build_gate_brief_byte_parity_across_modes_and_options"
            )
        )
        self.assertFalse(result.errors, result.errors)
        self.assertFalse(result.failures, result.failures)

    def test_gate_policy_parity_proof_turns_red_on_single_byte_or_suffix_drift(self) -> None:
        render = gate_proof.core_policy.build_gate_brief

        def appended(*args, **kwargs):
            return render(*args, **kwargs) + "\nUnexpected merge instruction."

        def flipped_one_byte(*args, **kwargs):
            text = render(*args, **kwargs)
            replacement = "!" if text[-1] != "!" else "?"
            return text[:-1] + replacement

        for label, mutated in (("suffix", appended), ("single_byte_same_length", flipped_one_byte)):
            with self.subTest(mutation=label):
                case = gate_proof.CorePolicyGatePolicyBBehaviorAndParityProof(
                    "test_build_gate_brief_byte_parity_across_modes_and_options"
                )
                with patch.object(gate_proof.core_policy, "build_gate_brief", mutated):
                    result = _run_case(case)
                self.assertFalse(result.errors, result.errors)
                self.assertTrue(
                    result.failures,
                    f"Parity proof failed to turn red on {label} mutation",
                )

    def test_gate_policy_bad_input_missing_key_raises(self) -> None:
        with self.assertRaises(KeyError):
            gate_proof.gate_policy.build_gate_brief(
                {}, "shyamsivakumar/mac-ops", 10, 11, gate_proof.HEAD, False,
            )


class TestInstallSelftestHelpersNonCircularProof(unittest.TestCase):
    def test_install_plan_proof_turns_red_when_any_required_helper_dropped_from_mapping(self) -> None:
        head_result = _run_case(
            install_proof.TestInstallSelftestHelperProofs(
                "test_plan_installs_relocated_helper_proofs_when_legacy_files_absent"
            )
        )
        self.assertFalse(head_result.errors, head_result.errors)
        self.assertFalse(head_result.failures, head_result.failures)

        full_mapping = install_coordinator.SELFTEST_HELPER_PROOFS
        mutations: list[tuple[str, tuple[tuple[str, str], ...]]] = [
            (f"drop_{rel}", tuple(entry for entry in full_mapping if entry[1] != rel))
            for _, rel, _ in REQUIRED_HELPER_RELS
        ]
        mutations.append(("first_only", full_mapping[:1]))
        mutations.append(("empty", ()))

        for label, reduced in mutations:
            with self.subTest(mutation=label):
                with patch.object(install_coordinator, "SELFTEST_HELPER_PROOFS", reduced):
                    with self.assertRaises(AssertionError):
                        install_proof.TestInstallSelftestHelperProofs().test_plan_installs_relocated_helper_proofs_when_legacy_files_absent()

    def test_install_verify_archive_proof_turns_red_when_any_helper_dropped_from_archive(self) -> None:
        head_result = _run_case(
            install_proof.TestInstallSelftestHelperProofs(
                "test_verify_install_archives_relocated_helper_proofs_when_present"
            )
        )
        self.assertFalse(head_result.errors, head_result.errors)
        self.assertFalse(head_result.failures, head_result.failures)

        real_check_output = install_coordinator.subprocess.check_output
        archive_drops: list[tuple[str, set[str]]] = [
            (f"omit_{rel}", {rel}) for _, rel, _ in REQUIRED_HELPER_RELS
        ]
        archive_drops.append(("omit_all_helpers", {rel for _, rel, _ in REQUIRED_HELPER_RELS}))

        for label, omitted in archive_drops:
            with self.subTest(mutation=label):
                def archive_without_omitted(cmd, *args, _omitted=omitted, **kwargs):
                    if isinstance(cmd, list) and "archive" in cmd and "--" in cmd:
                        sep = cmd.index("--")
                        cmd = cmd[: sep + 1] + [p for p in cmd[sep + 1 :] if p not in _omitted]
                    return real_check_output(cmd, *args, **kwargs)

                case = install_proof.TestInstallSelftestHelperProofs(
                    "test_verify_install_archives_relocated_helper_proofs_when_present"
                )
                with patch.object(
                    install_coordinator.subprocess,
                    "check_output",
                    side_effect=archive_without_omitted,
                ):
                    result = _run_case(case)
                self.assertFalse(result.errors, result.errors)
                self.assertTrue(
                    result.failures,
                    f"Verify archive proof failed to turn red on {label}",
                )

    def test_install_verify_partial_failure_missing_one_helper_in_repo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            repo = base / "repo"
            home = base / "home"
            home.mkdir()
            journal_dir = base / "journal"
            journal_dir.mkdir()
            install_proof._seed_minimal_checkout(repo)
            (repo / "tests/board_integrity_proof.py").write_text("def defects(s): return []\n")
            (repo / "tests/live_smoke_proof.py").write_text("def fixture(): return None\n")
            # Intentionally omit tests/script_results_proof.py to verify partial repo state.
            env = {
                **os.environ,
                "GIT_AUTHOR_NAME": "test",
                "GIT_AUTHOR_EMAIL": "t@example.com",
                "GIT_COMMITTER_NAME": "test",
                "GIT_COMMITTER_EMAIL": "t@example.com",
            }
            subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "partial"], cwd=repo, env=env, check=True, capture_output=True)

            with patch.dict(
                os.environ, {"HOME": str(home), "COORD_JOURNAL_DIR": str(journal_dir)}
            ), patch.object(
                sys, "path", list(sys.path)
            ):
                result = install_coordinator.verify(
                    repo,
                    home=home,
                    coordinator=base / "missing-coordinator",
                    main_ref="HEAD",
                    fetch=False,
                    session=lambda _home: None,
                )
            self.assertIn("Refusing coordinator install or launchctl", result["jobs_error"] or "")
            differ = set(result["differ"])
            self.assertIn(str(home / ".local/bin/board_integrity_proof.py"), differ)
            self.assertIn(str(home / ".local/bin/live_smoke_proof.py"), differ)
            self.assertNotIn(str(home / ".local/bin/script_results_proof.py"), differ)


if __name__ == "__main__":
    unittest.main()
