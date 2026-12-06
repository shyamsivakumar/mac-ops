from __future__ import annotations

import ast
import copy
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import unittest

from coordinator.bin import core_stall
from scripts import mac_ops_fast_check, part_map_check

ROOT = Path(__file__).resolve().parents[1]
OVERNIGHT_DIR = str(ROOT / "coordinator/overnight")
if OVERNIGHT_DIR not in sys.path:
    sys.path.insert(0, OVERNIGHT_DIR)

import stall  # noqa: E402


class CoreStallPurityAndRegistrationProof(unittest.TestCase):
    def test_tier0_purity_stdlib_only_no_local_imports(self) -> None:
        source = (ROOT / "coordinator/bin/core_stall.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "Tier-0 module must not use relative imports")
                if node.module:
                    imported.add(node.module.split(".")[0])
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "zip":
                for kw in node.keywords:
                    self.assertNotEqual(kw.arg, "strict", "Python 3.9 compatibility forbids strict keyword on zip")
        forbidden = {
            "alarms", "subprocess", "urllib", "http", "socket", "os",
            "core_store", "core_gh", "core_policy", "stall", "lane_driver", "overnight", "journal",
        }
        self.assertFalse(imported & forbidden, f"forbidden imports: {sorted(imported & forbidden)}")
        coordinator_stems = {p.stem for p in (ROOT / "coordinator").rglob("*") if p.is_file()}
        self.assertFalse(imported & coordinator_stems, f"coordinator imports: {sorted(imported & coordinator_stems)}")
        for name in sorted(imported):
            if name == "__future__":
                continue
            spec = importlib.util.find_spec(name)
            self.assertIsNotNone(spec, f"cannot locate imported module {name}")
            if spec and spec.origin and spec.origin not in ("built-in", "frozen"):
                origin = str(Path(spec.origin).resolve())
                self.assertFalse(origin.startswith(str(ROOT.resolve())), f"repo-local import not allowed: {name}")
                self.assertNotIn("site-packages", origin, f"third-party import not allowed: {name}")

    def test_script_mode_import_and_registrations(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONPATH"] = str(ROOT / "coordinator/bin")
        probe = (
            "import core_stall; "
            "s = core_stall.new_state(); "
            "m = core_stall.marker('abc', 'r1'); "
            "print(core_stall.STALL_CAP, core_stall.ALERT_ID, m, s['board_idle'])"
        )
        result = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=str(ROOT / "coordinator/bin"),
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "3 factory-overnight-stall abc|r1 0")
        self.assertIn("coordinator/bin/core_stall.py", mac_ops_fast_check.MYPY_TARGETS)
        self.assertIn("coordinator/bin/core_stall.py", part_map_check.ADDITIONAL_FILES["Stall"])
        self.assertEqual(part_map_check.main([]), 0)


class CoreStallParityProof(unittest.TestCase):
    def test_constants_new_state_state_path_and_marker_parity(self) -> None:
        self.assertEqual(core_stall.STALL_CAP, stall.STALL_CAP)
        self.assertEqual(core_stall.ALERT_ID, stall.ALERT_ID)
        s1, s2 = core_stall.new_state(), core_stall.new_state()
        self.assertEqual(s1, stall.new_state())
        self.assertIsNot(s1, s2)
        self.assertIsNot(s1["items"], s2["items"])

        for root in ("/tmp/shift", Path("/tmp/shift/nested"), "relative/root"):
            self.assertEqual(core_stall.state_path(root), stall.state_path(root))

        for head, receipt in [
            ("deadbeef", "r1"),
            ("", "r1"),
            ("deadbeef", ""),
            (None, None),
            ("", None),
            (None, "rec-2"),
            (0, 1),
        ]:
            self.assertEqual(core_stall.marker(head, receipt), stall.marker(head, receipt))

    def test_moved_pending_and_board_pending_parity(self) -> None:
        states: list[dict[str, object]] = [
            {},
            {"items": None},
            {"items": {}},
            {"items": {"k1": "corrupt"}},
            {"items": {"k1": {}}},
            {"items": {"k1": {"marker": None, "idle": 2}}},
            {"items": {"k1": {"marker": "a|1", "idle": 0}}},
            {"items": {"k1": {"marker": "a|1", "idle": 1}}},
            {"items": {"k1": {"marker": "a|1", "idle": 2}}},
            {"items": {"k1": {"marker": "a|1", "idle": 3}}},
            {"items": {"k1": {"marker": "a|1", "idle": None}}},
            {"items": {"k1": {"marker": "", "idle": 2}}},
        ]
        for st in states:
            for m in ("a|1", "a|2", ""):
                self.assertEqual(core_stall.moved(st, "k1", m), stall.moved(st, "k1", m))
                for cap in (1, 2, 3, 4):
                    self.assertEqual(core_stall.pending(st, "k1", m, cap=cap), stall.pending(st, "k1", m, cap=cap))

        for bstate in ({}, {"board_idle": None}, {"board_idle": 0}, {"board_idle": 1}, {"board_idle": 2}, {"board_idle": 3}):
            for cap in (1, 2, 3, 4):
                self.assertEqual(core_stall.board_pending(bstate, cap=cap), stall.board_pending(bstate, cap=cap))

    def test_observe_lifecycle_and_edge_cases_parity(self) -> None:
        s_core, s_ref = core_stall.new_state(), stall.new_state()
        sequence = [
            ("repo#1", "h1|r1", 3),
            ("repo#1", "h1|r1", 3),
            ("repo#1", "h1|r1", 3),  # reaches cap=3 -> emits stall event
            ("repo#1", "h1|r1", 3),  # stays stalled, bounded at cap, no duplicate event
            ("repo#1", "h2|r1", 3),  # progress resets idle=0, stalled=False
            ("repo#1", "h2|r1", 3),  # idle=1
            ("repo#1", "h2|r1", 3),  # idle=2
            ("repo#1", "h2|r1", 3),  # idle=3 -> emits stall event again
            ("repo#2", "x|1", 1),    # cap=1 stalls on first observation
            ("repo#2", "x|1", 1),    # stays stalled
        ]
        for key, item_marker, cap in sequence:
            ev_core = core_stall.observe(s_core, key, item_marker, cap=cap)
            ev_ref = stall.observe(s_ref, key, item_marker, cap=cap)
            self.assertEqual(ev_core, ev_ref)
            self.assertEqual(s_core, s_ref)

        # Missing items key & corrupted non-dict entry recovery
        for initial in ({}, {"items": {"bad": "not-a-dict"}}):
            c_state, r_state = copy.deepcopy(initial), copy.deepcopy(initial)
            self.assertEqual(core_stall.observe(c_state, "bad", "m1"), stall.observe(r_state, "bad", "m1"))
            self.assertEqual(c_state, r_state)

    def test_prune_and_arrived_parity(self) -> None:
        initial: dict[str, object] = {
            "items": {
                "a": {"marker": "1|", "idle": 1, "stalled": False},
                "b": {"marker": "2|", "idle": 3, "stalled": True},
                "c": {"marker": "3|", "idle": 2, "stalled": False},
            },
            "board_idle": 2,
        }
        c_state, r_state = copy.deepcopy(initial), copy.deepcopy(initial)
        c_ret = core_stall.prune(c_state, {"a", "c"})
        r_ret = stall.prune(r_state, {"a", "c"})
        self.assertIs(c_ret, c_state)
        self.assertIs(r_ret, r_state)
        self.assertEqual(c_state, r_state)
        self.assertEqual(sorted(c_state["items"]), ["a", "c"])  # type: ignore[arg-type]

        for malformed in ({}, {"items": None}, {"items": ["not", "a", "dict"]}):
            c_bad, r_bad = copy.deepcopy(malformed), copy.deepcopy(malformed)
            self.assertEqual(core_stall.prune(c_bad, {"a"}), stall.prune(r_bad, {"a"}))
            self.assertEqual(c_bad, r_bad)

        c_arr, r_arr = core_stall.new_state(), stall.new_state()
        for keys in ({"a", "b"}, {"a", "b"}, {"b", "c"}, {"a", "c"}, set(), {"a"}):
            self.assertEqual(core_stall.arrived(c_arr, keys), stall.arrived(r_arr, keys))
            self.assertEqual(c_arr, r_arr)

        # Non-dict board field recovery and generator iterable safety
        c_gen: dict[str, object] = {"board": "corrupt"}
        r_gen: dict[str, object] = {"board": "corrupt"}
        self.assertEqual(core_stall.arrived(c_gen, (k for k in ("x", "y"))), stall.arrived(r_gen, ["x", "y"]))
        self.assertEqual(c_gen, r_gen)

    def test_board_delivered_continues_and_alarm_cause_parity(self) -> None:
        c_state, r_state = core_stall.new_state(), stall.new_state()
        steps = [
            (True, 0, 3, False),   # empty board resets
            (True, 2, 3, False),   # first seen tick is baseline -> idle=1
            (False, 2, 3, False),  # idle=2
            (False, 2, 3, False),  # idle=3 -> emits board stall event
            (False, 2, 3, False),  # undelivered -> emits again, idle capped at 3
            (False, 2, 3, True),   # delivered -> marks board_alerted
            (False, 2, 3, False),  # alerted -> returns None, continues() is True
            (True, 2, 3, False),   # progress -> resets idle & clears board_alerted
            (False, 2, 3, False),  # idle=1
            (False, 2, 3, False),  # idle=2
            (False, 2, 3, False),  # idle=3 -> new episode emits board stall event
            (False, 0, 3, False),  # empty board clears idle & board_alerted
        ]
        for progressed, items, cap, mark_delivered in steps:
            if mark_delivered:
                self.assertIs(core_stall.delivered(c_state), c_state)
                stall.delivered(r_state)
            else:
                self.assertEqual(
                    core_stall.board(c_state, progressed, items=items, cap=cap),
                    stall.board(r_state, progressed, items=items, cap=cap),
                )
            self.assertEqual(c_state, r_state)
            self.assertEqual(core_stall.continues(c_state, cap=cap), stall.continues(r_state, cap=cap))

        # Edge cases for continues() and alarm_cause()
        edge_states: list[object] = [
            None,
            "not-a-dict",
            [],
            {},
            {"board_alerted": False, "board_idle": 5},
            {"board_alerted": True, "board_idle": None},
            {"board_alerted": True, "board_idle": 2},
            {"board_alerted": True, "board_idle": 3},
            {"items": None},
            {"items": {}},
            {
                "items": {
                    "z/repo#9": {"stalled": True},
                    "a/repo#1": {"stalled": True},
                    "m/repo#5": {"stalled": False},
                    "bad": "corrupt",
                }
            },
        ]
        for st in edge_states:
            for cap in (1, 3, 4):
                self.assertEqual(core_stall.continues(st, cap=cap), stall.continues(st, cap=cap))
            self.assertEqual(core_stall.alarm_cause("board idle 3/3", st), stall.alarm_cause("board idle 3/3", st))

    def test_integrated_multi_tick_shift_simulation_parity(self) -> None:
        c_state, r_state = core_stall.new_state(), stall.new_state()
        ticks = [
            {"a/r#1": ("sha1", "rc1"), "b/r#2": ("sha2", "rc2")},
            {"a/r#1": ("sha1", "rc1"), "b/r#2": ("sha2", "rc2")},
            {"a/r#1": ("sha1", "rc1"), "b/r#2": ("sha2", "rc2")},
            {"a/r#1": ("sha1", "rc1"), "b/r#2": ("sha2", "rc2")},
            {"a/r#1": ("sha1", "rc1"), "c/r#3": ("sha3", "")},
            {"a/r#1": ("sha1", "rc1"), "c/r#3": ("sha3", "")},
            {},
        ]
        for tick_index, snap in enumerate(ticks):
            c_markers = {k: core_stall.marker(h, rc) for k, (h, rc) in snap.items()}
            r_markers = {k: stall.marker(h, rc) for k, (h, rc) in snap.items()}
            self.assertEqual(c_markers, r_markers)

            c_pend = (core_stall.board_pending(c_state)
                      or any(core_stall.pending(c_state, k, m) for k, m in c_markers.items()))
            r_pend = (stall.board_pending(r_state)
                      or any(stall.pending(r_state, k, m) for k, m in r_markers.items()))
            self.assertEqual(c_pend, r_pend)

            c_fresh = core_stall.arrived(c_state, set(c_markers))
            r_fresh = stall.arrived(r_state, set(r_markers))
            self.assertEqual(c_fresh, r_fresh)

            c_prog = bool(c_fresh) or any(core_stall.moved(c_state, k, m) for k, m in c_markers.items())
            r_prog = bool(r_fresh) or any(stall.moved(r_state, k, m) for k, m in r_markers.items())
            self.assertEqual(c_prog, r_prog)

            c_item_evs = [core_stall.observe(c_state, k, m) for k, m in sorted(c_markers.items())]
            r_item_evs = [stall.observe(r_state, k, m) for k, m in sorted(r_markers.items())]
            self.assertEqual(c_item_evs, r_item_evs)

            core_stall.prune(c_state, set(c_markers))
            stall.prune(r_state, set(r_markers))

            c_board_ev = core_stall.board(c_state, c_prog, len(c_markers))
            r_board_ev = stall.board(r_state, r_prog, len(r_markers))
            self.assertEqual(c_board_ev, r_board_ev)

            if c_board_ev is not None and tick_index == 2:
                self.assertEqual(core_stall.alarm_cause("stall", c_state), stall.alarm_cause("stall", r_state))
                core_stall.delivered(c_state)
                stall.delivered(r_state)

            self.assertEqual(core_stall.continues(c_state), stall.continues(r_state))
            self.assertEqual(c_state, r_state)


if __name__ == "__main__":
    unittest.main()
