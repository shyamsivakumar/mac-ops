from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from coordinator.bin import core_store, queue_file, tickets_config
from scripts import design_matrix

ROOT = Path(__file__).resolve().parents[1]


class QueueFileShimProof(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.primary = self.root / core_store._QUEUE_FILE
        self.previous = self.primary.with_suffix(".json.prev")

    def test_types_and_constants_alias_core_store(self) -> None:
        self.assertIs(queue_file.Unreadable, core_store.Unreadable)
        self.assertIs(queue_file.Queue, core_store.Queue)
        self.assertEqual(queue_file._QUEUE_FILE, core_store._QUEUE_FILE)
        self.assertIs(queue_file.os, core_store.os)
        self.assertTrue(issubclass(queue_file.Unreadable, ValueError))
        self.assertTrue(issubclass(queue_file.Unreadable, RuntimeError))

    def test_load_delegates_to_core_store(self) -> None:
        payload = {"items": [{"id": 7, "args": {"clientRequestId": "req-7"}}]}
        self.primary.write_text(json.dumps(payload), encoding="utf-8")

        with patch.object(core_store, "load_queue", wraps=core_store.load_queue) as spy:
            loaded = queue_file.load(self.root)

        spy.assert_called_once_with(self.root)
        self.assertIsInstance(loaded, core_store.Queue)
        assert isinstance(loaded, core_store.Queue)
        self.assertEqual(loaded.data, payload)

    def test_load_for_dispatch_delegates_to_core_store(self) -> None:
        snapshot = {"next": 2, "items": [{"id": 1}]}
        self.primary.write_text("{", encoding="utf-8")
        self.previous.write_text(json.dumps(snapshot), encoding="utf-8")
        stop_dispatch = Mock()

        with patch.object(
            core_store,
            "load_queue_for_dispatch",
            wraps=core_store.load_queue_for_dispatch,
        ) as spy:
            result = queue_file.load_for_dispatch(self.root, stop_dispatch)

        spy.assert_called_once_with(self.root, stop_dispatch)
        self.assertEqual(result, snapshot)
        stop_dispatch.assert_called_once_with("queue.json is not valid JSON, read queue.json.prev")

    def test_save_delegates_to_core_store_and_preserves_os_replace_patching(self) -> None:
        original = {"next": 2, "items": [{"id": 1}]}
        updated = {"next": 3, "items": [{"id": 2}]}
        first = queue_file.Queue(self.root, original)

        with patch.object(core_store, "save_queue", wraps=core_store.save_queue) as spy:
            queue_file.save(first)
        spy.assert_called_once_with(first)

        with patch.object(queue_file.os, "replace", side_effect=OSError("replace failed")):
            with self.assertRaisesRegex(OSError, "replace failed"):
                queue_file.save(queue_file.Queue(self.root, updated))

        after = queue_file.load(self.root)
        assert isinstance(after, core_store.Queue)
        self.assertEqual(after.data, original)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["queue.json", "queue.json.prev"])


class TicketsConfigShimProof(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name)
        env_patch = patch.dict(os.environ, {"HOME": str(self.home)})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        os.environ.pop("COORDQ_TICKETS_CONFIG", None)

    def test_path_and_load_delegate_to_core_store_with_module_file(self) -> None:
        fake_module = self.home / "checkout" / "bin" / "tickets_config.py"
        expected_cfg = self.home / "checkout" / "config" / "tickets.json"
        expected_cfg.parent.mkdir(parents=True)
        expected_data = {"repos": {"example/shim": {"key": "SH"}}}
        expected_cfg.write_text(json.dumps(expected_data), encoding="utf-8")

        with patch.object(tickets_config, "__file__", str(fake_module)):
            with patch.object(
                core_store,
                "tickets_config_path",
                wraps=core_store.tickets_config_path,
            ) as path_spy:
                resolved = tickets_config.path()
            path_spy.assert_called_once_with(str(fake_module))
            self.assertEqual(resolved, expected_cfg.resolve())

            with patch.object(
                core_store,
                "load_tickets_config",
                wraps=core_store.load_tickets_config,
            ) as load_spy:
                loaded = tickets_config.load()
            load_spy.assert_called_once_with(str(fake_module))
            self.assertEqual(loaded, expected_data)

    def test_dangling_home_symlink_and_invalid_json_propagate_core_store_errors(self) -> None:
        home_cfg = self.home / ".coordinator" / "tickets.json"
        home_cfg.parent.mkdir()
        home_cfg.symlink_to(self.home / "missing.json")
        self.assertEqual(tickets_config.path(), home_cfg)
        with self.assertRaises(FileNotFoundError):
            tickets_config.load()

        home_cfg.unlink()
        home_cfg.write_text("[]", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "must contain a JSON object"):
            tickets_config.load()


class ScriptImportAndDesignMatrixTier0Proof(unittest.TestCase):
    def test_script_mode_imports_resolve_core_store(self) -> None:
        code = (
            "import core_store, queue_file, tickets_config; "
            "assert queue_file.Unreadable is core_store.Unreadable; "
            "assert queue_file.Queue is core_store.Queue; "
            "assert tickets_config.path() == core_store.tickets_config_path(tickets_config.__file__)"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(ROOT),
            env={**os.environ, "PYTHONPATH": str(ROOT / "coordinator" / "bin")},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_core_store_registered_in_tier_zero(self) -> None:
        self.assertIn("core_store", design_matrix.TIERS[0].split())
        self.assertEqual(design_matrix.TIER.get("core_store"), 0)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_store.py")), 0)

        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/bin/queue_file.py"), Path("coordinator/bin/core_store.py")),
            rows,
        )
        self.assertIn(
            ("import", Path("coordinator/bin/tickets_config.py"), Path("coordinator/bin/core_store.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/bin/queue_file.py -> coordinator/bin/core_store.py", findings)
        self.assertNotIn("import coordinator/bin/tickets_config.py -> coordinator/bin/core_store.py", findings)


if __name__ == "__main__":
    unittest.main()
