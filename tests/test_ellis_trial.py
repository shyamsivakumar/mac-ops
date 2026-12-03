import unittest

from scripts import ellis_trial


class EllisTrialTests(unittest.TestCase):
    def test_refuses_the_checkout_and_bypass_flags(self):
        self.assertRaisesRegex(ValueError, "outside the real checkout", ellis_trial.snapshot, "HEAD", ellis_trial.ROOT)
        for flag in ("--dangerously-bypass-approvals-and-sandbox", "--bypass"):
            self.assertRaises(SystemExit, ellis_trial.parse, [flag])
