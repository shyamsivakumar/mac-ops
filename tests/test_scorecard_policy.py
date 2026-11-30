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
    def _run_quota(self, runs_data, extra_args=()):
        import subprocess
        import sys

        root = Path(__file__).resolve().parents[1]
        scorecard_bin = root / "coordinator" / "bin" / "scorecard"
        models_cfg = {
            "build": [
                {"id": "router", "selection": {"instanceId": "router", "model": "task/standard"}, "vendor": "morph"},
                {"id": "cursor", "selection": {"instanceId": "cursor", "model": "default"}, "vendor": "cursor"},
                {"id": "terra", "selection": {"instanceId": "codex", "model": "gpt-6.1-terra"}, "vendor": "openai", "only": ["quick"]},
            ]
        }
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            models_path = td_path / "models.json"
            models_path.write_text(json.dumps(models_cfg))
            run_paths = []
            for idx, data in enumerate(runs_data):
                p = td_path / f"run{idx + 1}.json"
                p.write_text(json.dumps(data))
                run_paths.append(str(p))
            out_path = td_path / "models.proposed.json"
            cmd = [sys.executable, str(scorecard_bin), "quota", "--models", str(models_path),
                   "--propose-out", str(out_path), "--runs", *run_paths, *extra_args]
            res = subprocess.run(cmd, capture_output=True, text=True)
            proposed = json.loads(out_path.read_text()) if out_path.exists() else None
            return res, proposed, models_path.read_text()

    def test_one_win_holds_two_wins_proposes_reorder(self):
        run1 = {"results": [
            {"card_type": "standard", "model": "router", "pass_rate": 0.60, "cost_per_correct": 0.40, "quota_used": 2.0},
            {"card_type": "standard", "model": "cursor", "pass_rate": 0.70, "cost_per_correct": 0.25, "quota_used": 1.0},
        ]}
        run2 = {"results": [
            {"card_type": "standard", "model": "router", "pass_rate": 0.62, "cost_per_correct": 0.38, "quota_used": 2.0},
            {"card_type": "standard", "model": "cursor", "pass_rate": 0.72, "cost_per_correct": 0.24, "quota_used": 1.0},
        ]}
        r1, prop1, _ = self._run_quota([run1])
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertIsNone(prop1)
        self.assertIn("HOLD_ORDER", r1.stdout)
        self.assertIn("1_WIN_HOLD", r1.stdout)

        r2, prop2, live_raw = self._run_quota([run1, run2])
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIsNotNone(prop2)
        self.assertTrue(prop2["_proposed_for_shyam_review"])
        self.assertIn("PROPOSE_REORDER standard: router -> cursor (2/2 clear wins)", r2.stdout)
        cursor_entry = next(e for e in prop2["build"] if e["id"] == "cursor")
        self.assertIn("standard", cursor_entry.get("leads", []))
        self.assertNotIn("_proposed_for_shyam_review", live_raw)

    def test_unmeasured_fields_marked_unverified(self):
        run1 = {"results": [
            {"card_type": "rca", "model": "router", "pass_rate": 0.50, "cost_per_correct": None, "quota_used": None},
            {"card_type": "rca", "model": "cursor", "pass_rate": 0.65, "quota_used": 1.0},
        ]}
        res, prop, _ = self._run_quota([run1])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIsNone(prop)
        self.assertIn("UNVERIFIED", res.stdout)
        self.assertIn("HOLD_ORDER", res.stdout)

    def test_absent_leader_duplicate_runs_min_wins_and_canonical_guard(self):
        import subprocess
        import sys

        root = Path(__file__).resolve().parents[1]
        scorecard_bin = root / "coordinator" / "bin" / "scorecard"
        canonical_models = root / "coordinator" / "models.json"
        models_cfg = {
            "build": [
                {"id": "A", "selection": {"instanceId": "a", "model": "a"}, "vendor": "v1"},
                {"id": "B", "selection": {"instanceId": "b", "model": "b"}, "vendor": "v2"},
                {"id": "C", "selection": {"instanceId": "c", "model": "c"}, "vendor": "v3"},
            ]
        }
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            mpath = td_path / "models.json"
            mpath.write_text(json.dumps(models_cfg))
            # 1. Absent configured leader A: C beating B on 2 runs must NOT propose replacing A
            r_no_a1 = td_path / "no_a1.json"
            r_no_a2 = td_path / "no_a2.json"
            r_no_a1.write_text(json.dumps({"results": [
                {"card_type": "standard", "model": "B", "pass_rate": 0.60, "cost_per_correct": 0.4, "quota_used": 2.0},
                {"card_type": "standard", "model": "C", "pass_rate": 0.80, "cost_per_correct": 0.2, "quota_used": 1.0},
            ]}))
            r_no_a2.write_text(json.dumps({"results": [
                {"card_type": "standard", "model": "B", "pass_rate": 0.62, "cost_per_correct": 0.4, "quota_used": 2.0},
                {"card_type": "standard", "model": "C", "pass_rate": 0.82, "cost_per_correct": 0.2, "quota_used": 1.0},
            ]}))
            out_path = td_path / "out.json"
            r = subprocess.run([sys.executable, str(scorecard_bin), "quota", "--models", str(mpath),
                                "--propose-out", str(out_path), "--runs", str(r_no_a1), str(r_no_a2)],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse(out_path.exists())
            self.assertIn("HOLD_ORDER", r.stdout)

            # 2. Same fixture passed twice (and copied) must count as 1 run -> HOLD_ORDER; --min-wins 1 refused
            win1 = td_path / "win1.json"
            win1_copy = td_path / "win1_copy.json"
            payload = {"results": [
                {"card_type": "standard", "model": "A", "pass_rate": 0.60, "cost_per_correct": 0.4, "quota_used": 2.0},
                {"card_type": "standard", "model": "B", "pass_rate": 0.80, "cost_per_correct": 0.2, "quota_used": 1.0},
            ]}
            win1.write_text(json.dumps(payload))
            win1_copy.write_text(json.dumps(payload))
            r_dup = subprocess.run([sys.executable, str(scorecard_bin), "quota", "--models", str(mpath),
                                    "--propose-out", str(out_path), "--runs", str(win1), str(win1), str(win1_copy)],
                                   capture_output=True, text=True)
            self.assertEqual(r_dup.returncode, 0, r_dup.stderr)
            self.assertFalse(out_path.exists())
            self.assertIn("HOLD_ORDER", r_dup.stdout)
            r_min1 = subprocess.run([sys.executable, str(scorecard_bin), "quota", "--models", str(mpath),
                                     "--min-wins", "1", "--runs", str(win1)], capture_output=True, text=True)
            self.assertNotEqual(r_min1.returncode, 0)

            # 3. Canonical coordinator/models.json protected even when --models is a fixture
            win2 = td_path / "win2.json"
            win2.write_text(json.dumps({"results": [
                {"card_type": "standard", "model": "A", "pass_rate": 0.61, "cost_per_correct": 0.4, "quota_used": 2.0},
                {"card_type": "standard", "model": "B", "pass_rate": 0.81, "cost_per_correct": 0.2, "quota_used": 1.0},
            ]}))
            before_live = canonical_models.read_text()
            r_guard = subprocess.run([sys.executable, str(scorecard_bin), "quota", "--models", str(mpath),
                                      "--propose-out", str(canonical_models), "--runs", str(win1), str(win2)],
                                     capture_output=True, text=True)
            self.assertNotEqual(r_guard.returncode, 0)
            self.assertEqual(canonical_models.read_text(), before_live)


if __name__ == "__main__":
    unittest.main()
