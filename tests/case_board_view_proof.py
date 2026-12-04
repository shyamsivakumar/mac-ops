"""Proof for MO-1507: decisions board as a journal read view."""

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "coordinator" / "bin"
VIEWS_PATH = BIN / "views.py"


def load_views():
    sys.path.insert(0, str(BIN))
    spec = importlib.util.spec_from_file_location("views_mo1507", VIEWS_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BoardViewProof(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.views = load_views()

    def ids(self, result):
        return [item["id"] for item in result["items"]]

    def test_raise_then_withdraw_leaves_no_item(self):
        rows = [
            {
                "event": "alarm_raised",
                "data": {
                    "alarm": "a-1",
                    "group": "Coordinator",
                    "board": "/tmp/d.json",
                },
            },
            {
                "event": "alarm_withdrawn",
                "data": {
                    "alarm": "a-1",
                    "group": "Coordinator",
                    "board": "/tmp/d.json",
                },
            },
        ]
        result = self.views.board_view(rows)
        self.assertEqual(result["items"], [])
        self.assertEqual(result["unreadable"], 0)

    def test_raise_twice_leaves_one_item(self):
        rows = [
            {
                "event": "alarm_raised",
                "data": {
                    "alarm": "a-1",
                    "group": "Coordinator",
                    "board": "/tmp/d.json",
                },
            },
            {
                "event": "alarm_raised",
                "data": {
                    "alarm": "a-1",
                    "group": "Coordinator",
                    "board": "/tmp/d.json",
                },
            },
        ]
        result = self.views.board_view(rows)
        self.assertEqual(self.ids(result), ["a-1"])
        self.assertEqual(result["items"][0]["board"], "/tmp/d.json")
        self.assertEqual(result["items"][0]["kind"], "Coordinator")
        self.assertEqual(result["unreadable"], 0)

    def test_answered_decision_is_not_open(self):
        rows = [
            {
                "event": "decision_shown",
                "item": "dec-1",
                "kind": "ops",
                "data": {"title": "Ship it?"},
            },
            {
                "event": "decision_answered",
                "item": "dec-1",
                "kind": "ops",
                "data": {"answer": "yes"},
            },
        ]
        result = self.views.board_view(rows)
        self.assertEqual(result["items"], [])
        self.assertEqual(result["unreadable"], 0)

    def test_unreadable_rows_are_counted_not_fatal(self):
        rows = [
            "not-a-row",
            {"event": "alarm_raised", "data": ["bad"]},
            {"event": "alarm_raised", "data": {"alarm": 9}},
            {"event": "decision_shown", "item": None, "data": {}},
            {"event": "board_cli", "data": {"verb": "raise"}},
            {
                "event": "alarm_raised",
                "data": {"alarm": "keep", "group": "G", "board": "/b.json"},
            },
            {"event": "merged", "repo": "x/y", "pr": 1},
        ]
        result = self.views.board_view(rows)
        self.assertEqual(self.ids(result), ["keep"])
        self.assertEqual(result["unreadable"], 5)

    def test_diff_cli_prints_view_and_file_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            decisions = Path(tmp) / "decisions.json"
            decisions.write_text(
                json.dumps({"items": [{"id": "on-file"}, {"id": "both"}]})
            )
            rows = [
                {
                    "event": "alarm_raised",
                    "data": {"alarm": "in-view", "group": "G", "board": str(decisions)},
                },
                {
                    "event": "alarm_raised",
                    "data": {"alarm": "both", "group": "G", "board": str(decisions)},
                },
            ]
            with mock.patch.object(
                self.views.journal, "recent_rows", return_value=rows
            ):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = self.views.main(["--diff", "--decisions", str(decisions)])
            self.assertEqual(code, 0)
            text = out.getvalue()
            self.assertIn("view not in decisions.json:", text)
            self.assertIn("  in-view", text)
            self.assertIn("decisions.json not in view:", text)
            self.assertIn("  on-file", text)
            self.assertNotIn(
                "  both\n", text.split("decisions.json not in view:")[0] + "\n"
            )

    def test_module_does_not_write_decisions(self):
        with tempfile.TemporaryDirectory() as tmp:
            decisions = Path(tmp) / "decisions.json"
            before = json.dumps({"items": [{"id": "stay"}]})
            decisions.write_text(before)
            env = {**os.environ, "COORDINATOR_DECISIONS": str(decisions)}
            subprocess.run(
                [
                    sys.executable,
                    str(VIEWS_PATH),
                    "--diff",
                    "--decisions",
                    str(decisions),
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=30,
                env=env,
                cwd=str(ROOT),
            )
            self.assertEqual(decisions.read_text(), before)


    def test_withdraw_is_per_board(self):
        rows = [
            {"event": "alarm_raised", "data": {"alarm": "a-1", "group": "G", "board": "/owner.json"}},
            {"event": "alarm_raised", "data": {"alarm": "a-1", "group": "G", "board": "/scratch.json"}},
            {"event": "alarm_withdrawn", "data": {"alarm": "a-1", "group": "G", "board": "/scratch.json"}},
        ]
        result = self.views.board_view(rows)
        self.assertEqual([(i["id"], i["board"]) for i in result["items"]],
                         [("a-1", "/owner.json")])

    def test_diff_filters_to_selected_board(self):
        with tempfile.TemporaryDirectory() as tmp:
            decisions = Path(tmp) / "decisions.json"
            other = Path(tmp) / "other.json"
            decisions.write_text(json.dumps({"items": [{"id": "on-file"}]}))
            rows = [
                {"event": "alarm_raised", "data": {"alarm": "on-file", "group": "G", "board": str(other)}},
                {"event": "alarm_raised", "data": {"alarm": "live-only", "group": "G", "board": str(decisions)}},
            ]
            with mock.patch.object(self.views.journal, "recent_rows", return_value=rows):
                out = io.StringIO()
                with redirect_stdout(out):
                    code = self.views.main(["--diff", "--decisions", str(decisions)])
            self.assertEqual(code, 0)
            text = out.getvalue()
            self.assertIn("  live-only", text)
            self.assertNotIn("on-file", text.split("decisions.json not in view:")[0])
            self.assertIn("  on-file", text.split("decisions.json not in view:")[1])

    def test_title_comes_from_journaled_rows(self):
        rows = [
            {"event": "decision_shown", "item": "d-1", "kind": "ops", "data": {"title": "Ask?"}},
            {"event": "board_cli", "data": {"verb": "raise", "id": "c-1",
                                           "card": {"title": "CLI", "group": "G"}}},
        ]
        result = self.views.board_view(rows)
        by_id = {i["id"]: i for i in result["items"]}
        self.assertEqual(by_id["d-1"]["title"], "Ask?")
        self.assertEqual(by_id["c-1"]["title"], "CLI")

    def test_alarm_title_from_journal_group_not_board_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            board = Path(tmp) / "owner.json"
            board.write_text(json.dumps({
                "items": [{"id": "a-1", "title": "File card title", "group": "G"}],
            }))
            rows = [{"event": "alarm_raised",
                     "data": {"alarm": "a-1", "group": "Coordinator", "board": str(board)}}]
            first = self.views.board_view(rows)
            self.assertEqual(first["items"][0]["title"], "Coordinator")
            board.write_text(json.dumps({
                "items": [{"id": "a-1", "title": "Edited card title", "group": "G"}],
            }))
            second = self.views.board_view(rows)
            self.assertEqual(second["items"][0]["title"], "Coordinator")
            self.assertEqual(first["items"][0]["title"], second["items"][0]["title"])

    def test_decision_shown_title_does_not_cross_boards(self):
        rows = [
            {"event": "alarm_raised",
             "data": {"alarm": "a-1", "group": "OwnerGroup", "board": "/owner.json"}},
            {"event": "decision_shown", "item": "a-1", "kind": "ops",
             "data": {"title": "Shown on decisions"}},
        ]
        result = self.views.board_view(rows)
        by_board = {(i["board"], i["id"]): i for i in result["items"]}
        self.assertEqual(by_board[("/owner.json", "a-1")]["title"], "OwnerGroup")
        default = self.views._board(self.views.DEFAULT_BOARD)
        self.assertEqual(by_board[(default, "a-1")]["title"], "Shown on decisions")

    def test_alarm_title_fallback_without_board_file(self):
        rows = [{"event": "alarm_raised",
                 "data": {"alarm": "ghost", "group": "Ops", "board": "/no/such/board.json"}}]
        result = self.views.board_view(rows)
        self.assertEqual(result["items"][0]["title"], "Ops")



if __name__ == "__main__":
    unittest.main()
