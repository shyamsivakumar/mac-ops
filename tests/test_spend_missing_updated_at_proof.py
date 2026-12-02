from contextlib import ExitStack, redirect_stderr
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from tests.test_check_proof import BIN, load


def page(*threads, cursor=None):
    return 0, json.dumps({"threads": threads, "nextCursor": cursor})


class SpendMissingUpdatedAtProof(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.coordq = load(BIN / "coordq", "spend_missing_updated_at_coordq")
        queue = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch.object(self.coordq, "DIR", str(queue)))
        (queue / "config.json").write_text(json.dumps({"spendCapTokens": 100, "stallMinutes": 10}))
        clock = stack.enter_context(patch.object(self.coordq, "time", wraps=self.coordq.time))
        clock.time.return_value = datetime(2026, 12, 2, 12, tzinfo=timezone.utc).timestamp()

        receipts = {f"ticket:example/repo#{number}:a1": thread for number, thread in enumerate(
            ("unknown", "at-cap", "idle", "fresh", "null"), start=1
        )}
        self.ticket_costs = Mock(side_effect=lambda tickets, *_: {
            "tokens": {"total": 100 if tickets == [("example/repo", 2)] else 99},
        })
        scorecard = SimpleNamespace(load_cost_sources=lambda: (receipts, "fixture-db"),
                                    ticket_costs=self.ticket_costs)
        stack.enter_context(patch.object(self.coordq, "scorecard_module", return_value=scorecard))
        self.t3_call = stack.enter_context(patch.object(self.coordq, "call"))
        self.journal = stack.enter_context(patch.object(self.coordq.journal, "emit"))
        self.stderr = io.StringIO()
        stack.enter_context(redirect_stderr(self.stderr))
        stack.enter_context(patch.object(sys, "argv", ["coordq", "spend"]))

    def interrupts(self):
        return [request for request in self.t3_call.call_args_list if request.args[0] == "t3_thread_interrupt"]

    def test_missing_timestamp_does_not_guess_from_created_at(self):
        self.t3_call.side_effect = [page({"threadId": "unknown", "createdAt": "2026-12-01T00:00:00Z"})]
        self.assertIsNone(self.coordq.main())
        self.assertEqual(self.interrupts(), [])
        self.assertNotIn("cardStops", self.coordq.load())
        self.journal.assert_not_called()
        self.assertIn("spend: 1 rows had no updatedAt (not judged idle)", self.stderr.getvalue())

    def test_missing_timestamp_still_stops_at_the_token_cap(self):
        self.t3_call.side_effect = [page({"threadId": "at-cap"}), (0, "")]
        self.assertIsNone(self.coordq.main())
        self.assertEqual(self.interrupts(), [call("t3_thread_interrupt", {"threadId": "at-cap", "stop": True})])
        reason = "spend cap: 100 tokens, cap 100"
        self.assertEqual(self.coordq.load()["cardStops"]["at-cap"]["reason"], reason)
        self.journal.assert_called_once_with("card_stopped", "coordq", repo="example/repo", ticket=2, reason=reason)
        self.assertIn("spend: 1 rows had no updatedAt (not judged idle)", self.stderr.getvalue())

    def test_timestamped_rows_keep_stall_decisions_across_pages(self):
        self.t3_call.side_effect = [
            page({"threadId": "idle", "updatedAt": "2026-12-02T11:50:00Z"},
                 {"threadId": "not-a-ticket"}, cursor="page-two"),
            page({"threadId": "fresh", "updatedAt": "2026-12-02T11:50:01Z"},
                 {"threadId": "null", "updatedAt": None}),
            (0, ""),
        ]
        self.assertIsNone(self.coordq.main())
        self.assertEqual(self.t3_call.call_args_list[1].args[1]["cursor"], "page-two")
        self.assertEqual(self.interrupts(), [call("t3_thread_interrupt", {"threadId": "idle", "stop": True})])
        self.assertEqual(self.coordq.load()["cardStops"]["idle"]["reason"],
                         "stall: no progress for 10 min, limit 10")
        skip_lines = [line for line in self.stderr.getvalue().splitlines() if "no updatedAt" in line]
        self.assertEqual(len(skip_lines), 1)
        self.assertTrue(skip_lines[0].endswith("spend: 2 rows had no updatedAt (not judged idle)"))

    def test_read_failure_stops_nothing_even_after_one_page(self):
        failure = (1, "fixture read failed")
        first_page = page({"threadId": "at-cap"}, cursor="page-two")
        for responses in ([failure], [first_page, failure]):
            with self.subTest(pages=len(responses)):
                self.t3_call.reset_mock(side_effect=True)
                self.t3_call.side_effect = responses
                self.stderr.truncate(0)
                self.stderr.seek(0)
                with self.assertRaises(SystemExit) as raised:
                    self.coordq.main()
                self.assertEqual(raised.exception.code, 1)
                self.assertIn("spend: cannot read every thread, nothing stopped: fixture read failed",
                              self.stderr.getvalue())
                self.assertEqual(self.interrupts(), [])
                self.assertNotIn("cardStops", self.coordq.load())
                self.ticket_costs.assert_not_called()
                self.journal.assert_not_called()

    def test_malformed_timestamp_never_interrupts_its_thread(self):
        self.t3_call.side_effect = [page({"threadId": "unknown", "updatedAt": ""})]
        with self.assertRaises(ValueError):
            self.coordq.main()
        self.assertEqual(self.interrupts(), [])
        self.assertNotIn("cardStops", self.coordq.load())
        self.journal.assert_not_called()
