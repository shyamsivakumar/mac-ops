from __future__ import annotations

import ast
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coordinator.bin import core_stall
from coordinator.overnight import stall
from scripts import design_matrix, part_map_check
BIN_DIR = ROOT / "coordinator" / "bin"
OVERNIGHT_DIR = ROOT / "coordinator" / "overnight"

PURE_SYMBOLS = (
    "STALL_CAP",
    "ALERT_ID",
    "new_state",
    "state_path",
    "marker",
    "moved",
    "pending",
    "board_pending",
    "observe",
    "prune",
    "arrived",
    "board",
    "delivered",
    "continues",
    "alarm_cause",
)


class CoreStallShimDelegationProof(unittest.TestCase):
    def test_stall_delegates_every_pure_symbol_directly_to_core_stall(self) -> None:
        self.assertEqual(len(PURE_SYMBOLS), 15)
        self.assertIs(stall.core_stall, core_stall)
        for name in PURE_SYMBOLS:
            with self.subTest(symbol=name):
                self.assertIs(getattr(stall, name), getattr(core_stall, name))

    def test_no_local_pure_defs_or_unused_imports_remain_in_stall(self) -> None:
        source = (OVERNIGHT_DIR / "stall.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        top_defs = {
            node.name
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.assertEqual(top_defs, {"alert"})
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertNotIn("datetime", imported)
        self.assertNotIn("json", imported)

    def test_import_modes_checkout_only_flat_installed_and_source_file_loader(self) -> None:
        symbols_literal = repr(PURE_SYMBOLS)
        with tempfile.TemporaryDirectory(prefix="stall-shim-modes-") as tmp:
            scratch = Path(tmp)
            base_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}

            # 1. Checkout-only sys.path: ONLY coordinator/overnight on PYTHONPATH
            checkout_env = {**base_env, "PYTHONPATH": str(OVERNIGHT_DIR)}
            checkout_probe = (
                "import stall, core_stall; "
                "assert stall.core_stall is core_stall; "
                f"assert all(getattr(stall, n) is getattr(core_stall, n) for n in {symbols_literal}); "
                "st = stall.new_state(); "
                "ev = stall.observe(st, 'r#1', stall.marker('a', '1'), cap=1); "
                "print(ev['kind'], stall.ALERT_ID)"
            )
            res = subprocess.run(
                [sys.executable, "-B", "-c", checkout_probe],
                cwd=str(scratch),
                env=checkout_env,
                capture_output=True,
                text=True,
                timeout=10,
                stdin=subprocess.DEVNULL,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout.strip(), "item factory-overnight-stall")

            # 2. Flat-installed mode (~/.local/bin layout: no sibling bin/ dir)
            flat = scratch / "flat_bin"
            flat.mkdir()
            for src in (
                OVERNIGHT_DIR / "stall.py",
                OVERNIGHT_DIR / "alarms.py",
                BIN_DIR / "core_stall.py",
                BIN_DIR / "core_store.py",
                BIN_DIR / "journal.py",
            ):
                shutil.copy2(src, flat / src.name)
            flat_env = {**base_env, "PYTHONPATH": str(flat)}
            flat_probe = (
                "from pathlib import Path; import stall, core_stall; "
                f"flat = Path({str(flat)!r}).resolve(); "
                "assert Path(stall.__file__).resolve().parent == flat; "
                "assert Path(core_stall.__file__).resolve().parent == flat; "
                "assert stall.core_stall is core_stall; "
                f"assert all(getattr(stall, n) is getattr(core_stall, n) for n in {symbols_literal}); "
                "print(stall.STALL_CAP, stall.alarm_cause('idle', {'items': {'x#1': {'stalled': True}}}))"
            )
            res_flat = subprocess.run(
                [sys.executable, "-B", "-c", flat_probe],
                cwd=str(scratch),
                env=flat_env,
                capture_output=True,
                text=True,
                timeout=10,
                stdin=subprocess.DEVNULL,
            )
            self.assertEqual(res_flat.returncode, 0, res_flat.stderr)
            self.assertEqual(res_flat.stdout.strip(), "3 idle | stalled: x#1")

            # 3. SourceFileLoader on checkout stall.py with clean sys.path
            loader_probe = (
                "from importlib.machinery import SourceFileLoader; "
                f"mod = SourceFileLoader('stall_direct', {str(OVERNIGHT_DIR / 'stall.py')!r}).load_module(); "
                "import core_stall; "
                "assert mod.core_stall is core_stall; "
                f"assert all(getattr(mod, n) is getattr(core_stall, n) for n in {symbols_literal}); "
                "print(mod.STALL_CAP, mod.ALERT_ID)"
            )
            res_loader = subprocess.run(
                [sys.executable, "-B", "-c", loader_probe],
                cwd=str(scratch),
                env=base_env,
                capture_output=True,
                text=True,
                timeout=10,
                stdin=subprocess.DEVNULL,
            )
            self.assertEqual(res_loader.returncode, 0, res_loader.stderr)
            self.assertEqual(res_loader.stdout.strip(), "3 factory-overnight-stall")

            # 4. SourceFileLoader on flat-installed stall.py with clean sys.path
            flat_loader_probe = (
                "from importlib.machinery import SourceFileLoader; "
                "from pathlib import Path; "
                f"mod = SourceFileLoader('stall_flat_direct', {str(flat / 'stall.py')!r}).load_module(); "
                "import core_stall; "
                f"assert Path(core_stall.__file__).resolve().parent == Path({str(flat)!r}).resolve(); "
                "assert mod.core_stall is core_stall; "
                f"assert all(getattr(mod, n) is getattr(core_stall, n) for n in {symbols_literal}); "
                "print(mod.ALERT_ID)"
            )
            res_flat_loader = subprocess.run(
                [sys.executable, "-B", "-c", flat_loader_probe],
                cwd=str(scratch),
                env=base_env,
                capture_output=True,
                text=True,
                timeout=10,
                stdin=subprocess.DEVNULL,
            )
            self.assertEqual(res_flat_loader.returncode, 0, res_flat_loader.stderr)
            self.assertEqual(res_flat_loader.stdout.strip(), "factory-overnight-stall")

    def test_design_matrix_registers_core_stall_tier0_without_violations(self) -> None:
        self.assertIn("core_stall", design_matrix.TIERS[0].split())
        self.assertEqual(design_matrix.TIER.get("core_stall"), 0)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_stall.py")), 0)

        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/overnight/stall.py"), Path("coordinator/bin/core_stall.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/overnight/stall.py -> coordinator/bin/core_stall.py", findings)
        self.assertEqual(part_map_check.main([]), 0)

    def test_alert_adapter_raises_mutes_and_handles_failures(self) -> None:
        self.assertIsInstance(stall.BOARD_FILE, str)
        with tempfile.TemporaryDirectory(prefix="stall-alert-proof-") as tmp:
            root = Path(tmp)
            board = root / "decisions.json"
            mute = root / "mute-state.json"
            board.write_text('{"items": []}', encoding="utf-8")
            env = {
                "COORD_JOURNAL_DIR": str(root / "journal"),
                "COORD_INBOX_HOOK": "off",
                "COORDINATOR_OWNER_BOARD": "",
            }
            with patch.dict(os.environ, env), patch.object(stall.alarms, "MUTE_PATH", str(mute)):
                out_path, status = stall.alert("board idle 3/3", cause="board idle | stalled: a/r#1", path=board)
                self.assertEqual((out_path, status), (str(board), "wrote"))
                owner_board = root / "mac-ops-owner.json"
                items = json.loads(owner_board.read_text(encoding="utf-8"))["items"]
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0]["id"], core_stall.ALERT_ID)
                self.assertEqual(items[0]["why"], "board idle 3/3")

                self.assertEqual(stall.alarms.main(["ack", stall.ALERT_ID, items[0]["cause"]]), 0)
                self.assertEqual(
                    stall.alert("board idle 3/3", cause="board idle | stalled: a/r#1", path=board),
                    ("", "quiet"),
                )

                with patch.object(stall.alarms, "route_update", return_value="failed"):
                    self.assertEqual(
                        stall.alert("board idle 3/3", cause="different cause", path=board),
                        ("", "failed"),
                    )

                buf = io.StringIO()
                with (
                    patch.object(stall.alarms, "decide_and_publish", side_effect=lambda _id, _c, pub: pub("unchecked") or "unchecked"),
                    patch.object(stall.alarms, "route_update", return_value="wrote"),
                    redirect_stdout(buf),
                ):
                    self.assertEqual(stall.alert("board idle 3/3", path=board), (str(board), "wrote"))
                self.assertIn("alarm key could not be written", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
