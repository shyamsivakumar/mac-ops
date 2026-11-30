"""Proof tests for pr_pass / pr_passes on non-LANE MERGE_REPOS and alpha-agent PATHS (Refs #1358)."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "coordinator/overnight"))
import lane_driver as lane  # noqa: E402


class MergeRepoPrPassTests(unittest.TestCase):
    def test_alpha_agent_maps_to_alpha_trader_checkout(self):
        self.assertEqual(lane.PATHS.get("shyamsivakumar/alpha-agent"), "alpha-trader")

    def test_pr_passes_launches_fresh_fixer_on_gate_fail_for_merge_repo(self):
        repo = "shyamsivakumar/alpha-agent"
        head = "a" * 40
        pr = {
            "number": 519, "state": "OPEN", "isDraft": False, "mergeable": "MERGEABLE",
            "headRefName": "t3/at-56", "baseRefName": "main", "headRefOid": head,
            "body": f"Refs #418\nBuilder check: PASS {head}\n", "changedFiles": 1, "labels": [],
        }
        sent = []

        def fake_read_json(cmd, **_):
            if cmd[:3] == ["gh", "pr", "list"]:
                return [pr]
            if cmd[:3] == ["gh", "issue", "list"]:
                return [{"number": 418, "title": "AT-56", "labels": [], "state": "OPEN"}]
            raise AssertionError(cmd)

        def fake_send(thread_id, msg, title, ledger, lkey, **kw):
            sent.append((thread_id, lkey, kw))
            ledger[lkey] = "queued #901"
            return "fresh (b1 fresh fixer): queued #901"

        lane.PASS_PRS.clear()
        with patch.object(lane, "LANE_REPOS", ["shyamsivakumar/mac-ops"]), \
             patch.object(lane, "MERGE_REPOS", ["shyamsivakumar/mac-ops", repo]), \
             patch.object(lane, "CFG", {repo: {"key": "AT", "projectId": "proj-at"}}), \
             patch.object(lane, "SNAPSHOT", {"repos": {}}), \
             patch.object(lane, "DRY", False), \
             patch.object(lane, "read_json", side_effect=fake_read_json), \
             patch.object(lane, "pr_action_skip", return_value=(pr, None)), \
             patch.object(lane, "builder_thread", return_value=("418", "b1")), \
             patch.object(lane, "prereview_findings", return_value=None), \
             patch.object(lane, "gate_verdict", return_value=("FAIL", {"threadId": "g1"}, "Major: fix bug\nVERDICT: FAIL")), \
             patch.object(lane, "fail_size", return_value="ok"), \
             patch.object(lane, "journal_verdict"), \
             patch.object(lane, "send", side_effect=fake_send):
            ledger = {}
            lane.pr_passes(ledger)
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0][1], f"fix:{repo}#519:{head}")
            self.assertTrue(sent[0][2].get("force_fresh"))

    def test_pr_passes_launches_fix_check_on_conflicting_merge_repo_pr(self):
        repo = "shyamsivakumar/scripture-scroll"
        head = "b" * 40
        pr = {
            "number": 87, "state": "OPEN", "isDraft": False, "mergeable": "CONFLICTING",
            "headRefName": "t3/sts-30", "baseRefName": "main", "headRefOid": head,
            "body": "Refs #80\n", "changedFiles": 1, "labels": [],
        }
        sent = []

        def fake_read_json(cmd, **_):
            if cmd[:3] == ["gh", "pr", "list"]:
                return [pr]
            if cmd[:3] == ["gh", "issue", "list"]:
                return [{"number": 80, "title": "STS-30", "labels": [], "state": "OPEN"}]
            raise AssertionError(cmd)

        def fake_send(thread_id, msg, title, ledger, lkey, **kw):
            sent.append((lkey, kw))
            return "queued #902"

        lane.PASS_PRS.clear()
        with patch.object(lane, "LANE_REPOS", ["shyamsivakumar/mac-ops"]), \
             patch.object(lane, "MERGE_REPOS", [repo]), \
             patch.object(lane, "CFG", {repo: {"key": "STS", "projectId": "proj-sts"}}), \
             patch.object(lane, "SNAPSHOT", {"repos": {}}), \
             patch.object(lane, "DRY", False), \
             patch.object(lane, "read_json", side_effect=fake_read_json), \
             patch.object(lane, "pr_action_skip", return_value=(pr, None)), \
             patch.object(lane, "builder_thread", return_value=("80", "b2")), \
             patch.object(lane, "send", side_effect=fake_send):
            lane.pr_passes({})
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0][0], f"check:{repo}#87:{head}")
            self.assertTrue(sent[0][1].get("worktree_only"))

    def test_pr_passes_skips_idle_repos_and_fails_closed_on_unreadable_issues(self):
        idle_repo = "shyamsivakumar/tunerise"
        bad_repo = "shyamsivakumar/alpha-agent"
        calls = []

        def fake_read_json(cmd, **_):
            calls.append(cmd[:4])
            repo = cmd[cmd.index("-R") + 1]
            if cmd[:3] == ["gh", "pr", "list"]:
                if repo == idle_repo:
                    return []
                return [{"number": 10, "state": "OPEN", "isDraft": False, "headRefName": "x", "baseRefName": "main", "headRefOid": "c" * 40}]
            if cmd[:3] == ["gh", "issue", "list"]:
                raise RuntimeError("gh offline")
            raise AssertionError(cmd)

        lane.PASS_PRS.clear()
        snap = {"repos": {}}
        with patch.object(lane, "LANE_REPOS", ["shyamsivakumar/mac-ops"]), \
             patch.object(lane, "MERGE_REPOS", ["shyamsivakumar/mac-ops", idle_repo, bad_repo, "shyamsivakumar/unconfigured"]), \
             patch.object(lane, "CFG", {idle_repo: {"key": "TNR"}, bad_repo: {"key": "AT"}}), \
             patch.object(lane, "SNAPSHOT", snap), \
             patch.object(lane, "read_json", side_effect=fake_read_json), \
             patch.object(lane, "act_on_pr", side_effect=AssertionError("must not act when issues unreadable")):
            lane.pr_passes({})
        self.assertNotIn(bad_repo, snap["repos"])
        self.assertEqual(sum(1 for c in calls if c[:3] == ["gh", "issue", "list"]), 1)


if __name__ == "__main__":
    unittest.main()
