from __future__ import annotations

import ast
import datetime as dt
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest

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

MIGRATED_CONSTANTS = ("MUTE_SECONDS", "VOLATILE", "VOLATILE_TICKS")
DELEGATED_FUNCTIONS: tuple[tuple[str, str], ...] = (
    ("stamp", "alarm_stamp"),
    ("moment", "alarm_moment"),
    ("cause_of", "cause_of"),
    ("key_of", "key_of"),
    ("_alarm_causes", "alarm_causes"),
    ("acked_at", "acked_at"),
    ("merge", "merge_mute_state"),
    ("entry", "mute_entry"),
    ("until", "mute_until"),
    ("muted", "alarm_muted"),
    ("acknowledge", "acknowledge_alarm"),
    ("raised", "mark_alarm_raised"),
    ("gone", "clear_alarm_raised"),
    ("decide", "decide_alarm"),
    ("_is_paged", "alarm_is_paged"),
)
FORBIDDEN_WRITERS = ("board_update", "route_update", "write_board", "migrate_stale")
BACKEND_WORD_RE = re.compile(r"(?i)\b(?:amp|t3|claude|codex|orb|pi)\b")
LOCAL_IO_FUNCTIONS = (
    "load_state",
    "write_state",
    "save_state",
    "take_lock",
    "drop_lock",
    "board_update",
    "route_update",
    "write_board",
    "migrate_stale",
    "decide_and_publish",
    "forget_and_save",
)


class CoreStoreAlarmsADelegationAndPurityProof(unittest.TestCase):
    def test_alarms_delegates_slice3a_to_core_store_without_local_defs(self) -> None:
        for const in MIGRATED_CONSTANTS:
            with self.subTest(constant=const):
                self.assertEqual(getattr(alarms, const), getattr(core_store, const))

        for alarm_name, store_name in DELEGATED_FUNCTIONS:
            with self.subTest(alarms=alarm_name, core_store=store_name):
                self.assertTrue(hasattr(core_store, store_name), f"core_store missing {store_name}")
                self.assertTrue(hasattr(alarms, alarm_name), f"alarms missing {alarm_name}")
                self.assertIs(getattr(alarms, alarm_name), getattr(core_store, store_name))

        tree = ast.parse((ROOT / "coordinator/overnight/alarms.py").read_text(encoding="utf-8"))
        local_defs = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
        for alarm_name, _ in DELEGATED_FUNCTIONS:
            self.assertNotIn(alarm_name, local_defs, f"alarms.py must not locally define {alarm_name}")
        for kept in LOCAL_IO_FUNCTIONS:
            self.assertIn(kept, local_defs, f"alarms.py must keep I/O or writer function {kept}")

    def test_core_store_has_zero_forbidden_writers_or_backend_strings(self) -> None:
        src = (ROOT / "coordinator/bin/core_store.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        defined = {node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        for forbidden in FORBIDDEN_WRITERS:
            self.assertNotIn(forbidden, defined, f"core_store.py must not define {forbidden}")
            self.assertIsNone(re.search(rf"\b{forbidden}\b", src), f"core_store.py must not mention {forbidden}")

        self.assertIsNone(case_core_names_no_backend.BACKEND.search(src))
        self.assertIsNone(BACKEND_WORD_RE.search(src))

    def test_design_matrix_records_alarms_to_core_store_without_violation(self) -> None:
        self.assertEqual(design_matrix.tier(Path("coordinator/overnight/alarms.py")), 4)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_store.py")), 0)
        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/overnight/alarms.py"), Path("coordinator/bin/core_store.py")),
            rows,
        )
        self.assertNotIn(
            ("writer", Path("coordinator/bin/core_store.py"), "decisions.json"),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/overnight/alarms.py -> coordinator/bin/core_store.py", findings)


class CoreStoreAlarmsAStateMachineProof(unittest.TestCase):
    def test_stamp_and_moment_round_trip_and_invalid_inputs(self) -> None:
        t0 = dt.datetime(2026, 12, 6, 12, 30, 45, tzinfo=dt.timezone.utc)
        stamped = core_store.alarm_stamp(t0)
        self.assertEqual(stamped, "2026-12-06T12:30:45Z")
        self.assertEqual(core_store.alarm_moment(stamped), t0.timestamp())
        self.assertEqual(alarms.stamp(t0), stamped)
        self.assertEqual(alarms.moment(stamped), t0.timestamp())
        for bad in (None, "", 123, "not-a-timestamp", "2026-12-06", "2026-12-06T12:30:45+00:00"):
            with self.subTest(bad=bad):
                self.assertIsNone(core_store.alarm_moment(bad))

    def test_cause_normalization_key_and_cause_parts(self) -> None:
        self.assertEqual(
            core_store.cause_of("  gatekeep silent 200 min (limit 120)  "),
            "gatekeep silent <time>",
        )
        self.assertEqual(
            core_store.cause_of("job running 45 min"),
            "job <time>",
        )
        self.assertEqual(
            core_store.cause_of("no board progress for 4 ticks"),
            "no board progress for <ticks>",
        )
        self.assertEqual(core_store.cause_of(None), "")
        self.assertEqual(
            core_store.key_of("factory-watchdog", "gatekeep silent 200 min (limit 120)"),
            core_store.key_of("factory-watchdog", "gatekeep silent 261 min (limit 120)"),
        )
        self.assertNotEqual(
            core_store.key_of("factory-watchdog", "gatekeep failing (last exit code 1)"),
            core_store.key_of("factory-watchdog", "gatekeep failing (last exit code 2)"),
        )
        self.assertEqual(
            core_store.alarm_causes({"cause": "gatekeep silent 200 min (limit 120); lanes failing (last exit code 2)"}),
            {"gatekeep silent <time>", "lanes failing (last exit code 2)"},
        )
        self.assertEqual(
            core_store.alarm_causes({"title": "only title;  "}),
            {"only title"},
        )
        self.assertEqual(core_store.alarm_causes("not-a-dict"), set())

    def test_merge_mute_state_newer_ack_wins_and_drops_empty_records(self) -> None:
        t0 = dt.datetime(2026, 12, 6, 10, 0, tzinfo=dt.timezone.utc)
        t1 = t0 + dt.timedelta(minutes=5)
        k = core_store.key_of("factory-watchdog", "gatekeep failing (last exit code 1)")

        current = {
            k: {
                "cause": "gatekeep failing (last exit code 1)",
                "raised": core_store.alarm_stamp(t0),
                "acked": core_store.alarm_stamp(t1),
                "until": core_store.alarm_stamp(t1 + dt.timedelta(seconds=core_store.MUTE_SECONDS)),
            },
            "only-current|a": {"raised": core_store.alarm_stamp(t0)},
            "empty-current|b": {"cause": "stale"},
            "bad-current|c": "corrupt",
        }
        stale = {
            k: {
                "cause": "gatekeep failing (last exit code 1)",
                "raised": core_store.alarm_stamp(t0),
                "acked": core_store.alarm_stamp(t0),
                "until": core_store.alarm_stamp(t0 + dt.timedelta(seconds=core_store.MUTE_SECONDS)),
            },
            "only-stale|d": {"raised": core_store.alarm_stamp(t0)},
            "empty-stale|e": {"cause": "cleared"},
        }
        merged = core_store.merge_mute_state(current, stale)
        self.assertEqual(merged[k]["acked"], core_store.alarm_stamp(t1))
        self.assertEqual(merged[k]["until"], core_store.alarm_stamp(t1 + dt.timedelta(seconds=core_store.MUTE_SECONDS)))
        self.assertIn("only-current|a", merged)
        self.assertIn("only-stale|d", merged)
        self.assertNotIn("empty-current|b", merged)
        self.assertNotIn("bad-current|c", merged)
        self.assertNotIn("empty-stale|e", merged)
        self.assertEqual(core_store.acked_at({}), 0)
        self.assertEqual(core_store.acked_at(merged[k]), t1.timestamp())

    def test_mute_lifecycle_boundaries_clear_and_paged_rules(self) -> None:
        t0 = dt.datetime(2026, 12, 6, 10, 0, tzinfo=dt.timezone.utc)
        aid = "factory-watchdog"
        cause = "gatekeep failing (last exit code 1)"
        key = core_store.key_of(aid, cause)
        state: dict[str, object] = {}

        # Non-dict / missing entry defaults.
        self.assertEqual(core_store.mute_entry("bad", key), {})
        self.assertIsNone(core_store.mute_until("bad", key))
        self.assertFalse(core_store.alarm_muted("bad", key, t0))
        self.assertEqual(core_store.decide_alarm(state, aid, cause, t0), "raise")

        # Raised preserves paged marker when present and omits it when absent.
        rec = core_store.mark_alarm_raised(state, aid, cause, t0)
        self.assertEqual(rec, {"cause": cause, "raised": core_store.alarm_stamp(t0)})
        rec["paged"] = core_store.alarm_stamp(t0)
        rec2 = core_store.mark_alarm_raised(state, aid, cause, t0 + dt.timedelta(minutes=1))
        self.assertEqual(rec2["paged"], core_store.alarm_stamp(t0))

        # Acknowledge mutes strictly before `until`, unmutes at exact expiry.
        acked = core_store.acknowledge_alarm(state, key, t0)
        expiry = t0 + dt.timedelta(seconds=core_store.MUTE_SECONDS)
        self.assertEqual(acked["until"], core_store.alarm_stamp(expiry))
        self.assertTrue(core_store.alarm_muted(state, key, expiry - dt.timedelta(seconds=1)))
        self.assertFalse(core_store.alarm_muted(state, key, expiry))
        self.assertEqual(core_store.decide_alarm(state, aid, cause, expiry - dt.timedelta(seconds=1)), "quiet")
        self.assertEqual(core_store.decide_alarm(state, aid, cause, expiry), "raise")

        # Malformed `until` with `acked` fails open to "raise".
        bad_state = {key: {"acked": core_store.alarm_stamp(t0), "until": "not-valid"}}
        self.assertEqual(core_store.decide_alarm(bad_state, aid, cause, t0), "raise")

        # clear_alarm_raised removes raised/paged for matching alarm only, keeps acked/until.
        other_key = core_store.key_of("factory-overnight-stall", "stalled: a#1")
        core_store.mark_alarm_raised(state, "factory-overnight-stall", "stalled: a#1", t0)
        state["factory-watchdog|corrupt"] = "not-a-dict"
        core_store.clear_alarm_raised(state, aid)
        self.assertNotIn("raised", state[key])
        self.assertNotIn("paged", state[key])
        self.assertEqual(state[key]["acked"], core_store.alarm_stamp(t0))
        self.assertIn("raised", state[other_key])
        core_store.clear_alarm_raised(None, aid)

        # alarm_is_paged: non-watchdog ignores cause drift; watchdog checks subcause coverage.
        non_wd = {"factory-overnight-stall|stalled: a#1": {"cause": "stalled: a#1", "paged": "2026-12-06T10:00:00Z"}}
        self.assertTrue(core_store.alarm_is_paged(non_wd, "factory-overnight-stall", "stalled: b#2"))
        self.assertFalse(core_store.alarm_is_paged(non_wd, "factory-zero-merge", "anything"))

        wd_state = {
            core_store.key_of(aid, "gatekeep silent 200 min (limit 120); lanes failing (last exit code 2)"): {
                "cause": "gatekeep silent <time>; lanes failing (last exit code 2)",
                "paged": "2026-12-06T10:00:00Z",
            }
        }
        self.assertTrue(core_store.alarm_is_paged(wd_state, aid, "gatekeep silent 260 min (limit 120)"))
        self.assertFalse(
            core_store.alarm_is_paged(
                wd_state, aid, "gatekeep silent 260 min (limit 120); tick failing (last exit code 78)"
            )
        )


class CoreStoreAlarmsAImportModeProof(unittest.TestCase):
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
            "print(alarms.key_of('factory-watchdog', 'gatekeep silent 200 min (limit 120)'))",
            cwd=ROOT,
            pythonpath=str(ROOT),
        )
        self.assertEqual(pkg_out, "factory-watchdog|gatekeep silent <time>")

        # Script mode with only coordinator/overnight on PYTHONPATH exercises alarms.py bin-dir insertion.
        script_out = self._run_probe(
            "import alarms, core_store; "
            f"assert all(getattr(alarms, a) is getattr(core_store, b) for a, b in {pairs}); "
            "print(alarms.decide({}, 'factory-watchdog', 'exit 1'))",
            cwd=Path(OVERNIGHT_DIR),
            pythonpath=OVERNIGHT_DIR,
        )
        self.assertEqual(script_out, "raise")

        loader = importlib.machinery.SourceFileLoader(
            "alarms_slice3a_direct_proof",
            str(ROOT / "coordinator/overnight/alarms.py"),
        )
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        direct = importlib.util.module_from_spec(spec)
        loader.exec_module(direct)
        self.assertEqual(direct.cause_of("no board progress for 5 ticks"), "no board progress for <ticks>")
        self.assertEqual(direct.MUTE_SECONDS, core_store.MUTE_SECONDS)


if __name__ == "__main__":
    unittest.main()
