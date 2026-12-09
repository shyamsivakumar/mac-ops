import argparse
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
HILLCLIMB = ROOT / "coordinator/evals/hillclimb"
if str(HILLCLIMB) not in sys.path:
    sys.path.insert(0, str(HILLCLIMB))

import daily3


class Daily3PostTests(unittest.TestCase):
    def test_post_returns_zero_when_nothing_to_ask_without_marking_posted(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            decisions = base / "decisions.json"
            decisions.write_text(json.dumps({"items": []}))
            guesses = base / "daily3_guesses.jsonl"
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.object(daily3, "DECISIONS", decisions),                     mock.patch.object(daily3, "GUESSES", guesses),                     mock.patch.object(daily3, "BURST", base / "burst_queue.jsonl"),                     mock.patch.object(daily3, "LABELS", base / "labels.jsonl"),                     redirect_stdout(out), redirect_stderr(err):
                rc = daily3.cmd_post(argparse.Namespace(n=3))
            self.assertEqual(rc, 0, msg=f"stdout={out.getvalue()!r} stderr={err.getvalue()!r}")
            self.assertIn("nothing to ask", out.getvalue())
            self.assertFalse(guesses.exists())

    def test_post_returns_nonzero_when_card_publish_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            decisions = base / "decisions.json"
            decisions.write_text(json.dumps({"items": [{
                "id": "q1",
                "kind": "ask",
                "title": "Ship fix now?",
                "options": [{"label": "yes", "recommended": True}, {"label": "no"}],
            }]}))
            guesses = base / "daily3_guesses.jsonl"
            fake_alarms = SimpleNamespace(route_update=lambda *a, **k: "failed")
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.object(daily3, "DECISIONS", decisions),                     mock.patch.object(daily3, "GUESSES", guesses),                     mock.patch.object(daily3, "BURST", base / "burst_queue.jsonl"),                     mock.patch.object(daily3, "LABELS", base / "labels.jsonl"),                     mock.patch.object(daily3, "alarms_module", return_value=fake_alarms),                     redirect_stdout(out), redirect_stderr(err):
                rc = daily3.cmd_post(argparse.Namespace(n=3))
            self.assertEqual(rc, 1)
            rows = [json.loads(line) for line in guesses.read_text().splitlines() if line.strip()]
            self.assertFalse(any("posted" in r for r in rows))


HARBOR_DIR = ROOT / "evals/harbor"
if str(HARBOR_DIR) not in sys.path:
    sys.path.insert(0, str(HARBOR_DIR))

import trial as harbor_trial


def _make_paired_runs(n_tasks, ups, downs, *, repeats=3, cost=1.0, tokens=1000.0, wall=10.0, diff=1.0):
    without, with_ = [], []
    for i in range(n_tasks):
        tid = f"t-{i:02d}"
        if i < ups:
            w_pass, c_pass = 1, 2
        elif i < ups + downs:
            w_pass, c_pass = 2, 1
        else:
            w_pass, c_pass = 1, 1
        for r in range(repeats):
            without.append({"task_id": tid, "passed": r < w_pass, "cost_usd": cost, "total_tokens": tokens, "wall_clock_sec": wall, "diff_size_ratio": diff})
            with_.append({"task_id": tid, "passed": r < c_pass, "cost_usd": cost, "total_tokens": tokens, "wall_clock_sec": wall, "diff_size_ratio": diff})
    return without, with_


class HarborTrialTests(unittest.TestCase):
    def test_sign_test_thresholds_match_docs_table(self):
        table = [(0, 4, 5), (1, 6, 7), (2, 7, 9), (3, 9, 10), (4, 10, 12), (5, 12, 13)]
        for downs, need_s1, need_s2 in table:
            self.assertLessEqual(harbor_trial.exact_sign_test_pvalue(need_s1, downs), 0.10)
            self.assertGreater(harbor_trial.exact_sign_test_pvalue(need_s1 - 1, downs), 0.10)
            self.assertLessEqual(harbor_trial.exact_sign_test_pvalue(need_s2, downs), 0.05)
            self.assertGreater(harbor_trial.exact_sign_test_pvalue(need_s2 - 1, downs), 0.05)

    def test_claim_a_accept_borderline_and_reject_guards(self):
        w, c = _make_paired_runs(20, 4, 0)
        rep = harbor_trial.compare_arms(w, c, claim="A", stage=1)
        self.assertTrue(rep["stage_valid"])
        self.assertEqual(rep["verdict"], "ACCEPT")
        self.assertIn("ACCEPT", harbor_trial.render_proof_markdown(rep))

        w_b, c_b = _make_paired_runs(20, 5, 1)
        self.assertEqual(harbor_trial.compare_arms(w_b, c_b, claim="A", stage=1)["verdict"], "BORDERLINE")

        w_p, c_p = _make_paired_runs(20, 3, 3)
        self.assertEqual(harbor_trial.compare_arms(w_p, c_p, claim="A", stage=1)["verdict"], "REJECT")

        aa_w, aa_c = _make_paired_runs(20, 4, 0)
        rep_aa = harbor_trial.compare_arms(w, c, aa_runs={"r1": aa_w, "r2": aa_c}, claim="A", stage=1)
        self.assertEqual(rep_aa["verdict"], "REJECT")
        self.assertFalse(rep_aa["guards"]["aa_net"])

        w_to, c_to = _make_paired_runs(20, 4, 0)
        for r in c_to[-3:]:
            r["status"] = "timed_out"
        rep_to = harbor_trial.compare_arms(w_to, c_to, claim="A", stage=1)
        self.assertEqual(rep_to["verdict"], "REJECT")
        self.assertFalse(rep_to["guards"]["errors_timeouts"])

        w_df, c_df = _make_paired_runs(20, 4, 0)
        for r in c_df:
            r["diff_size_ratio"] = 1.6
        rep_df = harbor_trial.compare_arms(w_df, c_df, claim="A", stage=1)
        self.assertEqual(rep_df["verdict"], "REJECT")
        self.assertFalse(rep_df["guards"]["diff_size_ratio"])

        w_cost, c_cost = _make_paired_runs(20, 4, 0)
        for r in c_cost:
            r["cost_usd"] = 1.3
        rep_cost = harbor_trial.compare_arms(w_cost, c_cost, claim="A", stage=1)
        self.assertEqual(rep_cost["verdict"], "REJECT")
        self.assertFalse(rep_cost["guards"]["cost_and_time"])

        w_tok, c_tok = _make_paired_runs(20, 4, 0, cost=None, tokens=1000.0)
        for r in c_tok:
            r["total_tokens"] = 1300.0
        rep_tok = harbor_trial.compare_arms(w_tok, c_tok, claim="A", stage=1)
        self.assertEqual(rep_tok["cost_metric"], "total_tokens")
        self.assertEqual(rep_tok["verdict"], "REJECT")
        self.assertFalse(rep_tok["guards"]["cost_and_time"])

    def test_claim_b_accept_and_reject(self):
        w, c = _make_paired_runs(20, 0, 1)
        for r in c:
            r["cost_usd"] = 0.80
        self.assertEqual(harbor_trial.compare_arms(w, c, claim="B", stage=1)["verdict"], "ACCEPT")

        w_bad, c_bad = _make_paired_runs(20, 0, 4)
        for r in c_bad:
            r["cost_usd"] = 0.80
        rep_bad = harbor_trial.compare_arms(w_bad, c_bad, claim="B", stage=1)
        self.assertEqual(rep_bad["verdict"], "REJECT")
        self.assertFalse(rep_bad["guards"]["pass_drop"])

    def test_insufficient_tasks_guard_computes_metrics(self):
        w, c = _make_paired_runs(13, 4, 0)
        rep = harbor_trial.compare_arms(w, c, claim="A", stage=1)
        self.assertFalse(rep["stage_valid"])
        self.assertEqual(rep["verdict"], "INSUFFICIENT_TASKS")
        self.assertEqual(rep["ups"], 4)
        self.assertLessEqual(rep["p_value"], 0.10)

        w2, c2 = _make_paired_runs(20, 5, 0)
        rep2 = harbor_trial.compare_arms(w2, c2, claim="A", stage=2)
        self.assertFalse(rep2["stage_valid"])
        self.assertEqual(rep2["verdict"], "INSUFFICIENT_TASKS")

    def test_load_harbor_run_dir_and_dry_run_head(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            t1 = base / "task_a__1"
            t1.mkdir()
            (t1 / "result.json").write_text(json.dumps({"task_id": "task_a", "verifier_result": {"rewards": {"reward": 1.0}}, "agent_result": {"n_input_tokens": 100, "n_output_tokens": 50, "cost_usd": None}, "started_at": "2026-11-19T00:00:00Z", "finished_at": "2026-11-19T00:00:10Z"}))
            t2 = base / "task_b__2" / "verifier"
            t2.mkdir(parents=True)
            (t2 / "reward.txt").write_text("0\n")
            (base / "bad.jsonl").write_text("{not json\n")
            loaded = harbor_trial.load_harbor_run_dir(base)
            self.assertEqual(len(loaded["runs"]), 2)
            self.assertEqual(loaded["parse_errors"], 1)

            ov = harbor_trial.prepare_arm_overlay(ROOT, "HEAD", base / "ov")
            self.assertEqual(len(ov["sha"]), 40)
            self.assertTrue((base / "ov/coordinator/config/AGENT-RULES.md").is_file())
            self.assertTrue((base / "ov/coordinator/config/tickets.json").is_file())

            out = io.StringIO()
            with redirect_stdout(out):
                rc = harbor_trial.main(["dry-run", "--without-rev", "HEAD", "--with-rev", "HEAD", "--set", str(HARBOR_DIR / "sets/ladder.json"), "--out-dir", str(base / "dry")])
            self.assertEqual(rc, 0)
            self.assertIn("tasks=20", out.getvalue())
            self.assertNotIn("INSUFFICIENT_TASKS", out.getvalue())

            w_dir, c_dir, md_out = base / "w_cli", base / "c_cli", base / "proof.md"
            (w_dir / "t1__1").mkdir(parents=True)
            (c_dir / "t1__1").mkdir(parents=True)
            (w_dir / "t1__1" / "reward.txt").write_text("0\n")
            (c_dir / "t1__1" / "reward.txt").write_text("1\n")
            cmp_out = io.StringIO()
            with redirect_stdout(cmp_out):
                rc_cmp = harbor_trial.main(["compare", "--without", str(w_dir), "--with", str(c_dir), "--claim", "A", "--out", str(md_out), "--json"])
            self.assertEqual(rc_cmp, 0)
            self.assertTrue(md_out.is_file())
            self.assertEqual(json.loads(cmp_out.getvalue())["verdict"], "INSUFFICIENT_TASKS")


    def test_verify_task_oracle_red_to_green_vacuous_and_broken_patch(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "test"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
            (repo / "app.py").write_text("def answer():\n    return 0\n", encoding="utf-8")
            (repo / "tests").mkdir()
            (repo / "tests" / "__init__.py").write_text("", encoding="utf-8")
            subprocess.run(["git", "add", "app.py", "tests/__init__.py"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)
            parent = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()

            (repo / "app.py").write_text("def answer():\n    return 42\n", encoding="utf-8")
            good_patch = subprocess.run(["git", "diff", "--binary"], cwd=repo, capture_output=True, text=True, check=True).stdout
            (repo / "app.py").write_text("def answer():\n    return 1\n", encoding="utf-8")
            broken_patch = subprocess.run(["git", "diff", "--binary"], cwd=repo, capture_output=True, text=True, check=True).stdout
            subprocess.run(["git", "checkout", "--", "app.py"], cwd=repo, check=True)

            tasks_dir = base / "tasks"
            for tid, expected, patch_text in (
                ("t-good", 42, good_patch),
                ("t-vacuous", 0, good_patch),
                ("t-broken", 42, broken_patch),
            ):
                tdir = tasks_dir / tid
                (tdir / "tests" / "files" / "tests").mkdir(parents=True)
                (tdir / "solution").mkdir(parents=True)
                (tdir / "tests" / "files" / "tests" / "test_app.py").write_text(
                    f"import unittest\nimport app\nclass T(unittest.TestCase):\n    def test_v(self):\n        self.assertEqual(app.answer(), {expected})\n",
                    encoding="utf-8",
                )
                (tdir / "solution" / "fix.patch").write_text(patch_text, encoding="utf-8")

            base_task = {"repo": "mac-ops", "parent": parent, "test_files": ["tests/test_app.py"], "test_command": "python3 -m unittest tests.test_app"}
            res_good = harbor_trial.verify_task_oracle(repo, {**base_task, "id": "t-good"}, tasks_dir)
            self.assertTrue(res_good["ok"])
            self.assertNotEqual(res_good["red_rc"], 0)
            self.assertEqual(res_good["green_rc"], 0)
            self.assertEqual(res_good["reason"], "ok")

            res_vac = harbor_trial.verify_task_oracle(repo, {**base_task, "id": "t-vacuous"}, tasks_dir)
            self.assertFalse(res_vac["ok"])
            self.assertEqual(res_vac["red_rc"], 0)
            self.assertIsNone(res_vac["green_rc"])
            self.assertEqual(res_vac["reason"], "vacuous_red_passed")

            res_brk = harbor_trial.verify_task_oracle(repo, {**base_task, "id": "t-broken"}, tasks_dir)
            self.assertFalse(res_brk["ok"])
            self.assertNotEqual(res_brk["red_rc"], 0)
            self.assertNotEqual(res_brk["green_rc"], 0)
            self.assertEqual(res_brk["reason"], "green_failed")

    def test_verify_set_cli_on_ladder_subset(self):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = harbor_trial.main(["verify-set", "--set", str(HARBOR_DIR / "sets/ladder.json"), "--ids", "mac-ops-2226", "mac-ops-2223", "--json"])
        self.assertEqual(rc, 0, msg=out.getvalue())
        rep = json.loads(out.getvalue())
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["passed"], 2)
        self.assertEqual(rep["failed"], 0)

if __name__ == "__main__":
    unittest.main()
