"""Empirical proof suite for MO-2128 / #2190 (railway ssh health reads and failure reasons)."""
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

_ROOT = Path(__file__).resolve().parents[1]
_BIN = str(_ROOT / "coordinator/bin")
if _BIN not in sys.path:
    sys.path.insert(0, _BIN)

import auto_release as ar
import journal

_H0 = "0" * 40
_H1 = "a" * 40
_H2 = "b" * 40


def _write_fake_railway(bin_dir: Path, script_body: str) -> Path:
    exe = bin_dir / "railway"
    exe.write_text("#!/usr/bin/env python3\n" + script_body, encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return exe


def _init_git_repo(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    for rel in ("staging/replay.sh", "bot1/canary.cjs"):
        p = path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("ok\n", encoding="utf-8")
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    for cmd in (
        ["git", "-C", str(path), "init", "-q"],
        ["git", "-C", str(path), "add", "."],
        ["git", "-C", str(path), "commit", "-q", "-m", "init"],
    ):
        subprocess.run(cmd, check=True, env=env, capture_output=True)
    return subprocess.check_output(["git", "-C", str(path), "rev-parse", "HEAD"], text=True).strip()


class AutoReleaseSshHealthProofTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bin_dir = Path(self.tmp.name) / "bin"
        self.bin_dir.mkdir()
        self.env = mock.patch.dict(os.environ, {
            "COORD_JOURNAL_DIR": self.tmp.name,
            "AUTO_RELEASE": "",
            "AUTO_RELEASE_HEALTH_URL": "",
            "DISCORD_BOT_TOKEN": "",
            "PATH": f"{self.bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        })
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_fake_railway_cli_healthy_json_passes_preflight_and_watch(self):
        repo_dir = Path(self.tmp.name) / "alpha-trader"
        head = _init_git_repo(repo_dir)
        log_path = Path(self.tmp.name) / "railway.log"
        state_path = Path(self.tmp.name) / "serving.txt"
        state_path.write_text(_H0, encoding="utf-8")
        _write_fake_railway(self.bin_dir, f"""
import json, pathlib, sys
args = sys.argv[1:]
with open({str(log_path)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(args) + "\\n")
assert args[:8] == ["ssh", "--project", {ar.PROJECT!r}, "--service", {ar.SERVICE!r}, "--environment", "production", "--"], args
joined = " ".join(args[8:])
sha = pathlib.Path({str(state_path)!r}).read_text(encoding="utf-8").strip()
if "/health" in joined:
    print(json.dumps({{"sourceSha": sha}}))
elif "/live" in joined:
    print(json.dumps({{"live": False}}))
else:
    sys.stderr.write("unexpected command\\n")
    sys.exit(2)
""")
        stages = []
        issue_bodies = []

        def fake_exec(stage, argv, **kw):
            stages.append(stage)
            if stage == "deploy":
                state_path.write_text(head, encoding="utf-8")
            if stage == "report_issue":
                issue_bodies.append(argv[-1])
            return list(argv), True

        batch = ar.plan([{"pr": 784, "head": head, "merged_at": 1240}])[0]
        t = [0.0]
        with mock.patch.object(ar, "_exec", side_effect=fake_exec):
            res = ar.run(
                batch,
                dry_run=False,
                repo_dir=str(repo_dir),
                watch_seconds=ar.WATCH_SECONDS,
                dm_sender=lambda _: (True, None),
                is_enabled=lambda: True,
                sleep=lambda dt: t.__setitem__(0, t[0] + dt),
                mono=lambda: t[0],
            )
        self.assertEqual((res["status"], res["failed_stage"], res["previous_sha"]), ("passed", None, _H0))
        self.assertIn("deploy", stages)
        self.assertEqual(len(issue_bodies), 1)
        self.assertIn("| passed | - |", issue_bodies[0])
        calls = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
        self.assertGreaterEqual(len(calls), 6)
        self.assertTrue(any("/health" in " ".join(c) for c in calls))
        self.assertTrue(any("/live" in " ".join(c) for c in calls))

    def test_fake_railway_cli_failure_names_preflight_live_and_stderr_reason_without_deploy(self):
        _write_fake_railway(self.bin_dir, """
import sys
sys.stderr.write("Using SSH key from file /tmp/id_ed25519.pub: test@example.com\\n")
sys.stderr.write("Error: ssh connect failed | dial tcp timeout\\n")
sys.exit(1)
""")
        issue_bodies = []
        stages = []
        dms = []

        def fake_exec(stage, argv, **kw):
            stages.append(stage)
            if stage == "report_issue":
                issue_bodies.append(argv[-1])
            return list(argv), True

        batch = ar.plan([{"pr": 780, "head": _H1, "merged_at": 1240}])[0]
        with mock.patch.object(ar, "_exec", side_effect=fake_exec):
            res = ar.run(
                batch,
                previous_sha=_H0,
                dry_run=False,
                is_enabled=lambda: True,
                dm_sender=lambda line: (dms.append(line) or True, None),
            )
        self.assertEqual((res["status"], res["failed_stage"]), ("failed", "preflight_live"))
        self.assertEqual(res["failed_reason"], "health unreachable over railway ssh: Error: ssh connect failed / dial tcp timeout")
        self.assertEqual(stages, ["report_issue"])
        self.assertEqual(len(issue_bodies), 1)
        row = issue_bodies[0].splitlines()[-1]
        self.assertEqual(row.count("|"), 7)
        self.assertIn("preflight_live: health unreachable over railway ssh: Error: ssh connect failed / dial tcp timeout", row)
        self.assertNotIn("id_ed25519", row)
        self.assertIn("preflight_live: health unreachable over railway ssh: Error: ssh connect failed / dial tcp timeout", dms[0])

    def test_live_true_over_railway_ssh_names_exact_reason_and_blocks_deploy(self):
        _write_fake_railway(self.bin_dir, f"""
import json, sys
joined = " ".join(sys.argv[1:])
if "/health" in joined:
    print(json.dumps({{"sourceSha": {_H0!r}}}))
else:
    print(json.dumps({{"live": True}}))
""")
        issue_bodies = []
        stages = []

        def fake_exec(stage, argv, **kw):
            stages.append(stage)
            if stage == "report_issue":
                issue_bodies.append(argv[-1])
            return list(argv), True

        batch = ar.plan([{"pr": 785, "head": _H1, "merged_at": 1240}])[0]
        with mock.patch.object(ar, "_exec", side_effect=fake_exec):
            res = ar.run(batch, previous_sha=_H0, dry_run=False, is_enabled=lambda: True, dm_sender=lambda _: (True, None))
        self.assertEqual((res["status"], res["failed_stage"], res["failed_reason"]), ("failed", "preflight_live", "/live reported live:true"))
        self.assertEqual(stages, ["report_issue"])
        self.assertIn("| failed | preflight_live: /live reported live:true |", issue_bodies[0])

    def test_configured_auto_release_health_url_wins_over_railway_ssh(self):
        marker = Path(self.tmp.name) / "ssh_called"
        _write_fake_railway(self.bin_dir, f"""
import pathlib, sys
pathlib.Path({str(marker)!r}).write_text("called", encoding="utf-8")
sys.stderr.write("should not be invoked\\n")
sys.exit(1)
""")
        seen_urls = []

        def fake_http(url, body=None, hdrs=None):
            seen_urls.append(url)
            return {"sourceSha": _H0} if url.endswith("/health") else {"live": False}

        batch = ar.plan([{"pr": 786, "head": _H1, "merged_at": 1240}])[0]
        with mock.patch.dict(os.environ, {"AUTO_RELEASE_HEALTH_URL": "https://alpha-trader.internal/"}), \
                mock.patch.object(ar, "_http_json", side_effect=fake_http), \
                mock.patch.object(ar, "_exec", return_value=(["gh"], True)):
            res = ar.run(
                batch,
                previous_sha=_H0,
                dry_run=False,
                repo_dir=str(Path(self.tmp.name) / "no-such-repo"),
                is_enabled=lambda: True,
                dm_sender=lambda _: (True, None),
            )
        # Reached preflight_checkout (passed preflight_live via HTTP) and never called railway ssh.
        self.assertEqual((res["status"], res["failed_stage"]), ("failed", "preflight_checkout"))
        self.assertEqual(seen_urls, ["https://alpha-trader.internal/health", "https://alpha-trader.internal/live"])
        self.assertFalse(marker.exists())

        # Failing configured URL fails closed with URL reason and still does not fall back to railway ssh.
        with mock.patch.dict(os.environ, {"AUTO_RELEASE_HEALTH_URL": "https://alpha-trader.internal"}), \
                mock.patch.object(ar, "_http_json", side_effect=urllib.error.URLError("dns error")), \
                mock.patch.object(ar, "_exec", return_value=(["gh"], True)):
            bad = ar.run(batch, previous_sha=_H0, dry_run=False, is_enabled=lambda: True, dm_sender=lambda _: (True, None))
        self.assertEqual((bad["status"], bad["failed_stage"]), ("failed", "preflight_live"))
        self.assertIn("health unreachable at configured health URL", bad["issue_table"])
        self.assertFalse(marker.exists())

    def test_one_row_per_attempt_across_retries_recovery_mid_wait_disable_and_multi_batch(self):
        # 1) Exhausting all 3 retries in drain_due(wait=True) posts exactly ONE #313 row and ONE DM.
        _write_fake_railway(self.bin_dir, """
import sys
sys.stderr.write("connection refused\\n")
sys.exit(1)
""")
        ar._mutate_state(lambda s: s.update(pending=[{"repo": ar.REPO, "branch": "main", "head": _H1, "pr": 774, "merged_at": 1000.0}]))
        issue_rows, dms, slept = [], [], []

        def rec_exec(stage, argv, **kw):
            if stage == "report_issue":
                issue_rows.append(argv[-1])
            return list(argv), True

        with mock.patch.object(ar, "_exec", side_effect=rec_exec):
            results = ar.drain_due(
                wait=True,
                now_fn=lambda: 2000.0,
                sleep=slept.append,
                dm_sender=lambda line: (dms.append(line) or True, None),
            )
        self.assertEqual(len(results), ar.MAX_PREFLIGHT_RETRIES)
        self.assertEqual(len(slept), ar.MAX_PREFLIGHT_RETRIES - 1)
        self.assertEqual((len(issue_rows), len(dms)), (1, 1))
        self.assertIn("preflight_live: health unreachable over railway ssh: connection refused", issue_rows[0])

        # 2) Mid-wait state change: enabled() turns False during retry sleep -> flushes deferred failure ONCE.
        ar._mutate_state(lambda s: s.update(pending=[{"repo": ar.REPO, "branch": "main", "head": _H2, "pr": 780, "merged_at": 1000.0}]))
        issue_rows2, dms2 = [], []
        en = iter([True, True, True, False])
        with mock.patch.object(ar, "enabled", side_effect=lambda: next(en)), \
                mock.patch.object(ar, "_exec", side_effect=lambda st, argv, **kw: (issue_rows2.append(argv[-1]) if st == "report_issue" else None) or (list(argv), True)):
            res2 = ar.drain_due(
                wait=True,
                now_fn=lambda: 2000.0,
                sleep=lambda _: None,
                dm_sender=lambda line: (dms2.append(line) or True, None),
            )
        self.assertEqual(len(res2), 1)
        self.assertEqual((len(issue_rows2), len(dms2)), (1, 1))
        self.assertIn("preflight_live: health unreachable over railway ssh: connection refused", issue_rows2[0])

        # 3) Partial failure then recovery on retry + multi-PR batch -> ONE passed row total.
        h3 = "d" * 40
        ar._mutate_state(lambda s: s.update(pending=[
            {"repo": ar.REPO, "branch": "main", "head": _H1, "pr": 784, "merged_at": 3000.0},
            {"repo": ar.REPO, "branch": "main", "head": h3, "pr": 785, "merged_at": 3100.0},
        ]))
        health_seq = iter([(None, None), ({"sourceSha": _H0}, {"live": False})])
        issue_rows3, dms3 = [], []
        res3 = ar.drain_due(
            wait=True,
            now_fn=lambda: 4000.0,
            sleep=lambda _: None,
            health_reader=lambda: next(health_seq),
            runner=lambda st, cmd: (issue_rows3.append(cmd[-1]) if st == "report_issue" else None) or True,
            dm_sender=lambda line: (dms3.append(line) or True, None),
        )
        self.assertEqual([r["status"] for r in res3], ["failed", "passed"])
        self.assertEqual((len(issue_rows3), len(dms3)), (1, 1))
        self.assertIn("#784, #785", issue_rows3[0])
        self.assertIn("| passed |", issue_rows3[0])

        # 4) Multi-batch: prior 2 failures on batch A mean try 1 hits cap and advances to batch B -> 1 row each.
        h4, h5 = "e" * 40, "f" * 40
        for _ in range(ar.MAX_PREFLIGHT_RETRIES - 1):
            journal.emit("auto_release_preflight_failed", "auto_release", repo=ar.REPO, head=h4, status="failed", failed_stage="preflight_live")
        ar._mutate_state(lambda s: s.update(pending=[
            {"repo": ar.REPO, "branch": "main", "head": h4, "pr": 790, "merged_at": 5000.0},
            {"repo": ar.REPO, "branch": "main", "head": h5, "pr": 791, "merged_at": 6000.0},
        ]))
        seq_multi = iter([({"sourceSha": _H0}, {"live": True}), ({"sourceSha": _H0}, {"live": False})])
        issue_rows4, dms4 = [], []
        res4 = ar.drain_due(
            wait=True,
            now_fn=lambda: 7000.0,
            sleep=lambda _: None,
            health_reader=lambda: next(seq_multi),
            runner=lambda st, cmd: (issue_rows4.append(cmd[-1]) if st == "report_issue" else None) or True,
            dm_sender=lambda line: (dms4.append(line) or True, None),
        )
        self.assertEqual([(r["head"], r["status"]) for r in res4], [(h4, "failed"), (h5, "passed")])
        self.assertEqual((len(issue_rows4), len(dms4)), (2, 2))
        self.assertIn("preflight_live: /live reported live:true", issue_rows4[0])
        self.assertIn("| passed |", issue_rows4[1])

    def test_partial_ssh_failure_bad_json_timeout_allowlist_and_reconcile(self):
        # 1) Partial failure: /health succeeds, /live fails over railway ssh.
        _write_fake_railway(self.bin_dir, f"""
import json, sys
joined = " ".join(sys.argv[1:])
if "/health" in joined:
    print(json.dumps({{"sourceSha": {_H0!r}}}))
else:
    sys.stderr.write("live endpoint refused\\n")
    sys.exit(1)
""")
        h, lv, err = ar._read_health_ssh()
        self.assertEqual((h, lv), (None, None))
        self.assertEqual(err, "/live unreachable over railway ssh: live endpoint refused")

        # 2) Bad JSON and non-object JSON fail closed with specific reasons.
        _write_fake_railway(self.bin_dir, "print('<html>502</html>')\n")
        self.assertEqual(ar._read_health_ssh(), (None, None, "health returned invalid JSON over railway ssh"))

        _write_fake_railway(self.bin_dir, "print('[1, 2]')\n")
        self.assertEqual(ar._read_health_ssh(), (None, None, "health returned non-object JSON over railway ssh"))

        # 3) Timeout produces clean single-line reason.
        with mock.patch.object(ar.subprocess, "run", side_effect=subprocess.TimeoutExpired(["railway"], 30)):
            self.assertEqual(ar._read_health_ssh(), (None, None, "health unreachable over railway ssh: timed out after 30s"))

        # 4) Command allowlist allows only the two hardcoded SSH health commands and rejects arbitrary SSH commands.
        self.assertEqual(ar._check_cmd(ar.RW_SSH_CMDS["/health"]), list(ar.RW_SSH_CMDS["/health"]))
        self.assertEqual(ar._check_cmd(ar.RW_SSH_CMDS["/live"]), list(ar.RW_SSH_CMDS["/live"]))
        for bad_cmd in (
            ["railway", "ssh", "--project", ar.PROJECT, "--service", ar.SERVICE, "--environment", "production", "--", "env"],
            ["railway", "ssh", "--project", "other", "--service", ar.SERVICE, "--environment", "production", "--", "sh", "-c", "true"],
        ):
            with self.assertRaises(ValueError):
                ar._check_cmd(bad_cmd)

        # 5) reconcile() with no health_url reads serving SHA via railway ssh.
        _write_fake_railway(self.bin_dir, f"""
import json, sys
joined = " ".join(sys.argv[1:])
print(json.dumps({{"sourceSha": {_H0!r}}} if "/health" in joined else {{"live": False}}))
""")
        self.assertIsNotNone(ar._emit_durable("auto_release_started", repo=ar.REPO, head=_H1, previous_sha=_H0, phase="deploy"))
        rec = ar.reconcile(deploy_status_reader=lambda: "idle")
        self.assertEqual((rec["status"], rec["resolved"][0]["outcome"]), ("reconciled", "aborted_before_deploy"))


if __name__ == "__main__":
    unittest.main()
