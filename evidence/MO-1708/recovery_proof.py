import json
from subprocess import SubprocessError
import unittest
from unittest.mock import Mock, patch

from tests import test_wait_graph_deadlock


REPO = "shyamsivakumar/mac-ops"


class WaitGraphRecoveryProof(unittest.TestCase):
    def setUp(self):
        self.fixture = test_wait_graph_deadlock.WaitGraphProof()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()

    def test_wait_graph_error_preserves_recovery_and_background_actions(self):
        fixture = self.fixture
        fixture.cycle()
        head = "a" * 40
        fixture.qpath.write_text(json.dumps({"items": [], "gatedHeads": {f"gate:{REPO}#99:{head}": 7}}))
        fixture.journal.emit("gate_queued", "test", repo=REPO, pr=99, head=head)
        with patch.object(fixture.q, "merge_mode", side_effect=SubprocessError), \
             patch.object(fixture.sup, "_recover", return_value="regate") as recover, \
             patch.object(fixture.sup, "_background_pass", return_value=[]) as background:
            fixture.sup.dispatch(fixture.q)
        self.assertEqual(recover.call_args.args[2], "regate")
        background.assert_called_once()
        self.assertIn("supervisor skipped wait graph actions: SubprocessError", fixture.logs)
        self.assertEqual(fixture.held(), {1, 2, 4})

    def test_missing_journal_still_skips_recovery_when_wait_callback_raises(self):
        fixture = self.fixture
        recover, claims, background = Mock(), Mock(), Mock()
        waits = Mock(side_effect=AttributeError)
        actions = fixture.sup.pass_once(fixture.qpath, recover, log=fixture.logs.append, now=fixture.now,
                                        handle_claims=claims, handle_background=background, handle_waits=waits)
        waits.assert_called_once_with(None)
        self.assertEqual(actions, [])
        recover.assert_not_called()
        claims.assert_not_called()
        background.assert_not_called()
        self.assertIn("supervisor skipped wait graph actions: AttributeError", fixture.logs)
        self.assertIn("supervisor skipped: journal missing or unreadable", fixture.logs)

    def test_non_ticket_claim_is_compared_but_ineligible_for_release(self):
        fixture = self.fixture
        fixture.cycle()
        manual = fixture.board.claim(f"{REPO}#3", ["src/manual.py"], "manual", 120, None)
        fixture.tick()
        fixture.tick()
        self.assertEqual(fixture.held(), {2, 3, 4})
        broken, = fixture.events("wait_cycle_broken")
        self.assertEqual(broken["ticket"], 1)
        self.assertIn(manual, fixture.board.live())

    def test_non_ticket_claim_change_during_release_keeps_cycle_claim(self):
        fixture = self.fixture
        fixture.cycle()
        manual = fixture.board.claim(f"{REPO}#3", ["src/manual.py"], "manual", 120, None)
        release = fixture.board.release

        def handover_then_release(claim_id, **kwargs):
            fixture.board.handover(manual["data"]["claim_id"], "manual-review")
            return release(claim_id, **kwargs)

        with patch.object(fixture.board, "release", side_effect=handover_then_release):
            fixture.tick()
        self.assertEqual(fixture.held(), {1, 2, 3, 4})
        self.assertEqual(fixture.events("wait_cycle_broken"), [])
        failure, = fixture.events("wait_source_unreadable")
        self.assertEqual(failure["data"]["source"], "release")


if __name__ == "__main__":
    unittest.main(verbosity=2)
