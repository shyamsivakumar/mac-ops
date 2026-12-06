from __future__ import annotations

import ast
import calendar
from contextlib import redirect_stderr
import fcntl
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

DIRECT_CONSTANTS: tuple[tuple[str, str], ...] = (
    ("VERSION", "JOURNAL_VERSION"),
    ("COMMON", "JOURNAL_COMMON"),
    ("INBOX_WAIT", "JOURNAL_INBOX_WAIT"),
    ("LEGACY_DIR", "JOURNAL_LEGACY_DIR"),
    ("DEFAULT_DIR", "JOURNAL_DEFAULT_DIR"),
    ("SIDE_EFFECT_WINDOW", "JOURNAL_SIDE_EFFECT_WINDOW"),
)
DIRECT_ALIASES: tuple[tuple[str, str], ...] = (
    ("_merge_file", "merge_journal_file"),
    ("_migrate_legacy", "migrate_legacy_journal"),
)
WRAPPED_DELEGATIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("runner_port_enabled", ("runner_port_enabled",)),
    ("journal_dir", ("resolve_journal_dir",)),
    ("journal_path", ("journal_month_filename",)),
    ("installation_receipt", ("read_installation_receipt",)),
    ("factory_experiments", ("load_factory_experiments",)),
    ("factory_state_dir", ("factory_state_dir",)),
    ("factory_state", ("load_factory_state",)),
    ("assigned_arm", ("parse_ticket_number", "journal_event_files", "read_journal_lines", "find_assigned_arm")),
    ("emit", ("build_journal_row", "append_journal_row", "has_merged_row")),
    ("replay_spool", ("journal_spool_path",)),
    ("_decision_months", ("journal_month_paths",)),
    ("latest_decision", ("read_journal_lines", "latest_decision_in_lines")),
    ("recent_rows", ("journal_month_paths", "parse_jsonl_rows")),
)
BACKEND_WORD_RE = re.compile(r"(?i)\b(?:amp|t3|claude|codex|orb|pi)\b")


class CoreStoreJournalCDelegationAndPurityProof(unittest.TestCase):
    def test_journal_delegates_slice4c_without_duplicate_bodies(self) -> None:
        for journal_name, store_name in DIRECT_CONSTANTS:
            with self.subTest(constant=journal_name, core_store=store_name):
                self.assertEqual(getattr(journal, journal_name), getattr(core_store, store_name))

        for journal_name, store_name in DIRECT_ALIASES:
            with self.subTest(alias=journal_name, core_store=store_name):
                self.assertTrue(hasattr(core_store, store_name), f"core_store missing {store_name}")
                self.assertIs(getattr(journal, journal_name), getattr(core_store, store_name))

        journal_src = (ROOT / "coordinator/bin/journal.py").read_text(encoding="utf-8")
        tree = ast.parse(journal_src)
        local_defs = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        for journal_name, _ in DIRECT_ALIASES:
            self.assertNotIn(journal_name, local_defs, f"journal.py must not locally define {journal_name}")

        imported = {
            alias.name
            for node in tree.body
            if isinstance(node, ast.Import)
            for alias in node.names
        }
        self.assertFalse(imported & {"calendar", "glob", "json"}, f"unexpected imports left in journal.py: {imported}")
        all_calls = {ast.unparse(call.func) for call in ast.walk(tree) if isinstance(call, ast.Call)}
        for duplicated in ("fcntl.flock", "calendar.timegm", "glob.glob"):
            self.assertNotIn(duplicated, all_calls, f"journal.py still duplicates {duplicated}")

        for wrapper_name, store_names in WRAPPED_DELEGATIONS:
            with self.subTest(wrapper=wrapper_name, targets=store_names):
                self.assertIn(wrapper_name, local_defs)
                calls = {ast.unparse(call.func) for call in ast.walk(local_defs[wrapper_name]) if isinstance(call, ast.Call)}
                for store_name in store_names:
                    self.assertTrue(hasattr(core_store, store_name), f"core_store missing {store_name}")
                    self.assertIn(f"core_store.{store_name}", calls)

    def test_core_store_tier0_purity_and_design_matrix(self) -> None:
        src = (ROOT / "coordinator/bin/core_store.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        defined = {node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        for methods in design_matrix.WRITES.values():
            for method in methods.split():
                self.assertNotIn(method.split(".")[-1], defined)
                self.assertIsNone(re.search(rf"\b{re.escape(method)}\b", src))

        self.assertIsNone(case_core_names_no_backend.BACKEND.search(src))
        self.assertIsNone(BACKEND_WORD_RE.search(src))

        stdlib = getattr(sys, "stdlib_module_names", None)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    mod = alias.name.split(".")[0]
                    self.assertNotIn(mod, {"subprocess", "urllib", "http", "socket", "journal"})
                    if stdlib is not None:
                        self.assertIn(mod, stdlib)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                if node.module:
                    mod = node.module.split(".")[0]
                    if stdlib is not None:
                        self.assertIn(mod, stdlib)

        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_store.py")), 0)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/journal.py")), 0)
        rows = design_matrix.measure()
        self.assertNotIn("import coordinator/bin/journal.py -> coordinator/bin/core_store.py", design_matrix.violations(rows))


class CoreStoreJournalCHelpersProof(unittest.TestCase):
    def test_runner_port_enabled_and_installation_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "tickets.json"
            self.assertFalse(core_store.runner_port_enabled(cfg))
            for raw, expected in (
                ('{"RUNNER_PORT": true}', True),
                ('{"RUNNER_PORT": false}', False),
                ('{"RUNNER_PORT": 1}', False),
                ("{}", False),
                ("[]", False),
                ("{bad", False),
            ):
                with self.subTest(raw=raw):
                    cfg.write_text(raw, encoding="utf-8")
                    self.assertIs(core_store.runner_port_enabled(cfg), expected)
                    with patch.dict(os.environ, {"COORDQ_TICKETS_CONFIG": str(cfg)}):
                        self.assertIs(journal.runner_port_enabled(), expected)

            receipt = Path(tmp) / "receipt.json"
            self.assertEqual(core_store.read_installation_receipt(receipt), {})
            receipt.write_text(json.dumps({"source_sha": "deadbeef", "manifest": {"control": "m0"}}), encoding="utf-8")
            self.assertEqual(
                core_store.read_installation_receipt(receipt),
                {"source_sha": "deadbeef", "manifest": {"control": "m0"}},
            )

    def test_merge_lines_merge_file_migrate_and_resolve_dir(self) -> None:
        self.assertEqual(
            core_store.merge_journal_lines(["a\n", "b\n"], ["b\n", "c\n", "a\n", "d\n"]),
            ["a\n", "b\n", "c\n", "d\n"],
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old, new = root / "old", root / "new"
            # Non-existent old directory is a no-op and does not create new.
            core_store.migrate_legacy_journal(new, old)
            self.assertFalse(new.exists())

            old.mkdir()
            new.mkdir()
            (old / "events-2026-11.jsonl").write_text('{"a":1}\n{"b":2}\n', encoding="utf-8")
            (old / "events-2026-10.jsonl").write_text('{"z":0}\n', encoding="utf-8")
            (old / "ignored.txt").write_text("skip\n", encoding="utf-8")
            (new / "events-2026-11.jsonl").write_text('{"b":2}\n{"c":3}\n', encoding="utf-8")

            core_store.migrate_legacy_journal(new, old)
            self.assertEqual(
                (new / "events-2026-11.jsonl").read_text(encoding="utf-8").splitlines(),
                ['{"a":1}', '{"b":2}', '{"c":3}'],
            )
            self.assertEqual((new / "events-2026-10.jsonl").read_text(encoding="utf-8"), '{"z":0}\n')
            self.assertFalse((new / "ignored.txt").exists())
            self.assertFalse((new / "events-2026-11.jsonl.tmp").exists())
            self.assertTrue((new / ".migrated").exists())

            # Second run short-circuits via .migrated marker even if another old file appears.
            (old / "events-2026-09.jsonl").write_text('{"late":1}\n', encoding="utf-8")
            core_store.migrate_legacy_journal(new, old)
            self.assertFalse((new / "events-2026-09.jsonl").exists())

            # resolve_journal_dir honors COORD_JOURNAL_DIR and calls migrate only once per default_dir.
            calls: list[tuple[str, str]] = []
            migrated: set[str] = set()
            with patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(root / "override")}):
                self.assertEqual(
                    core_store.resolve_journal_dir(str(new), str(old), migrated, lambda a, b: calls.append((a, b))),
                    str(root / "override"),
                )
            self.assertEqual(calls, [])
            with patch.dict(os.environ, {"COORD_JOURNAL_DIR": ""}, clear=False):
                first = core_store.resolve_journal_dir(str(new), str(old), migrated, lambda a, b: calls.append((a, b)))
                second = core_store.resolve_journal_dir(str(new), str(old), migrated, lambda a, b: calls.append((a, b)))
            self.assertEqual((first, second), (str(new), str(new)))
            self.assertEqual(calls, [(str(new), str(old))])

    def test_utc_month_paths_spool_event_files_read_lines_and_ticket_parse(self) -> None:
        jan1 = float(calendar.timegm((2026, 1, 1, 0, 0, 5)))
        self.assertEqual(core_store.journal_month_filename(jan1), "events-2026-01.jsonl")
        self.assertEqual(core_store.journal_month_filename(core_store.journal_prev_month_ts(jan1)), "events-2025-12.jsonl")

        mar1_leap = float(calendar.timegm((2024, 3, 1, 12, 0, 0)))
        self.assertEqual(core_store.journal_month_filename(core_store.journal_prev_month_ts(mar1_leap)), "events-2024-02.jsonl")

        self.assertEqual(
            core_store.journal_month_paths("/tmp/j", jan1),
            ("/tmp/j/events-2025-12.jsonl", "/tmp/j/events-2026-01.jsonl"),
        )
        self.assertEqual(
            core_store.journal_month_paths("/tmp/j", jan1, newest_first=True),
            ("/tmp/j/events-2026-01.jsonl", "/tmp/j/events-2025-12.jsonl"),
        )
        # Callable base returning a constant path deduplicates oldest-first and preserves 2-tuple newest-first.
        self.assertEqual(core_store.journal_month_paths(lambda _ts: "/tmp/same.jsonl", jan1), ("/tmp/same.jsonl",))
        self.assertEqual(
            core_store.journal_month_paths(lambda _ts: "/tmp/same.jsonl", jan1, newest_first=True),
            ("/tmp/same.jsonl", "/tmp/same.jsonl"),
        )

        with patch.dict(os.environ, {"COORD_JOURNAL_DIR": "/tmp/custom-j"}):
            self.assertEqual(core_store.journal_spool_path(), os.path.abspath("/tmp/custom-j") + ".spool")
        with patch.dict(os.environ, {"COORD_JOURNAL_DIR": ""}, clear=False):
            self.assertEqual(core_store.journal_spool_path("/tmp/fallback-j"), os.path.abspath("/tmp/fallback-j") + ".spool")

        self.assertEqual(core_store.parse_ticket_number(42), 42)
        self.assertEqual(core_store.parse_ticket_number("7"), 7)
        for bad in (None, "abc", "", [], {}):
            self.assertIsNone(core_store.parse_ticket_number(bad))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "events-2026-01.jsonl").write_text("line1\n", encoding="utf-8")
            (root / "events-2026-02.jsonl").write_bytes(b"\xff\xfe\n")
            (root / "other.jsonl").write_text("x\n", encoding="utf-8")
            self.assertEqual(
                [Path(p).name for p in core_store.journal_event_files(root)],
                ["events-2026-01.jsonl", "events-2026-02.jsonl"],
            )
            self.assertEqual(
                [Path(p).name for p in core_store.journal_event_files(root, reverse=True)],
                ["events-2026-02.jsonl", "events-2026-01.jsonl"],
            )
            self.assertEqual(core_store.read_journal_lines(root / "events-2026-01.jsonl"), (["line1\n"], None))
            self.assertEqual(core_store.read_journal_lines(root / "missing.jsonl"), (None, None))
            bad_lines, bad_err = core_store.read_journal_lines(root / "events-2026-02.jsonl", encoding="utf-8")
            self.assertIsNone(bad_lines)
            self.assertIsNotNone(bad_err)
            rep_lines, rep_err = core_store.read_journal_lines(
                root / "events-2026-02.jsonl", encoding="utf-8", errors="replace"
            )
            self.assertIsNone(rep_err)
            self.assertEqual(len(rep_lines or []), 1)
            dir_lines, dir_err = core_store.read_journal_lines(root)
            self.assertIsNone(dir_lines)
            self.assertIsNotNone(dir_err)

    def test_factory_experiments_and_factory_state_loaders(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_bin = root / "coord" / "bin"
            fake_bin.mkdir(parents=True)
            fake_mod = fake_bin / "journal.py"
            fake_mod.write_text("", encoding="utf-8")
            home = root / "home"
            home.mkdir()

            with patch.dict(os.environ, {"HOME": str(home)}):
                self.assertEqual(core_store.load_factory_experiments(fake_mod), ([], []))

                # Falls back to ~/.coordinator/factory.json when repo config absent.
                home_cfg = home / ".coordinator" / "factory.json"
                home_cfg.parent.mkdir()
                home_cfg.write_text(json.dumps({"experiments": [{"name": "e1", "side": "builder", "split": 50}]}), encoding="utf-8")
                kept, notes = core_store.load_factory_experiments(fake_mod)
                self.assertEqual([e["name"] for e in kept], ["e1"])
                self.assertEqual(notes, [])

                # Repo config takes precedence over home config and reports invalid JSON cleanly.
                repo_cfg = root / "coord" / "config" / "factory.json"
                repo_cfg.parent.mkdir()
                repo_cfg.write_text("{bad-json", encoding="utf-8")
                kept_bad, notes_bad = core_store.load_factory_experiments(fake_mod)
                self.assertEqual(kept_bad, [])
                self.assertEqual(len(notes_bad), 1)
                self.assertIn("unreadable, no experiment registered", notes_bad[0])

                repo_cfg.write_text("[]", encoding="utf-8")
                kept_list, notes_list = core_store.load_factory_experiments(fake_mod)
                self.assertEqual(kept_list, [])
                self.assertEqual(len(notes_list), 1)
                self.assertIn("unreadable, no experiment registered", notes_list[0])

            # factory_state_dir + load_factory_state
            state_dir = root / "state"
            state_dir.mkdir()
            with patch.dict(os.environ, {"COORD_FACTORY_DIR": str(state_dir)}):
                self.assertEqual(core_store.factory_state_dir(), str(state_dir))
                self.assertEqual(journal.factory_state_dir(), str(state_dir))
            self.assertEqual(core_store.load_factory_state(state_dir), ({}, None))

            state_file = state_dir / "state.json"
            state_file.write_text(json.dumps({"e1": {"state": "promoted"}}), encoding="utf-8")
            self.assertEqual(core_store.load_factory_state(state_dir), ({"e1": {"state": "promoted"}}, None))

            state_file.write_text("{broken", encoding="utf-8")
            st_bad, note_bad = core_store.load_factory_state(state_dir)
            self.assertIsNone(st_bad)
            self.assertIn("unreadable, no promotion applies", note_bad or "")

            state_file.write_text("[1, 2]", encoding="utf-8")
            st_list, note_list = core_store.load_factory_state(state_dir)
            self.assertIsNone(st_list)
            self.assertIn("is not an object, no promotion applies", note_list or "")

    def test_append_journal_row_dedupes_merged_across_month_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            jdir = Path(tmp) / "journal"
            dec_ts = float(calendar.timegm((2025, 12, 31, 23, 59, 0)))
            jan_ts = float(calendar.timegm((2026, 1, 1, 0, 1, 0)))
            path_for = lambda ts: str(jdir / core_store.journal_month_filename(ts))

            row1, line1 = core_store.build_journal_row("merged", "lane", dec_ts, {"repo": "o/r", "pr": 42})
            self.assertIs(core_store.append_journal_row(row1, line1, jdir, path_for), row1)

            # Same (repo, pr) merged in next UTC month must be deduplicated against prior month file.
            row2, line2 = core_store.build_journal_row("merged", "lane", jan_ts, {"repo": "o/r", "pr": 42})
            self.assertIsNone(core_store.append_journal_row(row2, line2, jdir, path_for))

            # Different PR in January writes cleanly with custom write and lock args.
            writes: list[bytes] = []
            row3, line3 = core_store.build_journal_row("merged", "lane", jan_ts, {"repo": "o/r", "pr": 43})

            def capture_write(fd: int, payload: bytes) -> int:
                writes.append(payload)
                return os.write(fd, payload)

            self.assertIs(
                core_store.append_journal_row(row3, line3, jdir, path_for, write=capture_write, lock=fcntl.LOCK_EX),
                row3,
            )
            self.assertEqual(len(writes), 1)
            self.assertEqual(json.loads(writes[0])["pr"], 43)


class CoreStoreJournalCMonkeypatchSeamsProof(unittest.TestCase):
    def test_journal_monkeypatch_seams_and_error_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jdir = root / "journal"
            dec_ts = float(calendar.timegm((2025, 12, 31, 23, 59, 0)))
            jan_ts = float(calendar.timegm((2026, 1, 1, 0, 1, 0)))

            # DEFAULT_DIR / LEGACY_DIR / _MIGRATED / _migrate_legacy seams on journal_dir().
            migrated_calls: list[tuple[str, str]] = []
            local_migrated: set[str] = set()
            with patch.dict(os.environ, {"COORD_JOURNAL_DIR": ""}, clear=False), \
                 patch.object(journal, "DEFAULT_DIR", str(jdir)), \
                 patch.object(journal, "LEGACY_DIR", str(root / "legacy")), \
                 patch.object(journal, "_MIGRATED", local_migrated), \
                 patch.object(journal, "_migrate_legacy", side_effect=lambda a, b: migrated_calls.append((a, b))):
                self.assertEqual(journal.journal_dir(), str(jdir))
                self.assertEqual(journal.journal_dir(), str(jdir))
            self.assertEqual(migrated_calls, [(str(jdir), str(root / "legacy"))])

            # factory_state_dir seam + _note deduplication on factory_state().
            bad_state_dir = root / "bad_state"
            bad_state_dir.mkdir()
            (bad_state_dir / "state.json").write_text("[]", encoding="utf-8")
            journal._NOTED.clear()
            err = StringIO()
            with patch.object(journal, "factory_state_dir", return_value=str(bad_state_dir)), redirect_stderr(err):
                self.assertIsNone(journal.factory_state())
                self.assertIsNone(journal.factory_state())
            self.assertEqual(err.getvalue().count("is not an object, no promotion applies"), 1)

            # journal_dir + time.time + installation_receipt + os.write failure seams on emit / recent_rows / latest_decision.
            with patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(jdir), "COORD_INBOX_HOOK": "off"}), \
                 patch.object(journal, "installation_receipt", return_value={"source_sha": "abc", "manifest": {"control": "m1"}}):
                with patch.object(journal.time, "time", return_value=dec_ts):
                    dec_rec = journal.record_decision("subj-c", "yes", "u", "cli")
                    self.assertIsNotNone(dec_rec)
                with patch.object(journal.time, "time", return_value=jan_ts):
                    self.assertEqual(journal.latest_decision("subj-c")["answer"], "yes")
                    self.assertIsNotNone(journal.emit("launched", "coordq", repo="o/r", ticket=5))
                    rows = list(journal.recent_rows())
                    self.assertEqual([r["event"] for r in rows], ["decision", "launched"])

                err_write = StringIO()
                with patch.object(os, "write", side_effect=OSError("disk full")), redirect_stderr(err_write):
                    self.assertIsNone(journal.emit("launched", "coordq", repo="o/r", ticket=6))
                self.assertIn("launched not written: disk full", err_write.getvalue())

                # Unreadable decision file (directory at journal_path) prints error and returns None.
                err_read = StringIO()
                unreadable_dir = root / "is-a-dir"
                unreadable_dir.mkdir()
                with patch.object(journal, "_decision_months", return_value=(str(unreadable_dir),)), redirect_stderr(err_read):
                    self.assertIsNone(journal.latest_decision("subj-c"))
                self.assertIn("decision not read", err_read.getvalue())


class CoreStoreJournalCImportModeProof(unittest.TestCase):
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

    def test_package_script_and_source_file_loader_parity(self) -> None:
        aliases = repr(DIRECT_ALIASES)
        consts = repr(DIRECT_CONSTANTS)
        self.assertEqual(
            self._run_probe(
                "from coordinator.bin import core_store, journal; "
                f"assert all(getattr(journal, a) is getattr(core_store, b) for a, b in {aliases}); "
                f"assert all(getattr(journal, a) == getattr(core_store, b) for a, b in {consts}); "
                "print(core_store.journal_month_filename(0.0))",
                cwd=ROOT,
                pythonpath=str(ROOT),
            ),
            "events-1970-01.jsonl",
        )
        self.assertEqual(
            self._run_probe(
                "import core_store, journal; "
                f"assert all(getattr(journal, a) is getattr(core_store, b) for a, b in {aliases}); "
                f"assert all(getattr(journal, a) == getattr(core_store, b) for a, b in {consts}); "
                "print(journal.SIDE_EFFECT_WINDOW)",
                cwd=Path(BIN_DIR),
                pythonpath=BIN_DIR,
            ),
            "600",
        )
        journal_path = str(ROOT / "coordinator/bin/journal.py")
        with tempfile.TemporaryDirectory() as empty_cwd:
            self.assertEqual(
                self._run_probe(
                    "import importlib.machinery, importlib.util; "
                    f"loader = importlib.machinery.SourceFileLoader('journal_slice4c_probe', {journal_path!r}); "
                    "spec = importlib.util.spec_from_loader(loader.name, loader); "
                    "mod = importlib.util.module_from_spec(spec); "
                    "loader.exec_module(mod); "
                    "import core_store; "
                    f"assert all(getattr(mod, a) is getattr(core_store, b) for a, b in {aliases}); "
                    f"assert all(getattr(mod, a) == getattr(core_store, b) for a, b in {consts}); "
                    "print(mod.INBOX_WAIT)",
                    cwd=Path(empty_cwd),
                    pythonpath=None,
                ),
                "2",
            )


if __name__ == "__main__":
    unittest.main()
