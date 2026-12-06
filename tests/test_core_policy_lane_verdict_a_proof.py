from __future__ import annotations

import ast
import importlib
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coordinator.bin import core_policy  # noqa: E402
from coordinator.overnight import lane_verdict  # noqa: E402
from scripts import design_matrix  # noqa: E402
from tests import case_core_names_no_backend  # noqa: E402

REPO = "shyamsivakumar/mac-ops"
HEAD = "a" * 40
BACKEND_WORDS = re.compile(r"(?i)\b(?:amp|t3|claude|codex|orb|pi|sqlite3?|t3_state_db|verdict_reviewer|threadId)\b")

IDENTICAL_CONSTANTS = (
    "FINDING",
    "END",
    "LOCATION",
    "LINK",
    "FINDING_PATH",
    "REFUSALS",
    "FINDING_EVENT",
    "LABEL_EVENT",
)
DIRECT_FUNCTIONS = (
    "classify_failure",
    "finding_class",
    "route_for",
    "failure_class",
)
KEPT_IO_ORCHESTRATION = (
    "scope_refused",
    "gatekeep_gave_up",
    "gate_in_flight",
    "size_exempt",
    "fail_size",
    "verdict_builder_models",
    "verdict_reviewer",
    "findings",
    "read_rows",
    "append_findings",
    "journal_verdict",
    "settle_read_gate",
    "gate_score_on",
    "second_pass",
    "vote_wait_start",
    "gate_verdict",
    "gate_split_decision",
)


def _json_report(verdict_value: str, findings: list[dict[str, object]], footer: str = "") -> str:
    body = f"```json\n{json.dumps({'verdict': verdict_value, 'findings': findings})}\n```"
    return f"{body}\n{footer}\nVERDICT: {verdict_value}" if footer else f"{body}\nVERDICT: {verdict_value}"


class CorePolicyLaneVerdictADelegationAndPurityProof(unittest.TestCase):
    def test_lane_verdict_delegates_slice6a_and_deduplicates_ast(self) -> None:
        for name in IDENTICAL_CONSTANTS:
            with self.subTest(constant=name):
                self.assertIs(getattr(lane_verdict, name), getattr(core_policy, name))

        self.assertIsInstance(core_policy.MODES, frozenset)
        self.assertIsInstance(lane_verdict.MODES, set)
        self.assertEqual(lane_verdict.MODES, set(core_policy.MODES))

        for name in DIRECT_FUNCTIONS:
            with self.subTest(function=name):
                self.assertIs(getattr(lane_verdict, name), getattr(core_policy, name))
        self.assertIs(lane_verdict.key, core_policy.finding_key)

        source = (ROOT / "coordinator/overnight/lane_verdict.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        local_defs = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        for absorbed in (*DIRECT_FUNCTIONS, "key"):
            self.assertNotIn(absorbed, local_defs, f"lane_verdict.py must not locally define {absorbed}")
        for kept in KEPT_IO_ORCHESTRATION:
            self.assertIn(kept, local_defs, f"lane_verdict.py must keep I/O or orchestration helper {kept}")

        top_imports = {
            alias.name
            for node in tree.body
            if isinstance(node, ast.Import)
            for alias in node.names
        }
        self.assertNotIn("gate_policy", top_imports)

        strings = [
            node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        ]
        for moved_literal in ("SIZE_CAP", "ROUND_CAP", "PROOF_RECEIPT", "POLICY_SCOPE", "LOGIC_STATE", "gate_finding"):
            self.assertNotIn(moved_literal, strings, f"lane_verdict.py must not duplicate {moved_literal!r}")

    def test_core_policy_purity_zero_backend_tokens_and_tier0(self) -> None:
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
            "os", "pathlib", "sqlite3", "subprocess", "fcntl", "urllib", "http", "socket",
            "lane_verdict", "lane_driver", "gate_policy", "journal", "proof_run",
        }
        self.assertFalse(imported & forbidden, f"forbidden imports: {sorted(imported & forbidden)}")
        coordinator_stems = {p.stem for p in (ROOT / "coordinator").rglob("*") if p.is_file()}
        self.assertFalse(imported & coordinator_stems, f"coordinator imports: {sorted(imported & coordinator_stems)}")

        self.assertIsNone(case_core_names_no_backend.BACKEND.search(source))
        self.assertIsNone(BACKEND_WORDS.search(source))
        self.assertEqual(design_matrix.TIER["core_policy"], 0)
        self.assertGreater(design_matrix.TIER["lane_verdict"], design_matrix.TIER["core_policy"])

    def test_import_modes_checkout_flat_and_source_file_loader(self) -> None:
        base_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}

        # 1. Checkout package import
        pkg_probe = (
            "from coordinator.bin import core_policy; "
            "from coordinator.overnight import lane_verdict; "
            "assert lane_verdict.classify_failure is core_policy.classify_failure; "
            "assert lane_verdict.key is core_policy.finding_key; "
            "print(lane_verdict.route_for('size'), lane_verdict.route_for('logic'))"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", pkg_probe],
            cwd=str(ROOT), env=base_env, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "recut today")

        # 2. Flat ~/.local/bin/-style directory (no coordinator/ parent tree)
        with tempfile.TemporaryDirectory() as tmp:
            flat = Path(tmp) / "bin"
            flat.mkdir()
            shutil.copy2(ROOT / "coordinator/bin/core_policy.py", flat / "core_policy.py")
            shutil.copy2(ROOT / "coordinator/overnight/lane_verdict.py", flat / "lane_verdict.py")
            (flat / "journal.py").write_text("def journal_dir(): return ''\ndef emit(*a, **kw): return True\n")
            flat_env = {**base_env, "PYTHONPATH": str(flat)}
            flat_probe = (
                "import core_policy, lane_verdict; "
                "assert lane_verdict.finding_class is core_policy.finding_class; "
                "assert lane_verdict.scope_refused('o/r', 1, 'a'*40, {'scopeHeads': {'gate:o/r#1:' + 'a'*40: {'refused': ['x']}}}); "
                "rows = list(lane_verdict.findings({'repo':'o/r','pr':1,'head':'a'*40,'thread':'t1','ticket':1,'ts':1.0,'data':{}}, "
                "'Major: a.py:1 bad\\nVERDICT: FAIL')); "
                "print(len(rows), lane_verdict.key(rows[0])[3], lane_verdict.route_for('size'))"
            )
            res = subprocess.run(
                [sys.executable, "-B", "-c", flat_probe],
                cwd=str(flat), env=flat_env, capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout.strip(), "1 1 recut")

        # 3. SourceFileLoader with clean sys.path (no coordinator/bin pre-added)
        lv_path = str(ROOT / "coordinator/overnight/lane_verdict.py")
        loader_probe = (
            "import importlib.machinery; "
            f"mod = importlib.machinery.SourceFileLoader('lv_isolated', {lv_path!r}).load_module(); "
            "assert mod.route_for('size') == 'recut'; "
            "assert mod.classify_failure('fails the same on origin/main', 'ok', {}) == 'environment'; "
            "assert mod.scope_refused('o/r', 2, 'b'*40, {'scopeHeads': {'gate:o/r#2:' + 'b'*40: {'refused': ['out']}}}); "
            "print('loader-ok')"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", loader_probe],
            cwd="/tmp", env=base_env, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "loader-ok")

    def test_lane_driver_rebound_shims_work_without_name_errors(self) -> None:
        overnight_dir = str(ROOT / "coordinator/overnight")
        if overnight_dir not in sys.path:
            sys.path.insert(0, overnight_dir)
        lane = importlib.import_module("lane_driver")
        self.assertEqual(lane.route_for("size"), "recut")
        self.assertEqual(lane.classify_failure("fails the same on origin/main", "ok", {}), "environment")
        self.assertEqual(lane.failure_class("Major: edits tests outside scope.\nVERDICT: FAIL", "ok", {}), "scope")

        with tempfile.TemporaryDirectory() as tmp:
            q_path = Path(tmp) / "queue.json"
            r_path = Path(tmp) / "receipts.json"
            q_path.write_text(json.dumps({
                "scopeHeads": {f"gate:{REPO}#9:{HEAD}": {"refused": ["x.py"]}},
                "gatedHeads": {f"gate:{REPO}#9:{HEAD}": {"givenUp": True}},
            }))
            r_path.write_text(json.dumps({
                "builder_model:th-1": " model-a ",
                "builder_models:th-1": [" model-a ", " ", "model-b"],
            }))
            snap = {"repos": {REPO: {"prs": [{"number": 9, "body": "Refs #50", "labels": []}],
                                     "issues": [{"number": 50, "labels": [{"name": "type:large"}]}]}}}
            with patch.multiple(lane, QUEUE=str(q_path), RECEIPTS=str(r_path), SNAPSHOT=snap):
                self.assertTrue(lane.scope_refused(REPO, 9, HEAD))
                self.assertTrue(lane.gatekeep_gave_up(REPO, 9, HEAD))
                self.assertEqual(lane.verdict_builder_models("th-1"), ("model-a", ["model-a", "model-b"]))
                self.assertTrue(lane.size_exempt(REPO, {"body": "Refs #50", "labels": []}))
                self.assertEqual(lane.fail_size(REPO, 9, HEAD, {}, "Major: over 150-line size cap.\nVERDICT: FAIL"), "ok")


class CorePolicyLaneVerdictABehaviorProof(unittest.TestCase):
    def test_queue_and_receipt_parsers(self) -> None:
        q = {
            "scopeHeads": {
                f"gate:{REPO}#1:{HEAD}": {"refused": ["a.py"]},
                f"gate:{REPO}#2:{HEAD}": {"refused": []},
                f"gate:{REPO}#3:{HEAD}": {"refused": "not-a-list"},
            },
            "gatedHeads": {
                f"gate:{REPO}#1:{HEAD}": {"givenUp": True},
                f"gate:{REPO}#2:{HEAD}": {"givenUp": False},
            },
        }
        self.assertTrue(core_policy.scope_refused_in_queue(REPO, 1, HEAD, q))
        self.assertFalse(core_policy.scope_refused_in_queue(REPO, 2, HEAD, q))
        self.assertFalse(core_policy.scope_refused_in_queue(REPO, 3, HEAD, q))
        self.assertFalse(core_policy.scope_refused_in_queue("", 1, HEAD, q))
        self.assertFalse(core_policy.scope_refused_in_queue(REPO, 1, "", q))
        self.assertFalse(core_policy.scope_refused_in_queue(REPO, 1, HEAD, "bad"))

        self.assertTrue(core_policy.gatekeep_gave_up_in_queue(REPO, 1, HEAD, q))
        self.assertFalse(core_policy.gatekeep_gave_up_in_queue(REPO, 2, HEAD, q))
        self.assertFalse(core_policy.gatekeep_gave_up_in_queue(REPO, 3, HEAD, None))

        self.assertEqual(core_policy.builder_models_from_receipts("bad", "h1"), (None, None))
        self.assertEqual(
            core_policy.builder_models_from_receipts({"builder_models:h1": [" m1 ", "", 9, "m2"]}, "h1"),
            ("m1", ["m1", "m2"]),
        )
        self.assertEqual(
            core_policy.builder_models_from_receipts({"builder_model:h1": " primary ", "builder_models:h1": ["m2"]}, "h1"),
            ("primary", ["m2"]),
        )
        self.assertEqual(core_policy.builder_models_from_receipts({}, "h1"), (None, None))

    def test_failure_classification_and_routing(self) -> None:
        major_report = _json_report("FAIL", [{"severity": "major", "path": "a.py", "line": 10, "text": "Drops state."}])
        minor_report = _json_report("FAIL", [{"severity": "minor", "path": "a.py", "line": 10, "text": "Nit."}])
        scope_report = _json_report("FAIL", [{"severity": "major", "path": "a.py", "line": 10,
                                              "text": "Change is outside this scope. Extra detail."}])
        size_report = _json_report("FAIL", [{"severity": "major", "path": "a.py", "line": 10,
                                             "text": "PR is over the cap at 200 code lines."}])
        proof_report = _json_report("FAIL", [{"severity": "major", "path": "a.py", "line": 10,
                                              "text": "Behavior claim is unproved on head."}])

        self.assertEqual(core_policy.classify_failure(major_report, "recut", {}), "size")
        self.assertEqual(core_policy.classify_failure("Fails the same on origin/main\nVERDICT: FAIL", "ok", {}), "environment")
        self.assertEqual(core_policy.classify_failure("Unstructured failure\nVERDICT: FAIL", "ok", {}), "logic")
        self.assertEqual(core_policy.classify_failure(minor_report, "ok", {}), "minor_only")
        self.assertEqual(core_policy.classify_failure(major_report, "ok", {"a.py": {10}}), "moved_bar")
        self.assertEqual(core_policy.classify_failure(major_report, "ok", {"a.py": {11}}), "logic")

        self.assertEqual(core_policy.finding_class(scope_report), "scope")
        self.assertEqual(core_policy.finding_class(size_report), "size")
        self.assertEqual(core_policy.finding_class(proof_report), "proof")
        self.assertEqual(core_policy.finding_class(major_report), "logic")
        self.assertIsNone(core_policy.finding_class(minor_report))
        self.assertEqual(core_policy.finding_class("Major: missing receipt for check.\n\nVERDICT: FAIL"), "proof")

        self.assertEqual(core_policy.failure_class(scope_report, "ok", {}), "scope")
        self.assertEqual(core_policy.failure_class(major_report, "recut", {}), "size")
        self.assertEqual(core_policy.failure_class(major_report, "ok", {"a.py": {10}}), "moved_bar")
        self.assertEqual(core_policy.route_for("size"), "recut")
        for other in ("logic", "scope", "proof", "environment", "moved_bar", "minor_only", None):
            self.assertEqual(core_policy.route_for(other), "today")

    def test_extract_findings_structured_prose_refusals_fallback_and_test_runner(self) -> None:
        source = {"repo": REPO, "pr": 7, "head": HEAD, "thread": "gate-1", "ticket": 99,
                  "ts": 1700000000.0, "data": {"builder_model": "model-x", "class": "logic"}}
        structured = _json_report("FAIL", [
            {"severity": "major", "path": "src/a.py", "line": 12,
             "text": "Change is over the size cap in [src/a.py:12](https://example.test/a) and touches src/b.py.",
             "failing_test": {"path": "tests/test_x.py", "command": "python3 -m unittest tests.test_x", "content": ""}},
            {"severity": "major", "path": "n/a", "line": None,
             "text": "Proof receipt is stale for this head.",
             "failing_test": "none (requires external host)"},
            {"severity": "minor", "path": "docs/readme.md", "line": 3, "text": "Typo in docs/readme.md."},
        ])
        calls: list[tuple[object, object]] = []

        def fake_runner(head: object, attachment: object) -> dict[str, object]:
            calls.append((head, attachment))
            return {"state": "red", "output": "AssertionError"}

        rows = list(core_policy.extract_findings(source, structured, at_verdict=True, test_runner=fake_runner))
        self.assertEqual(len(rows), 3)
        self.assertEqual(calls, [(HEAD, {"path": "tests/test_x.py", "command": "python3 -m unittest tests.test_x", "content": ""})])
        self.assertEqual(rows[0]["mode"], "SIZE_CAP")
        self.assertEqual(rows[0]["paths"], ["src/a.py", "src/b.py"])
        self.assertEqual(rows[0]["test_result"], {"state": "red", "output": "AssertionError"})
        self.assertEqual(rows[1]["mode"], "PROOF_RECEIPT")
        self.assertEqual(rows[1]["paths"], [])
        self.assertEqual(rows[1]["test_result"], {"state": "none", "output": "none (requires external host)"})
        self.assertEqual(rows[2]["mode"], "unlabeled")
        self.assertNotIn("test_result", rows[2])
        self.assertEqual(core_policy.finding_key(rows[0]), (REPO, 7, HEAD, 1))
        self.assertEqual(core_policy.finding_key({"repo": REPO, "pr": 7, "head": HEAD, "data": {"finding_index": 2}}),
                         (REPO, 7, HEAD, 2))

        prose = ("Major: [coordinator/bin/coordq:10](/abs/coordinator/bin/coordq:10) is outside the ticket's scope.\n\n"
                 "See docs/recovery.md for details.\nCHECK: FAIL " + HEAD + "\nVERDICT: FAIL")
        prose_rows = list(core_policy.extract_findings(source, prose))
        self.assertEqual(len(prose_rows), 1)
        self.assertEqual(prose_rows[0]["mode"], "POLICY_SCOPE")
        self.assertEqual(prose_rows[0]["paths"], ["coordinator/bin/coordq", "docs/recovery.md"])
        self.assertEqual(prose_rows[0]["fingerprint"], "is outside the ticket s scope")

        # PASS report produces nothing unless at_verdict=True fallback
        self.assertEqual(list(core_policy.extract_findings(source, "VERDICT: PASS")), [])
        fallback = list(core_policy.extract_findings(source, "```json\n{broken}\n```\nVERDICT: FAIL", at_verdict=True))
        self.assertEqual(len(fallback), 1)
        self.assertIsNone(fallback[0]["severity"])
        self.assertEqual(fallback[0]["mode"], "unparsed")


if __name__ == "__main__":
    unittest.main()
