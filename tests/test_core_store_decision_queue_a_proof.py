from __future__ import annotations

import ast
import importlib.machinery
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN_DIR = str(ROOT / "coordinator/bin")
OVERNIGHT_DIR = str(ROOT / "coordinator/overnight")
for _dir in (str(ROOT), BIN_DIR, OVERNIGHT_DIR):
    if _dir not in sys.path:
        sys.path.insert(0, _dir)

from coordinator.bin import core_store, decision_queue  # noqa: E402
from scripts import design_matrix  # noqa: E402
from tests import case_core_names_no_backend  # noqa: E402

DELEGATED_CONSTANTS: tuple[tuple[str, str], ...] = (
    ("DEFAULT_QUEUE_PATH", "DEFAULT_DECISION_QUEUE_PATH"),
    ("IRREVERSIBLE", "DECISION_IRREVERSIBLE"),
    ("_ALIASES", "DECISION_CATEGORY_ALIASES"),
)
DELEGATED_FUNCTIONS: tuple[tuple[str, str], ...] = (
    ("queue_path", "decision_queue_path"),
    ("_nonempty", "nonempty_text"),
    ("_clean", "clean_decision_text"),
    ("_finite_pos", "is_positive_finite"),
    ("_fmt_utc", "format_decision_utc"),
    ("_is_fresh", "decision_is_fresh"),
    ("_parse_ts", "parse_decision_ts"),
    ("_validate", "validate_decision_item"),
    ("_sort_key", "decision_sort_key"),
)
SLICE_A_PURE_HELPERS: tuple[str, ...] = (
    "decision_queue_path",
    "clean_decision_text",
    "is_positive_finite",
    "format_decision_utc",
    "decision_is_fresh",
    "parse_decision_ts",
    "validate_decision_item",
    "parse_decision_queue",
    "decision_sort_key",
    "build_decision_fallback_card",
    "archived_decision_subjects",
    "dedup_decision_entry",
    "decision_choice_allowed",
    "decision_due_default",
    "pending_decision_rows",
    "format_decision_batch",
)
LOCAL_IO_AND_SHIM_FUNCTIONS: tuple[str, ...] = (
    "_log",
    "_now",
    "_emit_cleared",
    "_locked",
    "_load",
    "_save",
    "_fallback",
    "_record_default",
    "_archived_answers",
    "was_answered",
    "withdraw",
    "pending",
    "enqueue",
    "answer",
    "expire",
    "batch_message",
)
BACKEND_WORD_RE = re.compile(r"(?i)\b(?:amp|t3|claude|codex|orb|pi)\b")


class CoreStoreDecisionQueueADelegationAndPurityProof(unittest.TestCase):
    def test_decision_queue_delegates_constants_and_functions_without_local_defs(self) -> None:
        for dq_const, store_const in DELEGATED_CONSTANTS:
            with self.subTest(decision_queue=dq_const, core_store=store_const):
                self.assertTrue(hasattr(core_store, store_const), f"core_store missing {store_const}")
                self.assertEqual(getattr(decision_queue, dq_const), getattr(core_store, store_const))

        for dq_name, store_name in DELEGATED_FUNCTIONS:
            with self.subTest(decision_queue=dq_name, core_store=store_name):
                self.assertTrue(hasattr(core_store, store_name), f"core_store missing {store_name}")
                self.assertTrue(hasattr(decision_queue, dq_name), f"decision_queue missing {dq_name}")
                self.assertIs(getattr(decision_queue, dq_name), getattr(core_store, store_name))

        for helper in SLICE_A_PURE_HELPERS:
            with self.subTest(helper=helper):
                self.assertTrue(callable(getattr(core_store, helper, None)), f"core_store missing {helper}")

        tree = ast.parse((ROOT / "coordinator/bin/decision_queue.py").read_text(encoding="utf-8"))
        local_defs = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
        for dq_name, _ in DELEGATED_FUNCTIONS:
            self.assertNotIn(dq_name, local_defs, f"decision_queue.py must not locally define {dq_name}")
        for kept in LOCAL_IO_AND_SHIM_FUNCTIONS:
            self.assertIn(kept, local_defs, f"decision_queue.py must keep I/O or shim function {kept}")

    def test_core_store_has_zero_backend_names_or_design_matrix_writers(self) -> None:
        src = (ROOT / "coordinator/bin/core_store.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        defined = {node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        for method in design_matrix.WRITE_CALLS:
            with self.subTest(write_method=method):
                self.assertNotIn(method, src, f"core_store.py must not mention writer {method}")
                self.assertNotIn(method.split(".")[-1], defined, f"core_store.py must not define {method.split('.')[-1]}")
        self.assertIsNone(case_core_names_no_backend.BACKEND.search(src))
        self.assertIsNone(BACKEND_WORD_RE.search(src))

    def test_design_matrix_keeps_core_store_tier0_with_zero_writers(self) -> None:
        dq_path = Path("coordinator/bin/decision_queue.py")
        cs_path = Path("coordinator/bin/core_store.py")
        self.assertEqual(design_matrix.tier(dq_path), 4)
        self.assertEqual(design_matrix.tier(cs_path), 0)
        rows = design_matrix.measure()
        self.assertIn(("import", dq_path, cs_path), rows)
        self.assertEqual([r for r in rows if r[0] == "writer" and r[1] == cs_path], [])
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/bin/decision_queue.py -> coordinator/bin/core_store.py", findings)


class CoreStoreDecisionQueueAPureHelpersProof(unittest.TestCase):
    def test_path_clean_positive_finite_utc_and_freshness(self) -> None:
        self.assertEqual(core_store.decision_queue_path("/tmp/explicit.json"), "/tmp/explicit.json")
        self.assertEqual(core_store.decision_queue_path(Path("/tmp/path-obj.json")), "/tmp/path-obj.json")
        with patch.dict(os.environ, {"COORD_DECISION_QUEUE": "/tmp/env-dq.json"}, clear=False):
            self.assertEqual(core_store.decision_queue_path(), "/tmp/env-dq.json")
        with patch.dict(os.environ, {"COORD_DECISION_QUEUE": ""}, clear=False):
            self.assertEqual(
                core_store.decision_queue_path(),
                os.path.expanduser(core_store.DEFAULT_DECISION_QUEUE_PATH),
            )

        self.assertEqual(core_store.clean_decision_text("  hello\n\tworld  "), "hello world")
        self.assertTrue(core_store.is_positive_finite(1))
        self.assertTrue(core_store.is_positive_finite(0.5))
        for bad in (0, -1, True, False, None, "5", float("nan"), float("inf"), float("-inf")):
            with self.subTest(bad_pos=bad):
                self.assertFalse(core_store.is_positive_finite(bad))

        self.assertEqual(core_store.format_decision_utc(1700000000), "2023-11-14T22:13:20Z")
        self.assertEqual(core_store.format_decision_utc(0), "unknown")
        self.assertEqual(core_store.format_decision_utc(None), "unknown")

        self.assertFalse(core_store.decision_is_fresh(None, {"prior_ts": None}))
        self.assertFalse(core_store.decision_is_fresh({"ts": 10}, "not-a-dict"))
        self.assertTrue(core_store.decision_is_fresh({"ts": 10}, {"prior_ts": None}))
        self.assertFalse(core_store.decision_is_fresh({"ts": 10}, {"prior_ts": 10}))
        self.assertTrue(core_store.decision_is_fresh({"ts": 11}, {"prior_ts": 10}))

    def test_parse_decision_ts_and_validate_decision_item(self) -> None:
        self.assertEqual(core_store.parse_decision_ts(100), 100.0)
        self.assertEqual(core_store.parse_decision_ts("250.5"), 250.5)
        self.assertEqual(core_store.parse_decision_ts("2027-01-01T00:00:00Z"), 1798761600.0)
        self.assertEqual(core_store.parse_decision_ts("2027-01-01T00:00:00"), 1798761600.0)
        self.assertEqual(core_store.parse_decision_ts("2027-01-01T02:00:00+02:00"), 1798761600.0)
        for bad in (None, True, False, 0, -5, float("nan"), float("inf"), "", "  ", "nope", "1970-01-01T00:00:00Z"):
            with self.subTest(bad_ts=bad):
                with self.assertRaises(ValueError):
                    core_store.parse_decision_ts(bad)

        rec = core_store.validate_decision_item(
            {
                "id": "sub-1",
                "kind": "merge holds",
                "irreversible": True,
                "title": "  Merge PR #1?  ",
                "default": " hold ",
                "deadline": "2027-01-01T00:00:00Z",
                "group": "  Review  ",
                "options": (" merge ", "hold"),
            },
            1000.0,
        )
        self.assertEqual(
            rec,
            {
                "subject": "sub-1",
                "category": "merge_hold",
                "title": "Merge PR #1?",
                "default": "hold",
                "deadline": 1798761600.0,
                "enqueued_at": 1000.0,
                "prior_ts": None,
                "group": "Review",
                "options": ["merge", "hold"],
            },
        )
        for bad_item in (
            "not-dict",
            {"subject": "", "category": "spend", "default": "deny", "deadline": 10},
            {"subject": "a\x00b", "category": "spend", "default": "deny", "deadline": 10},
            {"subject": "s", "category": "spend", "irreversible": False, "default": "deny", "deadline": 10},
            {"subject": "s", "category": "reversible", "default": "deny", "deadline": 10},
            {"subject": "s", "category": "spend", "default": "  ", "deadline": 10},
            {"subject": "s", "category": "spend", "default": "deny", "deadline": 10, "title": 123},
            {"subject": "s", "category": "spend", "default": "deny", "deadline": 10, "options": "yes"},
            {"subject": "s", "category": "spend", "default": "deny", "deadline": 10, "options": ["ok", " "]},
        ):
            with self.subTest(bad_item=bad_item):
                with self.assertRaises(ValueError):
                    core_store.validate_decision_item(bad_item, 1000.0)

    def test_parse_queue_sort_fallback_archive_dedup_choice_due_and_batch(self) -> None:
        self.assertEqual(core_store.parse_decision_queue('{"items": {"a": {}}}'), {"items": {"a": {}}})
        for bad_json in ("{broken", "[]", "{}", '{"items": []}', '{"items": {"x": NaN}}', '{"items": {"x": Infinity}}'):
            with self.subTest(bad_json=bad_json):
                with self.assertRaises(ValueError):
                    core_store.parse_decision_queue(bad_json)

        self.assertEqual(core_store.decision_sort_key(("b", {"deadline": 50, "enqueued_at": 10})), (50.0, 10.0, "b"))
        self.assertEqual(core_store.decision_sort_key(("a", "bad")), (math.inf, 0.0, "a"))

        card = core_store.build_decision_fallback_card(
            {"subject": "s1", "category": "merge_hold", "title": "Line1\nLine2", "default": "hold", "deadline": 1700000000, "options": ["merge", "hold"]}
        )
        self.assertEqual(card["id"], "s1")
        self.assertEqual(card["group"], "merge_hold")
        self.assertEqual(card["title"], "Line1 Line2")
        self.assertIn("default=hold deadline=2023-11-14T22:13:20Z", card["why"])
        self.assertEqual(card["options"], [{"label": "merge"}, {"label": "hold"}])
        card_no_opts = core_store.build_decision_fallback_card(
            {"subject": "s2", "category": "spend", "group": "Budget", "title": "Spend?", "default": "deny", "deadline": 0, "options": []}
        )
        self.assertEqual(card_no_opts["group"], "Budget")
        self.assertNotIn("options", card_no_opts)
        self.assertIn("deadline=unknown", card_no_opts["why"])

        archived = core_store.archived_decision_subjects([
            "not json\n",
            json.dumps(["list"]) + "\n",
            json.dumps({"event": "decision_answered", "actor": "coordq", "item": "legacy-1"}) + "\n",
            json.dumps({"event": "decision_answered", "actor": "other", "item": "ignored-1"}) + "\n",
            json.dumps({"event": "decision", "data": {"subject": "dec-1", "answer": "yes", "by": "shyam", "source": "cli"}}) + "\n",
            json.dumps({"event": "decision", "data": {"subject": "incomplete", "answer": " ", "by": "shyam", "source": "cli"}}) + "\n",
        ])
        self.assertEqual(archived, {"legacy-1", "dec-1"})

        items: dict[str, object] = {"s1": {"subject": "s1", "title": "old"}, "bad": "corrupt"}
        self.assertIsNone(core_store.dedup_decision_entry(items, {"subject": "new", "title": "t"}))
        self.assertEqual(core_store.dedup_decision_entry(items, {"subject": "s1", "title": "new"}, once=False), ({"subject": "s1", "title": "old"}, False))
        self.assertEqual(core_store.dedup_decision_entry(items, {"subject": "s1", "title": "new"}, once=True), ({"subject": "s1", "title": "new"}, True))
        self.assertEqual(core_store.dedup_decision_entry(items, {"subject": "s1", "title": "new"}, once=True), ({"subject": "s1", "title": "new"}, False))
        with self.assertRaises(ValueError):
            core_store.dedup_decision_entry(items, {"subject": "bad", "title": "x"})

        entry = {"options": ["merge", "hold"], "deadline": 200.0, "default": " hold "}
        self.assertTrue(core_store.decision_choice_allowed(entry, "merge", 199.0))
        self.assertFalse(core_store.decision_choice_allowed(entry, "close", 199.0))
        self.assertFalse(core_store.decision_choice_allowed(entry, "merge", 200.0))
        self.assertFalse(core_store.decision_choice_allowed(entry, "  ", 199.0))
        self.assertTrue(core_store.decision_choice_allowed({"options": [], "deadline": 200.0}, "anything", 199.0))

        self.assertIsNone(core_store.decision_due_default(entry, 199.9))
        self.assertEqual(core_store.decision_due_default(entry, 200.0), "hold")
        self.assertIsNone(core_store.decision_due_default({"deadline": 200.0, "default": "  "}, 250.0))

        q_items = {
            "later": {"subject": "later", "category": "merge_hold", "title": "Later?", "default": "hold", "deadline": 1700003600, "enqueued_at": 1, "options": ["merge", "hold"]},
            "sooner": {"subject": "sooner", "category": "spend", "title": "Sooner?", "default": "deny", "deadline": 1700001800, "enqueued_at": 2, "options": []},
            "answered": {"subject": "answered", "category": "spend", "title": "Done?", "default": "deny", "deadline": 1700000100, "enqueued_at": 3, "prior_ts": 5},
            "corrupt": "skip-me",
        }
        rows = core_store.pending_decision_rows(q_items, lambda s: {"ts": 9} if s == "answered" else None)
        self.assertEqual([r["subject"] for r in rows], ["sooner", "later"])
        batch = core_store.format_decision_batch(rows)
        lines = batch.splitlines()
        self.assertEqual(lines[0], "Pending irreversible decisions (2):")
        self.assertIn("1. [spend] sooner", lines[1])
        self.assertNotIn("options:", lines[1])
        self.assertIn("2. [merge_hold] later", lines[2])
        self.assertIn("options: merge / hold", lines[2])
        self.assertEqual(core_store.format_decision_batch([]), "")


class CoreStoreDecisionQueueALockSaveAndImportParityProof(unittest.TestCase):
    def test_lock_and_save_delegate_to_core_store_with_exact_mode_and_formatting(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            qpath = Path(scratch) / "sub" / "decision-queue.json"
            with patch.object(core_store, "file_lock", wraps=core_store.file_lock) as lock_spy, \
                    patch.object(core_store, "atomic_write_json", wraps=core_store.atomic_write_json) as write_spy:
                with decision_queue._locked(str(qpath)):
                    decision_queue._save(str(qpath), {"items": {"b": 2, "a": 1}})
            lock_spy.assert_called_once_with(f"{qpath}.lock", mode=0o600)
            write_spy.assert_called_once_with(str(qpath), {"items": {"b": 2, "a": 1}}, indent=2, sort_keys=True)
            self.assertEqual(stat.S_IMODE(Path(f"{qpath}.lock").stat().st_mode), 0o600)
            self.assertEqual(qpath.read_text(encoding="utf-8"), json.dumps({"items": {"b": 2, "a": 1}}, indent=2, sort_keys=True))

    def _run_probe(self, code: str, *, cwd: Path, pythonpath: str) -> str:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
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

    def test_package_script_and_source_file_loader_import_parity(self) -> None:
        pairs = repr(DELEGATED_FUNCTIONS)
        pkg_out = self._run_probe(
            "from coordinator.bin import core_store, decision_queue; "
            f"assert all(getattr(decision_queue, a) is getattr(core_store, b) for a, b in {pairs}); "
            "print(decision_queue._fmt_utc(1700000000))",
            cwd=ROOT,
            pythonpath=str(ROOT),
        )
        self.assertEqual(pkg_out, "2023-11-14T22:13:20Z")

        script_out = self._run_probe(
            "import core_store, decision_queue; "
            f"assert all(getattr(decision_queue, a) is getattr(core_store, b) for a, b in {pairs}); "
            "print(decision_queue._clean('a  b'))",
            cwd=Path(BIN_DIR),
            pythonpath=BIN_DIR,
        )
        self.assertEqual(script_out, "a b")

        loader = importlib.machinery.SourceFileLoader(
            "decision_queue_slice_a_direct_proof",
            str(ROOT / "coordinator/bin/decision_queue.py"),
        )
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        direct = importlib.util.module_from_spec(spec)
        loader.exec_module(direct)
        self.assertEqual(direct.IRREVERSIBLE, core_store.DECISION_IRREVERSIBLE)
        self.assertEqual(direct._fmt_utc(1700000000), "2023-11-14T22:13:20Z")


if __name__ == "__main__":
    unittest.main()
