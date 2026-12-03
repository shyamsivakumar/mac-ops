import unittest
from unittest.mock import Mock, patch

from tests.test_lane_snapshot_tolerance import load_lane

REPO = "shyamsivakumar/mac-ops"
JOURNAL_CASES = (
    (1299, "8be40edb13a0bb9790c8a9238e245d5369649a90", 4),
    (1374, "239ead8bd97d8e7965bcafb9d2d18a1c34398682", 4),
    (1389, "95f452fb4c9799eebd01870d50e498144c1cd026", 3),
    (1394, "3ed831ec7f50e37713747e63397950586ee471fc", 3),
    (1426, "4e6a4f62058f803ea5e6d0e22508e6bde0d22eb4", 5),
    (1427, "d9a49e7b8862704c3e46f22d9076b6a3217646a8", 3),
    (1432, "22b2a44767341cfc6eaf67e74d8065207a23520a", 3),
    (1430, "60dcae9c707e25908bc9643b04bea91e8bd60b1b", 3),
    (1455, "760d560b82e17dfcfbc7f14cc294dbd5568624c6", 5),
    (1454, "7373f3684b1657c5afdc8f554a8795af3dbfbbb2", 3),
    (1490, "9cdef2327a803a07b10b07c15163a3aafc0e22eb", 7),
    (1505, "3fb76bb8b857c158bc5965a152ba01e3d59fd16f", 4),
    (1682, "c248300cb5f7f956bf2c8ec7c4aa117a0a4bcc11", 0),
    (1683, "c3415bdd6cda370f2ceeee3852bf58571ab94769", 0),
    (1684, "2400a43b0993231b309f91a37c827c586aaa2016", 0),
    (1681, "e72ed867e1962ed6ff6ded08f77c3d125b39ad9b", 0),
    (1688, "5b7930cda971baec427021c8d729456137e359d7", 0),
    (1692, "0199b25086f26481b7d3eb2bc33c2db346019482", 0),
    (1694, "5ea18c71caa37ada63567be16f6d367c9eed1099", 0),
    (1695, "7b78e0eef1eabc1cdff3dda454af09b06f615915", 0),
)


class PrActionReplayTests(unittest.TestCase):
    def test_recorded_pr_actions(self):
        lane = load_lane()
        for number, head, count in JOURNAL_CASES:
            with self.subTest(pr=number, head=head[:8]):
                verdict = "FAIL" if count else "PASS"
                pr = dict(number=number, state="OPEN", headRefOid=head, baseRefName="main",
                          body=f"Builder check: PASS {head}", mergeable="MERGEABLE")
                rounds_key = f"rounds:{REPO}#{number}"
                ledger = {rounds_key: {"count": count - 1}} if count else {}
                trace = Mock()
                with patch.multiple(
                    lane, LANE_REPOS=[REPO], CFG={REPO: {"key": "MO", "builtBy": "harness"}},
                    SNAPSHOT={"repos": {REPO: {"prs": [pr]}}},
                    pr_action_skip=Mock(return_value=(pr, None)), builder_thread=Mock(return_value=("", None)),
                    prereview_findings=Mock(return_value=None), fail_size=Mock(return_value="ok"),
                    journal_verdict=trace.journal_verdict, journal_event=trace.journal_event,
                    gate_verdict=Mock(return_value=(verdict, {"threadId": "fixture"}, f"VERDICT: {verdict}")),
                    gate_round_decision=trace.hold_cap, clear_gate_round_decision=trace.clear_card,
                    merge_passed_pr=trace.merge,
                    read_json=Mock(side_effect=AssertionError("unexpected GitHub read")),
                    t3=Mock(side_effect=AssertionError("unexpected runner call")),
                ):
                    lane.act_on_pr(REPO, number, ledger)
                after_verdict = ["journal_event", "hold_cap"] if count else ["clear_card", "merge"]
                self.assertEqual([call[0] for call in trace.mock_calls], ["journal_verdict", *after_verdict])

    def test_unreadable_paths_request_retry_at_round_cap(self):
        lane = load_lane()
        number, head, count = JOURNAL_CASES[0]
        pr = lane.PrActionState(REPO, head, "main", False, False, {}, f"round-cap-extension:{REPO}#{number}")
        gate = lane.GateActionState("FAIL", "", count, False, lane.prompt_paths.UNKNOWN)
        self.assertEqual(lane.decide_pr_action(pr, gate, {}), "retry_prompt")
