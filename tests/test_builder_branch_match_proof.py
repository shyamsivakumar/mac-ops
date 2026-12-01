"""Empirical proof tests for #1383: PR branch builder matching and build-here pr_action."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for rel in ("coordinator/overnight", "coordinator/bin"):
    p = str(ROOT / rel)
    if p not in sys.path:
        sys.path.insert(0, p)

import lane_driver as lane  # noqa: E402


def _load_overnight():
    path = ROOT / "coordinator/overnight/overnight"
    loader = importlib.machinery.SourceFileLoader("overnight_mod_1383", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


overnight = _load_overnight()


class BuilderBranchMatchProofTest(unittest.TestCase):
    def test_worktree_branch_reads_gitdir_file_and_dir_and_rejects_detached(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. Worktree with absolute gitdir file
            gitdir = root / "repo" / ".git" / "worktrees" / "wt1"
            gitdir.mkdir(parents=True)
            (gitdir / "HEAD").write_text("ref: refs/heads/t3/sts-33-scroll-only-tall-verses\n")
            wt1 = root / "wt1"
            wt1.mkdir()
            (wt1 / ".git").write_text(f"gitdir: {gitdir}\n")
            self.assertEqual(lane.worktree_branch(str(wt1)), "t3/sts-33-scroll-only-tall-verses")

            # 2. Worktree with relative gitdir file
            wt2 = root / "wt2"
            wt2.mkdir()
            (wt2 / ".git").write_text("gitdir: ../repo/.git/worktrees/wt1\n")
            self.assertEqual(lane.worktree_branch(str(wt2)), "t3/sts-33-scroll-only-tall-verses")

            # 3. Standard .git directory
            normal = root / "normal"
            (normal / ".git").mkdir(parents=True)
            (normal / ".git" / "HEAD").write_text("ref: refs/heads/t3/feat-branch\n")
            self.assertEqual(lane.worktree_branch(str(normal)), "t3/feat-branch")

            # 4. Detached HEAD returns empty string
            (normal / ".git" / "HEAD").write_text("deadbeef" * 5 + "\n")
            self.assertEqual(lane.worktree_branch(str(normal)), "")

            # 5. Missing / non-git path returns empty string
            self.assertEqual(lane.worktree_branch(str(root / "missing")), "")
            self.assertEqual(lane.worktree_branch(""), "")

    def test_find_builder_by_branch_matches_worktree_and_prs_and_excludes_reviews(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gitdir = root / "gitdir"
            gitdir.mkdir()
            (gitdir / "HEAD").write_text("ref: refs/heads/t3/sts-33-scroll-only-tall-verses\n")
            wt = root / "wt"
            wt.mkdir()
            (wt / ".git").write_text(f"gitdir: {gitdir}\n")

            repo = "shyamsivakumar/scripture-scroll"
            pr = {"number": 91, "headRefName": "t3/sts-33-scroll-only-tall-verses"}
            threads = [
                {"threadId": "t-gate", "projectId": "p-sts", "title": "STS-90 review #91", "branch": "t3/sts-33-scroll-only-tall-verses", "updatedAt": "2026-12-01T16:00:00Z"},
                {"threadId": "thread:subagent:abc", "projectId": "p-sts", "title": "STS-28b worker", "branch": "t3/sts-33-scroll-only-tall-verses", "updatedAt": "2026-12-01T16:01:00Z"},
                {"threadId": "t-other-repo", "projectId": "p-other", "title": "Other", "branch": "t3/sts-33-scroll-only-tall-verses", "updatedAt": "2026-12-01T16:02:00Z"},
                {"threadId": "t-old-pr", "projectId": "p-sts", "title": "STS-28b build", "updatedAt": "2026-12-01T14:00:00Z", "pullRequests": [{"repository": repo, "number": 91}]},
                {"threadId": "t-live-wt", "projectId": "p-sts", "title": "STS-28b · build · continue", "updatedAt": "2026-12-01T15:00:00Z", "pullRequests": []},
            ]
            details = {"t-live-wt": {"branch": None, "worktreePath": str(wt)}}
            # Live worktree thread wins over older non-live PR-linked thread
            hit = lane.find_builder_by_branch(
                repo, pr, threads, read_thread_fn=lambda tid: details.get(tid, {}),
                project_id="p-sts", live_ids={"t-live-wt"},
            )
            self.assertEqual(hit, "t-live-wt")

            # Without live thread, falls back to pullRequests match
            hit2 = lane.find_builder_by_branch(
                repo, pr, threads[:4], read_thread_fn=lambda tid: {},
                project_id="p-sts", live_ids=set(),
            )
            self.assertEqual(hit2, "t-old-pr")

            # Main/master branches never match by branch name
            main_pr = {"number": 999, "headRefName": "main"}
            hit3 = lane.find_builder_by_branch(
                repo, main_pr, [{"threadId": "t-main", "projectId": "p-sts", "title": "chore", "branch": "main"}],
                project_id="p-sts",
            )
            self.assertEqual(hit3, "")

    def test_pr_action_keeps_build_here_off_needs_you(self):
        pr = {"headRefOid": "a" * 40, "body": "Refs #1377", "isDraft": False, "mergeable": "MERGEABLE", "statusCheckRollup": []}
        passed_pr = {**pr, "body": f"Refs #1377\nBuilder check: PASS {'a' * 40}\n"}
        cfg = {
            "shyamsivakumar/mac-ops": {"key": "MO", "build": "here"},
            "shyamsivakumar/scripture-scroll": {"key": "STS"},
        }
        with patch.object(lane, "CFG", cfg):
            # build: here (mac-ops #1379) reports true state with action none, never needs-you
            self.assertEqual(lane.pr_action(pr, "", repo="shyamsivakumar/mac-ops"), ("check-missing", "none"))
            self.assertEqual(lane.pr_action(passed_pr, "", repo="shyamsivakumar/mac-ops", scope_failed=True), ("scope-fail", "none"))
            self.assertEqual(lane.pr_action(passed_pr, "", verdict="FAIL", repo="shyamsivakumar/mac-ops"), ("gate-fail", "none"))
            self.assertEqual(lane.pr_action(passed_pr, "", repo="shyamsivakumar/mac-ops"), ("ready-for-gate", "gate"))
            self.assertEqual(lane.pr_action(passed_pr, "", verdict="PASS", repo="shyamsivakumar/mac-ops"), ("gate-pass-unmerged", "merge"))
            # non-build-here repo with no builder still reports needs-you
            self.assertEqual(lane.pr_action(pr, "", repo="shyamsivakumar/scripture-scroll"), ("needs-you", "needs-you"))
            # live builder reports state + none
            self.assertEqual(lane.pr_action(pr, "t-live", builder_live=True, repo="shyamsivakumar/scripture-scroll"), ("check-missing", "none"))

    def test_overnight_resolve_pr_builder_prefers_live_branch_and_caches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gitdir = root / "gd"
            gitdir.mkdir()
            (gitdir / "HEAD").write_text("ref: refs/heads/t3/sts-33-scroll-only-tall-verses\n")
            wt = root / "wt"
            wt.mkdir()
            (wt / ".git").write_text(f"gitdir: {gitdir}\n")

            repo = "shyamsivakumar/scripture-scroll"
            pull = {"number": 91, "headRefName": "t3/sts-33-scroll-only-tall-verses"}
            live = {
                "ids": {"t-live-wt"},
                "keys": set(),
                "threads": [{"threadId": "t-live-wt", "projectId": "p-sts", "title": "STS-28b continue", "updatedAt": "2026-12-01T15:00:00Z"}],
            }
            calls = []

            def fake_run(cmd, *_a, **_kw):
                calls.append((cmd[2], json.loads(cmd[3])))
                if cmd[2] == "t3_thread_read":
                    return json.dumps({"thread": {"threadId": "t-live-wt", "branch": None, "worktreePath": str(wt)}})
                return json.dumps({"threads": []})

            project_cache, detail_cache = {}, {}
            with patch.object(overnight, "run", side_effect=fake_run), \
                 patch.object(lane, "CFG", {repo: {"key": "STS", "projectId": "p-sts"}}):
                # Dead receipt exists, but live worktree builder on PR branch wins!
                receipts = {f"ticket:{repo}#90:a1": "t-dead-receipt"}
                tid, attempt = overnight.resolve_pr_builder(
                    repo, pull, 90, receipts, live, {repo: "STS"}, 9999999999.0,
                    project_cache, detail_cache, lane,
                )
                self.assertEqual(tid, "t-live-wt")
                self.assertEqual(attempt, 1)
                self.assertEqual(len(calls), 1)
                # Second call reuses detail_cache with zero extra RPCs
                tid2, _ = overnight.resolve_pr_builder(
                    repo, pull, 90, receipts, live, {repo: "STS"}, 9999999999.0,
                    project_cache, detail_cache, lane,
                )
                self.assertEqual(tid2, "t-live-wt")
                self.assertEqual(len(calls), 1)

    def test_read_live_threads_retains_thread_objects(self):
        sample = {"threads": [{"threadId": "t-1", "title": "STS-28b build", "projectId": "p-sts"}]}
        with patch.object(overnight, "run", return_value=json.dumps(sample)):
            state = overnight.read_live_threads(9999999999.0)
        self.assertEqual(state["ids"], {"t-1"})
        self.assertEqual(len(state["threads"]), 1)
        self.assertEqual(state["threads"][0]["threadId"], "t-1")


if __name__ == "__main__":
    unittest.main()
