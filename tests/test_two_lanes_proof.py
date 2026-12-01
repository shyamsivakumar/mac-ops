"""Empirical proof for LANES-2: bounded per-repo workers and 2 concurrent mac-ops lanes (Refs #1417)."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for _folder in ("coordinator/overnight", "coordinator/bin"):
    if str(ROOT / _folder) not in sys.path:
        sys.path.insert(0, str(ROOT / _folder))
import lane_driver as lane  # noqa: E402


def _load_script(name, relpath):
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / relpath))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class TwoLanesProofTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.journal_dir = Path(self.tmp.name) / "journal"
        self.env_patch = patch.dict(os.environ, {
            "COORD_JOURNAL_DIR": str(self.journal_dir),
            "COORDQ_DIR": str(Path(self.tmp.name) / "queue"),
        })
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.gates = []
        self.addCleanup(self._release_gates)

    def _new_gate(self):
        ev = threading.Event()
        self.gates.append(ev)
        return ev

    def _release_gates(self):
        for ev in self.gates:
            ev.set()

    def _journal_rows(self):
        if not self.journal_dir.is_dir():
            return []
        rows = []
        for path in sorted(self.journal_dir.glob("events-*.jsonl")):
            for line in path.read_text().splitlines():
                if line.strip():
                    rows.append(json.loads(line))
        return rows

    def test_injected_hang_in_one_repo_does_not_delay_other_repo_merge_or_start(self):
        hung_repo = "o/hung-repo"
        fast_repo = "o/fast-repo"
        hang_gate = self._new_gate()
        hung_entered = threading.Event()
        fast_events = {}

        pr_hung = {"number": 10, "state": "OPEN", "isDraft": False, "headRefOid": "a" * 40, "body": "Refs #1"}
        pr_fast = {"number": 20, "state": "OPEN", "isDraft": False, "headRefOid": "b" * 40, "body": "Refs #2"}
        snapshot = {
            "tickets": [{"repo": fast_repo, "number": 3, "key": "FR-3", "stage": "todo", "problems": []}],
            "repos": {
                hung_repo: {"prs": [pr_hung], "issues": []},
                fast_repo: {"prs": [pr_fast], "issues": []},
            },
        }

        def fake_act(repo, number, ledger):
            if repo == hung_repo:
                hung_entered.set()
                hang_gate.wait()  # injected hang that never returns during the pass
                return "#10 late"
            ledger[f"merged:{repo}#{number}"] = "merged"
            fast_events["merged_at"] = time.monotonic()
            return f"#{number}: merged"

        def fake_unstick(repo, ledger, excl=frozenset()):
            fast_events["unstick_at"] = time.monotonic()
            ledger[f"unstick:{repo}"] = "started #3"
            return "started #3"

        ledger = {}
        buf = io.StringIO()
        deadline = 0.25
        t0 = time.monotonic()
        with patch.object(lane, "REPO_WORKER_DEADLINE", deadline), \
             patch.object(lane, "LANE_REPOS", [hung_repo, fast_repo]), \
             patch.object(lane, "MERGE_REPOS", []), \
             patch.object(lane, "ORDER", {}), \
             patch.object(lane, "CFG", {
                 hung_repo: {"key": "HR", "projectId": "p-hung"},
                 fast_repo: {"key": "FR", "projectId": "p-fast"},
             }), \
             patch.object(lane, "DRY", False), \
             patch.object(lane, "watchdog"), \
             patch.object(lane, "drift_ff"), \
             patch.object(lane, "board_snapshot", return_value=snapshot), \
             patch.object(lane, "busy", return_value=""), \
             patch.object(lane, "stall_receipts", return_value={}), \
             patch.object(lane, "recover_dead_runs"), \
             patch.object(lane, "settle_merged_prs"), \
             patch.object(lane, "act_on_pr", side_effect=fake_act), \
             patch.object(lane, "unstick", side_effect=fake_unstick), \
             patch.object(lane, "check_experiments"), \
             contextlib.redirect_stdout(buf):
            lane.STALL_STATE = {}
            with self.assertRaises(RuntimeError) as ctx:
                lane.run_pass(ledger)
        elapsed = time.monotonic() - t0

        self.assertTrue(hung_entered.is_set())
        self.assertIn("1 item failures", str(ctx.exception))
        # Fast repo completed its merge + follow-up start immediately, well before the hung repo's deadline.
        self.assertIn("merged_at", fast_events)
        self.assertLess(fast_events["merged_at"] - t0, deadline * 0.8)
        self.assertLess(elapsed, deadline + 1.0)
        self.assertEqual(ledger.get(f"merged:{fast_repo}#20"), "merged")
        self.assertEqual(ledger.get(f"unstick:{fast_repo}"), "started #3")
        self.assertEqual(ledger.get("_item_failures"), 1)
        out = buf.getvalue()
        self.assertIn(f"ITEM ERROR repo={hung_repo} item=lane", out)
        self.assertIn("exit=timeout", out)
        self.assertIn("abandoned for this pass", out)
        rows = self._journal_rows()
        self.assertTrue(any(r.get("event") == "worker_timeout" and r.get("repo") == hung_repo for r in rows), rows)

    def test_abandoned_worker_cannot_corrupt_ledger_and_next_pass_retries(self):
        repo = "o/flaky-repo"
        hang_gate = self._new_gate()
        late_write_done = threading.Event()
        pass_no = {"n": 0}
        snapshot = {"tickets": [], "repos": {repo: {"prs": [], "issues": []}}}

        def fake_start_next(r, tickets, ledger, excl=frozenset()):
            if pass_no["n"] == 1:
                hang_gate.wait()
                ledger["late_corrupt"] = "must-not-leak"
                late_write_done.set()
                return "late"
            ledger["recovered"] = "pass-2-ok"
            return "started #9"

        ledger = {}
        common = [
            patch.object(lane, "REPO_WORKER_DEADLINE", 0.15),
            patch.object(lane, "LANE_REPOS", [repo]),
            patch.object(lane, "MERGE_REPOS", []),
            patch.object(lane, "ORDER", {}),
            patch.object(lane, "CFG", {repo: {"key": "FL", "projectId": "p-flaky"}}),
            patch.object(lane, "DRY", False),
            patch.object(lane, "watchdog"),
            patch.object(lane, "drift_ff"),
            patch.object(lane, "board_snapshot", return_value=snapshot),
            patch.object(lane, "busy", return_value=""),
            patch.object(lane, "stall_receipts", return_value={}),
            patch.object(lane, "recover_dead_runs"),
            patch.object(lane, "settle_merged_prs"),
            patch.object(lane, "start_next", side_effect=fake_start_next),
            patch.object(lane, "check_experiments"),
        ]
        with contextlib.ExitStack() as stack:
            for p in common:
                stack.enter_context(p)
            lane.STALL_STATE = {}
            pass_no["n"] = 1
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(RuntimeError):
                lane.run_pass(ledger)
            self.assertEqual(ledger.get("_item_failures"), 1)

            # Mid-wait / post-deadline unblock of the abandoned worker must not mutate the live ledger.
            with contextlib.redirect_stdout(io.StringIO()):
                hang_gate.set()
                self.assertTrue(late_write_done.wait(2.0))
            self.assertNotIn("late_corrupt", ledger)

            # Next pass tries the repo again and succeeds cleanly.
            pass_no["n"] = 2
            with contextlib.redirect_stdout(io.StringIO()):
                lane.run_pass(ledger)
            self.assertEqual(ledger.get("recovered"), "pass-2-ok")
            self.assertNotIn("_item_failures", ledger)

    def test_hang_in_busy_merge_passes_and_pr_passes_isolates_other_repos(self):
        hung_repo = "o/hung"
        fast_repo = "o/fast"
        deadline = 0.2

        # 1) busy() hang on hung_repo still lets fast_repo complete its lane pass.
        busy_gate = self._new_gate()
        fast_started = []
        snapshot = {"tickets": [], "repos": {
            hung_repo: {"prs": [], "issues": []},
            fast_repo: {"prs": [], "issues": []},
        }}

        def fake_busy(repo):
            if repo == hung_repo:
                busy_gate.wait()
            return ""

        ledger = {}
        with patch.object(lane, "REPO_WORKER_DEADLINE", deadline), \
             patch.object(lane, "LANE_REPOS", [hung_repo, fast_repo]), \
             patch.object(lane, "MERGE_REPOS", []), \
             patch.object(lane, "ORDER", {}), \
             patch.object(lane, "CFG", {
                 hung_repo: {"key": "HR", "projectId": "p1"},
                 fast_repo: {"key": "FR", "projectId": "p2"},
             }), \
             patch.object(lane, "DRY", False), \
             patch.object(lane, "watchdog"), \
             patch.object(lane, "drift_ff"), \
             patch.object(lane, "board_snapshot", return_value=snapshot), \
             patch.object(lane, "busy", side_effect=fake_busy), \
             patch.object(lane, "stall_receipts", return_value={}), \
             patch.object(lane, "recover_dead_runs"), \
             patch.object(lane, "settle_merged_prs"), \
             patch.object(lane, "start_next", side_effect=lambda r, *_: fast_started.append(r) or "started"), \
             patch.object(lane, "check_experiments"), \
             contextlib.redirect_stdout(io.StringIO()):
            lane.STALL_STATE = {}
            with self.assertRaises(RuntimeError):
                lane.run_pass(ledger)
        self.assertEqual(fast_started, [fast_repo])
        self.assertEqual(ledger.get("_item_failures"), 1)

        # 2) merge_passes(): hang in one merge repo does not delay another repo's merge.
        merge_gate = self._new_gate()
        merged_at = {}
        t0 = time.monotonic()

        def fake_merge_pass(repo, wl):
            if repo == hung_repo:
                merge_gate.wait()
            wl[f"merged:{repo}"] = "ok"
            merged_at[repo] = time.monotonic()

        m_ledger = {}
        with patch.object(lane, "REPO_WORKER_DEADLINE", deadline), \
             patch.object(lane, "MERGE_REPOS", [hung_repo, fast_repo]), \
             patch.object(lane.gate_policy, "LANE_REPOS", ()), \
             patch.object(lane, "merge_pass", side_effect=fake_merge_pass), \
             contextlib.redirect_stdout(io.StringIO()):
            lane.merge_passes(m_ledger)
        self.assertIn(fast_repo, merged_at)
        self.assertLess(merged_at[fast_repo] - t0, deadline * 0.8)
        self.assertEqual(m_ledger.get(f"merged:{fast_repo}"), "ok")
        self.assertEqual(m_ledger.get("_item_failures"), 1)

        # 3) pr_passes(): hang in one merge repo does not delay another repo's pr_pass.
        pr_gate = self._new_gate()
        pr_at = {}
        t1 = time.monotonic()

        def fake_pr_pass(repo, wl):
            if repo == hung_repo:
                pr_gate.wait()
            wl[f"pr:{repo}"] = "ok"
            pr_at[repo] = time.monotonic()

        p_ledger = {}
        with patch.object(lane, "REPO_WORKER_DEADLINE", deadline), \
             patch.object(lane, "LANE_REPOS", []), \
             patch.object(lane, "MERGE_REPOS", [hung_repo, fast_repo]), \
             patch.object(lane.gate_policy, "LANE_REPOS", ()), \
             patch.object(lane, "pr_pass", side_effect=fake_pr_pass), \
             contextlib.redirect_stdout(io.StringIO()):
            lane.pr_passes(p_ledger)
        self.assertIn(fast_repo, pr_at)
        self.assertLess(pr_at[fast_repo] - t1, deadline * 0.8)
        self.assertEqual(p_ledger.get(f"pr:{fast_repo}"), "ok")
        self.assertEqual(p_ledger.get("_item_failures"), 1)

    def test_bad_deadline_falls_back_safely_and_dry_run_writes_no_journal(self):
        for bad in (None, 0, -5, True, False, "bad", float("inf"), float("nan")):
            self.assertEqual(lane._parse_deadline(bad), lane.DEFAULT_REPO_DEADLINE, repr(bad))
        self.assertEqual(lane._parse_deadline("0.5"), 0.5)

        gate = self._new_gate()
        ledger = {}
        buf = io.StringIO()
        with patch.object(lane, "DRY", True), contextlib.redirect_stdout(buf):
            lane.run_repo_workers(["o/dry"], "lane", lambda r, wl: gate.wait(), ledger, deadline=0.1)
        self.assertEqual(ledger.get("_item_failures"), 1)
        self.assertIn("ITEM ERROR repo=o/dry item=lane", buf.getvalue())
        self.assertEqual(self._journal_rows(), [])

    def test_tickets_json_allows_two_concurrent_mac_ops_lanes_and_refuses_overlap(self):
        cfg = json.loads((ROOT / "coordinator/config/tickets.json").read_text())
        mo = "shyamsivakumar/mac-ops"
        self.assertEqual(cfg["repos"][mo].get("lanes"), 2)

        coordq = _load_script("coordq_two_lanes", "coordinator/bin/coordq")
        with patch.object(coordq, "DIR", self.tmp.name), \
             patch.object(coordq, "TICKETS_CONFIG", str(ROOT / "coordinator/config/tickets.json")), \
             patch.object(coordq, "live_lane_repositories", return_value=set()), \
             patch.object(coordq, "open_pr_refs", return_value=(set(), {})), \
             patch.object(coordq.gh_gateway, "run", return_value=SimpleNamespace(returncode=0, stdout="[[]]")):
            limits = coordq.board_candidates().limits
        self.assertEqual(limits[mo], 2)

        def issue(n):
            return {"repository": {"nameWithOwner": mo}, "number": n, "labels": ["priority:1", "stage:todo"], "body": ""}

        rows = [issue(1), issue(2), issue(3)]
        # With 1 active lane and limit=2, a 2nd ticket is still a candidate.
        cands_one = coordq.lane_candidates(rows, {f"{mo}#1"}, limits={mo: 2})
        self.assertEqual([r["number"] for r in cands_one], [2, 3])
        # With 2 active lanes and limit=2, no 3rd ticket is selected.
        cands_two = coordq.lane_candidates(rows, {f"{mo}#1", f"{mo}#2"}, limits={mo: 2})
        self.assertEqual(cands_two, [])

        # Existing scope_overlap refusal stays active for overlapping files and hotFiles.
        ticket = _load_script("ticket_two_lanes", "coordinator/bin/ticket")
        scope = lambda path: f"## Scope and non-goals\nIn:\n- `{path}`\nOut:\n- none\n"

        def check_overlap(own_path, other_path):
            def fake_gh(args, **_):
                if args[0] == "issue":
                    return [{"number": 2, "body": scope(other_path)}]
                return []
            with patch.object(ticket, "gh_json", fake_gh):
                return ticket.scope_overlap(mo, {"number": 1, "body": scope(own_path)},
                                            alongside=True, hot_files=cfg["repos"][mo].get("hotFiles", ()))

        self.assertEqual(check_overlap("coordinator/overnight/lane_driver.py", "coordinator/overnight/stall.py"), [])
        self.assertEqual(check_overlap("coordinator/overnight/lane_driver.py", "coordinator/overnight/lane_driver.py"),
                         [(2, "coordinator/overnight/lane_driver.py")])


if __name__ == "__main__":
    unittest.main()
