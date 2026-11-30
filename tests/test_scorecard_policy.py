"""Scorecard passes review_policy into shadow replay."""

from __future__ import annotations

import argparse
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reviewer_audit import __main__ as cli
from reviewer_audit import board_io
from reviewer_audit.metrics import ShadowVerdict


class TestScorecardReviewPolicy(unittest.TestCase):
    def test_legacy_policy_reaches_replay(self):
        manifest = Path(__file__).resolve().parents[1] / "reviewer_audit/manifest.json"
        captured: list[str] = []

        def fake_replay(bundle, **kwargs):
            captured.append(kwargs.get("review_policy", ""))
            return [ShadowVerdict(True, [], [], "saved", 1, error=False)]

        with (
            tempfile.TemporaryDirectory() as tmpdir,
            patch.object(board_io, "DEFAULT_BOARD_TASKS", Path(tmpdir)),
            patch.object(cli, "compute_loop_stats") as loops,
            patch.object(cli, "write_scorecard"),
            patch.object(cli, "summarize_retrospective_flips", return_value={}),
            patch("reviewer_audit.shadow.replay_bundle", side_effect=fake_replay),
        ):
            task_path = Path(tmpdir) / "llmwiki" / "10" / "task.json"
            task_path.parent.mkdir(parents=True)
            task_path.write_text(json.dumps({"reviews": []}))
            loops.return_value.median_rounds = 1.0
            loops.return_value.p90_rounds = 2.0
            args = argparse.Namespace(
                manifest=str(manifest),
                out="/tmp/mo18-policy-test",
                limit=1,
                repeats=1,
                deterministic=True,
                heavy=False,
                judge_samples=False,
                review_policy="legacy",
                baseline_scorecard="",
            )
            self.assertEqual(cli.cmd_scorecard(args), 0)
        self.assertEqual(captured, ["legacy"])


class TestScorecardQuota(unittest.TestCase):
    def _run(self, cfg, runs, extra=(), out=None, dup=False):
        import subprocess
        import sys
        sc = Path(__file__).resolve().parents[1] / "coordinator" / "bin" / "scorecard"
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            mp = d / "models.json"
            mp.write_text(json.dumps(cfg))
            args_r = [str((d / f"r{i}.json")) for i, r in enumerate(runs) if not (d / f"r{i}.json").write_text(json.dumps(r)) or True]
            if dup:
                (d / "cp.json").write_text(json.dumps({**runs[0], "results": list(reversed(runs[0]["results"]))}))
                args_r += [args_r[0], str(d / "cp.json")]
            op = Path(out) if out else (d / "prop.json")
            res = subprocess.run([sys.executable, str(sc), "quota", "--models", str(mp), "--propose-out", str(op), "--runs", *args_r, *extra], capture_output=True, text=True)
            return res, (json.loads(op.read_text()) if not out and op.exists() else None), mp.read_text()

    def test_one_win_holds_two_wins_proposes_reorder(self):
        cfg = {"build": [{"id": "router", "vendor": "m", "leads": ["standard"]}, {"id": "cursor", "vendor": "c"}, {"id": "terra", "vendor": "o", "only": ["quick"]}]}
        r1 = {"results": [{"card_type": "standard", "model": "router", "pass_rate": 0.60, "cost_per_correct": 0.40, "quota_used": 2.0}, {"card_type": "standard", "model": "cursor", "pass_rate": 0.70, "cost_per_correct": 0.25, "quota_used": 1.0}]}
        r2 = {"results": [{"card_type": "standard", "model": "router", "pass_rate": 0.62, "cost_per_correct": 0.38, "quota_used": 2.0}, {"card_type": "standard", "model": "cursor", "pass_rate": 0.72, "cost_per_correct": 0.24, "quota_used": 1.0}]}
        res1, p1, _ = self._run(cfg, [r1])
        self.assertEqual((res1.returncode, p1, "HOLD_ORDER" in res1.stdout and "1_WIN_HOLD" in res1.stdout), (0, None, True))
        res2, p2, live = self._run(cfg, [r1, r2])
        self.assertEqual(res2.returncode, 0, res2.stderr)
        self.assertTrue(p2["_proposed_for_shyam_review"] and "PROPOSE_REORDER standard: router -> cursor (2/2 clear wins)" in res2.stdout)
        by_id = {e["id"]: e for e in p2["build"]}
        self.assertEqual((by_id["cursor"].get("leads"), "leads" in by_id["router"], "_proposed_for_shyam_review" in live), (["standard"], False, False))

    def test_unmeasured_fields_marked_unverified(self):
        cfg = {"build": [{"id": "router", "vendor": "m"}, {"id": "cursor", "vendor": "c"}]}
        r1 = {"results": [{"card_type": "rca", "model": "router", "pass_rate": 0.50, "cost_per_correct": None, "quota_used": None}, {"card_type": "rca", "model": "cursor", "pass_rate": 0.65, "quota_used": 1.0}]}
        res, prop, _ = self._run(cfg, [r1])
        self.assertEqual((res.returncode, prop, "UNVERIFIED" in res.stdout and "HOLD_ORDER" in res.stdout), (0, None, True))

    def test_absent_leader_duplicate_runs_min_wins_and_canonical_guard(self):
        cfg = {"build": [{"id": "A", "vendor": "v1"}, {"id": "B", "vendor": "v2"}, {"id": "C", "vendor": "v3"}]}
        mk = lambda m1, p1, m2, p2: {"results": [{"card_type": "standard", "model": m1, "pass_rate": p1, "quota_used": 2.0}, {"card_type": "standard", "model": m2, "pass_rate": p2, "quota_used": 1.0}]}  # noqa: E731
        r_no_a, p_no_a, _ = self._run(cfg, [mk("B", 0.60, "C", 0.80), mk("B", 0.62, "C", 0.82)])
        self.assertEqual((r_no_a.returncode, p_no_a, "HOLD_ORDER" in r_no_a.stdout), (0, None, True))
        w1, w2 = mk("A", 0.60, "B", 0.80), mk("A", 0.61, "B", 0.81)
        r_dup, p_dup, _ = self._run(cfg, [w1], dup=True)
        self.assertEqual((r_dup.returncode, p_dup, "HOLD_ORDER" in r_dup.stdout), (0, None, True))
        self.assertNotEqual(self._run(cfg, [w1], extra=("--min-wins", "1"))[0].returncode, 0)
        canon = Path(__file__).resolve().parents[1] / "coordinator" / "models.json"
        before = canon.read_text()
        self.assertNotEqual(self._run(cfg, [w1, w2], out=canon)[0].returncode, 0)
        self.assertEqual(canon.read_text(), before)
        with tempfile.TemporaryDirectory() as td:
            stale = Path(td) / "existing-prop.json"
            stale.write_text('{"stale": true}')
            self.assertNotEqual(self._run(cfg, [w1], out=stale)[0].returncode, 0)
            self.assertEqual(stale.read_text(), '{"stale": true}')


if __name__ == "__main__":
    unittest.main()
