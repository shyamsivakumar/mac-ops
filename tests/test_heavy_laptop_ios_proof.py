"""Laptop-iOS switch, override limits, and arrival-order lock proof for heavy (MO-2148 / #2229).

Hermetic proof using fake ps, fake socket, fake sysctl, temp HOME, and temp git repos.
Never touches real simulators, network, M1, or ~/.local/state/mac-ops/ios-on-laptop.
"""
from __future__ import annotations

import errno
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import heavy

ROOT = Path(__file__).resolve().parents[1]
BOOT_UDID = "AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE"
OTHER_UDID = "11111111-2222-3333-4444-555555555555"
CHIP_M4 = "Apple M4 Pro"
CHIP_M1_MAX = "Apple M1 Max"


def _ps_line(pid, ppid, comm, args):
    return f"{pid} {ppid} {comm} {args}"


def _wait_until(pred, timeout=8.0, step=0.02):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        val = pred()
        if val:
            return val
        time.sleep(step)
    raise AssertionError("timed out waiting for condition")


class HeavyLaptopIosProof(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.home_path = Path(self.home.name)
        self.switch = self.home_path / ".local/state/mac-ops/ios-on-laptop"
        self.lock_path = self.home_path / ".local/state/mac-ops/laptop-ios.lock"
        self.my_pid = os.getpid()
        heavy._IOS_ARGV = None
        heavy._IOS_ARGV_ALL = None
        heavy._LAPTOP_IOS = False
        heavy._IOS_JOB = False
        heavy._LAPTOP_IOS_LOCK = None
        self.addCleanup(heavy._release_laptop_ios_lock)

    def _enable_switch(self):
        self.switch.parent.mkdir(parents=True, exist_ok=True)
        self.switch.write_text("")

    def _ps_comm_args(self, extra_lines=()):
        lines = ["launchd /sbin/launchd", *extra_lines]
        return "\n".join(lines) + "\n"

    def _run_ps(self, stdout, returncode=0):
        return MagicMock(returncode=returncode, stdout=stdout)

    def invoke(self, argv, *, chip=CHIP_M4, m1_exc=None, m1_up=True, ps_extra=(), ps_rc=0, ps_raises=False, cwd=None):
        ps_out = self._ps_comm_args(ps_extra)

        def fake_run(cmd, *_a, **_k):
            if cmd and cmd[0] == "/bin/ps":
                if ps_raises:
                    raise OSError("ps failed")
                return self._run_ps(ps_out, ps_rc)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        def fake_connect(address, timeout=None):
            if m1_exc is not None:
                raise m1_exc
            if m1_up:
                return MagicMock(__enter__=MagicMock(return_value=None), __exit__=MagicMock())
            raise ConnectionRefusedError("connection refused")

        cwd_ctx = patch.object(heavy.Path, "cwd", return_value=cwd) if cwd else patch.object(heavy.Path, "cwd", return_value=self.home_path)
        with cwd_ctx, patch.object(heavy.Path, "home", return_value=self.home_path), patch.object(
            heavy, "_run_native", return_value=chip,
        ), patch.object(heavy.socket, "create_connection", side_effect=fake_connect), patch.object(
            heavy.subprocess, "run", side_effect=fake_run,
        ):
            heavy._require_ios_build_host(argv)

    def _spawn_lock_worker(self, name, argv, *, log_file, hold_until_file=None, acquired_file=None, chip=CHIP_M4, cwd=None, hold_seconds=0.06):
        import json as _json
        cfg = _json.dumps({
            "root": str(ROOT),
            "name": name,
            "argv": list(argv),
            "log_file": str(log_file),
            "hold_until_file": str(hold_until_file) if hold_until_file else None,
            "acquired_file": str(acquired_file) if acquired_file else None,
            "chip": chip,
            "cwd": str(cwd or self.home_path),
            "hold_seconds": hold_seconds,
        })
        script = (
            "import json, sys, time\n"
            "from pathlib import Path\n"
            "from unittest.mock import patch\n"
            "cfg = json.loads(sys.argv[1])\n"
            "sys.path.insert(0, cfg['root'])\n"
            "import heavy\n"
            "heavy._IOS_LOCK_POLL_SECONDS = 0.05\n"
            "with patch.object(heavy.Path, 'cwd', return_value=Path(cfg['cwd'])), "
            "patch.object(heavy, '_run_native', return_value=cfg['chip']), "
            "patch.object(heavy, '_booted_simulators', return_value=set()):\n"
            "    heavy._require_ios_build_host(cfg['argv'])\n"
            "    heavy._hold_laptop_ios_lock(cfg['argv'])\n"
            "try:\n"
            "    with open(cfg['log_file'], 'a') as fh:\n"
            "        fh.write(cfg['name'] + '\\n')\n"
            "        fh.flush()\n"
            "    if cfg['acquired_file']:\n"
            "        Path(cfg['acquired_file']).write_text('1')\n"
            "    if cfg['hold_until_file']:\n"
            "        target = Path(cfg['hold_until_file'])\n"
            "        while not target.exists():\n"
            "            time.sleep(0.02)\n"
            "    else:\n"
            "        time.sleep(cfg['hold_seconds'])\n"
            "finally:\n"
            "    heavy._release_laptop_ios_lock()\n"
        )
        env = dict(os.environ, HOME=str(self.home_path))
        return subprocess.Popen([sys.executable, "-c", script, cfg], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def _lsof_pids(self):
        if not self.lock_path.exists():
            return set()
        out = subprocess.run(["/usr/sbin/lsof", "-t", str(self.lock_path)], capture_output=True, text=True, check=False).stdout
        return {int(x) for x in out.split() if x.isdigit()}

    def test_m1_up_no_switch_refuses(self):
        with self.assertRaises(heavy.HeavyError) as ctx:
            self.invoke(["xcrun", "simctl", "boot", "iPhone"], m1_up=True)
        self.assertIn("iOS builds run on the M1", str(ctx.exception))

    def test_switch_allows_even_when_m1_up(self):
        self._enable_switch()
        self.invoke(["xcrun", "simctl", "boot", "iPhone"], m1_up=True)

    def test_m1_down_connection_refused_allows(self):
        self.invoke(["xcodebuild", "-sdk", "iphonesimulator", "build"], m1_exc=ConnectionRefusedError("refused"))

    def test_socket_timeout_and_no_route_refuse_without_switch(self):
        for exc in (
            socket.timeout("timed out"),
            OSError(errno.ENETUNREACH, "Network is unreachable"),
            OSError(errno.EHOSTUNREACH, "No route to host"),
        ):
            with self.subTest(exc=exc):
                with self.assertRaises(heavy.HeavyError) as ctx:
                    self.invoke(["xcodebuild", "-sdk", "iphonesimulator", "build"], m1_exc=exc)
                self.assertIn("iOS builds run on the M1", str(ctx.exception))
        self._enable_switch()
        self.invoke(["xcodebuild", "-sdk", "iphonesimulator", "build"], m1_exc=socket.timeout("timed out"))

    def test_m1_port_reopen_refuses_again(self):
        self.invoke(["maestro", "test", "flow.yaml"], m1_up=False)
        with self.assertRaises(heavy.HeavyError) as ctx:
            self.invoke(["maestro", "test", "flow.yaml"], m1_up=True)
        self.assertIn("iOS builds run on the M1", str(ctx.exception))

    def test_ps_failure_refuses_without_switch_and_allows_with_switch(self):
        with self.assertRaises(heavy.HeavyError):
            self.invoke(["maestro", "test", "flow.yaml"], m1_up=False, ps_rc=1)
        with self.assertRaises(heavy.HeavyError):
            self.invoke(["maestro", "test", "flow.yaml"], m1_up=False, ps_raises=True)
        self._enable_switch()
        self.invoke(["maestro", "test", "flow.yaml"], m1_up=True, ps_rc=1)

    def test_booted_sim_blocks_second_boot_and_foreign_udid(self):
        self._enable_switch()
        peer = f"launchd_sim /path/CoreSimulator/Devices/{BOOT_UDID}/data/var/run/launchd_sim"
        with self.assertRaises(heavy.HeavyError) as ctx:
            self.invoke(["xcrun", "simctl", "boot", "iPhone"], ps_extra=(peer,))
        self.assertIn("at most one", str(ctx.exception))
        with self.assertRaises(heavy.HeavyError) as ctx:
            self.invoke(["xcodebuild", "-destination", f"platform=iOS Simulator,id={OTHER_UDID}", "test"], ps_extra=(peer,))
        self.assertIn("at most one", str(ctx.exception))
        self.invoke(["xcodebuild", "-destination", f"platform=iOS Simulator,id={BOOT_UDID}", "test"], ps_extra=(peer,))

    def test_tvos_watchos_visionos_detected_as_ios(self):
        for argv in (
            ["xcodebuild", "-sdk", "appletvsimulator", "build"],
            ["xcodebuild", "-sdk", "watchsimulator", "build"],
            ["xcodebuild", "-sdk", "xrsimulator", "build"],
            ["xcodebuild", "-destination", "platform=tvOS Simulator,name=Apple TV", "test"],
            ["xcodebuild", "-destination", "platform=watchOS Simulator,name=Apple Watch", "test"],
            ["xcodebuild", "-destination", "platform=visionOS Simulator,name=Apple Vision Pro", "test"],
        ):
            with self.subTest(argv=argv):
                with self.assertRaises(heavy.HeavyError):
                    self.invoke(argv, m1_up=True)
                self.assertTrue(heavy._IOS_JOB)

    def test_arrival_order_lock_contention_a_b_c_a2(self):
        self._enable_switch()
        log_file = self.home_path / "order.log"
        acq_a = self.home_path / "acq_a"
        rel_a = self.home_path / "rel_a"
        ios_cmd = ["xcodebuild", "-sdk", "iphonesimulator", "build"]

        p_a = self._spawn_lock_worker("A", ios_cmd, log_file=log_file, acquired_file=acq_a, hold_until_file=rel_a)
        self.addCleanup(lambda: p_a.poll() is None and p_a.kill())
        _wait_until(acq_a.exists)

        p_b = self._spawn_lock_worker("B", ios_cmd, log_file=log_file)
        self.addCleanup(lambda: p_b.poll() is None and p_b.kill())
        _wait_until(lambda: p_b.pid in self._lsof_pids())

        if p_b.pid > 90000:
            time.sleep(1.05)
        p_c = self._spawn_lock_worker("C", ios_cmd, log_file=log_file)
        self.addCleanup(lambda: p_c.poll() is None and p_c.kill())
        _wait_until(lambda: p_c.pid in self._lsof_pids())

        # Ensure A2 starts strictly after B and C on ps 1-second lstart resolution.
        time.sleep(1.05)
        p_a2 = self._spawn_lock_worker("A2", ios_cmd, log_file=log_file)
        self.addCleanup(lambda: p_a2.poll() is None and p_a2.kill())
        _wait_until(lambda: p_a2.pid in self._lsof_pids())

        rel_a.write_text("go")
        for proc in (p_a, p_b, p_c, p_a2):
            out, err = proc.communicate(timeout=15)
            self.assertEqual(proc.returncode, 0, f"{out} {err}")
        self.assertEqual(log_file.read_text().splitlines(), ["A", "B", "C", "A2"])

    def test_nested_heavy_reuses_parent_lock(self):
        self._enable_switch()
        with patch.object(heavy.Path, "home", return_value=self.home_path), patch.object(
            heavy, "_run_native", return_value=CHIP_M4,
        ), patch.object(heavy.socket, "create_connection", side_effect=ConnectionRefusedError), patch.object(
            heavy, "_booted_simulators", return_value=set(),
        ):
            heavy._require_ios_build_host(["xcodebuild", "-sdk", "iphonesimulator", "build"])
            heavy._hold_laptop_ios_lock(["xcodebuild", "-sdk", "iphonesimulator", "build"])
            self.assertIsNotNone(heavy._LAPTOP_IOS_LOCK)
            log_file = self.home_path / "nested.log"
            child = self._spawn_lock_worker("NESTED", ["xcrun", "simctl", "boot", "iPhone"], log_file=log_file)
            out, err = child.communicate(timeout=5)
            self.assertEqual(child.returncode, 0, f"{out} {err}")
            self.assertEqual(log_file.read_text().splitlines(), ["NESTED"])

    def test_launcher_prefix_stripping_and_npm_test_no_lock(self):
        self.assertEqual(
            heavy._unwrap_command(["env", "DESIGN_CAPTURE_IPHONE_UDID=123", "bash", "scripts/design-capture.sh"]),
            ["bash", "scripts/design-capture.sh"],
        )
        self.assertEqual(
            heavy._unwrap_command(["FOO=1", "timeout", "-s", "TERM", "30", "nice", "-n", "5", "caffeinate", "-i", "nohup", "xcrun", "simctl", "boot", "X"]),
            ["xcrun", "simctl", "boot", "X"],
        )
        self._enable_switch()
        capture_argv = ["env", "DESIGN_CAPTURE_IPHONE_UDID=AAA", "bash", "scripts/design-capture.sh"]
        with patch.object(heavy.Path, "home", return_value=self.home_path), patch.object(
            heavy, "_booted_simulators", return_value=set(),
        ):
            heavy._require_ios_build_host(["npm", "test"])
            heavy._hold_laptop_ios_lock(["npm", "test"])
            self.assertIsNone(heavy._LAPTOP_IOS_LOCK)

            heavy._require_ios_build_host(capture_argv)
            heavy._hold_laptop_ios_lock(capture_argv)
            self.assertIsNotNone(heavy._LAPTOP_IOS_LOCK)

    def test_script_body_and_booted_sim_detection_vs_npm_run_check(self):
        ios_checkout = self.home_path / "CineJar"
        subprocess.run(["/usr/bin/git", "init", "-q", str(ios_checkout)], check=True)
        subprocess.run(["/usr/bin/git", "-C", str(ios_checkout), "config", "--local", "remote.origin.url", "https://github.com/shyamsivakumar/CineJar.git"], check=True)
        body_script = ios_checkout / "helper.sh"
        body_script.write_text("#!/bin/sh\nxcrun simctl list\n")
        plain_script = ios_checkout / "plain.sh"
        plain_script.write_text("#!/bin/sh\necho ok\n")

        with patch.object(heavy.Path, "home", return_value=self.home_path), patch.object(
            heavy.Path, "cwd", return_value=ios_checkout,
        ):
            with patch.object(heavy, "_booted_simulators", return_value=set()):
                heavy._require_ios_build_host(["npm", "run", "check"])
                heavy._hold_laptop_ios_lock(["npm", "run", "check"])
                self.assertIsNone(heavy._LAPTOP_IOS_LOCK)

                heavy._require_ios_build_host(["bash", str(plain_script)])
                heavy._hold_laptop_ios_lock(["bash", str(plain_script)])
                self.assertIsNone(heavy._LAPTOP_IOS_LOCK)

                heavy._require_ios_build_host(["bash", str(body_script)])
                heavy._hold_laptop_ios_lock(["bash", str(body_script)])
                self.assertIsNotNone(heavy._LAPTOP_IOS_LOCK)
                heavy._release_laptop_ios_lock()

            with patch.object(heavy, "_booted_simulators", return_value={BOOT_UDID}):
                heavy._require_ios_build_host(["npm", "run", "check"])
                heavy._hold_laptop_ios_lock(["npm", "run", "check"])
                self.assertIsNone(heavy._LAPTOP_IOS_LOCK)

                shutdown_calls = []
                real_run = subprocess.run
                def fake_run(cmd, *_a, **_k):
                    if cmd[:3] == ["/usr/bin/xcrun", "simctl", "shutdown"]:
                        shutdown_calls.append(cmd[3])
                        return subprocess.CompletedProcess(cmd, 0, "", "")
                    return real_run(cmd, *_a, **_k)

                with patch.object(heavy.subprocess, "run", side_effect=fake_run):
                    heavy._require_ios_build_host(["bash", str(plain_script)])
                    heavy._hold_laptop_ios_lock(["bash", str(plain_script)])
                    self.assertIsNotNone(heavy._LAPTOP_IOS_LOCK)
                    self.assertEqual(shutdown_calls, [])

    def test_extra_booted_simulators_shut_down_after_taking_lock(self):
        self._enable_switch()
        shutdowns = []
        real_run = subprocess.run

        def fake_run(cmd, *_a, **_k):
            if cmd[:3] == ["/usr/bin/xcrun", "simctl", "shutdown"]:
                shutdowns.append(cmd[3])
                return subprocess.CompletedProcess(cmd, 0, "", "")
            return real_run(cmd, *_a, **_k)

        with patch.object(heavy.Path, "home", return_value=self.home_path), patch.object(
            heavy, "_run_native", return_value=CHIP_M4,
        ), patch.object(heavy.socket, "create_connection", side_effect=ConnectionRefusedError), patch.object(
            heavy, "_booted_simulators", return_value={BOOT_UDID, OTHER_UDID},
        ), patch.object(heavy.subprocess, "run", side_effect=fake_run):
            argv = ["xcodebuild", "-destination", f"platform=iOS Simulator,id={BOOT_UDID}", "test"]
            heavy._require_ios_build_host(argv)
            heavy._hold_laptop_ios_lock(argv)
        self.assertEqual(shutdowns, [OTHER_UDID])

    def test_m1_max_tvos_capture_holds_lock_while_tunerise_waits_and_npm_skips(self):
        tunerise = self.home_path / "tunerise"
        subprocess.run(["/usr/bin/git", "init", "-q", str(tunerise)], check=True)
        subprocess.run(["/usr/bin/git", "-C", str(tunerise), "config", "--local", "remote.origin.url", "https://github.com/shyamsivakumar/tunerise.git"], check=True)
        log_file = self.home_path / "m1.log"
        acq_tvos = self.home_path / "acq_tvos"
        rel_tvos = self.home_path / "rel_tvos"

        p_tvos = self._spawn_lock_worker(
            "TVOS", ["bash", "scripts/tvos-capture.sh"],
            log_file=log_file, acquired_file=acq_tvos, hold_until_file=rel_tvos, chip=CHIP_M1_MAX, cwd=tunerise,
        )
        self.addCleanup(lambda: p_tvos.poll() is None and p_tvos.kill())
        _wait_until(acq_tvos.exists)

        p_tunerise = self._spawn_lock_worker(
            "TUNERISE", ["xcodebuild", "test", "-scheme", "Tunerise-iOS"],
            log_file=log_file, chip=CHIP_M1_MAX, cwd=tunerise,
        )
        self.addCleanup(lambda: p_tunerise.poll() is None and p_tunerise.kill())
        _wait_until(lambda: p_tunerise.pid in self._lsof_pids())

        with patch.object(heavy.Path, "home", return_value=self.home_path), patch.object(
            heavy.Path, "cwd", return_value=tunerise,
        ), patch.object(heavy, "_run_native", return_value=CHIP_M1_MAX), patch.object(
            heavy, "_safe_registry_for_cli",
        ), patch.object(heavy, "_reap_over_limit"), patch.object(
            heavy, "run_supervisor", return_value=0,
        ):
            rc = heavy.main(["npm", "test"])
        self.assertEqual(rc, 0)
        self.assertEqual(log_file.read_text().splitlines(), ["TVOS"])

        rel_tvos.write_text("go")
        for proc in (p_tvos, p_tunerise):
            out, err = proc.communicate(timeout=15)
            self.assertEqual(proc.returncode, 0, f"{out} {err}")
        self.assertEqual(log_file.read_text().splitlines(), ["TVOS", "TUNERISE"])


if __name__ == "__main__":
    unittest.main()
