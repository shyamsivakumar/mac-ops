"""Empirical proof suite for MO-1912 (alpha-agent auto-release pipeline)."""
import contextlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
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
        self.assertEqual(batches[0]["miss_to_fix_s"], 600.0)
        self.assertEqual(batches[1]["head"], H3)
        self.assertEqual(batches[1]["prs"], [765])

    def test_daily_miss_to_fix_metric(self):
        self.assertEqual(ar.daily_metric([]), {"count": 0, "median_m": None, "mean_m": None, "max_m": None})
        metric = ar.daily_metric([
            {"status": "passed", "miss_to_fix_s": 600.0},
            {"status": "passed", "miss_to_fix_s": 300.0},
            {"status": "rolled_back", "miss_to_fix_s": 9999.0},
        ])
        self.assertEqual(metric, {"count": 2, "median_m": 7.5, "mean_m": 7.5, "max_m": 10.0})

    def test_dry_run_runs_all_stages_in_order_prints_dm_and_313_table_and_writes_nothing(self):
        batch = ar.plan([
            {"pr": 761, "head": H1, "merged_at": "2026-12-05T19:37:25Z", "miss_at": "2026-12-05T19:29:25Z"},
            {"pr": 763, "head": H2, "merged_at": "2026-12-05T19:41:25Z"},
        ])[0]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            res = ar.run(batch, previous_sha=H0, dry_run=True)
        self.assertEqual(res["status"], "passed")
        self.assertEqual([s for s, _ in res["stages"]], ["sim", "replay", "golden", "staging", "deploy", "canary", "watch"])
        self.assertEqual(res["commands"][4], ("deploy", [
            "railway", "redeploy", "--commit", H2, "--project", "b00a19ea", "--service", "d609e19a", "--yes",
        ]))
        self.assertEqual(res["commands"][5], ("canary", [
            "node", "bot1/canary.cjs", "--post-release", "--sha", H2, "--channel", "#botalerts_test",
        ]))
        out = buf.getvalue()
        self.assertIn(f"alpha-agent auto-release PASSED head={H2[:8]} prs=#761,#763", out)
        self.assertIn("| Head | PRs | Status | Failed stage | Rollback | Miss-to-fix |", out)
        self.assertIn(f"| `{H2[:8]}` | #761, #763 | passed | - | none | 12.0m |", out)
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
        self.assertIn("failed=golden", dms[0])

    def test_failing_canary_rolls_back_without_variable_changes(self):
        batch = ar.plan([{"pr": 763, "head": H2, "merged_at": 1240}])[0]
        res = ar.run(batch, previous_sha=H0, runner=lambda s, c: s != "canary", dm_sender=lambda _: (True, None))
        self.assertEqual((res["status"], res["failed_stage"], res["rolled_back"]), ("rolled_back", "canary", True))
        self.assertEqual([s for s, _ in res["stages"]], ["sim", "replay", "golden", "staging", "deploy", "canary", "rollback"])
        self.assertEqual(res["commands"][-1], ("rollback", [
            "railway", "redeploy", "--commit", H0, "--project", "b00a19ea", "--service", "d609e19a", "--yes",
        ]))
        for _, cmd in res["commands"]:
            if cmd[0] == "railway":
                self.assertEqual(cmd[1], "redeploy")
                self.assertNotIn("variables", cmd)

    def test_failing_watch_and_partial_rollback_and_report_failures(self):
        batch = ar.plan([{"pr": 763, "head": H2, "merged_at": 1240}])[0]
        res = ar.run(batch, previous_sha=H0, runner=lambda s, c: s not in ("watch", "rollback", "report_issue"))
        self.assertEqual(res["status"], "rollback_failed")
        self.assertEqual(res["failed_stage"], "watch")
        self.assertFalse(res["rolled_back"])
        self.assertEqual(res["dm_error"], "discord_token_missing")
        self.assertEqual(res["issue_error"], "issue_comment_failed")
        rows = [r for r in journal.recent_rows() if r.get("event") == "auto_release"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["data"]["status"], "rollback_failed")

    def test_mid_wait_state_changes_abort_before_deploy(self):
        batch = ar.plan([{"pr": 765, "head": H3, "merged_at": 1240}])[0]
        toggle = iter([True, False])
        with contextlib.redirect_stdout(io.StringIO()):
            aborted = ar.run(batch, previous_sha=H0, dry_run=True, is_enabled=lambda: next(toggle))
            superseded = ar.run(batch, previous_sha=H0, dry_run=True, head_check=lambda: H2)
        self.assertEqual((aborted["status"], aborted["failed_stage"]), ("aborted", "disabled"))
        self.assertEqual((superseded["status"], superseded["failed_stage"]), ("superseded", "superseded"))
        self.assertNotIn("deploy", [s for s, _ in aborted["stages"]])
        self.assertNotIn("deploy", [s for s, _ in superseded["stages"]])
        no_prev = ar.run(batch, dry_run=False, runner=lambda s, c: True, dm_sender=lambda _: (True, None))
        self.assertEqual((no_prev["status"], no_prev["failed_stage"]), ("failed", "preflight"))
        self.assertEqual(no_prev["stages"], [])

    def test_bad_inputs_and_forbidden_railway_variable_commands_rejected(self):
        bad_cases = (
            lambda: ar.plan("not-a-list"),
            lambda: ar.plan([{"head": "bad;rm -rf /", "merged_at": 1}]),
            lambda: ar.plan([{"head": H1, "merged_at": "not-a-timestamp"}]),
            lambda: ar.plan([{"head": H1, "merged_at": True}]),
            lambda: ar.plan([{"head": H1, "merged_at": 1, "pr": -5}]),
            lambda: ar._check_cmd(["railway", "variables", "--set", "LIVE_TRADING=1"]),
            lambda: ar._check_cmd(["railway", "up", "--project", "b00a19ea", "--service", "d609e19a"]),
            lambda: ar._check_cmd(["railway", "redeploy", "--commit", H1, "--project", "wrong", "--service", "d609e19a", "--yes"]),
        )
        for case in bad_cases:
            with self.assertRaises(ValueError):
                case()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = ar.main(["--merges", str(Path(self.tmp.name) / "missing.json"), "--dry-run"])
        self.assertEqual(rc, 1)
        self.assertIn("auto_release:", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())

    def test_after_merge_coalesces_journal_merges_and_flushes_once(self):
        t0 = time.time() - 300
        journal.emit("auto_release", "auto_release", repo=ar.REPO, head=H0, status="passed")
        journal.emit("merged", "merge_watch", repo=ar.REPO, pr=761, head=H1, base="main", merged_at=t0)
        queued = ar.after_merge(ar.REPO, 763, H2, merged_at=t0 + 240, now=t0 + 250)
        self.assertEqual((queued["status"], queued["batch"]["head"], queued["batch"]["prs"]), ("queued", H2, [761, 763]))
        flushed = ar.after_merge(ar.REPO, 763, H2, merged_at=t0 + 240, now=t0 + 601,
                                 runner=lambda s, c: True, dm_sender=lambda _: (True, None))
        self.assertEqual((flushed["status"], flushed["head"], flushed["previous_sha"]), ("passed", H2, H0))
        self.assertIsNone(ar.after_merge(ar.REPO, 763, H2, merged_at=t0 + 240, now=t0 + 602))
        self.assertIsNone(ar.after_merge("shyamsivakumar/mac-ops", 1, H1, merged_at=t0, now=t0 + 700))

    def test_off_switch_flag_disables_release(self):
        batch = ar.plan([{"pr": 763, "head": H2, "merged_at": 1240}])[0]
        with mock.patch.dict(os.environ, {"AUTO_RELEASE": "off"}):
            self.assertFalse(ar.enabled())
            res = ar.run(batch, previous_sha=H0, dry_run=True)
            self.assertEqual((res["status"], res["failed_stage"], res["stages"]), ("skipped", "disabled", []))

    def test_send_dm_loopback_posts_to_owner_id_without_mentions(self):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode())
                seen.append((self.path, body))
                payload = {"id": "999999"} if self.path == "/users/@me/channels" else {"id": "123456"}
                raw = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):
                pass

        srv = HTTPServer(("127.0.0.1", 0), Handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        with mock.patch.dict(os.environ, {"DISCORD_BOT_TOKEN": "test-token"}):
            ok, err = ar._send_dm("alpha-agent auto-release PASSED", api_base=f"http://127.0.0.1:{srv.server_port}")
        self.assertEqual((ok, err), (True, None))
        self.assertEqual(seen[0], ("/users/@me/channels", {"recipient_id": "710164108754026670"}))
        self.assertEqual(seen[1], ("/channels/999999/messages", {"content": "alpha-agent auto-release PASSED", "allowed_mentions": {"parse": []}}))


if __name__ == "__main__":
    unittest.main()
