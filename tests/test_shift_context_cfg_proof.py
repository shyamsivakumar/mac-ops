from contextlib import redirect_stdout
import importlib.machinery
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import DEFAULT, patch


ROOT = Path(__file__).resolve().parents[1]
REPOS = ("fixture/one", "fixture/two")


class ShiftContextConfigProof(unittest.TestCase):
    def test_run_pass_uses_supplied_cfg_in_workers_without_overnight(self):
        cfg = {
            REPOS[0]: {"projectId": "project-ONE", "key": "ONE", "build": "here"},
            REPOS[1]: {"projectId": "project-TWO", "key": "TWO", "build": "here"},
        }
        snapshot = {"tickets": [], "repos": {repo: {"prs": [], "issues": []} for repo in REPOS}}
        output = io.StringIO()
        with patch.dict(sys.modules, {"overnight": None}), patch.object(
            sys, "path", [str(ROOT / "coordinator/overnight"), *sys.path],
        ):
            import lane_driver as lane

            with patch.multiple(
                lane, LANE_REPOS=list(REPOS), MERGE_REPOS=[], STALL_STATE={}, STALL_EVENTS=[],
                PASS_PRS={}, PASS_WORKTREES={}, SNAPSHOT={}, DRY=True, LANE_FLOOR=0,
                watchdog=DEFAULT, drift_ff=DEFAULT, recover_dead_runs=DEFAULT,
                board_snapshot=DEFAULT, t3=DEFAULT, settle_merged_prs=DEFAULT,
                stall_receipts=DEFAULT, check_experiments=DEFAULT, check_verify_fixes=DEFAULT,
                top_up_fixes=DEFAULT,
            ) as mocks, patch.object(lane.orb_bridge, "on", return_value=False), redirect_stdout(output):
                original = dict(lane.CFG)
                mocks["board_snapshot"].return_value = snapshot
                mocks["stall_receipts"].return_value = {}

                def read_threads(tool, args):
                    self.assertEqual(tool, "t3_thread_list")
                    self.assertIsNone(sys.modules["overnight"])
                    if args["projectId"] == "project-ONE":
                        raise subprocess.TimeoutExpired(["fixture"], 1)
                    return {"threads": [{"title": "worker two"}]}

                mocks["t3"].side_effect = read_threads
                ledger = {}
                with self.assertRaisesRegex(RuntimeError, "lane pass completed with 1 item failures"):
                    lane.run_pass(ledger, cfg=cfg)
                self.assertCountEqual(
                    [call.args[1]["projectId"] for call in mocks["t3"].call_args_list],
                    ["project-ONE", "project-TWO"],
                )
                self.assertEqual(dict(lane.CFG), original)
                self.assertIn("TWO   busy (live: worker two)", output.getvalue())

                mocks["t3"].side_effect = None
                mocks["t3"].return_value = {"threads": []}
                lane.run_pass({}, cfg=cfg)
                self.assertEqual(dict(lane.CFG), original)

    def test_collect_items_returns_fresh_cfg_and_leaves_lane_cfg_unchanged(self):
        path = ROOT / "coordinator/overnight/overnight"
        loader = importlib.machinery.SourceFileLoader("overnight_shift_context_proof", str(path))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        overnight = importlib.util.module_from_spec(spec)
        loader.exec_module(overnight)
        import lane_driver as lane

        def collect(**kwargs):
            return overnight.collect_items(1, [(REPOS[0], "ONE")], [], {}, {}, [], {}, **kwargs)

        prior = {REPOS[0]: {"projectId": "prior"}}
        with tempfile.TemporaryDirectory() as directory, patch.dict(lane.CFG, prior, clear=True), patch.multiple(
            overnight, config_path=DEFAULT, read_pull_requests=DEFAULT,
            read_queue_state=DEFAULT, read_live_threads=DEFAULT,
        ) as mocks:
            filename = Path(directory) / "tickets.json"
            mocks["config_path"].return_value = filename
            mocks["read_pull_requests"].return_value = ([], False)
            mocks["read_queue_state"].return_value = {"gatedHeads": set(), "queuedTickets": set()}
            mocks["read_live_threads"].return_value = {"ids": set()}
            self.assertEqual(dict(lane.CFG), prior)
            for project_id in ("first", "second"):
                cfg = {REPOS[0]: {"key": "ONE", "projectId": project_id}}
                filename.write_text(json.dumps({"repos": cfg}))
                self.assertEqual(collect()["cfg"], cfg)
                self.assertEqual(dict(lane.CFG), prior)
            filename.write_text("{")
            self.assertEqual(collect()["cfg"], {})
            filename.unlink()
            self.assertEqual(collect()["cfg"], {})
            mocks["config_path"].reset_mock()
            self.assertIs(collect(cfg=cfg)["cfg"], cfg)
            mocks["config_path"].assert_not_called()
            self.assertEqual(dict(lane.CFG), prior)
