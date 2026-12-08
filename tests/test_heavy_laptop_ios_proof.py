"""Laptop-iOS switch and override limits for heavy (MO-2148 / #2229).

Ten cases: M1-up refuse, switch allow, M1-down allow, port reopen refuse, real peer
jobs refuse one-at-a-time, false-positive peers allowed, booted sim blocks second
boot and foreign UDID, matching UDID allowed. Fake ps, fake socket, temp HOME.
"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import heavy

BOOT_UDID = "AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE"
OTHER_UDID = "11111111-2222-3333-4444-555555555555"
CHIP = "Apple M4 Pro"


def _ps_line(pid, ppid, comm, args):
    return f"{pid} {ppid} {comm} {args}"


class HeavyLaptopIosProof(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.home_path = Path(self.home.name)
        self.switch = self.home_path / ".local/state/mac-ops/ios-on-laptop"
        self.my_pid = os.getpid()
        heavy._IOS_ARGV = None
        heavy._IOS_ARGV_ALL = None

    def _enable_switch(self):
        self.switch.parent.mkdir(parents=True, exist_ok=True)
        self.switch.write_text("")

    def _ps(self, extra_lines=()):
        # Ancestor chain for this process so mine excludes only our pid tree.
        lines = [
            _ps_line(1, 0, "launchd", "/sbin/launchd"),
            _ps_line(self.my_pid, 1, "Python", "python3 -m unittest"),
            *extra_lines,
        ]
        return "\n".join(lines) + "\n"

    def _run_ps(self, stdout, returncode=0):
        return MagicMock(returncode=returncode, stdout=stdout)

    def invoke(self, argv, *, m1_up=True, ps_extra=(), ps_rc=0, ps_raises=False):
        ps_out = self._ps(ps_extra)

        def fake_ps(*_a, **_k):
            if ps_raises:
                raise OSError("ps failed")
            return self._run_ps(ps_out, ps_rc)

        def fake_connect(address, timeout=None):
            if m1_up:
                return MagicMock(__enter__=MagicMock(return_value=None), __exit__=MagicMock())
            raise OSError("connection refused")

        with patch.object(heavy.Path, "home", return_value=self.home_path), patch.object(
            heavy, "_run_native", return_value=CHIP,
        ), patch.object(heavy.socket, "create_connection", side_effect=fake_connect), patch.object(
            heavy.subprocess, "run", side_effect=fake_ps,
        ):
            heavy._require_ios_build_host(argv)

    def test_m1_up_no_switch_refuses(self):
        with self.assertRaises(heavy.HeavyError) as ctx:
            self.invoke(["xcrun", "simctl", "boot", "iPhone"], m1_up=True)
        self.assertIn("iOS builds run on the M1", str(ctx.exception))

    def test_switch_allows_even_when_m1_up(self):
        self._enable_switch()
        self.invoke(["xcrun", "simctl", "boot", "iPhone"], m1_up=True)

    def test_m1_down_no_switch_allows(self):
        self.invoke(["xcodebuild", "-sdk", "iphonesimulator", "build"], m1_up=False)

    def test_m1_port_reopen_refuses_again(self):
        self.invoke(["maestro", "test", "flow.yaml"], m1_up=False)
        with self.assertRaises(heavy.HeavyError) as ctx:
            self.invoke(["maestro", "test", "flow.yaml"], m1_up=True)
        self.assertIn("iOS builds run on the M1", str(ctx.exception))

    def test_peer_xcodebuild_ios_one_at_a_time(self):
        self._enable_switch()
        peer = _ps_line(9001, 1, "xcodebuild", "xcodebuild -sdk iphonesimulator build")
        with self.assertRaises(heavy.HeavyError) as ctx:
            self.invoke(["maestro", "test", "a.yaml"], ps_extra=(peer,))
        self.assertIn("one at a time", str(ctx.exception))

    def test_peer_maestro_and_simctl_boot_one_at_a_time(self):
        self._enable_switch()
        for peer in (
            _ps_line(9002, 1, "maestro", "maestro test flow.yaml"),
            _ps_line(9003, 1, "simctl", "simctl boot iPhone"),
        ):
            with self.subTest(peer=peer):
                with self.assertRaises(heavy.HeavyError) as ctx:
                    self.invoke(["xcodebuild", "-sdk", "iphonesimulator", "build"], ps_extra=(peer,))
                self.assertIn("one at a time", str(ctx.exception))

    def test_false_positive_peers_do_not_block(self):
        self._enable_switch()
        # Heavy's own Python client (comm is Python, args mention simctl) and a shell with .maestro on PATH.
        peers = (
            _ps_line(9004, 1, "Python", "/usr/bin/python3 /path/heavy.py xcrun simctl boot X"),
            _ps_line(9005, 1, "zsh", "zsh -c export PATH=$HOME/.maestro/bin:$PATH"),
            _ps_line(self.my_pid, 1, "Python", "python3 -m unittest"),  # self, already in mine
        )
        self.invoke(["xcrun", "simctl", "boot", "iPhone"], ps_extra=peers)

    def test_booted_sim_blocks_second_boot(self):
        self._enable_switch()
        peer = _ps_line(
            9006, 1, "launchd_sim",
            f"/path/CoreSimulator/Devices/{BOOT_UDID}/data/var/run/launchd_sim",
        )
        with self.assertRaises(heavy.HeavyError) as ctx:
            self.invoke(["xcrun", "simctl", "boot", "iPhone"], ps_extra=(peer,))
        self.assertIn("at most one", str(ctx.exception))

    def test_booted_sim_blocks_foreign_udid_job(self):
        self._enable_switch()
        peer = _ps_line(
            9006, 1, "launchd_sim",
            f"/path/CoreSimulator/Devices/{BOOT_UDID}/data/var/run/launchd_sim",
        )
        dest = f"platform=iOS Simulator,id={OTHER_UDID}"
        with self.assertRaises(heavy.HeavyError) as ctx:
            self.invoke(["xcodebuild", "-destination", dest, "test"], ps_extra=(peer,))
        self.assertIn("at most one", str(ctx.exception))

    def test_job_aimed_at_booted_udid_allowed(self):
        self._enable_switch()
        peer = _ps_line(
            9006, 1, "launchd_sim",
            f"/path/CoreSimulator/Devices/{BOOT_UDID}/data/var/run/launchd_sim",
        )
        dest = f"platform=iOS Simulator,id={BOOT_UDID}"
        self.invoke(["xcodebuild", "-destination", dest, "test"], ps_extra=(peer,))


if __name__ == "__main__":
    unittest.main()
