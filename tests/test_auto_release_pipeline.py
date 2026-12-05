from importlib import import_module

AutoReleasePipelineTests = import_module("evidence.MO-1912.auto_release_proof").AutoReleasePipelineTests
import contextlib
import io
import os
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

    def test_f1_two_retries_remain_blocked_and_report_once(self):
        head = _H1
        rows = [dict(event="auto_release_started", repo=ar.REPO, head=head)]
        dms = []

        def emit(event, part, **data):
            rows.append(dict(event=event, **data))

        with mock.patch.object(ar.journal, "journal_dir", return_value=self.tmp.name),                 mock.patch.object(ar.journal, "recent_rows", side_effect=lambda *a, **kw: list(rows)),                 mock.patch.object(ar.journal, "emit", side_effect=emit):
            for _ in range(2):
                result = ar.run(
                    dict(head=head),
                    previous_sha=_H2,
                    is_enabled=lambda: True,
                    runner=lambda *args: True,
                    dm_sender=lambda line: (dms.append(line) or True, None),
                )
                self.assertEqual(result["failed_stage"], "blocked_unrecovered")
                self.assertEqual(result["stages"], [])
        self.assertEqual(len(dms), 1)

        # Real journal path: disabled run, prior gate_failed, and rollback_failed never clear unrecovered state.
        journal.emit("auto_release", "auto_release", repo=ar.REPO, head=head, status="gate_failed")
        journal.emit("auto_release_started", "auto_release", repo=ar.REPO, head=head, previous_sha=_H2, phase="deploy")
        skipped = ar.run(dict(head=head), previous_sha=_H2, is_enabled=lambda: False, runner=lambda *a: True)
        self.assertEqual((skipped["status"], skipped["failed_stage"]), ("skipped", "disabled"))
        for _ in range(2):
            blocked = ar.run(dict(head=head), previous_sha=_H2, is_enabled=lambda: True,
                             runner=lambda *a: True, dm_sender=lambda _: (True, None))
            self.assertEqual((blocked["status"], blocked["failed_stage"]), ("failed", "blocked_unrecovered"))
        journal.emit("auto_release", "auto_release", repo=ar.REPO, head=head, status="rollback_failed")
        still_blocked = ar.run(dict(head=head), previous_sha=_H2, is_enabled=lambda: True,
                               runner=lambda *a: True, dm_sender=lambda _: (True, None))
        self.assertEqual(still_blocked["failed_stage"], "blocked_unrecovered")
        journal.emit("auto_release", "auto_release", repo=ar.REPO, head=head, status="rolled_back")
        recovered = ar.run(dict(head=_H3), previous_sha=_H2, is_enabled=lambda: True,
                           runner=lambda *a: True, dm_sender=lambda _: (True, None))
        self.assertEqual(recovered["status"], "passed")

    def test_f2_stale_previous_sha_uses_observed_serving_sha_and_blocks_invalid_serving(self):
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
        self.assertIn("deploy", calls)
        self.assertIn(serving, calls["rollback"])

        # Already serving head, mismatched short SHA, or missing sourceSha all fail closed before deploy.
        for bad_health in (
            ({"sourceSha": _H1}, {"live": False}),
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

        # Matching short SHA confirms caller previous_sha.
        ok = ar.run(
            dict(head=_H1),
            previous_sha=_H2,
            is_enabled=lambda: True,
            health_reader=lambda: ({"sourceSha": _H2[:8]}, {"live": False}),
            runner=lambda s, c: s != "canary",
            dm_sender=lambda _: (True, None),
        )
        self.assertEqual((ok["status"], ok["previous_sha"]), ("rolled_back", _H2))

    def test_after_merge_skips_non_main_landed_base_and_ignores_blocked_or_skipped(self):
        now = time.time()
        journal.emit("merged", "lane", repo=ar.REPO, pr=801, head=_H1, base="feature", landed_base="feature", merged_at=now - 700)
        res = ar.after_merge(ar.REPO, 801, _H1, merged_at=now - 700, now=now, previous_sha=_H0,
                             runner=lambda s, c: True, dm_sender=lambda _: (True, None))
        self.assertIsNone(res)

        journal.emit("auto_release_skipped", "auto_release", repo=ar.REPO, head=_H2, status="skipped", failed_stage="disabled")
        journal.emit("auto_release_blocked", "auto_release", repo=ar.REPO, head=_H2, status="failed", failed_stage="blocked_unrecovered")
        ran = ar.after_merge(ar.REPO, 802, _H2, merged_at=now - 700, now=now, previous_sha=_H0,
                             runner=lambda s, c: True, dm_sender=lambda _: (True, None))
        self.assertEqual((ran["status"], ran["head"]), ("passed", _H2))

    def test_lane_merge_after_merge_wires_alpha_agent_and_skips_other_repos(self):
        close_calls = []
        release_calls = []

        def fake_run(cmd):
            close_calls.append(cmd)
            return "closed"

        def fake_after_merge(repo, number, head, **kw):
            release_calls.append((repo, number, head, kw))
            return {"status": "queued"}

        with mock.patch.object(lane_driver, "run", side_effect=fake_run),                 mock.patch.object(lane_driver, "DRY", False),                 mock.patch.object(ar, "after_merge", side_effect=fake_after_merge):
            lane_driver.after_merge("shyamsivakumar/mac-ops", 10, _H1, "1912", {"threadId": "t1"})
            lane_driver.after_merge(ar.REPO, 761, _H1, "726", {"threadId": "t2"})
            lane_driver.after_merge(ar.REPO, 762, _H2, None, {"threadId": "t3"})
        self.assertEqual(len(close_calls), 2)
        self.assertEqual(release_calls, [
            (ar.REPO, 761, _H1, {"issue": "726", "dry_run": False}),
            (ar.REPO, 762, _H2, {"issue": None, "dry_run": False}),
        ])

        # DRY=True forwards dry_run=True; ValueError/OSError is logged without breaking close_after_merge.
        buf = io.StringIO()
        with mock.patch.object(lane_driver, "run", return_value="closed"),                 mock.patch.object(lane_driver, "DRY", True),                 mock.patch.object(ar, "after_merge", side_effect=ValueError("invalid sha")),                 contextlib.redirect_stdout(buf):
            lane_driver.after_merge(ar.REPO, 763, "bad-sha", "727", {"threadId": "t4"})
        self.assertIn("auto-release:shyamsivakumar/alpha-agent#763: invalid sha", buf.getvalue())

    def test_live_mode_uses_health_url_env_and_fails_closed_when_unset(self):
        batch = ar.plan([{"pr": 763, "head": _H2, "merged_at": 1240}])[0]
        with mock.patch.object(ar, "_exec", return_value=(["gh"], True)):
            unset = ar.run(batch, previous_sha=_H0, dry_run=False, dm_sender=lambda _: (True, None))
        self.assertEqual((unset["status"], unset["failed_stage"]), ("failed", "preflight_live"))

        seen_urls = []

        def fake_read(url):
            seen_urls.append(url)
            return ({"sourceSha": _H0}, {"live": True})

        with mock.patch.dict(os.environ, {"AUTO_RELEASE_HEALTH_URL": "https://alpha-trader.example"}),                 mock.patch.object(ar, "_read_health", side_effect=fake_read),                 mock.patch.object(ar, "_exec", return_value=(["gh"], True)):
            live = ar.run(batch, previous_sha=_H0, dry_run=False, dm_sender=lambda _: (True, None))
        self.assertEqual(seen_urls, ["https://alpha-trader.example"])
        self.assertEqual((live["status"], live["failed_stage"]), ("failed", "preflight_live"))

        # Offline runner tests ignore host AUTO_RELEASE_HEALTH_URL.
        with mock.patch.dict(os.environ, {"AUTO_RELEASE_HEALTH_URL": "https://alpha-trader.example"}):
            ok = ar.run(batch, previous_sha=_H0, runner=lambda s, c: True, dm_sender=lambda _: (True, None))
        self.assertEqual(ok["status"], "passed")
import json as _json
import subprocess as _subprocess


class AutoReleaseDrainAndHardeningTests(unittest.TestCase):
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

    def test_lane_two_merges_4m_apart_drain_once_on_second_merge_commit_with_no_third_callback(self):
        clock = [1000.0]
        spawned = []
        pr1_head, pr2_head = "1" * 40, "2" * 40
        pr_views = {
            "761": _json.dumps({"state": "MERGED", "baseRefName": "main", "mergeCommit": {"oid": _H1}, "mergedAt": "1970-01-01T00:16:40Z"}),
            "763": _json.dumps({"state": "MERGED", "baseRefName": "main", "mergeCommit": {"oid": _H2}, "mergedAt": "1970-01-01T00:20:40Z"}),
        }

        def fake_gh(cmd, *args, **kw):
            if cmd[:3] == ["gh", "pr", "view"]:
                return mock.Mock(returncode=0, stdout=pr_views[cmd[3]], stderr="")
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch.object(lane_driver, "run", return_value="closed"),                 mock.patch.object(lane_driver, "DRY", False),                 mock.patch.object(ar.subprocess, "run", side_effect=fake_gh),                 mock.patch.object(ar.subprocess, "Popen", side_effect=lambda cmd, **kw: spawned.append(cmd)):
            lane_driver.after_merge(ar.REPO, 761, pr1_head, "726", {"threadId": "t1"})
            self.assertEqual(len(spawned), 1)
            self.assertIn("--drain", spawned[0])

            def fake_sleep(secs):
                # Second merge lands 4 minutes later through the lane hook; no third callback ever fires.
                lane_driver.after_merge(ar.REPO, 763, pr2_head, "727", {"threadId": "t2"})
                clock[0] += secs

            releases = ar.drain_due(
                wait=True,
                now_fn=lambda: clock[0],
                sleep=fake_sleep,
                previous_sha=_H0,
                runner=lambda s, c: True,
                dm_sender=lambda _: (True, None),
            )
        self.assertEqual(len(releases), 1)
        self.assertEqual((releases[0]["status"], releases[0]["head"], releases[0]["prs"]), ("passed", _H2, [761, 763]))
        self.assertEqual(ar._load_state().get("pending"), [])

    def test_lane_refuses_unverified_or_non_main_merge_and_isolates_subprocess_errors(self):
        spawned = []
        views = iter([
            mock.Mock(returncode=0, stdout=_json.dumps({"state": "MERGED", "baseRefName": "feature", "mergeCommit": {"oid": _H2}}), stderr=""),
            mock.Mock(returncode=0, stdout=_json.dumps({"state": "OPEN", "baseRefName": "main", "mergeCommit": None}), stderr=""),
            _subprocess.TimeoutExpired(["gh"], 30),
        ])

        def fake_gh(cmd, *args, **kw):
            nxt = next(views)
            if isinstance(nxt, BaseException):
                raise nxt
            return nxt

        with mock.patch.object(lane_driver, "run", return_value="closed"),                 mock.patch.object(lane_driver, "DRY", False),                 mock.patch.object(ar.subprocess, "run", side_effect=fake_gh),                 mock.patch.object(ar.subprocess, "Popen", side_effect=lambda cmd, **kw: spawned.append(cmd)):
            for num in (771, 772, 773):
                lane_driver.after_merge(ar.REPO, num, _H1, str(num), {"threadId": f"t{num}"})
        self.assertEqual(spawned, [])
        self.assertEqual(ar._load_state().get("pending") or [], [])

    def test_start_confirm_durable_rollover_standalone_rollback_failed_and_per_dest_dedup(self):
        # 1) Start journal failure aborts BEFORE deploy.
        real_emit = journal.emit
        with mock.patch.object(ar.journal, "emit", side_effect=lambda ev, a, **kw: None if ev == "auto_release_started" else real_emit(ev, a, **kw)):
            res = ar.run(dict(head=_H1), previous_sha=_H0, is_enabled=lambda: True,
                         runner=lambda *a: True, dm_sender=lambda _: (True, None))
        self.assertEqual((res["status"], res["failed_stage"]), ("failed", "start_journal_failed"))
        self.assertNotIn("deploy", [s for s, _ in res["stages"]])

        # 2) rollback_failed persists unrecovered state across 2-month recent_rows() rollover.
        rb_fail = ar.run(dict(head=_H1), previous_sha=_H0, is_enabled=lambda: True,
                         runner=lambda s, c: s not in ("canary", "rollback"), dm_sender=lambda _: (True, None))
        self.assertEqual(rb_fail["status"], "rollback_failed")
        with mock.patch.object(ar.journal, "recent_rows", return_value=[]):
            blocked = ar.run(dict(head=_H2), previous_sha=_H0, is_enabled=lambda: True,
                             runner=lambda *a: True, dm_sender=lambda _: (True, None))
        self.assertEqual((blocked["status"], blocked["failed_stage"]), ("failed", "blocked_unrecovered"))

        # 3) Per-destination dedup retries only failed DM without duplicating #313 comment.
        rows = [dict(event="auto_release_started", repo=ar.REPO, head=_H3)]
        dms, issues = [], []
        dm_seq = iter([(False, "down"), (True, None), (True, None)])
        with mock.patch.object(ar, "_load_state", return_value={}),                 mock.patch.object(ar.journal, "recent_rows", side_effect=lambda *a, **kw: list(rows)),                 mock.patch.object(ar.journal, "emit", side_effect=lambda ev, p, **d: rows.append(dict(event=ev, **d)) or {"event": ev}):
            for _ in range(3):
                r = ar.run(dict(head=_H3), previous_sha=_H0, is_enabled=lambda: True,
                           runner=lambda s, c: (issues.append(s) or True) if s == "report_issue" else True,
                           dm_sender=lambda line: (dms.append(line) or next(dm_seq)))
                self.assertEqual(r["failed_stage"], "blocked_unrecovered")
        self.assertEqual((len(dms), len(issues)), (2, 1))

    def test_pre_deploy_health_reread_and_transient_preflight_bounded_retries(self):
        # Serving SHA drifting from H0 -> H3 during gates refreshes rollback target to H3 before deploy.
        reads = iter([
            ({"sourceSha": _H0}, {"live": False}),
            ({"sourceSha": _H3}, {"live": False}),
            ({"sourceSha": _H3}, {"live": False}),
        ])
        calls = {}
        with mock.patch.object(ar, "_read_health", side_effect=lambda url: next(reads)):
            drifted = ar.run(
                dict(head=_H1),
                previous_sha=_H0,
                health_url="https://alpha-trader.example",
                is_enabled=lambda: True,
                runner=lambda s, c: (calls.__setitem__(s, c) or (s != "canary")),
                dm_sender=lambda _: (True, None),
            )
        self.assertEqual((drifted["status"], drifted["previous_sha"], drifted["rolled_back"]), ("rolled_back", _H3, True))
        self.assertIn(_H3, calls["rollback"])

        # Transient preflight_live failure is retryable once health recovers, and bounded at MAX_PREFLIGHT_RETRIES.
        ar._mutate_state(lambda s: s.__setitem__("pending", [{"repo": ar.REPO, "branch": "main", "head": _H2, "pr": 780, "merged_at": 1000.0}]))
        r1 = ar.drain_due(wait=False, now_fn=lambda: 1700.0, health_reader=lambda: (None, None),
                          runner=lambda s, c: True, dm_sender=lambda _: (True, None))
        self.assertEqual((len(r1), r1[0]["failed_stage"]), (1, "preflight_live"))
        r2 = ar.drain_due(wait=False, now_fn=lambda: 1700.0, health_reader=lambda: ({"sourceSha": _H0}, {"live": False}),
                          runner=lambda s, c: True, dm_sender=lambda _: (True, None))
        self.assertEqual((len(r2), r2[0]["status"]), (1, "passed"))

        ar._mutate_state(lambda s: s.__setitem__("pending", [{"repo": ar.REPO, "branch": "main", "head": _H3, "pr": 781, "merged_at": 2000.0}]))
        for _ in range(ar.MAX_PREFLIGHT_RETRIES):
            out = ar.drain_due(wait=False, now_fn=lambda: 2700.0, health_reader=lambda: (None, None),
                               runner=lambda s, c: True, dm_sender=lambda _: (True, None))
            self.assertEqual(len(out), 1)
        self.assertEqual(ar.drain_due(wait=False, now_fn=lambda: 2700.0, health_reader=lambda: (None, None),
                                      runner=lambda s, c: True, dm_sender=lambda _: (True, None)), [])


class AutoReleaseDrainRetryDryAndSingleOwnerTests(unittest.TestCase):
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

    def test_f1_final_batch_retries_transient_preflight_and_caps_attempts(self):
        entry = dict(repo=ar.REPO, branch="main", head=_H1, pr=1, merged_at=1)
        slept = []
        with mock.patch.object(ar, "enabled", return_value=True),              mock.patch.object(ar, "_journal_state", return_value=(set(), set(), [], None)),              mock.patch.object(ar, "run", side_effect=[dict(status="failed", failed_stage="preflight_live"), dict(status="passed")]) as run:
            ar._mutate_state(lambda s: s.update(pending=[entry]))
            res = ar.drain_due(now_fn=lambda: 2000, sleep=slept.append)
            self.assertEqual(run.call_count, 2)
        self.assertEqual(len(slept), 1)
        self.assertEqual([r["status"] for r in res], ["failed", "passed"])
        self.assertEqual(ar._load_state().get("pending"), [])

        # Permanent preflight failure stops at MAX_PREFLIGHT_RETRIES even if _journal_state is empty.
        ar._mutate_state(lambda s: s.update(pending=[dict(repo=ar.REPO, branch="main", head=_H2, pr=2, merged_at=1)]))
        with mock.patch.object(ar, "enabled", return_value=True),              mock.patch.object(ar, "_journal_state", return_value=(set(), set(), [], None)),              mock.patch.object(ar, "run", return_value=dict(status="failed", failed_stage="preflight_live")) as run_perm:
            ar.drain_due(now_fn=lambda: 2000, sleep=lambda _: None)
            self.assertEqual(run_perm.call_count, ar.MAX_PREFLIGHT_RETRIES)

        # Mid-wait disable during retry backoff halts further drain attempts.
        ar._mutate_state(lambda s: s.update(pending=[dict(repo=ar.REPO, branch="main", head=_H3, pr=3, merged_at=1)]))
        toggles = iter([True, True, False])
        with mock.patch.object(ar, "enabled", side_effect=lambda: next(toggles)),              mock.patch.object(ar, "_journal_state", return_value=(set(), set(), [], None)),              mock.patch.object(ar, "run", return_value=dict(status="failed", failed_stage="preflight_live")) as run_off:
            ar.drain_due(now_fn=lambda: 2000, sleep=lambda _: None)
            self.assertEqual(run_off.call_count, 1)

        # CLI --drain exits 0 when a batch recovers after transient preflight retry.
        with mock.patch.object(ar, "drain_due", return_value=[
            dict(head=_H1, status="failed", failed_stage="preflight_live"),
            dict(head=_H1, status="passed", failed_stage=None),
        ]):
            self.assertEqual(ar.main(["--drain"]), 0)

    def test_f2_cli_drain_dry_run_is_side_effect_free_and_rejects_conflicting_flags(self):
        with mock.patch.object(ar, "drain_due", return_value=[]) as drain:
            try:
                ar.main(["--drain", "--dry-run"])
            except SystemExit:
                pass
            self.assertFalse(drain.called and not drain.call_args.kwargs.get("dry_run"))

        # End-to-end --drain --dry-run previews due batches without modifying pending, journal, or locks.
        entries = [
            {"repo": ar.REPO, "branch": "main", "head": _H1, "pr": 761, "merged_at": 1000.0},
            {"repo": ar.REPO, "branch": "main", "head": _H2, "pr": 763, "merged_at": 1240.0},
            {"repo": ar.REPO, "branch": "main", "head": _H3, "pr": 765, "merged_at": 1950.0},
        ]
        ar._mutate_state(lambda s: s.update(pending=entries))
        before_state = (Path(self.tmp.name) / "auto-release-state.json").read_text(encoding="utf-8")
        buf = io.StringIO()
        with mock.patch.object(ar.time, "time", return_value=2000.0), contextlib.redirect_stdout(buf):
            rc = ar.main(["--drain", "--dry-run", "--previous-sha", _H0])
        self.assertEqual(rc, 0)
        self.assertIn(f"head={_H2[:8]} prs=#761,#763", buf.getvalue())
        self.assertNotIn(f"head={_H3[:8]}", buf.getvalue())
        self.assertEqual((Path(self.tmp.name) / "auto-release-state.json").read_text(encoding="utf-8"), before_state)
        self.assertFalse((Path(self.tmp.name) / ".auto-release-drain.lock").exists())
        self.assertEqual(list(journal.recent_rows()), [])

        # Conflicting --drain + --merges prints one stderr line without traceback and exits 1.
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc_bad = ar.main(["--drain", "--merges", "unused.json"])
        self.assertEqual(rc_bad, 1)
        self.assertNotIn("Traceback", err.getvalue())

    def test_f3_journal_is_single_recovery_owner_across_rollover_and_pre_deploy_interruption(self):
        # 1) No unrecovered key is ever written to auto-release-state.json during pass or rollback_failed.
        rb_fail = ar.run(dict(head=_H1), previous_sha=_H0, is_enabled=lambda: True,
                         runner=lambda s, c: s not in ("canary", "rollback"), dm_sender=lambda _: (True, None))
        self.assertEqual(rb_fail["status"], "rollback_failed")
        self.assertNotIn("unrecovered", ar._load_state())

        # 2) Pre-2-month rollover in events-2025-01.jsonl blocks without any state file, then unblocks via journal.
        old_file = Path(self.tmp.name) / "events-2025-01.jsonl"
        old_file.write_text(_json.dumps({"event": "auto_release_started", "repo": ar.REPO, "head": _H2, "ts": 100.0}) + "\n", encoding="utf-8")
        for f in Path(self.tmp.name).glob("events-2026-*.jsonl"):
            f.unlink()
        with mock.patch.object(ar.journal, "recent_rows", return_value=[]):
            blocked = ar.run(dict(head=_H3), previous_sha=_H0, is_enabled=lambda: True,
                             runner=lambda *a: True, dm_sender=lambda _: (True, None))
        self.assertEqual((blocked["status"], blocked["failed_stage"]), ("failed", "blocked_unrecovered"))
        journal.emit("auto_release", "auto_release", repo=ar.REPO, head=_H2, status="rolled_back")
        recovered = ar.run(dict(head=_H3), previous_sha=_H0, is_enabled=lambda: True,
                           runner=lambda *a: True, dm_sender=lambda _: (True, None))
        self.assertEqual(recovered["status"], "passed")
        self.assertNotIn("unrecovered", ar._load_state())

        # 3) Failed start journal write before deploy leaves zero recovery block; retry succeeds deterministically.
        real_emit = journal.emit
        fail_once = iter([True, False])
        def flaky_emit(ev, actor, **kw):
            if ev == "auto_release_started" and next(fail_once, False):
                return None
            return real_emit(ev, actor, **kw)
        with mock.patch.object(ar.journal, "emit", side_effect=flaky_emit):
            first = ar.run(dict(head=_H1), previous_sha=_H0, is_enabled=lambda: True,
                           runner=lambda *a: True, dm_sender=lambda _: (True, None))
            second = ar.run(dict(head=_H1), previous_sha=_H0, is_enabled=lambda: True,
                            runner=lambda *a: True, dm_sender=lambda _: (True, None))
        self.assertEqual((first["status"], first["failed_stage"]), ("failed", "start_journal_failed"))
        self.assertEqual(second["status"], "passed")
        self.assertNotIn("unrecovered", ar._load_state())

        # 4) Unreadable journal file fails closed before deploy instead of bypassing recovery check.
        with mock.patch.object(ar, "_journal_rows", side_effect=OSError("permission denied")):
            unreadable = ar.run(dict(head=_H1), previous_sha=_H0, is_enabled=lambda: True,
                                runner=lambda *a: True, dm_sender=lambda _: (True, None))
        self.assertEqual((unreadable["status"], unreadable["failed_stage"], unreadable["stages"]), ("failed", "journal_unreadable", []))


    def test_self_review_dry_run_config_error_and_empty_merges_flag(self):
        bad_cfg = Path(self.tmp.name) / "bad-tickets.json"
        bad_cfg.write_text("{broken", encoding="utf-8")
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"COORDQ_TICKETS_CONFIG": str(bad_cfg)}),              mock.patch.object(ar.journal, "emit") as emit_spy,              contextlib.redirect_stderr(err):
            rc = ar.main(["--drain", "--dry-run"])
        self.assertEqual(rc, 1)
        self.assertEqual(emit_spy.call_count, 0)
        self.assertNotIn("Traceback", err.getvalue())

        err2 = io.StringIO()
        with contextlib.redirect_stderr(err2):
            rc2 = ar.main(["--drain", "--merges", ""])
        self.assertEqual(rc2, 1)
        self.assertNotIn("Traceback", err2.getvalue())

    def test_self_review_durable_start_short_write_and_fsync_failure_block_deploy(self):
        # 1) Short write (truncated line without newline) aborts before deploy.
        real_emit = journal.emit
        def short_emit(ev, actor, **kw):
            if ev == "auto_release_started":
                ts = time.time()
                jpath = Path(journal.journal_path(ts))
                jpath.parent.mkdir(parents=True, exist_ok=True)
                jpath.write_text('{"event":"auto_release_started","head":"' + _H1[:10], encoding="utf-8")
                return {"v": 1, "ts": ts, "event": ev, "head": _H1}
            return real_emit(ev, actor, **kw)
        with mock.patch.object(ar.journal, "emit", side_effect=short_emit):
            res_short = ar.run(dict(head=_H1), previous_sha=_H0, is_enabled=lambda: True,
                               runner=lambda *a: True, dm_sender=lambda _: (True, None))
        self.assertEqual((res_short["status"], res_short["failed_stage"]), ("failed", "start_journal_failed"))
        self.assertNotIn("deploy", [s for s, _ in res_short["stages"]])

        # 2) os.fsync failure aborts before deploy.
        with mock.patch.object(ar.os, "fsync", side_effect=OSError("EIO")):
            res_sync = ar.run(dict(head=_H1), previous_sha=_H0, is_enabled=lambda: True,
                              runner=lambda *a: True, dm_sender=lambda _: (True, None))
        self.assertEqual((res_sync["status"], res_sync["failed_stage"]), ("failed", "start_journal_failed"))
        self.assertNotIn("deploy", [s for s, _ in res_sync["stages"]])

    def test_self_review_reconcile_pre_deploy_kill_terminal_append_failure_and_clock_step(self):
        # 1) Killed after auto_release_started succeeded and before deploy ran.
        ar._mutate_state(lambda s: s.update(pending=[{"repo": ar.REPO, "branch": "main", "head": _H1, "pr": 11, "merged_at": 100.0}]))
        self.assertIsNotNone(ar._emit_durable("auto_release_started", repo=ar.REPO, head=_H1, previous_sha=_H0, phase="deploy"))
        blocked = ar.run(dict(head=_H1), previous_sha=_H0, is_enabled=lambda: True,
                         runner=lambda *a: True, dm_sender=lambda _: (True, None))
        self.assertEqual(blocked["failed_stage"], "blocked_unrecovered")

        # Reconcile fails closed when deploy active, live=True, or serving SHA mismatches.
        self.assertEqual(ar.reconcile(health_reader=lambda: ({"sourceSha": _H0}, {"live": False}), deploy_status_reader=lambda: "DEPLOYING")["failed_stage"], "reconcile_deploy_active")
        self.assertEqual(ar.reconcile(health_reader=lambda: ({"sourceSha": _H0}, {"live": True}), deploy_status_reader=lambda: "idle")["failed_stage"], "reconcile_health")
        self.assertEqual(ar.reconcile(health_reader=lambda: ({"sourceSha": _H3}, {"live": False}), deploy_status_reader=lambda: "idle")["failed_stage"], "reconcile_mismatch")

        # Dry-run reconcile writes nothing; live reconcile resolves aborted_before_deploy so drain retries H1 cleanly.
        dry = ar.reconcile(health_reader=lambda: ({"sourceSha": _H0}, {"live": False}), deploy_status_reader=lambda: "idle", dry_run=True)
        self.assertEqual((dry["status"], dry["resolved"][0]["outcome"]), ("reconciled", "aborted_before_deploy"))
        self.assertEqual(ar.run(dict(head=_H1), previous_sha=_H0, is_enabled=lambda: True, runner=lambda *a: True, dm_sender=lambda _: (True, None))["failed_stage"], "blocked_unrecovered")
        rec = ar.reconcile(health_reader=lambda: ({"sourceSha": _H0}, {"live": False}), deploy_status_reader=lambda: "idle")
        self.assertEqual((rec["status"], rec["resolved"][0]["outcome"]), ("reconciled", "aborted_before_deploy"))
        drained = ar.drain_due(wait=False, now_fn=lambda: 2000.0, previous_sha=_H0,
                               runner=lambda *a: True, dm_sender=lambda _: (True, None))
        self.assertEqual((len(drained), drained[0]["status"], drained[0]["head"]), (1, "passed", _H1))
        self.assertEqual(ar._load_state().get("pending"), [])

        # 2) Terminal journal append failure after successful deploy blocks retries and reconciles without re-deploying.
        ar._mutate_state(lambda s: s.update(pending=[{"repo": ar.REPO, "branch": "main", "head": _H2, "pr": 12, "merged_at": 100.0}]))
        real_durable = ar._emit_durable
        deploys = []
        with mock.patch.object(ar, "_emit_durable", side_effect=lambda ev, **kw: None if ev == "auto_release" else real_durable(ev, **kw)):
            failed_fin = ar.drain_due(wait=True, now_fn=lambda: 2000.0, sleep=lambda _: None, previous_sha=_H1,
                                      runner=lambda s, c: (deploys.append(s) or True), dm_sender=lambda _: (True, None))
        self.assertEqual((len(failed_fin), failed_fin[0]["status"], failed_fin[0]["failed_stage"], failed_fin[0]["journal_error"]),
                         (1, "failed", "journal_finish_failed", "journal_emit_failed"))
        self.assertEqual(deploys.count("deploy"), 1)
        self.assertEqual(len(ar._load_state().get("pending") or []), 1)
        self.assertEqual(ar.run(dict(head=_H2), previous_sha=_H1, is_enabled=lambda: True, runner=lambda *a: True, dm_sender=lambda _: (True, None))["failed_stage"], "blocked_unrecovered")
        rec2 = ar.reconcile(health_reader=lambda: ({"sourceSha": _H2}, {"live": False}), deploy_status_reader=lambda: False)
        self.assertEqual((rec2["status"], rec2["resolved"][0]["outcome"]), ("reconciled", "passed"))
        after_rec = ar.drain_due(wait=False, now_fn=lambda: 2000.0, runner=lambda s, c: (deploys.append(s) or True), dm_sender=lambda _: (True, None))
        self.assertEqual((after_rec, deploys.count("deploy"), ar._load_state().get("pending")), ([], 1, []))

        # 3) Backward wall-clock step between start and completion still clears recovery state.
        rows = [
            {"event": "auto_release_started", "repo": ar.REPO, "head": _H3, "ts": 2000.0, "data": {"previous_sha": _H2}},
            {"event": "auto_release", "repo": ar.REPO, "head": _H3, "ts": 1000.0, "data": {"status": "passed"}},
        ]
        self.assertEqual(ar._unrecovered(rows)[0], {})
class AutoReleaseReconcileSafetyTests(unittest.TestCase):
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

    def test_f1_cli_reconcile_requires_deployment_evidence_and_rejects_active_or_unknown(self):
        # 1) Exact gate F1 reproducer: CLI refuses recovery when deployment status command fails.
        head, prev = _H1, _H2
        rows = [dict(event="auto_release_started", head=head, previous_sha=prev)]
        err = io.StringIO()
        with mock.patch.object(ar, "_journal_rows", return_value=rows), \
                mock.patch.object(ar, "_read_health", return_value=({"sourceSha": prev}, {"live": False})), \
                mock.patch.object(ar, "_emit_durable") as emit, \
                mock.patch.object(ar.subprocess, "run", side_effect=OSError("status unavailable")), \
                contextlib.redirect_stderr(err):
            self.assertEqual(ar.main(["--reconcile", "--health-url", "https://example.invalid"]), 1)
            emit.assert_not_called()
        self.assertNotIn("Traceback", err.getvalue())

        # 2) Non-zero exit, corrupt JSON, empty list, or any active deployment in list all fail closed.
        for fake_cp in (
            mock.Mock(returncode=1, stdout="", stderr="auth error"),
            mock.Mock(returncode=0, stdout="{broken", stderr=""),
            mock.Mock(returncode=0, stdout="[]", stderr=""),
            mock.Mock(returncode=0, stdout=_json.dumps([{"status": "SUCCESS"}, {"status": "DEPLOYING"}]), stderr=""),
            mock.Mock(returncode=0, stdout=_json.dumps([{"id": "missing-status"}]), stderr=""),
        ):
            with mock.patch.object(ar, "_journal_rows", return_value=rows), \
                    mock.patch.object(ar, "_read_health", return_value=({"sourceSha": prev}, {"live": False})), \
                    mock.patch.object(ar, "_emit_durable") as emit_bad, \
                    mock.patch.object(ar.subprocess, "run", return_value=fake_cp), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(ar.main(["--reconcile", "--health-url", "https://example.invalid"]), 1)
                emit_bad.assert_not_called()

        # 3) Ambiguous or raising injected deploy_status_reader fails closed.
        for bad_state in (None, "", {}, [], {"active": None}, {"active": True}, {"active": False, "status": "BUILDING"}, {"deployments": []}):
            with mock.patch.object(ar, "_journal_rows", return_value=rows), mock.patch.object(ar, "_emit_durable") as emit_st:
                res = ar.reconcile(health_reader=lambda: ({"sourceSha": prev}, {"live": False}), deploy_status_reader=lambda s=bad_state: s)
                self.assertEqual(res["failed_stage"], "reconcile_deploy_active")
                emit_st.assert_not_called()
        with mock.patch.object(ar, "_journal_rows", return_value=rows), mock.patch.object(ar, "_emit_durable") as emit_exc:
            res_exc = ar.reconcile(health_reader=lambda: ({"sourceSha": prev}, {"live": False}),
                                   deploy_status_reader=lambda: (_ for _ in ()).throw(OSError("boom")))
            self.assertEqual(res_exc["failed_stage"], "reconcile_deploy_active")
            emit_exc.assert_not_called()

        # 4) All-terminal Railway deployment list allows CLI --reconcile to resolve aborted_before_deploy.
        seen_cmds = []
        ok_cp = mock.Mock(returncode=0, stdout=_json.dumps([{"status": "SUCCESS"}, {"status": "FAILED"}]), stderr="")
        with mock.patch.object(ar, "_journal_rows", return_value=rows), \
                mock.patch.object(ar, "_read_health", return_value=({"sourceSha": prev}, {"live": False})), \
                mock.patch.object(ar, "_emit_durable", return_value={"event": "auto_release_reconciled"}) as emit_ok, \
                mock.patch.object(ar.subprocess, "run", side_effect=lambda cmd, **kw: (seen_cmds.append(cmd) or ok_cp)):
            self.assertEqual(ar.main(["--reconcile", "--health-url", "https://example.invalid"]), 0)
        self.assertEqual(seen_cmds, [list(ar.RW_STATUS_CMD)])
        self.assertEqual(emit_ok.call_args.kwargs["outcome"], "aborted_before_deploy")

        # 5) Command allowlist still rejects non-allowlisted Railway commands; held .auto-release.lock blocks reconcile.
        self.assertEqual(ar._check_cmd(ar.RW_STATUS_CMD), list(ar.RW_STATUS_CMD))
        for bad_cmd in (
            ["railway", "deployment", "up", "--project", ar.PROJECT],
            ["railway", "deployment", "list", "--project", "other", "--environment", ar.ENV_ID, "--service", ar.SERVICE, "--limit", "5", "--json"],
        ):
            with self.assertRaises(ValueError):
                ar._check_cmd(bad_cmd)
        import fcntl as _fcntl
        lock_path = Path(self.tmp.name) / ".auto-release.lock"
        with open(lock_path, "w") as held:
            _fcntl.flock(held, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
            with mock.patch.object(ar, "_journal_rows", return_value=rows), mock.patch.object(ar, "_emit_durable") as emit_lk:
                locked = ar.reconcile(health_reader=lambda: ({"sourceSha": prev}, {"live": False}), deploy_status_reader=lambda: "idle")
                self.assertEqual(locked["failed_stage"], "reconcile_deploy_active")
                emit_lk.assert_not_called()

    def test_f2_serving_before_canary_not_completion_and_verify_completes_or_rolls_back(self):
        # 1) Exact gate F2 reproducer: serving head with no completion evidence is never marked passed.
        head = _H1
        rows = [dict(event="auto_release_started", head=head, previous_sha=_H2)]
        with mock.patch.object(ar, "_journal_rows", return_value=rows), mock.patch.object(ar, "_emit_durable") as emit:
            res = ar.reconcile(health_reader=lambda: ({"sourceSha": head}, {"live": False}), deploy_status_reader=lambda: "idle")
            self.assertEqual(res.get("failed_stage"), "reconcile_unverified")
            self.assertFalse(any(call.kwargs.get("outcome") == "passed" for call in emit.call_args_list))

        # Dry-run with --verify also refuses without emitting.
        with mock.patch.object(ar, "_journal_rows", return_value=rows), mock.patch.object(ar, "_emit_durable") as emit_dry:
            dry = ar.reconcile(health_reader=lambda: ({"sourceSha": head}, {"live": False}), deploy_status_reader=lambda: "idle", verify=True, dry_run=True)
            self.assertEqual(dry["failed_stage"], "reconcile_unverified")
            emit_dry.assert_not_called()

        # Prior auto_release_verified is cleared by a newer auto_release_started for the same head.
        stale_rows = [
            dict(event="auto_release_started", head=head, previous_sha=_H2),
            dict(event="auto_release_verified", head=head, previous_sha=_H2),
            dict(event="auto_release_started", head=head, previous_sha=_H2),
        ]
        with mock.patch.object(ar, "_journal_rows", return_value=stale_rows), mock.patch.object(ar, "_emit_durable") as emit_stale:
            stale = ar.reconcile(health_reader=lambda: ({"sourceSha": head}, {"live": False}), deploy_status_reader=lambda: "idle")
            self.assertEqual(stale["failed_stage"], "reconcile_unverified")
            emit_stale.assert_not_called()

        # 2) verify=True runs canary + watch, then certifies passed and unblocks drain without re-deploying.
        ar._mutate_state(lambda s: s.update(pending=[{"repo": ar.REPO, "branch": "main", "head": _H1, "pr": 21, "merged_at": 100.0}]))
        self.assertIsNotNone(ar._emit_durable("auto_release_started", repo=ar.REPO, head=_H1, previous_sha=_H0, phase="deploy"))
        stages = []
        rec_ok = ar.reconcile(
            health_reader=lambda: ({"sourceSha": _H1}, {"live": False}),
            deploy_status_reader=lambda: "idle",
            verify=True,
            watch_seconds=0,
            runner=lambda s, c: (stages.append(s) or True),
        )
        self.assertEqual((rec_ok["status"], rec_ok["resolved"][0]["outcome"], stages), ("reconciled", "passed", ["canary", "watch"]))
        deploys = []
        self.assertEqual(ar.drain_due(wait=False, now_fn=lambda: 2000.0, runner=lambda s, c: (deploys.append(s) or True), dm_sender=lambda _: (True, None)), [])
        self.assertEqual((deploys, ar._load_state().get("pending")), ([], []))

        # 3) verify=True rolls back on failed canary, marks head seen (not last_ok), and clears pending without redeploy.
        ar._mutate_state(lambda s: s.update(pending=[{"repo": ar.REPO, "branch": "main", "head": _H2, "pr": 22, "merged_at": 200.0}]))
        self.assertIsNotNone(ar._emit_durable("auto_release_started", repo=ar.REPO, head=_H2, previous_sha=_H1, phase="deploy"))
        rb_reads = iter([({"sourceSha": _H2}, {"live": False}), ({"sourceSha": _H1}, {"live": False})])
        rb_cmds = {}
        rec_rb = ar.reconcile(
            health_reader=lambda: next(rb_reads),
            deploy_status_reader=lambda: "idle",
            verify=True,
            watch_seconds=0,
            runner=lambda s, c: (rb_cmds.__setitem__(s, c) or (s != "canary")),
        )
        self.assertEqual((rec_rb["status"], rec_rb["failed_stage"], rec_rb["rolled_back"]), ("rolled_back", "canary", True))
        self.assertIn(_H1, rb_cmds["rollback"])
        seen, _, _, last_ok = ar._journal_state(None)
        self.assertIn(_H2, seen)
        self.assertEqual(last_ok, _H1)
        self.assertEqual(ar.drain_due(wait=False, now_fn=lambda: 2000.0, runner=lambda s, c: True, dm_sender=lambda _: (True, None)), [])
        self.assertEqual(ar._load_state().get("pending"), [])

        # 4) Missing repo_dir fails closed at reconcile_checkout; mid-wait live=True during real _watch triggers rollback.
        self.assertIsNotNone(ar._emit_durable("auto_release_started", repo=ar.REPO, head=_H3, previous_sha=_H1, phase="deploy"))
        rec_no_repo = ar.reconcile(
            health_reader=lambda: ({"sourceSha": _H3}, {"live": False}),
            deploy_status_reader=lambda: "idle",
            verify=True,
            repo_dir=str(Path(self.tmp.name) / "no-repo"),
            watch_seconds=0,
            sleep=lambda _: None,
        )
        self.assertEqual(rec_no_repo["failed_stage"], "reconcile_checkout")
        live_flip_reads = iter([({"sourceSha": _H3}, {"live": False}), ({"sourceSha": _H3}, {"live": True}), ({"sourceSha": _H1}, {"live": False})])
        fake_wt = Path(self.tmp.name) / "wt-check"
        (fake_wt / "bot1").mkdir(parents=True)
        (fake_wt / "bot1/canary.cjs").write_text("", encoding="utf-8")
        def fake_git(cmd, *a, **kw):
            if cmd[:4] == ["git", "-C", str(fake_wt), "worktree"]:
                return mock.Mock(returncode=0, stdout="", stderr="")
            if cmd[-2:] == ["rev-parse", "HEAD"]:
                return mock.Mock(returncode=0, stdout=_H3 + "\n", stderr="")
            return mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.object(ar.tempfile, "mkdtemp", return_value=str(fake_wt)), \
                mock.patch.object(ar.subprocess, "run", side_effect=fake_git), \
                mock.patch.object(ar, "_exec", side_effect=lambda stage, argv, **kw: (list(argv), True)):
            rec_flip = ar.reconcile(
                health_reader=lambda: next(live_flip_reads),
                deploy_status_reader=lambda: "idle",
                verify=True,
                repo_dir=str(fake_wt),
                watch_seconds=0,
                sleep=lambda _: None,
            )
        self.assertEqual((rec_flip["status"], rec_flip["failed_stage"], rec_flip["rolled_back"]), ("rolled_back", "watch", True))
        self.assertIsNotNone(ar._emit_durable("auto_release_started", repo=ar.REPO, head=_H3, previous_sha=_H1, phase="deploy"))
        self.assertEqual(ar.run(dict(head=_H3), previous_sha=_H1, is_enabled=lambda: True, runner=lambda *a: True, dm_sender=lambda _: (True, None))["failed_stage"], "blocked_unrecovered")

        # Failed rollback verification (still serving H3) keeps head blocked; manual rollback to H1 then reconciles cleanly.
        still_h3 = iter([({"sourceSha": _H3}, {"live": False}), ({"sourceSha": _H3}, {"live": False})])
        rec_rb_bad = ar.reconcile(
            health_reader=lambda: next(still_h3),
            deploy_status_reader=lambda: "idle",
            verify=True,
            watch_seconds=0,
            runner=lambda s, c: s != "watch",
        )
        self.assertEqual((rec_rb_bad["status"], rec_rb_bad["failed_stage"], rec_rb_bad["rolled_back"]), ("failed", "reconcile_rollback_failed", False))
        self.assertEqual(ar.run(dict(head=_H3), previous_sha=_H1, is_enabled=lambda: True, runner=lambda *a: True, dm_sender=lambda _: (True, None))["failed_stage"], "blocked_unrecovered")

        # After rollback_failed event, serving prev reconciles with outcome=rolled_back and unblocks.
        self.assertIsNotNone(ar._emit_durable("auto_release", repo=ar.REPO, head=_H3, previous_sha=_H1, status="rollback_failed", failed_stage="watch", rolled_back=False))
        rec_manual = ar.reconcile(health_reader=lambda: ({"sourceSha": _H1}, {"live": False}), deploy_status_reader=lambda: "idle")
        self.assertEqual((rec_manual["status"], rec_manual["resolved"][0]["outcome"]), ("reconciled", "rolled_back"))
        self.assertEqual(ar._unrecovered(ar._journal_rows())[0], {})

        # 5) Invalid CLI flag combinations print one stderr line without traceback and exit 1.
        for bad_argv in (["--drain", "--verify"], ["--reconcile", "--watch-seconds", "-1"]):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(ar.main(bad_argv), 1)
            self.assertNotIn("Traceback", err.getvalue())
class AutoReleaseReconcileHardeningTests(unittest.TestCase):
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

    def test_delayed_rollback_restoration_is_terminal_and_never_redeployed(self):
        # Exact official gate F1 reproducer + drain check.
        head, prev = _H1, _H2
        rows = [dict(event="auto_release_started", repo=ar.REPO, head=head, previous_sha=prev)]
        def emit(event, **data):
            rows.append(dict(event=event, **data))
            return rows[-1]
        serving = head
        opts = dict(health_reader=lambda: ({"sourceSha": serving}, {"live": False}), deploy_status_reader=lambda: "idle", verify=True, watch_seconds=0)
        with mock.patch.object(ar, "_journal_rows", return_value=rows), \
                mock.patch.object(ar, "_emit_durable", side_effect=emit), \
                mock.patch.object(ar, "_exec", side_effect=lambda stage, *args, **kw: (None, stage == "rollback")):
            self.assertEqual(ar.reconcile(runner=object(), **opts)["failed_stage"], "reconcile_rollback_failed")
            self.assertTrue(any(r.get("event") == "auto_release_rollback_started" for r in rows))
            serving = prev
            result = ar.reconcile(runner=object(), **opts)
            self.assertEqual(result["resolved"][0]["outcome"], "rolled_back")

        # Real journal + drain path: delayed rollback marks head seen so drain drops pending without redeploy.
        ar._mutate_state(lambda s: s.update(pending=[{"repo": ar.REPO, "branch": "main", "head": _H3, "pr": 31, "merged_at": 100.0}]))
        self.assertIsNotNone(ar._emit_durable("auto_release_started", repo=ar.REPO, head=_H3, previous_sha=_H1, phase="deploy"))
        cur = [_H3]
        r1 = ar.reconcile(health_reader=lambda: ({"sourceSha": cur[0]}, {"live": False}), deploy_status_reader=lambda: "idle",
                          verify=True, watch_seconds=0, runner=lambda s, c: s == "rollback")
        self.assertEqual(r1["failed_stage"], "reconcile_rollback_failed")
        cur[0] = _H1
        r2 = ar.reconcile(health_reader=lambda: ({"sourceSha": cur[0]}, {"live": False}), deploy_status_reader=lambda: "idle")
        self.assertEqual((r2["status"], r2["resolved"][0]["outcome"]), ("reconciled", "rolled_back"))
        deploys = []
        self.assertEqual(ar.drain_due(wait=False, now_fn=lambda: 2000.0, runner=lambda s, c: (deploys.append(s) or True), dm_sender=lambda _: (True, None)), [])
        self.assertEqual((deploys, ar._load_state().get("pending")), ([], []))

    def test_railway_schema_validation_toctou_and_atomic_lock_and_watch_minimum(self):
        # 1) Subprocess boundary rejects scalar false and contradictory objects.
        rows = [dict(event="auto_release_started", repo=ar.REPO, head=_H1, previous_sha=_H2)]
        for bad_stdout in ("false", _json.dumps({"status": "DEPLOYING", "deployments": [{"status": "SUCCESS"}]})):
            cp = mock.Mock(returncode=0, stdout=bad_stdout, stderr="")
            with mock.patch.object(ar, "_journal_rows", return_value=rows), \
                    mock.patch.object(ar, "_read_health", return_value=({"sourceSha": _H2}, {"live": False})), \
                    mock.patch.object(ar, "_emit_durable") as emit_bad, \
                    mock.patch.object(ar.subprocess, "run", return_value=cp), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(ar.main(["--reconcile", "--health-url", "https://example.invalid"]), 1)
                emit_bad.assert_not_called()
        self.assertFalse(ar._deploy_is_idle({"status": "DEPLOYING", "deployments": [{"status": "SUCCESS"}]}))

        # 2) CLI enforces >= 600s watch minimum on real paths; full 600s watch runs cleanly with injected mono clock.
        for bad_cli in (
            ["--reconcile", "--verify", "--health-url", "https://example.invalid", "--watch-seconds", "0"],
            ["--drain", "--watch-seconds", "59"],
        ):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(ar.main(bad_cli), 1)
            self.assertNotIn("Traceback", err.getvalue())
        t = [0.0]
        ticks = []
        ok_w = ar._watch(_H1, ar.WATCH_SECONDS, None, health_reader=lambda: (ticks.append(t[0]) or ({"sourceSha": _H1}, {"live": False})),
                         sleep=lambda dt: t.__setitem__(0, t[0] + dt), mono=lambda: t[0])
        self.assertTrue(ok_w)
        self.assertGreaterEqual(t[0], ar.WATCH_SECONDS)
        self.assertGreaterEqual(len(ticks), 20)

        # 3) External deploy starting during watch aborts verify before certifying pass or rolling back over it.
        states = iter([[{"id": "d1", "status": "SUCCESS"}], [{"id": "d2", "status": "DEPLOYING"}]])
        cmds = []
        with mock.patch.object(ar, "_journal_rows", return_value=rows), mock.patch.object(ar, "_emit_durable") as emit_ext:
            res_ext = ar.reconcile(health_reader=lambda: ({"sourceSha": _H1}, {"live": False}),
                                   deploy_status_reader=lambda: next(states), verify=True, watch_seconds=0,
                                   runner=lambda s, c: (cmds.append(s) or (s != "canary")))
        self.assertEqual(res_ext["failed_stage"], "reconcile_deploy_active")
        self.assertNotIn("rollback", cmds)
        emit_ext.assert_not_called()

        # 4) Mutating reconcile atomically creates .auto-release.lock when absent and blocks concurrent callers.
        lock_path = Path(self.tmp.name) / ".auto-release.lock"
        if lock_path.exists():
            lock_path.unlink()
        self.assertFalse(lock_path.exists())
        nested = {}
        def race_health():
            nested["inner"] = ar.reconcile(health_reader=lambda: ({"sourceSha": _H2}, {"live": False}), deploy_status_reader=lambda: "idle")
            return ({"sourceSha": _H2}, {"live": False})
        with mock.patch.object(ar, "_journal_rows", return_value=rows), mock.patch.object(ar, "_emit_durable", return_value={"event": "ok"}):
            outer = ar.reconcile(health_reader=race_health, deploy_status_reader=lambda: "idle")
        self.assertEqual(outer["status"], "reconciled")
        self.assertEqual(nested["inner"]["failed_stage"], "reconcile_deploy_active")
        self.assertTrue(lock_path.exists())

    def test_verify_kill_switch_verified_manual_rollback_and_per_destination_reporting(self):
        # 1) Kill switch blocks verify start and mid-watch rollback deploy.
        rows = [dict(event="auto_release_started", repo=ar.REPO, head=_H1, previous_sha=_H2)]
        cmds = []
        with mock.patch.object(ar, "_journal_rows", return_value=rows):
            off_start = ar.reconcile(health_reader=lambda: ({"sourceSha": _H1}, {"live": False}), deploy_status_reader=lambda: "idle",
                                     verify=True, watch_seconds=0, is_enabled=lambda: False, runner=lambda s, c: (cmds.append(s) or True))
        self.assertEqual((off_start["failed_stage"], cmds), ("disabled", []))
        toggle = iter([True, False])
        with mock.patch.object(ar, "_journal_rows", return_value=rows), mock.patch.object(ar, "_emit_durable") as emit_off:
            off_rb = ar.reconcile(health_reader=lambda: ({"sourceSha": _H1}, {"live": False}), deploy_status_reader=lambda: "idle",
                                  verify=True, watch_seconds=0, is_enabled=lambda: next(toggle), runner=lambda s, c: (cmds.append(s) or False))
        self.assertEqual(off_rb["failed_stage"], "disabled")
        self.assertNotIn("rollback", cmds)
        emit_off.assert_not_called()

        # 2) Post-verified crash + manual restoration to prev reconciles as rolled_back instead of mismatch.
        self.assertIsNotNone(ar._emit_durable("auto_release_started", repo=ar.REPO, head=_H1, previous_sha=_H0, phase="deploy"))
        self.assertIsNotNone(ar._emit_durable("auto_release_verified", repo=ar.REPO, head=_H1, previous_sha=_H0))
        dms, issues = [], []
        issue_seq = iter([False, True])
        rec_p1 = ar.reconcile(
            health_reader=lambda: ({"sourceSha": _H0}, {"live": False}),
            deploy_status_reader=lambda: "idle",
            runner=lambda s, c: (issues.append(s) or next(issue_seq)),
            dm_sender=lambda line: (dms.append(line) or True, None),
        )
        # 3) Partial report failure persists DM delivery so retry only retries #313 and converges without duplicate DM.
        self.assertEqual((rec_p1["failed_stage"], rec_p1["dm_sent"], rec_p1["issue_sent"]), ("reconcile_report_failed", True, False))
        rec_p2 = ar.reconcile(
            health_reader=lambda: ({"sourceSha": _H0}, {"live": False}),
            deploy_status_reader=lambda: "idle",
            runner=lambda s, c: (issues.append(s) or next(issue_seq)),
            dm_sender=lambda line: (dms.append(line) or True, None),
        )
        self.assertEqual((rec_p2["status"], rec_p2["resolved"][0]["outcome"]), ("reconciled", "rolled_back"))
        self.assertEqual((len(dms), len(issues)), (1, 2))
        self.assertEqual(ar._unrecovered(ar._journal_rows())[0], {})


class AutoReleaseReportOutageDecouplingTests(unittest.TestCase):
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

    def test_f1_verified_head_is_terminal_despite_report_outage_and_next_release_unblocked(self):
        # Exact gate F1 reproducer: verified head becomes terminal even when #313 comment fails.
        head, prev, nxt = _H1, _H0, _H2
        for event in ("auto_release_started", "auto_release_verified"):
            self.assertIsNotNone(ar._emit_durable(event, repo=ar.REPO, head=head, previous_sha=prev))
        dms, issues = [], []
        rec1 = ar.reconcile(
            health_reader=lambda: ({"sourceSha": head}, {"live": False}),
            deploy_status_reader=lambda: "idle",
            runner=lambda s, c: (issues.append((s, c)) or False),
            dm_sender=lambda line: (dms.append(line) or True, None),
            report=True,
        )
        self.assertNotIn(head, ar._unrecovered(ar._journal_rows())[0])
        self.assertEqual((rec1["status"], rec1["failed_stage"], rec1["dm_sent"], rec1["issue_sent"]),
                         ("failed", "reconcile_report_failed", True, False))
        seen, _, _, last_ok = ar._journal_state(None)
        self.assertIn(head, seen)
        self.assertEqual(last_ok, head)

        # Subsequent release via drain_due drops already-reconciled head and deploys next head cleanly.
        ar._mutate_state(lambda s: s.update(pending=[
            {"repo": ar.REPO, "branch": "main", "head": head, "pr": 41, "merged_at": 100.0},
            {"repo": ar.REPO, "branch": "main", "head": nxt, "pr": 42, "merged_at": 900.0},
        ]))
        deploys = []
        drained = ar.drain_due(
            wait=False,
            now_fn=lambda: 2000.0,
            runner=lambda s, c: (deploys.append((s, c)) or True),
            dm_sender=lambda _: (True, None),
        )
        self.assertEqual((len(drained), drained[0]["status"], drained[0]["head"]), (1, "passed", nxt))
        self.assertEqual(ar._load_state().get("pending"), [])
        self.assertEqual([c[3] for s, c in deploys if s == "deploy"], [nxt])

        # Once #313 recovers (even after nxt is serving on Railway), reconcile retries only #313 for head.
        rec2 = ar.reconcile(
            health_reader=lambda: ({"sourceSha": nxt}, {"live": False}),
            deploy_status_reader=lambda: "idle",
            runner=lambda s, c: (issues.append((s, c)) or True),
            dm_sender=lambda line: (dms.append(line) or True, None),
            report=True,
        )
        self.assertEqual((rec2["status"], rec2["resolved"][0]["head"], rec2["resolved"][0]["outcome"]),
                         ("reconciled", head, "passed"))
        self.assertEqual((len(dms), len(issues)), (1, 2))
        rec3 = ar.reconcile(
            runner=lambda s, c: (issues.append((s, c)) or True),
            dm_sender=lambda line: (dms.append(line) or True, None),
            report=True,
        )
        self.assertEqual((rec3["status"], rec3["resolved"], len(dms), len(issues)), ("clean", [], 1, 2))

    def test_report_retry_edge_paths_multi_head_rollback_stage_dry_run_lock_and_journal_fail(self):
        # 1) verify=True canary failure -> rollback succeeds -> #313 outage: terminal + failed_stage preserved on retry.
        self.assertIsNotNone(ar._emit_durable("auto_release_started", repo=ar.REPO, head=_H1, previous_sha=_H0))
        rb_reads = iter([({"sourceSha": _H1}, {"live": False}), ({"sourceSha": _H0}, {"live": False})])
        dms, issue_bodies = [], []
        rec_rb = ar.reconcile(
            health_reader=lambda: next(rb_reads),
            deploy_status_reader=lambda: "idle",
            verify=True,
            watch_seconds=0,
            runner=lambda s, c: (issue_bodies.append(c[-1]) or False) if s == "report_issue" else (s != "canary"),
            dm_sender=lambda line: (dms.append(line) or False, "discord_down"),
            report=True,
        )
        self.assertEqual((rec_rb["failed_stage"], rec_rb["dm_sent"], rec_rb["issue_sent"]),
                         ("reconcile_report_failed", False, False))
        self.assertEqual(ar._unrecovered(ar._journal_rows())[0], {})

        # 2) Second head H2 also reconciles during the same outage (multi-value pending reports).
        for ev in ("auto_release_started", "auto_release_verified"):
            self.assertIsNotNone(ar._emit_durable(ev, repo=ar.REPO, head=_H2, previous_sha=_H0))
        rec_h2 = ar.reconcile(
            health_reader=lambda: ({"sourceSha": _H2}, {"live": False}),
            deploy_status_reader=lambda: "idle",
            runner=lambda s, c: (issue_bodies.append(c[-1]) or False),
            dm_sender=lambda line: (dms.append(line) or True, None),
            report=True,
        )
        self.assertEqual(rec_h2["failed_stage"], "reconcile_report_failed")
        self.assertEqual(ar._unrecovered(ar._journal_rows())[0], {})
        # Both H1 and H2 got DM delivered on this pass (H1 retried DM, H2 sent DM).
        self.assertEqual(len(dms), 3)

        # Dry-run and report=False are side-effect free and do not consume pending reports.
        rows_before = len(ar._journal_rows())
        dry = ar.reconcile(dry_run=True, report=True, runner=lambda *_: (_ for _ in ()).throw(AssertionError("no send")),
                           dm_sender=lambda _: (_ for _ in ()).throw(AssertionError("no dm")))
        self.assertEqual((dry["status"], dry["dry_run"], len(dry["resolved"])), ("reconciled", True, 2))
        self.assertEqual(len(ar._journal_rows()), rows_before)
        self.assertEqual(ar.reconcile(report=False)["status"], "clean")

        # Concurrent lock held during retry fails closed without sending.
        import fcntl as _fcntl
        with open(Path(self.tmp.name) / ".auto-release.lock", "w") as held:
            _fcntl.flock(held, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
            locked = ar.reconcile(report=True, runner=lambda *_: (_ for _ in ()).throw(AssertionError("locked")))
            self.assertEqual(locked["failed_stage"], "reconcile_deploy_active")

        # Partial multi-head recovery: H1 #313 succeeds (with failed_stage=canary intact), H2 #313 still fails.
        h1_h2_seq = iter([True, False, True])
        retried_bodies = []
        rec_part = ar.reconcile(
            report=True,
            runner=lambda s, c: (retried_bodies.append(c[-1]) or next(h1_h2_seq)),
            dm_sender=lambda line: (_ for _ in ()).throw(AssertionError("dm already sent")),
        )
        self.assertEqual((rec_part["failed_stage"], rec_part["head"]), ("reconcile_report_failed", _H2))
        self.assertIn("canary", retried_bodies[0])
        self.assertIn("rolled_back", retried_bodies[0])

        # Journal emit failure on auto_release_reported refuses to falsely claim reconciled.
        with mock.patch.object(ar, "_emit_durable", return_value=None):
            rec_jfail = ar.reconcile(
                report=True,
                runner=lambda s, c: True,
                dm_sender=lambda line: (_ for _ in ()).throw(AssertionError("dm already sent")),
            )
        self.assertEqual((rec_jfail["status"], rec_jfail["failed_stage"]), ("failed", "reconcile_journal_failed"))
        self.assertEqual(ar._unrecovered(ar._journal_rows())[0], {})

        # Final CLI --reconcile retry succeeds with no --health-url and clears H2 without duplicating H1.
        cli_issues = []
        with mock.patch.object(ar, "_exec", side_effect=lambda s, cmd, **kw: (cli_issues.append(cmd[-1]) or (list(cmd), True))):
            self.assertEqual(ar.main(["--reconcile"]), 0)
        self.assertEqual(len(cli_issues), 1)
        self.assertIn(_H2[:8], cli_issues[0])
        self.assertEqual(ar.reconcile(report=True)["status"], "clean")

        # Malformed auto_release_reconciled fields never crash _unrecovered.
        bad_rows = [
            {"event": "auto_release_reconciled", "repo": ar.REPO, "head": _H3,
             "data": {"outcome": "passed", "report_pending": True, "serving_sha": 123, "failed_stage": ["bad"]}},
            {"event": "auto_release_reconciled", "repo": ar.REPO, "head": _H1,
             "data": {"outcome": "bogus", "report_pending": True}},
        ]
        open_h, *_, pend = ar._unrecovered(bad_rows)
        self.assertEqual(open_h, {})
        self.assertEqual(list(pend.keys()), [_H3])
        self.assertEqual((pend[_H3]["serving_sha"], pend[_H3]["failed_stage"]), (_H3, None))


class AutoReleaseReportHardeningSelfReviewTests(unittest.TestCase):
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

    def test_lock_release_before_reporting_separate_report_lock_and_incremental_dm_receipt(self):
        # Major #1 + Minor #1: .auto-release.lock is released before reporting so run() proceeds concurrently,
        # DM receipt is durably persisted before #313 starts, and .auto-release-report.lock serializes report retries.
        for ev in ("auto_release_started", "auto_release_verified"):
            self.assertIsNotNone(ar._emit_durable(ev, repo=ar.REPO, head=_H1, previous_sha=_H0))
        nested_run, dm_persisted_before_issue = {}, []

        def slow_issue_runner(stage, cmd):
            pend_mid = ar._unrecovered(ar._journal_rows())[-1]
            dm_persisted_before_issue.append(bool(pend_mid) and all(v["dm_sent"] is True for v in pend_mid.values()))
            nested_run["res"] = ar.run(dict(head=_H2), previous_sha=_H1, is_enabled=lambda: True,
                                       runner=lambda s, c: True, dm_sender=lambda _: (True, None))
            return False

        rec = ar.reconcile(
            health_reader=lambda: ({"sourceSha": _H1}, {"live": False}),
            deploy_status_reader=lambda: "idle",
            runner=slow_issue_runner,
            dm_sender=lambda _: (True, None),
            report=True,
        )
        self.assertEqual(rec["failed_stage"], "reconcile_report_failed")
        self.assertEqual(dm_persisted_before_issue, [True])
        self.assertEqual(nested_run["res"]["status"], "passed")

        import fcntl as _fcntl
        with open(Path(self.tmp.name) / ".auto-release-report.lock", "w") as held:
            _fcntl.flock(held, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
            busy = ar.reconcile(report=True, runner=lambda *_: (_ for _ in ()).throw(AssertionError("report locked")))
            self.assertEqual(busy["failed_stage"], "reconcile_report_active")

    def test_attempt_report_preservation_unverified_isolation_rollover_and_literal_bool_receipts(self):
        # Major #2 + Major #3: starting a new attempt at the same SHA preserves the prior pending report,
        # and an unverified open head does not starve draining previously terminal pending reports.
        for ev in ("auto_release_started", "auto_release_verified"):
            self.assertIsNotNone(ar._emit_durable(ev, repo=ar.REPO, head=_H1, previous_sha=_H0))
        rec1 = ar.reconcile(
            health_reader=lambda: ({"sourceSha": _H1}, {"live": False}),
            deploy_status_reader=lambda: "idle",
            runner=lambda s, c: False,
            dm_sender=lambda _: (True, None),
            report=True,
        )
        self.assertEqual(rec1["failed_stage"], "reconcile_report_failed")
        self.assertIsNotNone(ar._emit_durable("auto_release_started", repo=ar.REPO, head=_H1, previous_sha=_H2))
        self.assertEqual(len(ar._unrecovered(ar._journal_rows())[-1]), 1)

        retried = []
        rec_unv = ar.reconcile(
            health_reader=lambda: ({"sourceSha": _H1}, {"live": False}),
            deploy_status_reader=lambda: "idle",
            runner=lambda s, c: (retried.append(c[-1]) or True),
            dm_sender=lambda _: (_ for _ in ()).throw(AssertionError("dm already persisted")),
            report=True,
        )
        self.assertEqual((rec_unv["status"], rec_unv["failed_stage"]), ("failed", "reconcile_unverified"))
        self.assertEqual(len(retried), 1)
        self.assertEqual(ar._unrecovered(ar._journal_rows())[-1], {})

        # Major #2 rollover: retained terminal history in an older month stops drain_due() from redeploying.
        old_j = Path(self.tmp.name) / "events-2025-01.jsonl"
        old_j.write_text(_json.dumps({"event": "auto_release_reconciled", "repo": ar.REPO, "head": _H3, "ts": 100.0, "data": {"outcome": "rolled_back"}}) + "\n", encoding="utf-8")
        ar._mutate_state(lambda s: s.update(pending=[{"repo": ar.REPO, "branch": "main", "head": _H3, "pr": 99, "merged_at": 100.0}]))
        with mock.patch.object(ar.journal, "recent_rows", return_value=[]):
            drained = ar.drain_due(wait=False, now_fn=lambda: 2000.0, runner=lambda *_: (_ for _ in ()).throw(AssertionError("must not redeploy")))
        self.assertEqual((drained, ar._load_state().get("pending")), ([], []))

        # Minor #2: truthy string "false" in dm_sent never clears a pending report.
        malformed = [
            {"event": "auto_release_reconciled", "repo": ar.REPO, "head": _H2,
             "data": {"outcome": "passed", "report_pending": True, "report_id": "r-str", "dm_sent": "false", "issue_sent": True}},
            {"event": "auto_release_reported", "repo": ar.REPO, "head": _H2,
             "data": {"report_id": "r-str", "dm_sent": "false", "issue_sent": True}},
        ]
        pend = ar._unrecovered(malformed)[-1]
        self.assertEqual(list(pend.keys()), ["r-str"])
        self.assertEqual((pend["r-str"]["dm_sent"], pend["r-str"]["issue_sent"]), (False, True))
