"""Empirical proof tests for #1383: PR branch builder matching and build-here pr_action."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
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

    def test_project_isolation_and_unified_review_subagent_exclusions(self):
        repo = "shyamsivakumar/scripture-scroll"
        pr = {"number": 91, "headRefName": "t3/shared-branch"}
        # Unset project_id must NOT claim a thread from another project by branch alone.
        other_proj = [{"threadId": "t-other", "projectId": "p-other", "title": "Build", "branch": "t3/shared-branch"}]
        self.assertEqual(lane.find_builder_by_branch(repo, pr, other_proj, project_id="", live_ids={"t-other"}), "")
        # Exact linkedPullRequest (repo, number) establishes ownership even when project_id is unset.
        linked = [{"threadId": "t-linked", "projectId": "p-sts", "title": "Build", "linkedPullRequest": {"repository": repo, "number": 91}}]
        self.assertEqual(lane.find_builder_by_branch(repo, pr, linked, project_id="", live_ids={"t-linked"}), "t-linked")
        # taskType="review" with an innocent title is excluded on branch lookup.
        review_by_type = [{"threadId": "t-rev", "projectId": "p-sts", "taskType": "review", "title": "Inspect changes", "branch": "t3/shared-branch"}]
        self.assertEqual(lane.find_builder_by_branch(repo, pr, review_by_type, project_id="p-sts", live_ids={"t-rev"}), "")
        # Title fallback excludes subagent IDs, prereview titles, and taskType="review".
        fallback_threads = [
            {"threadId": "thread:subagent:1", "projectId": "p-mo", "title": "MO-1383 worker", "updatedAt": "2026-12-01T16:03:00Z"},
            {"threadId": "t-pre", "projectId": "p-mo", "title": "MO-1383 prereview", "updatedAt": "2026-12-01T16:02:00Z"},
            {"threadId": "t-type", "projectId": "p-mo", "taskType": "review", "title": "MO-1383 inspect", "updatedAt": "2026-12-01T16:01:00Z"},
            {"threadId": "t-ok", "projectId": "p-mo", "title": "MO-1383 build", "updatedAt": "2026-12-01T16:00:00Z"},
        ]
        with patch.object(overnight, "run", return_value=json.dumps({"threads": fallback_threads})), \
             patch.object(lane, "CFG", {"shyamsivakumar/mac-ops": {"key": "MO", "projectId": "p-mo"}}):
            tid, _ = overnight.resolve_pr_builder(
                "shyamsivakumar/mac-ops", {"number": 1385, "headRefName": "t3/no-branch-match"}, 1383,
                {}, {"ids": set(), "keys": set(), "threads": []}, {"shyamsivakumar/mac-ops": "MO"},
                9999999999.0, {"p-mo": []}, {}, lane,
            )
            self.assertEqual(tid, "t-ok")
        # Role-less live gate thread (recorded in receipts) with innocent title and linked PR is excluded across all paths.
        gate_live = {
            "ids": {"t-gate-id"}, "keys": set(),
            "threads": [{"threadId": "t-gate-id", "projectId": "p-sts", "title": "Inspect changes", "branch": "t3/shared-branch",
                         "linkedPullRequest": {"repository": repo, "number": 91}}],
        }
        receipts = {f"gate:{repo}#91:{'a' * 40}": "t-gate-id"}
        with patch.object(overnight, "run", return_value=json.dumps({"threads": gate_live["threads"]})), \
             patch.object(lane, "CFG", {repo: {"key": "STS", "projectId": "p-sts"}}):
            tid_g, _ = overnight.resolve_pr_builder(
                repo, pr, 90, receipts, gate_live, {repo: "STS"}, 9999999999.0, {}, {}, lane,
            )
            self.assertEqual(tid_g, "")

    def test_collect_items_loads_config_for_build_here_and_rejects_cross_project_live_branch(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "repos.json"
            cfg_file.write_text(json.dumps({
                "repos": {
                    "shyamsivakumar/mac-ops": {"key": "MO", "build": "here", "projectId": "p-mo"},
                    "shyamsivakumar/scripture-scroll": {"key": "STS"},
                }
            }))
            head = "a" * 40
            mo_pr = {
                "number": 1379, "title": "MO-1377 speed rules", "url": "https://example/1379",
                "headRefOid": head, "headRefName": "t3/speed-1377", "isDraft": False,
                "mergeable": "MERGEABLE", "body": "Refs #1377", "updatedAt": "2026-12-01T16:00:00Z",
            }
            sts_pr = {
                "number": 91, "title": "STS-90 scroll", "url": "https://example/91",
                "headRefOid": head, "headRefName": "t3/shared", "isDraft": False,
                "mergeable": "MERGEABLE", "body": "Refs #90", "updatedAt": "2026-12-01T16:00:00Z",
            }
            live = {
                "ids": {"t-foreign"}, "keys": set(), "error": "",
                "threads": [{"threadId": "t-foreign", "projectId": "p-other", "title": "Other", "branch": "t3/shared"}],
            }
            with patch.object(lane, "CFG", {}), \
                 patch.object(overnight, "config_path", return_value=cfg_file), \
                 patch.object(overnight, "read_pull_requests", side_effect=lambda r, _d: ([mo_pr] if r.endswith("mac-ops") else [sts_pr], False)), \
                 patch.object(overnight, "read_all_checks", return_value={("shyamsivakumar/mac-ops", 1379): ([], ""), ("shyamsivakumar/scripture-scroll", 91): ([], "")}), \
                 patch.object(overnight, "read_queue_state", return_value={"gatedHeads": set(), "queuedTickets": set(), "items": []}), \
                 patch.object(overnight, "read_live_threads", return_value=live), \
                 patch.object(overnight, "run", return_value=json.dumps({"threads": []})):
                res = overnight.collect_items(
                    issues=[], drops=[], bodies={}, open_numbers={},
                    repos=[("shyamsivakumar/mac-ops", "MO"), ("shyamsivakumar/scripture-scroll", "STS")],
                    receipts={}, deadline=9999999999.0,
                    budget={"retry_cap": 2},
                )
            items = {(it["repo"], it["number"]): it for it in res["failing"] + res["gate_pass"] + res["in_flight"]}
            # mac-ops (build: here) loaded from config_path in fresh process -> check-missing/none, NOT needs-you
            self.assertEqual(items[("shyamsivakumar/mac-ops", 1379)]["state"], "check-missing")
            self.assertEqual(items[("shyamsivakumar/mac-ops", 1379)]["action"], "none")
            # scripture-scroll (no projectId in config) does NOT accept foreign-project live branch thread
            self.assertFalse(items[("shyamsivakumar/scripture-scroll", 91)]["builderLive"])
            self.assertEqual(items[("shyamsivakumar/scripture-scroll", 91)]["action"], "needs-you")


if __name__ == "__main__":
    unittest.main()
