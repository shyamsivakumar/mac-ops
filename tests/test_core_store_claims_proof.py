from __future__ import annotations

import ast
import importlib.machinery
import importlib.util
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

from coordinator.bin import claims, core_store  # noqa: E402
from scripts import design_matrix  # noqa: E402
from tests import case_core_names_no_backend  # noqa: E402

MIGRATED_CONSTANTS: tuple[tuple[str, str], ...] = (
    ("MERGED_EVENTS", "MERGED_EVENTS"),
    ("TERMINAL_STATUSES", "TERMINAL_STATUSES"),
    ("_OWNER_PR", "CLAIM_OWNER_PR"),
)
DELEGATED_FUNCTIONS: tuple[tuple[str, str], ...] = (
    ("_owner_pr", "claim_owner_pr"),
    ("_stale_reason", "claim_stale_reason"),
    ("_unreleased", "unreleased_claims"),
    ("matches", "claim_matches"),
    ("_entry", "claim_entry"),
    ("_overlap", "claim_overlap"),
    ("_narrowed", "narrow_claim_entries"),
)
WRAPPED_DELEGATIONS: tuple[tuple[str, str], ...] = (
    ("_board_rows", "valid_claim_row"),
    ("scope_paths", "claim_scope_paths"),
    ("claim", "find_claim_conflict"),
    ("renew", "find_claim_conflict"),
)
LOCAL_IO_FUNCTIONS = (
    "_board_rows",
    "_board",
    "audit",
    "live",
    "_append",
    "scope_paths",
    "claim",
    "_change",
    "release_for_thread",
    "handover",
    "renew",
    "stuck",
)
FORBIDDEN_WRITERS = ("board_update", "route_update", "write_board", "migrate_stale", "save_ledger")
BACKEND_WORD_RE = re.compile(r"(?i)\b(?:amp|t3|claude|codex|orb|pi)\b")


def _claim_row(
    repo: str = "o/r",
    ticket: int = 1,
    *,
    claim_id: str = "c1",
    action: str = "acquire",
    owner: str = "ticket:o/r#1:a1",
    files: list[str] | None = None,
    expires_at: float = 1_800_000_000.0,
    **extra: object,
) -> dict[str, object]:
    data: dict[str, object] = {
        "claim_id": claim_id,
        "action": action,
        "owner": owner,
        "files": ["src/a.py"] if files is None else files,
        "expires_at": expires_at,
        **extra,
    }
    return {"event": "claim", "repo": repo, "ticket": ticket, "data": data}


class CoreStoreClaimsDelegationAndPurityProof(unittest.TestCase):
    def test_claims_delegates_pure_helpers_to_core_store_without_local_defs(self) -> None:
        for claims_name, store_name in MIGRATED_CONSTANTS:
            with self.subTest(claims=claims_name, core_store=store_name):
                self.assertTrue(hasattr(core_store, store_name), f"core_store missing {store_name}")
                self.assertTrue(hasattr(claims, claims_name), f"claims missing {claims_name}")
                self.assertIs(getattr(claims, claims_name), getattr(core_store, store_name))

        for claims_name, store_name in DELEGATED_FUNCTIONS:
            with self.subTest(claims=claims_name, core_store=store_name):
                self.assertTrue(hasattr(core_store, store_name), f"core_store missing {store_name}")
                self.assertTrue(hasattr(claims, claims_name), f"claims missing {claims_name}")
                self.assertIs(getattr(claims, claims_name), getattr(core_store, store_name))

        tree = ast.parse((ROOT / "coordinator/bin/claims.py").read_text(encoding="utf-8"))
        local_defs = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        for claims_name, _ in DELEGATED_FUNCTIONS:
            self.assertNotIn(claims_name, local_defs, f"claims.py must not locally define {claims_name}")
        for kept in LOCAL_IO_FUNCTIONS:
            self.assertIn(kept, local_defs, f"claims.py must keep I/O or stateful function {kept}")

        for wrapper_name, store_name in WRAPPED_DELEGATIONS:
            with self.subTest(wrapper=wrapper_name, target=store_name):
                self.assertTrue(hasattr(core_store, store_name), f"core_store missing {store_name}")
                node = local_defs[wrapper_name]
                calls = [ast.unparse(call.func) for call in ast.walk(node) if isinstance(call, ast.Call)]
                self.assertIn(f"core_store.{store_name}", calls)

    def test_core_store_has_zero_forbidden_writers_subprocess_or_backend_strings(self) -> None:
        src = (ROOT / "coordinator/bin/core_store.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        defined = {node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        for forbidden in FORBIDDEN_WRITERS:
            self.assertNotIn(forbidden, defined, f"core_store.py must not define {forbidden}")
            self.assertIsNone(re.search(rf"\b{forbidden}\b", src), f"core_store.py must not mention {forbidden}")

        imports = {
            alias.name.split(".")[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        } | {
            (node.module or "").split(".")[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
        }
        self.assertNotIn("subprocess", imports)
        self.assertIsNone(case_core_names_no_backend.BACKEND.search(src))
        self.assertIsNone(BACKEND_WORD_RE.search(src))

    def test_design_matrix_records_claims_to_core_store_tier0_edge_cleanly(self) -> None:
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/claims.py")), 0)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_store.py")), 0)
        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/bin/claims.py"), Path("coordinator/bin/core_store.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/bin/claims.py -> coordinator/bin/core_store.py", findings)


class CoreStoreClaimsScopeAndOverlapProof(unittest.TestCase):
    def test_claim_matches_entry_overlap_and_narrow_edge_cases(self) -> None:
        self.assertTrue(core_store.claim_matches("src/a.py", "."))
        self.assertTrue(core_store.claim_matches("src/a.py", "src/a.py"))
        self.assertTrue(core_store.claim_matches("src/a.py", "src"))
        self.assertTrue(core_store.claim_matches("src/a.py", "src/"))
        self.assertFalse(core_store.claim_matches("src2/a.py", "src"))
        self.assertFalse(core_store.claim_matches("src", "src/a.py"))

        self.assertEqual(core_store.claim_entry("src/a.py"), ("src/a.py", frozenset()))
        self.assertEqual(core_store.claim_entry("src/a.py::"), ("src/a.py", frozenset()))
        self.assertEqual(
            core_store.claim_entry("src/a.py:: f1 , , f2 "),
            ("src/a.py", frozenset(("f1", "f2"))),
        )

        self.assertTrue(core_store.claim_overlap("src/a.py", "src/a.py"))
        self.assertTrue(core_store.claim_overlap("src/a.py", "src/a.py::fn"))
        self.assertTrue(core_store.claim_overlap("src/a.py::fn", "src"))
        self.assertTrue(core_store.claim_overlap("src/a.py::f1,f2", "src/a.py::f2,f3"))
        self.assertFalse(core_store.claim_overlap("src/a.py::f1", "src/a.py::f2"))
        self.assertFalse(core_store.claim_overlap("src/a.py", "src/b.py"))
        self.assertTrue(core_store.claim_overlap(".", "src/a.py::f1"))

        narrowed = core_store.narrow_claim_entries(["src/a.py", "src/a.py::f1", "src/a.py::f2", "src/b.py"])
        self.assertEqual(narrowed, {"src/a.py::f1", "src/a.py::f2", "src/b.py"})
        self.assertEqual(core_store.narrow_claim_entries(e for e in ("src/a.py", "src/b.py")), {"src/a.py", "src/b.py"})

    def test_claim_scope_paths_normalization_and_validation(self) -> None:
        self.assertEqual(
            core_store.claim_scope_paths(["./src/a.py", "src/areas/", "src/example/*.py", "Makefile"]),
            {"src/a.py", "src/areas", "src/example", "Makefile"},
        )
        self.assertEqual(core_store.claim_scope_paths(("src/ex?mple/*.py",)), {"src"})
        self.assertEqual(core_store.claim_scope_paths({"*.py"}), {"."})
        self.assertEqual(
            core_store.claim_scope_paths(["src/a.py", "./src/a.py:: zeta , alpha "]),
            {"src/a.py::alpha,zeta"},
        )
        self.assertEqual(
            claims.scope_paths(["./src/a.py", "src/a.py::b,a"]),
            {"src/a.py::a,b"},
        )

        invalid_inputs: tuple[object, ...] = (
            "src/a.py",
            None,
            42,
            ["/absolute.py"],
            ["../outside.py"],
            ["src/sub/.."],
            ["src/bad\0name.py"],
            ["."],
            ["./"],
            [""],
            [None],
        )
        for bad in invalid_inputs:
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, "paths relative"):
                    core_store.claim_scope_paths(bad)
                with self.assertRaisesRegex(claims.Refused, "paths relative"):
                    claims.scope_paths(bad)

    def test_owner_pr_staleness_validation_unreleased_and_conflict_matching(self) -> None:
        for prefix in ("check", "fix", "continue", "prereview-fix", "review", "prereview", "vote"):
            with self.subTest(prefix=prefix):
                self.assertEqual(core_store.claim_owner_pr(f"{prefix}:Owner/Repo#42:head", "owner/repo"), 42)
                self.assertEqual(core_store.claim_owner_pr(f"{prefix}:owner/repo#7 (coordq #1)", "owner/repo"), 7)
                self.assertEqual(core_store.claim_owner_pr(f"{prefix}:owner/repo#9", "owner/repo"), 9)
        self.assertIsNone(core_store.claim_owner_pr("fix:other/repo#42", "owner/repo"))
        self.assertIsNone(core_store.claim_owner_pr("ticket:owner/repo#42:a1", "owner/repo"))
        self.assertIsNone(core_store.claim_owner_pr(None, "owner/repo"))

        pr_row = _claim_row("o/r", 10, claim_id="c-pr", owner="fix:o/r#25:head", thread="th-1")
        self.assertEqual(
            core_store.claim_stale_reason(pr_row, {"c-pr": 5}, {"c-pr": 5}, {("o/r", 10): 6}, {}),
            "pr_merged",
        )
        self.assertEqual(
            core_store.claim_stale_reason(pr_row, {"c-pr": 5}, {"c-pr": 5}, {("o/r", 25): 6}, {}),
            "pr_merged",
        )
        self.assertIsNone(
            core_store.claim_stale_reason(pr_row, {"c-pr": 6}, {"c-pr": 6}, {("o/r", 25): 6}, {}),
        )
        self.assertEqual(
            core_store.claim_stale_reason(pr_row, {"c-pr": 5}, {"c-pr": 5}, {}, {"th-1": 7}),
            "thread_completed",
        )
        self.assertIsNone(
            core_store.claim_stale_reason(pr_row, {"c-pr": 5}, {"c-pr": 8}, {}, {"th-1": 7}),
        )
        ticket_row = _claim_row("o/r", 10, claim_id="c-t", owner="ticket:o/r#10:a1", thread="th-1")
        self.assertIsNone(
            core_store.claim_stale_reason(ticket_row, {"c-t": 5}, {"c-t": 5}, {}, {"th-1": 7}),
        )

        self.assertTrue(core_store.valid_claim_row(_claim_row()))
        self.assertTrue(core_store.valid_claim_row(_claim_row(action="stuck", reason="wait", hint="recheck")))
        for bad_row in (
            "not-a-mapping",
            {"repo": 1, "ticket": 1, "data": {}},
            {"repo": "o/r", "ticket": True, "data": {}},
            _claim_row(action="unknown"),
            _claim_row(files="src/a.py"),  # type: ignore[arg-type]
            _claim_row(files=[123]),  # type: ignore[list-item]
            _claim_row(expires_at=0),
            _claim_row(expires_at=float("inf")),
            _claim_row(expires_at=float("nan")),
            _claim_row(expires_at=True),  # type: ignore[arg-type]
            _claim_row(action="stuck", hint="only-hint"),
            _claim_row(action="stuck", hint=123, reason="bad-hint"),
        ):
            with self.subTest(bad_row=bad_row):
                self.assertFalse(core_store.valid_claim_row(bad_row))

        r1_acq = _claim_row("o/r", 1, claim_id="c1", action="acquire")
        r1_rel = _claim_row("o/r", 1, claim_id="c1", action="release")
        r1_new = _claim_row("o/r", 1, claim_id="c2", action="acquire")
        r2_acq = _claim_row("o/r", 2, claim_id="c3", action="acquire")
        r2_stuck = _claim_row("o/r", 2, claim_id="c3", action="stuck", reason="blocked", hint="wait")
        r3_acq = _claim_row("o/r", 3, claim_id="c4", action="acquire")
        r3_ho = _claim_row("o/r", 3, claim_id="c4", action="handover", owner="builder-2")
        held = core_store.unreleased_claims([r1_acq, r1_rel, r1_new, r2_acq, r2_stuck, r3_acq, r3_ho])
        self.assertEqual([r["data"]["claim_id"] for r in held], ["c2", "c4"])

        held_list = [
            _claim_row("o/r", 1, claim_id="c1", files=["src/a.py::f1"]),
            _claim_row("other/r", 2, claim_id="c2", files=["src/a.py"]),
        ]
        self.assertIsNone(core_store.find_claim_conflict(held_list, "o/r", 1, ["src/a.py"]))
        self.assertIsNone(core_store.find_claim_conflict(held_list, "o/r", 3, ["src/a.py::f2"]))
        conflict = core_store.find_claim_conflict(held_list, "o/r", 3, ["src/a.py::f1", "src/b.py"])
        self.assertIsNotNone(conflict)
        assert conflict is not None
        self.assertEqual((conflict[0], conflict[1]["ticket"]), ("src/a.py::f1", 1))

    def test_claims_monkeypatch_seams_and_renew_reacquire_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            jdir = Path(tmp) / "journal"
            now = 1_767_225_600.0
            with patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(jdir), "COORD_INBOX_HOOK": "off"}), \
                 patch.object(claims.time, "time", side_effect=lambda: now):
                first = claims.claim("o/r#1", ["src/a.py::f1"], "owner-1", 10, None)["data"]
                now += 20
                claims.claim("o/r#2", ["src/a.py::f1"], "owner-2", 60, None)
                with self.assertRaisesRegex(claims.NoLiveClaim, "expired; src/a.py::f1 held by owner-2"):
                    claims.renew(first["claim_id"], now + 60, reacquire=True)
                with patch.object(claims, "emit", return_value=None):
                    with self.assertRaisesRegex(claims.Refused, "cannot write claims journal"):
                        claims.claim("o/r#3", ["src/z.py"], "owner-3", 60, None)


class CoreStoreClaimsImportModeProof(unittest.TestCase):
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
        consts = repr(MIGRATED_CONSTANTS)

        pkg_out = self._run_probe(
            "from coordinator.bin import claims, core_store; "
            f"assert all(getattr(claims, a) is getattr(core_store, b) for a, b in {pairs}); "
            f"assert all(getattr(claims, a) is getattr(core_store, b) for a, b in {consts}); "
            "print(sorted(claims.scope_paths(['./src/a.py', 'src/a.py::f1'])))",
            cwd=ROOT,
            pythonpath=str(ROOT),
        )
        self.assertEqual(pkg_out, "['src/a.py::f1']")

        script_out = self._run_probe(
            "import claims, core_store; "
            f"assert all(getattr(claims, a) is getattr(core_store, b) for a, b in {pairs}); "
            f"assert all(getattr(claims, a) is getattr(core_store, b) for a, b in {consts}); "
            "print(claims.matches('src/a.py', 'src/'))",
            cwd=Path(BIN_DIR),
            pythonpath=BIN_DIR,
        )
        self.assertEqual(script_out, "True")

        claims_path = str(ROOT / "coordinator/bin/claims.py")
        with tempfile.TemporaryDirectory() as empty_cwd:
            loader_out = self._run_probe(
                "import importlib.machinery, importlib.util; "
                f"loader = importlib.machinery.SourceFileLoader('claims_p29c_probe', {claims_path!r}); "
                "spec = importlib.util.spec_from_loader(loader.name, loader); "
                "mod = importlib.util.module_from_spec(spec); "
                "loader.exec_module(mod); "
                "import core_store; "
                f"assert all(getattr(mod, a) is getattr(core_store, b) for a, b in {pairs}); "
                f"assert all(getattr(mod, a) is getattr(core_store, b) for a, b in {consts}); "
                "print(mod._overlap('src/a.py::f1', 'src/a.py::f2'))",
                cwd=Path(empty_cwd),
                pythonpath=None,
            )
        self.assertEqual(loader_out, "False")

        loader = importlib.machinery.SourceFileLoader("claims_p29c_direct", claims_path)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        direct = importlib.util.module_from_spec(spec)
        loader.exec_module(direct)
        self.assertEqual(direct.scope_paths(["src/x/*.py"]), {"src/x"})
        self.assertEqual(direct.MERGED_EVENTS, core_store.MERGED_EVENTS)
        self.assertIs(direct.MERGED_EVENTS, sys.modules["core_store"].MERGED_EVENTS)


if __name__ == "__main__":
    unittest.main()
