import argparse
import gzip
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
HILLCLIMB = ROOT / "coordinator/evals/hillclimb"
if str(HILLCLIMB) not in sys.path:
    sys.path.insert(0, str(HILLCLIMB))

from coordinator.bin import learner
import daily3

EV = ROOT / "evidence/MO-1911"


class DailyTraceLearnerTests(unittest.TestCase):
    def test_correction_is_not_an_incident(self):
        rows = [{"row_id": "c1", "ts": "2026-12-04T12:00:00Z", "role": "user", "text": "Why not use the existing report?"}]
        lessons = learner.daily_lessons(rows, "2026-12-04")
        self.assertEqual([x["category"] for x in lessons], ["correction"])
        report = learner.morning_report(rows, "2026-12-04")
        self.assertIn("Incidents found: Shyam=0 vs checks=0", report)

    def test_2026_12_04_replay_yields_all_seed_lessons_and_four_trends(self):
        rows = [json.loads(line) for line in (EV / "traces-2026-12-04-v2.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        by_id = {x["id"]: x for x in learner.daily_lessons(iter(rows), "2026-12-04")}
        for key, det in (("enqueue-bug-pattas", "shyam"), ("gate-cache-deadlock", "check"), ("review-over-3:shyamsivakumar/alpha-agent#715", "check"), ("partial-pr-closes-issue", "check"), ("lane-merged-held-pr", "unknown"), ("stale-busy-markers", "unknown")):
            self.assertIn(key, by_id)
            self.assertEqual(by_id[key]["caught_by"], det)
            self.assertTrue(by_id[key]["enforceable"] and by_id[key]["evidence"])
        self.assertGreaterEqual(by_id["review-over-3:shyamsivakumar/alpha-agent#715"]["rounds"], 10)
        report = learner.morning_report(iter(rows), "2026-12-04", unreadable=("amp: permission denied",), filed=("MO-1912",))
        for needle in ("## Top 5 Lessons", "shyamsivakumar/mac-ops#1805", "MO-1912", "Incidents found: Shyam=1 vs checks=3 (unknown=2)", "Miss-to-fix time: 218.4 min (n=1)", "Review rounds per PR: 14.00", "Wasted runs: 2", "amp: permission denied"):
            self.assertIn(needle, report)

    def test_causal_edge_cases_overflow_and_bad_input(self):
        for bad_day in ("2026-02-30", "bad", None, 20261204):
            with self.assertRaises(ValueError):
                learner.daily_lessons([], bad_day)
        self.assertEqual(learner.daily_lessons([None, "bad", {"ts": 10**400}, {"ts": True}, {"ts": float("nan")}, {"ts": "nope"}], "2026-12-04"), [])
        for case in json.loads((EV / "causal-cases.json").read_text(encoding="utf-8")):
            with self.subTest(case=case["name"]):
                by_id = {x["id"]: x for x in learner.daily_lessons(case["rows"], "2026-12-04")}
                for k, want in case["present"].items():
                    self.assertIn(k, by_id)
                    for field, val in want.items():
                        self.assertEqual(by_id[k][field], val)
                for k in case["absent"]:
                    self.assertNotIn(k, by_id)
                rep = learner.morning_report(case["rows"], "2026-12-04")
                for needle in case["report_in"]:
                    self.assertIn(needle, rep)

    def test_daily3_collects_files_once_handles_unreadable_partial_fail_dry_run_and_off_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            jdir = base / "journal"
            jdir.mkdir()
            (jdir / "events-2026-12.jsonl").write_text(
                (EV / "traces-2026-12-04-v2.jsonl").read_text(encoding="utf-8") + "{corrupt\n",
                encoding="utf-8",
            )
            seshi = base / "seshi"
            sdir = seshi / "owners/me/sessions/s1"
            sdir.mkdir(parents=True)
            (sdir / "metadata.json").write_text(json.dumps({"session_id": "s1", "native_session_id": "codex-dup", "updated_at": "2026-12-04T10:00:00Z", "source": "codex"}))
            with gzip.open(sdir / "trace.1.json.gz", "wt", encoding="utf-8") as gz:
                json.dump({"events": [{"role": "tool_call", "timestamp": "2026-12-04T10:01:00Z", "text": "gh pr list token=sk-secret1234567890abcd"}]}, gz)
            codex_dir = base / "codex"
            codex_dir.mkdir()
            (codex_dir / "codex-dup.jsonl").write_text(json.dumps({"timestamp": "2026-12-04T10:01:00Z", "role": "tool_call", "text": "sleep 30"}) + "\n")
            sources = {"journal": jdir, "seshi": seshi, "codex": codex_dir, "amp": base / "missing-amp"}
            ledger, report_path = base / "filed.jsonl", base / "morning-report-2026-12-04-v2.md"

            # Dry run writes nothing
            calls = []
            rc_dry, rep_dry, _, _ = daily3.run_daily_learner("2026-12-04", sources=sources, report_path=report_path, ledger_path=ledger, opener=lambda *a: calls.append(a), config={}, dry_run=True)
            self.assertEqual((rc_dry, calls, ledger.exists(), report_path.exists()), (0, [], False, False))
            self.assertNotIn("sk-secret1234567890abcd", rep_dry)
            self.assertIn("amp: missing", rep_dry)

            # Partial failure on one lesson still files all others and does not mark failed one filed
            failed_once = {"done": False}
            opened = []
            def flaky_opener(repo, title, body, labels):
                self.assertNotIn("sk-secret1234567890abcd", body)
                if not failed_once["done"] and "[gate-cache-deadlock]" in title:
                    failed_once["done"] = True
                    raise RuntimeError("transient network error")
                opened.append(title)
                return f"opened:{len(opened)}"

            rc1, rep1, lessons1, filed1 = daily3.run_daily_learner("2026-12-04", sources=sources, report_path=report_path, ledger_path=ledger, opener=flaky_opener, config={})
            enforceable = [x["id"] for x in lessons1 if x["enforceable"]]
            self.assertEqual(rc1, 1)
            self.assertTrue(report_path.is_file())
            self.assertIn("amp: missing", report_path.read_text(encoding="utf-8"))
            self.assertIn("ticket-open(gate-cache-deadlock)", rep1)
            self.assertEqual(len(filed1), len(enforceable) - 1)
            self.assertNotIn("rule-sleep-loop", [x["id"] for x in lessons1])  # codex-dup deduplicated against seshi

            # Second run retries ONLY the previously failed lesson and never double-files
            rc2, _, _, filed2 = daily3.run_daily_learner("2026-12-04", sources=sources, report_path=report_path, ledger_path=ledger, opener=flaky_opener, config={})
            self.assertEqual((rc2, filed2), (0, ["gate-cache-deadlock"]))

            # Third run files ZERO tickets
            rc3, _, _, filed3 = daily3.run_daily_learner("2026-12-04", sources=sources, report_path=report_path, ledger_path=ledger, opener=flaky_opener, config={})
            self.assertEqual((rc3, filed3), (0, []))
            self.assertEqual(len(opened), len(enforceable))

            # Off switch disables cleanly via config or env
            out = io.StringIO()
            with redirect_stdout(out):
                rc_off, rep_off, l_off, f_off = daily3.run_daily_learner("2026-12-04", sources=sources, report_path=base / "off.md", ledger_path=ledger, opener=flaky_opener, config={"dailyTraceLearner": "off"})
            self.assertEqual((rc_off, rep_off, l_off, f_off, (base / "off.md").exists()), (0, "", [], [], False))
            with mock.patch.dict(os.environ, {"DAILY_TRACE_LEARNER": "off"}), redirect_stdout(io.StringIO()):
                self.assertEqual(daily3.run_daily_learner("2026-12-04", sources=sources, config={})[0], 0)

            # Scheduled cmd_post with learn=True triggers run_daily_learner
            decisions = base / "decisions.json"
            decisions.write_text(json.dumps({"items": []}))
            with mock.patch.object(daily3, "DECISIONS", decisions), mock.patch.object(daily3, "GUESSES", base / "g.jsonl"), mock.patch.object(daily3, "BURST", base / "b.jsonl"), mock.patch.object(daily3, "run_daily_learner", return_value=(0, "ok", [], [])) as run_mock, redirect_stdout(io.StringIO()):
                self.assertEqual(daily3.cmd_post(argparse.Namespace(n=3, learn=True)), 0)
            run_mock.assert_called_once()


    def test_even_sized_miss_to_fix_median(self):
        rows_even = [
            {"row_id": "a1", "ts": "2026-12-04T10:00:00Z", "event": "round_cap", "repo": "o/r", "pr": 1, "data": {"reviews": 4}},
            {"row_id": "a2", "ts": "2026-12-04T10:10:00Z", "event": "merged", "repo": "o/r", "pr": 1, "data": {}},
            {"row_id": "b1", "ts": "2026-12-04T11:00:00Z", "event": "round_cap", "repo": "o/r", "pr": 2, "data": {"reviews": 4}},
            {"row_id": "b2", "ts": "2026-12-04T11:30:00Z", "event": "merged", "repo": "o/r", "pr": 2, "data": {}},
        ]
        self.assertIn("Miss-to-fix time: 20.0 min (n=2)", learner.morning_report(rows_even, "2026-12-04"))
        rows_odd = rows_even + [
            {"row_id": "c1", "ts": "2026-12-04T12:00:00Z", "event": "round_cap", "repo": "o/r", "pr": 3, "data": {"reviews": 4}},
            {"row_id": "c2", "ts": "2026-12-04T12:40:00Z", "event": "merged", "repo": "o/r", "pr": 3, "data": {}},
        ]
        self.assertIn("Miss-to-fix time: 30.0 min (n=3)", learner.morning_report(rows_odd, "2026-12-04"))

    def test_real_ticket_open_end_to_end_retry_dedup_and_failure_paths(self):
        import re, stat, subprocess

        fake_gh = f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
sp = Path(os.environ["TEST_GH_STATE"])
issues = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else []
args = sys.argv[1:]
if len(args) >= 2 and args[0] == "api" and "rate_limit" in args[1]:
    print(json.dumps({{"resources": {{"core": {{"remaining": 5000, "limit": 5000, "reset": 9999999999}}}}}}))
    sys.exit(0)
if len(args) >= 2 and args[0] == "api" and "/issues" in args[1]:
    print(json.dumps(issues if "page=1" in args[1] or "page=" not in args[1] else []))
    sys.exit(0)
if len(args) >= 2 and args[0] == "issue" and args[1] == "create":
    title = args[args.index("--title") + 1]
    body = args[args.index("--body") + 1]
    labels = args[args.index("--label") + 1] if "--label" in args else ""
    flaky = Path(os.environ["TEST_GH_FLAKY"])
    if flaky.exists() and "[gate-cache-deadlock]" in title:
        flaky.unlink()
        print("API rate limit exceeded", file=sys.stderr)
        sys.exit(1)
    num = len(issues) + 1
    issues.append({{"number": num, "title": title, "body": body, "labels": labels}})
    sp.write_text(json.dumps(issues), encoding="utf-8")
    print(f"https://replay.local/shyamsivakumar/mac-ops/issues/{{num}}")
    sys.exit(0)
sys.exit(2)
"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            bare, repo_dir = base / "origin.git", base / "repo"
            subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
            subprocess.run(["git", "clone", str(bare), str(repo_dir)], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo_dir), "checkout", "-b", "main"], check=True, capture_output=True)
            (repo_dir / "README.md").write_text("sandbox\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo_dir), "add", "README.md"], check=True, capture_output=True)
            git_env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@local",
                       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@local"}
            subprocess.run(["git", "-C", str(repo_dir), "commit", "-m", "init"], check=True, capture_output=True, env=git_env)
            subprocess.run(["git", "-C", str(repo_dir), "push", "-u", "origin", "main"], check=True, capture_output=True)

            bin_dir = base / "bin"
            bin_dir.mkdir()
            gh_bin = bin_dir / "gh"
            gh_bin.write_text(fake_gh, encoding="utf-8")
            gh_bin.chmod(gh_bin.stat().st_mode | stat.S_IXUSR)

            state_path, flaky_flag = base / "gh_issues.json", base / "fail_once"
            flaky_flag.write_text("1", encoding="utf-8")
            jdir = base / "src_journal"
            jdir.mkdir()
            extra_long = json.dumps({"ts": 1796390000.0, "event": "round_cap", "repo": "shyamsivakumar/alpha-agent", "pr": 731, "data": {"reviews": 5}})
            (jdir / "events-2026-12.jsonl").write_text((EV / "traces-2026-12-04-v2.jsonl").read_text(encoding="utf-8") + extra_long + "\n", encoding="utf-8")
            ledger, report_path = base / "filed.jsonl", base / "morning-report.md"

            env_patch = {
                "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                "TEST_GH_STATE": str(state_path),
                "TEST_GH_FLAKY": str(flaky_flag),
                "TICKET_CACHE": str(base / "ticket_cache"),
                "COORD_JOURNAL_DIR": str(base / "coord_journal"),
                "COORDQ_TICKETS_CONFIG": str(ROOT / "coordinator/config/tickets.json"),
            }
            with mock.patch.dict(os.environ, env_patch):
                # Pass 1: real `coordinator/bin/ticket open` with one transient failure (partial failure)
                rc1, rep1, lessons1, filed1 = daily3.run_daily_learner(
                    "2026-12-04", sources={"journal": jdir}, report_path=report_path,
                    ledger_path=ledger, opener=None, config={}, repo_dir=repo_dir,
                )
                enforceable = [x["id"] for x in lessons1 if x["enforceable"]]
                self.assertEqual(rc1, 1)
                self.assertEqual(len(filed1), len(enforceable) - 1)
                self.assertIn("ticket-open(gate-cache-deadlock)", rep1)
                self.assertIn("MO-1 (", rep1)

                # Pass 2: retry files ONLY the failed lesson through real `ticket open`
                rc2, rep2, _, filed2 = daily3.run_daily_learner(
                    "2026-12-04", sources={"journal": jdir}, report_path=report_path,
                    ledger_path=ledger, opener=None, config={}, repo_dir=repo_dir,
                )
                self.assertEqual(rc2, 0)
                self.assertEqual(len(filed2), 1)
                self.assertIn("(gate-cache-deadlock)", filed2[0])
                self.assertIn(filed2[0], rep2)

                # Pass 3: replay creates ZERO duplicate tickets
                rc3, _, _, filed3 = daily3.run_daily_learner(
                    "2026-12-04", sources={"journal": jdir}, report_path=report_path,
                    ledger_path=ledger, opener=None, config={}, repo_dir=repo_dir,
                )
                self.assertEqual((rc3, filed3), (0, []))

                created = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertEqual(len(created), len(enforceable))
                proof_mods = set()
                for issue in created:
                    self.assertIn("Be empirical. Prove it empirically.", issue["body"])
                    self.assertIn("## Standing instruction", issue["body"])
                    m = re.search(r"tests\.(test_enforce_[a-z0-9_]+)", issue["body"])
                    self.assertIsNotNone(m)
                    proof_mods.add(m.group(1))
                # Multi-value long lesson IDs (#715 and #731) get distinct proof test modules
                self.assertEqual(len(proof_mods), len(enforceable))

                # Mid-wait state change (external writer appends to ledger) + bad/untrusted inputs
                daily3.append_jsonl(ledger, {"ts": daily3.now(), "day": "2026-12-04", "lesson_id": "pre-filed-mid-wait", "title": "t", "result": "ok"})
                bad_lessons = [
                    None,
                    {},
                    {"id": "   ", "enforceable": True},
                    {"id": "pre-filed-mid-wait", "enforceable": True, "title": "skip", "summary": "skip", "day": "2026-12-04"},
                    {"id": "bad\n## Fake", "enforceable": True, "title": "bad\n## Scope", "summary": "ok\n## CI", "day": "2026-12-04"},
                ]
                filed_bad, errs_bad = daily3.file_lessons(bad_lessons, ledger_path=ledger, opener=None, repo_dir=repo_dir)
                self.assertEqual(errs_bad, [])
                self.assertEqual(len(filed_bad), 1)
                self.assertIn("(bad ## Fake)", filed_bad[0])

                # Bytes stderr from TimeoutExpired is decoded cleanly
                with mock.patch.object(daily3.subprocess, "run", side_effect=subprocess.TimeoutExpired(["ticket"], 120, stderr=b"timed out bytes")):
                    filed_to, errs_to = daily3.file_lessons([{"id": "timeout-case", "enforceable": True, "title": "t", "summary": "s", "day": "2026-12-04"}], ledger_path=ledger, opener=None, repo_dir=repo_dir)
                self.assertEqual(filed_to, [])
                self.assertTrue(errs_to and "timed out bytes" in errs_to[0])

                # Failed ledger append after successful `ticket open` reconciles on retry (1 external issue, 1 recovered ledger row)
                before_n = len(json.loads(state_path.read_text(encoding="utf-8")))
                crash_lesson = [{"id": "crash-after-create", "enforceable": True, "title": "Crash after create", "summary": "disk full after create", "day": "2026-12-04"}]
                with mock.patch.object(daily3, "append_jsonl", side_effect=OSError("disk full")):
                    f_c1, e_c1 = daily3.file_lessons(crash_lesson, ledger_path=ledger, opener=None, repo_dir=repo_dir)
                self.assertEqual(f_c1, [])
                self.assertTrue(e_c1 and "disk full" in e_c1[0])
                self.assertEqual(len(json.loads(state_path.read_text(encoding="utf-8"))), before_n + 1)
                f_c2, e_c2 = daily3.file_lessons(crash_lesson, ledger_path=ledger, opener=None, repo_dir=repo_dir)
                self.assertEqual((f_c2, e_c2), ([], []))
                self.assertEqual(len(json.loads(state_path.read_text(encoding="utf-8"))), before_n + 1)
                reconciled = [r for r in daily3.read_jsonl(ledger) if r.get("lesson_id") == "crash-after-create"]
                self.assertEqual(len(reconciled), 1)
                self.assertEqual(reconciled[0].get("result"), "reconciled")

                # Summary containing "already has this title" on transient failure stays retryable and files once on recovery
                phrase_lesson = [{"id": "title-phrase-lesson", "enforceable": True, "title": "Enforce phrase check", "summary": "log says already has this title in prose", "day": "2026-12-04"}]
                flaky_flag.write_text("1", encoding="utf-8")
                gh_src = gh_bin.read_text(encoding="utf-8").replace("[gate-cache-deadlock]", "[title-phrase-lesson]")
                gh_bin.write_text(gh_src, encoding="utf-8")
                f_p1, e_p1 = daily3.file_lessons(phrase_lesson, ledger_path=ledger, opener=None, repo_dir=repo_dir)
                self.assertEqual(f_p1, [])
                self.assertTrue(e_p1 and "rate limit" in e_p1[0].lower())
                self.assertFalse(any(r.get("lesson_id") == "title-phrase-lesson" for r in daily3.read_jsonl(ledger)))
                f_p2, e_p2 = daily3.file_lessons(phrase_lesson, ledger_path=ledger, opener=None, repo_dir=repo_dir)
                self.assertEqual(e_p2, [])
                self.assertEqual(len(f_p2), 1)
                self.assertIn("(title-phrase-lesson)", f_p2[0])

                # Remote reconciliation failure fails closed without invoking `ticket open`
                before_fc = len(json.loads(state_path.read_text(encoding="utf-8")))
                with mock.patch.object(daily3, "_remote_lesson_titles", side_effect=RuntimeError("gh offline")):
                    f_fc, e_fc = daily3.file_lessons([{"id": "fail-closed-lesson", "enforceable": True, "title": "t", "summary": "s", "day": "2026-12-04"}], ledger_path=ledger, opener=None, repo_dir=repo_dir)
                self.assertEqual(f_fc, [])
                self.assertTrue(e_fc and "ticket-reconcile" in e_fc[0])
                self.assertEqual(len(json.loads(state_path.read_text(encoding="utf-8"))), before_fc)
                # Bytes stderr from ticket-open TimeoutExpired (after remote reconcile succeeds) is decoded cleanly
                with mock.patch.object(daily3, "_remote_lesson_titles", return_value={}), mock.patch.object(daily3.subprocess, "run", side_effect=subprocess.TimeoutExpired(["ticket"], 120, stderr=b"ticket open timed out")):
                    f_tto, e_tto = daily3.file_lessons([{"id": "timeout-open-case", "enforceable": True, "title": "t", "summary": "s", "day": "2026-12-04"}], ledger_path=ledger, opener=None, repo_dir=repo_dir)
                self.assertEqual(f_tto, [])
                self.assertTrue(e_tto and "ticket open timed out" in e_tto[0])

    def test_committed_2026_12_04_v3_replay_receipt_witnesses_filing(self):
        report = (EV / "morning-report-2026-12-04-v3.md").read_text(encoding="utf-8")
        row = next(line for line in report.splitlines() if line.startswith("- Tickets filed:"))
        filed_text = row.partition(":")[2].strip()
        self.assertNotIn(filed_text.lower(), ("", "none"))
        receipts = [json.loads(ln) for ln in (EV / "filing-receipt-2026-12-04.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
        ids = [r["lesson_id"] for r in receipts]
        self.assertEqual(len(ids), len(set(ids)))
        for seed in ("enqueue-bug-pattas", "gate-cache-deadlock", "review-over-3:shyamsivakumar/alpha-agent#715", "partial-pr-closes-issue", "lane-merged-held-pr", "stale-busy-markers"):
            self.assertIn(seed, ids)
            self.assertIn(f"({seed})", filed_text)
        for r in receipts:
            payload = json.loads(r["result"])
            self.assertEqual(payload["proof"], "red")
            self.assertTrue(r["key"].startswith("MO-"))

    def test_file_lessons_queries_remote_fresh_without_batch_cache(self):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ledger = base / "filed.jsonl"

            # Mid-wait state change + multi-value input: lesson-b appears remotely while lesson-a is opened
            remote_state = {"pre-existing": "MO-90: Pre-existing [pre-existing]"}
            reconcile_calls = []
            opened_titles = []

            def fake_remote(repo):
                reconcile_calls.append(repo)
                return dict(remote_state)

            def fake_run(cmd, **kwargs):
                title = cmd[cmd.index("--title") + 1]
                opened_titles.append(title)
                if "[lesson-a]" in title:
                    remote_state["lesson-a"] = f"MO-91: {title}"
                    remote_state["lesson-b"] = "MO-92: External mid-batch [lesson-b]"
                    out = json.dumps({"key": "MO-91", "title": f"MO-91: {title}", "url": "https://replay.local/91"})
                    return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
                raise AssertionError(f"unexpected duplicate ticket open: {title}")

            batch = [
                {"id": "pre-existing", "enforceable": True, "title": "Pre", "summary": "s", "day": "2026-12-04"},
                {"id": "lesson-a", "enforceable": True, "title": "Lesson A", "summary": "s", "day": "2026-12-04"},
                {"id": "lesson-b", "enforceable": True, "title": "Lesson B", "summary": "s", "day": "2026-12-04"},
            ]
            with mock.patch.object(daily3, "_remote_lesson_titles", side_effect=fake_remote), mock.patch.object(daily3.subprocess, "run", side_effect=fake_run):
                filed, errors = daily3.file_lessons(batch, ledger_path=ledger, opener=None)
            self.assertEqual((filed, errors), (["MO-91 (lesson-a)"], []))
            self.assertEqual(len(reconcile_calls), 3)
            self.assertEqual(len(opened_titles), 1)
            by_id = {r["lesson_id"]: r for r in daily3.read_jsonl(ledger)}
            self.assertEqual(by_id["pre-existing"]["result"], "reconciled")
            self.assertEqual(by_id["lesson-b"]["result"], "reconciled")
            self.assertEqual(by_id["lesson-b"]["title"], "MO-92: External mid-batch [lesson-b]")

            # Partial failure: reconcile succeeds for part-1 then fails on part-2; fails closed for part-2 and part-3
            ledger2 = base / "filed2.jsonl"
            part_calls = []
            def partial_remote(repo):
                if not part_calls:
                    part_calls.append(1)
                    return {}
                raise subprocess.TimeoutExpired(["gh"], 40, stderr=b"reconcile mid-batch timeout")
            def part_run(cmd, **kwargs):
                title = cmd[cmd.index("--title") + 1]
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"key": "MO-93", "title": f"MO-93: {title}"}), stderr="")
            partial_batch = [
                {"id": "part-1", "enforceable": True, "title": "Part 1", "summary": "s", "day": "2026-12-04"},
                {"id": "part-2", "enforceable": True, "title": "Part 2", "summary": "s", "day": "2026-12-04"},
                {"id": "part-3", "enforceable": True, "title": "Part 3", "summary": "s", "day": "2026-12-04"},
            ]
            with mock.patch.object(daily3, "_remote_lesson_titles", side_effect=partial_remote), mock.patch.object(daily3.subprocess, "run", side_effect=part_run) as run_mock:
                f_part, e_part = daily3.file_lessons(partial_batch, ledger_path=ledger2, opener=None)
            self.assertEqual(f_part, ["MO-93 (part-1)"])
            self.assertEqual(run_mock.call_count, 1)
            self.assertTrue(len(e_part) == 1 and "reconcile mid-batch timeout" in e_part[0])

            # Bad remote payload fails closed without invoking ticket open
            with mock.patch.object(daily3, "_remote_lesson_titles", return_value=None), mock.patch.object(daily3.subprocess, "run") as bad_run:
                f_bad, e_bad = daily3.file_lessons([{"id": "bad-remote", "enforceable": True, "title": "Bad", "summary": "s", "day": "2026-12-04"}], ledger_path=ledger2, opener=None)
            self.assertEqual(f_bad, [])
            self.assertEqual(bad_run.call_count, 0)
            self.assertTrue(len(e_bad) == 1 and "ticket-reconcile" in e_bad[0])

if __name__ == "__main__":
    unittest.main()
