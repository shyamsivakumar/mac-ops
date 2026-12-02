import importlib.machinery
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
REPOS = ["shyamsivakumar/alpha-agent", "shyamsivakumar/mac-ops"]
GOOD = {"shyamsivakumar/alpha-agent": {"prs": [{"number": 358, "headRefName": "b", "baseRefName": "main"}], "issues": []},
        "shyamsivakumar/mac-ops": {"prs": [], "issues": []}}


def load_lane():
    import sys
    for folder in ("coordinator/overnight", "coordinator/bin"):
        if str(ROOT / folder) not in sys.path:
            sys.path.insert(0, str(ROOT / folder))
    loader = importlib.machinery.SourceFileLoader("lane_driver", str(ROOT / "coordinator/overnight/lane_driver.py"))
    spec = importlib.util.spec_from_loader("lane_driver", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class SnapshotToleranceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch.dict(os.environ, {"COORDQ_DIR": self.tmp.name, "OVERNIGHT_LOOP_DIR": self.tmp.name,
                                                "COORDINATOR_MODELS": str(ROOT / "coordinator/models.json")}), patch("sys.stderr")]
        for p in self.patches:
            p.start()
        self.lane = load_lane()
        watcher = patch.object(self.lane, "watch_merges", side_effect=lambda: set(self.lane.CFG))
        watcher.start()
        self.patches.append(watcher)
        self.slept = []
        p = patch.object(self.lane.time, "sleep", side_effect=lambda s: self.slept.append(s))
        p.start(); self.patches.append(p)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def snapshot(self, fail_repo, ledger, cached=None):
        def fake(cmd, fresh=False):
            if cmd[:2] == ["ticket", "list"]:
                return {"issues": []}
            name = cmd[cmd.index("-R") + 1]  # both `gh pr list -R repo` and `gh issue list -R repo`
            if name == fail_repo:
                raise RuntimeError("snapshot read failed (exit 1)")
            return list(GOOD[name]["prs"]) if cmd[1] == "pr" else list(GOOD[name]["issues"])
        with patch.object(self.lane, "LANE_REPOS", REPOS), patch.object(self.lane, "PASS_PRS", {}), \
             patch.object(self.lane, "read_json", side_effect=fake), patch("builtins.print"):
            return self.lane.board_snapshot(ledger, force=True)  # a refresh is what can fail

    def test_a_failed_repo_keeps_its_last_good_entry_and_the_rest_read_fresh(self):
        ledger = {"_board_snapshot": {"repos": GOOD, "refreshed_pass": 0}}
        snap = self.snapshot("shyamsivakumar/alpha-agent", ledger)
        alpha, mo = snap["repos"]["shyamsivakumar/alpha-agent"], snap["repos"]["shyamsivakumar/mac-ops"]
        self.assertEqual(([p["number"] for p in alpha["prs"]], alpha.get("stale")), ([358], True))
        self.assertEqual((mo["prs"], mo.get("stale")), ([], None))
        self.assertEqual(ledger["_read_failures"], 1)
        self.assertEqual(self.slept, [])  # a first failure costs no delay

    def test_no_previous_entry_means_the_repo_is_absent_not_empty(self):
        snap = self.snapshot("shyamsivakumar/alpha-agent", {"_pass": 0})
        self.assertNotIn("shyamsivakumar/alpha-agent", snap["repos"])
        self.assertIn("shyamsivakumar/mac-ops", snap["repos"])

    def test_refresh_after_two_failures_backs_off_first(self):
        # Failure 1 (no delay), failure 2 (no delay), then the next refresh waits.
        ledger = {"_board_snapshot": {"repos": GOOD, "refreshed_pass": 0}}
        self.snapshot("shyamsivakumar/alpha-agent", ledger)
        self.assertEqual(self.slept, [])
        self.snapshot("shyamsivakumar/alpha-agent", ledger)
        self.assertEqual((self.slept, ledger["_read_failures"]), ([], 2))
        self.snapshot("shyamsivakumar/alpha-agent", ledger)
        self.assertEqual(self.slept, [self.lane.READ_BACKOFF_SECONDS])

    def test_a_clean_refresh_clears_the_failure_count(self):
        ledger = {"_board_snapshot": {"repos": GOOD, "refreshed_pass": 0}, "_read_failures": 3}
        self.snapshot(None, ledger)
        self.assertNotIn("_read_failures", ledger)
        self.assertNotIn("stale", ledger["_board_snapshot"]["repos"]["shyamsivakumar/alpha-agent"])

    def test_a_stale_repository_keeps_a_live_pr_round_cap_until_it_reads_clean(self):
        cap = "roundcap:shyamsivakumar/mac-ops#42"
        ledger = {cap: {"repo": "shyamsivakumar/mac-ops", "pr": 42}}
        stale = {"repos": {"shyamsivakumar/mac-ops": {"prs": [], "issues": [], "stale": True}}}
        self.lane.prune_round_caps(stale, ledger)
        self.assertIn(cap, ledger)  # the last good read had no #42, but it is not a read now
        clean = {"repos": {"shyamsivakumar/mac-ops": {"prs": [], "issues": []}}}
        self.lane.prune_round_caps(clean, ledger)
        self.assertNotIn(cap, ledger)  # a read taken now and truly empty still cleans up

    def test_stale_pr_is_re_read_before_merge(self):
        src = (ROOT / "coordinator/overnight/lane_driver.py").read_text()
        start = src.index("def merge_on_reviewed_base(")
        body = src[start:start + 2500]
        self.assertIn('"pr", "view"', body)  # the merge step reads the PR's own state and head first
        self.assertIn("merge_on_reviewed_base(repo, number, head, base)", src)  # the one caller, inside the merge step




    def test_missing_snapshot_repo_does_not_abort_later_repositories(self):
        visited = []
        import contextlib
        @contextlib.contextmanager
        def boundary(repo, label, ledger):
            visited.append((repo, label))
            yield
        snapshot = {"tickets": [], "repos": {"good": {"prs": [], "issues": []}}}
        with patch.object(self.lane, "LANE_REPOS", ["missing", "good"]),              patch.object(self.lane, "CFG", {"good": {"key": "G", "projectId": "fixture"}}),              patch.object(self.lane, "board_snapshot", return_value=snapshot),              patch.object(self.lane, "SNAPSHOT", snapshot),              patch.object(self.lane, "busy", return_value=""),              patch.object(self.lane, "item_boundary", side_effect=boundary),              patch.object(self.lane, "watchdog", return_value=None),              patch.object(self.lane, "drift_ff", return_value=None),              patch.object(self.lane, "stall_receipts", return_value={}),              patch.object(self.lane, "stall_markers", return_value={}),              patch.object(self.lane, "recover_dead_runs", return_value=None),              patch.object(self.lane, "settle_merged_prs", return_value=None),              patch.object(self.lane, "STALL_EVENTS", []),              patch.object(self.lane, "MERGE_REPOS", ["good"]):
            self.lane.run_pass({})
        self.assertIn(("good", "after-merge"), visited)  # the missing repo cannot abort the next one


if __name__ == "__main__":
    unittest.main()