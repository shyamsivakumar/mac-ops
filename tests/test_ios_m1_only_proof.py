"""iOS simulators and iOS builds run only on the M1 (Shyam 2026-12-07).

On a non-M1 host heavy refuses, in any folder: simctl boot, xcodebuild aimed at an iOS SDK or simulator,
expo run:ios, and Detox or Maestro e2e runs. macOS builds and simulator reads still run.
"""
import importlib.util
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import heavy

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location("ios_heavy_proof", ROOT / "evidence/MO-1673/ios_heavy_proof.py")
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)
Base = next(v for v in vars(base).values() if isinstance(v, type) and issubclass(v, unittest.TestCase) and hasattr(v, "invoke"))


class IosM1Only(Base):
    def invoke(self, argv, checkout, chip):
        # Keep the M1-only proof independent of the laptop switch / M1 port override and iOS lock.
        with patch.object(heavy, "_m4_ios_override_allows", return_value=False), patch.object(
            heavy, "_hold_laptop_ios_lock",
        ):
            return super().invoke(argv, checkout, chip)

    REFUSED = (
        ["xcrun", "simctl", "boot", "iPhone 18 Pro Max"],
        ["xcodebuild", "-sdk", "iphonesimulator", "build"],
        ["xcodebuild", "-destination", "platform=iOS Simulator,name=iPhone 18", "test"],
        ["npx", "expo", "run:ios"],
        ["detox", "test"],
        ["maestro", "test", "flow.yaml"],
        ["npx", "detox", "build"],
    )

    def test_m4_refuses_ios_work_in_any_folder(self):
        for argv in self.REFUSED:
            with self.subTest(argv=argv):
                code, err, admission, launch = self.invoke(argv, self.other, "Apple M4 Pro")
                self.assertNotEqual(code, 0)
                self.assertIn("iOS builds run on the M1", err)
                self.assertEqual((admission, launch), (0, 0))

    def test_m1_runs_the_same_ios_work(self):
        for argv in self.REFUSED:
            with self.subTest(argv=argv):
                self.assertEqual(self.invoke(argv, self.other, "Apple M1 Pro"), (0, "", 1, 1))

    def test_m4_still_runs_macos_builds_and_simulator_reads(self):
        for argv in (["xcodebuild", "-scheme", "MacApp", "build"], ["xcrun", "simctl", "list"]):
            with self.subTest(argv=argv):
                self.assertEqual(self.invoke(argv, self.other, "Apple M4 Pro"), (0, "", 1, 1))


del Base

if __name__ == "__main__":
    unittest.main()
