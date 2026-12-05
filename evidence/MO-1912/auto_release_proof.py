"""Empirical proof suite for MO-1912 (alpha-agent auto-release pipeline)."""
import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
BIN = str(ROOT / "coordinator/bin")
if BIN not in sys.path:
    sys.path.insert(0, BIN)

import auto_release as ar
import journal

H0 = "0" * 40
H1 = "a" * 40
H2 = "b" * 40
H3 = "c" * 40


class AutoReleasePipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = mock.patch.dict(os.environ, {
            "COORD_JOURNAL_DIR": self.tmp.name,
            "AUTO_RELEASE": "",
            "DISCORD_BOT_TOKEN": "",
        })
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_two_merges_4m_apart_make_one_batch_on_latest_head_and_later_merge_splits(self):
        merges = [
            {"repo": ar.REPO, "branch": "main", "pr": 763, "head": H2, "merged_at": 1240, "miss_at": 640},
            {"repo": ar.REPO, "branch": "main", "pr": 761, "head": H1, "merged_at": 1000, "miss_at": 700},
            {"repo": ar.REPO, "branch": "main", "pr": 765, "head": H3, "merged_at": 1900},
            {"repo": "shyamsivakumar/mac-ops", "branch": "main", "pr": 9, "head": H1, "merged_at": 1050},
            {"repo": ar.REPO, "branch": "feature", "pr": 10, "head": H1, "merged_at": 1050},
        ]
        batches = ar.plan(merges)
        self.assertEqual(len(batches), 2)
        self.assertEqual(batches[0]["head"], H2)
        self.assertEqual(batches[0]["prs"], [761, 763])
        self.assertEqual(batches[0]["miss_at"], 640.0)
        self.assertEqual(batches[0]["miss_to_fix_s"], 600.0)
        self.assertEqual(batches[1]["head"], H3)
        self.assertEqual(batches[1]["prs"], [765])

    def test_daily_miss_to_fix_metric_groups_by_utc_release_day(self):
        self.assertEqual(ar.daily_metric([]), {"count": 0, "median_m": None, "mean_m": None, "max_m": None})
        day1 = ar._ts("2026-12-05T15:00:00Z")
        day2 = ar._ts("2026-12-06T15:00:00Z")
        runs = [
            {"status": "passed", "miss_to_fix_s": 600.0, "released_at": day1},
            {"status": "passed", "miss_to_fix_s": 300.0, "released_at": day1 + 60},
            {"status": "passed", "miss_to_fix_s": 1200.0, "released_at": day2},
            {"status": "rolled_back", "miss_to_fix_s": 9999.0, "released_at": day1},
        ]
        self.assertEqual(ar.daily_metric(runs, day="2026-12-05"), {"count": 2, "median_m": 7.5, "mean_m": 7.5, "max_m": 10.0})
        self.assertEqual(ar.daily_metric(runs, day="2026-12-06"), {"count": 1, "median_m": 20.0, "mean_m": 20.0, "max_m": 20.0})

    def test_dry_run_runs_all_stages_in_order_prints_dm_and_313_table_and_writes_nothing(self):
        batch = ar.plan([
            {"pr": 761, "head": H1, "merged_at": "2026-12-05T19:37:25Z", "miss_at": "2026-12-05T19:29:25Z"},
            {"pr": 763, "head": H2, "merged_at": "2026-12-05T19:41:25Z"},
        ])[0]
        released_ts = ar._ts("2026-12-05T19:53:25Z")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            res = ar.run(batch, previous_sha=H0, dry_run=True, now_fn=lambda: released_ts)
        self.assertEqual(res["status"], "passed")
        self.assertEqual(res["miss_to_fix_s"], 1440.0)
        self.assertEqual([s for s, _ in res["stages"]], ["sim", "replay", "golden", "staging", "deploy", "canary", "watch"])
        self.assertEqual(res["commands"][4], ("deploy", [
            "railway", "redeploy", "--commit", H2,
            "--project", ar.PROJECT, "--environment", ar.ENV_ID, "--service", ar.SERVICE, "--yes",
        ]))
        self.assertEqual(res["commands"][5], ("canary", [
            "node", "bot1/canary.cjs", "--post-release", "--sha", H2, "--channel", "#botalerts_test",
        ]))
        out = buf.getvalue()
        self.assertIn(f"alpha-agent auto-release PASSED head={H2[:8]} prs=#761,#763", out)
        self.assertIn("miss_to_fix=24.0m", out)
        self.assertIn("| Head | PRs | Status | Failed stage | Rollback | Miss-to-fix |", out)
        self.assertEqual(list(journal.recent_rows()), [])

    def test_failing_gate_stops_before_deploy(self):
        batch = ar.plan([{"pr": 763, "head": H2, "merged_at": 1240}])[0]
        dms = []
        res = ar.run(batch, previous_sha=H0, runner=lambda s, c: s != "golden",
                     dm_sender=lambda line: (dms.append(line) or True, None))
        self.assertEqual((res["status"], res["failed_stage"], res["rolled_back"]), ("gate_failed", "golden", False))
        self.assertEqual([s for s, _ in res["stages"]], ["sim", "replay", "golden"])
        self.assertEqual(len(dms), 1)
        self.assertIn("GATE_FAILED", dms[0])

    def test_failing_canary_rolls_back_and_verifies_restored_sha(self):
        batch = ar.plan([{"pr": 763, "head": H2, "merged_at": 1240}])[0]
        reads = iter([({"sourceSha": H0}, {"live": False}), ({"sourceSha": H0}, {"live": False})])
        res = ar.run(batch, runner=lambda s, c: s != "canary", dm_sender=lambda _: (True, None),
                     health_reader=lambda: next(reads))
        self.assertEqual((res["status"], res["failed_stage"], res["rolled_back"], res["previous_sha"]),
                         ("rolled_back", "canary", True, H0))
        self.assertEqual(res["commands"][-1], ("rollback", [
            "railway", "redeploy", "--commit", H0,
            "--project", ar.PROJECT, "--environment", ar.ENV_ID, "--service", ar.SERVICE, "--yes",
        ]))
        events = [r["event"] for r in journal.recent_rows() if r.get("repo") == ar.REPO]
        self.assertEqual(events, ["auto_release_started", "auto_release"])

    def test_failing_watch_and_partial_rollback_and_report_errors_persisted(self):
        batch = ar.plan([{"pr": 763, "head": H2, "merged_at": 1240}])[0]
        res = ar.run(batch, previous_sha=H0, runner=lambda s, c: s not in ("watch", "rollback", "report_issue"))
        self.assertEqual((res["status"], res["failed_stage"], res["rolled_back"]), ("rollback_failed", "watch", False))
        self.assertEqual((res["dm_error"], res["issue_error"]), ("discord_token_missing", "issue_comment_failed"))
        rows = [r for r in journal.recent_rows() if r.get("event") == "auto_release"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["data"]["dm_error"], "discord_token_missing")
        self.assertEqual(rows[0]["data"]["issue_error"], "issue_comment_failed")

    def test_live_preflight_blocks_live_true_and_watch_verifies_sha(self):
        batch = ar.plan([{"pr": 763, "head": H2, "merged_at": 1240}])[0]
        live_on = ar.run(batch, previous_sha=H0, runner=lambda s, c: True, dm_sender=lambda _: (True, None),
                         health_reader=lambda: ({"sourceSha": H0}, {"live": True}))
        self.assertEqual((live_on["status"], live_on["failed_stage"], live_on["stages"]), ("failed", "preflight_live", []))
        self.assertTrue(ar._watch(H2, 0, None, health_reader=lambda: ({"sourceSha": H2}, {"live": False}), sleep=lambda _: None))
        self.assertFalse(ar._watch(H2, 0, None, health_reader=lambda: ({"sourceSha": H1}, {"live": False}), sleep=lambda _: None))
        self.assertFalse(ar._watch(H2, 0, None, health_reader=lambda: ({"sourceSha": H2}, {"live": True}), sleep=lambda _: None))

    def test_lock_and_unrecovered_start_block_concurrent_or_crashed_deploys(self):
        batch = ar.plan([{"pr": 763, "head": H2, "merged_at": 1240}])[0]
        lock_path = Path(self.tmp.name) / ".auto-release.lock"
        with open(lock_path, "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            busy = ar.run(batch, previous_sha=H0, runner=lambda s, c: True, dm_sender=lambda _: (True, None))
        self.assertEqual((busy["status"], busy["failed_stage"]), ("busy", "lock"))
        journal.emit("auto_release_started", "auto_release", repo=ar.REPO, head=H1, previous_sha=H0, phase="deploy")
        blocked = ar.run(batch, previous_sha=H0, runner=lambda s, c: True, dm_sender=lambda _: (True, None))
        self.assertEqual((blocked["status"], blocked["failed_stage"], blocked["stages"]), ("failed", "blocked_unrecovered", []))

    def test_mid_wait_state_changes_and_bad_inputs_and_corrupt_config_fail_closed(self):
        batch = ar.plan([{"pr": 765, "head": H3, "merged_at": 1240}])[0]
        toggle = iter([True, False])
        with contextlib.redirect_stdout(io.StringIO()):
            aborted = ar.run(batch, previous_sha=H0, dry_run=True, is_enabled=lambda: next(toggle))
            superseded = ar.run(batch, previous_sha=H0, dry_run=True, head_check=lambda: H2)
        self.assertEqual((aborted["status"], aborted["failed_stage"]), ("aborted", "disabled"))
        self.assertEqual((superseded["status"], superseded["failed_stage"]), ("superseded", "superseded"))
        bad_cfg = Path(self.tmp.name) / "bad-tickets.json"
        bad_cfg.write_text("{not-json", encoding="utf-8")
        with mock.patch.dict(os.environ, {"COORDQ_TICKETS_CONFIG": str(bad_cfg)}):
            self.assertFalse(ar.enabled())
        self.assertTrue(any(r.get("event") == "auto_release_config_error" for r in journal.recent_rows()))
        for bad in (
            lambda: ar.plan("not-a-list"),
            lambda: ar.plan([{"head": "bad;rm -rf /", "merged_at": 1}]),
            lambda: ar.plan([{"head": H1, "merged_at": True}]),
            lambda: ar._check_cmd(["railway", "variables", "--set", "LIVE_TRADING=1"]),
            lambda: ar._check_cmd(["railway", "redeploy", "--commit", H1, "--project", ar.PROJECT, "--service", ar.SERVICE, "--yes"]),
        ):
            with self.assertRaises(ValueError):
                bad()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = ar.main(["--merges", str(Path(self.tmp.name) / "missing.json"), "--dry-run"])
        self.assertEqual(rc, 1)
        self.assertNotIn("Traceback", err.getvalue())

    def test_after_merge_drains_oldest_mature_batch_before_queueing_newer_batch(self):
        t0 = time.time() - 700
        journal.emit("auto_release", "auto_release", repo=ar.REPO, head=H0, status="passed")
        journal.emit("merged", "merge_watch", repo=ar.REPO, pr=761, head=H1, base="main", merged_at=t0, miss_at=t0 - 120)
        res = ar.after_merge(ar.REPO, 763, H2, merged_at=t0 + 660, now=t0 + 670,
                             runner=lambda s, c: True, dm_sender=lambda _: (True, None), now_fn=lambda: t0 + 670)
        self.assertEqual((res["status"], res["batch"]["head"]), ("queued", H2))
        released = [r for r in journal.recent_rows() if r.get("event") == "auto_release" and r.get("head") == H1]
        self.assertEqual(len(released), 1)
        self.assertEqual(released[0]["data"]["status"], "passed")
        self.assertEqual(released[0]["data"]["miss_to_fix_s"], 790.0)

    def test_cli_advances_previous_sha_across_batches_and_fails_on_report_error(self):
        merges_path = Path(self.tmp.name) / "merges.json"
        merges_path.write_text(json.dumps([
            {"pr": 761, "head": H1, "merged_at": 1000},
            {"pr": 763, "head": H2, "merged_at": 2000},
        ]), encoding="utf-8")
        seen_prev = []

        def fake_run(b, **kw):
            seen_prev.append((b["head"], kw["previous_sha"]))
            return {"status": "passed", "head": b["head"]}

        with mock.patch.object(ar, "run", side_effect=fake_run):
            self.assertEqual(ar.main(["--merges", str(merges_path), "--previous-sha", H0]), 0)
        self.assertEqual(seen_prev, [(H1, H0), (H2, H1)])
        with mock.patch.object(ar, "run", return_value={"status": "passed", "head": H1, "dm_error": "boom"}):
            self.assertEqual(ar.main(["--merges", str(merges_path), "--previous-sha", H0]), 1)

    def test_send_dm_handles_valid_and_malformed_json_responses(self):
        class FakeResp:
            def __init__(self, payload):
                self._raw = json.dumps(payload).encode()
            def read(self): return self._raw
            def __enter__(self): return self
            def __exit__(self, *args): return False

        seen = []
        def ok_urlopen(req, timeout=15):
            seen.append((req.full_url, json.loads(req.data.decode())))
            return FakeResp({"id": "999999"} if req.full_url.endswith("/users/@me/channels") else {"id": "123456"})

        with mock.patch.dict(os.environ, {"DISCORD_BOT_TOKEN": "test-token"}), \
                mock.patch.object(ar.urllib.request, "urlopen", side_effect=ok_urlopen):
            self.assertEqual(ar._send_dm("alpha-agent auto-release PASSED", api_base="https://discord.example/api/v10"), (True, None))
        self.assertEqual(seen[0], ("https://discord.example/api/v10/users/@me/channels", {"recipient_id": "710164108754026670"}))
        with mock.patch.dict(os.environ, {"DISCORD_BOT_TOKEN": "test-token"}), \
                mock.patch.object(ar.urllib.request, "urlopen", return_value=FakeResp(["not", "a", "dict"])):
            self.assertEqual(ar._send_dm("line", api_base="https://discord.example/api/v10"), (False, "discord_invalid_dm_channel"))

    def test_live_checkout_preflight_fails_closed_when_repo_missing(self):
        batch = ar.plan([{"pr": 763, "head": H2, "merged_at": 1240}])[0]
        real_run = ar.subprocess.run

        def fake_run(cmd, *args, **kw):
            if cmd and cmd[0] == "gh":
                return mock.Mock(returncode=0, stdout="", stderr="")
            return real_run(cmd, *args, **kw)

        with mock.patch.object(ar.subprocess, "run", side_effect=fake_run):
            res = ar.run(batch, previous_sha=H0, dry_run=False, repo_dir=str(Path(self.tmp.name) / "no-repo"),
                         health_reader=lambda: ({"sourceSha": H0}, {"live": False}), dm_sender=lambda _: (True, None))
        self.assertEqual((res["status"], res["failed_stage"]), ("failed", "preflight_checkout"))


if __name__ == "__main__":
    unittest.main()
