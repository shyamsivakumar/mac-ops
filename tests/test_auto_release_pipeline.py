from importlib import import_module

AutoReleasePipelineTests = import_module("evidence.MO-1912.auto_release_proof").AutoReleasePipelineTests

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_ROOT = Path(__file__).resolve().parents[1]
for _sub in ("coordinator/bin", "coordinator/overnight"):
    _p = str(_ROOT / _sub)
    if _p not in sys.path:
        sys.path.insert(0, _p)

import auto_release as ar
import journal
import lane_driver

_H0 = "0" * 40
_H1 = "a" * 40
_H2 = "b" * 40
_H3 = "c" * 40


class AutoReleaseHardeningAndWiringTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = mock.patch.dict(os.environ, {
            "COORD_JOURNAL_DIR": self.tmp.name,
            "AUTO_RELEASE": "",
            "AUTO_RELEASE_HEALTH_URL": "",
            "DISCORD_BOT_TOKEN": "",
        })
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_f1_recovery_retries_durable_state_start_confirm_and_per_dest_dedup(self):
        head = _H1
        rows = [dict(event="auto_release_started", repo=ar.REPO, head=head)]
        dms, issues = [], []

        def emit(event, part, **data):
            rows.append(dict(event=event, **data))
            return {"event": event}

        # Retry 1: DM fails, #313 succeeds. Retry 2: ONLY DM retries (no duplicate #313). Retry 3: neither repeats.
        dm_outcomes = iter([(False, "down"), (True, None), (True, None)])
        with mock.patch.object(ar.journal, "journal_dir", return_value=self.tmp.name),                 mock.patch.object(ar.journal, "recent_rows", side_effect=lambda *a, **kw: list(rows)),                 mock.patch.object(ar.journal, "emit", side_effect=emit):
            for _ in range(3):
                result = ar.run(
                    dict(head=head),
                    previous_sha=_H2,
                    is_enabled=lambda: True,
                    runner=lambda s, c: (issues.append(s) or True) if s == "report_issue" else True,
                    dm_sender=lambda line: (dms.append(line) or next(dm_outcomes)),
                )
                self.assertEqual((result["failed_stage"], result["stages"]), ("blocked_unrecovered", []))
        self.assertEqual((len(dms), len(issues)), (2, 1))

        # Start journal write failure fails closed BEFORE deploy.
        real_emit = journal.emit
        def fail_start(ev, actor, **kw):
            return None if ev == "auto_release_started" else real_emit(ev, actor, **kw)
        with mock.patch.object(ar.journal, "emit", side_effect=fail_start):
            failed_start = ar.run(dict(head=_H3), previous_sha=_H2, is_enabled=lambda: True,
                                  runner=lambda *a: True, dm_sender=lambda _: (True, None))
        self.assertEqual((failed_start["status"], failed_start["failed_stage"]), ("failed", "start_journal_failed"))
        self.assertNotIn("deploy", [s for s, _ in failed_start["stages"]])

        # Standalone rollback_failed establishes block; durable state retains block even if recent_rows() rolls over.
        rb_fail = ar.run(dict(head=head), previous_sha=_H2, is_enabled=lambda: True,
                         runner=lambda s, c: s not in ("canary", "rollback"), dm_sender=lambda _: (True, None))
        self.assertEqual(rb_fail["status"], "rollback_failed")
        with mock.patch.object(ar.journal, "recent_rows", return_value=[]):
            after_rollover = ar.run(dict(head=_H3), previous_sha=_H2, is_enabled=lambda: True,
                                    runner=lambda *a: True, dm_sender=lambda _: (True, None))
        self.assertEqual((after_rollover["status"], after_rollover["failed_stage"]), ("failed", "blocked_unrecovered"))

        # Standalone rollback_failed row in journal (no start row) also blocks.
        with mock.patch.object(ar, "_load_state", return_value={}),                 mock.patch.object(ar.journal, "recent_rows", return_value=[{"event": "auto_release", "repo": ar.REPO, "head": head, "data": {"status": "rollback_failed"}}]):
            standalone = ar.run(dict(head=_H3), previous_sha=_H2, is_enabled=lambda: True,
                                runner=lambda *a: True, dm_sender=lambda _: (True, None))
        self.assertEqual(standalone["failed_stage"], "blocked_unrecovered")

        # Verified recovery clears unrecovered state.
        journal.emit("auto_release", "auto_release", repo=ar.REPO, head=head, status="rolled_back")
        recovered = ar.run(dict(head=_H3), previous_sha=_H2, is_enabled=lambda: True,
                           runner=lambda *a: True, dm_sender=lambda _: (True, None))
        self.assertEqual(recovered["status"], "passed")

    def test_f2_full_sha_only_and_pre_deploy_reread_catches_mid_gate_drift(self):
        serving = _H3
        calls = {}

        def runner(stage, cmd):
            calls[stage] = cmd
            return stage != "canary"

        res = ar.run(
            dict(head=_H1),
            previous_sha=_H2,
            is_enabled=lambda: True,
            health_reader=lambda: ({"sourceSha": serving}, {"live": False}),
            runner=runner,
            dm_sender=lambda line: (True, None),
        )
        self.assertEqual((res["status"], res["failed_stage"], res["rolled_back"], res["previous_sha"]),
                         ("rolled_back", "canary", True, serving))
        self.assertIn(serving, calls["rollback"])

        # Abbreviated SHAs (even matching previous_sha prefix), serving==head, and missing sourceSha all fail closed.
        for bad_health in (
            ({"sourceSha": _H1}, {"live": False}),
            ({"sourceSha": _H2[:8]}, {"live": False}),
            ({"sourceSha": _H3[:8]}, {"live": False}),
            ({"sourceSha": ""}, {"live": False}),
            ({}, {"live": False}),
        ):
            bad_calls = []
            bad = ar.run(
                dict(head=_H1),
                previous_sha=_H2,
                is_enabled=lambda: True,
                health_reader=lambda bh=bad_health: bh,
                runner=lambda s, c, bc=bad_calls: (bc.append(s) or True),
                dm_sender=lambda _: (True, None),
            )
            self.assertEqual((bad["status"], bad["failed_stage"], bad["stages"]), ("failed", "preflight", []))
            self.assertNotIn("deploy", bad_calls)
        self.assertFalse(ar._watch(_H2, 0, None, health_reader=lambda: ({"sourceSha": _H2[:8]}, {"live": False}), sleep=lambda _: None))

        # Serving SHA changing from H0 -> H3 during gates is refreshed before deploy so rollback targets H3.
        reads = iter([
            ({"sourceSha": _H0}, {"live": False}),
            ({"sourceSha": _H3}, {"live": False}),
            ({"sourceSha": _H3}, {"live": False}),
        ])
        drift_calls = {}
        with mock.patch.object(ar, "_read_health", side_effect=lambda url: next(reads)):
            drifted = ar.run(
                dict(head=_H1),
                previous_sha=_H0,
                health_url="https://alpha-trader.example",
                is_enabled=lambda: True,
                runner=lambda s, c: (drift_calls.__setitem__(s, c) or (s != "canary")),
                dm_sender=lambda _: (True, None),
            )
        self.assertEqual((drifted["status"], drifted["previous_sha"], drifted["rolled_back"]), ("rolled_back", _H3, True))
        self.assertIn(_H3, drift_calls["rollback"])

    def test_two_merges_4m_apart_drain_without_third_callback_and_retry_transient_preflight(self):
        clock = [1000.0]
        spawned = []
        r1 = ar.record_and_schedule(ar.REPO, 761, _H1, merged_at=1000.0, landed_base="main", spawner=spawned.append)
        self.assertEqual(r1["status"], "scheduled")
        self.assertEqual(len(spawned), 1)

        def fake_sleep(secs):
            # Merge #2 lands at minute 4 while drain worker is sleeping; no third callback ever arrives.
            ar.record_and_schedule(ar.REPO, 763, _H2, merged_at=1240.0, landed_base="main", spawner=spawned.append)
            clock[0] += secs

        # First drain attempt hits transient preflight_live failure; second succeeds once health recovers.
        health_up = [False]
        def hr():
            return ({"sourceSha": _H0}, {"live": False}) if health_up[0] else (None, None)

        first = ar.drain_due(wait=True, now_fn=lambda: clock[0], sleep=fake_sleep,
                             health_reader=hr, runner=lambda s, c: True, dm_sender=lambda _: (True, None))
        self.assertEqual(len(first), 1)
        self.assertEqual((first[0]["status"], first[0]["failed_stage"], first[0]["head"], first[0]["prs"]),
                         ("failed", "preflight_live", _H2, [761, 763]))

        health_up[0] = True
        second = ar.drain_due(wait=True, now_fn=lambda: clock[0], sleep=lambda s: None,
                              health_reader=hr, runner=lambda s, c: True, dm_sender=lambda _: (True, None))
        self.assertEqual(len(second), 1)
        self.assertEqual((second[0]["status"], second[0]["head"], second[0]["prs"]), ("passed", _H2, [761, 763]))
        self.assertEqual(ar._load_state().get("pending"), [])

        # Bounded preflight retries stop after MAX_PREFLIGHT_RETRIES.
        ar.record_and_schedule(ar.REPO, 764, _H3, merged_at=2000.0, landed_base="main", spawner=spawned.append)
        clock[0] = 2700.0
        for _ in range(ar.MAX_PREFLIGHT_RETRIES):
            out = ar.drain_due(wait=False, now_fn=lambda: clock[0], health_reader=lambda: (None, None),
                               runner=lambda s, c: True, dm_sender=lambda _: (True, None))
            self.assertEqual(len(out), 1)
        self.assertEqual(ar.drain_due(wait=False, now_fn=lambda: clock[0], health_reader=lambda: (None, None),
                                      runner=lambda s, c: True, dm_sender=lambda _: (True, None)), [])

    def test_lane_merge_after_merge_verifies_merge_commit_and_landed_base(self):
        close_calls = []
        scheduled = []

        def fake_run(cmd):
            close_calls.append(cmd)
            if cmd[:3] == ["gh", "pr", "view"]:
                num = cmd[3]
                if num == "761":
                    return json.dumps({"state": "MERGED", "baseRefName": "main", "mergeCommit": {"oid": _H3}, "mergedAt": "2026-12-05T19:40:00Z"})
                if num == "762":
                    return json.dumps({"state": "MERGED", "baseRefName": "feature", "mergeCommit": {"oid": _H2}, "mergedAt": "2026-12-05T19:41:00Z"})
                if num == "763":
                    raise subprocess.TimeoutExpired(cmd, 30)
                return json.dumps({"state": "OPEN", "baseRefName": "main", "mergeCommit": None})
            return "closed"

        def fake_schedule(repo, number, head, **kw):
            scheduled.append((repo, number, head, kw))
            return {"status": "scheduled"}

        buf = io.StringIO()
        with mock.patch.object(lane_driver, "run", side_effect=fake_run),                 mock.patch.object(lane_driver, "DRY", False),                 mock.patch.object(ar, "record_and_schedule", side_effect=fake_schedule),                 contextlib.redirect_stdout(buf):
            lane_driver.after_merge("shyamsivakumar/mac-ops", 10, _H1, "1912", {"threadId": "t1"})
            lane_driver.after_merge(ar.REPO, 761, _H1, "726", {"threadId": "t2"})
            lane_driver.after_merge(ar.REPO, 762, _H1, None, {"threadId": "t3"})
            lane_driver.after_merge(ar.REPO, 763, _H1, "728", {"threadId": "t4"})
            lane_driver.after_merge(ar.REPO, 764, _H1, None, {"threadId": "t5"})
        # Only verified main merge #761 scheduled, using mergeCommit.oid (_H3) instead of PR head (_H1).
        self.assertEqual(scheduled, [
            (ar.REPO, 761, _H3, {"issue": "726", "merged_at": "2026-12-05T19:40:00Z", "landed_base": "main"}),
        ])
        self.assertIn("skipped unverified merge", buf.getvalue())
        self.assertIn("auto-release:shyamsivakumar/alpha-agent#763", buf.getvalue())

        # DRY=True makes no gh pr view call and schedules nothing.
        dry_calls = []
        with mock.patch.object(lane_driver, "run", side_effect=lambda c: dry_calls.append(c) or "closed"),                 mock.patch.object(lane_driver, "DRY", True),                 mock.patch.object(ar, "record_and_schedule", side_effect=fake_schedule):
            lane_driver.after_merge(ar.REPO, 765, _H1, "729", {"threadId": "t6"})
        self.assertEqual(len(dry_calls), 1)
        self.assertEqual(len(scheduled), 1)

    def test_after_merge_skips_non_main_and_live_mode_health_url_env(self):
        now = time.time()
        journal.emit("merged", "lane", repo=ar.REPO, pr=801, head=_H1, base="feature", landed_base="feature", merged_at=now - 700)
        self.assertIsNone(ar.after_merge(ar.REPO, 801, _H1, merged_at=now - 700, now=now, previous_sha=_H0,
                                         runner=lambda s, c: True, dm_sender=lambda _: (True, None)))
        self.assertIsNone(ar.after_merge(ar.REPO, 802, _H1, merged_at=now - 700, now=now, landed_base="feature",
                                         previous_sha=_H0, runner=lambda s, c: True, dm_sender=lambda _: (True, None)))

        batch = ar.plan([{"pr": 763, "head": _H2, "merged_at": 1240}])[0]
        with mock.patch.object(ar, "_exec", return_value=(["gh"], True)):
            unset = ar.run(batch, previous_sha=_H0, dry_run=False, dm_sender=lambda _: (True, None))
        self.assertEqual((unset["status"], unset["failed_stage"]), ("failed", "preflight_live"))

        seen_urls = []
        with mock.patch.dict(os.environ, {"AUTO_RELEASE_HEALTH_URL": "https://alpha-trader.example"}),                 mock.patch.object(ar, "_read_health", side_effect=lambda u: (seen_urls.append(u) or ({"sourceSha": _H0}, {"live": True}))),                 mock.patch.object(ar, "_exec", return_value=(["gh"], True)):
            live = ar.run(batch, previous_sha=_H0, dry_run=False, dm_sender=lambda _: (True, None))
        self.assertEqual(seen_urls, ["https://alpha-trader.example"])
        self.assertEqual((live["status"], live["failed_stage"]), ("failed", "preflight_live"))
