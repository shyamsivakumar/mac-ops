from __future__ import annotations

import ast
import importlib.util
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import Mock, patch

from coordinator.bin import core_store, queue_file, tickets_config

ROOT = Path(__file__).resolve().parents[1]


class CoreStoreLockProof(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def test_exclusive_lock_creates_parent_and_blocks_contenders(self) -> None:
        lock_path = self.root / "nested" / "dir" / "state.lock"
        with core_store.file_lock(lock_path, exclusive=True):
            self.assertTrue(lock_path.is_file())
            with self.assertRaises(BlockingIOError):
                with core_store.file_lock(lock_path, exclusive=True, blocking=False):
                    pass
            with self.assertRaises(BlockingIOError):
                with core_store.file_lock(lock_path, exclusive=False, blocking=False):
                    pass
        with core_store.file_lock(lock_path, exclusive=True, blocking=False):
            pass

    def test_shared_locks_coexist_and_reject_exclusive(self) -> None:
        lock_path = self.root / "shared.lock"
        with core_store.file_lock(lock_path, exclusive=False):
            with core_store.file_lock(lock_path, exclusive=False, blocking=False):
                with self.assertRaises(BlockingIOError):
                    with core_store.file_lock(lock_path, exclusive=True, blocking=False):
                        pass
        with core_store.file_lock(lock_path, exclusive=True, blocking=False):
            pass

    def test_shared_lock_does_not_create_missing_parent(self) -> None:
        missing = self.root / "no-such-dir" / "shared.lock"
        with self.assertRaises(FileNotFoundError):
            with core_store.file_lock(missing, exclusive=False):
                pass
        self.assertFalse(missing.parent.exists())

    def test_shared_lock_on_existing_directory(self) -> None:
        with core_store.file_lock(self.root, exclusive=False, blocking=False):
            pass

    def test_lock_closes_fd_and_unlocks_on_body_error(self) -> None:
        lock_path = self.root / "err.lock"
        closed: list[int] = []
        real_close = os.close

        def track_close(fd: int) -> None:
            closed.append(fd)
            real_close(fd)

        with patch.object(core_store.os, "close", side_effect=track_close):
            with self.assertRaisesRegex(RuntimeError, "boom"):
                with core_store.file_lock(lock_path, exclusive=True):
                    raise RuntimeError("boom")
        self.assertEqual(len(closed), 1)
        with core_store.file_lock(lock_path, exclusive=True, blocking=False):
            pass

    def test_lock_closes_fd_when_flock_fails(self) -> None:
        lock_path = self.root / "flock-err.lock"
        closed: list[int] = []
        real_close = os.close

        def track_close(fd: int) -> None:
            closed.append(fd)
            real_close(fd)

        with patch.object(core_store.fcntl, "flock", side_effect=OSError("flock failed")), \
                patch.object(core_store.os, "close", side_effect=track_close):
            with self.assertRaisesRegex(OSError, "flock failed"):
                with core_store.file_lock(lock_path, exclusive=True):
                    pass
        self.assertEqual(len(closed), 1)


class CoreStoreAtomicWriteProof(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def test_atomic_write_text_creates_parent_fsyncs_and_replaces(self) -> None:
        target = self.root / "sub" / "note.txt"
        fsync_calls: list[int] = []
        real_fsync = os.fsync

        def track_fsync(fd: int) -> None:
            fsync_calls.append(fd)
            real_fsync(fd)

        with patch.object(core_store.os, "fsync", side_effect=track_fsync):
            core_store.atomic_write_text(target, "hello\n")
        self.assertEqual(target.read_text(encoding="utf-8"), "hello\n")
        self.assertEqual(len(fsync_calls), 1)
        self.assertEqual([p.name for p in target.parent.iterdir()], ["note.txt"])

    def test_atomic_write_text_explicit_mode_and_mode_preservation(self) -> None:
        target = self.root / "secret.txt"
        core_store.atomic_write_text(target, "v1", mode=0o640)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)

        core_store.atomic_write_text(target, "v2")
        self.assertEqual(target.read_text(encoding="utf-8"), "v2")
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)

        core_store.atomic_write_text(target, "v3", mode=0o600)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)

    def test_atomic_write_text_cleans_up_temp_on_replace_failure(self) -> None:
        target = self.root / "state.txt"
        target.write_text("original", encoding="utf-8")
        with patch.object(core_store.os, "replace", side_effect=OSError("replace failed")):
            with self.assertRaisesRegex(OSError, "replace failed"):
                core_store.atomic_write_text(target, "updated")
        self.assertEqual(target.read_text(encoding="utf-8"), "original")
        self.assertEqual([p.name for p in self.root.iterdir()], ["state.txt"])

    def test_atomic_write_json_round_trip_and_unserializable_cleanup(self) -> None:
        target = self.root / "data.json"
        payload = {"a": 1, "items": ["x", "y"]}
        core_store.atomic_write_json(target, payload, indent=1, mode=0o644)
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), payload)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)

        with self.assertRaises(TypeError):
            core_store.atomic_write_json(target, {"bad": object()})
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), payload)
        self.assertEqual([p.name for p in self.root.iterdir()], ["data.json"])


class CoreStoreQueueProof(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.primary = self.root / core_store._QUEUE_FILE
        self.previous = self.primary.with_suffix(".json.prev")

    def test_unreadable_is_value_and_runtime_error(self) -> None:
        err = core_store.Unreadable("broken")
        self.assertIsInstance(err, ValueError)
        self.assertIsInstance(err, RuntimeError)

    def test_missing_queue_matches_queue_file(self) -> None:
        loaded = core_store.load_queue(self.root)
        legacy = queue_file.load(self.root)
        self.assertIsInstance(loaded, core_store.Queue)
        assert isinstance(loaded, core_store.Queue)
        assert isinstance(legacy, queue_file.Queue)
        self.assertEqual(loaded.data, legacy.data)
        self.assertEqual(core_store.load_queue_for_dispatch(self.root, Mock()),
                         queue_file.load_for_dispatch(self.root, Mock()))

    def test_valid_queue_preserves_order_and_matches_queue_file(self) -> None:
        items = [
            {"id": 3, "args": {"clientRequestId": "first"}},
            {"id": 2, "args": {"clientRequestId": "second"}},
        ]
        data = {"items": items, "gatedHeads": {"first": 3, "second": {"id": 2}}}
        self.primary.write_text(json.dumps(data), encoding="utf-8")

        loaded = core_store.load_queue(self.root)
        legacy = queue_file.load(self.root)
        assert isinstance(loaded, core_store.Queue)
        assert isinstance(legacy, queue_file.Queue)

        self.assertEqual(loaded.items, legacy.items)
        self.assertEqual(loaded.item_for("second"), legacy.item_for("second"))
        self.assertIsNone(loaded.item_for("missing"))
        self.assertEqual(loaded.queued_ids(), legacy.queued_ids())
        self.assertEqual(loaded.gated_head("first"), legacy.gated_head("first"))
        self.assertEqual(loaded.gated_head("second"), legacy.gated_head("second"))
        self.assertIsNone(loaded.gated_head("missing"))

    def test_corrupt_and_invalid_shapes_match_queue_file(self) -> None:
        for raw in (
            "{",
            "[]",
            json.dumps({"items": {}}),
            json.dumps({"items": [{"id": True, "args": {}}]}),
            json.dumps({"items": [{"id": 1, "args": []}]}),
            json.dumps({"items": [], "gatedHeads": [1]}),
            json.dumps({"items": [], "gatedHeads": {"first": {"id": []}}}),
        ):
            with self.subTest(raw=raw):
                self.primary.write_text(raw, encoding="utf-8")
                loaded = core_store.load_queue(self.root)
                legacy = queue_file.load(self.root)
                self.assertIsInstance(loaded, core_store.Unreadable)
                self.assertIsInstance(legacy, queue_file.Unreadable)
                self.assertEqual(str(loaded), str(legacy))

    def test_read_error_is_unreadable(self) -> None:
        self.primary.mkdir()
        loaded = core_store.load_queue(self.root)
        legacy = queue_file.load(self.root)
        self.assertIsInstance(loaded, core_store.Unreadable)
        self.assertEqual(str(loaded), str(legacy))

    def test_dispatch_fallback_with_and_without_backup(self) -> None:
        self.primary.write_text("{", encoding="utf-8")
        stop_missing = Mock()
        self.assertEqual(core_store.load_queue_for_dispatch(self.root, stop_missing), {"next": 1, "items": []})
        stop_missing.assert_called_once_with("queue.json invalid and no queue.json.prev")

        snapshot = {"next": 2, "items": [{"id": 1}]}
        self.previous.write_text(json.dumps(snapshot), encoding="utf-8")
        stop_backup = Mock()
        self.assertEqual(core_store.load_queue_for_dispatch(self.root, stop_backup), snapshot)
        stop_backup.assert_called_once_with("queue.json is not valid JSON, read queue.json.prev")

    def test_save_queue_backup_dispatch_stopped_and_atomic_failure(self) -> None:
        original = {"next": 2, "items": [{"id": 1}]}
        updated = {"next": 3, "items": [{"id": 2}]}
        core_store.save_queue(core_store.Queue(self.root, original))
        self.assertFalse(self.previous.exists())

        core_store.save_queue(core_store.Queue(self.root, updated))
        loaded = core_store.load_queue(self.root)
        assert isinstance(loaded, core_store.Queue)
        self.assertEqual(loaded.data, updated)
        self.assertEqual(json.loads(self.previous.read_text(encoding="utf-8")), original)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["queue.json", "queue.json.prev"])

        (self.root / "dispatch.stopped").touch()
        core_store.save_queue(core_store.Queue(self.root, {"next": 4, "items": [{"id": 3}]}))
        self.assertEqual(json.loads(self.previous.read_text(encoding="utf-8")), original)

        with patch.object(core_store.os, "replace", side_effect=OSError("replace failed")):
            with self.assertRaisesRegex(OSError, "replace failed"):
                core_store.save_queue(core_store.Queue(self.root, {"next": 5, "items": [{"id": 4}]}))
        after = core_store.load_queue(self.root)
        assert isinstance(after, core_store.Queue)
        self.assertEqual(after.data, {"next": 4, "items": [{"id": 3}]})


class CoreStoreTicketsConfigProof(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name)
        env_patch = patch.dict(os.environ, {"HOME": str(self.home)})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        os.environ.pop("COORDQ_TICKETS_CONFIG", None)
        self.home_file = self.home / ".coordinator" / "tickets.json"
        self.home_file.parent.mkdir()
        self.home_config = {"repos": {"example/home": {"key": "HM"}}}
        self.home_file.write_text(json.dumps(self.home_config), encoding="utf-8")
        self.override_file = self.home / "override.json"

    def test_precedence_and_parity_with_tickets_config(self) -> None:
        self.assertEqual(core_store.tickets_config_path(), tickets_config.path())
        self.assertEqual(core_store.load_tickets_config(), tickets_config.load())
        self.assertEqual(core_store.load_tickets_config(), self.home_config)

        override = {"repos": {"example/override": {"key": "OV"}}}
        self.override_file.write_text(json.dumps(override), encoding="utf-8")
        os.environ["COORDQ_TICKETS_CONFIG"] = str(self.override_file)
        self.assertEqual(core_store.tickets_config_path(), self.override_file)
        self.assertEqual(core_store.tickets_config_path(), tickets_config.path())
        self.assertEqual(core_store.load_tickets_config(), override)

        os.environ.pop("COORDQ_TICKETS_CONFIG")
        self.home_file.unlink()
        expected_checkout = ROOT / "coordinator" / "config" / "tickets.json"
        self.assertEqual(core_store.tickets_config_path(), expected_checkout)
        self.assertEqual(core_store.tickets_config_path(), tickets_config.path())
        self.assertEqual(core_store.load_tickets_config(), tickets_config.load())

    def test_custom_module_file_fallback(self) -> None:
        self.home_file.unlink()
        fake_module = self.home / "repo" / "bin" / "mod.py"
        expected = self.home / "repo" / "config" / "tickets.json"
        expected.parent.mkdir(parents=True)
        expected.write_text(json.dumps({"repos": {"custom/repo": {"key": "CR"}}}), encoding="utf-8")
        self.assertEqual(core_store.tickets_config_path(fake_module), expected.resolve())
        self.assertEqual(core_store.load_tickets_config(fake_module), {"repos": {"custom/repo": {"key": "CR"}}})

    def test_dangling_home_symlink_and_invalid_json_refuse(self) -> None:
        self.home_file.unlink()
        self.home_file.symlink_to(self.override_file)
        self.assertEqual(core_store.tickets_config_path(), self.home_file)
        with self.assertRaises(FileNotFoundError):
            core_store.load_tickets_config()

        self.home_file.unlink()
        self.home_file.write_text("[]", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "must contain a JSON object"):
            core_store.load_tickets_config()

    def test_tier0_purity_stdlib_only_no_subprocess_or_network(self) -> None:
        tree = ast.parse((ROOT / "coordinator/bin/core_store.py").read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "Tier-0 module must not use relative imports")
                if node.module:
                    imported.add(node.module.split(".")[0])
        forbidden = {"subprocess", "urllib", "http", "socket", "queue_file", "tickets_config", "coordq", "journal"}
        self.assertFalse(imported & forbidden, f"forbidden imports: {sorted(imported & forbidden)}")
        coordinator_stems = {p.stem for p in (ROOT / "coordinator").rglob("*") if p.is_file()}
        self.assertFalse(imported & coordinator_stems, f"coordinator imports: {sorted(imported & coordinator_stems)}")
        for name in sorted(imported):
            if name == "__future__":
                continue
            spec = importlib.util.find_spec(name)
            self.assertIsNotNone(spec, f"cannot locate imported module {name}")
            if spec and spec.origin and spec.origin not in ("built-in", "frozen"):
                self.assertFalse(str(Path(spec.origin).resolve()).startswith(str(ROOT.resolve())),
                                 f"repo-local import not allowed: {name}")


if __name__ == "__main__":
    unittest.main()
