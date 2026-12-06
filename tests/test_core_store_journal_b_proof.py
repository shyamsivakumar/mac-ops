from __future__ import annotations

import ast
from contextlib import redirect_stderr
from io import StringIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN_DIR = str(ROOT / "coordinator/bin")
for _dir in (str(ROOT), BIN_DIR):
    if _dir not in sys.path:
        sys.path.insert(0, _dir)

from coordinator.bin import core_store, journal  # noqa: E402
from scripts import design_matrix  # noqa: E402
from tests import case_core_names_no_backend  # noqa: E402

DIRECT_ALIASES: tuple[tuple[str, str], ...] = (
    ("_nonempty_text", "nonempty_text"),
    ("_valid_subject", "valid_subject"),
    ("_valid_ts", "valid_ts"),
)
WRAPPED_DELEGATIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("treatment_names", ("treatment_matches",)),
    ("arms_for", ("stamp_experiment_arms",)),
    ("assigned_arm", ("find_assigned_arm",)),
    ("emit", ("build_journal_row", "has_merged_row")),
    ("record_decision", ("validate_decision",)),
    ("latest_decision", ("latest_decision_in_lines",)),
    ("recent_rows", ("parse_jsonl_rows",)),
    ("open_attempt", ("fold_open_attempt",)),
    ("emit_gap", ("gap_fields",)),
)
KEPT_LOCAL_DEFS = (
    "journal_dir",
    "journal_path",
    "_note",
    "factory_experiments",
    "factory_state",
    "emit",
    "replay_spool",
    "_decision_months",
    "record_decision",
    "latest_decision",
    "recent_rows",
    "open_attempt",
    "end_attempt",
    "emit_gap",
    "_record_inbox",
)
BACKEND_WORD_RE = re.compile(r"(?i)\b(?:amp|t3|claude|codex|orb|pi)\b")


class CoreStoreJournalBDelegationAndPurityProof(unittest.TestCase):
    def test_journal_delegates_slice4b_to_core_store(self) -> None:
        self.assertEqual(journal.VERSION, core_store.JOURNAL_VERSION)
        self.assertIs(journal.COMMON, core_store.JOURNAL_COMMON)

        for journal_name, store_name in DIRECT_ALIASES:
            with self.subTest(journal=journal_name, core_store=store_name):
                self.assertTrue(hasattr(core_store, store_name), f"core_store missing {store_name}")
                self.assertIs(getattr(journal, journal_name), getattr(core_store, store_name))

        tree = ast.parse((ROOT / "coordinator/bin/journal.py").read_text(encoding="utf-8"))
        local_defs = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        for journal_name, _ in DIRECT_ALIASES:
            self.assertNotIn(journal_name, local_defs, f"journal.py must not locally define {journal_name}")
        for kept in KEPT_LOCAL_DEFS:
            self.assertIn(kept, local_defs, f"journal.py must keep {kept}")

        for wrapper_name, store_names in WRAPPED_DELEGATIONS:
            with self.subTest(wrapper=wrapper_name, targets=store_names):
                node = local_defs[wrapper_name]
                calls = {ast.unparse(call.func) for call in ast.walk(node) if isinstance(call, ast.Call)}
                for store_name in store_names:
                    self.assertTrue(hasattr(core_store, store_name), f"core_store missing {store_name}")
                    self.assertIn(f"core_store.{store_name}", calls)

    def test_core_store_is_pure_stdlib_without_forbidden_names(self) -> None:
        src = (ROOT / "coordinator/bin/core_store.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        defined = {node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        for methods in design_matrix.WRITES.values():
            for method in methods.split():
                self.assertNotIn(method.split(".")[-1], defined, f"core_store.py must not define {method}")
                self.assertIsNone(re.search(rf"\b{re.escape(method)}\b", src), f"core_store.py must not mention {method}")

        self.assertIsNone(case_core_names_no_backend.BACKEND.search(src))
        self.assertIsNone(BACKEND_WORD_RE.search(src))

        stdlib = getattr(sys, "stdlib_module_names", None)
        if stdlib is not None:
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertIn(alias.name.split(".")[0], stdlib)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertIn(node.module.split(".")[0], stdlib)


class CoreStoreJournalBDecisionAndRowProof(unittest.TestCase):
    def test_text_subject_and_ts_validators(self) -> None:
        self.assertEqual(core_store.nonempty_text("  ok  "), "ok")
        for bad in ("", "   \t\n", None, 42, ["a"]):
            with self.subTest(bad_text=bad):
                self.assertIsNone(core_store.nonempty_text(bad))
                self.assertFalse(core_store.valid_subject(bad))

        self.assertTrue(core_store.valid_subject(" card"))
        self.assertTrue(core_store.valid_subject("card "))

        for good_ts in (0, -1, 10**18, -(10**18), 0.0, -0.0, 1_700_000_000.5, 1e300):
            with self.subTest(good_ts=good_ts):
                self.assertTrue(core_store.valid_ts(good_ts))
        for bad_ts in (True, False, 10**18 + 1, -(10**18 + 1), float("nan"), float("inf"), float("-inf"), "123", None):
            with self.subTest(bad_ts=bad_ts):
                self.assertFalse(core_store.valid_ts(bad_ts))

    def test_validate_decision_parse_row_and_latest_in_lines(self) -> None:
        vals, bad = core_store.validate_decision(" subj ", "  yes  ", " shyam ", " coordq ")
        self.assertEqual(bad, [])
        self.assertEqual(vals, {"subject": " subj ", "answer": "yes", "by": "shyam", "source": "coordq"})

        vals2, bad2 = core_store.validate_decision("   ", "", None, "  ")
        self.assertIsNone(vals2)
        self.assertEqual(bad2, ["subject", "answer", "by", "source"])

        good_row = {
            "event": "decision",
            "ts": 1234.5,
            "data": {"subject": "s1", "answer": " go ", "by": " shyam ", "source": " coordq "},
        }
        self.assertEqual(
            core_store.parse_decision_row(good_row, "s1"),
            {"subject": "s1", "answer": "go", "by": "shyam", "source": "coordq", "time": 1234.5, "ts": 1234.5},
        )
        for bad_row in (
            None,
            [],
            {"event": "other", "ts": 1, "data": {"subject": "s1", "answer": "go", "by": "a", "source": "b"}},
            {"event": "decision", "ts": True, "data": {"subject": "s1", "answer": "go", "by": "a", "source": "b"}},
            {"event": "decision", "ts": 1, "data": "not-dict"},
            {"event": "decision", "ts": 1, "data": {"subject": "s1 ", "answer": "go", "by": "a", "source": "b"}},
            {"event": "decision", "ts": 1, "data": {"subject": "s1", "answer": " ", "by": "a", "source": "b"}},
            {"event": "decision", "ts": 1, "data": {"subject": "s1", "answer": "go", "by": "", "source": "b"}},
            {"event": "decision", "ts": 1, "data": {"subject": "s1", "answer": "go", "by": "a", "source": None}},
        ):
            with self.subTest(bad_row=bad_row):
                self.assertIsNone(core_store.parse_decision_row(bad_row, "s1"))

        lines = (
            json.dumps({"event": "decision", "ts": 100, "data": {"subject": "s1", "answer": "first", "by": "u", "source": "cli"}}),
            json.dumps({"event": "decision", "ts": 200, "data": {"subject": "s1", "answer": "second", "by": "u", "source": "cli"}}),
            "not-json",
            '{"event":"decision","ts":NaN,"data":{"subject":"s1","answer":"bad","by":"u","source":"cli"}}',
            json.dumps({"event": "decision", "ts": 300, "data": {"subject": "s1", "answer": "  ", "by": "u", "source": "cli"}}),
            json.dumps({"event": "other", "ts": 400, "data": {"subject": "s1", "answer": "x", "by": "u", "source": "cli"}}),
        )
        got = core_store.latest_decision_in_lines(iter(lines), "s1")
        self.assertIsNotNone(got)
        assert got is not None
        self.assertEqual(got["answer"], "second")
        self.assertEqual(got["time"], 200)
        self.assertIsNone(core_store.latest_decision_in_lines(lines, "   "))

    def test_build_journal_row_and_has_merged_row(self) -> None:
        head = "a" * 40
        called = {"n": 0}

        def port_on() -> bool:
            called["n"] += 1
            return True

        row, line = core_store.build_journal_row(
            "assigned",
            "ticket",
            1000.0,
            {"repo": "o/r", "ticket": 7, "arm": "treatment", "data": {"k": 1, "override": "old"}, "override": "new"},
            runner_port=port_on,
            sha="deadbeef",
            manifest={"treatment": "m-t", "control": "m-c"},
            via_tick=True,
        )
        self.assertEqual(called["n"], 0)
        self.assertEqual(row["v"], 1)
        self.assertEqual(row["repo"], "o/r")
        self.assertEqual(row["ticket"], 7)
        self.assertIsNone(row["pr"])
        self.assertEqual(row["data"], {"k": 1, "override": "new", "sha": "deadbeef", "manifest": "m-t", "via_tick": True})
        self.assertTrue(line.endswith("\n"))
        self.assertEqual(json.loads(line), row)

        job_id = f"gate:o/r#7:{head}"
        job_row, _ = core_store.build_journal_row(
            "job_ended",
            "coordq",
            1001.0,
            {"thread": "th-1", "job_id": job_id},
            runner_port=port_on,
            sha=None,
            manifest={"control": "m-c"},
        )
        self.assertEqual(called["n"], 1)
        self.assertEqual(job_row["job"], job_id)
        self.assertIsNone(job_row["thread"])
        self.assertEqual(job_row["data"]["manifest"], "m-c")

        # Invalid job_id does not trigger runner_port.
        bad_job_row, _ = core_store.build_journal_row(
            "job_ended", "coordq", 1002.0, {"thread": "th-2", "job_id": "native"}, runner_port=port_on
        )
        self.assertEqual(called["n"], 1)
        self.assertNotIn("job", bad_job_row)
        self.assertEqual(bad_job_row["thread"], "th-2")

        raw_lines = [
            b"\xff\xfe",
            b"not-json",
            b'["list"]',
            json.dumps({"event": "launched", "repo": "o/r", "pr": 9}).encode(),
            json.dumps({"event": "merged", "repo": "o/r", "pr": 9}).encode(),
        ]
        self.assertTrue(core_store.has_merged_row(raw_lines, "o/r", 9))
        self.assertFalse(core_store.has_merged_row(raw_lines, "o/r", 10))
        self.assertFalse(core_store.has_merged_row(raw_lines, "o/other", 9))

    def test_experiments_assigned_arm_attempt_folding_jsonl_and_gap(self) -> None:
        exps = [
            {"name": "e-build", "side": "builder", "names": ["short_context"]},
            {"name": "e-gate", "side": "gate", "names": ["score2"]},
            {"name": "e-bad", "side": "gate", "names": "not-a-list"},
        ]
        self.assertTrue(core_store.treatment_matches(exps, "treatment", "builder", "short_context"))
        self.assertFalse(core_store.treatment_matches(exps, "control", "builder", "short_context"))
        self.assertFalse(core_store.treatment_matches(exps, "treatment", "gate", "not-a-list"))

        with patch.object(journal, "factory_experiments", side_effect=AssertionError("must short-circuit")):
            self.assertFalse(journal.treatment_names("control", "builder", "short_context"))

        stamped = core_store.stamp_experiment_arms(exps[:2], lambda e: "treatment" if e["side"] == "gate" else "control")
        self.assertEqual(
            stamped,
            {"arm": "control", "experiment": "e-build", "gate_arm": "treatment", "gate_experiment": "e-gate"},
        )

        # find_assigned_arm stops on latest match even if arm is None.
        arm_lines = [
            json.dumps({"event": "assigned", "repo": "o/r", "ticket": 5, "arm": "treatment", "data": {"gate_arm": "treatment"}}),
            "corrupt-json",
            json.dumps({"event": "assigned", "repo": "o/r", "ticket": 5, "arm": None, "data": "bad-data"}),
        ]
        self.assertEqual(core_store.find_assigned_arm(arm_lines, "o/r", 5), (True, None))
        self.assertEqual(core_store.find_assigned_arm(arm_lines, "o/r", 5, gate=True), (True, None))
        self.assertEqual(core_store.find_assigned_arm(arm_lines[:1], "o/r", 5, gate=True), (True, "treatment"))
        self.assertEqual(core_store.find_assigned_arm(arm_lines, "o/r", 99), (False, None))

        parsed = list(core_store.parse_jsonl_rows(["bad", '{"a":1}\n', b'{"b":2}\n', b"\xff\xfe"]))
        self.assertEqual(parsed, [{"a": 1}, {"b": 2}])

        rows = [
            "non-dict",
            {"event": "ticket_started", "repo": "o/r", "ticket": 7, "attempt": 1, "ts": 10},
            {"event": "ticket_started", "repo": "o/other", "ticket": 7, "attempt": 9, "ts": 11},
            {"event": "attempt_ended", "repo": "o/r", "ticket": "7", "attempt": 1, "ts": 12},
            {"event": "ticket_started", "repo": "o/r", "ticket": 7, "attempt": 2, "ts": 13},
        ]
        open_row = core_store.fold_open_attempt(rows, "o/r", 7)
        self.assertIsNotNone(open_row)
        assert open_row is not None
        self.assertEqual(open_row["attempt"], 2)
        self.assertIsNone(core_store.fold_open_attempt(rows + [{"event": "attempt_ended", "repo": "o/r", "ticket": 7}], "o/r", 7))

        self.assertEqual(
            core_store.gap_fields("42", "Missing Proof: PR-9!", ["logs", "board"]),
            {"ticket": 42, "card": "42", "missing": "Missing Proof: PR-9!", "looked": ["logs", "board"], "topic": "missing proof pr 9"},
        )
        self.assertEqual(
            core_store.gap_fields("card-abc", "No receipt", ["disk"], topic="custom"),
            {"ticket": None, "card": "card-abc", "missing": "No receipt", "looked": ["disk"], "topic": "custom"},
        )

    def test_journal_end_to_end_integration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = {"COORD_JOURNAL_DIR": tmp, "COORD_INBOX_HOOK": "off"}
            with patch.dict(os.environ, env, clear=False), \
                 patch.object(journal, "installation_receipt", return_value={"source_sha": "abc", "manifest": {"control": "m1"}}):
                err = StringIO()
                with redirect_stderr(err):
                    self.assertIsNone(journal.record_decision("  ", "yes", "u", "s"))
                self.assertIn("invalid subject", err.getvalue())

                rec = journal.record_decision("subj-b", " go ", " shyam ", " cli ")
                self.assertIsNotNone(rec)
                self.assertEqual(journal.latest_decision("subj-b")["answer"], "go")

                self.assertIsNotNone(journal.emit("merged", "lane", repo="o/r", pr=11))
                self.assertIsNone(journal.emit("merged", "lane", repo="o/r", pr=11))

                journal.emit_gap("lane", "19", "Need SHA-256!", ["journal"])
                journal.emit("ticket_started", "ticket", repo="o/r", ticket=19, attempt=1)
                self.assertEqual(journal.open_attempt("o/r", 19)["attempt"], 1)
                self.assertTrue(journal.end_attempt("o/r", 19, "completed"))
                self.assertIsNone(journal.open_attempt("o/r", 19))

                gaps = [r for r in journal.recent_rows() if r.get("event") == "gap"]
                self.assertEqual(len(gaps), 1)
                self.assertEqual(gaps[0]["ticket"], 19)
                self.assertEqual(gaps[0]["data"]["topic"], "need sha 256")

                exps = [{"name": "exp-b", "side": "builder", "split": 100, "names": ["short_context"]}]
                with patch.object(journal, "factory_experiments", return_value=exps), \
                     patch.object(journal, "arm_for", return_value="treatment"):
                    self.assertTrue(journal.treatment_names("treatment", "builder", "short_context"))
                    self.assertEqual(journal.arms_for("root"), {"arm": "treatment", "experiment": "exp-b"})
                    journal.emit("assigned", "ticket", repo="o/r", ticket=21, arm="treatment", gate_arm="control")
                    self.assertEqual(journal.assigned_arm("o/r", 21), "treatment")
                    self.assertEqual(journal.assigned_arm("o/r", 21, gate=True), "control")
                    journal.emit("assigned", "ticket", repo="o/r", ticket=21, arm=None)
                    self.assertIsNone(journal.assigned_arm("o/r", 21))


class CoreStoreJournalBImportModeProof(unittest.TestCase):
    def _run_probe(self, code: str, *, cwd: Path, pythonpath: str | None) -> str:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        if pythonpath is not None:
            env["PYTHONPATH"] = pythonpath
        proc = subprocess.run(
            [sys.executable, "-B", "-c", code],
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.strip()

    def test_package_script_and_source_file_loader_parity(self) -> None:
        pairs = repr(DIRECT_ALIASES)
        self.assertEqual(
            self._run_probe(
                "from coordinator.bin import core_store, journal; "
                f"assert all(getattr(journal, a) is getattr(core_store, b) for a, b in {pairs}); "
                "assert journal.COMMON is core_store.JOURNAL_COMMON; "
                "print(core_store.gap_fields('7', 'Bad SHA', [])['ticket'])",
                cwd=ROOT,
                pythonpath=str(ROOT),
            ),
            "7",
        )
        self.assertEqual(
            self._run_probe(
                "import core_store, journal; "
                f"assert all(getattr(journal, a) is getattr(core_store, b) for a, b in {pairs}); "
                "assert journal.VERSION == core_store.JOURNAL_VERSION; "
                "print(core_store.nonempty_text(' ok '))",
                cwd=Path(BIN_DIR),
                pythonpath=BIN_DIR,
            ),
            "ok",
        )
        journal_path = str(ROOT / "coordinator/bin/journal.py")
        with tempfile.TemporaryDirectory() as empty_cwd:
            self.assertEqual(
                self._run_probe(
                    "import importlib.machinery, importlib.util; "
                    f"loader = importlib.machinery.SourceFileLoader('journal_slice4b_probe', {journal_path!r}); "
                    "spec = importlib.util.spec_from_loader(loader.name, loader); "
                    "mod = importlib.util.module_from_spec(spec); "
                    "loader.exec_module(mod); "
                    "import core_store; "
                    f"assert all(getattr(mod, a) is getattr(core_store, b) for a, b in {pairs}); "
                    "print(core_store.valid_ts(100))",
                    cwd=Path(empty_cwd),
                    pythonpath=None,
                ),
                "True",
            )


if __name__ == "__main__":
    unittest.main()
