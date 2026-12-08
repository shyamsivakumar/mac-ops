"""Regression for review-over-3:shyamsivakumar/mac-ops#50 (MO-2122 / #2183).

Daily learner lesson: mac-ops#50 hit 5 gate rounds. The gate_rule check is:
stop at GATE_ROUND_CAP without escalation, and hard-stop at
GATE_ROUND_CAP + MAX_ESCALATION_GRANTS even with extra escalation comments.
"""
from __future__ import annotations

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "coordinator" / "bin"))

import core_policy
import learner

LESSON_ID = "review-over-3:shyamsivakumar/mac-ops#50"
REPO = "shyamsivakumar/mac-ops"
PR = 50
DAY = "2026-12-05"
HEAD_C = "c" * 40
HEAD_D = "d" * 40


def load_coordq():
    loader = importlib.machinery.SourceFileLoader(
        "coordq_enforce_mac_ops_50", str(ROOT / "coordinator" / "bin" / "coordq")
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _row(event, *, ts, head, reviews=None, rid, verdict=None):
    data = {}
    if reviews is not None:
        data["reviews"] = reviews
    if verdict is not None:
        data["verdict"] = verdict
    return {
        "v": 1,
        "ts": ts,
        "event": event,
        "actor": "lane",
        "repo": REPO,
        "pr": PR,
        "head": head,
        "thread": "gate" if event == "gate_verdict" else None,
        "row_id": rid,
        "data": data,
    }


# Replay of events-2026-12.jsonl:33545-33551 (selftest fixture heads).
MAC_OPS_50_ROWS = [
    _row("gate_verdict", ts=1796447936.657439, head=HEAD_C, verdict="FAIL", rid="events-2026-12.jsonl:33545"),
    _row("round_cap", ts=1796447936.657834, head=HEAD_C, reviews=3, rid="events-2026-12.jsonl:33546"),
    _row("gate_verdict", ts=1796447936.9375842, head=HEAD_D, verdict="FAIL", rid="events-2026-12.jsonl:33549"),
    _row("round_cap", ts=1796447936.937919, head=HEAD_D, reviews=4, rid="events-2026-12.jsonl:33551"),
    _row("gate_cap_waived", ts=1796447936.938213, head=HEAD_D, rid="events-2026-12.jsonl:33550"),
    _row("round_cap", ts=1796447936.958962, head=HEAD_C, reviews=5, rid="events-2026-12.jsonl:33551b"),
]


class _Run:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


class EnforceReviewOver3MacOps50Tests(unittest.TestCase):
    def test_learner_catches_review_over_3_mac_ops_50(self):
        lessons = learner.daily_lessons(MAC_OPS_50_ROWS, DAY)
        by_id = {x["id"]: x for x in lessons}
        self.assertIn(LESSON_ID, by_id)
        item = by_id[LESSON_ID]
        self.assertEqual(item["enforcement"], "gate_rule")
        self.assertEqual(item["category"], "review_over_3_rounds")
        self.assertGreaterEqual(item["rounds"], 5)
        self.assertEqual(item["repo"], REPO)

    def test_gate_rule_stops_at_three_without_escalation_for_mac_ops_50(self):
        ledger = {f"rounds:{REPO}#{PR}": {"count": core_policy.GATE_ROUND_CAP, "head": HEAD_C}}
        self.assertTrue(core_policy.used(REPO, PR, ledger))
        self.assertFalse(
            core_policy.used(REPO, PR, {f"rounds:{REPO}#{PR}": {"count": core_policy.GATE_ROUND_CAP - 1, "head": HEAD_C}})
        )

        coordq = load_coordq()
        head = "e" * 40
        pr = {
            "draft": False,
            "state": "open",
            "number": PR,
            "head": {"sha": head},
            "base": {"ref": "main"},
            "title": "fixture",
            "body": f"Builder check: PASS {head}\n",
            "labels": [],
        }
        config = {"repos": {REPO: {"key": "MO", "projectId": "fixture"}}}

        def run_stub(argv, **kwargs):
            if argv[:3] == ["gh", "api", "user"]:
                return _Run("shyamsivakumar\n")
            ep = argv[-1]
            if ep == f"repos/{REPO}/pulls/{PR}":
                return _Run(json.dumps(pr))
            if ep == f"repos/{REPO}/issues/{PR}/comments?per_page=100":
                return _Run(json.dumps([[]]))
            if ep.endswith("/files?per_page=100") or ep.endswith("/statuses?per_page=100"):
                return _Run("[[]]")
            raise AssertionError(f"unexpected endpoint: {ep}")

        with tempfile.TemporaryDirectory() as scratch, \
             patch.object(coordq, "DIR", scratch), \
             patch.object(coordq.gh_gateway, "run", run_stub), \
             patch.object(coordq, "gate_proof", return_value=("none", "", "path")), \
             patch.object(coordq, "gate_prompt_state", return_value=coordq.prompt_paths.CLEAR), \
             patch.object(coordq, "backstop_model", return_value={"instanceId": "fixture", "model": "m"}), \
             patch.object(coordq, "gate_args", return_value={}), \
             contextlib.redirect_stderr(io.StringIO()):
            pathlib.Path(scratch, "gh-login").write_text("shyamsivakumar\n", encoding="utf-8")
            found = list(coordq.gate_candidates({**config, "only": (REPO, PR)}, ledger))
        self.assertEqual([e["kind"] for e in found], ["skip"])
        self.assertEqual(found[0]["reason"], "at the gate round cap")

    def test_escalation_hard_cap_blocks_sixth_round_for_mac_ops_50(self):
        coordq = load_coordq()
        hard = core_policy.GATE_ROUND_CAP + coordq.MAX_ESCALATION_GRANTS
        self.assertEqual(hard, 5)
        head = "f" * 40
        pr = {
            "draft": False,
            "state": "open",
            "number": PR,
            "head": {"sha": head},
            "base": {"ref": "main"},
            "title": "fixture",
            "body": f"Builder check: PASS {head}\n",
            "labels": [],
        }
        many = [
            {
                "id": 300 + i,
                "user": {"login": "shyamsivakumar"},
                "body": "Coordinator escalation decision: one more gate.",
            }
            for i in range(6)
        ]
        config = {"repos": {REPO: {"key": "MO", "projectId": "fixture"}}}
        ledger = {f"rounds:{REPO}#{PR}": {"count": hard, "head": "d" * 40}}

        def run_stub(argv, **kwargs):
            if argv[:3] == ["gh", "api", "user"]:
                return _Run("shyamsivakumar\n")
            ep = argv[-1]
            if ep == f"repos/{REPO}/pulls/{PR}":
                return _Run(json.dumps(pr))
            if ep == f"repos/{REPO}/issues/{PR}/comments?per_page=100":
                return _Run(json.dumps([many]))
            if ep.endswith("/files?per_page=100") or ep.endswith("/statuses?per_page=100"):
                return _Run("[[]]")
            raise AssertionError(f"unexpected endpoint: {ep}")

        with tempfile.TemporaryDirectory() as scratch, \
             patch.object(coordq, "DIR", scratch), \
             patch.object(coordq.gh_gateway, "run", run_stub), \
             patch.object(coordq, "gate_proof", return_value=("none", "", "path")), \
             patch.object(coordq, "gate_prompt_state", return_value=coordq.prompt_paths.CLEAR), \
             patch.object(coordq, "backstop_model", return_value={"instanceId": "fixture", "model": "m"}), \
             patch.object(coordq, "gate_args", return_value={}), \
             contextlib.redirect_stderr(io.StringIO()):
            pathlib.Path(scratch, "gh-login").write_text("shyamsivakumar\n", encoding="utf-8")
            found = list(coordq.gate_candidates({**config, "only": (REPO, PR)}, ledger))
        self.assertEqual([e["kind"] for e in found], ["skip"])
        self.assertEqual(found[0]["reason"], "at the gate round cap")

        # Explicit gate launch also refuses past the hard cap.
        refusal = coordq._explicit_round_cap_refusal(REPO, PR, head, pr=pr, rounds=ledger)
        self.assertIsNotNone(refusal)
        self.assertIn(f"{REPO}#{PR}", refusal)
        self.assertIn("3-round gate cap", refusal)


if __name__ == "__main__":
    unittest.main()
