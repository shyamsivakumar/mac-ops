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
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
for source in ("coordinator/bin", "coordinator/overnight"):
    sys.path.insert(0, str(ROOT / source))

import claims
import journal
import lane_driver as lane

REPO = "fixture/lane"
OTHER = "fixture/merge-only"
HEAD = "a" * 40
KEY = f"fix:{REPO}#20:{HEAD}"
PR = {"number": 20, "state": "OPEN", "headRefOid": HEAD, "headRefName": "builder/pr",
      "baseRefName": "main", "body": "Refs #18", "changedFiles": 2, "isDraft": False}
FIXER = {"selection": {"instanceId": "fixture", "model": "fixture"}}
CONFLICT = "src/held.py"


def load_queue():
    loader = SourceFileLoader("switch_proof_queue", str(ROOT / "coordinator/bin/coordq"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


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
        self.q = load_queue()
        (root / "queue").mkdir()
        stack.enter_context(patch.multiple(self.q, DIR=str(root / "queue"), _kick_dispatch=Mock(),
                                          flush_provider_blocks=Mock(), schema_refusal=Mock(return_value=None),
                                          with_model=lambda args: (args, None),
                                          harness_only_refusal=Mock(return_value=None), wants_rules=Mock(return_value=False)))
        self.q.save({"next": 1, "items": [], "reserved": {}, "reservedThreads": {}})
        stack.enter_context(patch.multiple(lane, DRY=False, CFG=self.cfg, LANE_REPOS=[REPO],
                                          MERGE_REPOS=[], LANE_FLOOR=0, stall_receipts=Mock(return_value={}),
                                          recover_dead_runs=Mock(), top_up_fixes=Mock(),
                                          watchdog=Mock(), drift_ff=Mock(), check_experiments=Mock(),
                                          check_verify_fixes=Mock(), busy=Mock(return_value=""),
                                          board_snapshot=Mock(return_value={"tickets": [], "repos": {
                                              REPO: {"prs": [PR], "issues": []},
                                          }}),
                                          pr_action_skip=Mock(return_value=(PR, None)),
                                          read_json=Mock(return_value={k: PR[k] for k in
                                                                       ("headRefOid", "baseRefName", "state")}),
                                          run=self.command, t3=Mock(return_value={"thread": {
                                              "status": "completed", "providerInstanceId": "fixture", "model": "fixture",
                                          }})))
        stack.enter_context(patch.object(lane.model_list, "first_available", return_value=FIXER))
        stack.enter_context(patch.object(lane.gh_gateway, "run", side_effect=self.github))

    def github(self, cmd, **_):
        self.assertEqual(cmd[:4], ["gh", "pr", "list", "-R"])
        self.calls.append(cmd[4])
        return subprocess.CompletedProcess(cmd, 0, json.dumps(self.rows if cmd[4] == REPO else []), "")

    def command(self, cmd, **_):
        if cmd[:3] == ["gh", "pr", "list"]:
            return json.dumps(self.rows)
        if cmd[:3] == ["gh", "api", "--paginate"]:
            return json.dumps([[{"filename": "src/one.py"}], [{"filename": CONFLICT}]])
        self.assertEqual(cmd[:2], [lane.COORDQ, "start"])
        scope = cmd[cmd.index("--claim") + 1]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                self.q.cmd_start(Namespace(args=cmd[2], tool=None, title=None, priority=800, claim=scope),
                                 sync_drain=False)
            except SystemExit as exc:
                raise subprocess.CalledProcessError(exc.code, cmd, stderr=out.getvalue()) from exc
        return out.getvalue()

    def send(self, ledger, force_fresh=False):
        return lane.send("builder", "fix", "fix", ledger, KEY, repo=REPO, pr_number=20, force_fresh=force_fresh)

    def test_one_lane_pass_writes_outside_merge_once_and_names_claim_holder(self):
        claims.claim(f"{REPO}#99", [CONFLICT], "other-builder", 3600, None)
        with patch.object(lane, "act_on_pr", side_effect=lambda repo, number, ledger: self.send(ledger)) as action:
            lane.run_pass({})
            lane.run_pass({})
        self.assertEqual(action.call_count, 2)
        self.assertEqual(self.calls, [REPO, OTHER, REPO, OTHER])
        rows = list(journal.recent_rows())
        self.assertEqual([(r["actor"], r["pr"], r["data"]["path"]) for r in rows if r["event"] == "merged"],
                         [("merge_watch", 19, "outside")])
        self.assertFalse(any(r["event"] == "merged_outside_lane" for r in rows))
        self.assertIn("src/held.py held by other-builder", self.output.getvalue())
        self.assertEqual(self.q.load()["items"], [])

    @contextlib.contextmanager
    def dispatcher(self, head=HEAD):
        status = Mock(return_value="running")
        dispatch = Mock(return_value=(0, json.dumps({"thread": {"threadId": "builder"}})))
        with patch.multiple(self.q, live=Mock(return_value=0), cap=Mock(return_value=8), note_slots=Mock(),
                            active_thread_ids=Mock(return_value=set()), review_threads=Mock(return_value=[]),
                            thread_status_or_none=status, call=dispatch, log=Mock(),
                            queued_launch_args=lambda tool, args: args,
                            rebalance_launch_args=lambda args, counts, project_out: args,
                            slot_limit=Mock(return_value=8), kill_switch_on=Mock(return_value=False),
                            gh_json=Mock(return_value=[{"state": "open", "head": {"sha": head},
                                                       "base": {"ref": "main"}}])):
            yield dispatch, status

    def test_claim_survives_queue_wait_and_releases_on_terminal_receipt(self):
        for force_fresh in (False, True):
            with self.subTest(force_fresh=force_fresh):
                self.assertIn("queued #", self.send({}, force_fresh))
                queue = self.q.load()
                _, = queue["items"]
                claim, = claims.live()
                self.assertEqual(claim["data"]["files"], [CONFLICT, "src/one.py"])
                self.assertFalse(self.q.reconcile_launch_attempts(queue, set(), {"builder": "completed"}, None))
                key, = queue[self.q.LAUNCH_ATTEMPTS]
                with self.dispatcher() as (dispatch, status):
                    self.q.drain()
                    self.assertEqual(dispatch.call_count, 1)
                    self.assertEqual(dispatch.call_args.args[0], "t3_thread_launch" if force_fresh else "t3_thread_send")
                    self.assertEqual(len(claims.live()), 1)
                    status.return_value = "completed"
                    self.q.drain()
                self.assertEqual(claims.live(), [])
                self.assertTrue(any(r["event"] == "attempt_ended" and r.get("attempt") == key
                                    for r in journal.recent_rows()))

    def test_dispatch_drops_stale_head_and_releases_the_unstarted_claim(self):
        self.assertIn("queued #", self.send({}))
        with self.dispatcher(head="b" * 40) as (dispatch, _):
            self.q.drain()
            self.q.drain()
        dispatch.assert_not_called()
        self.assertEqual(claims.live(), [])
        self.assertEqual(self.q.load()["failed"][0]["last_error"], "PR moved or claim expired")
        self.assertFalse(any(r["event"] == "attempt_started" for r in journal.recent_rows()))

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
            lane.run_pass({})
            lane.merge_on_reviewed_base.assert_not_called()
        self.assertEqual(self.calls, [REPO, OTHER])
        self.assertIn("merge_watch unavailable", self.output.getvalue())

    def test_merge_watch_write_failure_keeps_repo_out_of_ready_set(self):
        with patch.object(lane.merge_watch, "emit_merged_once", return_value=None):
            self.assertEqual(lane.watch_merges(), {OTHER})
        self.assertIn("merged rows still missing", self.output.getvalue())

    def test_claim_read_and_write_failures_block_queueing(self):
        for hook, result in (("emit", None), ("journal_dir", "\0")):
            with self.subTest(hook=hook), patch.object(claims, hook, return_value=result):
                self.assertIn("claims:", self.send({}))
        self.assertFalse(self.q.load()["items"])

    def test_changed_head_or_incomplete_paths_skip_claim(self):
        for failure in ("head", "paths"):
            with self.subTest(failure=failure):
                with patch.object(lane, "pr_paths", return_value=None if failure == "paths" else [CONFLICT]), \
                     patch.object(lane, "read_json", return_value={
                         "headRefOid": "b" * 40 if failure == "head" else HEAD,
                         "baseRefName": "main", "state": "OPEN",
                     }):
                    self.assertIn("PR head, base or files could not be verified", self.send({}))
        self.assertFalse(claims.live())
        self.assertFalse(self.q.load()["items"])
