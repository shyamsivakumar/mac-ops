from contextlib import ExitStack, redirect_stdout
import io
import json
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tests.test_check_proof import BIN, load


class CardStopsClearOnCloseProof(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.coordq = load(BIN / "coordq", "card_stops_clear_on_close_coordq")
        directory = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch.object(self.coordq, "DIR", str(directory)))
        stack.enter_context(patch.object(self.coordq, "LANE_LEDGER", directory / "ledger.json"))
        stack.enter_context(patch.object(self.coordq, "tick_alarm", return_value=None))
        stack.enter_context(patch.object(self.coordq.journal, "emit"))
        (directory / "config.json").write_text('{"cap": 6, "spendCapTokens": 100}')
        self.closed = {"ticket": "example/repo#7", "reason": "stall", "at": 100}
        self.open = {"ticket": "example/other#7", "reason": "spend cap", "at": 101}
        self.stops = {"closed-1": self.closed, "closed-2": self.closed, "open": self.open}
        self.write_queue(self.stops)
        self.ticket_costs = Mock(return_value={"tokens": {"total": 100}})
        scorecard = SimpleNamespace(
            load_cost_sources=lambda: ({"ticket:example/repo#7:a1": "closed-1"}, "fixture-db"),
            ticket_costs=self.ticket_costs,
        )
        stack.enter_context(patch.object(self.coordq, "scorecard_module", return_value=scorecard))
        self.threads = stack.enter_context(patch.object(self.coordq, "call", return_value=(
            0, json.dumps({"total": 1, "threads": [{"threadId": "closed-1"}]}),
        )))
        self.replies = {
            "repos/example/repo/issues/7": {"number": 7, "state": "closed"},
            "repos/example/other/issues/7": {"number": 7, "state": "open"},
        }
        self.read = stack.enter_context(patch.object(self.coordq.gh_gateway, "run",
                                                     side_effect=self.read_issue))

    def read_issue(self, command, **kwargs):
        self.assertEqual(command[:2], ["gh", "api"])
        reply = self.replies[command[2]]
        if isinstance(reply, Exception):
            raise reply
        if reply is None:
            return CompletedProcess(command, 1, "", "HTTP 404")
        return CompletedProcess(command, 0, reply if isinstance(reply, str) else json.dumps(reply), "")

    def write_queue(self, stops):
        with self.coordq.Lock(True):
            self.coordq.save({"next": 1, "items": [], "cardStops": stops})

    def run_coordq(self, *args):
        output = io.StringIO()
        with patch.object(sys, "argv", ["coordq", *args]), redirect_stdout(output):
            self.coordq.main()
        return output.getvalue()

    def test_status_hides_confirmed_closed_stops_before_spend(self):
        status = json.loads(self.run_coordq("status"))
        self.assertEqual(status["stuck"], ["example/other#7 open spend cap"])
        self.assertEqual(self.coordq.load()["cardStops"], self.stops)
        self.assertCountEqual([request.args[0][2] for request in self.read.call_args_list], self.replies)

    def test_spend_removes_all_closed_stops_and_keeps_open_stop(self):
        self.run_coordq("spend")
        self.assertEqual(self.coordq.load()["cardStops"], {"open": self.open})
        self.assertCountEqual([request.args[0][2] for request in self.read.call_args_list], self.replies)
        self.assertEqual([request.args[0] for request in self.threads.call_args_list], ["t3_thread_list"])
        self.ticket_costs.assert_not_called()

    def test_closed_stop_stays_removed_while_thread_remains_listed(self):
        self.run_coordq("spend")
        self.run_coordq("spend")
        self.assertEqual(self.coordq.load()["cardStops"], {"open": self.open})
        self.assertNotIn("t3_thread_interrupt", [request.args[0] for request in self.threads.call_args_list])
        self.ticket_costs.assert_not_called()

        self.threads.return_value = 0, '{"total": 0, "threads": []}'
        self.run_coordq("spend")
        self.assertEqual(self.coordq.load(), {"next": 1, "items": [], "cardStops": {"open": self.open}})

    def test_bad_references_and_unreadable_issues_stay_in_queue(self):
        failures = {"bad-ref": {"ticket": "bad", "reason": "stall"}}
        for number, reply in [(8, None), (9, TimeoutExpired("gh", 1)), (10, "{"),
                              (11, {"number": 11}), (12, {"number": 42, "state": "closed"})]:
            failures[str(number)] = {"ticket": f"example/repo#{number}", "reason": "stall"}
            self.replies[f"repos/example/repo/issues/{number}"] = reply
        self.write_queue({**self.stops, **failures})
        self.assertEqual(json.loads(self.run_coordq("status"))["stuck"], ["example/other#7 open spend cap"])
        self.run_coordq("spend")
        self.assertEqual(self.coordq.load()["cardStops"], {"open": self.open, **failures})

    def test_spend_preserves_new_record_written_during_issue_read(self):
        replacement = {**self.closed, "at": 102}

        def replace_during_read(command, **kwargs):
            if command[2] == "repos/example/repo/issues/7":
                self.write_queue({**self.stops, "closed-1": replacement})
            return self.read_issue(command, **kwargs)

        self.read.side_effect = replace_during_read
        self.run_coordq("spend")
        self.assertEqual(self.coordq.load()["cardStops"], {"closed-1": replacement, "open": self.open})

    def test_dry_run_leaves_closed_stops_alone(self):
        self.run_coordq("spend", "--dry-run")
        self.assertEqual(self.coordq.load()["cardStops"], self.stops)
        self.read.assert_not_called()
