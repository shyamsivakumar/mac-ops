from __future__ import annotations

import ast
from contextlib import redirect_stderr
import hashlib
import importlib.machinery
import importlib.util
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

MIGRATED_CONSTANTS = ("JOB_KEY", "PROMOTION_DAYS", "HOLDBACK_PERCENT", "SETTLE_DAYS")
DELEGATED_FUNCTIONS: tuple[tuple[str, str], ...] = (
    ("_factors", "experiment_factors"),
    ("has_promotion", "has_promotion"),
    ("promotion_open", "promotion_open"),
    ("_bucket", "experiment_bucket"),
    ("parse_request_id", "parse_request_id"),
)
WRAPPED_DELEGATIONS: tuple[tuple[str, str], ...] = (
    ("_valid_experiments", "valid_experiments"),
    ("arm_for", "resolve_arm"),
)
FORBIDDEN_WRITERS = ("board_update", "route_update", "write_board", "migrate_stale")
BACKEND_WORD_RE = re.compile(r"(?i)\b(?:amp|t3|claude|codex|orb|pi)\b")
LOCAL_IO_FUNCTIONS = (
    "runner_port_enabled",
    "journal_dir",
    "journal_path",
    "installation_receipt",
    "installed_sha",
    "_note",
    "factory_experiments",
    "factory_state_dir",
    "factory_state",
    "treatment_names",
    "arms_for",
    "assigned_arm",
    "emit",
    "replay_spool",
    "record_decision",
    "latest_decision",
    "recent_rows",
    "open_attempt",
    "end_attempt",
    "emit_gap",
    "_record_inbox",
)


def _find_cluster_for_bucket(salt: str, predicate) -> str:
    for idx in range(10000):
        candidate = f"cluster-{idx}"
        if predicate(core_store.experiment_bucket(salt, candidate)):
            return candidate
    raise AssertionError(f"no cluster matched bucket predicate for salt={salt!r}")


class CoreStoreJournalADelegationAndPurityProof(unittest.TestCase):
    def test_journal_delegates_slice4a_to_core_store_without_local_defs(self) -> None:
        for const in MIGRATED_CONSTANTS:
            with self.subTest(constant=const):
                self.assertEqual(getattr(journal, const), getattr(core_store, const))
        self.assertIs(journal.JOB_KEY, core_store.JOB_KEY)

        for journal_name, store_name in DELEGATED_FUNCTIONS:
            with self.subTest(journal=journal_name, core_store=store_name):
                self.assertTrue(hasattr(core_store, store_name), f"core_store missing {store_name}")
                self.assertTrue(hasattr(journal, journal_name), f"journal missing {journal_name}")
                self.assertIs(getattr(journal, journal_name), getattr(core_store, store_name))

        tree = ast.parse((ROOT / "coordinator/bin/journal.py").read_text(encoding="utf-8"))
        local_defs = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        for journal_name, _ in DELEGATED_FUNCTIONS:
            self.assertNotIn(journal_name, local_defs, f"journal.py must not locally define {journal_name}")
        for kept in LOCAL_IO_FUNCTIONS:
            self.assertIn(kept, local_defs, f"journal.py must keep I/O or stateful function {kept}")

        for wrapper_name, store_name in WRAPPED_DELEGATIONS:
            with self.subTest(wrapper=wrapper_name, target=store_name):
                self.assertTrue(hasattr(core_store, store_name), f"core_store missing {store_name}")
                node = local_defs[wrapper_name]
                calls = [
                    ast.unparse(call.func)
                    for call in ast.walk(node)
                    if isinstance(call, ast.Call)
                ]
                self.assertIn(f"core_store.{store_name}", calls)

    def test_core_store_has_zero_forbidden_writers_or_backend_strings(self) -> None:
        src = (ROOT / "coordinator/bin/core_store.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        defined = {node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        for forbidden in FORBIDDEN_WRITERS:
            self.assertNotIn(forbidden, defined, f"core_store.py must not define {forbidden}")
            self.assertIsNone(re.search(rf"\b{forbidden}\b", src), f"core_store.py must not mention {forbidden}")

        self.assertIsNone(case_core_names_no_backend.BACKEND.search(src))
        self.assertIsNone(BACKEND_WORD_RE.search(src))

    def test_design_matrix_records_journal_to_core_store_without_violation(self) -> None:
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/journal.py")), 0)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_store.py")), 0)
        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/bin/journal.py"), Path("coordinator/bin/core_store.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/bin/journal.py -> coordinator/bin/core_store.py", findings)


class CoreStoreJournalAExperimentAndRequestProof(unittest.TestCase):
    def test_experiment_factors_and_valid_experiments_edge_cases(self) -> None:
        raw_names = ["alpha"]
        copy = core_store.experiment_factors({"name": "exp", "names": raw_names})
        self.assertEqual(copy, ["alpha"])
        self.assertIsNot(copy, raw_names)
        self.assertEqual(core_store.experiment_factors({"name": "exp", "names": []}), [])
        self.assertEqual(core_store.experiment_factors({"name": "exp", "names": "not-a-list"}), ["exp"])
        self.assertEqual(core_store.experiment_factors({"name": "exp"}), ["exp"])

        for bad_entries in (None, {}, "invalid", 42):
            with self.subTest(bad_entries=bad_entries):
                self.assertEqual(core_store.valid_experiments(bad_entries), ([], []))

        kept, notes = core_store.valid_experiments([
            "not-a-dict",
            {"name": "bad-side", "side": "other", "split": 50},
            {"name": "bool-split", "side": "builder", "split": True},
            {"name": "bundle", "side": "builder", "split": 50, "names": ["f1", "f2"]},
            {"name": "dup-factor", "side": "builder", "split": 50, "names": ["f1", "f1"]},
            {"name": "b1", "side": "builder", "split": 50, "names": ["f1"]},
            {"name": "b2", "side": "builder", "split": 25, "names": ["f1"]},
            {"name": "g-conflict", "side": "gate", "split": 50, "names": ["f2"]},
        ])
        self.assertEqual([item["name"] for item in kept], ["b1"])
        self.assertEqual(len(notes), 7)
        self.assertIn("experiment skipped", notes[0])
        self.assertIn("experiment skipped", notes[1])
        self.assertIn("experiment skipped", notes[2])
        self.assertIn("experiment bundle refused, it turns on 2 factors (f1, f2)", notes[3])
        self.assertIn("experiment dup-factor refused, it turns on 2 factors (f1, f1)", notes[4])
        self.assertIn("experiment b2 refused, b1 is already active on side builder", notes[5])
        self.assertIn("experiment g-conflict refused, b1 and g-conflict turn on 2 factors (f1, f2)", notes[6])

        # Same factor across builder and gate keeps both with zero notes.
        same_b = {"name": "b1", "side": "builder", "split": 50, "names": ["shared"]}
        same_g = {"name": "g1", "side": "gate", "split": 50, "names": ["shared"]}
        self.assertEqual(core_store.valid_experiments([same_b, same_g]), ([same_b, same_g], []))

        # journal._valid_experiments deduplicates repeated notes via journal._note.
        journal._NOTED.clear()
        err = StringIO()
        with redirect_stderr(err):
            res1 = journal._valid_experiments([{"name": "x", "side": "builder", "split": False}])
            res2 = journal._valid_experiments([{"name": "x", "side": "builder", "split": False}])
        self.assertEqual((res1, res2), ([], []))
        self.assertEqual(err.getvalue().count("experiment skipped"), 1)

    def test_promotion_bucketing_and_resolve_arm_paths(self) -> None:
        self.assertEqual(core_store.PROMOTION_DAYS, 14)
        self.assertEqual(core_store.HOLDBACK_PERCENT, 20)
        self.assertEqual(core_store.SETTLE_DAYS, 7)

        promoted_at = 1_700_000_000
        entry = {"state": "promoted", "promoted_at": promoted_at}
        self.assertTrue(core_store.has_promotion(entry))
        self.assertTrue(core_store.has_promotion({"state": "promoted", "promoted_at": float(promoted_at)}))
        for bad in (
            None,
            "promoted",
            {},
            {"state": "undone", "promoted_at": promoted_at},
            {"state": "promoted"},
            {"state": "promoted", "promoted_at": True},
            {"state": "promoted", "promoted_at": "1700000000"},
        ):
            with self.subTest(bad=bad):
                self.assertFalse(core_store.has_promotion(bad))
                self.assertFalse(core_store.promotion_open(bad, promoted_at))

        cutoff = promoted_at + core_store.PROMOTION_DAYS * 86400
        self.assertTrue(core_store.promotion_open(entry, cutoff - 1))
        self.assertFalse(core_store.promotion_open(entry, cutoff))

        exp_name = "exp-alpha"
        sample_bucket = core_store.experiment_bucket(exp_name, "cluster-root")
        expected_bucket = int(hashlib.sha256((exp_name + "cluster-root").encode()).hexdigest(), 16) % 100
        self.assertEqual(sample_bucket, expected_bucket)
        self.assertTrue(0 <= sample_bucket < 100)

        exp = {"name": exp_name, "side": "builder", "split": 50}
        self.assertEqual(core_store.resolve_arm("cluster-0", None, {}, promoted_at), "control")
        self.assertEqual(core_store.resolve_arm("cluster-0", {}, {}, promoted_at), "control")
        self.assertEqual(
            core_store.resolve_arm("cluster-0", {"name": exp_name, "side": "builder", "split": 100}, {exp_name: {"state": "undone"}}, promoted_at),
            "control",
        )

        # Promoted experiment: open window holds back < HOLDBACK_PERCENT, closed window promotes all.
        held_root = _find_cluster_for_bucket("holdback:" + exp_name, lambda b: b < core_store.HOLDBACK_PERCENT)
        free_root = _find_cluster_for_bucket("holdback:" + exp_name, lambda b: b >= core_store.HOLDBACK_PERCENT)
        promoted_state = {exp_name: entry}
        self.assertEqual(core_store.resolve_arm(held_root, exp, promoted_state, cutoff - 1), "control")
        self.assertEqual(core_store.resolve_arm(free_root, exp, promoted_state, cutoff - 1), "treatment")
        self.assertEqual(core_store.resolve_arm(held_root, exp, promoted_state, cutoff), "treatment")

        # Unpromoted experiment splits on experiment_bucket(name, cluster_root) < split.
        treat_root = _find_cluster_for_bucket(exp_name, lambda b: b < 50)
        ctrl_root = _find_cluster_for_bucket(exp_name, lambda b: b >= 50)
        self.assertEqual(core_store.resolve_arm(treat_root, exp, None, promoted_at), "treatment")
        self.assertEqual(core_store.resolve_arm(ctrl_root, exp, {}, promoted_at), "control")

        # journal.arm_for integrates factory_state(state_dir) + core_store.resolve_arm.
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "state.json").write_text(json.dumps(promoted_state), encoding="utf-8")
            self.assertEqual(journal.arm_for(held_root, exp, state_dir=tmp, now=cutoff - 1), "control")
            self.assertEqual(journal.arm_for(held_root, exp, state_dir=tmp, now=cutoff), "treatment")
            with patch.object(journal, "factory_state", side_effect=AssertionError("should not read state")):
                self.assertEqual(journal.arm_for(held_root, None, state_dir=tmp), "control")

    def test_job_key_and_parse_request_id_edge_cases(self) -> None:
        head = "a1b2c3d4" * 5
        for valid in (
            "ticket:owner/repo#1:a1",
            "ticket:owner/repo.name#42:a12:worker-1",
            f"gate:owner/repo#7:{head}",
            f"gate:owner/repo#7:{head}:runner-2",
        ):
            with self.subTest(valid_job_key=valid):
                self.assertIsNotNone(core_store.JOB_KEY.fullmatch(valid))
                self.assertIsNotNone(journal.JOB_KEY.fullmatch(valid))

        for invalid in (
            "ticket:owner/repo#0:a1",
            "ticket:owner/repo#1:a0",
            f"gate:owner/repo#7:{head[:-1]}",
            f"gate:owner/repo#7:{head.upper()}",
            "native-handle",
            "ticket:owner/rép#1:a1",
        ):
            with self.subTest(invalid_job_key=invalid):
                self.assertIsNone(core_store.JOB_KEY.fullmatch(invalid))

        self.assertEqual(
            core_store.parse_request_id("ticket:owner/repo#42:a3"),
            {"repo": "owner/repo", "ticket": 42, "pr": None, "head": None, "attempt": 3, "kind": "build", "data": {}},
        )
        self.assertEqual(
            core_store.parse_request_id(f"gate:owner/repo#7:{head}"),
            {"repo": "owner/repo", "ticket": None, "pr": 7, "head": head, "attempt": None, "kind": "gate", "data": {}},
        )
        self.assertEqual(
            core_store.parse_request_id(f"fix:owner/repo#7:{head}:retry:2"),
            {
                "repo": "owner/repo",
                "ticket": None,
                "pr": 7,
                "head": head,
                "attempt": None,
                "kind": "fix",
                "data": {"suffix": "retry:2"},
            },
        )
        self.assertEqual(
            core_store.parse_request_id(f"continue:owner/repo#7:{head}:step1"),
            {
                "repo": "owner/repo",
                "ticket": None,
                "pr": 7,
                "head": head,
                "attempt": None,
                "kind": "continue",
                "data": {"suffix": "step1"},
            },
        )
        self.assertEqual(
            core_store.parse_request_id("custom:owner/repo#9:a2"),
            {
                "repo": "owner/repo",
                "ticket": 9,
                "pr": None,
                "head": None,
                "attempt": 2,
                "kind": "build",
                "data": {"request": "custom:owner/repo#9:a2"},
            },
        )
        self.assertEqual(
            core_store.parse_request_id("adhoc-work:a4"),
            {
                "repo": None,
                "ticket": None,
                "pr": None,
                "head": None,
                "attempt": 4,
                "kind": "build",
                "data": {"request": "adhoc-work:a4"},
            },
        )
        self.assertEqual(
            core_store.parse_request_id("freeform-id"),
            {
                "repo": None,
                "ticket": None,
                "pr": None,
                "head": None,
                "attempt": None,
                "kind": "other",
                "data": {"request": "freeform-id"},
            },
        )
        empty = core_store.parse_request_id(None)
        self.assertEqual(
            empty,
            {"repo": None, "ticket": None, "pr": None, "head": None, "attempt": None, "kind": "other", "data": {}},
        )
        self.assertEqual(core_store.parse_request_id(""), empty)
        empty["data"]["mutated"] = True
        self.assertEqual(core_store.parse_request_id(None)["data"], {})


class CoreStoreJournalAImportModeProof(unittest.TestCase):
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

    def test_package_script_and_source_file_loader_import_parity(self) -> None:
        pairs = repr(DELEGATED_FUNCTIONS)
        pkg_out = self._run_probe(
            "from coordinator.bin import core_store, journal; "
            f"assert all(getattr(journal, a) is getattr(core_store, b) for a, b in {pairs}); "
            "assert journal.JOB_KEY is core_store.JOB_KEY; "
            "print(journal.parse_request_id('ticket:o/r#5:a2')['ticket'])",
            cwd=ROOT,
            pythonpath=str(ROOT),
        )
        self.assertEqual(pkg_out, "5")

        script_out = self._run_probe(
            "import core_store, journal; "
            f"assert all(getattr(journal, a) is getattr(core_store, b) for a, b in {pairs}); "
            "assert journal.JOB_KEY is core_store.JOB_KEY; "
            "print(journal.PROMOTION_DAYS)",
            cwd=Path(BIN_DIR),
            pythonpath=BIN_DIR,
        )
        self.assertEqual(script_out, "14")

        # SourceFileLoader from an unrelated cwd and clean PYTHONPATH exercises _BIN_DIR sys.path guard.
        journal_path = str(ROOT / "coordinator/bin/journal.py")
        with tempfile.TemporaryDirectory() as empty_cwd:
            loader_out = self._run_probe(
                "import importlib.machinery, importlib.util; "
                f"loader = importlib.machinery.SourceFileLoader('journal_slice4a_probe', {journal_path!r}); "
                "spec = importlib.util.spec_from_loader(loader.name, loader); "
                "mod = importlib.util.module_from_spec(spec); "
                "loader.exec_module(mod); "
                "import core_store; "
                f"assert all(getattr(mod, a) is getattr(core_store, b) for a, b in {pairs}); "
                "print(mod.parse_request_id('ticket:o/r#9:a1')['kind'])",
                cwd=Path(empty_cwd),
                pythonpath=None,
            )
        self.assertEqual(loader_out, "build")

        loader = importlib.machinery.SourceFileLoader("journal_slice4a_direct", journal_path)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        direct = importlib.util.module_from_spec(spec)
        loader.exec_module(direct)
        self.assertEqual(direct.parse_request_id("ticket:o/r#3:a1")["ticket"], 3)
        self.assertEqual(direct.HOLDBACK_PERCENT, core_store.HOLDBACK_PERCENT)


if __name__ == "__main__":
    unittest.main()
