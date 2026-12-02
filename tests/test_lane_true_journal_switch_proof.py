import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, mock_open, patch

ROOT = Path(__file__).resolve().parents[1]
for source in ("coordinator/bin", "coordinator/overnight"):
    sys.path.insert(0, str(ROOT / source))

import journal
import lane_driver as lane

REPO = "fixture/lane"
OTHER = "fixture/merge-only"
HEAD = "a" * 40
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
