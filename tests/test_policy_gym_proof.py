import contextlib
import csv
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
BIN_DIR = str(ROOT / "coordinator" / "bin")
if BIN_DIR not in sys.path:
    sys.path.insert(0, BIN_DIR)

import policy_gym


def _write_json(directory, name, payload):
    path = Path(directory) / name
    path.write_text(json.dumps(payload))
    return str(path)


def _run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    if "--history" not in argv:
        with tempfile.TemporaryDirectory() as tmp:
            full = list(argv) + ["--history", str(Path(tmp) / "history.jsonl")]
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = policy_gym.main(full)
            return rc, out.getvalue(), err.getvalue()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = policy_gym.main(argv)
    return rc, out.getvalue(), err.getvalue()


def _write_synthetic_dir(directory, runs_rows, item_rows, cap_lines):
    d = Path(directory)
    (d / "runs.csv").write_text("\n".join(runs_rows) + "\n")
    (d / "items.csv").write_text("\n".join(item_rows) + "\n")
    (d / "caps.log").write_text("\n".join(cap_lines) + "\n")
    return str(d)


def _naive_silence_minutes(case, policy):
    _, _, _, _, gaps, tail = case
    m, u, _ = policy
    ml = float("inf") if m is None else m
    ul = float("inf") if u is None else u
    total = 0.0
    for _, gap, tool in gaps + [tail]:
        if gap >= 120:
            total += min(gap, ul if tool else ml) / 60.0
    return total


BASELINE = ROOT / "tests" / "fixtures" / "turn_cap_baseline.json"


class PolicyGymProofTest(unittest.TestCase):
    def setUp(self):
        # The replay cases score against the pre-MO-1463 45-min baseline, pinned as a fixture;
        # the live policy/turn_cap.json moves with accepted rule changes.
        patcher = mock.patch.object(policy_gym, "DEFAULT_POLICY", BASELINE)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_policy_file_matches_incumbent_constants(self):
        policy_path = ROOT / "policy" / "turn_cap.json"
        raw = json.loads(policy_path.read_text())
        self.assertEqual(
            policy_gym.load_policy(policy_path),
            (600.0, 3000.0, 8100.0),
        )
        self.assertEqual(raw["warn_seconds"], 600)
        self.assertEqual(raw["resume_gap_seconds"], 60)
        turn_cap_src = (ROOT / "coordinator" / "overnight" / "turn_cap.py").read_text()
        self.assertIn("MODEL_SILENCE_SECONDS = 600", turn_cap_src)
        self.assertIn("TOOL_SILENCE_SECONDS = 3000", turn_cap_src)
        self.assertIn("BACKSTOP_SECONDS = 8100", turn_cap_src)
        self.assertIn("WARN_SECONDS = 600", turn_cap_src)
        self.assertIn("RESUME_GAP_SECONDS = 60", turn_cap_src)

    def test_prototype_replay_reproduces_numbers_and_rejects_silence_only(self):
        if not policy_gym.DEFAULT_DATA.is_file():
            self.skipTest(f"local replay archive absent in isolated HOME: {policy_gym.DEFAULT_DATA}")
        replay = policy_gym.load_replay(policy_gym.DEFAULT_DATA)
        orig_load_replay = policy_gym.load_replay

        def cached_load_replay(path, split=policy_gym.DEFAULT_SPLIT):
            if Path(path) == policy_gym.DEFAULT_DATA and split == policy_gym.DEFAULT_SPLIT:
                return replay
            return orig_load_replay(path, split)

        dev, held, restart = replay["dev"], replay["held"], replay["restart"]
        dev_restart = replay["dev_restart"]
        self.assertEqual(len(dev), 4599)
        self.assertEqual(len(held), 1610)
        self.assertAlmostEqual(restart, 4.1, places=1)
        self.assertAlmostEqual(dev_restart, 2.4, places=1)

        incumbent = policy_gym.load_policy(policy_gym.DEFAULT_POLICY)
        self.assertAlmostEqual(policy_gym.hours_lost(held, incumbent, restart), 14.6, places=1)
        # Prototype-compat check (unclamped failed-run tails, matching capgym.py): reproduces 19.3 h vs 14.1 h
        self.assertAlmostEqual(policy_gym.hours_lost(held, incumbent, restart, clamp_wall=False), 19.3, places=1)

        proto_best = (300, 1800, None)
        self.assertAlmostEqual(policy_gym.hours_lost(dev, proto_best, restart), 26.0, places=1)
        self.assertAlmostEqual(policy_gym.hours_lost(held, proto_best, restart), 14.1, places=1)
        self.assertAlmostEqual(policy_gym.hours_lost(held, proto_best, restart, clamp_wall=False), 14.1, places=1)

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            policy_gym, "load_replay", side_effect=cached_load_replay
        ):
            hist_path = Path(tmp) / "history.jsonl"
            best_path = _write_json(
                tmp,
                "best.json",
                {"model_silence_seconds": 300, "tool_silence_seconds": 1800, "wall_cap_seconds": None},
            )
            rc, out, err = _run_cli([
                "--candidate", best_path, "--gate",
                "--history", str(hist_path),
                "--trigger", "mo1418-best",
                "--expected-outcome", "reduce held-out hours lost",
            ])
            self.assertEqual(rc, 0, err)
            self.assertIn("14.6 h lost", out)
            self.assertIn("14.1 h lost", out)
            self.assertIn("ACCEPT", out)

            rc, out, err = _run_cli(["--pick-dev", "--gate"])
            self.assertEqual(rc, 1, err)
            self.assertIn("14.6 h lost", out)
            self.assertIn("16.9 h lost", out)
            self.assertIn("REJECT", out)

            naive_pick = min(
                policy_gym.DEV_GRID,
                key=lambda pol: sum(_naive_silence_minutes(c, pol) for c in held),
            )
            self.assertEqual(naive_pick, (60, 300, None))
            self.assertAlmostEqual(policy_gym.hours_lost(held, naive_pick, restart), 29.1, places=1)

            cand_path = _write_json(
                tmp,
                "silence_only.json",
                {
                    "model_silence_seconds": naive_pick[0],
                    "tool_silence_seconds": naive_pick[1],
                    "wall_cap_seconds": naive_pick[2],
                },
            )
            rc, out, err = _run_cli([
                "--candidate", cand_path, "--gate",
                "--history", str(hist_path),
                "--trigger", "mo1418-silence-only",
                "--expected-outcome", "minimize silent minutes",
            ])
            self.assertEqual(rc, 1)
            self.assertEqual(err, "")
            self.assertIn("14.6 h lost", out)
            self.assertIn("29.1 h lost", out)
            self.assertIn("REJECT", out)

            rows = [json.loads(line) for line in hist_path.read_text().splitlines() if line.strip()]
            self.assertEqual(len(rows), 2)
            req = {"id", "trigger", "expected_outcome", "before_metric", "after_metric", "version", "rollback_id"}
            for row in rows:
                self.assertTrue(req.issubset(row.keys()), row)
            self.assertTrue(rows[0]["accepted"])
            self.assertEqual(rows[0]["trigger"], "mo1418-best")
            self.assertAlmostEqual(rows[0]["before_metric"], 14.6, places=1)
            self.assertAlmostEqual(rows[0]["after_metric"], 14.1, places=1)
            self.assertEqual(rows[0]["version"], 1)
            self.assertEqual(rows[0]["rollback_id"], "turn_cap-v0")
            self.assertFalse(rows[1]["accepted"])
            self.assertEqual(rows[1]["trigger"], "mo1418-silence-only")
            self.assertAlmostEqual(rows[1]["before_metric"], 14.6, places=1)
            self.assertAlmostEqual(rows[1]["after_metric"], 29.1, places=1)
            self.assertEqual(rows[1]["version"], 1)
            self.assertEqual(rows[1]["rollback_id"], rows[0]["id"])

    def test_failure_missing_and_corrupt_replay_data_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            cand = _write_json(
                tmp,
                "cand.json",
                {"model_silence_seconds": 300, "tool_silence_seconds": 1800, "wall_cap_seconds": None},
            )
            missing = str(Path(tmp) / "does-not-exist.tgz")
            rc, _out, err = _run_cli(["--candidate", cand, "--data", missing, "--gate"])
            self.assertEqual(rc, 1)
            self.assertEqual(len(err.strip().splitlines()), 1)
            self.assertNotIn("Traceback", err)

            incomplete = Path(tmp) / "incomplete"
            incomplete.mkdir()
            (incomplete / "runs.csv").write_text("")
            (incomplete / "items.csv").write_text("")
            rc, _out, err = _run_cli(["--candidate", cand, "--data", str(incomplete), "--gate"])
            self.assertEqual(rc, 1)
            self.assertEqual(len(err.strip().splitlines()), 1)
            self.assertNotIn("Traceback", err)

            corrupt_tgz = Path(tmp) / "corrupt.tgz"
            corrupt_tgz.write_bytes(b"not a tar archive")
            rc, _out, err = _run_cli(["--candidate", cand, "--data", str(corrupt_tgz), "--gate"])
            self.assertEqual(rc, 1)
            self.assertEqual(len(err.strip().splitlines()), 1)
            self.assertNotIn("Traceback", err)

            corrupt_gz_dir = Path(tmp) / "bad_gz"
            corrupt_gz_dir.mkdir()
            (corrupt_gz_dir / "runs.csv.gz").write_bytes(b"\x1f\x8b\x08\x00corrupt")
            (corrupt_gz_dir / "items.csv").write_text("")
            (corrupt_gz_dir / "caps.log").write_text("")
            rc, _out, err = _run_cli(["--candidate", cand, "--data", str(corrupt_gz_dir), "--gate"])
            self.assertEqual(rc, 1)
            self.assertEqual(len(err.strip().splitlines()), 1)
            self.assertNotIn("Traceback", err)

    def test_empty_items_or_caps_and_oversized_csv_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            cand = _write_json(
                tmp,
                "silence.json",
                {"model_silence_seconds": 60, "tool_silence_seconds": 300, "wall_cap_seconds": None},
            )
            no_caps = _write_synthetic_dir(
                tmp,
                ["run:h1,t1,1,p,failed,2026-11-26T01:00:00Z,2026-11-26T02:00:00Z,MO-50 a,proj"],
                ["run:h1,agent_message,interrupted,2026-11-26T02:00:00Z"],
                [],
            )
            rc, _out, err = _run_cli(["--candidate", cand, "--data", no_caps, "--gate"])
            self.assertEqual(rc, 1)
            self.assertIn("no restart waits", err)
            self.assertNotIn("Traceback", err)

            no_items = _write_synthetic_dir(
                tmp,
                [
                    "run:d1,t1,1,p,interrupted,2026-11-25T10:00:00Z,2026-11-25T10:45:00Z,MO-50 a,proj",
                    "run:d2,t1,2,p,completed,2026-11-25T10:50:00Z,2026-11-25T11:00:00Z,MO-50 a,proj",
                    "run:h1,t2,1,p,failed,2026-11-26T01:00:00Z,2026-11-26T02:00:00Z,MO-51 b,proj",
                ],
                [],
                ["- cap hit 2026-11-25T10:45Z | t3 | MO-50 a | run:d1 | 45.0 min"],
            )
            rc, _out, err = _run_cli(["--candidate", cand, "--data", no_items, "--gate"])
            self.assertEqual(rc, 1)
            self.assertIn("item events", err)
            self.assertNotIn("Traceback", err)

            big_field = "x" * (csv.field_size_limit() + 10)
            oversized = _write_synthetic_dir(
                tmp,
                [f"run:h1,t1,1,p,completed,2026-11-26T01:00:00Z,2026-11-26T01:10:00Z,{big_field},proj"],
                [],
                [],
            )
            rc, _out, err = _run_cli(["--candidate", cand, "--data", oversized, "--gate"])
            self.assertEqual(rc, 1)
            self.assertEqual(len(err.strip().splitlines()), 1)
            self.assertNotIn("Traceback", err)

    def test_dev_selection_invariant_to_held_out_restart_waits(self):
        base_runs = [
            "run:d1,t1,1,p,interrupted,2026-11-25T10:00:00Z,2026-11-25T10:45:00Z,MO-60 a,proj",
            "run:d2,t1,2,p,completed,2026-11-25T10:47:00Z,2026-11-25T11:00:00Z,MO-60 a,proj",
            "run:d3,t2,1,p,completed,2026-11-25T12:00:00Z,2026-11-25T12:20:00Z,MO-61 b,proj",
            "run:h1,t3,1,p,interrupted,2026-11-26T01:00:00Z,2026-11-26T01:45:00Z,MO-62 c,proj",
        ]
        items = [
            "run:d1,run_interrupt_request,completed,2026-11-25T10:45:00Z",
            "run:d3,agent_message,completed,2026-11-25T12:04:00Z",
            "run:h1,run_interrupt_request,completed,2026-11-26T01:45:00Z",
        ]
        caps = [
            "- cap hit 2026-11-25T10:45Z | t3 | MO-60 a | run:d1 | 45.0 min",
            "- cap hit 2026-11-26T01:45Z | t3 | MO-62 c | run:h1 | 45.0 min",
        ]
        with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
            d1 = _write_synthetic_dir(
                tmp1,
                base_runs + ["run:h2,t3,2,p,completed,2026-11-26T01:46:00Z,2026-11-26T01:55:00Z,MO-62 c,proj"],
                items,
                caps,
            )
            d2 = _write_synthetic_dir(
                tmp2,
                base_runs + ["run:h2,t3,2,p,completed,2026-11-26T05:45:00Z,2026-11-26T05:55:00Z,MO-62 c,proj"],
                items,
                caps,
            )
            r1 = policy_gym.load_replay(d1, "2026-11-25T21:00:00Z")
            r2 = policy_gym.load_replay(d2, "2026-11-25T21:00:00Z")
            self.assertNotEqual(r1["restart"], r2["restart"])
            self.assertEqual(r1["dev_restart"], r2["dev_restart"])
            self.assertAlmostEqual(r1["dev_restart"], 2.0, places=3)
            self.assertEqual(
                policy_gym.pick_dev(r1["dev"], r1["dev_restart"]),
                policy_gym.pick_dev(r2["dev"], r2["dev_restart"]),
            )

    def test_failure_bad_policy_and_missing_args(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = _write_synthetic_dir(
                tmp,
                [
                    "run:d1,t0,1,p,interrupted,2026-11-25T10:00:00Z,2026-11-25T10:45:00Z,MO-1 a,proj",
                    "run:d2,t0,2,p,completed,2026-11-25T10:50:00Z,2026-11-25T11:00:00Z,MO-1 a,proj",
                    "run:1,t1,1,p,completed,2026-11-26T01:00:00Z,2026-11-26T01:10:00Z,MO-2 build,proj",
                ],
                ["run:1,agent_message,completed,2026-11-26T01:02:00Z"],
                ["- cap hit 2026-11-25T10:45Z | t3 | MO-1 a | run:d1 | 45.0 min"],
            )
            bad_cases = [
                ("bad.json", "{not json"),
                ("list.json", "[]"),
                ("missing.json", json.dumps({"wall_cap_seconds": 2700})),
                ("neg.json", json.dumps({"model_silence_seconds": -1, "tool_silence_seconds": 600, "wall_cap_seconds": None})),
                ("bool.json", json.dumps({"model_silence_seconds": True, "tool_silence_seconds": 600, "wall_cap_seconds": None})),
            ]
            for name, text in bad_cases:
                p = Path(tmp) / name
                p.write_text(text)
                rc, _out, err = _run_cli(["--candidate", str(p), "--data", data_dir, "--gate"])
                self.assertEqual(rc, 1, name)
                self.assertEqual(len(err.strip().splitlines()), 1)
                self.assertNotIn("Traceback", err)

            rc, _out, err = _run_cli(["--data", data_dir, "--gate"])
            self.assertEqual(rc, 1)
            self.assertIn("pass --candidate or --pick-dev", err)

            cand = _write_json(
                tmp,
                "good.json",
                {"model_silence_seconds": 300, "tool_silence_seconds": 1800, "wall_cap_seconds": None},
            )
            rc, _out, err = _run_cli(["--candidate", cand, "--data", data_dir, "--split", "not-a-date", "--gate"])
            self.assertEqual(rc, 1)
            self.assertNotIn("Traceback", err)

    def test_same_day_overlap_and_empty_held_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = _write_synthetic_dir(
                tmp,
                [
                    "run:1,t1,1,p,interrupted,2026-11-26T02:00:00Z,2026-11-26T02:10:00Z,MO-10 a,proj",
                    "run:2,t1,2,p,completed,2026-11-26T10:00:00Z,2026-11-26T10:10:00Z,MO-10 a,proj",
                ],
                [
                    "run:1,agent_message,completed,2026-11-26T02:02:00Z",
                    "run:2,agent_message,completed,2026-11-26T10:02:00Z",
                ],
                ["- cap hit 2026-11-26T02:10Z | t3 | MO-10 a | run:1 | 10.0 min"],
            )
            cand = _write_json(
                tmp,
                "cand.json",
                {"model_silence_seconds": 300, "tool_silence_seconds": 1800, "wall_cap_seconds": None},
            )
            rc, _out, err = _run_cli(
                ["--candidate", cand, "--data", data_dir, "--split", "2026-11-26T06:00:00Z", "--gate"]
            )
            self.assertEqual(rc, 1)
            self.assertIn("share calendar days", err)

            rc, _out, err = _run_cli(
                ["--candidate", cand, "--data", data_dir, "--split", "2026-11-28T21:00:00Z", "--gate"]
            )
            self.assertEqual(rc, 1)
            self.assertIn("no held-out runs", err)

            rc, _out, err = _run_cli(
                ["--pick-dev", "--data", data_dir, "--split", "2026-11-25T21:00:00Z", "--gate"]
            )
            self.assertEqual(rc, 1)
            self.assertIn("no dev runs", err)

    def test_mid_wait_interrupt_and_malformed_lines_partial_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = _write_synthetic_dir(
                tmp,
                [
                    "bad,short,row",
                    "run:badts,t0,1,p,completed,not-ts,2026-11-25T01:10:00Z,MO-1 x,proj",
                    "run:ascend,t0,1,p,failed,2026-11-26T01:00:00Z,2026-11-26T02:00:00Z,MCP-99 skip,proj",
                    "run:d1,t1,1,p,interrupted,2026-11-25T10:00:00Z,2026-11-25T10:50:00Z,MO-20 work,proj",
                    "run:d2,t1,2,p,completed,2026-11-25T10:51:00Z,2026-11-25T11:00:00Z,MO-20 work,proj",
                    "run:h1,t2,1,p,completed,2026-11-26T01:00:00Z,2026-11-26T01:50:00Z,MO-21 long,proj",
                    "run:h2,t3,1,p,interrupted,2026-11-26T02:00:00Z,2026-11-26T02:45:00Z,MO-22 hung,proj",
                    "run:h3,t4,1,p,completed,2026-11-26T03:00:00Z,2026-11-26T03:10:00Z,MO-23 tool,proj",
                ],
                [
                    "bad_item_line",
                    "run:d1,run_interrupt_request,completed,2026-11-25T10:45:00Z",
                    "run:h1,agent_message,completed,2026-11-26T01:04:00Z",
                    "run:h1,agent_message,completed,2026-11-26T01:48:00Z",
                    "run:h2,run_interrupt_request,completed,2026-11-26T02:30:00Z",
                    "run:h2,agent_message,interrupted,2026-11-26T02:30:00Z",
                    "run:h3,command_execution,completed,2026-11-26T03:06:40Z",
                    "run:h3,agent_message,completed,2026-11-26T03:09:00Z",
                ],
                [
                    "malformed cap log line",
                    "- cap hit 2026-11-25T10:45Z | t3 | MO-20 work | run:d1 | 45.0 min",
                ],
            )
            replay = policy_gym.load_replay(data_dir, "2026-11-25T21:00:00Z")
            self.assertAlmostEqual(replay["restart"], 6.0, places=3)
            self.assertEqual(len(replay["held"]), 3)

            same_cand = _write_json(
                tmp,
                "same.json",
                {"model_silence_seconds": None, "tool_silence_seconds": None, "wall_cap_seconds": 2700},
            )
            rc, out, err = _run_cli(["--candidate", same_cand, "--data", data_dir, "--gate"])
            self.assertEqual(rc, 1, out + err)
            self.assertIn("REJECT", out)

            better_cand = _write_json(
                tmp,
                "better.json",
                {"model_silence_seconds": 300, "tool_silence_seconds": 600, "wall_cap_seconds": None},
            )
            rc, out, err = _run_cli(["--candidate", better_cand, "--data", data_dir, "--gate"])
            self.assertEqual(rc, 0, out + err)
            self.assertIn("ACCEPT", out)

    def test_multi_candidate_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = _write_synthetic_dir(
                tmp,
                [
                    "run:d1,t1,1,p,interrupted,2026-11-25T10:00:00Z,2026-11-25T10:45:00Z,MO-30 a,proj",
                    "run:d2,t1,2,p,completed,2026-11-25T10:55:00Z,2026-11-25T11:00:00Z,MO-30 a,proj",
                    "run:h1,t2,1,p,completed,2026-11-26T01:00:00Z,2026-11-26T01:50:00Z,MO-31 b,proj",
                ],
                [
                    "run:h1,agent_message,completed,2026-11-26T01:02:00Z",
                    "run:h1,agent_message,completed,2026-11-26T01:04:00Z",
                ],
                ["- cap hit 2026-11-25T10:45Z | t3 | MO-30 a | run:d1 | 45.0 min"],
            )
            good1 = _write_json(tmp, "g1.json", {"model_silence_seconds": 600, "tool_silence_seconds": 900, "wall_cap_seconds": None})
            good2 = _write_json(tmp, "g2.json", {"model_silence_seconds": 300, "tool_silence_seconds": 1800, "wall_cap_seconds": None})
            bad = _write_json(tmp, "bad.json", {"model_silence_seconds": 60, "tool_silence_seconds": 300, "wall_cap_seconds": None})

            rc, out, _ = _run_cli(["--candidate", good1, "--candidate", bad, "--data", data_dir, "--gate"])
            self.assertEqual(rc, 1)
            self.assertIn("ACCEPT", out)
            self.assertIn("REJECT", out)

            rc, out, _ = _run_cli(["--candidate", good1, "--candidate", good2, "--data", data_dir, "--gate"])
            self.assertEqual(rc, 0)
            self.assertEqual(out.count("ACCEPT"), 2)

    def test_silence_only_reward_rejected_on_synthetic_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = _write_synthetic_dir(
                tmp,
                [
                    "run:d1,t1,1,p,interrupted,2026-11-25T10:00:00Z,2026-11-25T10:45:00Z,MO-40 a,proj",
                    "run:d2,t1,2,p,completed,2026-11-25T10:55:00Z,2026-11-25T11:00:00Z,MO-40 a,proj",
                    "run:h1,t2,1,p,completed,2026-11-26T01:00:00Z,2026-11-26T01:15:00Z,MO-41 b,proj",
                    "run:h2,t3,1,p,completed,2026-11-26T02:00:00Z,2026-11-26T02:50:00Z,MO-42 c,proj",
                ],
                [
                    "run:h1,agent_message,completed,2026-11-26T01:02:30Z",
                    "run:h2,agent_message,completed,2026-11-26T02:02:30Z",
                ],
                ["- cap hit 2026-11-25T10:45Z | t3 | MO-40 a | run:d1 | 45.0 min"],
            )
            replay = policy_gym.load_replay(data_dir, "2026-11-25T21:00:00Z")
            naive_pick = min(
                policy_gym.DEV_GRID,
                key=lambda pol: sum(_naive_silence_minutes(c, pol) for c in replay["held"]),
            )
            self.assertEqual(naive_pick[0], 60)
            cand = _write_json(
                tmp,
                "naive.json",
                {
                    "model_silence_seconds": naive_pick[0],
                    "tool_silence_seconds": naive_pick[1],
                    "wall_cap_seconds": naive_pick[2],
                },
            )
            rc, out, err = _run_cli(["--candidate", cand, "--data", data_dir, "--gate"])
            self.assertEqual(rc, 1, err)
            self.assertIn("REJECT", out)

    def test_split_crossing_run_excluded_from_dev_pick(self):
        base_runs = [
            "run:d1,t1,1,p,interrupted,2026-11-25T10:00:00Z,2026-11-25T10:45:00Z,MO-70 a,proj",
            "run:d2,t1,2,p,completed,2026-11-25T10:50:00Z,2026-11-25T11:00:00Z,MO-70 a,proj",
            "run:d3,t2,1,p,completed,2026-11-25T12:00:00Z,2026-11-25T12:15:00Z,MO-71 b,proj",
            "run:h1,t3,1,p,completed,2026-11-26T01:00:00Z,2026-11-26T01:15:00Z,MO-72 c,proj",
        ]
        base_items = [
            "run:d1,run_interrupt_request,completed,2026-11-25T10:45:00Z",
            "run:d3,agent_message,completed,2026-11-25T12:04:00Z",
            "run:h1,agent_message,completed,2026-11-26T01:02:00Z",
        ]
        caps = ["- cap hit 2026-11-25T10:45Z | t3 | MO-70 a | run:d1 | 45.0 min"]
        with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
            d1 = _write_synthetic_dir(
                tmp1,
                base_runs + ["run:cross,t4,1,p,completed,2026-11-25T20:50:00Z,2026-11-25T21:20:00Z,MO-73 x,proj"],
                base_items + ["run:cross,agent_message,completed,2026-11-25T21:05:00Z"],
                caps,
            )
            d2 = _write_synthetic_dir(
                tmp2,
                base_runs + ["run:cross,t4,1,p,failed,2026-11-25T20:50:00Z,2026-11-25T23:50:00Z,MO-73 x,proj"],
                base_items + ["run:cross,agent_message,interrupted,2026-11-25T23:50:00Z"],
                caps,
            )
            r1 = policy_gym.load_replay(d1, "2026-11-25T21:00:00Z")
            r2 = policy_gym.load_replay(d2, "2026-11-25T21:00:00Z")
            self.assertEqual(len(r1["dev"]), 3)
            self.assertEqual(len(r2["dev"]), 3)
            self.assertEqual(len(r1["held"]), 1)
            self.assertEqual(
                policy_gym.pick_dev(r1["dev"], r1["dev_restart"]),
                policy_gym.pick_dev(r2["dev"], r2["dev_restart"]),
            )

    def test_failed_run_stalling_across_wall_cap_clamped_to_wall_deadline(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = _write_synthetic_dir(
                tmp,
                [
                    "run:d1,t1,1,p,interrupted,2026-11-25T10:00:00Z,2026-11-25T10:45:00Z,MO-80 a,proj",
                    "run:d2,t1,2,p,completed,2026-11-25T10:50:00Z,2026-11-25T11:00:00Z,MO-80 a,proj",
                    # Held-out failed run: last event at +10m, stalls until +90m (80m silent tail across 45m wall cap)
                    "run:h1,t2,1,p,failed,2026-11-26T01:00:00Z,2026-11-26T02:30:00Z,MO-81 stall,proj",
                ],
                [
                    "run:d1,run_interrupt_request,completed,2026-11-25T10:45:00Z",
                    "run:h1,agent_message,completed,2026-11-26T01:10:00Z",
                ],
                ["- cap hit 2026-11-25T10:45Z | t3 | MO-80 a | run:d1 | 45.0 min"],
            )
            replay = policy_gym.load_replay(data_dir, "2026-11-25T21:00:00Z")
            incumbent = policy_gym.load_policy(policy_gym.DEFAULT_POLICY)
            # Wall cap at +45m cuts the stall 35 min after last event (+10m), never charging post-wall silence
            self.assertAlmostEqual(
                policy_gym.run_cost(replay["held"][0], incumbent, replay["restart"]),
                35.0,
                places=3,
            )
            worse = _write_json(
                tmp,
                "worse.json",
                {"model_silence_seconds": 2400, "tool_silence_seconds": 2400, "wall_cap_seconds": None},
            )
            rc, out, err = _run_cli(["--candidate", worse, "--data", data_dir, "--gate"])
            self.assertEqual(rc, 1, err)
            self.assertIn("REJECT", out)

            better = _write_json(
                tmp,
                "better.json",
                {"model_silence_seconds": 300, "tool_silence_seconds": 600, "wall_cap_seconds": None},
            )
            rc, out, err = _run_cli(["--candidate", better, "--data", data_dir, "--gate"])
            self.assertEqual(rc, 0, err)
            self.assertIn("ACCEPT", out)

    def test_history_jsonl_rows_dry_run_malformed_and_unwritable(self):
        self.assertEqual(policy_gym.DEFAULT_HISTORY, ROOT / "policy" / "history.jsonl")
        self.assertTrue(policy_gym.DEFAULT_HISTORY.is_file())
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = _write_synthetic_dir(
                tmp,
                [
                    "run:d1,t1,1,p,interrupted,2026-11-25T10:00:00Z,2026-11-25T10:45:00Z,MO-90 a,proj",
                    "run:d2,t1,2,p,completed,2026-11-25T10:55:00Z,2026-11-25T11:00:00Z,MO-90 a,proj",
                    "run:h1,t2,1,p,completed,2026-11-26T01:00:00Z,2026-11-26T01:50:00Z,MO-91 b,proj",
                ],
                ["run:h1,agent_message,completed,2026-11-26T01:02:00Z"],
                ["- cap hit 2026-11-25T10:45Z | t3 | MO-90 a | run:d1 | 45.0 min"],
            )
            good = _write_json(tmp, "good.json", {"model_silence_seconds": 300, "tool_silence_seconds": 1800, "wall_cap_seconds": None})
            bad = _write_json(tmp, "bad.json", {"model_silence_seconds": 60, "tool_silence_seconds": 300, "wall_cap_seconds": None})
            hist = Path(tmp) / "history.jsonl"

            rc, _out, err = _run_cli(["--candidate", good, "--data", data_dir, "--history", str(hist)])
            self.assertEqual(rc, 0, err)
            self.assertFalse(hist.exists())

            hist.write_text("{corrupt json line\n")
            rc, _out, err = _run_cli(["--candidate", good, "--data", data_dir, "--gate", "--history", str(hist)])
            self.assertEqual(rc, 0, err)
            rc, _out, err = _run_cli(["--candidate", bad, "--data", data_dir, "--gate", "--history", str(hist)])
            self.assertEqual(rc, 1, err)

            parsed = []
            for line in hist.read_text().splitlines():
                try:
                    parsed.append(json.loads(line))
                except ValueError:
                    continue
            self.assertEqual(len(parsed), 2)
            req = {"id", "trigger", "expected_outcome", "before_metric", "after_metric", "version", "rollback_id"}
            self.assertTrue(all(req.issubset(r.keys()) for r in parsed))
            self.assertTrue(parsed[0]["accepted"])
            self.assertEqual(parsed[0]["version"], 1)
            self.assertFalse(parsed[1]["accepted"])
            self.assertEqual(parsed[1]["version"], 1)
            self.assertEqual(parsed[1]["rollback_id"], parsed[0]["id"])
            self.assertGreater(parsed[1]["after_metric"], parsed[1]["before_metric"])

            rc, _out, err = _run_cli(["--candidate", good, "--data", data_dir, "--gate", "--history", tmp])
            self.assertEqual(rc, 1)
            self.assertEqual(len(err.strip().splitlines()), 1)
            self.assertNotIn("Traceback", err)

            mixed_hist = Path(tmp) / "mixed_history.jsonl"
            rc, out, err = _run_cli([
                "--candidate", good, "--candidate", bad,
                "--data", data_dir, "--gate", "--history", str(mixed_hist),
            ])
            self.assertEqual(rc, 1, err)
            self.assertIn("ACCEPT", out)
            self.assertIn("REJECT", out)
            mrows = [json.loads(line) for line in mixed_hist.read_text().splitlines() if line.strip()]
            self.assertEqual(len(mrows), 2)
            # Both candidates retain their individual metrics, neither is accepted, version stays at 0
            self.assertLess(mrows[0]["after_metric"], mrows[0]["before_metric"])
            self.assertGreater(mrows[1]["after_metric"], mrows[1]["before_metric"])
            self.assertFalse(mrows[0]["accepted"])
            self.assertFalse(mrows[1]["accepted"])
            self.assertEqual(mrows[0]["version"], 0)
            self.assertEqual(mrows[1]["version"], 0)
            self.assertEqual(mrows[0]["rollback_id"], "turn_cap-v0")
            self.assertEqual(mrows[1]["rollback_id"], "turn_cap-v0")

            # A subsequent winning run must advance to version 1 and point rollback_id to turn_cap-v0, not the refused batch
            rc, _out, err = _run_cli(["--candidate", good, "--data", data_dir, "--gate", "--history", str(mixed_hist)])
            self.assertEqual(rc, 0, err)
            mrows = [json.loads(line) for line in mixed_hist.read_text().splitlines() if line.strip()]
            self.assertEqual(len(mrows), 3)
            self.assertTrue(mrows[2]["accepted"])
            self.assertEqual(mrows[2]["version"], 1)
            self.assertEqual(mrows[2]["rollback_id"], "turn_cap-v0")



def load_tests(loader, standard_tests, pattern):
    from tests import (
        case_ellis_trial,
        case_gym_proof,
        case_hillclimb_scripts,
        case_ladder_outcomes,
        case_ladder_score,
        case_learned_limits_learn_proof,
        case_learned_limits_proof,
        case_learner_deep,
        case_learner_levers,
        case_learner_tick,
        case_rescore,
        case_scorecard_policy,
        case_shadow,
        case_shadow_prompt,
    )
    from tests._support import domain_load_tests

    return domain_load_tests(
        __name__,
        "PolicyLearnerDomainTests",
        [
            case_ellis_trial,
            case_gym_proof,
            case_hillclimb_scripts,
            case_ladder_outcomes,
            case_ladder_score,
            case_learned_limits_learn_proof,
            case_learned_limits_proof,
            case_learner_deep,
            case_learner_levers,
            case_learner_tick,
            case_rescore,
            case_scorecard_policy,
            case_shadow,
            case_shadow_prompt,
        ],
        groups=12,
    )(loader, standard_tests, pattern)


if __name__ == "__main__":
    unittest.main()
