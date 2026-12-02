"""The coordinator turn-cap launchd job keeps the same shape as the dispatch job."""

from __future__ import annotations

import calendar
import fcntl
import importlib.machinery
import importlib.util
import json
import os
import plistlib
import signal
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from contextlib import contextmanager, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import install_coordinator

CHECKOUT = ROOT

GIT_ANSWERS = {
    ("rev-parse", "--show-toplevel"): str(CHECKOUT),
    ("rev-parse", "--path-format=absolute", "--git-common-dir"): str(CHECKOUT / ".git"),
    ("symbolic-ref", "--short", "HEAD"): "main",
    ("status", "--porcelain", "--untracked-files=all"): "",
    ("fetch", "origin", "+refs/heads/main:refs/remotes/origin/main"): "",
    ("rev-parse", "HEAD"): "a" * 40,
    ("rev-parse", "refs/remotes/origin/main"): "a" * 40,
}


def fake_git(answers):
    """Answer the installer's git calls from a table instead of a real repo."""
    original = subprocess.check_output

    def check_output(argv, **kwargs):
        if argv[:3] != ["git", "-C", str(CHECKOUT)]:
            return original(argv, **kwargs)
        key = tuple(argv[3:])
        if key in answers:
            return answers[key]
        return original(argv, **kwargs)

    return check_output


@contextmanager
def temp_home():
    """Provide the runtime files required by installed-command smoke checks."""
    with tempfile.TemporaryDirectory(dir=Path.home(), prefix="mac-ops-test-") as td, \
            tempfile.TemporaryDirectory(prefix="mac-ops-runtime-") as runtime:
        runtime_root = Path(runtime)
        queue = runtime_root / "queue"
        queue.mkdir(parents=True)
        (queue / "config.json").write_text('{"cap": 6}')
        t3 = runtime_root / "synthetic-t3mcp"
        t3.write_text("#!/bin/sh\nprintf '%s\\n' '{\"total\": 0}'\n")
        t3.chmod(0o755)
        launchctl = runtime_root / "launchctl"
        launchctl.write_text("#!/bin/sh\nexit 1\n")
        launchctl.chmod(0o755)
        with mock.patch.dict(os.environ, {
            "COORDQ_DIR": str(queue), "COORDQ_T3MCP": str(t3),
            "PATH": str(runtime_root) + os.pathsep + os.environ.get("PATH", ""),
        }):
            with mock.patch.object(subprocess, "check_output", side_effect=fake_git(GIT_ANSWERS)):
                yield td


class TestTurncapPlist(unittest.TestCase):
    def setUp(self):
        self.home = Path("/Users/example")
        rendered = install_coordinator.render_plists(CHECKOUT, self.home)
        self.rendered = {target.name: data for data, target in rendered}

    def test_job_is_rendered_with_the_home_token_resolved(self):
        self.assertIn("dev.coordinator.turncap.plist", self.rendered)
        data = self.rendered["dev.coordinator.turncap.plist"]
        self.assertNotIn(b"@HOME@", data)
        parsed = plistlib.loads(data)
        self.assertEqual(parsed["Label"], "dev.coordinator.turncap")

    def test_job_runs_the_turn_cap_monitor_and_stays_alive(self):
        parsed = plistlib.loads(self.rendered["dev.coordinator.turncap.plist"])
        self.assertEqual(
            parsed["ProgramArguments"],
            ["/usr/bin/python3", "/Users/example/.local/bin/turn_cap.py"],
        )
        self.assertIs(parsed["RunAtLoad"], True)
        self.assertIs(parsed["KeepAlive"], True)

    def test_job_env_resolves_home_and_unbuffers_stdout(self):
        parsed = plistlib.loads(self.rendered["dev.coordinator.turncap.plist"])
        env = parsed["EnvironmentVariables"]
        self.assertEqual(env["HOME"], "/Users/example")
        self.assertEqual(env["PYTHONUNBUFFERED"], "1")
        self.assertIn("/Users/example/.local/bin", env["PATH"])

    def test_job_logs_to_the_coordinator_log_directory(self):
        parsed = plistlib.loads(self.rendered["dev.coordinator.turncap.plist"])
        self.assertEqual(
            parsed["StandardOutPath"], "/Users/example/Library/Logs/coordinator/turncap.log"
        )
        self.assertEqual(parsed["StandardErrorPath"], parsed["StandardOutPath"])

    def test_log_dirs_cover_the_turn_cap_job(self):
        rendered = install_coordinator.render_plists(CHECKOUT, self.home)
        dirs = install_coordinator.log_dirs(rendered)
        self.assertIn(Path("/Users/example/Library/Logs/coordinator"), dirs)

    def test_home_token_is_escaped_for_xml(self):
        home = Path("/Users/a&b")
        rendered = install_coordinator.render_plists(CHECKOUT, home)
        data = dict((target.name, data) for data, target in rendered)[
            "dev.coordinator.turncap.plist"
        ]
        parsed = plistlib.loads(data)
        self.assertEqual(
            parsed["ProgramArguments"][1], "/Users/a&b/.local/bin/turn_cap.py"
        )

    def test_unreadable_plist_is_reported_not_crashed(self):
        with self.assertRaises(RuntimeError):
            install_coordinator.log_dirs([(b"<plist><dict>", Path("broken.plist"))])

    def test_monitor_pids_parses_only_process_ids(self):
        output = "58640 /usr/bin/python3 /Users/x/Code/coordinator/loop/turn_cap.py\n"
        self.assertEqual(install_coordinator.monitor_pids(output), [58640])

    def test_ensure_log_dirs_creates_missing_directories_once(self):
        with temp_home() as td:
            home = Path(td)
            missing = home / "Library/Logs/coordinator"
            created, refused = install_coordinator.ensure_log_dirs({missing}, home)
            self.assertEqual(created, [missing])
            self.assertEqual(refused, [])
            self.assertTrue(missing.is_dir())
            created, refused = install_coordinator.ensure_log_dirs({missing}, home)
            self.assertEqual(created, [])
            self.assertEqual(refused, [])

    def test_ensure_log_dirs_leaves_other_checkouts_alone(self):
        with temp_home() as td:
            home = Path(td)
            other = home / "Code/coordinator/queue"
            created, refused = install_coordinator.ensure_log_dirs({other}, home)
            self.assertEqual((created, refused), ([], []))
            self.assertFalse(other.exists())

    def test_symlinked_level_is_refused_and_nothing_is_written_through_it(self):
        with temp_home() as td:
            home = Path(td)
            target = home / "outside"
            target.mkdir()
            (home / "Library").symlink_to(target)
            missing = home / "Library/Logs/coordinator"
            with redirect_stdout(StringIO()):
                created, refused = install_coordinator.ensure_log_dirs({missing}, home)
            self.assertEqual(created, [])
            self.assertEqual(refused, [missing])
            self.assertFalse((target / "Logs").exists())

    def test_launchd_pid_is_read_from_either_launchctl_form(self):
        self.assertEqual(
            install_coordinator.parse_launchd_pid('\t"PID" = 58640;\n'), 58640
        )
        self.assertEqual(install_coordinator.parse_launchd_pid("\tpid = 58640\n"), 58640)
        self.assertIsNone(install_coordinator.parse_launchd_pid("\tno pid here\n"))

    def test_manual_monitors_excludes_the_launchd_owned_process(self):
        self.assertEqual(install_coordinator.manual_pids([58640], 58640), [])
        self.assertEqual(install_coordinator.manual_pids([58640, 999], 58640), [999])
        self.assertEqual(install_coordinator.manual_pids([58640], None), [58640])

    def test_monitor_pattern_needs_a_python_interpreter_and_the_script_path(self):
        pattern = install_coordinator.MONITOR_PATTERN
        self.assertRegex(
            "/usr/bin/python3 /Users/x/.local/bin/turn_cap.py", pattern
        )
        self.assertRegex(
            "/usr/bin/python3 /Users/x/.local/bin/turn_cap.py --dry-run",
            pattern,
        )
        self.assertNotRegex("/bin/grep turn_cap.py", pattern)
        self.assertNotRegex("/bin/cat /Users/x/loop/turn_cap.py", pattern)
        self.assertNotRegex(
            "/usr/bin/python3 /tmp/mo_gate.py MO-192 runs loop/turn_cap.py with KeepAlive",
            pattern,
        )


class TestPiCoordinatorFiles(unittest.TestCase):
    def setUp(self):
        self.home = Path("/Users/example")
        self.plan = {
            target: (source, mode)
            for source, target, mode in install_coordinator.plan(CHECKOUT, self.home)
        }

    def test_guard_profile_and_settings_map_to_the_live_coordinator_paths(self):
        for relative in (
            "extensions/coordinator.ts",
            "coordinator.sb",
            "settings.json",
            "phone-relay/CLAUDE.md",
        ):
            source, mode = self.plan[self.home / ".pi/agent-coordinator" / relative]
            self.assertEqual(source, CHECKOUT / "coordinator/pi" / relative)
            self.assertEqual(mode, 0o644)

    def test_launchers_map_to_the_local_bin_directory(self):
        for name in ("coord-pi", "coord-ask", "coord-phone", "coord-tick", "kpane", "kshow"):
            source, mode = self.plan[self.home / ".local/bin" / name]
            self.assertEqual(source, CHECKOUT / "coordinator/pi/bin" / name)
            self.assertEqual(mode, 0o755)

    def test_install_writes_the_pi_files_with_their_modes(self):
        with temp_home() as td:
            home = Path(td)
            with redirect_stdout(StringIO()):
                install_coordinator.install(CHECKOUT, False, home)
            guard = home / ".pi/agent-coordinator/extensions/coordinator.ts"
            self.assertEqual(
                guard.read_bytes(),
                (CHECKOUT / "coordinator/pi/extensions/coordinator.ts").read_bytes(),
            )
            self.assertEqual(guard.stat().st_mode & 0o777, 0o644)
            launcher = home / ".local/bin/coord-pi"
            self.assertEqual(
                launcher.read_bytes(), (CHECKOUT / "coordinator/pi/bin/coord-pi").read_bytes()
            )
            self.assertEqual(launcher.stat().st_mode & 0o777, 0o755)

    def test_install_is_idempotent_for_the_pi_files(self):
        with temp_home() as td:
            home = Path(td)
            with redirect_stdout(StringIO()):
                install_coordinator.install(CHECKOUT, False, home)
                install_coordinator.install(CHECKOUT, False, home)
            self.assertEqual(
                install_coordinator.changes(CHECKOUT, home),
                [],
            )

    def test_researcher_role_maps_markdown_and_not_yaml(self):
        md_target = self.home / ".pi/agent-coordinator/subagent-manager/agents/researcher.md"
        yml_target = self.home / ".pi/agent-coordinator/subagent-manager/agents/researcher.yml"
        source, mode = self.plan[md_target]
        self.assertEqual(source, CHECKOUT / "coordinator/pi/subagent-manager/agents/researcher.md")
        self.assertEqual(mode, 0o644)
        self.assertNotIn(yml_target, self.plan)

    def test_install_writes_researcher_md_and_retires_stale_yaml(self):
        with temp_home() as td:
            home = Path(td)
            stale = home / ".pi/agent-coordinator/subagent-manager/agents/researcher.yml"
            stale.parent.mkdir(parents=True, exist_ok=True)
            stale.write_text("models:\n  - morph/morph-dsv41flash\n")
            with redirect_stdout(StringIO()):
                install_coordinator.install(CHECKOUT, False, home)
            self.assertFalse(stale.exists())
            installed = home / ".pi/agent-coordinator/subagent-manager/agents/researcher.md"
            text = installed.read_text()
            self.assertIn("morph/morph-dsv41flash", text)
            self.assertIn("/Users/shyamsivakumar/Code/llmwiki/runtime/codex/skills/research/SKILL.md", text)
            with redirect_stdout(StringIO()):
                install_coordinator.install(CHECKOUT, False, home)
            self.assertFalse(stale.exists())

    def test_dry_run_reports_stale_researcher_yaml_without_deleting_it(self):
        with temp_home() as td:
            home = Path(td)
            stale = home / ".pi/agent-coordinator/subagent-manager/agents/researcher.yml"
            stale.parent.mkdir(parents=True, exist_ok=True)
            stale.write_text("models:\n  - morph/morph-dsv41flash\n")
            out = StringIO()
            with redirect_stdout(out):
                install_coordinator.install(CHECKOUT, True, home)
            payload = json.loads(out.getvalue())
            self.assertIn(str(stale), payload["would_retire"])
            self.assertTrue(stale.is_file())


class TestTickJob(unittest.TestCase):
    """The tick job is back (MO-250, mac-ops #267): the plist is in the
    repository, it runs on DeepSeek, and the installer leaves it alone."""

    def setUp(self):
        self.home = Path("/Users/example")
        rendered = install_coordinator.render_plists(CHECKOUT, self.home)
        self.rendered = {target.name: data for data, target in rendered}

    def test_the_tick_plist_is_rendered(self):
        self.assertIn("dev.coordinator.tick.plist", self.rendered)

    def test_the_repository_holds_the_tick_plist(self):
        self.assertTrue(
            (CHECKOUT / "coordinator/launchd/dev.coordinator.tick.plist").exists()
        )

    def test_the_tick_job_is_not_in_the_installers_retired_set(self):
        self.assertNotIn("dev.coordinator.tick", install_coordinator.RETIRED_JOBS)

    def test_the_installer_leaves_an_installed_tick_plist_alone(self):
        with temp_home() as td:
            home = Path(td)
            agents = home / "Library" / "LaunchAgents"
            agents.mkdir(parents=True)
            tick = agents / "dev.coordinator.tick.plist"
            tick.write_text("<plist></plist>")
            notes = install_coordinator.retire_jobs(home)
            self.assertTrue(tick.exists())
            self.assertEqual(notes, [])

    def test_a_home_without_a_tick_plist_is_left_alone(self):
        with temp_home() as td:
            home = Path(td)
            self.assertEqual(install_coordinator.retire_jobs(home), [])

    def test_the_tick_job_runs_the_tick_launcher_every_30_minutes(self):
        parsed = plistlib.loads(self.rendered["dev.coordinator.tick.plist"])
        self.assertEqual(parsed["Label"], "dev.coordinator.tick")
        self.assertEqual(parsed["StartInterval"], 1800)
        self.assertEqual(
            parsed["ProgramArguments"],
            ["/Users/example/.local/bin/coord-tick"],
        )

    def test_the_tick_job_runs_on_morph(self):
        parsed = plistlib.loads(self.rendered["dev.coordinator.tick.plist"])
        self.assertEqual(
            parsed["EnvironmentVariables"]["COORD_TICK_MODEL"],
            "morph/morph-dsv41flash",
        )

    def test_the_lanes_job_is_the_only_job_that_runs_the_shift(self):
        parsed = plistlib.loads(self.rendered["dev.coordinator.lanes.plist"])
        self.assertEqual(parsed["StartInterval"], 180)
        self.assertEqual(
            parsed["ProgramArguments"],
            ["/Users/example/.local/bin/overnight", "shift"],
        )
        self.assertNotIn("dev.coordinator.overnight.plist", self.rendered)
        self.assertIn("dev.coordinator.overnight", install_coordinator.RETIRED_JOBS)

    def test_the_installer_removes_an_installed_overnight_plist(self):
        with temp_home() as td:
            home = Path(td)
            agents = home / "Library" / "LaunchAgents"
            agents.mkdir(parents=True)
            old = agents / "dev.coordinator.overnight.plist"
            old.write_text("<plist></plist>")
            install_coordinator.retire_jobs(home)
            self.assertFalse(old.exists())


class TestTickLauncher(unittest.TestCase):
    """The tick launcher runs one headless pi and never two at once."""

    def launcher(self):
        path = CHECKOUT / "coordinator/pi/bin/coord-tick"
        loader = importlib.machinery.SourceFileLoader("coord_tick", str(path))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        return module

    def test_launcher_maps_to_the_local_bin_directory(self):
        home = Path("/Users/example")
        plan = {
            target: (source, mode)
            for source, target, mode in install_coordinator.plan(CHECKOUT, home)
        }
        source, mode = plan[home / ".local/bin/coord-tick"]
        self.assertEqual(source, CHECKOUT / "coordinator/pi/bin/coord-tick")
        self.assertEqual(mode, 0o755)

    def test_coord_pi_keeps_wake_on_by_default(self):
        """Refs #346: the launcher defaults wake on and keeps an explicit 0."""
        launcher = (CHECKOUT / "coordinator/pi/bin/coord-pi").read_text()
        self.assertIn('export COORD_WAKE="${COORD_WAKE:-1}"', launcher)
        self.assertNotIn("export COORD_WAKE=0", launcher)

    def test_only_alert_lines_are_alerts(self):
        module = self.launcher()
        self.assertEqual(
            module.alert_lines("NOOP"),
            [],
        )
        self.assertEqual(
            module.alert_lines("done\nALERT: one thing\nnoise\nALERT: two things"),
            ["ALERT: one thing", "ALERT: two things"],
        )

    def test_an_alert_with_a_list_marker_or_emphasis_is_an_alert(self):
        module = self.launcher()
        self.assertEqual(
            module.alert_lines("- ALERT: one thing"),
            ["- ALERT: one thing"],
        )
        self.assertEqual(
            module.alert_lines("**ALERT:** one thing"),
            ["**ALERT:** one thing"],
        )

    def test_prompt_override_replaces_the_default_prompt(self):
        module = self.launcher()
        previous = os.environ.get("COORD_TICK_PROMPT_OVERRIDE")
        os.environ["COORD_TICK_PROMPT_OVERRIDE"] = "Reply exactly NOOP."
        try:
            self.assertEqual(module.prompt(), "Reply exactly NOOP.")
        finally:
            if previous is None:
                del os.environ["COORD_TICK_PROMPT_OVERRIDE"]
            else:
                os.environ["COORD_TICK_PROMPT_OVERRIDE"] = previous
        self.assertIn("loop/tick.md", module.DEFAULT_PROMPT)

    def test_a_second_run_exits_at_the_lock(self):
        with tempfile.TemporaryDirectory(prefix="coord-tick-test-") as tmp:
            lock_path = Path(tmp) / "coord-tick.lock"
            log_path = Path(tmp) / "tick.log"
            held = open(lock_path, "a+")
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                env = dict(os.environ)
                env["COORD_TICK_LOCK"] = str(lock_path)
                env["COORD_TICK_LOG"] = str(log_path)
                result = subprocess.run(
                    [sys.executable, str(CHECKOUT / "coordinator/pi/bin/coord-tick")],
                    capture_output=True,
                    text=True,
                    timeout=120,
                    env=env,
                )
            finally:
                fcntl.flock(held, fcntl.LOCK_UN)
                held.close()
            self.assertEqual(result.returncode, 0)
            self.assertIn("skipped: another tick holds the lock", log_path.read_text())

    def precheck(self, mark=None, month_files=None, now=None, unreadable=False, trailing=True, gone=False):
        module = self.launcher()
        with tempfile.TemporaryDirectory(prefix="coord-tick-test-") as tmp:
            tmp = Path(tmp)
            if mark is not None:
                (tmp / "mark").write_text(mark)
            for name, lines in (month_files or {}).items():
                (tmp / name).write_text("\n".join(lines) + ("\n" if trailing else ""))
            if unreadable:
                (tmp / "events-2023-11.jsonl").mkdir()
            overrides = {
                "COORD_TICK_PRECHECK": "on",
                "COORD_TICK_MARK": str(tmp / "mark"),
                "COORD_JOURNAL_DIR": str(tmp / "gone" if gone else tmp),
            }
            with mock.patch.dict(os.environ, overrides):
                return module.skip_reason(now)

    def row(self, ts, event="alarm_raised", **data):
        return json.dumps({"ts": ts, "event": event, "data": data})

    def test_a_quiet_journal_skips_and_a_wake_event_runs(self):
        started = 1_700_000_000.0
        mark = json.dumps({"started": started, "ran": started})
        lines = [self.row(started - 5, "gate_verdict")]
        month = {"events-2023-11.jsonl": lines}
        self.assertIn("no wake-class", self.precheck(mark, month, started + 60))
        lines.append(self.row(started + 5))
        self.assertIsNone(self.precheck(mark, month, started + 60))
        lines[-1] = self.row(started + 5, via_tick=True)
        self.assertIsNotNone(self.precheck(mark, month, started + 60))

    def test_a_month_boundary_reads_both_month_files(self):
        started = calendar.timegm((2023, 11, 30, 23, 50, 0))
        now = started + 1200
        mark = json.dumps({"started": started, "ran": started})
        old = self.row(started - 5, "gate_verdict")
        both = {"events-2023-11.jsonl": [old], "events-2023-12.jsonl": [self.row(now - 60)]}
        self.assertIsNone(self.precheck(mark, both, now))
        late = {"events-2023-11.jsonl": [old, self.row(started + 30)]}
        self.assertIsNone(self.precheck(mark, late, now))
        quiet = {"events-2023-11.jsonl": [old]}
        self.assertIsNotNone(self.precheck(mark, quiet, now))

    def test_doubt_runs_the_tick(self):
        started = 1_700_000_000.0
        mark = json.dumps({"started": started, "ran": started})
        old = self.row(started - 5, "gate_verdict")
        month = {"events-2023-11.jsonl": [old]}
        bad = {"events-2023-11.jsonl": [old, "{not json"]}
        self.assertIsNone(self.precheck(mark, bad, started + 60))
        self.assertIsNone(self.precheck(mark, month, started - 60))
        self.assertIsNone(self.precheck(mark, month, started + 7200))
        self.assertIsNone(self.precheck("junk", month, started + 60))
        self.assertIsNone(self.precheck(None, month, started + 60))
        self.assertIsNone(self.precheck(mark, None, started + 60, unreadable=True))
        self.assertIsNone(self.precheck(mark, month, started + 60, gone=True))
        unterminated = {"events-2023-11.jsonl": [old, self.row(started + 5)]}
        self.assertIsNone(self.precheck(mark, unterminated, started + 60, trailing=False))

    def test_the_mark_is_written_only_when_the_precheck_is_on_and_a_failed_write_keeps_the_exit(self):
        module = self.launcher()
        with tempfile.TemporaryDirectory(prefix="coord-tick-test-") as tmp:
            tmp = Path(tmp)
            overrides = {
                "COORD_TICK_MARK": str(tmp / "no-dir" / "mark"),
                "COORD_TICK_LOCK": str(tmp / "lock"),
                "COORD_JOURNAL_DIR": str(tmp),
            }
            with mock.patch.dict(os.environ, overrides), mock.patch.multiple(
                module,
                tick_alarm=lambda: "",
                tick_selftest=lambda: "PASS",
                model_available=lambda env: True,
                run_tick=lambda env, fd: 0,
                LOG_PATH=tmp / "tick.log",
            ):
                self.assertEqual(module.main(), 0)
                self.assertFalse((tmp / "no-dir").exists())
                with mock.patch.dict(os.environ, {"COORD_TICK_PRECHECK": "on"}):
                    with mock.patch.object(module, "write_mark", side_effect=OSError("full")):
                        self.assertEqual(module.main(), 0)
                self.assertIn("cannot write the tick mark", (tmp / "tick.log").read_text())

    def test_the_lock_path_is_the_same_for_every_caller(self):
        module = self.launcher()
        previous = os.environ.pop("COORD_TICK_LOCK", None)
        try:
            first = module.lock_path()
            os.environ["TMPDIR"] = "/tmp/other"
            self.assertEqual(module.lock_path(), first)
        finally:
            if previous is None:
                os.environ.pop("COORD_TICK_LOCK", None)
            else:
                os.environ["COORD_TICK_LOCK"] = previous

    def test_the_process_group_is_killed_by_the_child_pid(self):
        module = self.launcher()
        process = subprocess.Popen(
            ["/bin/sleep", "300"], start_new_session=True
        )
        try:
            module.kill_group(process, signal.SIGTERM)
            self.assertIsNotNone(process.wait(timeout=10))
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)

    def test_a_stopped_launcher_kills_the_run_it_started(self):
        module = self.launcher()
        process = subprocess.Popen(
            ["/bin/sleep", "300"], start_new_session=True
        )
        module.RUNNING.append(process)
        try:
            with self.assertRaises(SystemExit):
                module.stop_on_signal(signal.SIGTERM, None)
            self.assertIsNotNone(process.wait(timeout=10))
        finally:
            module.RUNNING.clear()
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)


class TestLaunchdReload(unittest.TestCase):
    """An install reloads the launchd jobs whose plist it changed.

    launchd reads a plist only when the job is bootstrapped, so a correct
    install that leaves the old job running is not a correct install."""

    def launcher(self, calls):
        """A fake launchctl that records every call and starts nothing."""

        def fake_status(argv, *, capture_error=None):
            calls.append(list(argv))
            if argv[1] == "print":
                # launchd has let the job go.
                return 1
            return 0

        def fake_quiet(argv):
            calls.append(list(argv))
            return None

        return fake_status, fake_quiet

    def test_a_temporary_home_never_starts_launchctl(self):
        with temp_home() as td:
            home = Path(td)
            agents = home / "Library" / "LaunchAgents"
            agents.mkdir(parents=True)
            (agents / "dev.coordinator.turncap.plist").write_bytes(
                plistlib.dumps(
                    {"Label": "dev.coordinator.turncap", "ProgramArguments": ["/bin/true"]}
                )
            )
            calls: list[list[str]] = []
            fake_status, fake_quiet = self.launcher(calls)
            out = StringIO()
            with mock.patch.object(install_coordinator, "run_status", fake_status), \
                    mock.patch.object(install_coordinator, "run_quiet", fake_quiet):
                with redirect_stdout(out):
                    install_coordinator.install(CHECKOUT, False, home)
            self.assertEqual([c for c in calls if c[0] == "launchctl"], [])
            self.assertIn("Skipped the reload of dev.coordinator.turncap", out.getvalue())
            self.assertIn("not the real home", out.getvalue())

    def test_a_changed_job_is_reloaded_with_bootout_then_bootstrap(self):
        with temp_home() as td:
            home = Path(td)
            calls: list[list[str]] = []
            fake_status, fake_quiet = self.launcher(calls)
            # The first install writes every file and touches no job: the
            # home is not the real one.
            with mock.patch.object(install_coordinator, "run_status", fake_status), \
                    mock.patch.object(install_coordinator, "run_quiet", fake_quiet):
                with redirect_stdout(StringIO()):
                    install_coordinator.install(CHECKOUT, False, home)
            self.assertEqual([c for c in calls if c[0] == "launchctl"], [])
            # One installed plist drifts from the checkout. Only that job
            # is a job to reload.
            plist = home / "Library/LaunchAgents/dev.coordinator.turncap.plist"
            parsed = plistlib.loads(plist.read_bytes())
            parsed["EnvironmentVariables"] = dict(
                parsed.get("EnvironmentVariables", {}), MAC_OPS_PROOF="1"
            )
            plist.write_bytes(plistlib.dumps(parsed))
            calls.clear()
            out = StringIO()
            with mock.patch.object(Path, "home", return_value=home), \
                    mock.patch.object(install_coordinator, "run_status", fake_status), \
                    mock.patch.object(install_coordinator, "run_quiet", fake_quiet):
                with redirect_stdout(out):
                    install_coordinator.install(CHECKOUT, False, home)
            uid = os.getuid()
            self.assertEqual(
                [c for c in calls if c[0] == "launchctl"],
                [
                    ["launchctl", "bootout", f"gui/{uid}/dev.coordinator.turncap"],
                    ["launchctl", "print", f"gui/{uid}/dev.coordinator.turncap"],
                    ["launchctl", "bootstrap", f"gui/{uid}", str(plist)],
                ],
            )
            self.assertIn("Reloaded the launchd job dev.coordinator.turncap", out.getvalue())

    def test_an_unchanged_plist_leaves_every_job_running(self):
        with temp_home() as td:
            home = Path(td)
            calls: list[list[str]] = []
            fake_status, fake_quiet = self.launcher(calls)
            with mock.patch.object(install_coordinator, "run_status", fake_status), \
                    mock.patch.object(install_coordinator, "run_quiet", fake_quiet):
                with redirect_stdout(StringIO()):
                    install_coordinator.install(CHECKOUT, False, home)
            calls.clear()
            with mock.patch.object(Path, "home", return_value=home), \
                    mock.patch.object(install_coordinator, "run_status", fake_status), \
                    mock.patch.object(install_coordinator, "run_quiet", fake_quiet):
                with redirect_stdout(StringIO()):
                    install_coordinator.install(CHECKOUT, False, home)
            self.assertEqual([c for c in calls if c[0] == "launchctl"], [])

    def test_a_refused_reload_is_reported_with_the_text_launchctl_wrote(self):
        with temp_home() as td:
            home = Path(td)
            calls: list[list[str]] = []

            def fake_status(argv, *, capture_error=None):
                calls.append(list(argv))
                if argv[1] == "bootout":
                    if capture_error is not None:
                        capture_error.append("Boot-out failed: 5: Input/output error")
                    return 5
                if argv[1] == "list":
                    return 0
                return 0

            with mock.patch.object(install_coordinator, "run_status", fake_status):
                note = install_coordinator.reload_job(
                    "dev.coordinator.turncap", home / "x.plist", os.getuid()
                )
            self.assertIn("Refused to reload", note)
            self.assertIn("Input/output error", note)
            self.assertEqual([c[1] for c in calls], ["bootout", "list"])

    def test_a_refused_bootstrap_is_reported_and_the_job_is_said_to_be_down(self):
        with temp_home() as td:
            home = Path(td)
            calls: list[list[str]] = []

            def fake_status(argv, *, capture_error=None):
                calls.append(list(argv))
                if argv[1] == "bootstrap":
                    if capture_error is not None:
                        capture_error.append(
                            "Bootstrap failed: 5: Input/output error"
                        )
                    return 5
                if argv[1] == "print":
                    return 1
                if argv[1] == "list":
                    return 1
                return 0

            with mock.patch.object(install_coordinator, "run_status", fake_status):
                note = install_coordinator.reload_job(
                    "dev.coordinator.turncap", home / "x.plist", os.getuid()
                )
            self.assertIn("Refused to reload", note)
            self.assertIn("Input/output error", note)
            self.assertIn("not loaded now", note)

    def test_a_job_launchd_loaded_itself_counts_as_reloaded(self):
        with temp_home() as td:
            home = Path(td)

            def fake_status(argv, *, capture_error=None):
                if argv[1] == "bootstrap":
                    if capture_error is not None:
                        capture_error.append(
                            "Bootstrap failed: 37: Operation already in progress"
                        )
                    return 37
                if argv[1] == "print":
                    return 1
                if argv[1] == "list":
                    return 0
                return 0

            with mock.patch.object(install_coordinator, "run_status", fake_status):
                note = install_coordinator.reload_job(
                    "dev.coordinator.turncap", home / "x.plist", os.getuid()
                )
            self.assertIn("Reloaded the launchd job dev.coordinator.turncap", note)
            self.assertIn("launchd had loaded the new plist itself", note)


class TestInstallPath(unittest.TestCase):
    def test_install_creates_the_log_directory_and_writes_the_job(self):
        with temp_home() as td:
            home = Path(td)
            with redirect_stdout(StringIO()):
                install_coordinator.install(CHECKOUT, False, home)
            self.assertTrue((home / "Library/Logs/coordinator").is_dir())
            written = (home / "Library/LaunchAgents/dev.coordinator.turncap.plist").read_bytes()
            expected = dict(
                (target.name, data)
                for data, target in install_coordinator.render_plists(CHECKOUT, home)
            )
            self.assertEqual(written, expected["dev.coordinator.turncap.plist"])
            self.assertFalse((home / "Code/coordinator/queue").exists())

    def test_install_is_idempotent_for_the_log_directory(self):
        with temp_home() as td:
            home = Path(td)
            with redirect_stdout(StringIO()):
                install_coordinator.install(CHECKOUT, False, home)
                install_coordinator.install(CHECKOUT, False, home)
            self.assertTrue((home / "Library/Logs/coordinator").is_dir())


class TestLocalBoardConfig(unittest.TestCase):
    """The installed board config belongs to the machine.

    The policy the coordinator runs with is decided on the Mac, so the
    installed copy is the live file, a local policy edit is not installed
    drift and an install never writes over it (mac-ops #473)."""

    def test_the_board_config_is_seeded_when_the_machine_has_none(self):
        with temp_home() as td:
            home = Path(td)
            with redirect_stdout(StringIO()):
                install_coordinator.install(CHECKOUT, False, home)
            installed = home / ".coordinator/tickets.json"
            self.assertEqual(
                installed.read_bytes(),
                (CHECKOUT / "coordinator/config/tickets.json").read_bytes(),
            )

    def test_an_installed_board_config_is_never_written_over(self):
        with temp_home() as td:
            home = Path(td)
            installed = home / ".coordinator/tickets.json"
            installed.parent.mkdir(parents=True, exist_ok=True)
            edited = '{"repos": {"digitized/Concerning": {"key": "NING"}}}\n'
            installed.write_text(edited)
            with redirect_stdout(StringIO()):
                install_coordinator.install(CHECKOUT, False, home)
            self.assertEqual(installed.read_text(), edited)

    def test_a_local_policy_edit_is_not_installed_drift(self):
        with temp_home() as td:
            home = Path(td)
            installed = home / ".coordinator/tickets.json"
            installed.parent.mkdir(parents=True, exist_ok=True)
            installed.write_text('{"repos": {}}\n')
            differs = [str(t) for t, _, _ in install_coordinator.changes(CHECKOUT, home)]
            self.assertNotIn(str(installed), differs)

    def test_a_machine_without_the_board_config_is_still_a_difference(self):
        with temp_home() as td:
            home = Path(td)
            differs = [str(t) for t, _, _ in install_coordinator.changes(CHECKOUT, home)]
            self.assertIn(str(home / ".coordinator/tickets.json"), differs)

    def test_the_repository_board_config_carries_no_merge_policy(self):
        config = json.loads((CHECKOUT / "coordinator/config/tickets.json").read_text())
        for repo, settings in config["repos"].items():
            self.assertNotIn("merge", settings, repo)


class TestBuilderPromptRules(unittest.TestCase):
    """The builder prompt is the installed agent rules file (mac-ops #506).

    The coordinator prepends the installed rules to every ticket brief, so a
    rule the builders need has to be in the file the installer writes."""

    def test_the_installed_builder_prompt_carries_both_new_rules(self):
        with temp_home() as td:
            home = Path(td)
            with redirect_stdout(StringIO()):
                install_coordinator.install(CHECKOUT, False, home)
            prompt = (home / ".coordinator/AGENT-RULES.md").read_text()
        self.assertIn("shared helper until the third repeat", prompt)
        self.assertIn("tidy commit never changes behavior", prompt)

    def test_the_repository_rules_are_the_source_of_the_installed_prompt(self):
        source = (CHECKOUT / "coordinator/config/AGENT-RULES.md").read_text()
        plan = {
            target: source_path
            for source_path, target, _mode in install_coordinator.plan(CHECKOUT, Path("/Users/example"))
        }
        self.assertEqual(
            plan[Path("/Users/example/.coordinator/AGENT-RULES.md")],
            CHECKOUT / "coordinator/config/AGENT-RULES.md",
        )
        self.assertIn("shared helper until the third repeat", source)
        self.assertIn("tidy commit never changes behavior", source)


class TestReviewerPromptSmellCards(unittest.TestCase):
    """The reviewer prompt is the installed reviewer brief (mac-ops #503).

    The five smell cards from refactor-eval-factory have to be in the
    file the installer writes, and the MIT notice has to travel with
    them."""

    CARDS = (
        "bloated test setup",
        "dead code and leftovers",
        "hardwired dependencies",
        "implementation-coupled tests",
        "toothless tests",
    )

    def test_the_installed_reviewer_prompt_lists_the_five_cards(self):
        with temp_home() as td:
            home = Path(td)
            with redirect_stdout(StringIO()):
                install_coordinator.install(CHECKOUT, False, home)
            prompt = (home / ".coordinator/agents/code-reviewer.md").read_text()
        for card in self.CARDS:
            self.assertIn(card, prompt.lower())

    def test_the_installed_reviewer_prompt_carries_the_attribution(self):
        with temp_home() as td:
            home = Path(td)
            with redirect_stdout(StringIO()):
                install_coordinator.install(CHECKOUT, False, home)
            prompt = (home / ".coordinator/agents/code-reviewer.md").read_text()
        self.assertIn("refactor-eval-factory", prompt)
        self.assertIn("MIT License", prompt)
        self.assertIn("Copyright (c) 2026 Render Services, Inc.", prompt)

    def test_the_repository_prompt_is_the_source_of_the_installed_one(self):
        source = (CHECKOUT / "coordinator/config/agents/code-reviewer.md").read_text()
        plan = {
            target: source_path
            for source_path, target, _mode in install_coordinator.plan(CHECKOUT, Path("/Users/example"))
        }
        self.assertEqual(
            plan[Path("/Users/example/.coordinator/agents/code-reviewer.md")],
            CHECKOUT / "coordinator/config/agents/code-reviewer.md",
        )
        for card in self.CARDS:
            self.assertIn(card, source.lower())


class TestMainSourcePin(unittest.TestCase):
    """The installer only accepts clean canonical main that matches origin/main."""

    def pin(self, overrides=None):
        answers = dict(GIT_ANSWERS)
        answers.update(overrides or {})
        with mock.patch.object(subprocess, "check_output", side_effect=fake_git(answers)):
            return install_coordinator.require_main_source(CHECKOUT)

    def test_clean_main_is_pinned_to_its_fetched_sha(self):
        self.assertEqual(self.pin(), "a" * 40)

    def test_a_linked_worktree_is_refused(self):
        with self.assertRaises(RuntimeError) as caught:
            self.pin({("rev-parse", "--path-format=absolute", "--git-common-dir"): "/tmp/elsewhere/.git"})
        self.assertIn("canonical checkout", str(caught.exception))

    def test_a_branch_other_than_main_is_refused(self):
        with self.assertRaises(RuntimeError) as caught:
            self.pin({("symbolic-ref", "--short", "HEAD"): "feature/pin"})
        self.assertIn("branch main", str(caught.exception))

    def test_a_dirty_checkout_is_refused(self):
        with self.assertRaises(RuntimeError) as caught:
            self.pin({("status", "--porcelain", "--untracked-files=all"): " M install_coordinator.py"})
        self.assertIn("clean checkout", str(caught.exception))

    def test_a_stale_main_is_refused(self):
        with self.assertRaises(RuntimeError) as caught:
            self.pin({("rev-parse", "refs/remotes/origin/main"): "b" * 40})
        self.assertIn("HEAD matching fetched origin/main", str(caught.exception))

    def test_the_receipt_records_the_pinned_source_sha(self):
        with temp_home() as td:
            home = Path(td)
            with redirect_stdout(StringIO()):
                install_coordinator.install(CHECKOUT, False, home)
            receipt = json.loads(
                (home / ".local/state/mac-ops" / install_coordinator.RECEIPT_NAME).read_text()
            )
            self.assertEqual(receipt["source_sha"], "a" * 40)


class FastForwardBehindMain(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.upstream = self.root / "upstream"
        self.checkout = self.root / "checkout"
        self.home = self.root / "home"
        self.home.mkdir()
        self.git(self.root, "init", "-q", "-b", "main", str(self.upstream))
        config = self.upstream / "coordinator/config"
        config.mkdir(parents=True)
        (config / "factory.json").write_text('{"arms": {}}')
        (self.upstream / "payload").write_text("before")
        self.git(self.upstream, "add", ".")
        self.git(self.upstream, "commit", "-qm", "initial")
        self.git(self.root, "clone", "-q", str(self.upstream), str(self.checkout))
        self.before = self.git(self.checkout, "rev-parse", "HEAD")
        (self.upstream / "payload").write_text("after")
        self.git(self.upstream, "commit", "-qam", "update")
        self.target = self.git(self.upstream, "rev-parse", "HEAD")
        self.installed = self.home / ".coordinator/payload"
        self.receipt = self.home / ".local/state/mac-ops" / install_coordinator.RECEIPT_NAME

    @staticmethod
    def git(repo, *args):
        return subprocess.check_output(
            ["git", "-C", str(repo), "-c", "user.name=Installer Test",
             "-c", "user.email=installer@example.invalid", "-c", "commit.gpgsign=false", *args],
            text=True, stderr=subprocess.PIPE, timeout=15,
        ).strip()

    def invoke(self, *, dry_run=False, checkout=None):
        checkout = checkout or self.checkout
        stdout, stderr = StringIO(), StringIO()
        with (
            redirect_stdout(stdout),
            mock.patch.object(sys, "stderr", stderr),
            mock.patch.object(install_coordinator, "plan",
                              return_value=[(checkout / "payload", self.installed, 0o644)]),
            mock.patch.object(install_coordinator, "render_plists", return_value=[]),
            mock.patch.object(install_coordinator, "manual_monitors", return_value=[]),
            mock.patch.object(install_coordinator, "require_real_home"),
            mock.patch.object(install_coordinator, "require_healthy"),
        ):
            try:
                install_coordinator.install(checkout, dry_run, self.home, self.root / "runtime")
            except RuntimeError as exc:
                print(f"mac-ops: {exc}", file=sys.stderr)
                return 1, stdout.getvalue(), stderr.getvalue()
        return 0, stdout.getvalue(), stderr.getvalue()

    def assert_refused(self, message, *, checkout=None):
        checkout = checkout or self.checkout
        head = self.git(checkout, "rev-parse", "HEAD")
        status = self.git(checkout, "status", "--porcelain")
        code, stdout, stderr = self.invoke(checkout=checkout)
        self.assertEqual((code, stdout, stderr), (1, "", f"mac-ops: {message}\n"))
        self.assertEqual(self.git(checkout, "rev-parse", "HEAD"), head)
        self.assertEqual(self.git(checkout, "status", "--porcelain"), status)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_install_fast_forwards_and_installs_from_the_fetched_commit(self):
        self.assertEqual(self.git(self.checkout, "rev-parse", "origin/main"), self.before)
        code, stdout, stderr = self.invoke()
        self.assertEqual(code, 0, stderr)
        self.assertEqual(
            [line for line in stdout.splitlines() if "Fast-forwarded" in line],
            [f"Fast-forwarded main to {self.target}."],
        )
        self.assertEqual(self.git(self.checkout, "rev-parse", "HEAD"), self.target)
        self.assertEqual(self.git(self.checkout, "rev-parse", "origin/main"), self.target)
        self.assertEqual(self.installed.read_text(), "after")
        self.assertEqual(json.loads(self.receipt.read_text())["source_sha"], self.target)
        self.assertEqual(self.git(self.checkout, "status", "--porcelain"), "")

    def test_cli_uses_the_fetched_installer_when_its_source_changes(self):
        name = "install_coordinator.py"
        source = (ROOT / name).read_text()
        entry = '\nif __name__ == "__main__":\n'
        self.assertEqual(source.count(entry), 1)

        def commit_installer(target):
            fixture = f"""
install_files = install
def install(checkout, dry_run, *, overwrite_local_mods, **_kwargs):
    assert overwrite_local_mods
    install_files(checkout, dry_run, Path({str(self.home)!r}), Path({str(self.root / "runtime")!r}),
                  overwrite_local_mods=overwrite_local_mods)

plan = lambda checkout, home: [(checkout / "payload", home / ".coordinator" / {target!r}, 0o644)]
render_plists = lambda *_: []
manual_monitors = lambda: []
require_real_home = require_healthy = lambda *_: None
"""
            (self.upstream / name).write_text(source.replace(entry, fixture + entry))
            self.git(self.upstream, "add", name)
            self.git(self.upstream, "commit", "-qm", f"install {target}")

        commit_installer("old-plan")
        self.git(self.checkout, "fetch", "origin")
        self.git(self.checkout, "merge", "--ff-only", "origin/main")
        commit_installer("new-plan")
        target = self.git(self.upstream, "rev-parse", "HEAD")
        result = subprocess.run(
            [sys.executable, "-I", str(self.checkout / name), "install", "--overwrite-local-mods"],
            text=True, capture_output=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count(f"Fast-forwarded main to {target}."), 1)
        self.assertFalse((self.home / ".coordinator/old-plan").exists())
        self.assertEqual((self.home / ".coordinator/new-plan").read_text(), "after")
        self.assertEqual(json.loads(self.receipt.read_text())["source_sha"], target)

    def test_dry_run_notices_the_update_without_moving_head(self):
        code, stdout, stderr = self.invoke(dry_run=True)
        self.assertEqual(code, 0, stderr)
        self.assertEqual(stderr, f"Would fast-forward main to {self.target}.\n")
        self.assertEqual(json.loads(stdout)["would_write"], [str(self.installed)])
        self.assertEqual(self.git(self.checkout, "rev-parse", "HEAD"), self.before)
        self.assertEqual((self.checkout / "payload").read_text(), "before")
        self.assertEqual(list(self.home.iterdir()), [])

    def test_diverged_main_is_refused(self):
        self.git(self.checkout, "commit", "--allow-empty", "-qm", "local commit")
        self.assert_refused("Installation requires HEAD matching fetched origin/main")

    def test_dirty_main_is_refused(self):
        (self.checkout / "payload").write_text("local edit")
        self.assert_refused("Installation requires a clean checkout")

    def test_wrong_branch_is_refused(self):
        self.git(self.checkout, "checkout", "-qb", "other")
        self.assert_refused("Installation requires branch main")

    def test_linked_worktree_is_refused(self):
        self.git(self.checkout, "checkout", "-qb", "other")
        worktree = self.root / "linked"
        self.git(self.checkout, "worktree", "add", "-q", str(worktree), "main")
        self.assert_refused("Installation requires the canonical checkout, not a linked worktree",
                            checkout=worktree)

    def test_dirty_during_fetch_is_refused(self):
        check_output = subprocess.check_output

        def dirty_after_fetch(argv, **kwargs):
            output = check_output(argv, **kwargs)
            if argv[:4] == ["git", "-C", str(self.checkout), "fetch"]:
                (self.checkout / "payload").write_text("edit during fetch")
            return output

        with mock.patch.object(subprocess, "check_output", side_effect=dirty_after_fetch):
            code, stdout, stderr = self.invoke()
        self.assertEqual((code, stdout, stderr),
                         (1, "", "mac-ops: Installation requires a clean checkout\n"))
        self.assertEqual(self.git(self.checkout, "rev-parse", "HEAD"), self.before)
        self.assertEqual((self.checkout / "payload").read_text(), "edit during fetch")
        self.assertEqual(list(self.home.iterdir()), [])

    def test_merge_failure_is_refused_without_checkout_or_install_writes(self):
        for name in ("index.lock", "refs/heads/main.lock"):
            with self.subTest(lock=name):
                lock = self.checkout / ".git" / name
                lock.touch()
                try:
                    self.assert_refused("Installation requires HEAD matching fetched origin/main")
                    self.assertEqual((self.checkout / "payload").read_text(), "before")
                finally:
                    lock.unlink()


class ConvergeJobs(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.domain = f"gui/{os.getuid()}"
        self.label = "dev.coordinator.alpha"
        self.other = "dev.coordinator.beta"
        self.scanner = "com.shyam.worktree-scan"
        self.holds_path = self.home / ".coordinator/job-holds.json"
        self.hold = {"reason": "maintenance", "since": "2026-12-02T09:10:00Z"}
        self.jobs = {}
        self.rendered = []
        for label in (self.label, self.other, self.scanner):
            target = self.home / "Library/LaunchAgents" / f"{label}.plist"
            data = plistlib.dumps({"Label": label, "ProgramArguments": ["/usr/bin/true"]})
            self.rendered.append((data, target))
            self.jobs[label] = target
        self.loaded = set()
        self.disabled = set()
        self.calls = []
        self.failures = {}
        self.release_codes = []
        stack.enter_context(mock.patch.object(install_coordinator, "require_real_home"))
        stack.enter_context(mock.patch.object(install_coordinator.pwd, "getpwuid",
                                             return_value=mock.Mock(pw_dir=str(self.home))))
        stack.enter_context(mock.patch.object(subprocess, "run", side_effect=self.launchctl))

    def launchctl(self, argv, **_kwargs):
        self.assertEqual(argv[0], "launchctl")
        command, *args = argv[1:]
        self.calls.append(tuple(argv[1:]))
        failure = self.failures.get(command)
        if failure:
            raise failure
        if command == "list":
            stdout = "PID\tStatus\tLabel\n" + "".join(f"-\t0\t{label}\n" for label in sorted(self.loaded))
        elif command == "print-disabled":
            stdout = "disabled services = {\n" + "".join(
                f'\t"{label}" => disabled\n' for label in sorted(self.disabled)
            ) + "}\n"
        elif command == "print":
            code = self.release_codes.pop(0) if self.release_codes else 113
            return subprocess.CompletedProcess(argv, code, "", "")
        else:
            label = Path(args[-1]).stem if command == "bootstrap" else args[-1].rsplit("/", 1)[-1]
            if command == "bootstrap":
                self.assertNotIn(label, self.loaded | self.disabled)
                self.loaded.add(label)
            elif command == "bootout":
                self.loaded.discard(label)
            elif command == "enable":
                self.disabled.remove(label)
            else:
                self.assertEqual(command, "disable")
                self.disabled.add(label)
            stdout = ""
        return subprocess.CompletedProcess(argv, 0, stdout, "")

    def writes(self):
        return [call for call in self.calls if call[0] in {"bootstrap", "bootout", "enable", "disable"}]

    def converge(self, *, held=False, retired=False, revive_disabled=None):
        holds = {self.label: self.hold} if held else {}
        stdout, stderr = StringIO(), StringIO()
        with (
            redirect_stdout(stdout),
            mock.patch.object(sys, "stderr", stderr),
            mock.patch.object(install_coordinator, "RETIRED_JOBS", (self.label,) if retired else ()),
        ):
            install_coordinator.converge_jobs(
                self.home, holds, {self.label: self.jobs[self.label]}, set(), revive_disabled=revive_disabled,
            )
        return stdout.getvalue(), stderr.getvalue()

    def install(self, *args):
        stdout, stderr = StringIO(), StringIO()
        with (
            redirect_stdout(stdout),
            mock.patch.object(sys, "stderr", stderr),
            mock.patch.object(sys, "argv", [
                "install_coordinator.py", "install", "--coordinator-dir", str(self.home / "runtime"), *args,
            ]),
            mock.patch.object(Path, "home", return_value=self.home),
            mock.patch.object(install_coordinator, "require_main_source", return_value="a" * 40),
            mock.patch.object(install_coordinator, "require_healthy"),
            mock.patch.object(install_coordinator, "manual_monitors", return_value=[]),
            mock.patch.object(install_coordinator, "plan", return_value=[]),
            mock.patch.object(install_coordinator, "render_plists", return_value=self.rendered),
            mock.patch.object(install_coordinator, "shim_item", return_value=None),
            mock.patch.object(install_coordinator, "gitignore_item", return_value=None),
            mock.patch.object(install_coordinator, "manifest_hashes", return_value={}),
        ):
            try:
                install_coordinator.main()
            except (OSError, ValueError, RuntimeError) as exc:
                return 1, stdout.getvalue(), stderr.getvalue() + f"mac-ops: {exc}\n"
        return 0, stdout.getvalue(), stderr.getvalue()

    def test_loaded_disabled_hold_retirement_matrix(self):
        for loaded in (False, True):
            for disabled in (False, True):
                for held in (False, True):
                    for retired in (False, True):
                        with self.subTest(loaded=loaded, disabled=disabled, held=held, retired=retired):
                            self.loaded = {self.label} if loaded else set()
                            self.disabled = {self.label} if disabled else set()
                            self.calls.clear()
                            stdout, stderr = self.converge(held=held, retired=retired)
                            may_load = not any((loaded, disabled, held, retired))
                            self.assertEqual(self.writes(), [
                                ("bootstrap", self.domain, str(self.jobs[self.label])),
                            ] if may_load else [])
                            if held or retired:
                                reason = self.hold["reason"] if held else "retired"
                                self.assertIn(f"held: {self.label} ({reason})", stdout)
                            self.assertEqual(
                                stderr, f"DISABLED WITHOUT HOLD: {self.label}\n" if disabled and not (held or retired) else "",
                            )
                            self.assertIn(f"{int(may_load)} job actions\n", stdout)

    def test_recovery_after_write_and_already_in_sync(self):
        code, stdout, stderr = self.install()
        self.assertEqual(code, 0, stderr)
        self.assertIn("Wrote 3 coordinator files.", stdout)
        self.assertIn("2 job actions", stdout)
        self.assertEqual(self.loaded, set(self.jobs))
        self.loaded.clear()
        self.calls.clear()
        code, stdout, stderr = self.install()
        self.assertEqual(code, 0, stderr)
        self.assertIn("Already in sync", stdout)
        self.assertEqual(
            self.writes(),
            [("bootstrap", self.domain, str(self.jobs[label])) for label in (self.label, self.other)],
        )
        self.calls.clear()
        code, stdout, stderr = self.install()
        self.assertEqual(code, 0, stderr)
        self.assertIn("0 job actions", stdout)
        self.assertEqual(self.writes(), [])

    def test_dry_run_hold_file_and_disabled_exit_after_other_work(self):
        self.holds_path.parent.mkdir()
        self.holds_path.write_text(json.dumps({self.other: self.hold}))
        before = self.holds_path.read_bytes()
        self.disabled.add(self.other)
        self.disabled.add(self.label)
        code, stdout, stderr = self.install("--dry-run")
        self.assertEqual(code, 0, stderr)
        plan = json.loads(stdout)
        self.assertEqual(plan["would_load"], [])
        self.assertEqual(plan["would_flag"], [self.label])
        self.assertEqual(plan["would_reload"], [self.scanner])
        self.assertIn(f"held: {self.other} (maintenance)", stderr)
        self.assertEqual(self.writes(), [])
        self.assertFalse(self.jobs[self.label].exists())
        code, stdout, stderr = self.install("--dry-run", "--revive-disabled", self.label)
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(stdout)["would_load"], [self.label])
        self.assertEqual(json.loads(stdout)["would_flag"], [])
        self.assertEqual(self.writes(), [])
        code, stdout, stderr = self.install()
        self.assertEqual(code, 1)
        self.assertIn(f"held: {self.other} (maintenance)", stdout)
        self.assertIn(f"DISABLED WITHOUT HOLD: {self.label}", stderr)
        self.assertEqual(self.holds_path.read_bytes(), before)
        self.assertEqual(self.loaded, {self.scanner})
        self.assertEqual(self.disabled, {self.label, self.other})
        self.holds_path.write_text("{}")
        self.disabled.remove(self.other)
        code, stdout, stderr = self.install()
        self.assertEqual(code, 1)
        self.assertIn(f"DISABLED WITHOUT HOLD: {self.label}", stderr)
        self.assertIn(f"Loaded the launchd job {self.other}.", stdout)
        self.assertEqual(self.loaded, {self.other, self.scanner})
        self.assertEqual(self.disabled, {self.label})

    def test_revive_one_name_and_skip_held_and_retired(self):
        self.disabled.update((self.label, self.other))
        code, stdout, stderr = self.install("--revive-disabled", self.label)
        self.assertEqual(code, 1)
        self.assertIn(f"DISABLED WITHOUT HOLD: {self.other}", stderr)
        self.assertIn(f"Loaded the launchd job {self.label}.", stdout)
        self.assertEqual(self.writes()[:2], [
            ("enable", f"{self.domain}/{self.label}"),
            ("bootstrap", self.domain, str(self.jobs[self.label])),
        ])
        self.assertEqual(self.disabled, {self.other})
        self.calls.clear()
        self.loaded.discard(self.label)
        self.disabled.add(self.label)
        for held, retired in ((True, False), (False, True)):
            with self.subTest(held=held, retired=retired):
                stdout, _ = self.converge(held=held, retired=retired, revive_disabled=self.label)
                self.assertIn("0 job actions", stdout)
                self.assertEqual(self.writes(), [])

    def test_revive_loaded_job_keeps_the_existing_process(self):
        self.loaded.add(self.label)
        self.disabled.add(self.label)
        stdout, stderr = self.converge(revive_disabled=self.label)
        self.assertEqual(stderr, "")
        self.assertIn("1 job actions", stdout)
        self.assertEqual(self.writes(), [("enable", f"{self.domain}/{self.label}")])

    def test_bad_hold_file_and_non_coordinator_override_are_refused(self):
        code, _, stderr = self.install("--revive-disabled", self.scanner)
        self.assertEqual(code, 1)
        self.assertIn(f"Unknown coordinator job for --revive-disabled: {self.scanner}", stderr)
        self.holds_path.parent.mkdir()
        for contents in ("{", "[]", json.dumps({self.label: {"reason": False}})):
            with self.subTest(contents=contents):
                self.holds_path.write_text(contents)
                code, _, stderr = self.install()
                self.assertEqual(code, 1)
                self.assertTrue(stderr)
                self.assertEqual(self.calls, [])
                self.assertFalse(self.jobs[self.label].exists())

    def test_temporary_home_never_calls_launchctl(self):
        result = install_coordinator.converge_jobs(
            self.home / "other-home", {}, self.jobs, set(), revive_disabled=self.label,
        )
        self.assertIsNone(result)
        self.assertEqual(self.calls, [])

    def test_launchctl_read_failure_refuses_before_job_writes(self):
        for command, error, message in (
            ("list", FileNotFoundError("launchctl missing"), "launchctl missing"),
            ("list", subprocess.TimeoutExpired(["launchctl", "list"], 15), "timed out"),
            ("print-disabled", subprocess.CalledProcessError(1, [], stderr="cannot read domain"), "cannot read domain"),
        ):
            with self.subTest(command=command, error=error):
                self.failures = {command: error}
                with self.assertRaisesRegex(RuntimeError, rf"launchctl {command} for {self.label}: .*{message}"):
                    self.converge()
                self.assertEqual(self.writes(), [])

    def test_bootstrap_failure_restores_disabled_state_and_stops(self):
        self.disabled.add(self.label)
        self.failures["bootstrap"] = subprocess.CalledProcessError(5, [], stderr="Input/output error")
        code, _, stderr = self.install("--revive-disabled", self.label)
        self.assertEqual(code, 1)
        self.assertIn(f"launchctl bootstrap for {self.label}: Input/output error", stderr)
        self.assertEqual(self.writes(), [
            ("enable", f"{self.domain}/{self.label}"),
            ("bootstrap", self.domain, str(self.jobs[self.label])),
            ("disable", f"{self.domain}/{self.label}"),
        ])
        self.assertEqual(self.disabled, {self.label})
        self.assertEqual(self.loaded, set())

    def test_changed_loaded_job_waits_for_release_before_bootstrap(self):
        self.loaded.add(self.label)
        self.release_codes = [0, 113]
        with mock.patch.object(install_coordinator.time, "sleep") as wait, redirect_stdout(StringIO()):
            install_coordinator.converge_jobs(
                self.home, {}, {self.label: self.jobs[self.label]}, {self.jobs[self.label]},
            )
        wait.assert_called_once_with(0.2)
        self.assertEqual(self.calls[2:], [
            ("bootout", f"{self.domain}/{self.label}"),
            ("print", f"{self.domain}/{self.label}"),
            ("print", f"{self.domain}/{self.label}"),
            ("bootstrap", self.domain, str(self.jobs[self.label])),
        ])

    def test_retry_reloads_unapplied_plists_after_bootstrap_failure(self):
        self.assertEqual(self.install()[0], 0)
        self.loaded.remove(self.label)
        unapplied = {self.jobs[self.other], self.jobs[self.scanner]}
        self.rendered = [
            (plistlib.dumps({**plistlib.loads(data), "StartInterval": 60}), target)
            if target in unapplied else (data, target)
            for data, target in self.rendered
        ]
        self.calls.clear()
        self.failures["bootstrap"] = subprocess.CalledProcessError(5, [], stderr="Input/output error")
        code, _, stderr = self.install()
        self.assertEqual(code, 1)
        self.assertIn(f"launchctl bootstrap for {self.label}: Input/output error", stderr)
        self.assertEqual(self.writes(), [("bootstrap", self.domain, str(self.jobs[self.label]))])
        receipt = self.home / ".local/state/mac-ops" / install_coordinator.RECEIPT_NAME
        self.assertEqual(json.loads(receipt.read_text())["launchd_pending"], sorted(map(str, unapplied)))
        self.failures.clear()
        self.calls.clear()
        code, stdout, stderr = self.install()
        self.assertEqual(code, 0, stderr)
        self.assertIn("Already in sync", stdout)
        self.assertEqual(
            {call[2] for call in self.writes() if call[0] == "bootstrap"},
            set(map(str, self.jobs.values())),
        )
        self.assertEqual(json.loads(receipt.read_text())["launchd_pending"], [])

    def test_released_loaded_job_reloads_its_deferred_plist(self):
        self.assertEqual(self.install()[0], 0)
        self.holds_path.parent.mkdir()
        for interval, protection in ((60, "hold"), (120, "disabled")):
            with self.subTest(protection=protection):
                self.rendered = [
                    (plistlib.dumps({**plistlib.loads(data), "StartInterval": interval}), target)
                    if target == self.jobs[self.other] else (data, target)
                    for data, target in self.rendered
                ]
                if protection == "hold":
                    self.holds_path.write_text(json.dumps({self.other: self.hold}))
                else:
                    self.disabled.add(self.other)
                self.calls.clear()
                code, _, _ = self.install()
                self.assertEqual(code, int(protection == "disabled"))
                self.assertEqual(self.writes(), [])
                if protection == "hold":
                    self.holds_path.unlink()
                enable = [("enable", f"{self.domain}/{self.other}")] if protection == "disabled" else []
                args = ("--revive-disabled", self.other) if protection == "disabled" else ()
                code, stdout, stderr = self.install(*args)
                self.assertEqual(code, 0, stderr)
                self.assertIn("Already in sync", stdout)
                self.assertEqual(self.writes(), enable + [
                    ("bootout", f"{self.domain}/{self.other}"),
                    ("bootstrap", self.domain, str(self.jobs[self.other])),
                ])


if __name__ == "__main__":
    unittest.main()
