from contextlib import redirect_stderr
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from io import StringIO
from pathlib import Path
import sys
import unittest
from unittest.mock import DEFAULT, patch

ROOT = Path(__file__).resolve().parents[1]
OVERNIGHT = str(ROOT / "coordinator" / "overnight")
if OVERNIGHT not in sys.path:
    sys.path.insert(0, OVERNIGHT)
import lane_driver as lane  # noqa: E402

REPO = "shyamsivakumar/catalouge"
NUMBER = 7
HEAD = "a" * 40
NEXT_HEAD = "b" * 40
ROUND_KEY = "rounds:" + f"{REPO}#{NUMBER}"


class GateStateProof(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        loader = SourceFileLoader("coordq_gate_state_proof", str(ROOT / "coordinator" / "bin" / "coordq"))
        spec = spec_from_loader(loader.name, loader)
        cls.coordq = module_from_spec(spec)
        with patch.object(lane.gh_gateway, "set_runner"), patch.object(lane.gh_gateway, "set_etag_dir"):
            loader.exec_module(cls.coordq)

    def test_seven_bad_rows_hold_on_both_paths(self):
        cases = {
            "string row": "damaged",
            "null count": {"count": None},
            "string count": {"count": "2"},
            "negative count": {"count": -1},
            "boolean count": {"count": True},
            "missing count": {},
            "float count": {"count": 3.0},
        }
        for name, row in cases.items():
            with self.subTest(name=name), patch.object(lane, "journal_event") as emit:
                ledger = {ROUND_KEY: row}
                self.assertTrue(self.coordq.gate_rounds_used(REPO, NUMBER, ledger, extra=1))
                self.assertTrue(lane.gate_rounds_used(REPO, NUMBER, ledger))
                self.assertIsNone(lane.record_failed_review(REPO, NUMBER, HEAD, ledger))
                self.assertEqual(ledger, {ROUND_KEY: row})
                emit.assert_not_called()

    def test_normal_counts_and_validated_extra_round(self):
        for ledger, count in (
            ({}, 0),
            ({ROUND_KEY: {"count": 2}, f"fix:{REPO}#{NUMBER}0:{HEAD}": "other PR"}, 2),
            ({ROUND_KEY: {"count": 3, "head": HEAD}}, 3),
        ):
            with self.subTest(count=count):
                self.assertEqual(lane.failed_reviews(REPO, NUMBER, ledger)[0], count)
                self.assertEqual(lane.gate_rounds_used(REPO, NUMBER, ledger), count == 3)
                self.assertEqual(self.coordq.gate_rounds_used(REPO, NUMBER, ledger), count == 3)
        for extra in (True, "1", -1, 1.0):
            self.assertTrue(self.coordq.gate_rounds_used(REPO, NUMBER, ledger, extra=extra))
        self.assertFalse(self.coordq.gate_rounds_used(REPO, NUMBER, ledger, extra=1))

    def test_legacy_receipts_and_repeated_head_are_counted_once(self):
        ledger = {
            ROUND_KEY: {"count": 1, "head": HEAD},
            f"fix:{REPO}#{NUMBER}:{HEAD}": "sent",
            f"fix:{REPO}#{NUMBER}:{'c' * 40}": "sent",
        }
        with patch.object(lane, "journal_event") as emit:
            self.assertEqual(lane.record_failed_review(REPO, NUMBER, "c" * 40, ledger), 2)
            self.assertEqual(ledger[ROUND_KEY], {"count": 1, "head": HEAD})
            self.assertEqual(lane.record_failed_review(REPO, NUMBER, NEXT_HEAD, ledger), 3)
            self.assertEqual(lane.record_failed_review(REPO, NUMBER, NEXT_HEAD, ledger), 3)
            emit.assert_called_once_with("round_cap", REPO, NUMBER, NEXT_HEAD, reviews=3)
        self.assertEqual(ledger[ROUND_KEY], {"count": 3, "head": NEXT_HEAD})

    def test_gatekeep_skips_bad_pr_and_still_selects_healthy_pr(self):
        broken = {"draft": False, "number": NUMBER, "head": {"sha": HEAD}}
        healthy = {"draft": False, "number": NUMBER + 1, "head": {"sha": NEXT_HEAD}}
        key = f"gate:{REPO}#{NUMBER + 1}:{NEXT_HEAD}"
        with patch.multiple(
            self.coordq, load_receipts=lambda: {}, load=lambda: {},
            gh_json=lambda *args, **kwargs: [broken, healthy],
            pr_size=lambda *args: {}, gate_request=DEFAULT, prefetch_gate_reads=DEFAULT,
        ) as fake, patch.object(self.coordq.gh_gateway, "cached_login", return_value="fixture"):
            fake["gate_request"].return_value = (key, {}, [])
            fake["prefetch_gate_reads"].return_value = {}
            with redirect_stderr(StringIO()):
                result = list(self.coordq.gate_candidates({"repos": {REPO: {}}}, {ROUND_KEY: "bad"}))
        self.assertEqual([(row["kind"], row["pr"]) for row in result],
                         [("skip", f"{REPO}#{NUMBER}"), ("candidate", f"{REPO}#{NUMBER + 1}")])
        self.assertEqual(result[0]["reason"], "at the gate round cap (round count unreadable)")
        fake["prefetch_gate_reads"].assert_called_once_with([(REPO, healthy)])
        self.assertIs(fake["gate_request"].call_args.args[1], healthy)

    def test_lane_holds_when_ledger_changes_during_gate_wait(self):
        pr = {"number": NUMBER, "state": "OPEN", "headRefOid": HEAD,
              "body": f"Builder check: PASS {HEAD}", "mergeable": "MERGEABLE"}
        ledger = {ROUND_KEY: {"count": 2}}
        with patch.multiple(
            lane, CFG={REPO: {"key": "fixture"}}, SNAPSHOT={"repos": {REPO: {"prs": [pr]}}},
            pr_action_skip=lambda *args, **kwargs: (pr, ""),
            builder_thread=lambda *args: ("", ""), publisher_status=lambda *args: None,
            prereview_findings=lambda *args: None, fail_size=lambda *args: "ok",
            gate_verdict=DEFAULT, gatekeep_gave_up=DEFAULT, send=DEFAULT,
        ) as fake:
            fake["gate_verdict"].side_effect = [(verdict, None, "") for verdict in ("running", "none", "FAIL")]
            self.assertEqual(lane.act_on_pr(REPO, NUMBER, ledger), f"#{NUMBER}: gate running")
            ledger[ROUND_KEY] = {"count": None}
            for _ in range(2):
                self.assertEqual(lane.act_on_pr(REPO, NUMBER, ledger),
                                 f"#{NUMBER}: at the gate round cap (round count unreadable)")
        self.assertEqual(ledger, {ROUND_KEY: {"count": None}})
        fake["gatekeep_gave_up"].assert_not_called()
        fake["send"].assert_not_called()

    def test_merge_pass_failures_count_once_toward_round_cap(self):
        h1, h2, h3 = "1" * 40, "2" * 40, "3" * 40
        ledger = {f"merge-pass:{REPO}#{NUMBER}:{h1}:runner:job-1": "FAIL",
                  f"merge-pass:{REPO}#{NUMBER}:{h1}:runner:job-2": "FAIL",
                  f"merge-pass:{REPO}#{NUMBER}:{'9' * 40}:runner:job-pass": "PASS"}
        self.assertEqual(lane.failed_reviews(REPO, NUMBER, ledger), (1, None))
        with patch.object(lane, "journal_event") as emit:
            # Recording h1 does not double-count the already-counted merge-pass failure.
            self.assertEqual(lane.record_failed_review(REPO, NUMBER, h1, ledger), 1)
            self.assertEqual(lane.record_failed_review(REPO, NUMBER, h2, ledger), 2)
            # Replaying an earlier manually failed head after a newer failure must not double-count it.
            self.assertEqual(lane.record_failed_review(REPO, NUMBER, h1, ledger), 2)
            # Round 3 hits GATE_ROUND_CAP = 3 even when round 1 only had merge-pass FAIL.
            self.assertEqual(lane.record_failed_review(REPO, NUMBER, h3, ledger), 3)
            emit.assert_called_once_with("round_cap", REPO, NUMBER, h3, reviews=3)
        self.assertTrue(lane.gate_rounds_used(REPO, NUMBER, ledger))
        self.assertTrue(self.coordq.gate_rounds_used(REPO, NUMBER, ledger))
        # Seeded rounds counter without fix: keys still increments on a new merge-pass FAIL head.
        seeded = {ROUND_KEY: {"count": 2, "head": h2}, f"merge-pass:{REPO}#{NUMBER}:{h3}:runner:job-3": "FAIL"}
        with patch.object(lane, "journal_event") as emit:
            self.assertEqual(lane.record_failed_review(REPO, NUMBER, h3, seeded), 3)
            emit.assert_called_once_with("round_cap", REPO, NUMBER, h3, reviews=3)
        # Two pre-existing distinct merge-pass failed heads stay at count 2 after both are recorded.
        accum = {f"merge-pass:{REPO}#{NUMBER}:{h}:runner:job": "FAIL" for h in (h1, h2)}
        with patch.object(lane, "journal_event") as emit:
            self.assertEqual(lane.record_failed_review(REPO, NUMBER, h1, accum), 2)
            self.assertEqual(lane.record_failed_review(REPO, NUMBER, h2, accum), 2)
            self.assertEqual(lane.record_failed_review(REPO, NUMBER, h1, accum), 2)
            emit.assert_not_called()
        self.assertEqual(lane.failed_reviews(REPO, NUMBER, accum)[0], 2)
        self.assertFalse(lane.gate_rounds_used(REPO, NUMBER, accum))
        # Recording a 3rd new head emits round_cap once; re-recording an earlier merge-pass head must not re-emit.
        accum2 = {f"merge-pass:{REPO}#{NUMBER}:{h}:runner:job": "FAIL" for h in (h1, h2)}
        with patch.object(lane, "journal_event") as emit:
            self.assertEqual(lane.record_failed_review(REPO, NUMBER, h3, accum2), 3)
            self.assertEqual(lane.record_failed_review(REPO, NUMBER, h1, accum2), 3)
            emit.assert_called_once_with("round_cap", REPO, NUMBER, h3, reviews=3)
