"""Red-first proof tests for MO-1460: CloseStepTest and ticket.keep_open_partial never leak to live board/journal."""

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
BIN = ROOT / "coordinator" / "bin"
TESTS = ROOT / "tests"
if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))


def _load(path: Path, name: str):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class CloseCheckIsolationProofTest(unittest.TestCase):
    def test_close_step_test_does_not_write_default_board_or_journal_without_isolation_env(self):
        import test_close_check

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sentinel_board = root / "live-decisions.json"
            sentinel_board.write_text('{"items": []}\n')
            sentinel_owner = root / "mac-ops-owner.json"
            sentinel_journal = root / "live-journal"

            clean_env = {
                k: v
                for k, v in os.environ.items()
                if k not in (
                    "COORDINATOR_TEST_ISOLATION_DIR",
                    "COORDINATOR_DECISIONS",
                    "COORDINATOR_OWNER_BOARD",
                    "COORD_JOURNAL_DIR",
                )
            }

            with patch.dict(os.environ, clean_env, clear=True):
                case = test_close_check.CloseStepTest("test_a_failing_checklist_leaves_the_ticket_open")
                case.setUp()
                try:
                    case.ticket.journal._MIGRATED.add(str(sentinel_journal))
                    with patch.object(case.ticket.alarms, "DECISIONS_PATH", str(sentinel_board)), \
                         patch.object(case.ticket.journal, "DEFAULT_DIR", str(sentinel_journal)):
                        case.test_a_failing_checklist_leaves_the_ticket_open()
                        case.test_a_passing_checklist_closes_the_ticket()
                finally:
                    case.doCleanups()

            board_data = json.loads(sentinel_board.read_text())
            self.assertEqual(
                board_data["items"],
                [],
                f"CloseStepTest leaked fixture cards to default board: {board_data['items']}",
            )
            self.assertFalse(
                sentinel_owner.exists(),
                "CloseStepTest leaked fixture card to default owner board",
            )
            leaked_events = list(sentinel_journal.glob("events-*.jsonl")) if sentinel_journal.exists() else []
            self.assertEqual(
                leaked_events,
                [],
                f"CloseStepTest leaked fixture events to default journal: {leaked_events}",
            )

    def test_keep_open_partial_honors_coordinator_decisions_and_isolation_dir(self):
        ticket = _load(BIN / "ticket", "ticket_partial_isolation_proof")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sentinel_board = root / "live-decisions.json"
            sentinel_board.write_text('{"items": []}\n')
            isolated_board = root / "isolated-decisions.json"
            isolated_board.write_text('{"items": []}\n')
            iso_dir = root / "iso-dir"
            iso_dir.mkdir()
            journal_dir = root / "journal"
            journal_dir.mkdir()

            issue_payload = {
                "state": "OPEN",
                "stateReason": None,
                "labels": [{"name": "stage:started"}],
                "comments": [],
            }

            with patch.object(ticket, "gh_json", return_value=issue_payload), \
                 patch.object(ticket, "gh", return_value=""), \
                 patch.object(ticket, "swap_stage", return_value=None), \
                 patch.object(ticket.alarms, "DECISIONS_PATH", str(sentinel_board)), \
                 patch.object(ticket, "DEFAULT_DECISIONS", str(sentinel_board)):
                with patch.dict(
                    os.environ,
                    {
                        "COORDINATOR_DECISIONS": str(isolated_board),
                        "COORD_JOURNAL_DIR": str(journal_dir),
                    },
                    clear=False,
                ):
                    ticket.keep_open_partial(
                        "shyamsivakumar/mac-ops", 524, 12, "b" * 40, "c" * 40, "leftover item"
                    )

                self.assertEqual(json.loads(sentinel_board.read_text())["items"], [])
                # mac-ops partial cards go to the owner board beside the isolated decisions board (t1j, 2026-12-04).
                iso_items = json.loads(isolated_board.with_name("mac-ops-owner.json").read_text())["items"]
                self.assertEqual([i["id"] for i in iso_items], ["partial-mac-ops-524-12"])

                clean_env = {
                    k: v
                    for k, v in os.environ.items()
                    if k != "COORDINATOR_DECISIONS"
                }
                clean_env["COORDINATOR_TEST_ISOLATION_DIR"] = str(iso_dir)
                clean_env["COORD_JOURNAL_DIR"] = str(journal_dir)
                with patch.dict(os.environ, clean_env, clear=True):
                    ticket.keep_open_partial(
                        "shyamsivakumar/mac-ops", 525, 13, "d" * 40, "e" * 40, "second leftover"
                    )

                self.assertEqual(json.loads(sentinel_board.read_text())["items"], [])
                iso_dir_items = json.loads((iso_dir / "mac-ops-owner.json").read_text())["items"]
                self.assertEqual([i["id"] for i in iso_dir_items], ["partial-mac-ops-525-13"])


if __name__ == "__main__":
    unittest.main()
