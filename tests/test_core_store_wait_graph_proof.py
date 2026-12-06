from __future__ import annotations

import ast
import datetime as dt
import importlib.machinery
import importlib.util
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN_DIR = str(ROOT / "coordinator/bin")
for _dir in (str(ROOT), BIN_DIR):
    if _dir not in sys.path:
        sys.path.insert(0, _dir)

from coordinator.bin import core_store, wait_graph  # noqa: E402
from scripts import design_matrix  # noqa: E402
from tests import case_core_names_no_backend  # noqa: E402

DELEGATED_FUNCTIONS: tuple[tuple[str, str], ...] = (
    ("build", "build_wait_graph"),
    ("cycles", "wait_graph_cycles"),
    ("blocked_edges", "wait_blocked_edges"),
    ("stack_edges", "wait_stack_edges"),
    ("claim_edges", "wait_claim_edges"),
)
WRAPPED_DELEGATIONS: tuple[tuple[str, str], ...] = (
    ("cell_edges", "wait_cell_edges"),
    ("tick", "pr_ticket_refs"),
    ("tick", "wait_waiting_issues"),
    ("tick", "wait_cycle_victim"),
)
LOCAL_IO_FUNCTIONS = ("cell_edges", "tick")
FORBIDDEN_WRITERS = tuple(
    method.rsplit(".", 1)[-1]
    for methods in design_matrix.WRITES.values()
    for method in methods.split()
    if method.rsplit(".", 1)[-1] not in ("save", "launch", "main")
)
BACKEND_WORD_RE = re.compile(r"(?i)\b(?:amp|t3|claude|codex|orb|pi)\b")
REPO = "owner/repo"


def _ticket_fixture() -> dict[str, object]:
    def blocker_sections(_cfg: object, body: str, names: tuple[str, ...]) -> list[str]:
        found: list[str] = []
        for name in names:
            marker = f"## {name}\n"
            if marker in body:
                part = body.split(marker, 1)[1].split("\n## ", 1)[0].strip()
                if part:
                    found.append(part)
        return found

    def ticket_scope(body: str) -> list[str]:
        if "## Scope\n" not in body:
            return []
        block = body.split("## Scope\n", 1)[1].split("\n## ", 1)[0]
        return [line.strip("- `") for line in block.splitlines() if line.strip().startswith("- ")]

    def iso_time(text: str | None) -> dt.datetime | None:
        if not text:
            return None
        return dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)

    return {
        "TITLE_KEY": re.compile(r"^([A-Za-z][A-Za-z0-9]*)-(\d+)\b"),
        "REPO_REF": re.compile(r"\b([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(\d+)\b"),
        "BARE_REF": re.compile(r"(?<![\w/#])#(\d+)\b"),
        "SECTION_NAME": "Blocked by",
        "HOLD_LABEL": "stage:hold",
        "blocker_sections": blocker_sections,
        "ticket_scope": ticket_scope,
        "iso_time": iso_time,
    }


def _issue(
    number: int,
    *,
    title: str | None = None,
    scope: tuple[str, ...] = (),
    blocked: str = "None",
    labels: tuple[str, ...] = ("stage:todo",),
    updated_at: str = "2026-12-03T18:59:00Z",
) -> dict[str, object]:
    scope_lines = "\n".join(f"- `{path}`" for path in scope)
    return {
        "state": "open",
        "number": number,
        "title": title or f"MO-{number} · Ticket {number}",
        "labels": [{"name": label} for label in labels],
        "updated_at": updated_at,
        "body": f"## Scope\n{scope_lines}\n\n## Blocked by\n{blocked}\n",
    }


def _claim(
    repo: str,
    ticket: int,
    *,
    claim_id: str,
    files: list[str],
    attempt: int = 1,
) -> dict[str, object]:
    return {
        "event": "claim",
        "repo": repo,
        "ticket": ticket,
        "data": {
            "claim_id": claim_id,
            "action": "acquire",
            "owner": f"ticket:{repo}#{ticket}:a{attempt}",
            "files": files,
            "expires_at": 1_800_000_000.0,
        },
    }


class CoreStoreWaitGraphDelegationAndPurityProof(unittest.TestCase):
    def test_wait_graph_delegates_pure_helpers_to_core_store(self) -> None:
        for wg_name, store_name in DELEGATED_FUNCTIONS:
            with self.subTest(wait_graph=wg_name, core_store=store_name):
                self.assertTrue(hasattr(core_store, store_name), f"core_store missing {store_name}")
                self.assertTrue(hasattr(wait_graph, wg_name), f"wait_graph missing {wg_name}")
                self.assertIs(getattr(wait_graph, wg_name), getattr(core_store, store_name))

        tree = ast.parse((ROOT / "coordinator/bin/wait_graph.py").read_text(encoding="utf-8"))
        local_defs = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        for wg_name, _ in DELEGATED_FUNCTIONS:
            self.assertNotIn(wg_name, local_defs, f"wait_graph.py must not locally define {wg_name}")
        for kept in LOCAL_IO_FUNCTIONS:
            self.assertIn(kept, local_defs, f"wait_graph.py must keep I/O wrapper {kept}")

        for wrapper_name, store_name in WRAPPED_DELEGATIONS:
            with self.subTest(wrapper=wrapper_name, target=store_name):
                self.assertTrue(hasattr(core_store, store_name), f"core_store missing {store_name}")
                calls = [
                    ast.unparse(call.func)
                    for call in ast.walk(local_defs[wrapper_name])
                    if isinstance(call, ast.Call)
                ]
                self.assertIn(f"core_store.{store_name}", calls)

        imported_modules = {
            alias.name.split(".")[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        } | {
            (node.module or "").split(".")[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module
        }
        self.assertNotIn("pr_refs", imported_modules)
        self.assertIn("core_store", imported_modules)

    def test_wait_graph_standalone_script_import_resolves_core_store(self) -> None:
        path = ROOT / "coordinator/bin/wait_graph.py"
        loader = importlib.machinery.SourceFileLoader("wait_graph_standalone_proof", str(path))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        self.assertEqual(module.build.__name__, "build_wait_graph")
        self.assertEqual(module.cycles.__name__, "wait_graph_cycles")
        self.assertEqual(module.blocked_edges.__name__, "wait_blocked_edges")
        self.assertEqual(module.stack_edges.__name__, "wait_stack_edges")
        self.assertEqual(module.claim_edges.__name__, "wait_claim_edges")

    def test_core_store_purity_and_design_matrix_edge(self) -> None:
        src = (ROOT / "coordinator/bin/core_store.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        defined = {node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        for forbidden in FORBIDDEN_WRITERS:
            self.assertNotIn(forbidden, defined)
            self.assertIsNone(re.search(rf"\b{forbidden}\b", src))

        imports = {
            alias.name.split(".")[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        } | {
            (node.module or "").split(".")[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module
        }
        self.assertNotIn("subprocess", imports)
        self.assertIsNone(case_core_names_no_backend.BACKEND.search(src))
        self.assertIsNone(BACKEND_WORD_RE.search(src))

        self.assertEqual(design_matrix.tier(Path("coordinator/bin/wait_graph.py")), 5)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_store.py")), 0)
        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/bin/wait_graph.py"), Path("coordinator/bin/core_store.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/bin/wait_graph.py -> coordinator/bin/core_store.py", findings)


class CoreStoreWaitGraphHelpersProof(unittest.TestCase):
    def test_build_wait_graph_and_cycles_cover_acyclic_disjoint_and_intersecting(self) -> None:
        acyclic = core_store.build_wait_graph([(1, 2)], [(2, 3)], [], [])
        self.assertEqual(acyclic, {"version": 1, "edges": {(1, 2), (2, 3)}})
        self.assertEqual(list(core_store.wait_graph_cycles(acyclic)), [])

        disjoint = core_store.build_wait_graph(
            ((1, 2) for _ in range(2)),
            [(2, 3), (9, 9)],
            [(3, 1), (2, 4)],
            [(4, 5), (5, 6), (6, 5)],
        )
        self.assertEqual(list(core_store.wait_graph_cycles(disjoint)), [(1, 2, 3), (5, 6), (9,)])

        intersecting = core_store.build_wait_graph([(1, 2)], [(2, 1)], [(2, 3), (2, 4)], [(3, 2)])
        self.assertEqual(list(core_store.wait_graph_cycles(intersecting)), [(1, 2, 3)])

    def test_wait_blocked_edges_resolves_qualified_bare_and_keyed_refs(self) -> None:
        ticket = _ticket_fixture()
        other = "other/lib"
        config = {"repos": {REPO: {"key": "MO"}, other: {"key": "OL"}}}
        issues = {
            (REPO, 1): _issue(1, blocked="None."),
            (REPO, 2): _issue(2, blocked="- `MO-3`\n- #4\n- OTHER/LIB#9\n- #999"),
            (REPO, 3): _issue(3, blocked="n/a"),
            (REPO, 4): _issue(4, blocked="-"),
            (other, 9): _issue(9, title="OL-9 · Lib", blocked="owner/repo#1"),
        }
        edges = list(core_store.wait_blocked_edges(ticket, config, issues))
        self.assertEqual(
            edges,
            [
                ((REPO, 2), (other, 9)),
                ((REPO, 2), (REPO, 4)),
                ((REPO, 2), (REPO, 3)),
                ((other, 9), (REPO, 1)),
            ],
        )

    def test_wait_stack_edges_uses_pr_refs_and_stack_prepared_rows(self) -> None:
        held = {
            (REPO, 1): _claim(REPO, 1, claim_id="c1", files=["a.py"], attempt=1),
            (REPO, 5): _claim(REPO, 5, claim_id="c5", files=["b.py"], attempt=2),
        }
        pulls = [
            {
                "number": 10, "title": "Refs #2", "body": None,
                "head": {"ref": "base", "repo": {"full_name": REPO}},
                "base": {"ref": "main"},
            },
            {
                "number": 11, "title": "Refs #3", "body": None,
                "head": {"ref": "child", "repo": {"full_name": REPO}},
                "base": {"ref": "base"},
            },
            {
                "number": 12, "title": "Refs #4, #6", "body": None,
                "head": {"ref": "multi", "repo": {"full_name": REPO}},
                "base": {"ref": "base"},
            },
            {
                "number": 13, "title": "Refs #7", "body": None,
                "head": {"ref": "fork-branch", "repo": {"full_name": "fork/repo"}},
                "base": {"ref": "base"},
            },
        ]
        rows = [
            {"event": "stack_prepared", "repo": REPO, "ticket": 1, "attempt": 1, "data": {"stackedOn": "10:deadbeef"}},
            {"event": "stack_prepared", "repo": REPO, "ticket": 5, "attempt": 1, "data": {"stackedOn": "10:deadbeef"}},
            {"event": "stack_prepared", "repo": REPO, "ticket": None, "attempt": 1, "data": {"stackedOn": "10:deadbeef"}},
        ]
        edges = list(core_store.wait_stack_edges(REPO, pulls, held, rows))
        self.assertEqual(edges, [((REPO, 3), (REPO, 2)), ((REPO, 1), (REPO, 2))])

    def test_wait_claim_edges_reuses_core_store_scope_and_overlap(self) -> None:
        ticket = _ticket_fixture()
        held = {
            (REPO, 1): _claim(REPO, 1, claim_id="c1", files=["src/shared.py::write,flush"]),
            ("other/repo", 2): _claim("other/repo", 2, claim_id="c2", files=["src/shared.py"]),
        }
        waiting = {
            (REPO, 3): _issue(3, scope=("src/shared.py::flush",)),
            (REPO, 4): _issue(4, scope=("src/shared.py::read",)),
            (REPO, 5): _issue(5, scope=("src/*.py",)),
        }
        self.assertEqual(
            list(core_store.wait_claim_edges(ticket, waiting, held)),
            [((REPO, 3), (REPO, 1)), ((REPO, 5), (REPO, 1))],
        )
        with self.assertRaises(ValueError):
            list(core_store.wait_claim_edges(ticket, {(REPO, 6): _issue(6, scope=("../escape.py",))}, held))

    def test_wait_cell_edges_and_wait_graph_wrapper_window_filtering(self) -> None:
        ticket = _ticket_fixture()
        updated_ts = dt.datetime(2026, 12, 3, 18, 59, 0, tzinfo=dt.timezone.utc).timestamp()
        held = {
            (REPO, 1): _claim(REPO, 1, claim_id="c1", files=["a.py"]),
            (REPO, 2): _claim(REPO, 2, claim_id="c2", files=["b.py"]),
        }
        acquired = {"c1": updated_ts + 2.0, "c2": updated_ts + 20.0}
        waiting = {
            (REPO, 3): _issue(3, updated_at="2026-12-03T18:59:00Z"),
            (REPO, 4): _issue(4, updated_at="2026-12-03T18:59:00Z"),
        }
        rows = [
            {
                "event": "start_deferred", "repo": REPO, "ticket": 3, "ts": updated_ts + 10.0,
                "data": {
                    "overlaps": [
                        {"ref": 1, "path": "coupled cell Gate x Dispatch"},
                        {"ref": 2, "path": "coupled cell Gate x Dispatch"},
                        {"ref": 1, "path": "src/plain.py"},
                    ]
                },
            },
            {
                "event": "start_deferred", "repo": REPO, "ticket": 4, "ts": updated_ts + 10.0,
                "data": {"overlaps": [{"ref": 1, "path": "coupled cell Gate x Dispatch"}]},
            },
            {"event": "ticket_started", "repo": REPO, "ticket": 4, "ts": updated_ts + 11.0, "data": {}},
        ]
        self.assertEqual(
            list(core_store.wait_cell_edges(ticket, waiting, held, acquired, rows, updated_ts + 50.0, 60.0)),
            [((REPO, 3), (REPO, 1))],
        )
        self.assertEqual(
            list(core_store.wait_cell_edges(ticket, waiting, held, acquired, rows, updated_ts + 100.0, 60.0)),
            [],
        )
        with patch.object(wait_graph.journal.time, "time", return_value=updated_ts + 50.0), \
                patch.object(wait_graph.journal, "SIDE_EFFECT_WINDOW", 60.0):
            self.assertEqual(
                list(wait_graph.cell_edges(ticket, waiting, held, acquired, rows)),
                [((REPO, 3), (REPO, 1))],
            )

    def test_wait_waiting_issues_and_wait_cycle_victim_selection(self) -> None:
        issues = {
            (REPO, 1): _issue(1, labels=("stage:todo",)),
            (REPO, 2): _issue(2, labels=("stage:todo", "stage:hold")),
            (REPO, 3): _issue(3, labels=("stage:in-progress",)),
            (REPO, 4): _issue(4, labels=("stage:todo",)),
        }
        waiting = core_store.wait_waiting_issues(issues, {(REPO, 4)}, "stage:hold")
        self.assertEqual(list(waiting.keys()), [(REPO, 1)])

        held = {
            (REPO, 1): _claim(REPO, 1, claim_id="c1", files=["a.py"]),
            (REPO, 2): _claim(REPO, 2, claim_id="c2", files=["b.py"]),
        }
        acquired = {"c1": 100.0, "c2": 200.0}
        group = ((REPO, 1), (REPO, 2), (REPO, 3))
        self.assertEqual(
            core_store.wait_cycle_victim(group, [((REPO, 3), (REPO, 1))], [((REPO, 1), (REPO, 2))], held, acquired),
            (REPO, 2),
        )
        self.assertEqual(
            core_store.wait_cycle_victim(
                group, [((REPO, 3), (REPO, 1))], [((REPO, 1), (REPO, 2))], held, {"c1": 100.0, "c2": 100.0}
            ),
            (REPO, 2),
        )
        self.assertIsNone(core_store.wait_cycle_victim(group, [], [], held, acquired))


if __name__ == "__main__":
    unittest.main()
