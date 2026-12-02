"""Proof tests for wiring verify_fix.py into lane_driver.py (MO-1449 / MO-1475)."""
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "coordinator" / "overnight", ROOT / "coordinator" / "bin"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import lane_driver as lane  # noqa: E402
import verify_fix as vf  # noqa: E402

BASE_TS = 1795600000.0  # 2026-11-25 UTC
REPO = "shyamsivakumar/mac-ops"
REPO2 = "shyamsivakumar/strategy-replay-workbench"


def _write_jsonl(path, rows):
    with open(path, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write((row if isinstance(row, str) else json.dumps(row)) + "\n")


def _row(ts, event="close_failed", repo=REPO, **data):
    return {"v": 1, "ts": ts, "event": event, "repo": repo, "data": data}


def _journal_rows(jdir):
    rows = []
    for path in sorted(Path(jdir).glob("events-*.jsonl")):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    return rows


def _install_fake_gh(root):
    bin_dir = root / "bin"
    bin_dir.mkdir(exist_ok=True)
    log_path = root / "gh-calls.jsonl"
    gh_path = bin_dir / "gh"
    gh_path.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        f"log = {str(log_path)!r}\n"
        "argv = sys.argv[1:]\n"
        "with open(log, 'a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps(argv) + '\\n')\n"
        "if argv[:2] == ['api', 'rate_limit']:\n"
        "    print(json.dumps({'resources': {'core': {'remaining': 4999}, 'graphql': {'remaining': 4999}}}))\n"
        "    sys.exit(0)\n"
        "if argv[:2] == ['issue', 'reopen']:\n"
        "    if os.environ.get('FAKE_GH_REOPEN_FAIL'):\n"
        "        sys.stderr.write('gh reopen failed\\n')\n"
        "        sys.exit(1)\n"
        "    sys.exit(0)\n"
        "sys.stderr.write(f'unexpected gh call: {argv}\\n')\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    gh_path.chmod(gh_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return bin_dir, log_path


def _read_gh_calls(log_path):
    if not log_path.is_file():
        return []
    return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]


class VerifyFixWiredProofTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.jdir = self.root / "journal"
        self.jdir.mkdir()
        self.bin_dir, self.gh_log = _install_fake_gh(self.root)
        self._env = patch.dict(os.environ, {
            "COORD_JOURNAL_DIR": str(self.jdir),
            "PATH": f"{self.bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        })
        self._env.start()
        self._dry = patch.object(lane, "DRY", False)
        self._dry.start()

    def tearDown(self):
        self._dry.stop()
        self._env.stop()
        self.tmp.cleanup()

    def _issue_reader(self, issues):
        calls = []

        def fake_read_json(cmd, fresh=False):
            calls.append((cmd, fresh))
            if cmd[:3] == ["gh", "issue", "view"]:
                num = int(cmd[3])
                repo = cmd[cmd.index("-R") + 1]
                key = (repo, num)
                if key not in issues:
                    raise RuntimeError(f"issue not found: {repo}#{num}")
                val = issues[key]
                if isinstance(val, Exception):
                    raise val
                return val
            raise AssertionError(f"unexpected read_json: {cmd}")

        return fake_read_json, calls

    def test_fixed_ticket_journaled_and_left_closed_once(self):
        head = "a" * 40
        _write_jsonl(self.jdir / "events-2026-11.jsonl", [
            _row(BASE_TS - 48 * 3600, "close_failed", check="scope"),
            _row(BASE_TS - 24 * 3600, "close_failed", check="scope"),
            _row(BASE_TS - 12 * 3600, "close_failed", check="scope"),
        ])
        ledger = {}
        with patch.object(lane, "after_merge"), patch.object(lane, "settle_ticket_threads"), \
             patch.object(lane, "fast_forward_main"), patch.dict(lane.CFG, {REPO: {"key": "MO"}}):
            ok = lane.close_after_merge(REPO, 200, head, "101", {"threadId": "g1"}, ledger, merged_at=BASE_TS)
        self.assertTrue(ok)
        vkey = f"verify-fix:{REPO}#101:{head}"
        self.assertEqual(ledger[vkey]["status"], "pending")

        reader, view_calls = self._issue_reader({
            (REPO, 101): {"body": "## Goal\nFix scope\nFault: close_failed check=scope\n", "state": "CLOSED"},
        })
        with patch.object(lane, "read_json", side_effect=reader):
            lane.check_verify_fixes(ledger, now=BASE_TS + 72 * 3600)
            lane.check_verify_fixes(ledger, now=BASE_TS + 96 * 3600)

        self.assertEqual(len(view_calls), 1)
        self.assertTrue(view_calls[0][1])
        self.assertEqual(ledger[vkey]["status"], vf.FIXED)
        self.assertFalse(ledger[vkey]["reopened"])
        reopens = [c for c in _read_gh_calls(self.gh_log) if c[:2] == ["issue", "reopen"]]
        self.assertEqual(reopens, [])

        results = [r for r in _journal_rows(self.jdir) if r.get("event") == "verify_fix_result"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["ticket"], 101)
        self.assertEqual(results[0]["data"]["verdict"], vf.FIXED)
        self.assertFalse(results[0]["data"]["reopened"])
        self.assertEqual(results[0]["data"]["before_count"], 3)
        self.assertEqual(results[0]["data"]["after_count"], 0)

    def test_not_fixed_reopened_once_with_numbers_no_reopen_loop(self):
        head1, head2 = "b" * 40, "c" * 40
        _write_jsonl(self.jdir / "events-2026-11.jsonl", [
            _row(BASE_TS - 48 * 3600, "round_cap"),
            _row(BASE_TS - 24 * 3600, "round_cap"),
            _row(BASE_TS - 12 * 3600, "round_cap"),
            _row(BASE_TS + 12 * 3600, "round_cap"),
            _row(BASE_TS + 36 * 3600, "round_cap"),
            _row(BASE_TS + 60 * 3600, "round_cap"),
            _row(BASE_TS + 120 * 3600, "round_cap"),
            _row(BASE_TS + 140 * 3600, "round_cap"),
            _row(BASE_TS + 160 * 3600, "round_cap"),
        ])
        ledger = {}
        lane.record_verify_fix(REPO, 201, head1, "102", ledger, merged_at=BASE_TS)
        reader, _ = self._issue_reader({
            (REPO, 102): {"body": "Fault: `round_cap`\n", "state": "CLOSED"},
        })
        with patch.object(lane, "read_json", side_effect=reader):
            lane.check_verify_fixes(ledger, now=BASE_TS + 72 * 3600)
            # Second pass on the same merge must not recheck or reopen
            lane.check_verify_fixes(ledger, now=BASE_TS + 80 * 3600)

        reopens = [c for c in _read_gh_calls(self.gh_log) if c[:2] == ["issue", "reopen"]]
        self.assertEqual(len(reopens), 1)
        self.assertEqual(reopens[0][:5], ["issue", "reopen", "102", "-R", REPO])
        comment = reopens[0][reopens[0].index("--comment") + 1]
        self.assertIn("Before (72.0h): 3", comment)
        self.assertIn("After (72.0h): 3", comment)
        self.assertIn("/d)", comment)
        self.assertEqual(ledger[f"verify-fix:{REPO}#102:{head1}"]["status"], vf.NOT_FIXED)
        self.assertEqual(ledger[f"verify-fix-reopened:{REPO}#102"], head1)

        # Even if the same ticket is fixed/merged again with a new head (or ledger reset), never reopen loop
        fresh_ledger = {}
        lane.record_verify_fix(REPO, 202, head2, "102", fresh_ledger, merged_at=BASE_TS + 100 * 3600)
        with patch.object(lane, "read_json", side_effect=reader):
            lane.check_verify_fixes(fresh_ledger, now=BASE_TS + 172 * 3600)

        reopens_after = [c for c in _read_gh_calls(self.gh_log) if c[:2] == ["issue", "reopen"]]
        self.assertEqual(len(reopens_after), 1)
        self.assertEqual(fresh_ledger[f"verify-fix:{REPO}#102:{head2}"]["status"], vf.NOT_FIXED)
        self.assertFalse(fresh_ledger[f"verify-fix:{REPO}#102:{head2}"]["reopened"])

    def test_ticket_without_fault_line_is_skipped(self):
        head = "d" * 40
        ledger = {}
        lane.record_verify_fix(REPO, 203, head, "103", ledger, merged_at=BASE_TS)
        lane.record_verify_fix(REPO, 204, head, "104", ledger, merged_at=BASE_TS)
        reader, view_calls = self._issue_reader({
            (REPO, 103): {"body": "## Goal\nRegular ticket mentioning Fault: mid-sentence only.\n", "state": "CLOSED"},
            (REPO, 104): {"body": "## Goal\nBlank fault line\nFault:   \n", "state": "CLOSED"},
        })
        with patch.object(lane, "read_json", side_effect=reader), \
             patch.object(lane, "_run_verify_fix") as run_vf:
            lane.check_verify_fixes(ledger, now=BASE_TS + 72 * 3600)
            lane.check_verify_fixes(ledger, now=BASE_TS + 96 * 3600)

        run_vf.assert_not_called()
        self.assertEqual(len(view_calls), 2)
        self.assertEqual(ledger[f"verify-fix:{REPO}#103:{head}"]["status"], "skipped")
        self.assertEqual(ledger[f"verify-fix:{REPO}#104:{head}"]["status"], "skipped")
        self.assertEqual(_read_gh_calls(self.gh_log), [])

    def test_too_early_never_reopens_and_retries_on_mid_wait_state_change(self):
        head = "e" * 40
        jfile = self.jdir / "events-2026-11.jsonl"
        _write_jsonl(jfile, [
            _row(BASE_TS - 20 * 3600, "launch_failed", error="thread_not_found"),
            _row(BASE_TS + 20 * 3600, "launch_failed", error="thread_not_found"),
        ])
        bad_file = self.jdir / "events-2026-10.jsonl"
        bad_file.write_bytes(b"\xff\xfe\x00broken\n")

        ledger = {}
        lane.record_verify_fix(REPO, 205, head, "105", ledger, merged_at=BASE_TS)
        reader, view_calls = self._issue_reader({
            (REPO, 105): {"body": "Fault: launch_failed error~=thread_not_found\n", "state": "CLOSED"},
        })

        # 1) Before 72h window has elapsed -> no view, no verify_fix, no reopen
        with patch.object(lane, "read_json", side_effect=reader):
            lane.check_verify_fixes(ledger, now=BASE_TS + 24 * 3600)
        self.assertEqual(view_calls, [])
        self.assertEqual(ledger[f"verify-fix:{REPO}#105:{head}"]["status"], "pending")

        # 2) After 72h, unreadable journal file causes verify_fix -> too early; stays pending, never reopens
        with patch.object(lane, "read_json", side_effect=reader):
            lane.check_verify_fixes(ledger, now=BASE_TS + 72 * 3600)
            lane.check_verify_fixes(ledger, now=BASE_TS + 73 * 3600)
        self.assertEqual(ledger[f"verify-fix:{REPO}#105:{head}"]["status"], "pending")
        self.assertEqual([c for c in _read_gh_calls(self.gh_log) if c[:2] == ["issue", "reopen"]], [])
        early_rows = [r for r in _journal_rows(self.jdir) if r.get("event") == "verify_fix_result"]
        self.assertEqual(len(early_rows), 1)
        self.assertEqual(early_rows[0]["data"]["verdict"], vf.TOO_EARLY)

        # 3) Mid-wait state change: unreadable file cleared -> retry resolves to not fixed and reopens once
        bad_file.unlink()
        with patch.object(lane, "read_json", side_effect=reader):
            lane.check_verify_fixes(ledger, now=BASE_TS + 74 * 3600)
        self.assertEqual(ledger[f"verify-fix:{REPO}#105:{head}"]["status"], vf.NOT_FIXED)
        reopens = [c for c in _read_gh_calls(self.gh_log) if c[:2] == ["issue", "reopen"]]
        self.assertEqual(len(reopens), 1)
        self.assertEqual(reopens[0][2], "105")

        # 4) Mid-wait manual reopen: if issue is already OPEN, check journals verdict without reopening
        head_open = "f" * 40
        lane.record_verify_fix(REPO, 206, head_open, "106", ledger, merged_at=BASE_TS)
        reader_open, _ = self._issue_reader({
            (REPO, 106): {"body": "Fault: launch_failed error~=thread_not_found\n", "state": "OPEN"},
        })
        with patch.object(lane, "read_json", side_effect=reader_open):
            lane.check_verify_fixes(ledger, now=BASE_TS + 72 * 3600)
        self.assertEqual(ledger[f"verify-fix:{REPO}#106:{head_open}"]["status"], vf.NOT_FIXED)
        self.assertFalse(ledger[f"verify-fix:{REPO}#106:{head_open}"]["reopened"])
        self.assertEqual(len([c for c in _read_gh_calls(self.gh_log) if c[:2] == ["issue", "reopen"]]), 1)

    def test_verify_fix_error_journaled_and_partial_failure_isolates_tickets(self):
        head = "1" * 40
        _write_jsonl(self.jdir / "events-2026-11.jsonl", [
            _row(BASE_TS - 12 * 3600, "round_cap"),
            _row(BASE_TS + 12 * 3600, "round_cap"),
        ])
        ledger = {
            f"verify-fix:bad repo; rm -rf#1:{head}": {
                "repo": "bad repo; rm -rf", "pr": 1, "head": head, "ticket": 1,
                "merged_at": BASE_TS, "status": "pending",
            },
        }
        lane.record_verify_fix(REPO, 207, head, "107", ledger, merged_at=BASE_TS)
        lane.record_verify_fix(REPO, 208, head, "108", ledger, merged_at=BASE_TS)
        lane.record_verify_fix(REPO, 209, head, "109", ledger, merged_at=BASE_TS)

        reader, _ = self._issue_reader({
            (REPO, 107): {"body": "Fault: bad event name!\n", "state": "CLOSED"},
            (REPO, 108): RuntimeError("gh issue view 502"),
            (REPO, 109): {"body": "Fault signature: round_cap\n", "state": "CLOSED"},
        })
        with patch.object(lane, "read_json", side_effect=reader):
            lane.check_verify_fixes(ledger, now=BASE_TS + 72 * 3600)

        self.assertEqual(ledger[f"verify-fix:bad repo; rm -rf#1:{head}"]["status"], "error")
        self.assertEqual(ledger[f"verify-fix:{REPO}#107:{head}"]["status"], "error")
        self.assertEqual(ledger[f"verify-fix:{REPO}#108:{head}"]["status"], "error")
        self.assertEqual(ledger[f"verify-fix:{REPO}#109:{head}"]["status"], vf.NOT_FIXED)
        self.assertTrue(ledger[f"verify-fix:{REPO}#109:{head}"]["reopened"])

        reopens = [c for c in _read_gh_calls(self.gh_log) if c[:2] == ["issue", "reopen"]]
        self.assertEqual([c[2] for c in reopens], ["109"])

        by_ticket = {r["ticket"]: r for r in _journal_rows(self.jdir) if r.get("event") == "verify_fix_result"}
        for bad_ticket in (1, 107, 108):
            self.assertEqual(by_ticket[bad_ticket]["data"]["verdict"], "error")
            self.assertFalse(by_ticket[bad_ticket]["data"]["reopened"])
            self.assertTrue(by_ticket[bad_ticket]["data"]["error"])
        self.assertEqual(by_ticket[109]["data"]["verdict"], vf.NOT_FIXED)
        self.assertTrue(by_ticket[109]["data"]["reopened"])

        # Malformed non-JSON output from verify_fix is also journaled as error without reopening
        lane.record_verify_fix(REPO, 210, head, "110", ledger, merged_at=BASE_TS)
        reader_bad_json, _ = self._issue_reader({(REPO, 110): {"body": "Fault: round_cap\n", "state": "CLOSED"}})
        with patch.object(lane, "read_json", side_effect=reader_bad_json), \
             patch.object(lane.subprocess, "run", return_value=subprocess.CompletedProcess(["vf"], 0, "not-json", "")):
            lane.check_verify_fixes(ledger, now=BASE_TS + 72 * 3600)
        self.assertEqual(ledger[f"verify-fix:{REPO}#110:{head}"]["status"], "error")

    def test_run_pass_multi_repo_tickets_and_dry_run_writes_nothing(self):
        head = "2" * 40
        _write_jsonl(self.jdir / "events-2026-11.jsonl", [
            _row(BASE_TS - 24 * 3600, "close_failed", repo=REPO, check="scope"),
            _row(BASE_TS - 24 * 3600, "round_cap", repo=REPO2),
            _row(BASE_TS + 24 * 3600, "round_cap", repo=REPO2),
        ])
        ledger = {}
        lane.record_verify_fix(REPO, 301, head, "201", ledger, merged_at=BASE_TS)
        lane.record_verify_fix(REPO2, 302, head, "202", ledger, merged_at=BASE_TS)
        lane.record_verify_fix(REPO, 303, head, "203", ledger, merged_at=BASE_TS)
        lane.record_verify_fix(REPO, 304, head, "204", ledger, merged_at=BASE_TS + 60 * 3600)

        reader, _ = self._issue_reader({
            (REPO, 201): {"body": "Fault: close_failed check=scope\n", "state": "CLOSED"},
            (REPO2, 202): {"body": "Fault: round_cap\n", "state": "CLOSED"},
            (REPO, 203): {"body": "No fault line here\n", "state": "CLOSED"},
            (REPO, 204): {"body": "Fault: round_cap\n", "state": "CLOSED"},
        })

        # Dry run writes nothing (no ledger change, no journal rows, no reopen)
        before_snapshot = json.dumps(ledger, sort_keys=True)
        with patch.object(lane, "DRY", True), patch.object(lane, "read_json", side_effect=reader):
            lane.check_verify_fixes(ledger, now=BASE_TS + 72 * 3600)
        self.assertEqual(json.dumps(ledger, sort_keys=True), before_snapshot)
        self.assertEqual([r for r in _journal_rows(self.jdir) if r.get("event") == "verify_fix_result"], [])
        self.assertEqual(_read_gh_calls(self.gh_log), [])

        # Live run_pass invokes check_verify_fixes across active repos
        snapshot = {"tickets": [], "repos": {REPO: {"prs": [], "issues": []}, REPO2: {"prs": [], "issues": []}}}
        cfg = {REPO: {"key": "MO", "build": "here"}, REPO2: {"key": "SRW", "build": "here"}}
        with patch.object(lane, "LANE_REPOS", [REPO, REPO2]), patch.object(lane, "MERGE_REPOS", []), \
             patch.object(lane, "CFG", cfg), \
             patch.object(lane, "watchdog"), patch.object(lane, "drift_ff"), \
             patch.object(lane, "watch_merges", return_value=set(cfg)), \
             patch.object(lane, "board_snapshot", return_value=snapshot), \
             patch.object(lane, "busy", return_value=""), \
             patch.object(lane, "settle_merged_prs"), \
             patch.object(lane, "recover_dead_runs"), patch.object(lane, "settle_idle_completed"), \
             patch.object(lane, "stall_receipts", return_value={}), \
             patch.object(lane, "check_experiments"), \
             patch.object(lane, "read_json", side_effect=reader), \
             patch.object(lane.time, "time", return_value=BASE_TS + 72 * 3600):
            lane.run_pass(ledger)

        self.assertEqual(ledger[f"verify-fix:{REPO}#201:{head}"]["status"], vf.FIXED)
        self.assertEqual(ledger[f"verify-fix:{REPO2}#202:{head}"]["status"], vf.NOT_FIXED)
        self.assertTrue(ledger[f"verify-fix:{REPO2}#202:{head}"]["reopened"])
        self.assertEqual(ledger[f"verify-fix:{REPO}#203:{head}"]["status"], "skipped")
        self.assertEqual(ledger[f"verify-fix:{REPO}#204:{head}"]["status"], "pending")
        reopens = [c for c in _read_gh_calls(self.gh_log) if c[:2] == ["issue", "reopen"]]
        self.assertEqual(len(reopens), 1)
        self.assertEqual(reopens[0][:5], ["issue", "reopen", "202", "-R", REPO2])

    def test_settle_merged_prs_records_merged_at_for_verify_fix(self):
        head = "3" * 40
        merged_iso = "2026-12-01T12:00:00Z"
        merged_ts = vf.parse_ts(merged_iso)
        ledger = {}
        merged_prs = [{"number": 400, "headRefOid": head, "body": "Refs #300", "mergedAt": merged_iso, "baseRefName": "main"}]
        with patch.object(lane, "CFG", {REPO: {"key": "MO"}}), \
             patch.object(lane, "SNAPSHOT", {"repos": {REPO: {"issues": [{"number": 300, "labels": []}]}}}), \
             patch.object(lane, "run", return_value=json.dumps(merged_prs)), \
             patch.object(lane, "gate_verdict", return_value=("PASS", {"threadId": "g-settle"}, "")), \
             patch.object(lane, "after_merge"), \
             patch.object(lane, "settle_ticket_threads"), \
             patch.object(lane, "fast_forward_main"), \
             patch.object(lane.time, "time", return_value=merged_ts + 3600):
            lane.settle_merged_prs(REPO, ledger)
        vkey = f"verify-fix:{REPO}#300:{head}"
        self.assertIn(vkey, ledger)
        self.assertEqual(ledger[vkey]["status"], "pending")
        self.assertEqual(ledger[vkey]["merged_at"], merged_ts)
        self.assertEqual(ledger[vkey]["ticket"], 300)

    def test_self_review_guards_empty_fault_non_dict_journal_key_and_repo_scope(self):
        # 1) Empty Fault: (LF or CRLF) must not consume the next line; CRLF-terminated Fault: must match
        self.assertIsNone(lane.parse_fault_signature("Fault:\nmerge_failed\n"))
        self.assertIsNone(lane.parse_fault_signature("Fault:\r\nmerge_failed\r\n"))
        self.assertIsNone(lane.parse_fault_signature("Fault:   \t\r\nround_cap\r\n"))
        self.assertEqual(lane.parse_fault_signature("  Fault:\tround_cap  \nother"), "round_cap")
        self.assertEqual(lane.parse_fault_signature("## Goal\r\nFault: round_cap\r\n## Next\r\n"), "round_cap")
        self.assertEqual(lane.parse_fault_signature("Fault signature: `close_failed check=scope` \r\n## Next\r\n"), "close_failed check=scope")

        # 2) Non-dict JSON lines (null, []) and non-dict data in journal must not abort verification
        head = "4" * 40
        _write_jsonl(self.jdir / "events-2026-12.jsonl", [
            "null",
            "[]",
            json.dumps({"v": 1, "ts": BASE_TS, "event": "verify_fix_result", "repo": REPO, "ticket": 401, "head": head, "data": []}),
            _row(BASE_TS - 24 * 3600, "round_cap"),
        ])

        # 3) Mismatched ledger key vs entry is journaled as error; out-of-scope/Ascend repos are skipped without gh calls
        ledger = {
            f"verify-fix:{REPO}#400:{head}": {
                "repo": REPO, "pr": 400, "head": head, "ticket": 999,
                "merged_at": BASE_TS, "status": "pending",
            },
            f"verify-fix:other/unrelated-repo#402:{head}": {
                "repo": "other/unrelated-repo", "pr": 402, "head": head, "ticket": 402,
                "merged_at": BASE_TS, "status": "pending",
            },
            f"verify-fix:ascend/action-underwriting-hub#403:{head}": {
                "repo": "ascend/action-underwriting-hub", "pr": 403, "head": head, "ticket": 403,
                "merged_at": BASE_TS, "status": "pending",
            },
        }
        lane.record_verify_fix(REPO, 401, head, "401", ledger, merged_at=BASE_TS)
        reader, view_calls = self._issue_reader({
            (REPO, 401): {"body": "## Goal\r\nFault: round_cap\r\n## Next\r\n", "state": "CLOSED"},
        })
        with patch.object(lane, "read_json", side_effect=reader):
            lane.check_verify_fixes(ledger, now=BASE_TS + 72 * 3600)

        self.assertEqual(ledger[f"verify-fix:{REPO}#400:{head}"]["status"], "error")
        self.assertEqual(ledger[f"verify-fix:other/unrelated-repo#402:{head}"]["status"], "pending")
        self.assertEqual(ledger[f"verify-fix:ascend/action-underwriting-hub#403:{head}"]["status"], "pending")
        self.assertEqual(ledger[f"verify-fix:{REPO}#401:{head}"]["status"], vf.FIXED)
        self.assertEqual(len(view_calls), 1)
        self.assertEqual(view_calls[0][0][3], "401")
        self.assertEqual(_read_gh_calls(self.gh_log), [])


if __name__ == "__main__":
    unittest.main()
