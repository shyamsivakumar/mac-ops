from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import heavy


IOS_REPO = "shyamsivakumar/openscan"


class HeavyIosHostTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ios = self.checkout("renamed-ios-checkout", f"git@github.com:{IOS_REPO}.git")
        self.other = self.checkout("openscan", "https://github.com/other-owner/openscan.git")

    def checkout(self, name, origin):
        path = self.root / name
        subprocess.run(["/usr/bin/git", "init", "-q", str(path)], check=True, timeout=10)
        subprocess.run(["/usr/bin/git", "-C", str(path), "config", "--local", "remote.origin.url", origin],
                       check=True, timeout=10)
        return path

    def invoke(self, argv, checkout, chip):
        err = StringIO()
        with patch.object(heavy.Path, "cwd", return_value=checkout), patch.object(
            heavy.pwd, "getpwuid", return_value=SimpleNamespace(pw_dir=str(self.root)),
        ), patch.object(heavy, "_run_native", return_value=chip), patch.object(
            heavy, "_safe_registry_for_cli",
        ) as admission, patch.object(heavy, "_reap_over_limit"), patch.object(
            heavy, "run_supervisor", return_value=0,
        ) as launch, redirect_stderr(err):
            code = heavy.main(argv)
        return code, err.getvalue().strip(), admission.call_count, launch.call_count

    def test_m4_refuses_ios_commands_before_admission(self):
        for argv in (
            ["xcodebuild", "build"],
            ["xcrun", "--sdk", "iphoneos", "xcodebuild", "build"],
            ["/usr/bin/xcrun", "simctl", "boot", "device"],
            ["--deploy", "xcrun", "altool", "--upload-app"],
            ["--review", "altool", "--validate-app"],
        ):
            with self.subTest(argv=argv):
                self.assertEqual(self.invoke(argv, self.ios, "Apple M4 Pro"),
                                 (75, "heavy: iOS builds run on the M1", 0, 0))

    def test_explicit_xcode_workspace_is_checked_from_another_repo(self):
        argv = ["xcodebuild", "-workspace", str(self.ios / "App.xcworkspace"), "build"]
        self.assertEqual(self.invoke(argv, self.other, "Apple M4 Pro"),
                         (75, "heavy: iOS builds run on the M1", 0, 0))

    def test_m1_non_ios_and_simulator_reads_reach_admission(self):
        for cwd, chip, argv in (
            (self.ios, "Apple M1 Pro", ["xcodebuild", "build"]),
            (self.other, "Apple M4 Pro", ["xcodebuild", "build"]),
            (self.ios, "Apple M4 Pro", ["xcrun", "simctl", "list"]),
            (self.ios, "Apple M4 Pro", ["xcrun", "--find", "altool"]),
        ):
            with self.subTest(chip=chip, argv=argv):
                self.assertEqual(self.invoke(argv, cwd, chip), (0, "", 1, 1))

    def test_malformed_config_falls_back_to_the_checkout(self):
        config = self.root / ".coordinator" / "tickets.json"
        config.parent.mkdir()
        config.write_text("unreadable JSON")
        self.assertEqual(self.invoke(["xcodebuild", "build"], self.ios, "Apple M4 Pro"),
                         (75, "heavy: iOS builds run on the M1", 0, 0))
