"""Proof tests and non-circular real journal replay for Harness v2 cutover in install_coordinator.py (Refs #2119)."""
from __future__ import annotations

import ast
import contextlib
import datetime
import gzip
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
from coordinator.v2 import gate, journal, land, replay  # noqa: E402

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
    """In-memory launchctl + ps state machine for testing v2 cutover without touching host state."""

    def __init__(
        self,
        *,
        loaded: set[str] | None = None,
        disabled: set[str] | None = None,
        fail_bootout: set[str] | None = None,
        fail_bootstrap: set[str] | None = None,
        print_sequence: dict[str, list[int]] | None = None,
        processes: dict[int, str] | None = None,
        stubborn_pids: set[int] | None = None,
    ) -> None:
        self.loaded: set[str] = set(loaded or ())
        self.disabled: set[str] = set(disabled or ())
        self.fail_bootout: set[str] = set(fail_bootout or ())
        self.fail_bootstrap: set[str] = set(fail_bootstrap or ())
        self.print_sequence: dict[str, list[int]] = {
            k: list(v) for k, v in (print_sequence or {}).items()
        }
        self.processes: dict[int, str] = dict(processes or {})
        self.stubborn_pids: set[int] = set(stubborn_pids or ())
        self.killed: list[tuple[int, int]] = []
        self.calls: list[list[str]] = []

    def _label_from_service(self, service: str) -> str:
        return service.rsplit("/", 1)[-1]

    def kill_pid(self, pid: int, sig: int) -> None:
        if pid not in self.processes:
            raise ProcessLookupError(f"no such pid {pid}")
        self.killed.append((pid, sig))
        if pid not in self.stubborn_pids:
            self.processes.pop(pid, None)

    def run_subprocess(self, real_run):
        def dispatch(argv, *args, **kwargs):
            if not argv:
                return real_run(argv, *args, **kwargs)
            cmd = Path(argv[0]).name
            if cmd == "ps":
                self.calls.append(list(argv))
                if "-eo" in argv:
                    out = "".join(f"{pid} {line}\n" for pid, line in sorted(self.processes.items()))
                    return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")
                if "-p" in argv:
                    pid = int(argv[argv.index("-p") + 1])
                    if pid in self.processes:
                        return subprocess.CompletedProcess(argv, 0, stdout=self.processes[pid] + "\n", stderr="")
                    return subprocess.CompletedProcess(argv, 1, stdout="", stderr="")
            if cmd != "launchctl":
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
                rc = seq.pop(0) if seq else (0 if lbl in self.loaded else 113)
                return subprocess.CompletedProcess(argv, rc, stdout="", stderr="")
            if sub == "enable":
                self.disabled.discard(self._label_from_service(argv[2]))
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            if sub == "disable":
                self.disabled.add(self._label_from_service(argv[2]))
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            if sub == "bootstrap":
                plist_path = Path(argv[3])
                parsed = plistlib.loads(plist_path.read_bytes())
                lbl = parsed["Label"]
                if lbl in self.fail_bootstrap:
                    raise subprocess.CalledProcessError(5, argv, output="", stderr="Bootstrap failed: 5: I/O error")
                self.loaded.add(lbl)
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


def _fake_real_home_stack(home: Path, fake: FakeLaunchd):
    stack = contextlib.ExitStack()
    real_run = subprocess.run
    pw_entry = pwd.struct_passwd(("test", "x", os.getuid(), os.getgid(), "", str(home), "/bin/zsh"))
    stack.enter_context(mock.patch.object(install_coordinator, "require_main_source", return_value=HEAD_SHA))
    stack.enter_context(mock.patch.object(install_coordinator, "require_real_home"))
    stack.enter_context(mock.patch.object(Path, "home", return_value=home))
    stack.enter_context(mock.patch.object(install_coordinator.pwd, "getpwuid", return_value=pw_entry))
    stack.enter_context(mock.patch.object(install_coordinator.subprocess, "run", side_effect=fake.run_subprocess(real_run)))
    stack.enter_context(mock.patch.object(install_coordinator.os, "kill", side_effect=fake.kill_pid))
    return stack


class V2CutoverArchitectureTests(unittest.TestCase):
    def test_v2_plan_excludes_old_harness_and_includes_all_v2_modules(self) -> None:
        home = Path("/Users/example")
        planned = install_coordinator.v2_plan(ROOT, home)
        sources = {src.relative_to(ROOT).as_posix() for src, _, _ in planned}
        targets = {dst: mode for _, dst, mode in planned}
        expected_v2 = {f"coordinator/v2/{p.relative_to(V2_DIR).as_posix()}" for p in V2_DIR.rglob("*.py")}
        self.assertTrue(expected_v2.issubset(sources))
        for src in sources:
            self.assertFalse(src.startswith("coordinator/bin/"), f"old bin leaked into v2 plan: {src}")
            self.assertFalse(src.startswith("coordinator/overnight/"), f"old overnight leaked into v2 plan: {src}")
        self.assertEqual(targets[home / install_coordinator.V2_LIB_DIR / "coordinator/v2/tick.py"], 0o755)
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
                        self.assertNotIn(alias.name.split(".", 1)[0], forbidden_imports)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(node.module.split(".", 1)[0], forbidden_imports)
                elif isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Name) and node.func.id == "open":
                        if path.name != "journal.py":
                            self.fail(f"{path.name} calls open()")
                        for arg in node.args[1:]:
                            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                                self.assertFalse(any(ch in arg.value for ch in ("w", "a", "x", "+")))
                        for kw in node.keywords:
                            if kw.arg == "mode" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                                self.assertFalse(any(ch in kw.value.value for ch in ("w", "a", "x", "+")))
                    elif isinstance(node.func, ast.Attribute):
                        if isinstance(node.func.value, ast.Name) and node.func.value.id == "os" and node.func.attr in forbidden_os_calls:
                            self.fail(f"{path.name} calls forbidden os.{node.func.attr}()")
                        if node.func.attr in forbidden_path_calls:
                            self.fail(f"{path.name} calls forbidden I/O method .{node.func.attr}()")
        self.assertGreaterEqual(checked, 10)

    def test_render_v2_plists_only_emits_v2_tick_and_escapes_home(self) -> None:
        home = Path("/Users/a&b")
        rendered = install_coordinator.render_v2_plists(home, interval=90)
        self.assertEqual(len(rendered), 2)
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
        retired = install_coordinator.v2_retired_jobs(ROOT)
        self.assertNotIn("dev.coordinator.v2.tick", retired)
        sup_data, sup_target = rendered[1]
        self.assertEqual(sup_target, home / "Library/LaunchAgents/dev.coordinator.acp-supervisor.plist")
        self.assertEqual(plistlib.loads(sup_data)["Label"], install_coordinator.ACP_SUPERVISOR_JOB)
        self.assertNotIn(install_coordinator.ACP_SUPERVISOR_JOB, retired)
        for plist_file in (ROOT / "coordinator/launchd").glob("*.plist"):
            lbl = install_coordinator.plist_label(plist_file.read_bytes())
            if lbl != install_coordinator.ACP_SUPERVISOR_JOB:
                self.assertIn(lbl, retired)
        self.assertIn("dev.coordinator.overnight", retired)
        self.assertIn("dev.coordinator.drive", retired)

    def test_exact_drive_path_matching_rejects_unrelated_scripts(self) -> None:
        home = Path("/Users/example")
        coord = home / "Code/coordinator"
        targets = install_coordinator.drive_targets(home, coord)
        self.assertTrue(install_coordinator._is_drive_argv(f"/usr/bin/python3 {coord}/drive.py --interval 60", targets))
        self.assertTrue(install_coordinator._is_drive_argv(f"/opt/homebrew/bin/python3.13 -u {coord}/drive.py --once", targets))
        self.assertFalse(install_coordinator._is_drive_argv("/usr/bin/python3 /tmp/other/drive.py", targets))
        self.assertFalse(install_coordinator._is_drive_argv(f"/usr/bin/python3 -c 'print(\"{coord}/drive.py\")'", targets))
        self.assertFalse(install_coordinator._is_drive_argv(f"/bin/cat {coord}/drive.py", targets))

    def test_runtime_tree_line_count_is_measured(self) -> None:
        v2_files, v2_raw, v2_code = _count_python_lines(V2_DIR)
        tools_files, _, tools_code = _count_python_lines(ROOT / "coordinator/tools")
        self.assertEqual(v2_files, 20)
        self.assertGreater(v2_raw, 0)
        self.assertFalse((ROOT / "coordinator/bin").exists())
        self.assertFalse((ROOT / "coordinator/overnight").exists())
        self.assertGreater(tools_files, 0)
        self.assertLess(v2_code, tools_code)


class V2CutoverInstallAndVerifyTests(unittest.TestCase):
    def test_full_cutover_loads_only_v2_tick_retires_all_old_jobs_and_stops_drive(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-cutover-") as td:
            home = Path(td).resolve()
            coord = home / "Code/coordinator"
            coord.mkdir(parents=True)
            old_labels = install_coordinator.v2_retired_jobs(ROOT)
            planted = _plant_old_plists(home, old_labels)
            fake = FakeLaunchd(
                loaded=set(old_labels),
                processes={
                    4201: f"/usr/bin/python3 {coord}/drive.py --interval 60",
                    4202: f"/opt/homebrew/bin/python3 -u {coord}/drive.py",
                    9999: "/usr/bin/python3 /tmp/unrelated/drive.py",
                },
            )
            with _fake_real_home_stack(home, fake):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    install_coordinator.install_v2(ROOT, False, home, coordinator=coord)

            self.assertEqual(fake.loaded, set(install_coordinator.V2_JOBS))
            for old_path in planted:
                self.assertFalse(old_path.exists(), f"old plist not removed: {old_path}")
            self.assertTrue((home / "Library/LaunchAgents/dev.coordinator.v2.tick.plist").is_file())
            self.assertEqual(fake.killed, [(4201, signal.SIGTERM), (4202, signal.SIGTERM)])
            self.assertIn(9999, fake.processes)  # unrelated drive.py untouched!
            receipt = json.loads((home / ".local/state/mac-ops" / install_coordinator.RECEIPT_NAME).read_text())
            self.assertEqual(receipt["harness"], "v2")
            self.assertEqual(receipt["v2_job"], install_coordinator.V2_TICK_JOB)

            with _fake_real_home_stack(home, fake):
                verified = install_coordinator.verify_v2(ROOT, home, coordinator=coord, main_ref="HEAD", fetch=False)
            self.assertTrue(verified["match"], verified)
            self.assertTrue(verified["jobs_ok"], verified)
            self.assertEqual(verified["jobs_bad"], {"count": 0, "labels": []})
            self.assertEqual(verified["retired_plists"], [])
            self.assertEqual(verified["drive_pids"], [])

            # Second install is idempotent.
            fake.calls.clear()
            with _fake_real_home_stack(home, fake):
                out2 = io.StringIO()
                with contextlib.redirect_stdout(out2):
                    install_coordinator.install_v2(ROOT, False, home, coordinator=coord)
            self.assertIn("Wrote 0 v2 coordinator files", out2.getvalue())
            self.assertIn("0 job actions", out2.getvalue())

            # status_v2 reports clean state.
            with _fake_real_home_stack(home, fake):
                out_st = io.StringIO()
                with contextlib.redirect_stdout(out_st):
                    install_coordinator.status_v2(ROOT, home, coordinator=coord, smoke=True)
            st_payload = json.loads(out_st.getvalue())
            self.assertEqual(st_payload["harness"], "v2")
            self.assertTrue(st_payload["in_sync"])
            self.assertTrue(st_payload["healthy"])
            self.assertEqual(st_payload["retired_leftovers"], [])
            self.assertEqual(st_payload["drive_pids"], [])

    def test_dry_run_writes_nothing_and_touches_no_jobs_or_drive(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-dry-") as td:
            home = Path(td).resolve()
            coord = home / "Code/coordinator"
            old_labels = ("dev.coordinator.dispatch", "dev.coordinator.tick")
            planted = _plant_old_plists(home, old_labels)
            fake = FakeLaunchd(
                loaded=set(old_labels),
                processes={7777: f"/usr/bin/python3 {coord}/drive.py --interval 30"},
            )
            with _fake_real_home_stack(home, fake):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    install_coordinator.install_v2(ROOT, True, home, coordinator=coord)
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["action"], "coordinator-v2")
            self.assertEqual(payload["v2_job"], install_coordinator.V2_TICK_JOB)
            self.assertEqual(payload["would_load"], list(install_coordinator.V2_JOBS))
            self.assertEqual(payload["would_stop_drive"], [7777])
            self.assertTrue(all(p.is_file() for p in planted))
            self.assertFalse((home / "Library/LaunchAgents/dev.coordinator.v2.tick.plist").exists())
            self.assertEqual(fake.loaded, set(old_labels))
            self.assertEqual(fake.killed, [])

    def test_verify_v2_rejects_held_unloaded_v2_leftover_plist_old_job_and_drive(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-verify-") as td:
            home = Path(td).resolve()
            coord = home / "Code/coordinator"
            fake = FakeLaunchd(loaded=set())
            with _fake_real_home_stack(home, fake):
                with contextlib.redirect_stdout(io.StringIO()):
                    install_coordinator.install_v2(ROOT, False, home, coordinator=coord)
            receipt_path = home / ".local/state/mac-ops" / install_coordinator.RECEIPT_NAME

            # 1. Held & unloaded v2 tick CANNOT certify cutover or stamp verified_sha.
            holds = home / ".coordinator/job-holds.json"
            holds.write_text(json.dumps({install_coordinator.V2_TICK_JOB: {"reason": "maintenance"}}))
            with _fake_real_home_stack(home, FakeLaunchd(loaded=set())):
                res = install_coordinator.verify_v2(ROOT, home, coordinator=coord, main_ref="HEAD", fetch=False)
            self.assertFalse(res["match"])
            self.assertFalse(res["jobs_ok"])
            self.assertIn(install_coordinator.V2_TICK_JOB, res["jobs_bad"]["labels"])
            self.assertNotIn("verified_sha", json.loads(receipt_path.read_text()))
            holds.unlink()

            # 2. Unloaded leftover retired plist on disk CANNOT certify cutover.
            leftover = home / "Library/LaunchAgents/dev.coordinator.dispatch.plist"
            leftover.write_bytes(plistlib.dumps({"Label": "dev.coordinator.dispatch", "ProgramArguments": ["/bin/true"]}))
            with _fake_real_home_stack(home, FakeLaunchd(loaded=set(install_coordinator.V2_JOBS))):
                res = install_coordinator.verify_v2(ROOT, home, coordinator=coord, main_ref="HEAD", fetch=False)
            self.assertFalse(res["match"])
            self.assertFalse(res["jobs_ok"])
            self.assertEqual(res["retired_plists"], [str(leftover)])
            self.assertNotIn("verified_sha", json.loads(receipt_path.read_text()))
            leftover.unlink()

            # 3. Old job still loaded -> fails verify_v2.
            with _fake_real_home_stack(home, FakeLaunchd(loaded={*install_coordinator.V2_JOBS, "dev.coordinator.dispatch"})):
                res = install_coordinator.verify_v2(ROOT, home, coordinator=coord, main_ref="HEAD", fetch=False)
            self.assertFalse(res["match"])
            self.assertEqual(res["jobs_bad"]["labels"], ["dev.coordinator.dispatch"])

            # 4. Running coordinator drive.py -> fails verify_v2.
            fake_drive = FakeLaunchd(
                loaded=set(install_coordinator.V2_JOBS),
                processes={9123: f"/usr/bin/python3 {coord}/drive.py"},
            )
            with _fake_real_home_stack(home, fake_drive):
                res = install_coordinator.verify_v2(ROOT, home, coordinator=coord, main_ref="HEAD", fetch=False)
            self.assertFalse(res["match"])
            self.assertEqual(res["drive_pids"], [9123])

    def test_preflight_and_bootstrap_failure_preserve_working_legacy_harness(self) -> None:
        # 1. Disabled v2 job without --revive-disabled is refused BEFORE touching files or old jobs.
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-preflight-") as td:
            home = Path(td).resolve()
            old_labels = ("dev.coordinator.dispatch", "dev.coordinator.lanes")
            planted = _plant_old_plists(home, old_labels)
            fake = FakeLaunchd(loaded=set(old_labels), disabled={install_coordinator.V2_TICK_JOB})
            with _fake_real_home_stack(home, fake):
                with self.assertRaisesRegex(RuntimeError, "Disabled coordinator jobs require --revive-disabled"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        install_coordinator.install_v2(ROOT, False, home)
            self.assertEqual(fake.loaded, set(old_labels))
            self.assertTrue(all(p.is_file() for p in planted))
            self.assertFalse((home / ".local/state/mac-ops" / install_coordinator.RECEIPT_NAME).exists())

        # 2. Failed v2 bootstrap rolls back files, restores legacy plists, re-bootstraps legacy jobs, and writes no receipt.
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-bootfail-") as td:
            home = Path(td).resolve()
            old_labels = ("dev.coordinator.dispatch", "dev.coordinator.lanes")
            planted = _plant_old_plists(home, old_labels)
            fake = FakeLaunchd(loaded=set(old_labels), fail_bootstrap={install_coordinator.V2_TICK_JOB})
            with _fake_real_home_stack(home, fake):
                with self.assertRaisesRegex(RuntimeError, "replaced files rolled back"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        install_coordinator.install_v2(ROOT, False, home)
            self.assertEqual(fake.loaded, set(old_labels))
            self.assertTrue(all(p.is_file() for p in planted))
            self.assertFalse((home / "Library/LaunchAgents/dev.coordinator.v2.tick.plist").exists())
            self.assertFalse((home / ".local/state/mac-ops" / install_coordinator.RECEIPT_NAME).exists())

        # 3. Smoke failure rolls back written files before touching old jobs or drive.py.
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-rb-") as td:
            home = Path(td).resolve()
            coord = home / "Code/coordinator"
            old_labels = ("dev.coordinator.dispatch", "dev.coordinator.lanes")
            planted = _plant_old_plists(home, old_labels)
            fake = FakeLaunchd(loaded=set(old_labels), processes={5555: f"/usr/bin/python3 {coord}/drive.py"})
            with _fake_real_home_stack(home, fake), \
                    mock.patch.object(
                        install_coordinator, "v2_smoke_checks",
                        return_value=[{"command": ["tick.py"], "healthy": False, "error": "boom"}],
                    ):
                with self.assertRaisesRegex(RuntimeError, "replaced files rolled back"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        install_coordinator.install_v2(ROOT, False, home, coordinator=coord)
            self.assertFalse((home / "Library/LaunchAgents/dev.coordinator.v2.tick.plist").exists())
            self.assertTrue(all(p.is_file() for p in planted))
            self.assertEqual(fake.loaded, set(old_labels))
            self.assertEqual(fake.killed, [])


class V2CutoverFailurePathTests(unittest.TestCase):
    def test_mid_wait_state_change_live_tickets_untouched_and_launchd_release(self) -> None:
        # 1. Existing live tickets.json stays under its writers' sole ownership (never overwritten).
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-tickets-") as td:
            home = Path(td).resolve()
            tickets = home / ".coordinator/tickets.json"
            tickets.parent.mkdir(parents=True, exist_ok=True)
            live_body = '{"repos": {"custom/repo": {"key": "CR"}}, "writer_stamp": 42}\n'
            tickets.write_text(live_body)
            fake = FakeLaunchd(loaded=set())
            with _fake_real_home_stack(home, fake):
                with contextlib.redirect_stdout(io.StringIO()):
                    install_coordinator.install_v2(ROOT, False, home)
            self.assertEqual(tickets.read_text(), live_body)
            self.assertTrue((home / install_coordinator.V2_LIB_DIR / "coordinator/config/tickets.json").is_file())

        # 2. Mid-wait launchd release delay (print returns 0 once, then 113) during v2 plist reload.
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-reload-") as td:
            home = Path(td).resolve()
            fake = FakeLaunchd(loaded=set())
            with _fake_real_home_stack(home, fake):
                with contextlib.redirect_stdout(io.StringIO()):
                    install_coordinator.install_v2(ROOT, False, home, interval=60)
            fake.print_sequence[install_coordinator.V2_TICK_JOB] = [0, 113]
            fake.calls.clear()
            with _fake_real_home_stack(home, fake), \
                    mock.patch.object(install_coordinator.time, "sleep") as sleep_mock:
                with contextlib.redirect_stdout(io.StringIO()):
                    install_coordinator.install_v2(ROOT, False, home, interval=120)
            sleep_mock.assert_called_once_with(0.2)
            self.assertEqual(fake.loaded, set(install_coordinator.V2_JOBS))
            self.assertEqual(len([c for c in fake.calls if c[0] == "launchctl" and c[1] == "print"]), 2)

    def test_bad_inputs_and_unsupported_cli_flags_are_refused(self) -> None:
        home = Path("/Users/example")
        for bad_interval in (0, -10, 9, True, "60"):
            with self.subTest(interval=bad_interval):
                with self.assertRaises(ValueError):
                    install_coordinator.render_v2_plists(home, interval=bad_interval)  # type: ignore[arg-type]

        # CLI rejects --dry-run on verify/status.
        proc = subprocess.run(
            ["/usr/bin/python3", str(ROOT / "install_coordinator.py"), "verify", "--v2", "--dry-run"],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("--dry-run requires install", proc.stderr)

        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-bad-") as td:
            empty_checkout = Path(td) / "checkout"
            (empty_checkout / "coordinator/v2").mkdir(parents=True)
            with self.assertRaisesRegex(RuntimeError, "Missing Harness v2 tick entrypoint"):
                install_coordinator.v2_plan(empty_checkout, Path(td) / "home")

            tmp_home = Path(td).resolve() / "h"
            holds = tmp_home / ".coordinator/job-holds.json"
            holds.parent.mkdir(parents=True)
            holds.write_text('{"dev.coordinator.v2.tick": {"reason": 123}}')
            with _fake_real_home_stack(tmp_home, FakeLaunchd()):
                with self.assertRaisesRegex(RuntimeError, "Invalid job holds"):
                    install_coordinator.install_v2(ROOT, True, tmp_home)
                holds.write_text("{}")
                with self.assertRaisesRegex(RuntimeError, "Unknown coordinator job"):
                    install_coordinator.install_v2(ROOT, True, tmp_home, revive_disabled="dev.coordinator.dispatch")

    def test_partial_failure_bootout_or_stubborn_drive_preserves_plist_and_rolls_back(self) -> None:
        # 1. Bootout refusal preserves failing plist, fails handoff, and restores already-unloaded legacy jobs.
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-partial-") as td:
            home = Path(td).resolve()
            old_labels = ("dev.coordinator.dispatch", "dev.coordinator.lanes", "dev.coordinator.tick")
            planted = _plant_old_plists(home, old_labels)
            fake = FakeLaunchd(loaded=set(old_labels), fail_bootout={"dev.coordinator.lanes"})
            with _fake_real_home_stack(home, fake):
                with self.assertRaisesRegex(RuntimeError, "Legacy coordinator jobs still loaded: dev.coordinator.lanes"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        install_coordinator.install_v2(ROOT, False, home)
            self.assertEqual(fake.loaded, set(old_labels))
            self.assertTrue(all(p.is_file() for p in planted))
            self.assertNotIn(install_coordinator.V2_TICK_JOB, fake.loaded)

        # 2. Stubborn drive.py refusing SIGTERM fails handoff cleanly and rolls back legacy jobs.
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-stubborn-") as td:
            home = Path(td).resolve()
            coord = home / "Code/coordinator"
            old_labels = ("dev.coordinator.dispatch",)
            planted = _plant_old_plists(home, old_labels)
            fake = FakeLaunchd(
                loaded=set(old_labels),
                processes={8888: f"/usr/bin/python3 {coord}/drive.py --interval 15"},
                stubborn_pids={8888},
            )
            with _fake_real_home_stack(home, fake), \
                    mock.patch.object(install_coordinator.time, "sleep"):
                with self.assertRaisesRegex(RuntimeError, r"Legacy drive\.py processes still running: \[8888\]"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        install_coordinator.install_v2(ROOT, False, home, coordinator=coord)
            self.assertEqual(fake.loaded, set(old_labels))
            self.assertTrue(all(p.is_file() for p in planted))

    def test_multi_value_retirement_and_unknown_journal_shapes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-multi-") as td:
            home = Path(td).resolve()
            coord = home / "Code/coordinator"
            all_old = install_coordinator.v2_retired_jobs(ROOT)
            _plant_old_plists(home, all_old)
            fake = FakeLaunchd(
                loaded=set(all_old),
                processes={
                    1001: f"/usr/bin/python3 {coord}/drive.py",
                    1002: f"/usr/bin/python3 {coord}/drive.py --once",
                    1003: f"/opt/homebrew/bin/python3 {coord}/drive.py --interval 60",
                },
            )
            with _fake_real_home_stack(home, fake):
                with contextlib.redirect_stdout(io.StringIO()):
                    install_coordinator.install_v2(ROOT, False, home, coordinator=coord)
            self.assertEqual(fake.loaded, set(install_coordinator.V2_JOBS))
            self.assertEqual([p for p, _ in fake.killed], [1001, 1002, 1003])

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
        with _fake_real_home_stack(home, fake):
            with contextlib.redirect_stdout(io.StringIO()):
                install_coordinator.install_v2(ROOT, False, home)
        return home / install_coordinator.V2_LIB_DIR / "coordinator/v2/tick.py"

    def test_installed_v2_tick_cli_merges_and_closes_scripted_ticket_via_stateful_adapters(self) -> None:
        """Exercise the installed v2 tick.py CLI subprocess with isolated stateful gh/t3mcp shims."""
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-cli-e2e-") as td:
            home = Path(td).resolve()
            tick_script = self._install_isolated_v2(home)
            shim_bin = home / "shim-bin"
            shim_bin.mkdir()
            state_file = home / "gh-state.json"
            repo = "shyamsivakumar/mac-ops"
            state_file.write_text(json.dumps({
                "prs": {"902": {"state": "OPEN", "mergedAt": None, "baseRefName": "main", "headRefOid": PR_HEAD}},
                "issues": {"901": {"state": "OPEN"}},
                "calls": [],
            }))
            fake_gh = shim_bin / "gh"
            fake_gh.write_text(
                "#!/usr/bin/python3\n"
                "import json, os, sys\n"
                "p = os.environ['FAKE_GH_STATE']\n"
                "st = json.load(open(p))\n"
                "argv = sys.argv[1:]\n"
                "st['calls'].append(argv)\n"
                "if argv[:2] == ['pr', 'merge']:\n"
                "    pr = st['prs'][argv[2]]\n"
                "    if argv[argv.index('--match-head-commit') + 1] != pr['headRefOid']:\n"
                "        sys.stderr.write('head mismatch\\n'); sys.exit(1)\n"
                "    pr['state'] = 'MERGED'; pr['mergedAt'] = '2026-12-06T10:05:00Z'\n"
                "    json.dump(st, open(p, 'w')); print('merged')\n"
                "elif argv[:2] == ['pr', 'view']:\n"
                "    json.dump(st, open(p, 'w')); print(json.dumps(st['prs'][argv[2]]))\n"
                "elif argv[:2] == ['issue', 'close']:\n"
                "    st['issues'][argv[2]]['state'] = 'CLOSED'\n"
                "    json.dump(st, open(p, 'w')); print('closed')\n"
                "else:\n"
                "    json.dump(st, open(p, 'w')); print('ok')\n"
            )
            fake_gh.chmod(0o755)
            fake_t3 = shim_bin / "t3mcp"
            fake_t3.write_text("#!/usr/bin/python3\nimport json\nprint(json.dumps({'threadId': 'thr-1'}))\n")
            fake_t3.chmod(0o755)

            jfile = home / "events-2026-12.jsonl"
            t0 = _utc_ts(2026, 12, 6, 10, 0, 0)
            with open(jfile, "w", encoding="utf-8") as fh:
                for row in (
                    {"v": 1, "ts": t0, "event": "ticket_started", "actor": "tick", "repo": repo, "ticket": 901, "thread": "thr-build", "kind": "build", "model": "gemini-4-neon", "data": {"taskType": "standard"}},
                    {"v": 1, "ts": t0 + 60, "event": "pr_opened", "actor": "builder", "repo": repo, "ticket": 901, "pr": 902, "head": PR_HEAD, "thread": "thr-build", "data": {"base": "main"}},
                    {"v": 1, "ts": t0 + 120, "event": "gate_queued", "actor": "tick", "repo": repo, "ticket": 901, "pr": 902, "head": PR_HEAD, "thread": "thr-gate", "kind": "gate", "model": "gpt-6.2-astra", "data": {"base": "main"}},
                    {"v": 1, "ts": t0 + 180, "event": "gate_verdict", "actor": "gate", "repo": repo, "ticket": 901, "pr": 902, "head": PR_HEAD, "thread": "thr-gate", "kind": "gate", "model": "gpt-6.2-astra", "data": {"verdict": "PASS", "base": "main", "lines": f"CHECK: PASS {PR_HEAD}\nPROVIDES: PASS {PR_HEAD}\nVERDICT: PASS"}},
                ):
                    fh.write(json.dumps(row) + "\n")

            env = {
                "PATH": f"{shim_bin}:/usr/bin:/bin",
                "HOME": str(home),
                "FAKE_GH_STATE": str(state_file),
                "COORD_GH_BIN": str(fake_gh),
                "COORDQ_T3MCP": str(fake_t3),
            }
            # CLI tick 1: merges PR #902 and verifies state transition through fake gh.
            p1 = subprocess.run(
                ["/usr/bin/python3", str(tick_script), "--json", "--journal", str(jfile), "--now", str(t0 + 240),
                 "--decisions", str(home / "decisions.json"), "--owner-board", str(home / "owner.json")],
                capture_output=True, text=True, timeout=30, env=env, cwd=home,
            )
            self.assertEqual(p1.returncode, 0, p1.stderr)
            st1 = json.loads(state_file.read_text())
            self.assertEqual(st1["prs"]["902"]["state"], "MERGED")
            self.assertEqual(st1["issues"]["901"]["state"], "OPEN")

            # CLI tick 2: observes merged event in journal and closes issue #901 through fake gh.
            p2 = subprocess.run(
                ["/usr/bin/python3", str(tick_script), "--json", "--journal", str(jfile), "--now", str(t0 + 300),
                 "--decisions", str(home / "decisions.json"), "--owner-board", str(home / "owner.json")],
                capture_output=True, text=True, timeout=30, env=env, cwd=home,
            )
            self.assertEqual(p2.returncode, 0, p2.stderr)
            st2 = json.loads(state_file.read_text())
            self.assertEqual(st2["issues"]["901"]["state"], "CLOSED")
            appended_events = [json.loads(line)["event"] for line in jfile.read_text().splitlines()]
            self.assertIn("merge_intent", appended_events)
            self.assertIn("merged", appended_events)
            self.assertIn("ticket_closed", appended_events)

    def test_installed_v2_tick_replays_real_journal_days_non_circularly(self) -> None:
        raw_source = resolve_journal_path()
        self.assertTrue(raw_source.is_file(), f"missing journal source: {raw_source}")
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-replay-") as td:
            home = Path(td).resolve()
            source = _materialize_journal(raw_source, home)
            tick_script = self._install_isolated_v2(home)

            # 1. Replay 2 real journal days through the installed v2 tick CLI.
            for since_ts, until_ts in (
                (_utc_ts(2026, 12, 5, 0, 0, 0), _utc_ts(2026, 12, 6, 0, 0, 0)),
                (_utc_ts(2026, 12, 6, 0, 0, 0), _utc_ts(2026, 12, 7, 0, 0, 0)),
            ):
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

            # 2. Non-circular comparisons on strictly held-out outcomes over 2026-12-05..2026-12-06.
            stream = journal.read(source, since=_utc_ts(2026, 12, 5, 0, 0, 0), until=_utc_ts(2026, 12, 7, 0, 0, 0))
            self.assertGreater(len(stream), 100)
            by_pr: dict[tuple[str, int], list[journal.Event]] = {}
            for ev in stream:
                if ev.repo and ev.pr is not None:
                    by_pr.setdefault((ev.repo, ev.pr), []).append(ev)

            gate_checked = gate_matched = 0
            merge_checked = merge_matched = 0
            close_checked = close_matched = 0
            for (repo, pr_num), evs in by_pr.items():
                real_evs = [e for e in evs if not (e.head and len(set(e.head)) == 1)]
                for idx, ev in enumerate(real_evs):
                    # Gate: hold out recorded `verdict`; pass only preceding events + raw reviewer `lines`.
                    if ev.event == "gate_verdict" and ev.head:
                        raw_v = str((ev.data or {}).get("verdict") or "").upper()
                        lines = (ev.data or {}).get("lines")
                        if raw_v in ("PASS", "FAIL") and isinstance(lines, str) and lines.strip():
                            gate_checked += 1
                            stripped = dict(ev.to_dict())
                            d = dict(stripped.get("data") or {})
                            d.pop("verdict", None)
                            stripped["data"] = d
                            gd = gate.decide(real_evs[:idx] + [stripped], repo, pr_num, ev.head, base=str(d.get("base") or "main"))
                            if gd.verdict == raw_v:
                                gate_matched += 1
                    # Merge: slice strictly BEFORE `merge_intent`; require `action == "merge"` (not "wait").
                    elif ev.event == "merge_intent" and ev.head:
                        prior = real_evs[:idx]
                        has_pass = any(
                            p.event == "gate_verdict" and p.head == ev.head and str((p.data or {}).get("verdict") or "").upper() == "PASS"
                            for p in prior
                        )
                        if has_pass:
                            merge_checked += 1
                            ld = land.decide(prior, repo, pr_num, head=ev.head, base=str((ev.data or {}).get("base") or "main"))
                            if ld.action == "merge":
                                merge_matched += 1
                    # Close: slice strictly BEFORE `ticket_closed`; require `action == "close"`.
                    elif ev.event == "ticket_closed":
                        prior = real_evs[:idx]
                        merged_prior = [p for p in prior if p.event == "merged"]
                        if merged_prior:
                            close_checked += 1
                            m_ev = merged_prior[-1]
                            ld = land.decide(prior, repo, pr_num, head=m_ev.head, base=str((m_ev.data or {}).get("base") or "main"))
                            if ld.action == "close":
                                close_matched += 1

            self.assertGreater(gate_checked, 0, "expected real raw-lines gate witnesses")
            self.assertGreater(merge_checked, 0, "expected real pre-merge_intent witnesses")
            self.assertGreater(close_checked, 0, "expected real pre-ticket_closed witnesses")
            self.assertGreaterEqual(gate_matched / gate_checked, 0.95, f"gate agreement {gate_matched}/{gate_checked}")
            self.assertGreaterEqual(merge_matched / merge_checked, 0.95, f"merge agreement {merge_matched}/{merge_checked}")
            self.assertGreaterEqual(close_matched / close_checked, 0.95, f"close agreement {close_matched}/{close_checked}")


class V2CutoverRollbackRegressionTests(unittest.TestCase):
    def test_f1_rollback_before_job_changes_preserves_running_v2_tick(self) -> None:
        with mock.patch.object(install_coordinator, "is_real_home", return_value=True), \
                mock.patch.object(install_coordinator, "job_loaded", return_value=True), \
                mock.patch.object(install_coordinator, "run_status", return_value=0) as launchctl:
            errors = install_coordinator._rollback_v2_handoff(Path("/unused"), None, [])
        self.assertEqual(errors, [])
        launchctl.assert_not_called()

    def test_f1_failed_reinstall_preserves_existing_v2_tick_across_smoke_reload_and_receipt_errors(self) -> None:
        # 1. Smoke failure during reinstall keeps previously running v2 tick loaded and restores files.
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-reinstall-smoke-") as td:
            home = Path(td).resolve()
            fake = FakeLaunchd()
            with _fake_real_home_stack(home, fake):
                with contextlib.redirect_stdout(io.StringIO()):
                    install_coordinator.install_v2(ROOT, False, home, interval=60)
            v2_plist = home / "Library/LaunchAgents/dev.coordinator.v2.tick.plist"
            orig_bytes = v2_plist.read_bytes()
            fake.calls.clear()
            with _fake_real_home_stack(home, fake), \
                    mock.patch.object(
                        install_coordinator, "v2_smoke_checks",
                        return_value=[{"command": ["tick.py"], "healthy": False, "error": "smoke fail"}],
                    ):
                with self.assertRaisesRegex(RuntimeError, "replaced files rolled back"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        install_coordinator.install_v2(ROOT, False, home, interval=120)
            self.assertEqual(fake.loaded, set(install_coordinator.V2_JOBS))
            self.assertEqual(v2_plist.read_bytes(), orig_bytes)
            self.assertFalse(any(c[:2] == ["launchctl", "bootout"] for c in fake.calls))

        # 2. Failed reload bootstrap mid-reinstall restores original plist and re-bootstraps v2 tick.
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-reinstall-reload-") as td:
            home = Path(td).resolve()
            fake = FakeLaunchd()
            with _fake_real_home_stack(home, fake):
                with contextlib.redirect_stdout(io.StringIO()):
                    install_coordinator.install_v2(ROOT, False, home, interval=60)
            v2_plist = home / "Library/LaunchAgents/dev.coordinator.v2.tick.plist"
            orig_bytes = v2_plist.read_bytes()
            real_run_status_text = install_coordinator.run_status_text
            boot_attempts = 0

            def fail_first_bootstrap(cmd):
                nonlocal boot_attempts
                if cmd[:2] == ["launchctl", "bootstrap"] and str(v2_plist) in cmd:
                    boot_attempts += 1
                    if boot_attempts == 1:
                        return 5, "Bootstrap failed: 5: injected"
                return real_run_status_text(cmd)

            with _fake_real_home_stack(home, fake), \
                    mock.patch.object(install_coordinator, "run_status_text", side_effect=fail_first_bootstrap):
                with self.assertRaisesRegex(RuntimeError, "replaced files rolled back"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        install_coordinator.install_v2(ROOT, False, home, interval=120)
            self.assertEqual(boot_attempts, 2)
            self.assertEqual(fake.loaded, set(install_coordinator.V2_JOBS))
            self.assertEqual(v2_plist.read_bytes(), orig_bytes)

        # 3. Receipt write failure after successful reinstall reload restores original plist and reloads v2 tick.
        # Also verify launchd actually reloaded the restored 60s StartInterval (not just file bytes).
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-reinstall-receipt-") as td:
            home = Path(td).resolve()
            bootstrapped: dict[str, dict] = {}
            fake = FakeLaunchd()
            orig_run_subprocess = fake.run_subprocess

            def tracking_run(real_run):
                base = orig_run_subprocess(real_run)

                def wrapped(argv, *args, **kwargs):
                    res = base(argv, *args, **kwargs)
                    if argv and Path(argv[0]).name == "launchctl" and len(argv) >= 4 and argv[1] == "bootstrap":
                        parsed = plistlib.loads(Path(argv[3]).read_bytes())
                        bootstrapped[parsed["Label"]] = parsed
                    return res

                return wrapped

            fake.run_subprocess = tracking_run  # type: ignore[method-assign]
            with _fake_real_home_stack(home, fake):
                with contextlib.redirect_stdout(io.StringIO()):
                    install_coordinator.install_v2(ROOT, False, home, interval=60)
            self.assertEqual(bootstrapped[install_coordinator.V2_TICK_JOB]["StartInterval"], 60)
            v2_plist = home / "Library/LaunchAgents/dev.coordinator.v2.tick.plist"
            orig_bytes = v2_plist.read_bytes()
            receipt_path = home / ".local/state/mac-ops" / install_coordinator.RECEIPT_NAME
            real_write = install_coordinator.write

            def fail_receipt_write(target, data, mode, backups, *args, **kwargs):
                if target == receipt_path:
                    raise OSError("disk full on receipt")
                return real_write(target, data, mode, backups, *args, **kwargs)

            with _fake_real_home_stack(home, fake), \
                    mock.patch.object(install_coordinator, "write", side_effect=fail_receipt_write):
                with self.assertRaisesRegex(RuntimeError, "replaced files rolled back"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        install_coordinator.install_v2(ROOT, False, home, interval=120)
            self.assertEqual(fake.loaded, set(install_coordinator.V2_JOBS))
            self.assertEqual(v2_plist.read_bytes(), orig_bytes)
            self.assertEqual(bootstrapped[install_coordinator.V2_TICK_JOB]["StartInterval"], 60)

        # 4. First-time install failing on receipt write AFTER bootstrapping v2 tick unloads v2 and restores legacy jobs.
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-fresh-receipt-") as td:
            home = Path(td).resolve()
            old_labels = ("dev.coordinator.dispatch",)
            planted = _plant_old_plists(home, old_labels)
            fake = FakeLaunchd(loaded=set(old_labels))
            receipt_path = home / ".local/state/mac-ops" / install_coordinator.RECEIPT_NAME
            real_write = install_coordinator.write

            def fail_receipt_write(target, data, mode, backups, *args, **kwargs):
                if target == receipt_path:
                    raise OSError("disk full on receipt")
                return real_write(target, data, mode, backups, *args, **kwargs)

            with _fake_real_home_stack(home, fake), \
                    mock.patch.object(install_coordinator, "write", side_effect=fail_receipt_write):
                with self.assertRaisesRegex(RuntimeError, "replaced files rolled back"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        install_coordinator.install_v2(ROOT, False, home)
            self.assertEqual(fake.loaded, set(old_labels))
            self.assertNotIn(install_coordinator.V2_TICK_JOB, fake.loaded)
            self.assertTrue(all(p.is_file() for p in planted))

    def test_f2_unlink_failure_keeps_bootout_record_and_restores_job(self) -> None:
        # 1. Exact unit check: unlink PermissionError after bootout still emits rollback record.
        plist = mock.Mock(spec=Path)
        plist.is_file.return_value = True
        plist.read_bytes.return_value = b"original"
        plist.unlink.side_effect = PermissionError("denied")
        with mock.patch.object(install_coordinator, "retired_plist", return_value=plist), \
                mock.patch.object(install_coordinator, "is_real_home", return_value=True), \
                mock.patch.object(install_coordinator, "job_loaded", side_effect=[True, False]), \
                mock.patch.object(install_coordinator, "run_status", return_value=0), \
                mock.patch.object(install_coordinator, "job_released", return_value=True):
            _, still_loaded, records = install_coordinator.retire_v2_legacy_jobs(Path("/unused"), ("legacy",))
        self.assertEqual(still_loaded, ["legacy"])
        self.assertIn(("legacy", plist, b"original", True), records)

        # 2. End-to-end cutover: unlink PermissionError aborts install and re-bootstraps unloaded legacy job
        # without requiring a rewrite of the still-intact plist on disk.
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-unlink-fail-") as td:
            home = Path(td).resolve()
            old_labels = ("dev.coordinator.dispatch", "dev.coordinator.lanes")
            planted = _plant_old_plists(home, old_labels)
            target_plist = planted[1]
            fake = FakeLaunchd(loaded=set(old_labels))
            real_unlink = Path.unlink
            real_atomic_write = install_coordinator.atomic_write

            def deny_target_unlink(path_self, *args, **kwargs):
                if path_self == target_plist:
                    raise PermissionError("read-only LaunchAgents")
                return real_unlink(path_self, *args, **kwargs)

            def deny_target_rewrite(target, *args, **kwargs):
                if target == target_plist:
                    raise PermissionError("read-only LaunchAgents")
                return real_atomic_write(target, *args, **kwargs)

            with _fake_real_home_stack(home, fake), \
                    mock.patch.object(Path, "unlink", autospec=True, side_effect=deny_target_unlink), \
                    mock.patch.object(install_coordinator, "atomic_write", side_effect=deny_target_rewrite):
                with self.assertRaisesRegex(RuntimeError, "Legacy coordinator jobs still loaded: dev.coordinator.lanes"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        install_coordinator.install_v2(ROOT, False, home)
            self.assertEqual(fake.loaded, set(old_labels))
            self.assertTrue(all(p.is_file() for p in planted))
            self.assertNotIn(install_coordinator.V2_TICK_JOB, fake.loaded)

    def test_f2_later_plist_read_error_or_unexpected_error_preserves_earlier_retirement_records(self) -> None:
        # 1. Unreadable later plist (read_bytes PermissionError) keeps earlier retired job in rollback.
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-read-fail-") as td:
            home = Path(td).resolve()
            old_labels = ("dev.coordinator.dispatch", "dev.coordinator.lanes")
            planted = _plant_old_plists(home, old_labels)
            unreadable_plist = planted[1]
            fake = FakeLaunchd(loaded=set(old_labels))
            real_read_bytes = Path.read_bytes

            def deny_second_read(path_self):
                if path_self == unreadable_plist:
                    raise PermissionError("unreadable plist")
                return real_read_bytes(path_self)

            with _fake_real_home_stack(home, fake), \
                    mock.patch.object(Path, "read_bytes", autospec=True, side_effect=deny_second_read):
                with self.assertRaisesRegex(RuntimeError, "Legacy coordinator jobs still loaded: dev.coordinator.lanes"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        install_coordinator.install_v2(ROOT, False, home)
            self.assertEqual(fake.loaded, set(old_labels))
            self.assertTrue(all(p.is_file() for p in planted))
            self.assertNotIn(install_coordinator.V2_TICK_JOB, fake.loaded)

        # 2. Unexpected exception raised mid-loop after job 1 is retired still rolls back job 1 via shared records list.
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-midloop-exc-") as td:
            home = Path(td).resolve()
            old_labels = ("dev.coordinator.dispatch", "dev.coordinator.lanes")
            planted = _plant_old_plists(home, old_labels)
            fake = FakeLaunchd(loaded=set(old_labels))
            real_job_loaded = install_coordinator.job_loaded

            def fail_on_second_label(label):
                if label == "dev.coordinator.lanes":
                    raise OSError("transient launchctl failure")
                return real_job_loaded(label)

            with _fake_real_home_stack(home, fake), \
                    mock.patch.object(install_coordinator, "job_loaded", side_effect=fail_on_second_label):
                with self.assertRaisesRegex(RuntimeError, "transient launchctl failure"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        install_coordinator.install_v2(ROOT, False, home)
            self.assertEqual(fake.loaded, set(old_labels))
            self.assertTrue(all(p.is_file() for p in planted))
            self.assertNotIn(install_coordinator.V2_TICK_JOB, fake.loaded)

    def test_selfreview_timeout_missing_plist_external_v2_release_wait_and_revive_rollback(self) -> None:
        # 1. Accepted legacy bootout followed by release timeout records rollback and reconciles or surfaces incomplete.
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-timeout-rb-") as td:
            home = Path(td).resolve()
            old = "dev.coordinator.dispatch"
            planted = _plant_old_plists(home, (old,))
            fake = FakeLaunchd(loaded={old})
            with _fake_real_home_stack(home, fake), \
                    mock.patch.object(install_coordinator, "job_released", return_value=False):
                with self.assertRaisesRegex(RuntimeError, "replaced files rolled back"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        install_coordinator.install_v2(ROOT, False, home)
            self.assertIn(old, fake.loaded)
            self.assertTrue(planted[0].is_file())

            # If job stays loaded through rollback timeout too, report rollback incomplete.
            with mock.patch.object(install_coordinator, "is_real_home", return_value=True), \
                    mock.patch.object(install_coordinator, "job_loaded", return_value=True), \
                    mock.patch.object(install_coordinator, "job_released", return_value=False):
                errs = install_coordinator._rollback_v2_handoff(
                    home, None, [(old, planted[0], planted[0].read_bytes(), True)],
                )
            self.assertTrue(any("bootout release still pending" in e for e in errs), errs)

        # 2. Loaded legacy or v2 job with missing plist is refused before bootout; direct rollback reports missing plist.
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-missing-plist-") as td:
            home = Path(td).resolve()
            old = "dev.coordinator.dispatch"
            fake = FakeLaunchd(loaded={old})
            with _fake_real_home_stack(home, fake):
                with self.assertRaisesRegex(RuntimeError, "Legacy coordinator jobs still loaded: dev.coordinator.dispatch"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        install_coordinator.install_v2(ROOT, False, home)
            self.assertIn(old, fake.loaded)
            self.assertFalse(any(c[:2] == ["launchctl", "bootout"] for c in fake.calls))

            missing = home / "Library/LaunchAgents/dev.coordinator.dispatch.plist"
            with mock.patch.object(install_coordinator, "is_real_home", return_value=True):
                errs_leg = install_coordinator._rollback_v2_handoff(home, None, [(old, missing, None, True)])
                errs_v2 = install_coordinator._rollback_v2_handoff(
                    home, None, [], v2_mutations={"reloaded"},
                    v2_plist=home / "Library/LaunchAgents/dev.coordinator.v2.tick.plist",
                )
            self.assertTrue(any("missing plist" in e for e in errs_leg), errs_leg)
            self.assertTrue(any("missing plist" in e for e in errs_v2), errs_v2)

            # Loaded v2 tick with missing plist refuses before touching files or legacy jobs.
            fake_v2 = FakeLaunchd(loaded={install_coordinator.V2_TICK_JOB})
            with _fake_real_home_stack(home, fake_v2):
                with self.assertRaisesRegex(RuntimeError, "Cannot replace loaded dev.coordinator.v2.tick: missing plist"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        install_coordinator.install_v2(ROOT, False, home)
            self.assertIn(install_coordinator.V2_TICK_JOB, fake_v2.loaded)

        # 3. External actor loads v2 tick during retirement while plist is unchanged -> receipt failure does NOT unload it.
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-external-load-") as td:
            home = Path(td).resolve()
            fake = FakeLaunchd()
            with _fake_real_home_stack(home, fake):
                with contextlib.redirect_stdout(io.StringIO()):
                    install_coordinator.install_v2(ROOT, False, home)
            receipt_path = home / ".local/state/mac-ops" / install_coordinator.RECEIPT_NAME
            receipt_path.unlink()
            fake.loaded.discard(install_coordinator.V2_TICK_JOB)
            old_labels = ("dev.coordinator.dispatch",)
            _plant_old_plists(home, old_labels)
            fake.loaded.add("dev.coordinator.dispatch")
            real_retire = install_coordinator.retire_v2_legacy_jobs
            real_atomic = install_coordinator.atomic_write

            def retire_with_external_load(*args, **kwargs):
                res = real_retire(*args, **kwargs)
                fake.loaded.add(install_coordinator.V2_TICK_JOB)
                return res

            def fail_receipt_atomic(target, *args, **kwargs):
                if target == receipt_path:
                    raise OSError("disk full on receipt")
                return real_atomic(target, *args, **kwargs)

            with _fake_real_home_stack(home, fake), \
                    mock.patch.object(install_coordinator, "retire_v2_legacy_jobs", side_effect=retire_with_external_load), \
                    mock.patch.object(install_coordinator, "atomic_write", side_effect=fail_receipt_atomic):
                with self.assertRaisesRegex(RuntimeError, "disk full on receipt"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        install_coordinator.install_v2(ROOT, False, home)
            self.assertIn(install_coordinator.V2_TICK_JOB, fake.loaded)

        # 4. Fresh-cutover rollback waits for confirmed v2 release before legacy bootstrap; timeout reports incomplete.
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-release-wait-") as td:
            home = Path(td).resolve()
            old = "dev.coordinator.dispatch"
            planted = _plant_old_plists(home, (old,))
            fake = FakeLaunchd(loaded={install_coordinator.V2_TICK_JOB})
            fake.print_sequence[install_coordinator.V2_TICK_JOB] = [0, 113]
            with _fake_real_home_stack(home, fake), \
                    mock.patch.object(install_coordinator.time, "sleep"):
                errs = install_coordinator._rollback_v2_handoff(
                    home, None, [(old, planted[0], planted[0].read_bytes(), True)],
                    v2_mutations={"loaded"},
                )
            self.assertEqual(errs, [])
            self.assertEqual(fake.loaded, {old})
            print_idxs = [i for i, c in enumerate(fake.calls) if c[:2] == ["launchctl", "print"]]
            boot_idxs = [i for i, c in enumerate(fake.calls) if c[:2] == ["launchctl", "bootstrap"]]
            self.assertEqual(len(print_idxs), 2)
            self.assertTrue(boot_idxs and max(print_idxs) < min(boot_idxs))

            fake_stuck = FakeLaunchd(loaded={install_coordinator.V2_TICK_JOB})
            with _fake_real_home_stack(home, fake_stuck), \
                    mock.patch.object(install_coordinator, "job_released", return_value=False):
                errs_stuck = install_coordinator._rollback_v2_handoff(
                    home, None, [(old, planted[0], planted[0].read_bytes(), True)],
                    v2_mutations={"loaded"},
                )
            self.assertTrue(any("could not unload" in e for e in errs_stuck), errs_stuck)
            self.assertNotIn(old, fake_stuck.loaded)

        # 5. --revive-disabled enabled override is restored to disabled on later receipt failure.
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-revive-rb-") as td:
            home = Path(td).resolve()
            old_labels = ("dev.coordinator.dispatch",)
            planted = _plant_old_plists(home, old_labels)
            fake = FakeLaunchd(loaded=set(old_labels), disabled={install_coordinator.V2_TICK_JOB})
            receipt_path = home / ".local/state/mac-ops" / install_coordinator.RECEIPT_NAME
            real_write = install_coordinator.write

            def fail_receipt(target, data, mode, backups, *args, **kwargs):
                if target == receipt_path:
                    raise OSError("disk full on receipt")
                return real_write(target, data, mode, backups, *args, **kwargs)

            with _fake_real_home_stack(home, fake), \
                    mock.patch.object(install_coordinator, "write", side_effect=fail_receipt):
                with self.assertRaisesRegex(RuntimeError, "replaced files rolled back"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        install_coordinator.install_v2(
                            ROOT, False, home, revive_disabled=install_coordinator.V2_TICK_JOB,
                        )
            self.assertEqual(fake.loaded, set(old_labels))
            self.assertIn(install_coordinator.V2_TICK_JOB, fake.disabled)
            self.assertTrue(all(p.is_file() for p in planted))

    def test_f1_external_v2_tick_excludes_legacy_dispatcher_on_rollback(self) -> None:
        # 1. Direct rollback guard: externally loaded v2 tick with empty mutations keeps legacy unloaded and reports error.
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-ext-guard-") as td:
            home = Path(td).resolve()
            old = "dev.coordinator.dispatch"
            plist, = _plant_old_plists(home, (old,))
            fake = FakeLaunchd(loaded={install_coordinator.V2_TICK_JOB})
            with _fake_real_home_stack(home, fake):
                errors = install_coordinator._rollback_v2_handoff(
                    home, None, [(old, plist, plist.read_bytes(), True)], v2_mutations=set(),
                )
            self.assertEqual(fake.loaded, {install_coordinator.V2_TICK_JOB})
            self.assertTrue(any(f"skipped re-bootstrap {old}: {install_coordinator.V2_TICK_JOB} still loaded" in e for e in errors), errors)

        # 2. End-to-end external v2 load during retirement + receipt failure preserves v2, keeps legacy down, reports incomplete.
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-ext-e2e-") as td:
            home = Path(td).resolve()
            fake = FakeLaunchd()
            with _fake_real_home_stack(home, fake):
                with contextlib.redirect_stdout(io.StringIO()):
                    install_coordinator.install_v2(ROOT, False, home)
            receipt_path = home / ".local/state/mac-ops" / install_coordinator.RECEIPT_NAME
            receipt_path.unlink()
            fake.loaded.discard(install_coordinator.V2_TICK_JOB)
            old_labels = ("dev.coordinator.dispatch", "dev.coordinator.lanes")
            planted = _plant_old_plists(home, old_labels)
            fake.loaded.update(old_labels)
            real_retire = install_coordinator.retire_v2_legacy_jobs
            real_atomic = install_coordinator.atomic_write

            def retire_with_external_load(*args, **kwargs):
                res = real_retire(*args, **kwargs)
                fake.loaded.add(install_coordinator.V2_TICK_JOB)
                return res

            def fail_receipt_atomic(target, *args, **kwargs):
                if target == receipt_path:
                    raise OSError("disk full on receipt")
                return real_atomic(target, *args, **kwargs)

            with _fake_real_home_stack(home, fake),                     mock.patch.object(install_coordinator, "retire_v2_legacy_jobs", side_effect=retire_with_external_load),                     mock.patch.object(install_coordinator, "atomic_write", side_effect=fail_receipt_atomic):
                with self.assertRaisesRegex(RuntimeError, r"rollback incomplete:.*skipped re-bootstrap dev\.coordinator\.dispatch"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        install_coordinator.install_v2(ROOT, False, home)
            self.assertEqual(fake.loaded, set(install_coordinator.V2_JOBS))
            self.assertTrue(all(p.is_file() for p in planted))

        # 3. Failed reload rollback restores v2 tick before considering retired legacy jobs so dual coordinators never start.
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-reload-legacy-") as td:
            home = Path(td).resolve()
            fake = FakeLaunchd()
            with _fake_real_home_stack(home, fake):
                with contextlib.redirect_stdout(io.StringIO()):
                    install_coordinator.install_v2(ROOT, False, home, interval=60)
            old = "dev.coordinator.dispatch"
            planted = _plant_old_plists(home, (old,))
            fake.loaded.add(old)
            v2_plist = home / "Library/LaunchAgents/dev.coordinator.v2.tick.plist"
            real_run_status_text = install_coordinator.run_status_text
            boot_attempts = 0

            def fail_first_v2_bootstrap(cmd):
                nonlocal boot_attempts
                if cmd[:2] == ["launchctl", "bootstrap"] and str(v2_plist) in cmd:
                    boot_attempts += 1
                    if boot_attempts == 1:
                        return 5, "Bootstrap failed: 5: injected"
                return real_run_status_text(cmd)

            with _fake_real_home_stack(home, fake),                     mock.patch.object(install_coordinator, "run_status_text", side_effect=fail_first_v2_bootstrap):
                with self.assertRaisesRegex(RuntimeError, r"rollback incomplete:.*skipped re-bootstrap dev\.coordinator\.dispatch"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        install_coordinator.install_v2(ROOT, False, home, interval=120)
            self.assertEqual(boot_attempts, 2)
            self.assertEqual(fake.loaded, set(install_coordinator.V2_JOBS))
            self.assertTrue(planted[0].is_file())

        # 4. External v2 load appearing between two legacy restores unloads the already-restored legacy job.
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-mid-rb-") as td:
            home = Path(td).resolve()
            labels = ("dev.coordinator.lanes", "dev.coordinator.dispatch")
            p_lanes, p_dispatch = _plant_old_plists(home, labels)
            fake = FakeLaunchd(loaded=set())
            real_run_status_text = install_coordinator.run_status_text

            def inject_v2_after_first_bootstrap(cmd):
                res = real_run_status_text(cmd)
                if cmd[:2] == ["launchctl", "bootstrap"] and str(p_dispatch) in cmd:
                    fake.loaded.add(install_coordinator.V2_TICK_JOB)
                return res

            records = [
                ("dev.coordinator.lanes", p_lanes, p_lanes.read_bytes(), True),
                ("dev.coordinator.dispatch", p_dispatch, p_dispatch.read_bytes(), True),
            ]
            with _fake_real_home_stack(home, fake),                     mock.patch.object(install_coordinator, "run_status_text", side_effect=inject_v2_after_first_bootstrap):
                errors = install_coordinator._rollback_v2_handoff(home, None, records, v2_mutations=set())
            self.assertEqual(fake.loaded, {install_coordinator.V2_TICK_JOB})
            self.assertTrue(any("skipped re-bootstrap dev.coordinator.lanes" in e for e in errors), errors)
            self.assertTrue(any("unloaded dev.coordinator.dispatch" in e for e in errors), errors)

        # 5. Indeterminate v2 status query (launchctl list I/O error) refuses legacy bootstrap and reports incomplete.
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-ioerr-") as td:
            home = Path(td).resolve()
            labels = ("dev.coordinator.lanes", "dev.coordinator.dispatch")
            p_lanes, p_dispatch = _plant_old_plists(home, labels)
            fake = FakeLaunchd(loaded={install_coordinator.V2_TICK_JOB})
            real_run_status = install_coordinator.run_status

            def fail_v2_list(argv, *args, **kwargs):
                if argv == ["launchctl", "list", install_coordinator.V2_TICK_JOB]:
                    return 5
                return real_run_status(argv, *args, **kwargs)

            records = [
                ("dev.coordinator.lanes", p_lanes, p_lanes.read_bytes(), True),
                ("dev.coordinator.dispatch", p_dispatch, p_dispatch.read_bytes(), True),
            ]
            with _fake_real_home_stack(home, fake),                     mock.patch.object(install_coordinator, "run_status", side_effect=fail_v2_list):
                errors = install_coordinator._rollback_v2_handoff(home, None, records, v2_mutations=set())
            self.assertEqual(fake.loaded, {install_coordinator.V2_TICK_JOB})
            self.assertEqual(len(errors), 2, errors)
            self.assertTrue(all("could not verify dev.coordinator.v2.tick is unloaded" in e for e in errors), errors)



class V2ToolsAndRetiredLinksTests(unittest.TestCase):
    def test_install_v2_retires_old_bin_links_keeps_tools_and_gh_unbroken_and_rolls_back(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-tools-") as td:
            root = Path(td).resolve()
            home = root / "home"
            real_bin = root / "real-bin"
            real_bin.mkdir(parents=True)
            real_gh = real_bin / "gh"
            real_gh.write_text("#!/bin/sh\necho 'gh version 2.99.0 (fake-real)'\n")
            real_gh.chmod(0o755)

            # Seed an old release with retired + kept links plus an unrelated user link
            old_rel = home / install_coordinator.BIN_RELEASES / "releases" / "20261206-000000-old"
            old_rel.mkdir(parents=True)
            bin_dir = home / ".local/bin"
            bin_dir.mkdir(parents=True)
            for name in ("coordq", "overnight", "lane_driver.py", "supervisor.py", "selftest.py", "gh", "ticket", "alarms.py"):
                (old_rel / name).write_text("#!/bin/sh\necho old\n")
                (old_rel / name).chmod(0o755)
                (bin_dir / name).symlink_to(f"../lib/coordinator/current/{name}")
            (home / install_coordinator.BIN_RELEASES / "current").symlink_to("releases/20261206-000000-old")
            unrelated_target = root / "other-tool"
            unrelated_target.write_text("#!/bin/sh\necho keep\n")
            (bin_dir / "custom-user-tool").symlink_to(str(unrelated_target))

            # 1. Smoke failure rolls back current release AND restores retired links.
            fake_rb = FakeLaunchd()
            path_with_shim = f"{bin_dir}:{real_bin}:/usr/bin:/bin"
            with _fake_real_home_stack(home, fake_rb), \
                    mock.patch.dict(os.environ, {"PATH": path_with_shim}), \
                    mock.patch.object(
                        install_coordinator, "v2_smoke_checks",
                        return_value=[{"command": ["ticket"], "healthy": False, "error": "forced"}],
                    ):
                with self.assertRaisesRegex(RuntimeError, "replaced files rolled back"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        install_coordinator.install_v2(ROOT, False, home)
            self.assertEqual(os.readlink(home / install_coordinator.BIN_RELEASES / "current"), "releases/20261206-000000-old")
            for retired_name in ("coordq", "overnight", "lane_driver.py", "supervisor.py", "selftest.py"):
                self.assertTrue((bin_dir / retired_name).is_symlink(), f"rollback lost {retired_name}")

            # 2. Successful install_v2 exposes new release, removes retired links, keeps gh & tools working.
            fake = FakeLaunchd()
            with _fake_real_home_stack(home, fake), mock.patch.dict(os.environ, {"PATH": path_with_shim}):
                with contextlib.redirect_stdout(io.StringIO()):
                    install_coordinator.install_v2(ROOT, False, home)

            for retired_name in ("coordq", "overnight", "lane_driver.py", "supervisor.py", "selftest.py"):
                self.assertFalse((bin_dir / retired_name).exists() or (bin_dir / retired_name).is_symlink(),
                                 f"retired link still present: {retired_name}")
            self.assertTrue((bin_dir / "custom-user-tool").is_symlink())
            dangling = [e.name for e in bin_dir.iterdir() if e.is_symlink() and not e.exists()]
            self.assertEqual(dangling, [], f"dangling links in ~/.local/bin: {dangling}")

            # Kept tools all work directly from installed ~/.local/bin
            env = {**os.environ, "HOME": str(home), "PATH": path_with_shim, "COORDINATOR_GH_VIA": "gateway"}
            gh_out = subprocess.run([str(bin_dir / "gh"), "--version"], env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(gh_out.returncode, 0, gh_out.stderr)
            self.assertIn("fake-real", gh_out.stdout)
            for sub in ("open", "set"):
                tk_out = subprocess.run(["/usr/bin/python3", str(bin_dir / "ticket"), sub, "--help"], env=env, capture_output=True, text=True, timeout=15)
                self.assertEqual(tk_out.returncode, 0, tk_out.stderr)
            al_out = subprocess.run(
                ["/usr/bin/python3", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import alarms, models; assert callable(alarms.board_update) and callable(models.pi_routes)", str(bin_dir)],
                env=env, capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(al_out.returncode, 0, al_out.stderr)

            # 3. Stripped PATH omitting ~/.local/bin preserves existing gh symlink (never dangles).
            with _fake_real_home_stack(home, fake), mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}):
                wanted: list = []
                install_coordinator.v2_changes(ROOT, home, out_wanted=wanted)
                wanted_bin = {t for t, _, _ in wanted if install_coordinator.bin_link_target(t, home) is not None}
                self.assertIn(bin_dir / "gh", wanted_bin)
                self.assertEqual(install_coordinator.retired_bin_links(home, wanted_bin), [])

    def test_migration_preserves_retired_links_until_second_install_and_missing_tool_fails_smoke(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mac-ops-v2-mig-") as td:
            home = Path(td).resolve()
            old_rel = home / install_coordinator.BIN_RELEASES / "releases/20261206-000000-old"
            old_rel.mkdir(parents=True)
            bin_dir = home / ".local/bin"
            bin_dir.mkdir(parents=True)
            for name in ("coordq", "overnight"):
                (old_rel / name).write_text("#!/bin/sh\necho old\n")
                (old_rel / name).chmod(0o755)
                (bin_dir / name).symlink_to(f"../lib/coordinator/current/{name}")
            (home / install_coordinator.BIN_RELEASES / "current").symlink_to("releases/20261206-000000-old")
            # One wanted tool is a legacy regular file -> triggers atomic migration pass.
            (bin_dir / "ticket").write_text("#!/bin/sh\necho legacy-regular\n")
            (bin_dir / "ticket").chmod(0o755)

            fake = FakeLaunchd()
            with _fake_real_home_stack(home, fake):
                out1 = io.StringIO()
                with contextlib.redirect_stdout(out1):
                    install_coordinator.install_v2(ROOT, False, home)
            self.assertIn("Migrated ~/.local/bin", out1.getvalue())
            dangling_after_mig = [e.name for e in bin_dir.iterdir() if e.is_symlink() and not e.exists()]
            self.assertEqual(dangling_after_mig, [], f"migration left dangling links: {dangling_after_mig}")

            # Second install completes cutover and removes retired links.
            with _fake_real_home_stack(home, fake), \
                    mock.patch.object(install_coordinator, "legacy_bin_readers", return_value=[]):
                with contextlib.redirect_stdout(io.StringIO()):
                    install_coordinator.install_v2(ROOT, False, home)
            self.assertFalse((bin_dir / "coordq").is_symlink())
            self.assertFalse((bin_dir / "overnight").is_symlink())
            self.assertEqual([e.name for e in bin_dir.iterdir() if e.is_symlink() and not e.exists()], [])

            # Missing/dangling kept tool MUST fail v2_smoke_checks (never silently pass).
            (bin_dir / "ticket").unlink()
            checks = install_coordinator.v2_smoke_checks(home)
            self.assertFalse(all(c["healthy"] for c in checks), checks)



class V2StatusLineTests(unittest.TestCase):
    def test_status_line_json_text_invalid_args_and_tools_plan(self) -> None:
        script = ROOT / "coordinator" / "tools" / "status_line.py"
        self.assertTrue(script.is_file())
        with tempfile.TemporaryDirectory(prefix="mac-ops-status-line-") as td:
            root = Path(td)
            jdir = root / "journal"
            jdir.mkdir()
            now = 1_800_000_000.0
            rows = [
                json.dumps({"ts": now - 600, "event": "merged", "repo": "o/r", "pr": 1}),
                json.dumps({"ts": now - 500, "event": "gate_queued", "repo": "o/r", "pr": 2}),
                json.dumps({"ts": now - 400, "event": "round_cap", "repo": "o/r", "pr": 3}),
                json.dumps({"ts": now - 9000, "event": "attempt_started", "attempt": "ticket:o/r#4:a1"}),
                json.dumps({"ts": now - 9000, "event": "attempt_started", "attempt": "ticket:o/r#5:a1"}),
                json.dumps({"ts": now - 100, "event": "attempt_ended", "attempt": "ticket:o/r#5:a1"}),
                json.dumps({"ts": now - 8000, "event": "decision_raised", "data": {"subject": "card-1"}}),
                "{bad-json",
            ]
            (jdir / "events-2026-12.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")
            blocked = root / "blocked.json"
            blocked.write_text(json.dumps({"blocked": {"openai-api:gpt": {"expires_at": now + 3600}}}), encoding="utf-8")
            decisions = root / "decisions.json"
            decisions.write_text(json.dumps({"updated": now - 300, "items": [{"id": "card-1", "kind": "action"}]}), encoding="utf-8")

            base = ["/usr/bin/python3", str(script), "--journal-dir", str(jdir), "--blocked-file", str(blocked), "--decisions-file", str(decisions), "--now", str(now)]
            res_json = subprocess.run([*base, "--json"], capture_output=True, text=True, timeout=15)
            self.assertEqual(res_json.returncode, 0, res_json.stderr)
            snap = json.loads(res_json.stdout)
            self.assertEqual(snap, {
                "blocked_providers": 1,
                "merges": 1,
                "oldest_waiting_on_shyam": {"age_minutes": 133, "id": "card-1"},
                "open_prs_at_gate": 1,
                "round_cap_prs": 1,
                "stalled_attempts": 1,
                "unreadable_lines": 1,
            })
            res_txt = subprocess.run(base, capture_output=True, text=True, timeout=15)
            self.assertEqual(res_txt.returncode, 0, res_txt.stderr)
            self.assertEqual(res_txt.stdout.strip(), "merges=1 gate=1 round_cap=1 stalled=1 blocked=1 waiting_shyam=card-1(2h13m) unreadable=1")

            bad = subprocess.run(["/usr/bin/python3", str(script), "--hours", "0"], capture_output=True, text=True, timeout=15)
            self.assertEqual(bad.returncode, 2)
            self.assertIn("invalid numeric option", bad.stderr)

        plan = install_coordinator.tools_plan(ROOT, Path("/tmp/home"))
        hits = [mode for src, dst, mode in plan if src.name == "status_line.py" and dst.name == "status_line.py"]
        self.assertEqual(hits, [0o755])


class V2ReplayGateTests(unittest.TestCase):
    SCENARIO_DIR = ROOT / "coordinator" / "replay" / "scenarios" / "gate-pass-flip"
    SCRIPT = ROOT / "scripts" / "replay_gate"

    def test_replay_gate_passes_and_catches_mutation_and_repeatability(self) -> None:
        ok_proc = subprocess.run(
            ["/usr/bin/python3", str(self.SCRIPT), "--scenario", str(self.SCENARIO_DIR), "--repeat-check", "--json"],
            cwd=ROOT, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(ok_proc.returncode, 0, ok_proc.stderr)
        ok_payload = json.loads(ok_proc.stdout)
        self.assertTrue(ok_payload["ok"])
        self.assertEqual(len(ok_payload["results"]), 1)
        res0 = ok_payload["results"][0]
        self.assertTrue(res0["ok"])
        self.assertTrue(res0["repeat_ok"])
        pr_key = "shyamsivakumar/mac-ops#2196@aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        self.assertEqual(res0["pr_decisions"][pr_key]["gate"], "PASS")
        self.assertEqual(res0["pr_decisions"][pr_key]["land"], "merge")

        mut_proc = subprocess.run(
            ["/usr/bin/python3", str(self.SCRIPT), "--scenario", str(self.SCENARIO_DIR), "--mutate", "gate-pass-flip", "--json"],
            cwd=ROOT, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(mut_proc.returncode, 1, mut_proc.stdout)
        mut_payload = json.loads(mut_proc.stdout)
        self.assertFalse(mut_payload["ok"])
        self.assertFalse(mut_payload["results"][0]["ok"])
        self.assertEqual(mut_payload["results"][0]["diffs"][0]["field"], "gate")
        self.assertEqual(mut_payload["results"][0]["diffs"][0]["actual"], "FAIL")

        lines = (self.SCENARIO_DIR / "journal.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertTrue(replay.check_repeatability(lines))
        dump1 = json.dumps(replay.replay_events(lines), sort_keys=True)
        dump2 = json.dumps(replay.replay_events(lines), sort_keys=True)
        self.assertEqual(dump1, dump2)

        with self.assertRaises(ValueError):
            replay.replay_events(lines, mutate="nonexistent-mutation")
        bad_mut = subprocess.run(
            ["/usr/bin/python3", str(self.SCRIPT), "--mutate", "nonexistent-mutation"],
            cwd=ROOT, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(bad_mut.returncode, 1)

    def test_replay_gate_fails_closed_on_unlisted_diff_and_must_not_in_temp_scenario(self) -> None:
        journal_lines = (self.SCENARIO_DIR / "journal.jsonl").read_text(encoding="utf-8")
        pr_key = "shyamsivakumar/mac-ops#2196@aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        with tempfile.TemporaryDirectory(prefix="mac-ops-replay-diff-") as td:
            sc = Path(td) / "unlisted-diff"
            sc.mkdir()
            (sc / "journal.jsonl").write_text(journal_lines, encoding="utf-8")
            (sc / "expect.json").write_text(
                json.dumps({"expected_decisions": {pr_key: {"gate": "FAIL", "land": "merge"}}}),
                encoding="utf-8",
            )
            checked = replay.check_scenario(sc)
            self.assertFalse(checked["ok"])
            self.assertEqual(len(checked["diffs"]), 1)
            proc = subprocess.run(
                ["/usr/bin/python3", str(self.SCRIPT), "--scenario", str(sc)],
                cwd=ROOT, capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(proc.returncode, 1)

            (sc / "expect.json").write_text(
                json.dumps({
                    "expected_decisions": {pr_key: {"gate": "FAIL", "land": "merge"}},
                    "allowed_diffs": [f"{pr_key}.gate"],
                    "must_not": {pr_key: {"land": "merge"}},
                }),
                encoding="utf-8",
            )
            must_not_res = replay.check_scenario(sc)
            self.assertFalse(must_not_res["ok"])
            self.assertEqual(must_not_res["diffs"], [])
            self.assertEqual(len(must_not_res["must_not_hits"]), 1)


if __name__ == "__main__":
    unittest.main()
