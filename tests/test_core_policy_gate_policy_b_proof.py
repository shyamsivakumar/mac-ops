from __future__ import annotations

import ast
import hashlib
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN_DIR = str(ROOT / "coordinator/bin")
if BIN_DIR not in sys.path:
    sys.path.insert(0, BIN_DIR)

from coordinator.bin import answer_format, core_policy, gate_bar, gate_policy, gate_reply  # noqa: E402
from scripts import design_matrix  # noqa: E402

IDENTICAL_CONSTANTS = (
    "PERSONAL_OWNER",
    "ASCEND_PARTS",
    "NO_LATER_MERGE",
    "CHECK_RECORD",
    "ACCEPTANCE_ASK",
    "PARTIAL_MARKER_ASK",
    "PARTIAL_ASK",
    "PARTIAL_PROVIDES",
    "JSON_VERDICT_ASK",
    "PROMPT_SCOPE",
    "SHYAM_REVIEW_LABEL",
    "SHYAM_REVIEW_HOLD",
    "GATE_REVIEW_RULES",
    "MAC_OPS_SIZE_BAR",
)
DIRECT_FUNCTIONS = (
    "check_records_required",
    "check_record_count",
    "report_for_builder",
    "brief_base",
    "has_shyam_review_label",
    "brief_merger",
    "manual_gate_ending",
    "gate_writes_tests",
    "gate_brief_prefix",
    "gate_brief_prefix_sha",
)
BACKEND_RE = re.compile(r"(?i)\b(?:amp|t3|claude|codex|orb|pi)\b")
HEAD = "b" * 40
# Pre-refactor merge base of PR #2000 (09113d7c7~1): independent reference digests
# captured by running coordinator/bin/gate_policy.py from that commit, never from HEAD.
PRE_REFACTOR_GATE_POLICY_SHA = "5012ddd2143ae066d11262d1dea3234bc8dae44e"
GATE_BRIEF_REFERENCE_CASES: tuple[
    tuple[dict[str, object], str, int | None, int, bool, dict[str, object], int, str], ...
] = (
    (
        {"key": "MO"}, "shyamsivakumar/mac-ops", 10, 11, False,
        {"proof_path": "evidence/MO-10/check-proof.md", "proof_state": "missing"},
        11980, "0c327bffc0143ee3826638c274286a75bb06598eedd8f8af823b2602f602217d",
    ),
    (
        {"key": "MO"}, "shyamsivakumar/mac-ops", 10, 11, False,
        {"proof": "| fast | cmd | passed |", "proof_path": "evidence/MO-10/check-proof.md",
         "proof_state": "found", "sizes": "Computed counts: 20 lines"},
        12262, "6cbaa19addbbf9916da41ea1b3bf32fd13f2c96e8086c458d16726e2b14bd7b2",
    ),
    (
        {"key": "MO", "checkCountGuard": "off", "gateWritesTests": "on"}, "shyamsivakumar/mac-ops", 10, 11, False,
        {"proof": "unreadable err", "proof_path": "evidence/MO-10/check-proof.md",
         "proof_state": "unreadable", "acceptance": ["first", "second"]},
        12462, "24817a6a350ece691965567be3f81114a78158766979960052c629b8513c2b37",
    ),
    (
        {"key": "MO", "merge": "manual"}, "shyamsivakumar/mac-ops", 10, 11, False,
        {"manual": True, "partial": True, "prompt": True, "json_verdict": True, "base": "release"},
        13305, "ec7bad3e413cb987886398fcca689bdb3be8729f80f033b110d84591ed2e5405",
    ),
    (
        {"key": "ASC"}, "ascend/service", 12, 13, False,
        {"ascend_override": True, "partial": True},
        11208, "db7baa1206ceedfe8f6773d7788e1535f76e4c913b506cf66a9bbf591ce32cfe",
    ),
    (
        {"key": "SRW"}, "shyamsivakumar/strategy-replay-workbench", 14, 15, True,
        {"partial": False, "fast_forward_main": True},
        11423, "0399af523fd59b4def65fba39e2d3d971ff128de608c8691eccdaf854cae5cc8",
    ),
    (
        {"key": "FIX"}, "shyamsivakumar/unlisted-repo", 16, 17, False,
        {"fast_forward_main": True, "partial": None},
        12772, "6111274a3ca3ab62eb94c65c5aec2ab7fcdcc56a76e9146b1b6b305b938c79bb",
    ),
    (
        {"key": "FIX"}, "shyamsivakumar/unlisted-repo", None, 18, False,
        {"fast_forward_main": False},
        10746, "ae487327f5b7d100d545cde2a8b7ae6778b7519361c49047b4dbce02eca88c08",
    ),
    (
        {"key": "MO"}, "shyamsivakumar/mac-ops", 19, 20, False,
        {"manual": True, "partial": False,
         "proof": "| unit | cmd | passed |", "proof_path": "evidence/MO-19/check-proof.md", "proof_state": "found"},
        12639, "d0a64bebaa3acbf17b3af567f618e9e70630dff76a138b996383db7d8eb62f73",
    ),
    (
        {"key": "FIX"}, "shyamsivakumar/unlisted-repo", 21, 22, False,
        {"partial": True, "fast_forward_main": False, "json_verdict": True, "acceptance": ["one"]},
        12631, "1f7010cb791d978cb665efd5e61e3beb137b4699f915911000327d891f05a573",
    ),
    (
        {"key": "DATA"}, "shyamsivakumar/data-ops-pipeline", 23, 24, False,
        {"partial": False, "prompt": True, "sizes": "Computed counts: 5 lines"},
        11292, "61c960ea438d61969f9824fb1ab6e72948b432ca699357b52b7ec1f6d181ff61",
    ),
    (
        {"key": "SRW"}, "shyamsivakumar/strategy-replay-workbench", 25, 26, True,
        {"partial": True, "fast_forward_main": False,
         "proof_path": "evidence/SRW-25/check-proof.md", "proof_state": "missing"},
        11469, "630afbf8819c15020de809f53a8bd066b2b55b6fda3ed41b4e872e21cc180bd8",
    ),
)


class CorePolicyGatePolicyBDelegationAndPurityProof(unittest.TestCase):
    def test_gate_policy_reexports_slice1b_and_deduplicates_ast(self) -> None:
        for name in IDENTICAL_CONSTANTS:
            with self.subTest(constant=name):
                self.assertIs(getattr(gate_policy, name), getattr(core_policy, name))

        self.assertIsInstance(gate_policy.LANE_REPOS, list)
        self.assertEqual(gate_policy.LANE_REPOS, list(core_policy.LANE_REPOS))
        self.assertEqual(core_policy.ANSWER_FORMAT, answer_format.ANSWER_FORMAT)
        self.assertEqual(gate_policy.ANSWER_FORMAT, core_policy.ANSWER_FORMAT)
        self.assertEqual(gate_policy.GATE_BAR, core_policy.GATE_BAR)
        self.assertIs(gate_bar.GATE_BAR, core_policy.GATE_BAR)

        for name in DIRECT_FUNCTIONS:
            with self.subTest(function=name):
                self.assertIs(getattr(gate_policy, name), getattr(core_policy, name))

        self.assertIs(gate_policy.verdict, core_policy.gate_verdict)
        self.assertIs(gate_policy.reply_verdict, core_policy.verdict)
        self.assertIs(gate_reply.verdict, core_policy.verdict)
        self.assertIsNot(core_policy.verdict, core_policy.gate_verdict)

        tree = ast.parse((ROOT / "coordinator/bin/gate_policy.py").read_text(encoding="utf-8"))
        local_defs = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        for absorbed in (*DIRECT_FUNCTIONS, "verdict"):
            self.assertNotIn(absorbed, local_defs, f"gate_policy.py must not locally define {absorbed}")

        self.assertIn("merge_mode", local_defs)
        self.assertEqual(len(local_defs["merge_mode"].body), 1)
        self.assertIsInstance(local_defs["merge_mode"].body[0], ast.Return)

        self.assertIn("build_gate_brief", local_defs)
        self.assertEqual(len(local_defs["build_gate_brief"].body), 2)
        self.assertIsInstance(local_defs["build_gate_brief"].body[0], ast.Import)
        self.assertIsInstance(local_defs["build_gate_brief"].body[1], ast.Return)

        for kept_io in ("merge_repos", "diff_files", "recorded_pass"):
            self.assertIn(kept_io, local_defs, f"gate_policy.py must keep IO helper {kept_io}")

        strings = [
            node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        ]
        for duplicated in (
            "Type: review gate",
            "Machine-readable verdict.",
            "The strict cap for `mac-ops`",
            "Do not merge, close or fast-forward main.",
            "This thread never merges this pull request later",
        ):
            self.assertFalse(
                any(duplicated in s for s in strings),
                f"gate_policy.py must not duplicate prompt literal {duplicated!r}",
            )

    def test_core_policy_purity_zero_backend_strings_and_design_matrix(self) -> None:
        source = (ROOT / "coordinator/bin/core_policy.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                if node.module:
                    imported.add(node.module.split(".")[0])
        forbidden = {
            "os", "pathlib", "subprocess", "socket", "urllib", "http", "shutil", "tempfile",
            "gate_policy", "gate_reply", "gate_bar", "answer_format", "proof_file", "journal",
            "core_gh", "core_store",
        }
        self.assertFalse(imported & forbidden, f"forbidden imports: {sorted(imported & forbidden)}")
        for name in sorted(imported):
            if name == "__future__":
                continue
            spec = importlib.util.find_spec(name)
            self.assertIsNotNone(spec)
            if spec and spec.origin and spec.origin not in ("built-in", "frozen"):
                origin = str(Path(spec.origin).resolve())
                self.assertFalse(origin.startswith(str(ROOT.resolve())), f"repo-local import: {name}")
                self.assertNotIn("site-packages", origin, f"third-party import: {name}")

        self.assertEqual(BACKEND_RE.findall(source), [], "core_policy.py must contain zero backend strings")

        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/bin/gate_policy.py"), Path("coordinator/bin/core_policy.py")),
            rows,
        )
        self.assertNotIn(
            "import coordinator/bin/gate_policy.py -> coordinator/bin/core_policy.py",
            design_matrix.violations(rows),
        )

    def test_package_script_and_source_file_loader_import_parity(self) -> None:
        base_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}

        script_probe = (
            "import core_policy, gate_policy; "
            f"names = {DIRECT_FUNCTIONS!r}; "
            "assert all(getattr(gate_policy, n) is getattr(core_policy, n) for n in names); "
            "assert gate_policy.verdict is core_policy.gate_verdict; "
            "assert gate_policy.gate_brief_prefix_sha() == core_policy.gate_brief_prefix_sha(); "
            "b = gate_policy.build_gate_brief({'key': 'MO'}, 'shyamsivakumar/mac-ops', 1, 2, 'b'*40, False); "
            "print(gate_policy.brief_merger(b), gate_policy.brief_base(b, 'b'*40))"
        )
        res_script = subprocess.run(
            [sys.executable, "-B", "-c", script_probe],
            cwd=BIN_DIR,
            env={**base_env, "PYTHONPATH": BIN_DIR},
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(res_script.returncode, 0, res_script.stderr)
        self.assertEqual(res_script.stdout.strip(), "lane-merges main")

        pkg_probe = (
            "from coordinator.bin import core_policy, gate_policy; "
            "assert gate_policy.verdict is core_policy.gate_verdict; "
            "assert gate_policy.brief_merger is core_policy.brief_merger; "
            "b = gate_policy.build_gate_brief({'key': 'FIX'}, 'shyamsivakumar/unlisted', 1, 2, 'b'*40, False); "
            "print(gate_policy.brief_merger(b), gate_policy.merge_mode('shyamsivakumar/unlisted', {}))"
        )
        res_pkg = subprocess.run(
            [sys.executable, "-B", "-c", pkg_probe],
            cwd=str(ROOT),
            env={**base_env, "PYTHONPATH": str(ROOT)},
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(res_pkg.returncode, 0, res_pkg.stderr)
        self.assertEqual(res_pkg.stdout.strip(), "launcher-merges reviewer")

        loader = importlib.machinery.SourceFileLoader(
            "gate_policy_slice1b_direct", str(ROOT / "coordinator/bin/gate_policy.py")
        )
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        self.assertEqual(mod.gate_brief_prefix_sha(True), core_policy.gate_brief_prefix_sha(True))
        brief = mod.build_gate_brief({"key": "MO"}, "shyamsivakumar/mac-ops", 5, 6, HEAD, False)
        self.assertEqual(mod.brief_base(brief, HEAD), "main")
        self.assertEqual(mod.brief_merger(brief), "lane-merges")

    def test_monkeypatch_seams_preserved_on_gate_policy(self) -> None:
        custom_repo = "shyamsivakumar/custom-lane-repo"
        self.assertEqual(gate_policy.merge_mode(custom_repo, {}), "reviewer")
        with patch.object(gate_policy, "MERGE_REPOS", [custom_repo]):
            self.assertEqual(gate_policy.merge_mode(custom_repo, {}), "lane")
            brief = gate_policy.build_gate_brief({"key": "CU"}, custom_repo, 1, 2, HEAD, False)
            self.assertEqual(gate_policy.brief_merger(brief), "lane-merges")
            self.assertNotIn("Merge owner: trusted launcher", brief)
        self.assertEqual(gate_policy.merge_mode(custom_repo, {}), "reviewer")

        with patch.object(gate_policy, "PERSONAL_OWNER", "other-owner"):
            self.assertEqual(gate_policy.merge_mode("shyamsivakumar/mac-ops", {}), "ascend")
        self.assertEqual(core_policy.PERSONAL_OWNER, "shyamsivakumar")

        import proof_file as bare_proof_file
        with patch.object(bare_proof_file, "section", return_value="CUSTOM PROOF SECTION") as patched_section:
            brief = gate_policy.build_gate_brief(
                {"key": "FIX"}, "shyamsivakumar/unlisted", 1, 2, HEAD, False, proof="ok", proof_path="p.md"
            )
            self.assertIn("CUSTOM PROOF SECTION", brief)
            patched_section.assert_called_once_with(bare_proof_file.FOUND, "ok", "p.md")


class CorePolicyGatePolicyBBehaviorAndParityProof(unittest.TestCase):
    def test_verdict_check_records_and_report_helpers(self) -> None:
        self.assertTrue(core_policy.check_records_required("shyamsivakumar/mac-ops", {}))
        self.assertFalse(core_policy.check_records_required("shyamsivakumar/mac-ops", {"checkCountGuard": "off"}))
        self.assertFalse(core_policy.check_records_required("shyamsivakumar/other", {}))

        self.assertTrue(core_policy.gate_writes_tests("shyamsivakumar/mac-ops", {"gateWritesTests": "on"}))
        self.assertFalse(core_policy.gate_writes_tests("shyamsivakumar/mac-ops", {}))
        self.assertFalse(core_policy.gate_writes_tests("shyamsivakumar/other", {"gateWritesTests": "on"}))

        good_pass = f"CHECK RECORD: {HEAD} unit-tests | passed\nCHECK: PASS {HEAD}\nVERDICT: PASS"
        no_record = f"CHECK: PASS {HEAD}\nVERDICT: PASS"
        fenced_record = f"```\nCHECK RECORD: {HEAD} unit-tests | passed\n```\nCHECK: PASS {HEAD}\nVERDICT: PASS"
        fail_reply = f"CHECK: FAIL {HEAD}\nVERDICT: FAIL"

        self.assertEqual(core_policy.gate_verdict(good_pass), "PASS")
        self.assertEqual(core_policy.gate_verdict(good_pass, HEAD), "PASS")
        self.assertEqual(core_policy.gate_verdict(good_pass, HEAD, check_names={"unit-tests"}), "PASS")
        self.assertIsNone(core_policy.gate_verdict(good_pass, HEAD, check_names={"other-check"}))
        self.assertIsNone(core_policy.gate_verdict(no_record, HEAD))
        self.assertIsNone(core_policy.gate_verdict(fenced_record, HEAD))
        self.assertEqual(core_policy.gate_verdict(fail_reply, HEAD), "FAIL")
        self.assertEqual(core_policy.verdict(no_record), "PASS")

        plain = "No JSON block here.\nVERDICT: FAIL"
        self.assertEqual(core_policy.report_for_builder(plain), plain)
        payload = json.dumps({
            "verdict": "FAIL",
            "findings": [{
                "id": "F1", "severity": "major", "bar_clause": "scope",
                "path": "a.py", "line": 7, "text": "broken", "fixed_when": "test passes",
            }],
        })
        with_json = f"Summary.\n```json\n{payload}\n```\nVERDICT: FAIL"
        rendered = core_policy.report_for_builder(with_json)
        self.assertIn("Findings from the verdict block:\n[major] a.py:7 broken (fixed when: test passes)", rendered)

        self.assertEqual(core_policy.brief_base(f"git diff origin/release/v2...{HEAD}", HEAD), "release/v2")
        self.assertIsNone(core_policy.brief_base(f"git diff origin/main...{'c' * 40}", HEAD))

        self.assertTrue(core_policy.has_shyam_review_label([{"name": "merge:shyam-review"}]))
        self.assertTrue(core_policy.has_shyam_review_label(["bug", "merge:shyam-review"]))
        self.assertFalse(core_policy.has_shyam_review_label([{"name": "bug"}]))
        self.assertFalse(core_policy.has_shyam_review_label(None))

    def test_merge_mode_prefix_sha_and_brief_merger_edge_cases(self) -> None:
        self.assertEqual(core_policy.merge_mode("ascend/repo", {"merge": "manual"}, ascend=True), "manual")
        self.assertEqual(core_policy.merge_mode("ascend/repo", {}, ascend=True, manual=True), "manual")
        self.assertEqual(core_policy.merge_mode("ascend/repo", {}), "ascend")
        self.assertEqual(core_policy.merge_mode("shyamsivakumar/data-ops-x", {}), "ascend")
        self.assertEqual(core_policy.merge_mode("shyamsivakumar/app", {"ascend": True}), "ascend")
        self.assertEqual(
            core_policy.merge_mode("shyamsivakumar/mac-ops", {}, merge_repos=("shyamsivakumar/mac-ops",)),
            "lane",
        )
        self.assertEqual(core_policy.merge_mode("shyamsivakumar/app", {}, merge_repos=()), "reviewer")

        for jv in (False, True):
            pref = core_policy.gate_brief_prefix(json_verdict=jv)
            self.assertEqual(
                core_policy.gate_brief_prefix_sha(json_verdict=jv),
                hashlib.sha256(pref.encode()).hexdigest(),
            )
        self.assertNotEqual(core_policy.gate_brief_prefix_sha(False), core_policy.gate_brief_prefix_sha(True))

        self.assertEqual(
            core_policy.brief_merger("note: trusted operator command is `gh pr merge 1`"),
            "reviewer-merges",
        )
        self.assertEqual(
            core_policy.brief_merger("If and only if CHECK and VERDICT are PASS on abc, run `gh pr merge 1`"),
            "reviewer-merges",
        )
        self.assertEqual(
            core_policy.brief_merger(core_policy.gate_brief_prefix(True) + "\n\nMerge owner: trusted launcher\nbody"),
            "launcher-merges",
        )
        self.assertEqual(core_policy.brief_merger("plain lane brief"), "lane-merges")

    def test_build_gate_brief_byte_parity_across_modes_and_options(self) -> None:
        self.assertEqual(len(GATE_BRIEF_REFERENCE_CASES), 12)
        for idx, (settings, repo, issue, number, publisher, kwargs, expected_len, expected_sha256) in enumerate(
            GATE_BRIEF_REFERENCE_CASES
        ):
            with self.subTest(case=idx, repo=repo):
                from_gate = gate_policy.build_gate_brief(settings, repo, issue, number, HEAD, publisher, **kwargs)
                from_core = core_policy.build_gate_brief(
                    settings, repo, issue, number, HEAD, publisher,
                    merge_repos=gate_policy.MERGE_REPOS,
                    **kwargs,
                )
                self.assertEqual(from_core, from_gate)
                gate_bytes = from_gate.encode("utf-8")
                core_bytes = from_core.encode("utf-8")
                self.assertEqual(len(gate_bytes), expected_len)
                self.assertEqual(hashlib.sha256(gate_bytes).hexdigest(), expected_sha256)
                self.assertEqual(hashlib.sha256(core_bytes).hexdigest(), expected_sha256)

        # Spot-check key branch outputs
        missing_mo = core_policy.build_gate_brief(
            {"key": "MO"}, "shyamsivakumar/mac-ops", 10, 11, HEAD, False,
            proof_path="evidence/MO-10/check-proof.md", proof_state="missing",
            merge_repos=gate_policy.MERGE_REPOS,
        )
        self.assertIn("The gate must retry.", missing_mo)
        self.assertIn(f"CHECK RECORD: {HEAD} <check name> | passed", missing_mo)

        found_mo = core_policy.build_gate_brief(
            {"key": "MO"}, "shyamsivakumar/mac-ops", 10, 11, HEAD, False,
            proof="| unit | py | passed |", proof_path="evidence/MO-10/check-proof.md",
            merge_repos=gate_policy.MERGE_REPOS,
        )
        self.assertIn("only adds or refreshes the proof file", found_mo)

        writes = core_policy.build_gate_brief(
            {"key": "MO", "gateWritesTests": "on"}, "shyamsivakumar/mac-ops", 10, 11, HEAD, False,
            merge_repos=gate_policy.MERGE_REPOS,
        )
        self.assertIn(core_policy.JSON_VERDICT_ASK, writes)
        self.assertIn("Add a `Failing test:` line to every Major finding", writes)

        manual_brief = core_policy.build_gate_brief(
            {"key": "MO"}, "shyamsivakumar/mac-ops", 10, 11, HEAD, False, manual=True,
        )
        self.assertIn(core_policy.manual_gate_ending(), manual_brief)

        no_issue = core_policy.build_gate_brief(
            {"key": "FIX"}, "shyamsivakumar/unlisted-repo", None, 18, HEAD, False,
        )
        self.assertIn("Merge owner: trusted launcher\n", no_issue)
        self.assertIn("No ticket is associated with this PR; close no issue.", no_issue)
        self.assertNotIn("Check every Acceptance item", no_issue)


if __name__ == "__main__":
    unittest.main()
