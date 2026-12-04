import contextlib
import importlib.util
from importlib.machinery import SourceFileLoader
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from argparse import Namespace
from unittest.mock import Mock, mock_open, patch

ROOT = Path(__file__).resolve().parents[1]
for source in ("coordinator/bin", "coordinator/overnight"):
    sys.path.insert(0, str(ROOT / source))

import claims
import journal
import lane_driver as lane

REPO = "fixture/lane"
OTHER = "fixture/merge-only"
HEAD = "a" * 40
BASE = "b" * 40
CONFLICT = "src/held.py"
PR = {"number": 20, "baseRefName": "main", "isDraft": False}


class LaneJournalSwitchProof(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.dict(os.environ, {
            "COORD_JOURNAL_DIR": str(root / "journal"),
            "COORD_MERGE_WATCH_STATE": str(root / "cursor.json"),
        }))
        self.rows = [{"number": 19, "headRefOid": HEAD, "body": "", "mergedBy": {"is_bot": True},
                      "mergedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}]
        self.cfg = {r: {"key": str(i), "build": "here", "projectId": r}
                    for i, r in enumerate((REPO, OTHER))}
        self.calls = []
        self.output = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(patch.object(lane, "open", mock_open(read_data=json.dumps({"repos": self.cfg})),
                                         create=True))
        stack.enter_context(patch.multiple(
            lane, DRY=False, CFG=self.cfg, LANE_REPOS=[REPO], MERGE_REPOS=[], LANE_FLOOR=0,
            stall_receipts=Mock(return_value={}), recover_dead_runs=Mock(), top_up_fixes=Mock(),
            watchdog=Mock(), drift_ff=Mock(), check_experiments=Mock(), check_verify_fixes=Mock(),
            busy=Mock(return_value=""), load_ledger=Mock(side_effect=dict), save_ledger=Mock(),
            api_remaining=Mock(return_value={"core": 1000}), zero_merge=Mock(), prune_round_caps=Mock(),
            reconcile_prompt_items=Mock(return_value=0), daily_scorecard=Mock(),
            board_snapshot=Mock(return_value={"tickets": [], "repos": {REPO: {"prs": [PR], "issues": []}}}),
            run=Mock(return_value=json.dumps(self.rows)), act_on_pr=Mock(return_value=None),
        ))
        stack.enter_context(patch.object(lane.gh_gateway, "run", side_effect=self.github))

    def github(self, cmd, **_):
        self.assertEqual(cmd[:4], ["gh", "pr", "list", "-R"])
        self.calls.append(cmd[4])
        return subprocess.CompletedProcess(cmd, 0, json.dumps(self.rows if cmd[4] == REPO else []), "")

    def test_one_lane_pass_writes_outside_merge_once(self):
        lane.main()
        lane.main()
        self.assertEqual(self.calls, [REPO, OTHER, REPO, OTHER])
        rows = list(journal.recent_rows())
        self.assertEqual([(r["actor"], r["pr"], r["data"]["path"]) for r in rows if r["event"] == "merged"],
                         [("merge_watch", 19, "outside")])
        self.assertFalse(any(r["event"] == "merged_outside_lane" for r in rows))

    def test_merge_watch_failure_defers_merging_and_checks_other_repos(self):
        def github(cmd, **options):
            if cmd[4] == REPO:
                self.calls.append(REPO)
                return subprocess.CompletedProcess(cmd, 1, "", "fixture GitHub read failed")
            return self.github(cmd, **options)

        def merge(repo, number, ledger):
            return lane.merge_passed_pr(repo, number, HEAD, PR, "18", {"threadId": "gate"}, ledger)

        with patch.object(lane.gh_gateway, "run", side_effect=github), \
             patch.multiple(lane, act_on_pr=merge, publisher_status=Mock(return_value=None),
                            prompt_pull=Mock(return_value=lane.prompt_paths.CLEAR),
                            clear_gate_round_decision=Mock(return_value=True), merge_mode=Mock(return_value="auto"),
                            shyam_review_hold=Mock(return_value=False), merge_on_reviewed_base=Mock()):
            lane.main()
            lane.merge_on_reviewed_base.assert_not_called()
        self.assertEqual(self.calls, [REPO, OTHER])
        self.assertIn("merge_watch unavailable", self.output.getvalue())

    def test_merge_watch_write_failure_keeps_repo_out_of_ready_set(self):
        with patch.object(lane.merge_watch, "emit_merged_once", return_value=None):
            self.assertEqual(lane.watch_merges(), {OTHER})
        self.assertIn("merged rows still missing", self.output.getvalue())

    def test_unnamed_unwritten_merge_in_the_cursor_backlog_blocks_merge(self):
        cursor = Path(os.environ["COORD_MERGE_WATCH_STATE"])
        old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 5 * 86400))
        cursor.write_text(json.dumps({REPO: old}))
        self.rows[0]["mergedAt"] = old
        with patch.object(lane.merge_watch, "emit_merged_once", return_value=None):
            self.assertEqual(lane.watch_merges(), {OTHER})
        self.assertIn("merged rows still missing", self.output.getvalue())


class LaneLaunchClaimProof(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(root / "journal")}))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        loader = SourceFileLoader("switch_proof_queue", str(ROOT / "coordinator/bin/coordq"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        self.q = importlib.util.module_from_spec(spec)
        loader.exec_module(self.q)
        queue_dir = root / "queue"
        queue_dir.mkdir()
        stack.enter_context(patch.multiple(self.q, DIR=str(queue_dir), _kick_dispatch=Mock(),
                                          flush_provider_blocks=Mock(), schema_refusal=Mock(return_value=None),
                                          with_model=lambda args: (args, None),
                                          harness_only_refusal=Mock(return_value=None), wants_rules=Mock(return_value=False)))
        self.q.save({"next": 1, "items": [], "reserved": {}, "reservedThreads": {}})
        self.pr = {**PR, "state": "OPEN", "headRefOid": HEAD, "headRefName": "builder/pr", "changedFiles": 2}
        stack.enter_context(patch.multiple(
            lane, DRY=False, CFG={REPO: {"projectId": "fixture", "key": "MO"}},
            pr_action_skip=Mock(return_value=(self.pr, None)), read_json=self.read_json,
            t3=Mock(return_value={"thread": {"status": "completed", "providerInstanceId": "fixture", "model": "fixture"}}),
        ))
        stack.enter_context(patch.object(lane.model_list, "first_available", return_value={
            "selection": {"instanceId": "fixture", "model": "fixture"},
        }))
        stack.enter_context(patch.object(lane.gh_gateway, "run", side_effect=self.command))

    def read_json(self, cmd, *, fresh=False):
        self.assertTrue(fresh, cmd)
        if "--paginate" in cmd:
            return [[{"filename": "src/one.py"}], [{"filename": CONFLICT}]]
        return {"headRefOid": HEAD, "baseRefName": "main", "baseRefOid": BASE, "state": "OPEN"}

    def command(self, cmd, **_):
        self.assertEqual(cmd[:2], [lane.COORDQ, "start"])
        scope = cmd[cmd.index("--claim") + 1]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                tool = cmd[cmd.index("--tool") + 1] if "--tool" in cmd else None
                title = cmd[cmd.index("--title") + 1] if "--title" in cmd else None
                action_key = cmd[cmd.index("--action-key") + 1] if "--action-key" in cmd else None
                self.q.cmd_start(Namespace(args=cmd[2], tool=tool, title=title, priority=800,
                                           claim=scope, action_key=action_key),
                                 sync_drain=False)
            except SystemExit as exc:
                return subprocess.CompletedProcess(cmd, exc.code, "", out.getvalue())
        return subprocess.CompletedProcess(cmd, 0, out.getvalue(), "")

    def send(self, ledger, kind="fix", force_fresh=False, **kwargs):
        key = f"{kind}:{REPO}#20:{HEAD}"
        return lane.send("builder", "repair", kind, ledger, key, repo=REPO, pr_number=20,
                         force_fresh=force_fresh, **kwargs)

    @contextlib.contextmanager
    def dispatcher(self, head=HEAD, base=BASE):
        status = Mock(return_value="running")
        dispatch = Mock(return_value=(0, json.dumps({"thread": {"threadId": "builder"}, "runId": "send-run"})))
        with patch.multiple(self.q, live=Mock(return_value=0), cap=Mock(return_value=8), note_slots=Mock(),
                            active_thread_ids=Mock(return_value=set()), review_threads=Mock(return_value=[]),
                            thread_status_or_none=status, call=dispatch, log=Mock(),
                            queued_launch_args=lambda tool, args: args,
                            rebalance_launch_args=lambda args, counts, project_out, **_route: args,
                            slot_limit=Mock(return_value=8), kill_switch_on=Mock(return_value=False),
                            gh_json=Mock(return_value=[{"state": "open", "head": {"sha": head},
                                                       "base": {"ref": "main", "sha": base}}])):
            yield dispatch, status

    def test_claim_is_held_while_running_and_released_on_terminal_receipt(self):
        for force_fresh in (False, True):
            with self.subTest(force_fresh=force_fresh):
                self.assertIn("queued #", self.send({}, force_fresh=force_fresh))
                self.assertEqual(claims.live(), [])
                with self.dispatcher() as (dispatch, status):
                    self.q.drain()
                    self.assertEqual(dispatch.call_count, 1)
                    self.assertEqual(dispatch.call_args.args[0], "t3_thread_launch" if force_fresh else "t3_thread_send")
                    active, = claims.live()
                    self.assertEqual(active["ticket"], self.pr["number"])
                    self.assertEqual(active["data"]["files"], [CONFLICT, "src/one.py"])
                    key, = self.q.load()[self.q.LAUNCH_ATTEMPTS]
                    status.return_value = "completed"
                    self.q.drain()
                self.assertEqual(claims.live(), [])
                self.assertTrue(any(r["event"] == "attempt_ended" and r.get("attempt") == key
                                    for r in journal.recent_rows()))

    def test_dispatch_drops_stale_head_or_base_without_a_claim(self):
        for head, base in (("c" * 40, BASE), (HEAD, "c" * 40)):
            with self.subTest(head=head, base=base):
                self.assertIn("queued #", self.send({}))
                with self.dispatcher(head=head, base=base) as (dispatch, _):
                    self.q.drain()
                    self.q.drain()
                dispatch.assert_not_called()
                self.assertEqual(claims.live(), [])
                self.assertEqual(self.q.load()["failed"][-1]["last_error"], "claims: PR head or base moved")

    def test_linked_ticket_claim_stays_held(self):
        original = claims.claim(f"{REPO}#18", [CONFLICT, "src/extra.py"], "ticket-builder", 3600, None)
        for kind in ("fix", "continue"):
            with self.subTest(kind=kind):
                self.assertIn("held by ticket-builder", self.send({}, kind=kind))
        self.pr["mergeable"] = "CONFLICTING"
        for label, extra in (("conflicting-pr-check", {}), ("conflict-check", {"merge_conflict": True})):
            with self.subTest(kind=label):
                self.assertIn("held by ticket-builder", self.send({}, kind="check", **extra))
        self.assertEqual(self.q.load()["items"], [])
        self.assertEqual(claims.live(), [original])

    def test_non_conflict_check_ignores_other_pr_files_but_keeps_same_pr_lock(self):
        other = claims.claim(f"{REPO}#18", [CONFLICT, "src/extra.py"], f"fix:{REPO}#18:{HEAD}", 3600, None)
        self.pr["mergeable"] = "MERGEABLE"
        self.assertIn("queued #", self.send({}, kind="check"))
        with self.dispatcher() as (dispatch, status):
            self.q.drain()
            self.assertEqual(dispatch.call_count, 1)
            live = {row["ticket"]: row for row in claims.live()}
            self.assertEqual(set(live), {18, 20})
            self.assertEqual(live[20]["data"]["files"], [])
            # Running check on #20 does not block another PR touching #20's files.
            claims.claim(f"{REPO}#21", ["src/one.py"], f"fix:{REPO}#21:{HEAD}", 3600, None, preview=True)
            # Even after #18 releases, #20's check still blocks a competing fix on the same PR #20.
            claims.release(other["data"]["claim_id"])
            claims.claim(f"{REPO}#21", [CONFLICT], f"fix:{REPO}#21:{HEAD}", 3600, None, preview=True)
            self.assertIn("queued #", self.send({}, kind="fix", force_fresh=True))
            self.q.drain()
            self.assertEqual(dispatch.call_count, 1)
            self.assertIn(f"{REPO}#20 held by check:{REPO}#20:{HEAD}", self.q.load()["failed"][-1]["last_error"])
            status.return_value = "completed"
            self.q.drain()
        self.assertEqual(claims.live(), [])
        # Conversely, a live fix claim on the same PR #20 still blocks check on #20.
        same = claims.claim(f"{REPO}#20", [CONFLICT], f"fix:{REPO}#20:{HEAD}", 3600, None)
        self.assertIn("queued #", self.send({}, kind="check", force_fresh=True))
        with self.dispatcher() as (dispatch, _):
            self.q.drain()
        dispatch.assert_not_called()
        self.assertIn(f"{REPO}#20 held by fix:{REPO}#20:{HEAD}", self.q.load()["failed"][-1]["last_error"])
        self.assertEqual(claims.live(), [same])

    def test_dispatch_rechecks_claim_when_files_become_held_in_queue(self):
        self.assertIn("queued #", self.send({}))
        claims.claim(f"{REPO}#18", [CONFLICT], "late-holder", 3600, None)
        with self.dispatcher() as (dispatch, _):
            self.q.drain()
        dispatch.assert_not_called()
        self.assertIn("held by late-holder", self.q.load()["failed"][0]["last_error"])

    def test_save_failure_before_admission_and_after_acquisition(self):
        with patch.object(self.q, "save", side_effect=OSError("queue save failed")):
            self.assertIn("queue save failed", self.send({}))
        self.assertEqual(claims.live(), [])
        self.assertIn("queued #", self.send({}))
        with self.dispatcher() as (dispatch, status):
            with patch.object(self.q, "save", side_effect=OSError("queue save failed")):
                with self.assertRaisesRegex(OSError, "queue save failed"):
                    self.q.drain()
            dispatch.assert_not_called()
            acquired, = claims.live()
            self.q.drain()
            dispatch.assert_called_once()
            running, = claims.live()
            self.assertEqual(running["data"]["claim_id"], acquired["data"]["claim_id"])
            status.return_value = "completed"
            self.q.drain()
        self.assertEqual(claims.live(), [])

    def test_active_claim_renews_and_send_uses_the_returned_run_id(self):
        self.assertIn("queued #", self.send({}, kind="continue"))
        with self.dispatcher() as (_, status):
            self.q.drain()
            original, = claims.live()
            self.assertEqual(status.call_args.kwargs, {"run_id": "send-run"})
            expiry = original["data"]["expires_at"]
            with patch.object(time, "time", return_value=expiry - self.q.RESERVATION_TIMEOUT / 4) as now:
                self.q.drain()
                now.return_value = expiry + 1
                active, = claims.live()
                self.assertEqual(active["data"]["claim_id"], original["data"]["claim_id"])
                with self.assertRaisesRegex(claims.Refused, "held by continue:"):
                    claims.claim(f"{REPO}#99", [CONFLICT], "late-holder", 3600, None)
                status.return_value = "completed"
                self.q.drain()
        self.assertEqual(claims.live(), [])

    def test_claim_read_and_write_failures_block_dispatch(self):
        with patch.object(claims, "journal_dir", return_value="\0"):
            self.assertIn("claims:", self.send({}))
        self.assertFalse(self.q.load()["items"])
        self.assertIn("queued #", self.send({}))
        with self.dispatcher() as (dispatch, _), patch.object(claims, "emit", return_value=None):
            self.q.drain()
        dispatch.assert_not_called()
        self.assertIn("cannot write claims journal", self.q.load()["failed"][0]["last_error"])

    def test_changed_head_or_incomplete_paths_skip_claim(self):
        for fail in ("head", "files", "base"):
            with self.subTest(fail=fail):
                calls = []

                def read(cmd, *, fresh=False, fail=fail, calls=calls):
                    value = self.read_json(cmd, fresh=fresh)
                    calls.append(cmd)
                    if "--paginate" in cmd:
                        return value[:1] if fail == "files" else value
                    if len(calls) == 3:
                        value["headRefOid" if fail == "head" else "baseRefOid"] = "c" * 40
                    return value

                with patch.object(lane, "read_json", side_effect=read):
                    self.assertIn("PR head, base or files could not be verified", self.send({}))
        self.assertFalse(claims.live())
        self.assertFalse(self.q.load()["items"])
