"""Proof tests and real journal replay for Harness v2 cutover in install_coordinator.py (Refs #2119)."""
from __future__ import annotations

import ast
import contextlib
import datetime
import gzip
import importlib.util
import io
import json
import os
import plistlib
import pwd
import signal
import subprocess
import sys
import tempfile
import tokenize
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import install_coordinator  # noqa: E402
from coordinator.v2 import gate, journal, land  # noqa: E402

V2_DIR = ROOT / "coordinator" / "v2"
JOURNAL_REL = Path(".local") / "state" / "coordinator" / "journal" / "events-2026-12.jsonl"
FALLBACK_FIXTURE = ROOT / "evidence" / "MO-2117" / "journal-2026-12-05-06.jsonl.gz"
HEAD_SHA = "a" * 40
PR_HEAD = "b" * 40


def resolve_journal_path() -> Path:
    override = os.environ.get("V2_CUTOVER_JOURNAL")
    if override:
        return Path(override)
    for home in (Path.home(), Path(pwd.getpwuid(os.getuid()).pw_dir)):
        cand = home / JOURNAL_REL
        if cand.is_file():
            return cand
    return FALLBACK_FIXTURE


def _materialize_journal(source: Path, dest_dir: Path) -> Path:
    if source.suffix != ".gz":
        return source
    out = dest_dir / "events-2026-12.jsonl"
    with gzip.open(source, "rb") as src_fh, open(out, "wb") as dst_fh:
        dst_fh.write(src_fh.read())
    return out


def _utc_ts(year: int, month: int, day: int, hh: int = 0, mm: int = 0, ss: int = 0) -> float:
    return datetime.datetime(year, month, day, hh, mm, ss, tzinfo=datetime.timezone.utc).timestamp()


def _count_python_lines(folder: Path) -> tuple[int, int, int]:
    files = sorted(folder.rglob("*.py"))
    raw_total = code_total = 0
    for path in files:
        text = path.read_text(encoding="utf-8")
        raw_total += len(text.splitlines())
        lines: set[int] = set()
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type not in (
                tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE,
                tokenize.ENDMARKER, tokenize.INDENT, tokenize.DEDENT, tokenize.ENCODING,
            ):
                lines.update(range(tok.start[0], tok.end[0] + 1))
        code_total += len(lines)
    return len(files), raw_total, code_total


class FakeLaunchd:
    """In-memory launchctl state machine for testing v2 cutover without touching host launchd."""

    def __init__(
        self,
        *,
        loaded: set[str] | None = None,
        disabled: set[str] | None = None,
        fail_bootout: set[str] | None = None,
        print_sequence: dict[str, list[int]] | None = None,
    ) -> None:
        self.loaded: set[str] = set(loaded or ())
        self.disabled: set[str] = set(disabled or ())
        self.fail_bootout: set[str] = set(fail_bootout or ())
        self.print_sequence: dict[str, list[int]] = {
            k: list(v) for k, v in (print_sequence or {}).items()
        }
        self.calls: list[list[str]] = []

    def _label_from_service(self, service: str) -> str:
        return service.rsplit("/", 1)[-1]

    def run_subprocess(self, real_run):
        def dispatch(argv, *args, **kwargs):
            if not argv or Path(argv[0]).name != "launchctl":
                return real_run(argv, *args, **kwargs)
            self.calls.append(list(argv))
            sub = argv[1]
            if sub == "list" and len(argv) == 2:
                out = "PID\tStatus\tLabel\n" + "".join(f"-\t0\t{lbl}\n" for lbl in sorted(self.loaded))
                return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")
            if sub == "list" and len(argv) == 3:
                lbl = argv[2]
                return subprocess.CompletedProcess(argv, 0 if lbl in self.loaded else 113, stdout="", stderr="")
            if sub == "print-disabled":
                out = "disabled services = {\n" + "".join(
                    f'\t"{lbl}" => disabled\n' for lbl in sorted(self.disabled)
                ) + "}\n"
                return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")
            if sub == "bootout":
                lbl = self._label_from_service(argv[2])
                if lbl in self.fail_bootout:
                    return subprocess.CompletedProcess(argv, 5, stdout="", stderr="Boot-out failed: 5: I/O error")
                was_loaded = lbl in self.loaded
                self.loaded.discard(lbl)
                return subprocess.CompletedProcess(argv, 0 if was_loaded else 3, stdout="", stderr="")
            if sub == "print":
                lbl = self._label_from_service(argv[2])
                seq = self.print_sequence.get(lbl)
                if seq:
                    rc = seq.pop(0)
                else:
                    rc = 0 if lbl in self.loaded else 113
                return subprocess.CompletedProcess(argv, rc, stdout="", stderr="")
            if sub == "enable":
                lbl = self._label_from_service(argv[2])
                self.disabled.discard(lbl)
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            if sub == "disable":
                lbl = self._label_from_service(argv[2])
                self.disabled.add(lbl)
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            if sub == "bootstrap":
                plist_path = Path(argv[3])
                parsed = plistlib.loads(plist_path.read_bytes())
                self.loaded.add(parsed["Label"])
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            raise AssertionError(f"unexpected launchctl argv: {argv}")

        return dispatch


def _plant_old_plists(home: Path, labels: tuple[str, ...]) -> list[Path]:
    agents = home / "Library/LaunchAgents"
    agents.mkdir(parents=True, exist_ok=True)
    paths = []
    for label in labels:
        path = agents / f"{label}.plist"
        path.write_bytes(plistlib.dumps({"Label": label, "ProgramArguments": ["/bin/true"]}))
        paths.append(path)
    return paths


def _fake_real_home_stack(home: Path, fake_launchd: FakeLaunchd, *, drive_pids_list: list[int] | None = None):
    stack = contextlib.ExitStack()
    real_run = subprocess.run
    pw_entry = pwd.struct_passwd((
        "test", "x", os.getuid(), os.getgid(), "", str(home), "/bin/zsh",
    ))
    stack.enter_context(mock.patch.object(install_coordinator, "require_main_source", return_value=HEAD_SHA))
    stack.enter_context(mock.patch.object(install_coordinator, "require_real_home"))
    stack.enter_context(mock.patch.object(Path, "home", return_value=home))
    stack.enter_context(mock.patch.object(install_coordinator.pwd, "getpwuid", return_value=pw_entry))
    stack.enter_context(mock.patch.object(install_coordinator.subprocess, "run", side_effect=fake_launchd.run_subprocess(real_run)))
    if drive_pids_list is not None:
        stack.enter_context(mock.patch.object(install_coordinator, "drive_pids", return_value=list(drive_pids_list)))
    return stack


class V2CutoverArchitectureTests(unittest.TestCase):
    def test_v2_plan_excludes_old_harness_and_includes_all_v2_modules(self) -> None:
        home = Path("/Users/example")
        planned = install_coordinator.v2_plan(ROOT, home)
        sources = {src.relative_to(ROOT).as_posix() for src, _, _ in planned}
        targets = {dst: mode for _, dst, mode in planned}
        expected_v2 = {f"coordinator/v2/{p.name}" for p in V2_DIR.glob("*.py")}
        self.assertTrue(expected_v2.issubset(sources))
        for src in sources:
            self.assertFalse(src.startswith("coordinator/bin/"), f"old bin leaked into v2 plan: {src}")
            self.assertFalse(src.startswith("coordinator/overnight/"), f"old overnight leaked into v2 plan: {src}")
        tick_dst = home / install_coordinator.V2_LIB_DIR / "coordinator/v2/tick.py"
        self.assertEqual(targets[tick_dst], 0o755)
        self.assertIn(home / install_coordinator.V2_LIB_DIR / "coordinator/models.json", targets)
        self.assertIn(home / install_coordinator.V2_LIB_DIR / "coordinator/config/tickets.json", targets)

    def test_no_io_in_v2_modules_other_than_tick(self) -> None:
        forbidden_imports = {"subprocess", "socket", "urllib", "http", "ftplib", "smtplib", "ssl", "fcntl"}
        forbidden_os_calls = {"replace", "unlink", "mkdir", "makedirs", "rmdir", "rename", "kill", "system", "popen", "remove"}
        forbidden_path_calls = {"write_text", "write_bytes", "unlink", "mkdir", "rmdir", "rename"}
        checked = 0
        for path in sorted(V2_DIR.glob("*.py")):
            if path.name == "tick.py":
                continue
            checked += 1
            tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".", 1)[0]
                        self.assertNotIn(top, forbidden_imports, f"{path.name} imports forbidden I/O module {top}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split(".", 1)[0]
                    self.assertNotIn(top, forbidden_imports, f"{path.name} imports forbidden I/O module {top}")
                elif isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Name) and node.func.id == "open":
                        if path.name != "journal.py":
                            self.fail(f"{path.name} calls open()")
                        for arg in node.args[1:]:
                            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                                self.assertFalse(any(ch in arg.value for ch in ("w", "a", "x", "+")), f"journal.py writes: {arg.value}")
                        for kw in node.keywords:
                            if kw.arg == "mode" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                                self.assertFalse(any(ch in kw.value.value for ch in ("w", "a", "x", "+")), f"journal.py writes: {kw.value.value}")
                    elif isinstance(node.func, ast.Attribute):
                        if isinstance(node.func.value, ast.Name) and node.func.value.id == "os" and node.func.attr in forbidden_os_calls:
                            self.fail(f"{path.name} calls forbidden os.{node.func.attr}()")
                        if node.func.attr in forbidden_path_calls:
                            self.fail(f"{path.name} calls forbidden I/O method .{node.func.attr}()")
        self.assertGreaterEqual(checked, 10)

    def test_render_v2_plists_only_emits_v2_tick_and_escapes_home(self) -> None:
        home = Path("/Users/a&b")
        rendered = install_coordinator.render_v2_plists(home, interval=90)
        self.assertEqual(len(rendered), 1)
        data, target = rendered[0]
        self.assertEqual(target, home / "Library/LaunchAgents/dev.coordinator.v2.tick.plist")
        parsed = plistlib.loads(data)
        self.assertEqual(parsed["Label"], "dev.coordinator.v2.tick")
        self.assertEqual(parsed["StartInterval"], 90)
        self.assertIs(parsed["RunAtLoad"], True)
        self.assertEqual(
            parsed["ProgramArguments"],
            ["/usr/bin/python3", f"/Users/a&b/{install_coordinator.V2_LIB_DIR}/coordinator/v2/tick.py"],
        )
        self.assertEqual(parsed["StandardOutPath"], "/Users/a&b/Library/Logs/coordinator/v2-tick.log")
        self.assertEqual(parsed["StandardErrorPath"], parsed["StandardOutPath"])

        retired = install_coordinator.v2_retired_jobs(ROOT)
        self.assertNotIn("dev.coordinator.v2.tick", retired)
        for plist_file in (ROOT / "coordinator/launchd").glob("*.plist"):
            lbl = install_coordinator.plist_label(plist_file.read_bytes())
            self.assertIn(lbl, retired)
        self.assertIn("dev.coordinator.overnight", retired)
        self.assertIn("dev.coordinator.drive", retired)

    def test_runtime_tree_line_count_is_measured(self) -> None:
        v2_files, v2_raw, v2_code = _count_python_lines(V2_DIR)
        bin_files, _, bin_code = _count_python_lines(ROOT / "coordinator/bin")
        ov_files, _, ov_code = _count_python_lines(ROOT / "coordinator/overnight")
        self.assertEqual(v2_files, 11)
        self.assertGreater(v2_raw, 0)
        self.assertGreater(v2_code, 0)
        self.assertLess(v2_code, bin_code + ov_code)
        self.assertGreater(bin_files + ov_files, 0)


class V2CutoverInstallAndVerifyTests(unittest.TestCase):
    def test_full_cutover_loads_only_v2_tick_retires_all_old_jobs_and_stops_drive(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-cutover-") as td:
            home = Path(td).resolve()
            old_labels = install_coordinator.v2_retired_jobs(ROOT)
            planted = _plant_old_plists(home, old_labels)
            fake = FakeLaunchd(loaded=set(old_labels))
            killed: list[tuple[int, int]] = []
            with _fake_real_home_stack(home, fake, drive_pids_list=[4201, 4202]), \
                    mock.patch.object(install_coordinator.os, "kill", side_effect=lambda p, s: killed.append((p, s))):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    install_coordinator.install_v2(ROOT, False, home)

            self.assertEqual(fake.loaded, {install_coordinator.V2_TICK_JOB})
            for old_path in planted:
                self.assertFalse(old_path.exists(), f"old plist not removed: {old_path}")
            self.assertTrue((home / "Library/LaunchAgents/dev.coordinator.v2.tick.plist").is_file())
            self.assertEqual(killed, [(4201, signal.SIGTERM), (4202, signal.SIGTERM)])
            receipt = json.loads((home / ".local/state/mac-ops" / install_coordinator.RECEIPT_NAME).read_text())
            self.assertEqual(receipt["harness"], "v2")
            self.assertEqual(receipt["v2_job"], install_coordinator.V2_TICK_JOB)

            # Verify confirms files match and only dev.coordinator.v2.tick is loaded.
            with _fake_real_home_stack(home, fake, drive_pids_list=[]):
                verified = install_coordinator.verify_v2(ROOT, home, main_ref="HEAD", fetch=False)
            self.assertTrue(verified["match"], verified)
            self.assertTrue(verified["jobs_ok"], verified)
            self.assertEqual(verified["jobs_bad"], {"count": 0, "labels": []})
            self.assertEqual(verified["drive_pids"], [])
            self.assertEqual(
                [lbl for lbl, info in verified["jobs"].items() if info["loaded"]],
                [install_coordinator.V2_TICK_JOB],
            )

            # Second install is an idempotent no-op with 0 file writes and 0 job actions.
            fake.calls.clear()
            with _fake_real_home_stack(home, fake, drive_pids_list=[]):
                out2 = io.StringIO()
                with contextlib.redirect_stdout(out2):
                    install_coordinator.install_v2(ROOT, False, home)
            self.assertIn("Wrote 0 v2 coordinator files", out2.getvalue())
            self.assertIn("0 job actions", out2.getvalue())

            # CLI status --v2 reports clean in_sync & healthy.
            with _fake_real_home_stack(home, fake, drive_pids_list=[]):
                out_st = io.StringIO()
                with contextlib.redirect_stdout(out_st):
                    install_coordinator.status_v2(ROOT, home, smoke=True)
            st_payload = json.loads(out_st.getvalue())
            self.assertEqual(st_payload["harness"], "v2")
            self.assertTrue(st_payload["in_sync"])
            self.assertTrue(st_payload["healthy"])
            self.assertEqual(st_payload["retired_leftovers"], [])

    def test_dry_run_writes_nothing_and_touches_no_jobs_or_drive(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-dry-") as td:
            home = Path(td).resolve()
            old_labels = ("dev.coordinator.dispatch", "dev.coordinator.tick")
            planted = _plant_old_plists(home, old_labels)
            fake = FakeLaunchd(loaded=set(old_labels))
            with _fake_real_home_stack(home, fake, drive_pids_list=[7777]), \
                    mock.patch.object(install_coordinator.os, "kill") as mock_kill:
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    install_coordinator.install_v2(ROOT, True, home)
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["action"], "coordinator-v2")
            self.assertEqual(payload["v2_job"], install_coordinator.V2_TICK_JOB)
            self.assertEqual(payload["would_load"], [install_coordinator.V2_TICK_JOB])
            self.assertEqual(payload["would_stop_drive"], [7777])
            self.assertEqual(len(payload["would_retire"]), 2)
            self.assertTrue(all(p.is_file() for p in planted))
            self.assertFalse((home / "Library/LaunchAgents/dev.coordinator.v2.tick.plist").exists())
            self.assertEqual(fake.loaded, set(old_labels))
            mock_kill.assert_not_called()

    def test_verify_v2_detects_still_loaded_old_job_drive_and_launchctl_errors(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-verify-") as td:
            home = Path(td).resolve()
            fake = FakeLaunchd(loaded=set())
            with _fake_real_home_stack(home, fake, drive_pids_list=[]):
                with contextlib.redirect_stdout(io.StringIO()):
                    install_coordinator.install_v2(ROOT, False, home)

            # Old job still loaded -> fails verify_v2.
            fake_bad = FakeLaunchd(loaded={install_coordinator.V2_TICK_JOB, "dev.coordinator.dispatch"})
            with _fake_real_home_stack(home, fake_bad, drive_pids_list=[]):
                res = install_coordinator.verify_v2(ROOT, home, main_ref="HEAD", fetch=False)
            self.assertFalse(res["match"])
            self.assertFalse(res["jobs_ok"])
            self.assertEqual(res["jobs_bad"]["labels"], ["dev.coordinator.dispatch"])

            # Running drive.py -> fails verify_v2.
            fake_ok = FakeLaunchd(loaded={install_coordinator.V2_TICK_JOB})
            with _fake_real_home_stack(home, fake_ok, drive_pids_list=[9123]):
                res = install_coordinator.verify_v2(ROOT, home, main_ref="HEAD", fetch=False)
            self.assertFalse(res["match"])
            self.assertFalse(res["jobs_ok"])
            self.assertEqual(res["drive_pids"], [9123])

            # v2 job disabled without hold -> fails verify_v2.
            fake_dis = FakeLaunchd(loaded=set(), disabled={install_coordinator.V2_TICK_JOB})
            with _fake_real_home_stack(home, fake_dis, drive_pids_list=[]):
                res = install_coordinator.verify_v2(ROOT, home, main_ref="HEAD", fetch=False)
            self.assertFalse(res["match"])
            self.assertIn(install_coordinator.V2_TICK_JOB, res["jobs_bad"]["labels"])

    def test_rollback_on_smoke_failure_preserves_old_jobs_and_restores_files(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-rb-") as td:
            home = Path(td).resolve()
            old_labels = ("dev.coordinator.dispatch", "dev.coordinator.lanes")
            planted = _plant_old_plists(home, old_labels)
            fake = FakeLaunchd(loaded=set(old_labels))
            with _fake_real_home_stack(home, fake, drive_pids_list=[5555]), \
                    mock.patch.object(
                        install_coordinator, "v2_smoke_checks",
                        return_value=[{"command": ["tick.py"], "healthy": False, "error": "boom"}],
                    ), \
                    mock.patch.object(install_coordinator.os, "kill") as mock_kill:
                with self.assertRaisesRegex(RuntimeError, "replaced files rolled back"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        install_coordinator.install_v2(ROOT, False, home)
            # Files rolled back, old plists & loaded old jobs & drive.py untouched.
            self.assertFalse((home / "Library/LaunchAgents/dev.coordinator.v2.tick.plist").exists())
            self.assertTrue(all(p.is_file() for p in planted))
            self.assertEqual(fake.loaded, set(old_labels))
            mock_kill.assert_not_called()


class V2CutoverFailurePathTests(unittest.TestCase):
    def test_mid_wait_state_change_tickets_json_and_launchd_release(self) -> None:
        # 1. Mid-install tickets.json mutation triggers fail-closed rollback before retiring old jobs.
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-race-") as td:
            home = Path(td).resolve()
            tickets = home / ".coordinator/tickets.json"
            tickets.parent.mkdir(parents=True, exist_ok=True)
            tickets.write_text('{"repos": {}}\n')
            old_labels = ("dev.coordinator.dispatch",)
            _plant_old_plists(home, old_labels)
            fake = FakeLaunchd(loaded=set(old_labels))
            real_write = install_coordinator.write
            mutated = False

            def racing_write(target, data, mode, backups, *args, **kwargs):
                nonlocal mutated
                if not mutated and target != tickets:
                    mutated = True
                    tickets.write_text('{"repos": {}, "changed": true}\n')
                return real_write(target, data, mode, backups, *args, **kwargs)

            with _fake_real_home_stack(home, fake, drive_pids_list=[]), \
                    mock.patch.object(install_coordinator, "write", side_effect=racing_write):
                with self.assertRaisesRegex(RuntimeError, "tickets.json changed during install"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        install_coordinator.install_v2(ROOT, False, home)
            self.assertEqual(fake.loaded, set(old_labels))

        # 2. Mid-wait launchd release delay (print returns 0 once, then 113) during v2 plist reload.
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-reload-") as td:
            home = Path(td).resolve()
            fake = FakeLaunchd(loaded=set())
            with _fake_real_home_stack(home, fake, drive_pids_list=[]):
                with contextlib.redirect_stdout(io.StringIO()):
                    install_coordinator.install_v2(ROOT, False, home, interval=60)
            fake.print_sequence[install_coordinator.V2_TICK_JOB] = [0, 113]
            fake.calls.clear()
            with _fake_real_home_stack(home, fake, drive_pids_list=[]), \
                    mock.patch.object(install_coordinator.time, "sleep") as sleep_mock:
                with contextlib.redirect_stdout(io.StringIO()):
                    install_coordinator.install_v2(ROOT, False, home, interval=120)
            sleep_mock.assert_called_once_with(0.2)
            self.assertEqual(fake.loaded, {install_coordinator.V2_TICK_JOB})
            print_calls = [c for c in fake.calls if c[1] == "print"]
            self.assertEqual(len(print_calls), 2)

    def test_bad_inputs_are_refused(self) -> None:
        home = Path("/Users/example")
        for bad_interval in (0, -10, 9, True, "60"):
            with self.subTest(interval=bad_interval):
                with self.assertRaises(ValueError):
                    install_coordinator.render_v2_plists(home, interval=bad_interval)  # type: ignore[arg-type]

        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-bad-") as td:
            empty_checkout = Path(td) / "checkout"
            (empty_checkout / "coordinator/v2").mkdir(parents=True)
            with self.assertRaisesRegex(RuntimeError, "Missing Harness v2 tick entrypoint"):
                install_coordinator.v2_plan(empty_checkout, Path(td) / "home")

            tmp_home = Path(td).resolve() / "h"
            holds = tmp_home / ".coordinator/job-holds.json"
            holds.parent.mkdir(parents=True)
            holds.write_text('{"dev.coordinator.v2.tick": {"reason": 123}}')
            fake = FakeLaunchd()
            with _fake_real_home_stack(tmp_home, fake, drive_pids_list=[]):
                with self.assertRaisesRegex(RuntimeError, "Invalid job holds"):
                    install_coordinator.install_v2(ROOT, True, tmp_home)
                holds.write_text("{}")
                with self.assertRaisesRegex(RuntimeError, "Unknown coordinator job"):
                    install_coordinator.install_v2(ROOT, True, tmp_home, revive_disabled="dev.coordinator.dispatch")

    def test_partial_failure_bootout_refusal_is_reported_and_caught_by_verify(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-partial-") as td:
            home = Path(td).resolve()
            old_labels = ("dev.coordinator.dispatch", "dev.coordinator.lanes", "dev.coordinator.tick")
            _plant_old_plists(home, old_labels)
            fake = FakeLaunchd(loaded=set(old_labels), fail_bootout={"dev.coordinator.lanes"})
            out = io.StringIO()
            with _fake_real_home_stack(home, fake, drive_pids_list=[]):
                with contextlib.redirect_stdout(out):
                    install_coordinator.install_v2(ROOT, False, home)
                verified = install_coordinator.verify_v2(ROOT, home, main_ref="HEAD", fetch=False)
            self.assertIn("dev.coordinator.lanes is still loaded", out.getvalue())
            self.assertNotIn("dev.coordinator.dispatch", fake.loaded)
            self.assertNotIn("dev.coordinator.tick", fake.loaded)
            self.assertIn(install_coordinator.V2_TICK_JOB, fake.loaded)
            self.assertFalse(verified["jobs_ok"])
            self.assertEqual(verified["jobs_bad"]["labels"], ["dev.coordinator.lanes"])

    def test_multi_value_retirement_and_unknown_journal_shapes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-multi-") as td:
            home = Path(td).resolve()
            all_old = install_coordinator.v2_retired_jobs(ROOT)
            _plant_old_plists(home, all_old)
            fake = FakeLaunchd(loaded=set(all_old))
            killed: list[int] = []
            with _fake_real_home_stack(home, fake, drive_pids_list=[1001, 1002, 1003]), \
                    mock.patch.object(install_coordinator.os, "kill", side_effect=lambda p, _s: killed.append(p)):
                with contextlib.redirect_stdout(io.StringIO()):
                    install_coordinator.install_v2(ROOT, False, home)
            self.assertEqual(fake.loaded, {install_coordinator.V2_TICK_JOB})
            self.assertEqual(killed, [1001, 1002, 1003])

            # Multi-file journal with unknown event shapes + corrupt line -> counted and reported, never guessed.
            j1 = home / "events-2026-11.jsonl"
            j2 = home / "events-2026-12.jsonl"
            j1.write_text(
                '{"v":1,"ts":1764500000,"event":"mystery_future_event","actor":"probe","data":{"x":1}}\n'
                'not-valid-json\n'
            )
            j2.write_text(
                '{"v":1,"ts":1764900000,"event":"another_unknown_shape","actor":"probe","data":{"y":2}}\n'
            )
            tick_script = home / install_coordinator.V2_LIB_DIR / "coordinator/v2/tick.py"
            proc = subprocess.run(
                [
                    "/usr/bin/python3", str(tick_script), "--dry-run", "--json",
                    "--journal", str(j1), "--journal", str(j2),
                    "--decisions", str(home / "decisions.json"),
                    "--owner-board", str(home / "owner.json"),
                ],
                capture_output=True, text=True, timeout=30, env={**os.environ, "HOME": str(home)},
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(proc.stdout)
            self.assertEqual(report["unreadable"], 1)
            self.assertGreaterEqual(report["unknown_count"], 2)
            reported_events = {u.get("event") for u in report["unknown"]}
            self.assertIn("mystery_future_event", reported_events)
            self.assertIn("another_unknown_shape", reported_events)


class V2CutoverEndToEndAndReplayTests(unittest.TestCase):
    def _install_isolated_v2(self, home: Path) -> Path:
        fake = FakeLaunchd()
        with _fake_real_home_stack(home, fake, drive_pids_list=[]):
            with contextlib.redirect_stdout(io.StringIO()):
                install_coordinator.install_v2(ROOT, False, home)
        return home / install_coordinator.V2_LIB_DIR / "coordinator/v2/tick.py"

    def test_installed_v2_tick_closes_real_ticket_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-e2e-") as td:
            home = Path(td).resolve()
            tick_script = self._install_isolated_v2(home)
            mod_name = "installed_v2_tick_proof"
            spec = importlib.util.spec_from_file_location(mod_name, tick_script)
            self.assertIsNotNone(spec)
            assert spec is not None and spec.loader is not None
            installed_tick = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = installed_tick
            try:
                spec.loader.exec_module(installed_tick)
            finally:
                sys.modules.pop(mod_name, None)

            jdir = home / "journal"
            jdir.mkdir()
            jfile = jdir / "events-2026-12.jsonl"
            t0 = _utc_ts(2026, 12, 6, 10, 0, 0)
            jfile.write_text("", encoding="utf-8")

            gh_calls: list[list[str]] = []
            t3_calls: list[tuple[str, dict]] = []
            merged_state: dict[tuple[str, int], bool] = {}

            def fake_gh(args):
                argv = list(args)
                gh_calls.append(argv)
                if argv[:2] == ["pr", "merge"]:
                    pr_num, repo = int(argv[2]), argv[argv.index("-R") + 1]
                    merged_state[(repo, pr_num)] = True
                    return 0, "merged"
                if argv[:2] == ["pr", "view"]:
                    pr_num, repo = int(argv[2]), argv[argv.index("-R") + 1]
                    state = "MERGED" if merged_state.get((repo, pr_num)) else "OPEN"
                    return 0, json.dumps({
                        "state": state,
                        "mergedAt": "2026-12-06T10:05:00Z" if state == "MERGED" else None,
                        "baseRefName": "main",
                        "headRefOid": PR_HEAD,
                    })
                return 0, "ok"

            def fake_t3(tool, args):
                t3_calls.append((tool, dict(args)))
                return 0, json.dumps({"threadId": f"thr-{len(t3_calls)}"})

            ticket_body = "\n".join([
                "## Goal and why\nClose end-to-end.",
                "## Context\nIsolated v2.",
                "## Scope and non-goals\nIn:\n- `src/app.py`\nOut:\n- none",
                "## Design fit\nClean.",
                "## Blocked by\nNone.",
                "## Acceptance and proof\nPasses.",
                "## Empirical proof\nRuns green.",
                "## CI\nCheck.",
                "## Must not cause\nNo regressions.",
                "## Data/secrets and stop conditions\nNone.",
                "## Failure behavior\nFail closed.",
                "## Rollback\nRevert.",
                "## Gate\nSol.",
                "## Finish\nRefs #901.",
            ])
            repo = "shyamsivakumar/mac-ops"
            # Tick 1: start ready ticket #901.
            r1 = installed_tick.run_tick(
                jfile, now=t0, gh=fake_gh, t3=fake_t3,
                decisions_path=home / "decisions.json", owner_board_path=home / "owner.json",
                extra_state={"tickets": [{"repo": repo, "number": 901, "title": "MO-901 test", "labels": ["stage:todo", "type:standard", "priority:1"], "body": ticket_body}]},
            )
            self.assertIn("ticket_started", {e["event"] for e in r1.appended})
            self.assertTrue(any(c[:3] == ["issue", "edit", "901"] and "stage:started" in c for c in gh_calls))

            # Builder opens PR #902 and gate posts PASS verdict on PR_HEAD.
            with open(jfile, "a", encoding="utf-8") as fh:
                for row in (
                    {"v": 1, "ts": t0 + 60, "event": "pr_opened", "actor": "builder", "repo": repo, "ticket": 901, "pr": 902, "head": PR_HEAD, "thread": "thr-1", "data": {"base": "main"}},
                    {"v": 1, "ts": t0 + 120, "event": "gate_queued", "actor": "tick", "repo": repo, "ticket": 901, "pr": 902, "head": PR_HEAD, "thread": "thr-gate", "kind": "gate", "model": "astra-sub", "data": {"base": "main"}},
                    {"v": 1, "ts": t0 + 180, "event": "gate_verdict", "actor": "gate", "repo": repo, "ticket": 901, "pr": 902, "head": PR_HEAD, "thread": "thr-gate", "kind": "gate", "model": "astra-sub", "data": {"verdict": "PASS", "base": "main", "reply": f"CHECK: PASS {PR_HEAD}\nPROVIDES: PASS {PR_HEAD}\nVERDICT: PASS"}},
                ):
                    fh.write(json.dumps(row) + "\n")

            # Tick 2: merges PR #902 on exact reviewed head.
            r2 = installed_tick.run_tick(
                jfile, now=t0 + 240, gh=fake_gh, t3=fake_t3,
                decisions_path=home / "decisions.json", owner_board_path=home / "owner.json",
            )
            self.assertIn("merged", {e["event"] for e in r2.appended})
            self.assertTrue(any(c[:3] == ["pr", "merge", "902"] and PR_HEAD in c for c in gh_calls))

            # Tick 3: closes ticket #901 after merge.
            r3 = installed_tick.run_tick(
                jfile, now=t0 + 300, gh=fake_gh, t3=fake_t3,
                decisions_path=home / "decisions.json", owner_board_path=home / "owner.json",
            )
            self.assertIn("ticket_closed", {e["event"] for e in r3.appended})
            self.assertTrue(any(c[:3] == ["issue", "close", "901"] for c in gh_calls))

    def test_installed_v2_tick_replays_real_journal_days_and_matches_old_harness(self) -> None:
        raw_source = resolve_journal_path()
        self.assertTrue(raw_source.is_file(), f"missing journal source: {raw_source}")
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-replay-") as td:
            home = Path(td).resolve()
            source = _materialize_journal(raw_source, home)
            tick_script = self._install_isolated_v2(home)

            # 1. Replay real journal day(s) through the installed v2 tick binary.
            day_windows = [
                (_utc_ts(2026, 12, 5, 0, 0, 0), _utc_ts(2026, 12, 6, 0, 0, 0)),
                (_utc_ts(2026, 12, 6, 0, 0, 0), _utc_ts(2026, 12, 7, 0, 0, 0)),
            ]
            for since_ts, until_ts in day_windows:
                proc = subprocess.run(
                    [
                        "/usr/bin/python3", str(tick_script), "--dry-run", "--json",
                        "--journal", str(source),
                        "--since", str(since_ts), "--until", str(until_ts),
                        "--now", str(until_ts),
                        "--decisions", str(home / "decisions.json"),
                        "--owner-board", str(home / "owner.json"),
                    ],
                    capture_output=True, text=True, timeout=60, env={**os.environ, "HOME": str(home)},
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                report = json.loads(proc.stdout)
                self.assertEqual(tuple(report["tiers"]), install_coordinator.V2_TIERS)
                self.assertEqual(report["failed"], 0)
                self.assertLess(report["elapsed_seconds"], 10.0)
                self.assertGreater(len(report["actions"]), 0)

            # 2. Compare v2 gate & land decisions against historical old-harness verdicts & merges on real events.
            since_ts = _utc_ts(2026, 12, 5, 0, 0, 0)
            until_ts = _utc_ts(2026, 12, 7, 0, 0, 0)
            stream = journal.read(source, since=since_ts, until=until_ts)
            self.assertGreater(len(stream), 100)

            by_pr: dict[tuple[str, int], list[journal.Event]] = {}
            for ev in stream:
                if ev.repo and ev.pr is not None:
                    by_pr.setdefault((ev.repo, ev.pr), []).append(ev)

            verdict_checked = verdict_matched = 0
            merge_checked = merge_matched = 0
            for (repo, pr_num), evs in by_pr.items():
                # Skip synthetic test rows leaked into the live journal (e.g. head cccccccc/dddddddd).
                real_evs = [e for e in evs if not (e.head and len(set(e.head)) == 1)]
                if not real_evs:
                    continue
                for idx, ev in enumerate(real_evs):
                    if ev.event == "gate_verdict" and ev.head:
                        raw_v = str((ev.data or {}).get("verdict") or "").upper()
                        if raw_v in ("PASS", "FAIL"):
                            verdict_checked += 1
                            gd = gate.decide(real_evs[: idx + 1], repo, pr_num, ev.head, base=str((ev.data or {}).get("base") or "main"))
                            if gd.verdict == raw_v:
                                verdict_matched += 1
                    elif ev.event == "merged" and ev.head:
                        prior = real_evs[:idx]
                        has_pass = any(
                            p.event == "gate_verdict" and p.head == ev.head and str((p.data or {}).get("verdict") or "").upper() == "PASS"
                            for p in prior
                        )
                        if has_pass:
                            merge_checked += 1
                            ld = land.decide(prior, repo, pr_num, head=ev.head, base=str((ev.data or {}).get("base") or "main"))
                            if ld.action in ("merge", "wait"):
                                merge_matched += 1

            self.assertGreater(verdict_checked, 0, "expected real gate_verdict witnesses")
            self.assertGreater(merge_checked, 0, "expected real merged witnesses")
            self.assertGreaterEqual(verdict_matched / verdict_checked, 0.90, f"gate agreement {verdict_matched}/{verdict_checked}")
            self.assertGreaterEqual(merge_matched / merge_checked, 0.90, f"land agreement {merge_matched}/{merge_checked}")


if __name__ == "__main__":
    unittest.main()
