from __future__ import annotations

import ast
import contextlib
import datetime as dt
import importlib.machinery
import importlib.util
import io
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
OVERNIGHT_DIR = str(ROOT / "coordinator/overnight")
for _dir in (str(ROOT), BIN_DIR, OVERNIGHT_DIR):
    if _dir not in sys.path:
        sys.path.insert(0, _dir)

from coordinator.bin import core_store  # noqa: E402
from coordinator.overnight import alarms  # noqa: E402
from scripts import design_matrix  # noqa: E402
from tests import case_core_names_no_backend  # noqa: E402

DELEGATED_CONSTANTS: tuple[tuple[str, str], ...] = (
    ("STATE_KEY", "ALARM_STATE_KEY"),
    ("OWNER_SESSION", "ALARM_OWNER_SESSION"),
    ("OWNER_IDS", "ALARM_OWNER_IDS"),
    ("PRODUCER_OWNED", "ALARM_PRODUCER_OWNED"),
    ("USAGE", "ALARM_USAGE"),
)
DELEGATED_FUNCTIONS: tuple[tuple[str, str], ...] = (
    ("default_mute_path", "default_mute_path"),
    ("producer_owned", "alarm_producer_owned"),
    ("board_for", "alarm_board_for"),
    ("change_board", "change_alarm_board"),
    ("alarm_shape", "alarm_shape"),
)
SLICE3B_PURE_HELPERS = (
    "default_mute_path",
    "alarm_producer_owned",
    "alarm_board_for",
    "alarm_with_owner",
    "parse_mute_state",
    "parse_alarm_board",
    "board_has_alarm",
    "change_alarm_board",
    "alarm_shape",
    "alarm_board_event",
    "alarm_journal_fields",
    "split_reconcile_active",
    "plan_reconcile_ops",
    "alarm_suppress_actions",
    "update_published_alarm_state",
    "format_alarm_status",
)
FORBIDDEN_WRITERS = (
    "board_update",
    "route_update",
    "write_board",
    "migrate_stale",
    "save_ledger",
    "write_blocked",
    "block_provider",
    "cool_provider",
    "unblock",
    "probe_started",
    "t3_thread_launch",
)
FORBIDDEN_STATE_FILES = ("decisions.json", "lanes-ledger.json", "providers-blocked.json")
BACKEND_WORD_RE = re.compile(r"(?i)\b(?:amp|t3|claude|codex|orb|pi)\b")
LOCAL_IO_AND_SHIM_FUNCTIONS = (
    "load_state",
    "write_state",
    "save_state",
    "take_lock",
    "drop_lock",
    "board_update",
    "route_update",
    "clear_stale",
    "migrate_stale",
    "read_board",
    "alarm_event",
    "journal_alarm",
    "write_alarm",
    "swap_alarm",
    "reconcile",
    "write_board",
    "decide_and_publish",
    "forget_and_save",
    "main",
)


class CoreStoreAlarmsBDelegationAndPurityProof(unittest.TestCase):
    def test_alarms_delegates_slice3b_constants_and_functions_without_local_defs(self) -> None:
        for alarm_const, store_const in DELEGATED_CONSTANTS:
            with self.subTest(alarms=alarm_const, core_store=store_const):
                self.assertTrue(hasattr(core_store, store_const), f"core_store missing {store_const}")
                self.assertEqual(getattr(alarms, alarm_const), getattr(core_store, store_const))

        for alarm_name, store_name in DELEGATED_FUNCTIONS:
            with self.subTest(alarms=alarm_name, core_store=store_name):
                self.assertTrue(hasattr(core_store, store_name), f"core_store missing {store_name}")
                self.assertTrue(hasattr(alarms, alarm_name), f"alarms missing {alarm_name}")
                self.assertIs(getattr(alarms, alarm_name), getattr(core_store, store_name))

        for helper in SLICE3B_PURE_HELPERS:
            with self.subTest(helper=helper):
                self.assertTrue(callable(getattr(core_store, helper, None)), f"core_store missing {helper}")

        tree = ast.parse((ROOT / "coordinator/overnight/alarms.py").read_text(encoding="utf-8"))
        local_defs = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
        for alarm_name, _ in DELEGATED_FUNCTIONS:
            self.assertNotIn(alarm_name, local_defs, f"alarms.py must not locally define {alarm_name}")
        for kept in LOCAL_IO_AND_SHIM_FUNCTIONS:
            self.assertIn(kept, local_defs, f"alarms.py must keep I/O or shim function {kept}")

    def test_core_store_has_zero_forbidden_writers_state_files_or_backend_strings(self) -> None:
        src = (ROOT / "coordinator/bin/core_store.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        defined = {node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        for forbidden in FORBIDDEN_WRITERS:
            self.assertNotIn(forbidden, defined, f"core_store.py must not define {forbidden}")
            self.assertIsNone(re.search(rf"\b{forbidden}\b", src), f"core_store.py must not mention {forbidden}")
        for state_file in FORBIDDEN_STATE_FILES:
            self.assertNotIn(state_file, src, f"core_store.py must not mention {state_file}")

        self.assertIsNone(case_core_names_no_backend.BACKEND.search(src))
        self.assertIsNone(BACKEND_WORD_RE.search(src))

    def test_design_matrix_keeps_core_store_tier0_and_not_board_writer(self) -> None:
        self.assertEqual(design_matrix.tier(Path("coordinator/overnight/alarms.py")), 4)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_store.py")), 0)
        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/overnight/alarms.py"), Path("coordinator/bin/core_store.py")),
            rows,
        )
        self.assertNotIn(("writer", Path("coordinator/bin/core_store.py"), "decisions.json"), rows)
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/overnight/alarms.py -> coordinator/bin/core_store.py", findings)


class CoreStoreAlarmsBRoutingAndPathProof(unittest.TestCase):
    def test_default_mute_path_precedence(self) -> None:
        self.assertEqual(
            core_store.default_mute_path("/tmp/custom-shift"),
            Path("/tmp/custom-shift/run/mute-state.json"),
        )
        with patch.dict(os.environ, {"OVERNIGHT_ROOT": "/tmp/env-shift", "MAC_OPS_COORDINATOR_DIR": "/tmp/ignored"}, clear=False):
            self.assertEqual(core_store.default_mute_path(), Path("/tmp/env-shift/run/mute-state.json"))
        with patch.dict(os.environ, {"OVERNIGHT_ROOT": "", "MAC_OPS_COORDINATOR_DIR": "/tmp/coord-dir"}, clear=False):
            self.assertEqual(core_store.default_mute_path(), Path("/tmp/coord-dir/.overnight/run/mute-state.json"))
        with patch.dict(os.environ, {"OVERNIGHT_ROOT": "", "MAC_OPS_COORDINATOR_DIR": ""}, clear=False):
            self.assertEqual(
                core_store.default_mute_path(),
                Path.home() / "Code" / "coordinator" / ".overnight" / "run" / "mute-state.json",
            )

    def test_producer_owned_and_board_for_and_owner_assignment(self) -> None:
        for aid in (
            "factory-watchdog",
            "factory-zero-merge",
            "factory-overnight-stall",
            "overnight-selftest",
            "lane-gate-rounds-shyamsivakumar-mac-ops-9",
            "prompt-merge-MO-1",
            "lane-close-failed-MO-2",
            "lane-merged-unreviewed-MO-3",
            "merge-pass-stuck-MO-4",
            "recut-MO-5",
            "proof-MO-6",
        ):
            with self.subTest(producer_owned=aid):
                self.assertTrue(core_store.alarm_producer_owned(aid))
        for aid in ("SRW-1", "approval-alpha-agent-700", "", None):
            with self.subTest(not_producer_owned=aid):
                self.assertFalse(core_store.alarm_producer_owned(aid))

        decisions = "/tmp/coord/decisions.json"
        with patch.dict(os.environ, {"COORDINATOR_OWNER_BOARD": ""}, clear=False):
            for aid in (
                "factory-watchdog",
                "factory-zero-merge",
                "factory-overnight-stall",
                "harness-install-mismatch",
                "partial-mac-ops-1-2",
                "lane-gate-rounds-shyamsivakumar-mac-ops-9",
                "close-check-mac-ops-10-20",
                "prompt-merge-MO-654",
                "overnight-selftest",
                "learner-fast-speed",
                "lane-fix-idle-x",
                "lane-repo-access-y",
            ):
                with self.subTest(owner_board=aid):
                    self.assertEqual(core_store.alarm_board_for(decisions, aid), Path("/tmp/coord/mac-ops-owner.json"))
            for aid in ("prompt-merge-SRW-4", "close-check-alpha-agent-1-2", "SRW-1"):
                with self.subTest(decisions_board=aid):
                    self.assertEqual(core_store.alarm_board_for(decisions, aid), Path(decisions))

        with patch.dict(os.environ, {"COORDINATOR_OWNER_BOARD": "/tmp/override/owner.json"}, clear=False):
            self.assertEqual(core_store.alarm_board_for(decisions, "factory-watchdog"), Path("/tmp/override/owner.json"))
            self.assertEqual(core_store.alarm_board_for(decisions, "SRW-1"), Path(decisions))

        self.assertIsNone(core_store.alarm_with_owner(None))
        self.assertEqual(core_store.alarm_with_owner({}), {})
        self.assertEqual(core_store.alarm_with_owner({"id": "a"}), {"id": "a", "owner": core_store.ALARM_OWNER_SESSION})
        self.assertEqual(
            core_store.alarm_with_owner({"id": "a", "owner": "shyam"}),
            {"id": "a", "owner": core_store.ALARM_OWNER_SESSION},
        )
        self.assertEqual(
            core_store.alarm_with_owner({"id": "a", "owner": ""}),
            {"id": "a", "owner": core_store.ALARM_OWNER_SESSION},
        )
        self.assertEqual(
            core_store.alarm_with_owner({"id": "a", "owner": "custom-owner"}),
            {"owner": "custom-owner", "id": "a"},
        )


class CoreStoreAlarmsBBoardEventAndStateProof(unittest.TestCase):
    def test_parse_mute_state_and_parse_alarm_board(self) -> None:
        self.assertEqual(core_store.parse_mute_state('{"alarms": {"k": {"raised": "t"}}}'), {"k": {"raised": "t"}})
        self.assertEqual(core_store.parse_mute_state('{"other": 1}'), {})
        self.assertEqual(core_store.parse_mute_state('{"alarms": []}'), {})
        self.assertEqual(core_store.parse_mute_state("[]"), {})
        with self.assertRaisesRegex(ValueError, "the mute state is not readable:"):
            core_store.parse_mute_state("{broken")

        self.assertEqual(core_store.parse_alarm_board(b'{"items": [{"id": "a"}]}'), {"items": [{"id": "a"}]})
        self.assertEqual(core_store.parse_alarm_board('{"items": []}'), {"items": []})
        for bad in (b"", b"{broken", b"[]", b'{"items": {}}', b"{}"):
            with self.subTest(bad_board=bad):
                self.assertIsNone(core_store.parse_alarm_board(bad))

    def test_board_has_alarm_change_board_and_alarm_shape(self) -> None:
        t0 = dt.datetime(2026, 12, 6, 14, 0, 0, tzinfo=dt.timezone.utc)
        board: dict[str, object] = {"items": ["ignored", {"id": "a", "group": "Coordinator", "cause": "x running 12 min"}]}
        self.assertFalse(core_store.board_has_alarm(None, "a"))
        self.assertTrue(core_store.board_has_alarm(board, "a"))
        self.assertFalse(core_store.board_has_alarm(board, "b"))

        item_a = {"id": "a", "group": "Coordinator", "cause": "x running 12 min"}
        updated, changed = core_store.change_alarm_board(board, "a", "raise", item_a, now=t0)
        self.assertFalse(changed)
        self.assertEqual(updated["updated"], "2026-12-06T14:00:00Z")

        item_b = {"id": "b", "group": "Coordinator", "title": "no board progress for 4 ticks"}
        updated, changed = core_store.change_alarm_board(board, "b", "raise", item_b, now=t0)
        self.assertTrue(changed)
        self.assertTrue(core_store.board_has_alarm(updated, "b"))

        updated, changed = core_store.change_alarm_board(board, "b", "remove", None, now=t0)
        self.assertTrue(changed)
        self.assertFalse(core_store.board_has_alarm(updated, "b"))
        updated, changed = core_store.change_alarm_board(board, "missing", "remove", None, now=t0)
        self.assertFalse(changed)

        self.assertIsNone(core_store.alarm_shape(None))
        self.assertEqual(core_store.alarm_shape(item_a), ("Coordinator", "x <time>"))
        self.assertEqual(core_store.alarm_shape(item_b), ("Coordinator", "no board progress for <ticks>"))

    def test_alarm_board_event_and_journal_fields(self) -> None:
        empty = {"items": []}
        item = {"id": "SRW-1", "group": "Lanes", "cause": "exit 1"}
        self.assertEqual(core_store.alarm_board_event(empty, "SRW-1", "raise", item), ("alarm_raised", "Lanes"))
        self.assertIsNone(core_store.alarm_board_event(empty, "SRW-1", "raise", item, suppressed=("raise",)))
        held_board = {"items": [item]}
        self.assertIsNone(core_store.alarm_board_event(held_board, "SRW-1", "raise", item))
        self.assertEqual(
            core_store.alarm_board_event(held_board, "SRW-1", "remove", None),
            ("alarm_withdrawn", "Lanes", "healed"),
        )
        self.assertIsNone(core_store.alarm_board_event(held_board, "SRW-1", "remove", None, suppressed=("remove",)))
        self.assertIsNone(core_store.alarm_board_event(held_board, "SRW-1", "migrate", None))
        self.assertIsNone(core_store.alarm_board_event(empty, "SRW-1", "remove", None))

        wd_old = {"id": "factory-watchdog", "group": "Coordinator", "cause": "gatekeep silent 200 min (limit 120)"}
        wd_same = {"id": "factory-watchdog", "group": "Coordinator", "cause": "gatekeep silent 240 min (limit 120)"}
        wd_more = {
            "id": "factory-watchdog",
            "group": "Coordinator",
            "cause": "gatekeep silent 240 min (limit 120); lanes failing (last exit code 2)",
        }
        self.assertIsNone(core_store.alarm_board_event({"items": [wd_old]}, "factory-watchdog", "raise", wd_same))
        self.assertEqual(
            core_store.alarm_board_event({"items": [wd_old]}, "factory-watchdog", "raise", wd_more),
            ("alarm_raised", "Coordinator"),
        )

        # Thin shim alarms.alarm_event respects thread-local _track suppressions.
        with alarms._track(("raise",)):
            self.assertIsNone(alarms.alarm_event(empty, "SRW-1", "raise", item))
        self.assertEqual(alarms.alarm_event(empty, "SRW-1", "raise", item), ("alarm_raised", "Lanes"))

        self.assertEqual(
            core_store.alarm_journal_fields("/tmp/board.json", "SRW-1", ("alarm_raised", "Lanes")),
            {"alarm": "SRW-1", "board": "/tmp/board.json", "group": "Lanes"},
        )
        self.assertEqual(
            core_store.alarm_journal_fields("/tmp/board.json", "SRW-1", ("alarm_withdrawn", "Lanes", "healed")),
            {"alarm": "SRW-1", "board": "/tmp/board.json", "group": "Lanes", "healed": True, "reason": "healed"},
        )
        self.assertEqual(
            core_store.alarm_journal_fields("/tmp/board.json", "SRW-1", ("alarm_withdrawn", "Lanes", "manual")),
            {"alarm": "SRW-1", "board": "/tmp/board.json", "group": "Lanes", "healed": False, "reason": "manual"},
        )

    def test_reconcile_planning_publish_state_update_and_status_formatting(self) -> None:
        self.assertEqual(core_store.split_reconcile_active("bad"), "alarms: invalid reconcile input")
        self.assertEqual(core_store.split_reconcile_active({}, managed="bad"), "alarms: invalid reconcile input")
        self.assertEqual(core_store.split_reconcile_active({}, managed=b"bad"), "alarms: invalid reconcile input")
        self.assertEqual(core_store.split_reconcile_active({"a": "bad"}), "alarms: invalid active alarm item")

        split = core_store.split_reconcile_active({"b": {"title": "B"}, "a": None})
        assert not isinstance(split, str)
        to_raise, to_heal = split
        self.assertEqual(to_raise, {"b": {"title": "B", "id": "b"}})
        self.assertEqual(to_heal, {"a"})

        ops_iter = core_store.plan_reconcile_ops(to_raise, to_heal, managed=["c", "b", "a"])
        self.assertEqual(ops_iter, [("a", "remove", None), ("c", "remove", None), ("b", "raise", {"title": "B", "id": "b"})])

        boards = [{"items": ["bad", {"id": "m-2"}, {"id": "b"}, {"id": "other"}]}]
        ops_cb = core_store.plan_reconcile_ops(to_raise, to_heal, managed=lambda aid: aid.startswith("m-"), boards=boards)
        self.assertEqual(ops_cb, [("a", "remove", None), ("m-2", "remove", None), ("b", "raise", {"title": "B", "id": "b"})])

        self.assertEqual(core_store.alarm_suppress_actions("quiet", False), ("remove",))
        self.assertEqual(core_store.alarm_suppress_actions("raise", True), ("raise",))
        self.assertEqual(core_store.alarm_suppress_actions("raise", False), ())
        self.assertEqual(core_store.alarm_suppress_actions("unchecked", True), ())

        t0 = dt.datetime(2026, 12, 6, 15, 0, 0, tzinfo=dt.timezone.utc)
        t1 = dt.datetime(2026, 12, 6, 15, 5, 0, tzinfo=dt.timezone.utc)
        k1 = core_store.key_of("factory-watchdog", "a")
        k2 = core_store.key_of("factory-watchdog", "b")
        state: dict[str, object] = {
            k1: {"cause": "a", "raised": core_store.alarm_stamp(t0), "paged": core_store.alarm_stamp(t0)},
            k2: {"cause": "b", "raised": core_store.alarm_stamp(t1)},
            "factory-watchdog|corrupt": "not-a-dict",
        }
        self.assertFalse(core_store.update_published_alarm_state(None, "factory-watchdog", k2, "raise", "raise", True, set(), set(), now=t1))
        self.assertFalse(core_store.update_published_alarm_state(state, "factory-watchdog", k2, "raise", "failed", True, {"factory-watchdog"}, set(), now=t1))
        self.assertTrue(core_store.update_published_alarm_state(state, "factory-watchdog", k2, "raise", "raise", True, set(), set(), now=t1))
        assert isinstance(state[k1], dict) and isinstance(state[k2], dict)
        self.assertNotIn("paged", state[k1])
        self.assertEqual(state[k2]["paged"], core_store.alarm_stamp(t1))

        state[k2]["acked"] = core_store.alarm_stamp(t1)
        self.assertTrue(core_store.update_published_alarm_state(state, "factory-watchdog", k2, "raise", "raise", False, set(), {"factory-watchdog"}, now=t1))
        self.assertNotIn("raised", state[k2])
        self.assertNotIn("paged", state[k2])
        self.assertEqual(state[k2]["acked"], core_store.alarm_stamp(t1))

        self.assertEqual(core_store.format_alarm_status({}), ["alarms: no alarm key is recorded"])
        formatted = core_store.format_alarm_status({
            "b|c2": {"cause": "c2", "until": "2026-12-06T19:00:00Z"},
            "a|c1": {"cause": "c1"},
        })
        self.assertEqual(
            formatted,
            [
                "a|c1\n  cause: c1\n  quiet until: not acknowledged",
                "b|c2\n  cause: c2\n  quiet until: 2026-12-06T19:00:00Z",
            ],
        )


class CoreStoreAlarmsBImportAndCliParityProof(unittest.TestCase):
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
            "from coordinator.bin import core_store; "
            "from coordinator.overnight import alarms; "
            f"assert all(getattr(alarms, a) is getattr(core_store, b) for a, b in {pairs}); "
            "print(alarms.board_for('/x/decisions.json', 'factory-watchdog').name)",
            cwd=ROOT,
            pythonpath=str(ROOT),
        )
        self.assertEqual(pkg_out, "mac-ops-owner.json")

        script_out = self._run_probe(
            "import alarms, core_store; "
            f"assert all(getattr(alarms, a) is getattr(core_store, b) for a, b in {pairs}); "
            "print(alarms.producer_owned('prompt-merge-MO-1'))",
            cwd=Path(OVERNIGHT_DIR),
            pythonpath=OVERNIGHT_DIR,
        )
        self.assertEqual(script_out, "True")

        loader = importlib.machinery.SourceFileLoader(
            "alarms_slice3b_direct_proof",
            str(ROOT / "coordinator/overnight/alarms.py"),
        )
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        direct = importlib.util.module_from_spec(spec)
        loader.exec_module(direct)
        self.assertEqual(direct.OWNER_SESSION, core_store.ALARM_OWNER_SESSION)
        self.assertEqual(direct.alarm_shape({"group": "G", "cause": "job running 10 min"}), ("G", "job <time>"))

    def test_cli_help_and_status_output_parity(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            mute_file = Path(scratch) / "mute-state.json"
            with patch.object(alarms, "MUTE_PATH", str(mute_file)):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(alarms.main(["--help"]), 0)
                self.assertEqual(out.getvalue(), core_store.ALARM_USAGE)

                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(alarms.main(["status"]), 0)
                self.assertEqual(out.getvalue(), "alarms: no alarm key is recorded\n")

                mute_file.write_text(json.dumps({
                    core_store.ALARM_STATE_KEY: {"x|y": {"cause": "y", "until": "2026-12-06T20:00:00Z"}}
                }))
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(alarms.main(["status"]), 0)
                self.assertEqual(out.getvalue(), "x|y\n  cause: y\n  quiet until: 2026-12-06T20:00:00Z\n")


if __name__ == "__main__":
    unittest.main()
