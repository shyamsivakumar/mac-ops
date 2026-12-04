import argparse
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from tests.test_board_held_ticket_proof import load_overnight

REPO = "shyamsivakumar/mac-ops"
HEAD = "a" * 40


class BoardPRActionsTests(unittest.TestCase):
    def test_inventory_and_recovery_across_two_ticks(self):
        board = load_overnight()
        prs = [
            {"number": n, "isDraft": False, "mergeable": "MERGEABLE", "headRefOid": HEAD,
             "body": f"Refs #99\nBuilder check: PASS {HEAD}", "updatedAt": "2026-12-03T16:00:00Z"}
            for n in range(1, 11)
        ]
        for pr in prs[:2]:
            pr["mergeable"] = "CONFLICTING"
        prs[7]["mergeable"] = "UNKNOWN"
        prs[9]["body"] = "Refs #100"
        ticket = {"number": 100, "repo": REPO, "key": "MO-100", "stage": "hold"}
        keys = {n: f"gate:{REPO}#{n}:{HEAD}" for n in range(1, 11)}
        queue = {
            "scopeHeads": {keys[n]: {"refused": [{"item": "scope"}]} for n in (3, 4)},
            "proofHeads": {keys[5]: {"state": "unresolved"}, keys[6]: {
                "state": "unresolved", "tail": "All changed tests passed with the code reverted.",
            }, keys[7].replace(HEAD, "b" * 40): {"state": "unresolved"}},
        }
        checks = {(REPO, n): ([], "") for n in keys}
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", {"COORD_TICK_LOG": f"{tmp}/tick.log"}), patch.multiple(
            board,
            COORDQ_DIR=tmp,
            load_config=Mock(return_value={"repos": {REPO: {"key": "MO", "build": "here"}}}),
            policy_snapshot=Mock(return_value={}), read_board=Mock(return_value=([ticket], False)),
            read_bodies=Mock(return_value=({(REPO, 100): "Scope"}, [], {})),
            filter_issues=Mock(return_value=([], [(ticket, "on hold")])),
            read_decisions=Mock(return_value=(Path("fixture"), ["Decisions"])),
            read_pull_requests=Mock(return_value=(prs, False)),
            read_all_checks=Mock(return_value=checks), resolve_pr_builder=Mock(return_value=("", 0)),
            read_receipts=Mock(return_value=({keys[9]: "gate-9"}, "")),
            read_live_threads=Mock(return_value={"ids": {"gate-9"}, "keys": set(), "error": ""}),
            read_gate_report=Mock(return_value=("", "", "2026-12-03T16:30:00Z")),
            tick_alarm=Mock(return_value=""), emit=Mock(),
        ), patch.object(board.gh_gateway, "remaining_or_none", return_value=None):
            (Path(tmp) / "queue.json").write_text(json.dumps(queue))
            tick_log = Path(tmp) / "tick.log"
            tick_log.write_text("2026-12-03 19:30 +03 | tick | exit=0\n2026-12-03 19:45 +03 | tick | exit=1\n")
            self.assertEqual(board.cmd_board(argparse.Namespace(deadline=60, action=False)), 0)
            payload = json.loads(board.emit.call_args.args[0])
            before = {row["number"]: row["action"] for row in payload["items"]}
            self.assertEqual((before[7], before[8], before[9]), ("none", "read-again", "none"))
            self.assertEqual(next(row["state"] for row in payload["items"] if row["number"] == 9), "gate-running")
            self.assertNotIn(10, before)
            prs[7]["mergeable"] = "MERGEABLE"
            checks[REPO, 8] = ([], "checks timed out")
            with tick_log.open("a") as log:
                log.write("2026-13-03 20:00 TRT | tick | exit=0\n2026-12-03 20:00 +03 | tick | exit=0\n")
            self.assertEqual(board.cmd_board(argparse.Namespace(deadline=60, action=True)), 0)
            payload = json.loads(board.emit.call_args.args[0])
        self.assertEqual(payload["board"]["openPullRequests"], 10)
        rows = {row["number"]: row for row in payload["items"]}
        self.assertEqual({n: row["action"] for n, row in rows.items()}, {
            1: "rebase", 2: "rebase", 3: "rescope", 4: "rescope",
            5: "re-proof", 6: "re-proof", 7: "gate", 8: "read-again",
        })
        self.assertEqual(rows[7]["actionCommand"], f"coordq gatekeep --pr {REPO}#7")
        self.assertTrue(all(not row["actionCommand"] for n, row in rows.items() if n != 7))

def load_tests(loader, standard_tests, pattern):
    from tests import (
        case_board_held_ticket_proof,
        case_board_view_proof,
        case_board_write_threads_proof,
        case_card_stops_clear_on_close_proof,
        case_cards_move_proof,
        case_claims_board_proof,
        case_claims_per_function_proof,
        case_decision_queue_proof,
        case_decision_record_proof,
        case_overnight_board,
        case_owner_board_routes,
        case_scope_fail_board_proof,
    )
    from tests._support import domain_load_tests

    return domain_load_tests(
        __name__,
        "BoardDomainTests",
        [
            case_board_held_ticket_proof,
            case_board_view_proof,
            case_board_write_threads_proof,
            case_card_stops_clear_on_close_proof,
            case_cards_move_proof,
            case_claims_board_proof,
            case_claims_per_function_proof,
            case_decision_queue_proof,
            case_decision_record_proof,
            case_overnight_board,
            case_owner_board_routes,
            case_scope_fail_board_proof,
        ],
        groups=12,
    )(loader, standard_tests, pattern)
