import os
import sys
import unittest
from datetime import datetime
from unittest.mock import patch

from coordinator.bin import learner
from tests import BIN

with patch.object(sys, "path", [str(BIN), *sys.path]):
    import tick_health

NOW = 1_800_000_000 - 1_800_000_000 % learner.TICK + learner.TICK
REPO = "shyamsivakumar/mac-ops"


def row(event, ticket, ts, n, **data):
    return {
        "event": event,
        "repo": REPO,
        "ticket": ticket,
        "ts": ts,
        "row_id": f"r:{n}",
        "data": data,
    }


def refused(ticket, reason, n=1, ts=NOW - 60):
    return row("refused", ticket, ts, n, reason=reason)


class WaitReasonTests(unittest.TestCase):
    def test_each_reason_names_its_target(self):
        cases = [
            (
                "coordinator/config/tickets.json held by ticket:shyamsivakumar/mac-ops#1773:a1 (sh",
                "file_claim",
                "coordinator/config/tickets.json",
                [],
                "shyamsivakumar/mac-ops#1773",
            ),
            (
                "claims: coordinator/bin/route.py::choose,shadow_default held by ticket:shyamsivakumar/ma",
                "function_claim",
                "coordinator/bin/route.py",
                ["choose", "shadow_default"],
                None,
            ),
            (
                "overlaps #1622 on coupled cell Cards x Dispatch",
                "coupled_cell",
                "coupled cell Cards x Dispatch",
                [],
                "#1622",
            ),
            (
                "overlaps #9 on coordinator/bin/route.py::choose",
                "function_claim",
                "coordinator/bin/route.py",
                ["choose"],
                "#9",
            ),
            (
                "hot file coordinator/bin/coordq is changed by open PR #1831",
                "file_claim",
                "coordinator/bin/coordq",
                [],
                "#1831",
            ),
            (
                "text blockers: shyamsivakumar/mac-ops#1660 is still open",
                "dependency",
                None,
                [],
                "shyamsivakumar/mac-ops#1660",
            ),
            (
                "open pull request #1800 already references this issue",
                "review_queue",
                None,
                [],
                "#1800",
            ),
            (
                "a gate for this head is already recorded",
                "review_queue",
                None,
                [],
                None,
            ),
            (
                "shyamsivakumar/x maxBuilders=2 reached (2 live or queued builders)",
                "load",
                None,
                [],
                None,
            ),
            ("needs exactly one stage label, found 2", "unknown", None, [], None),
        ]
        for text, reason, file, functions, blocker in cases:
            with self.subTest(text=text):
                self.assertEqual(
                    learner.wait_reason(text),
                    {
                        "reason": reason,
                        "file": file,
                        "functions": functions,
                        "blocker": blocker,
                        "text": text,
                    },
                )


class TickTests(unittest.TestCase):
    def test_waits_clear_on_start_and_capacity_is_idle_count(self):
        rows = [
            refused(1, "text blockers: shyamsivakumar/mac-ops#1660 is still open"),
            refused(2, "overlaps #3 on a.py", 2),
            row(
                "start_deferred",
                4,
                NOW - 50,
                3,
                overlaps=[{"ref": 5, "path": "coupled cell A x B"}],
            ),
            refused(6, "shyamsivakumar/x builder admission is busy", 4),
            row("ticket_started", 2, NOW - 30, 5),
            row("builder_capacity", None, NOW - 20, 6, max=6, live=4),
            refused(7, "text blockers: x/y#1 is still open", 7, NOW - learner.TICK),
        ]
        findings = learner.tick(rows, now=NOW)
        summary = learner.summary(findings)
        self.assertEqual(
            summary["waiting"],
            {
                f"{REPO}#1": "dependency",
                f"{REPO}#4": "coupled_cell",
                f"{REPO}#6": "load",
            },
        )
        self.assertEqual((summary["idle"], summary["max"], summary["live"]), (2, 6, 4))
        idle = next(f for f in findings if f["query"] == "idle_capacity")
        self.assertEqual(
            (idle["frees"], idle["lever"], idle["evidence"]),
            ([f"{REPO}#6"], "Start 2 more builders", ["r:6"]),
        )

    def test_drive_pr_refusal_is_not_a_wait(self):
        pr = {"event": "refused", "repo": REPO, "pr": 9, "ts": NOW - 5, "row_id": "d:1",
              "data": {"reason": "nothing queued"}}
        self.assertEqual(learner.tick([pr], now=NOW), [])
        pr["actor"] = "coordq"
        self.assertEqual(len(learner.tick([pr], now=NOW)), 1)

    def test_capacity_unknown_without_row(self):
        findings = learner.tick([refused(1, "weird")], now=NOW)
        self.assertEqual([f["query"] for f in findings], ["wait"])
        self.assertIsNone(learner.summary(findings)["idle"])

    def test_replay_yields_one_tick_per_boundary(self):
        ticks = learner.replay(
            [refused(1, "weird", ts=NOW + 100)], NOW - 1, NOW + 2 * learner.TICK
        )
        self.assertEqual(
            [(b, len(found)) for b, found in ticks],
            [(NOW, 0), (NOW + learner.TICK, 1), (NOW + 2 * learner.TICK, 0)],
        )


class DriveAndRecordTests(unittest.TestCase):
    def test_governor_line_becomes_capacity_row(self):
        at = datetime.fromtimestamp(NOW)
        lines = [
            f"=== {at:%H:%M:%S}",
            "load 35 > 14 cores: starting up to 6 live builders; 4 live",
        ]
        rows = tick_health.drive_refusals(lines, captured_at=NOW + 10, cutoff=NOW - 600)
        self.assertEqual(
            [(r["event"], r["data"]) for r in rows],
            [("builder_capacity", {"max": 6, "live": 4})],
        )
        self.assertTrue(rows[0]["row_id"].startswith("drive.log:"))

    def test_record_emits_once_per_boundary(self):
        with (
            patch.object(tick_health.journal, "emit") as emit,
            patch.dict(os.environ, {"COORD_LEARNER": "on"}),
        ):
            tick_health.learner_record([], NOW + 5)
            self.assertEqual(emit.call_args.kwargs["boundary"], NOW)
            emit.reset_mock()
            tick_health.learner_record(
                [{"event": "learner_tick", "data": {"boundary": NOW}}], NOW + 90
            )
            emit.assert_not_called()

    def test_record_off_flag_skips(self):
        with (
            patch.object(tick_health.journal, "emit") as emit,
            patch.dict(os.environ, {"COORD_LEARNER": "off"}),
        ):
            tick_health.learner_record([], NOW)
            emit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
