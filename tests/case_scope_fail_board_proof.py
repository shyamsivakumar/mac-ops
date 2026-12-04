"""Proof tests for gatekeep scope refusal -> scope-fail board state (Refs #1355)."""
import importlib.machinery
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "coordinator/overnight"))
import lane_driver as lane  # noqa: E402


def load_overnight():
    loader = importlib.machinery.SourceFileLoader("overnight_scope_fail", str(ROOT / "coordinator/overnight/overnight"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class ScopeFailBoardTests(unittest.TestCase):
    HEAD = "a" * 40
    REPO = "shyamsivakumar/mac-ops"

    def _ready_pr(self):
        return {
            "headRefOid": self.HEAD,
            "body": f"Refs #1294\nBuilder check: PASS {self.HEAD}\n",
            "statusCheckRollup": [],
            "isDraft": False,
            "mergeable": "MERGEABLE",
        }

    def test_pr_action_reports_scope_fail_instead_of_ready_for_gate(self):
        pr = self._ready_pr()
        self.assertEqual(lane.pr_action(pr, "b1", scope_failed=False), ("ready-for-gate", "gate"))
        self.assertEqual(lane.pr_action(pr, "b1", scope_failed=True), ("scope-fail", "fix"))
        self.assertEqual(lane.pr_action(pr, "b1", builder_live=True, scope_failed=True), ("scope-fail", "none"))
        self.assertEqual(lane.pr_action(pr, "", scope_failed=True), ("needs-you", "needs-you"))
        # Existing verdicts take precedence over scope_failed
        self.assertEqual(lane.pr_action(pr, "b1", verdict="PASS", scope_failed=True), ("gate-pass-unmerged", "merge"))
        self.assertEqual(lane.pr_action(pr, "b1", verdict="FAIL", scope_failed=True), ("gate-fail", "fix"))

    def test_scope_refused_reads_queue_and_handles_malformed_or_missing_state(self):
        key = f"gate:{self.REPO}#1299:{self.HEAD}"
        refused_q = {"scopeHeads": {key: {"refused": [{"item": "scope", "detail": "outside ticket"}]}}}
        cleared_q = {"scopeHeads": {key: {"refused": []}}}
        bad_shape_q = {"scopeHeads": {key: {"refused": "not-a-list"}}}
        self.assertTrue(lane.scope_refused(self.REPO, 1299, self.HEAD, refused_q))
        self.assertFalse(lane.scope_refused(self.REPO, 1299, self.HEAD, cleared_q))
        self.assertFalse(lane.scope_refused(self.REPO, 1299, self.HEAD, bad_shape_q))
        self.assertFalse(lane.scope_refused(self.REPO, 1299, "", refused_q))
        self.assertFalse(lane.scope_refused(self.REPO, 1299, self.HEAD, None if False else "bad"))

        with tempfile.TemporaryDirectory() as tmp:
            qpath = Path(tmp) / "queue.json"
            with patch.object(lane, "QUEUE", str(qpath)):
                self.assertFalse(lane.scope_refused(self.REPO, 1299, self.HEAD))
                qpath.write_text("{corrupt")
                self.assertFalse(lane.scope_refused(self.REPO, 1299, self.HEAD))
                qpath.write_text(json.dumps(refused_q))
                self.assertTrue(lane.scope_refused(self.REPO, 1299, self.HEAD))

    def test_overnight_read_queue_state_exposes_scope_heads(self):
        overnight = load_overnight()
        key = f"gate:{self.REPO}#1299:{self.HEAD}"
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "queue.json").write_text(json.dumps({
                "gatedHeads": {},
                "scopeHeads": {
                    key: {"refused": [{"item": "scope", "detail": "outside"}]},
                    "bad": "not-a-dict",
                },
            }))
            with patch.object(overnight, "COORDQ_DIR", tmp):
                qs = overnight.read_queue_state()
        self.assertTrue(lane.scope_refused(self.REPO, 1299, self.HEAD, qs))
        self.assertNotIn("bad", qs["scopeHeads"])


if __name__ == "__main__":
    unittest.main()
