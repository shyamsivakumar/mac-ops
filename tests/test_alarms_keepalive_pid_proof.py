import sys
import unittest
from unittest.mock import patch

from tests import BIN

with patch.object(sys, "path", [str(BIN), *sys.path]):
    import tick_health


class JobExitAlarmsKeepAlivePidProof(unittest.TestCase):
    def test_running_keepalive_with_prior_sigterm_does_not_alarm(self):
        listing = "\n".join([
            "PID\tStatus\tLabel",
            "11836\t-15\tdev.coordinator.turncap",
            "11836\t0\tdev.coordinator.dispatch",
            "4242\t1\tcom.shyam.load-backstop",
        ])
        self.assertEqual(tick_health.job_exit_alarms(listing), "")

    def test_stopped_failed_jobs_still_alarm(self):
        listing = "\n".join([
            "PID\tStatus\tLabel",
            "-\t-15\tdev.coordinator.turncap",
            "-\t1\tcom.shyam.herdr-projects-update",
            "-\t0\tdev.coordinator.tick",
            "-\t78\tdev.coordinator.lanes",
            "-\t-9\tcom.apple.progressd",
        ])
        self.assertEqual(
            tick_health.job_exit_alarms(listing),
            "\n".join([
                "ALARM: job dev.coordinator.turncap last exit -15",
                "ALARM: job com.shyam.herdr-projects-update last exit 1",
            ]),
        )

    def test_mixed_live_and_stopped_listing(self):
        listing = "\n".join([
            "PID\tStatus\tLabel",
            "65917\t0\tdev.coordinator.dispatch",
            "11836\t-15\tdev.coordinator.turncap",
            "-\t1\tcom.shyam.herdr-projects-update",
            "0\t-15\tdev.coordinator.turncap",
        ])
        self.assertEqual(
            tick_health.job_exit_alarms(listing),
            "\n".join([
                "ALARM: job com.shyam.herdr-projects-update last exit 1",
                "ALARM: job dev.coordinator.turncap last exit -15",
            ]),
        )


if __name__ == "__main__":
    unittest.main()
