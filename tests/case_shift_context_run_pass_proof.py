from argparse import Namespace
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import DEFAULT, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "coordinator/overnight"))

import lane_driver as lane
if __package__:
    from .overnight_selftest_proof import load_runner
else:
    from overnight_selftest_proof import load_runner

REPOS = ["fixture/one", "fixture/two"]


class ShiftContextRunPassProof(unittest.TestCase):
    def test_workers_use_shift_during_refresh_and_restore_lane_on_partial_failure(self):
        cfg = {repo: {"key": repo.split("/")[1], "build": "here"} for repo in REPOS}
        starting_snapshot = {"repos": {}}
        state = {}
        output = []
        shift = lane.Shift(cfg, REPOS, starting_snapshot, state, output.append)
        outer_repos, outer_snapshot = lane.LANE_REPOS, lane.SNAPSHOT
        outer_cfg, outer_stalls = dict(lane.CFG), lane.STALL_STATE
        outer_output = getattr(lane, "print", print)
        pull = {"number": 7, "isDraft": False}

        def start_pass():
            self.assertIs(lane.SNAPSHOT, starting_snapshot)

        def busy(repo):
            self.assertIs(lane.LANE_REPOS, REPOS)
            self.assertEqual(lane.CFG[repo], cfg[repo])
            self.assertEqual(lane.SNAPSHOT["repos"][repo]["prs"], [pull])
            if repo == REPOS[0]:
                raise subprocess.TimeoutExpired(["fixture"], 1)
            return ""

        with patch.multiple(
            lane, DRY=True, MERGE_REPOS=[], LANE_FLOOR=0,
            watchdog=DEFAULT, drift_ff=DEFAULT, read_backoff=DEFAULT,
            recover_dead_runs=DEFAULT, read_json=DEFAULT, open_prs=DEFAULT,
            busy=DEFAULT, act_on_pr=DEFAULT, settle_merged_prs=DEFAULT,
            stall_receipts=DEFAULT, check_experiments=DEFAULT, check_verify_fixes=DEFAULT,
            top_up_fixes=DEFAULT,
        ) as mocks:
            mocks["watchdog"].side_effect = start_pass
            mocks["read_json"].side_effect = lambda argv: {"issues": []} if argv[0] == "ticket" else []
            mocks["open_prs"].return_value = {7: pull}
            mocks["busy"].side_effect = busy
            mocks["act_on_pr"].return_value = "#7 observed"
            mocks["stall_receipts"].return_value = {}
            with self.assertRaisesRegex(RuntimeError, "lane pass completed with 1 item failures"):
                lane.run_pass(shift)
            mocks["busy"].assert_called()
            self.assertCountEqual([call.args[0] for call in mocks["busy"].call_args_list], REPOS)
            self.assertEqual(mocks["act_on_pr"].call_args.args[:2], (REPOS[1], 7))
            self.assertEqual(mocks["act_on_pr"].call_count, 1)

        self.assertIs(shift.snapshot, shift.ledger["_board_snapshot"])
        self.assertEqual(set(shift.snapshot["repos"]), set(REPOS))
        self.assertIs(shift.stall_state, state)
        self.assertIn("board_idle", state)
        self.assertTrue(any(f"ITEM ERROR repo={REPOS[0]}" in line for line in output))
        self.assertIn("two   #7 observed", output)
        self.assertIs(lane.LANE_REPOS, outer_repos)
        self.assertIs(lane.SNAPSHOT, outer_snapshot)
        self.assertIs(lane.STALL_STATE, outer_stalls)
        self.assertEqual(dict(lane.CFG), outer_cfg)
        self.assertIs(getattr(lane, "print", print), outer_output)

    def test_scheduled_shift_keeps_stall_events_on_pass_failure(self):
        runner = load_runner()
        state = {}
        event = {"kind": "board", "idle": 3}
        cfg = {repo: {"key": repo} for repo in REPOS}
        calls = []

        def fail_pass(shift):
            self.assertIsInstance(shift, lane.Shift)
            self.assertEqual(shift.repos, REPOS[:1])
            self.assertIs(shift.cfg, cfg)
            self.assertIs(shift.out, runner.emit)
            self.assertIs(shift.stall_state, state)
            self.assertEqual(lane.LANE_FLOOR, 7)
            shift.stall_state["board_idle"] = 3
            shift.stall_events.append(event)
            raise RuntimeError("fixture lane failure")

        def report(_, events, __, stall_state):
            calls.append("report")
            self.assertEqual(events, [event])
            self.assertIs(stall_state, state)
            return ["fixture stall recorded"]

        def save(_, stall_state):
            calls.append("save")
            self.assertIs(stall_state, state)
            self.assertEqual(stall_state["board_idle"], 3)

        with TemporaryDirectory() as root, patch.multiple(
            runner, take_shift_lock=DEFAULT, release_shift_lock=DEFAULT, load_policy=DEFAULT,
            cycle_allow=DEFAULT, load_config=DEFAULT, read_board=DEFAULT, health_cycle=DEFAULT,
            write_cycle_receipt=DEFAULT, write_shift_line=DEFAULT, wire_lane_decisions=DEFAULT,
            load_stall_state=DEFAULT, stall_records=DEFAULT, save_stall_state=DEFAULT, emit=DEFAULT,
        ) as commands, patch.multiple(
            lane, DRY=False, LANE_REPOS=REPOS, MERGE_REPOS=[], LANE_FLOOR=0,
            load_pass_inputs=DEFAULT, api_remaining=DEFAULT, watch_merges=DEFAULT,
            run_pass=DEFAULT, save_ledger=DEFAULT,
        ) as calls_to_lane, patch.object(runner.alarms, "configure"):
            commands["take_shift_lock"].return_value = (3, "")
            commands["load_policy"].return_value = ({"repos": REPOS[:1]}, "")
            commands["cycle_allow"].return_value = REPOS[:1]
            commands["load_config"].return_value = {"repos": cfg}
            commands["read_board"].return_value = ([], False)
            commands["health_cycle"].return_value = ([], [])
            commands["load_stall_state"].return_value = state
            commands["stall_records"].side_effect = report
            commands["save_stall_state"].side_effect = save
            calls_to_lane["load_pass_inputs"].return_value = ({}, {"repos": cfg, "lanes": {"floor": 7}})
            calls_to_lane["api_remaining"].return_value = {"core": 300}
            calls_to_lane["run_pass"].side_effect = fail_pass

            with self.assertRaisesRegex(RuntimeError, "fixture lane failure"):
                runner.cmd_shift(Namespace(root=root, dry_run=False, deadline=600))
            calls_to_lane["save_ledger"].assert_called_once_with({})
            commands["release_shift_lock"].assert_called_once_with(3)
            self.assertIs(lane.LANE_REPOS, REPOS)

        self.assertEqual(calls, ["report", "save"])
