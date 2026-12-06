"""Proof tests for Stage 2 Wave 5 W5-3: auto_release Slice A consolidation into Tier-0 core_gh."""
from __future__ import annotations

import ast
import math
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coordinator.bin import auto_release, core_gh  # noqa: E402
from scripts import design_matrix, part_map_check  # noqa: E402
from tests import case_core_names_no_backend  # noqa: E402

AUTO_RELEASE_FILE = ROOT / "coordinator" / "bin" / "auto_release.py"
CORE_GH_FILE = ROOT / "coordinator" / "bin" / "core_gh.py"

H0 = "0" * 40
H1 = "a" * 40
H2 = "b" * 40
H3 = "c" * 40

CONSTANT_MAP = (
    ("REPO", "AUTO_RELEASE_REPO"),
    ("PROJECT", "AUTO_RELEASE_PROJECT"),
    ("SERVICE", "AUTO_RELEASE_SERVICE"),
    ("ENV_ID", "AUTO_RELEASE_ENV_ID"),
    ("BATCH_WINDOW", "AUTO_RELEASE_BATCH_WINDOW"),
    ("SHA_RE", "AUTO_RELEASE_SHA_RE"),
    ("TERMINAL_STATUSES", "AUTO_RELEASE_TERMINAL_STATUSES"),
    ("MAX_PREFLIGHT_RETRIES", "AUTO_RELEASE_MAX_PREFLIGHT_RETRIES"),
    ("RW_STATUS_CMD", "AUTO_RELEASE_RW_STATUS_CMD"),
    ("TERMINAL_DEPLOY_STATES", "AUTO_RELEASE_TERMINAL_DEPLOY_STATES"),
    ("IDLE_DEPLOY_STATES", "AUTO_RELEASE_IDLE_DEPLOY_STATES"),
)

DIRECT_FUNC_MAP = (
    ("_sha", "auto_release_sha"),
    ("_ts", "auto_release_ts"),
    ("_check_cmd", "auto_release_check_cmd"),
    ("plan", "auto_release_plan"),
    ("daily_metric", "auto_release_daily_metric"),
    ("_fmt", "auto_release_fmt"),
    ("format_dm", "auto_release_format_dm"),
    ("format_issue_table", "auto_release_format_issue_table"),
    ("_deploy_is_idle", "auto_release_deploy_is_idle"),
    ("_unrecovered", "auto_release_unrecovered"),
)

SLICE_A_CORE_FUNCS = tuple(dst for _, dst in DIRECT_FUNC_MAP) + ("auto_release_journal_state",)


class AutoReleaseSliceADelegationAndPurityProof(unittest.TestCase):
    def test_reexports_and_ast_deduplication(self) -> None:
        for ar_name, gh_name in CONSTANT_MAP:
            with self.subTest(constant=ar_name):
                self.assertIs(getattr(auto_release, ar_name), getattr(core_gh, gh_name))

        for ar_name, gh_name in DIRECT_FUNC_MAP:
            with self.subTest(func=ar_name):
                self.assertIs(getattr(auto_release, ar_name), getattr(core_gh, gh_name))

        tree = ast.parse(AUTO_RELEASE_FILE.read_text(encoding="utf-8"), filename=str(AUTO_RELEASE_FILE))
        local_defs = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        for ar_name, _ in DIRECT_FUNC_MAP:
            self.assertNotIn(ar_name, local_defs, f"auto_release.py must not locally define {ar_name}")

        self.assertIn("_journal_state", local_defs)
        jstate_node = local_defs["_journal_state"]
        self.assertEqual(len(jstate_node.body), 1)
        self.assertIsInstance(jstate_node.body[0], ast.Return)
        self.assertIn("core_gh.auto_release_journal_state", ast.unparse(jstate_node))

        # Runtime delegation check for _journal_state -> core_gh.auto_release_journal_state.
        all_rows = [{"event": "auto_release", "head": H1, "data": {"status": "passed"}}]
        recent = [{"event": "merged", "repo": core_gh.AUTO_RELEASE_REPO, "head": H2, "pr": 7, "ts": 1000.0}]
        with patch.object(auto_release, "_journal_rows", return_value=all_rows), \
                patch.object(auto_release.journal, "recent_rows", return_value=recent), \
                patch.object(core_gh, "auto_release_journal_state", wraps=core_gh.auto_release_journal_state) as spy:
            seen, non_main, merges, last_ok = auto_release._journal_state(2000.0, fallback_ts=500.0)
        spy.assert_called_once_with(all_rows, recent, 500.0)
        self.assertEqual((seen, non_main, last_ok), ({H1}, set(), H1))
        self.assertEqual(len(merges), 1)
        self.assertEqual(merges[0]["head"], H2)

    def test_core_gh_purity_no_backend_no_writers_and_design_matrix(self) -> None:
        source = CORE_GH_FILE.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(CORE_GH_FILE))

        # Zero backend names in core_gh.py and in diff vs origin/main.
        self.assertIsNone(case_core_names_no_backend.BACKEND.search(source))
        self.assertEqual(case_core_names_no_backend.added_backend_names(ROOT), [])

        # Exact design_matrix.WRITES check against core_gh.py source text and AST defs.
        writer_names = {
            method
            for methods in design_matrix.WRITES.values()
            for method in methods.split()
        }
        writer_bare = {name.rsplit(".", 1)[-1] for name in writer_names}
        state_files = set(design_matrix.WRITES.keys())
        ast_defs = {
            node.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.assertEqual(ast_defs & (writer_names | writer_bare), set())
        for token in sorted(writer_names | state_files):
            with self.subTest(writer_token=token):
                self.assertNotIn(token, source)

        # Every moved Slice A function in core_gh.py must be strictly pure (no I/O/network/lock/journal calls).
        top_funcs = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        forbidden_refs = {"open", "subprocess", "urllib", "fcntl", "os", "journal", "gh_gateway", "core_store"}
        for name in SLICE_A_CORE_FUNCS:
            self.assertIn(name, top_funcs, f"core_gh.py missing {name}")
            loaded_names = {
                n.id for n in ast.walk(top_funcs[name]) if isinstance(n, ast.Name)
            }
            self.assertEqual(
                loaded_names & forbidden_refs,
                set(),
                f"{name} must stay strictly pure, found {sorted(loaded_names & forbidden_refs)}",
            )

        # Tier & design_matrix check + part map check.
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_gh.py")), 0)
        self.assertGreater(
            design_matrix.tier(Path("coordinator/bin/auto_release.py")),
            design_matrix.tier(Path("coordinator/bin/core_gh.py")),
        )
        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/bin/auto_release.py"), Path("coordinator/bin/core_gh.py")),
            rows,
        )
        self.assertNotIn(
            ("import", Path("coordinator/bin/core_gh.py"), Path("coordinator/bin/auto_release.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertEqual(
            [item for item in findings if "core_gh.py" in item or "auto_release.py" in item],
            [],
        )
        self.assertEqual(part_map_check.main([]), 0)

    def test_import_modes_package_script_and_source_file_loader(self) -> None:
        base_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}

        def run_probe(code: str, pythonpath: Path | None) -> None:
            env = dict(base_env)
            if pythonpath is not None:
                env["PYTHONPATH"] = str(pythonpath)
            proc = subprocess.run(
                [sys.executable, "-B", "-c", code],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                check=False,
                timeout=20,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

        pairs = repr(DIRECT_FUNC_MAP)
        run_probe(
            "from coordinator.bin import auto_release, core_gh; "
            f"assert all(getattr(auto_release, a) is getattr(core_gh, b) for a, b in {pairs})",
            ROOT,
        )
        run_probe(
            "import auto_release, core_gh; "
            f"assert all(getattr(auto_release, a) is getattr(core_gh, b) for a, b in {pairs})",
            ROOT / "coordinator" / "bin",
        )
        ar_path = repr(str(AUTO_RELEASE_FILE))
        run_probe(
            "import sys; from importlib.machinery import SourceFileLoader; "
            "sys.path = [p for p in sys.path if not p.endswith('coordinator/bin')]; "
            f"mod = SourceFileLoader('auto_release_isolated', {ar_path}).load_module(); "
            "import core_gh; "
            f"assert all(getattr(mod, a) is getattr(core_gh, b) for a, b in {pairs})",
            None,
        )


class AutoReleaseSliceABehaviorProof(unittest.TestCase):
    def test_sha_and_ts_validation_and_edge_cases(self) -> None:
        self.assertEqual(core_gh.auto_release_sha(H1), H1)
        for bad_sha in ("", H1[:39], H1 + "0", H1.upper(), "g" * 40, None, 123):
            with self.subTest(bad_sha=bad_sha):
                with self.assertRaises(ValueError):
                    core_gh.auto_release_sha(bad_sha)

        self.assertEqual(core_gh.auto_release_ts(100), 100.0)
        self.assertEqual(core_gh.auto_release_ts(123.5), 123.5)
        z_ts = core_gh.auto_release_ts("2026-12-05T15:00:00Z")
        naive_ts = core_gh.auto_release_ts("  2026-12-05T15:00:00  ")
        offset_ts = core_gh.auto_release_ts("2026-12-05T17:00:00+02:00")
        self.assertEqual(z_ts, naive_ts)
        self.assertEqual(z_ts, offset_ts)
        for bad_ts in (True, False, math.nan, math.inf, -math.inf, "", "   ", "not-a-date", None, []):
            with self.subTest(bad_ts=bad_ts):
                with self.assertRaises(ValueError):
                    core_gh.auto_release_ts(bad_ts)

    def test_check_cmd_allowlist_and_rejections(self) -> None:
        self.assertEqual(core_gh.auto_release_check_cmd(("node", "sim/run.cjs")), ["node", "sim/run.cjs"])
        self.assertEqual(
            core_gh.auto_release_check_cmd(core_gh.AUTO_RELEASE_RW_STATUS_CMD),
            list(core_gh.AUTO_RELEASE_RW_STATUS_CMD),
        )
        valid_redeploy = [
            "railway", "redeploy", "--commit", H1,
            "--project", core_gh.AUTO_RELEASE_PROJECT,
            "--environment", core_gh.AUTO_RELEASE_ENV_ID,
            "--service", core_gh.AUTO_RELEASE_SERVICE,
            "--yes",
        ]
        self.assertEqual(core_gh.auto_release_check_cmd(valid_redeploy), valid_redeploy)
        for bad_cmd in (
            [],
            "railway redeploy",
            ["node", ""],
            ["node", 123],
            ["railway", "up"],
            ["railway", "redeploy", "--commit", H1[:8], *valid_redeploy[4:]],
            ["railway", "redeploy", "--commit", H1, "--project", "other", *valid_redeploy[6:]],
            [*valid_redeploy, "--extra"],
        ):
            with self.subTest(bad_cmd=bad_cmd):
                with self.assertRaises(ValueError):
                    core_gh.auto_release_check_cmd(bad_cmd)

    def test_plan_grouping_sorting_filtering_and_errors(self) -> None:
        merges = [
            {"pr": 20, "head": H2, "merged_at": 1600, "miss_at": 1700},  # boundary: 1600 - 1000 == 600 -> same batch
            {"pr": 10, "head": H1, "merged_at": 1000, "miss_at": 900},
            {"head": H3, "merged_at": 1601},  # > 600 -> next batch, no pr
            {"repo": "shyamsivakumar/mac-ops", "branch": "main", "pr": 1, "head": H0, "merged_at": 1000},
            {"repo": core_gh.AUTO_RELEASE_REPO, "branch": "dev", "pr": 2, "head": H0, "merged_at": 1000},
        ]
        batches = core_gh.auto_release_plan(merges)
        self.assertEqual(len(batches), 2)
        self.assertEqual(batches[0]["head"], H2)
        self.assertEqual(batches[0]["prs"], [10, 20])
        self.assertEqual(batches[0]["miss_at"], 900.0)
        self.assertEqual(batches[0]["miss_to_fix_s"], 700.0)
        self.assertEqual(batches[1]["head"], H3)
        self.assertEqual(batches[1]["prs"], [])
        self.assertIsNone(batches[1]["miss_at"])
        self.assertIsNone(batches[1]["miss_to_fix_s"])

        # Clamp miss_to_fix_s at 0.0 when miss_at > ended_at, and window=0 splits strictly greater timestamps.
        clamped = core_gh.auto_release_plan([{"head": H1, "merged_at": 100, "miss_at": 250}], window=0)
        self.assertEqual(clamped[0]["miss_to_fix_s"], 0.0)

        for bad_call in (
            lambda: core_gh.auto_release_plan("bad"),
            lambda: core_gh.auto_release_plan(b"bad"),
            lambda: core_gh.auto_release_plan({}),
            lambda: core_gh.auto_release_plan([], window=-1),
            lambda: core_gh.auto_release_plan([], window=True),
            lambda: core_gh.auto_release_plan([], window=math.nan),
            lambda: core_gh.auto_release_plan(["not-a-dict"]),
            lambda: core_gh.auto_release_plan([{"head": H1, "merged_at": 1, "pr": 0}]),
            lambda: core_gh.auto_release_plan([{"head": H1, "merged_at": 1, "pr": True}]),
            lambda: core_gh.auto_release_plan([{"head": "bad", "merged_at": 1}]),
        ):
            with self.assertRaises(ValueError):
                bad_call()

    def test_daily_metric_and_formatters(self) -> None:
        self.assertEqual(
            core_gh.auto_release_daily_metric([]),
            {"count": 0, "median_m": None, "mean_m": None, "max_m": None},
        )
        d1 = core_gh.auto_release_ts("2026-12-05T10:00:00Z")
        d2 = core_gh.auto_release_ts("2026-12-06T10:00:00Z")
        runs = [
            {"status": "passed", "miss_to_fix_s": 120.0, "released_at": d1},
            {"status": "passed", "miss_to_fix_s": 300.0, "released_at": d1 + 10},
            {"status": "passed", "miss_to_fix_s": 900.0, "released_at": d2},
            {"status": "passed", "miss_to_fix_s": -5.0, "released_at": d1},
            {"status": "gate_failed", "miss_to_fix_s": 60.0, "released_at": d1},
            "ignored",
        ]
        self.assertEqual(
            core_gh.auto_release_daily_metric(runs),
            {"count": 3, "median_m": 5.0, "mean_m": 7.3, "max_m": 15.0},
        )
        self.assertEqual(
            core_gh.auto_release_daily_metric(runs, day="2026-12-05"),
            {"count": 2, "median_m": 3.5, "mean_m": 3.5, "max_m": 5.0},
        )

        res_ok = {"head": H1, "status": "passed", "prs": [11, 12], "miss_to_fix_s": 90.0}
        self.assertEqual(core_gh.auto_release_fmt(res_ok), ([11, 12], "1.5m", "none"))
        self.assertEqual(
            core_gh.auto_release_format_dm(res_ok),
            f"alpha-agent auto-release PASSED head={H1[:8]} prs=#11,#12 failed=none rollback=none miss_to_fix=1.5m",
        )
        self.assertIn(f"| `{H1[:8]}` | #11, #12 | passed | - | none | 1.5m |", core_gh.auto_release_format_issue_table(res_ok))

        res_rb = {"head": H2, "status": "rolled_back", "rolled_back": True, "failed_stage": "canary"}
        self.assertEqual(core_gh.auto_release_fmt(res_rb), ((), "-", "ok"))
        self.assertIn("rollback=ok", core_gh.auto_release_format_dm(res_rb))

        res_rbf = {"head": H3, "status": "rollback_failed", "failed_stage": "watch\nline2"}
        self.assertEqual(core_gh.auto_release_fmt(res_rbf), ((), "-", "failed"))
        self.assertNotIn("\n", core_gh.auto_release_format_dm(res_rbf))

    def test_deploy_is_idle_matrix(self) -> None:
        for idle_val in (
            False,
            "idle",
            "  SUCCESS ",
            [{"status": "SUCCESS"}, {"status": "FAILED"}],
            {"active": False},
            {"status": "none"},
            {"active": False, "status": "idle", "deployments": [{"status": "REMOVED"}]},
        ):
            with self.subTest(idle=idle_val):
                self.assertTrue(core_gh.auto_release_deploy_is_idle(idle_val))

        for active_val in (
            True,
            "",
            "DEPLOYING",
            [],
            [{"status": "SUCCESS"}, {"status": "BUILDING"}],
            [{"id": "no-status"}],
            {},
            {"active": True},
            {"active": None},
            {"status": "DEPLOYING", "deployments": [{"status": "SUCCESS"}]},
            {"deployments": []},
            None,
            42,
        ):
            with self.subTest(active=active_val):
                self.assertFalse(core_gh.auto_release_deploy_is_idle(active_val))

    def test_unrecovered_and_journal_state_reducers(self) -> None:
        rows = [
            {"event": "auto_release_started", "head": H1, "data": {"previous_sha": H0}},
            {"event": "auto_release_verified", "head": H1},
            {"event": "auto_release_blocked", "head": H1, "data": {"dm_sent": True, "issue_error": "down"}},
            {"event": "auto_release_reconciled", "head": H1, "data": {
                "outcome": "passed", "report_pending": True, "report_id": "r1", "dm_sent": True, "issue_sent": False,
            }},
            {"event": "auto_release_started", "head": H2, "data": {"previous_sha": H1}},
            {"event": "auto_release_rollback_started", "head": H2, "data": {"previous_sha": H1}},
            {"event": "auto_release_verified", "head": H2},  # ignored because H2 is in rb_failed
            {"event": "auto_release_reported", "head": H1, "data": {"report_id": "r1", "issue_sent": True}},
        ]
        open_h, dm_done, issue_done, verified, rb_failed, rep_dm, rep_issue, pending = core_gh.auto_release_unrecovered(rows)
        self.assertEqual(open_h, {H2: H1})
        self.assertEqual((dm_done, issue_done), (set(), set()))  # cleared by second auto_release_started
        self.assertEqual((verified, rb_failed), (set(), {H2}))
        self.assertEqual((rep_dm, rep_issue), (set(), {H1}))
        self.assertEqual(pending, {})

        all_rows = [
            {"event": "auto_release", "head": "bad-sha", "data": {"status": "passed"}},
            {"event": "auto_release", "head": H0, "data": {"status": "passed"}},
            {"event": "auto_release_reconciled", "head": H1, "data": {"outcome": "rolled_back"}},
            {"event": "auto_release", "head": H2, "data": {"status": "gate_failed"}},
        ]
        recent_rows = [
            {"event": "auto_release_preflight_failed", "repo": core_gh.AUTO_RELEASE_REPO, "head": H3},
            {"event": "auto_release_preflight_failed", "repo": core_gh.AUTO_RELEASE_REPO, "head": H3},
            {"event": "auto_release_preflight_failed", "repo": core_gh.AUTO_RELEASE_REPO, "head": H3},
            {"event": "merged", "repo": core_gh.AUTO_RELEASE_REPO, "head": H2, "pr": 50,
             "data": {"landed_base": "main", "merge_commit": H1, "miss_at": 100.0}},
            {"event": "merged", "repo": core_gh.AUTO_RELEASE_REPO, "head": H3, "pr": 51,
             "data": {"landed_base": "feature"}},
            {"event": "merged", "repo": "shyamsivakumar/mac-ops", "head": H1, "pr": 52},
        ]
        seen, non_main, merges, last_ok = core_gh.auto_release_journal_state(all_rows, recent_rows, fallback_ts=999.0)
        self.assertEqual(seen, {H0, H1, H2, H3})
        self.assertEqual(last_ok, H0)  # rolled_back on H1 does not clobber last_ok
        self.assertEqual(non_main, {(51, H3)})
        self.assertEqual(
            merges,
            [{"repo": core_gh.AUTO_RELEASE_REPO, "branch": "main", "head": H1, "pr": 50, "merged_at": 999.0, "miss_at": 100.0}],
        )


if __name__ == "__main__":
    unittest.main()
