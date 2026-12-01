import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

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


class PolicyGymProofTest(unittest.TestCase):
    def test_policy_file_matches_incumbent_constants(self):
        policy_path = ROOT / "policy" / "turn_cap.json"
        raw = json.loads(policy_path.read_text())
        self.assertEqual(
            policy_gym.load_policy(policy_path),
            (None, None, 2700.0),
        )
        self.assertEqual(raw["warn_seconds"], 600)
        self.assertEqual(raw["resume_gap_seconds"], 60)
        turn_cap_src = (ROOT / "coordinator" / "overnight" / "turn_cap.py").read_text()
        self.assertIn("CAP_SECONDS = 2700", turn_cap_src)
        self.assertIn("WARN_SECONDS = 600", turn_cap_src)
        self.assertIn("RESUME_GAP_SECONDS = 60", turn_cap_src)

    def test_prototype_replay_reproduces_numbers_and_rejects_silence_only(self):
        if not policy_gym.DEFAULT_DATA.is_file():
            self.skipTest(f"local replay archive absent in isolated HOME: {policy_gym.DEFAULT_DATA}")
        replay = policy_gym.load_replay(policy_gym.DEFAULT_DATA)
        dev, held, restart = replay["dev"], replay["held"], replay["restart"]
        self.assertEqual(len(dev), 4602)
        self.assertEqual(len(held), 1610)
        self.assertAlmostEqual(restart, 4.1, places=1)

        incumbent = policy_gym.load_policy(policy_gym.DEFAULT_POLICY)
        self.assertAlmostEqual(policy_gym.hours_lost(dev, incumbent, restart), 66.6, places=1)
        self.assertAlmostEqual(policy_gym.hours_lost(held, incumbent, restart), 19.3, places=1)

        best_dev = policy_gym.pick_dev(dev, restart)
        self.assertEqual(best_dev, (300, 1800, None))
        self.assertAlmostEqual(policy_gym.hours_lost(dev, best_dev, restart), 26.0, places=1)
        self.assertAlmostEqual(policy_gym.hours_lost(held, best_dev, restart), 14.1, places=1)

        rc, out, err = _run_cli(["--pick-dev", "--gate"])
        self.assertEqual(rc, 0, err)
        self.assertIn("19.3 h lost", out)
        self.assertIn("14.1 h lost", out)
        self.assertIn("ACCEPT", out)

        naive_pick = min(
            policy_gym.DEV_GRID,
            key=lambda pol: sum(_naive_silence_minutes(c, pol) for c in held),
        )
        self.assertEqual(naive_pick, (60, 300, None))
        self.assertAlmostEqual(policy_gym.hours_lost(held, naive_pick, restart), 29.1, places=1)

        with tempfile.TemporaryDirectory() as tmp:
            cand_path = _write_json(
                tmp,
                "silence_only.json",
                {
                    "model_silence_seconds": naive_pick[0],
                    "tool_silence_seconds": naive_pick[1],
                    "wall_cap_seconds": naive_pick[2],
                },
            )
            rc, out, err = _run_cli(["--candidate", cand_path, "--gate"])
            self.assertEqual(rc, 1)
            self.assertEqual(err, "")
            self.assertIn("19.3 h lost", out)
            self.assertIn("29.1 h lost", out)
            self.assertIn("REJECT", out)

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

    def test_failure_bad_policy_and_missing_args(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = _write_synthetic_dir(
                tmp,
                [
                    "run:1,t1,1,p,completed,2026-11-26T01:00:00Z,2026-11-26T01:10:00Z,MO-1 build,proj",
                ],
                [],
                [],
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
                    "run:1,t1,1,p,completed,2026-11-26T02:00:00Z,2026-11-26T02:10:00Z,MO-10 a,proj",
                    "run:2,t2,1,p,completed,2026-11-26T10:00:00Z,2026-11-26T10:10:00Z,MO-11 b,proj",
                ],
                [],
                [],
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
                    # Dev day (2026-11-25 TRT): a capped run followed 6 min later by resume -> restart = 6.0 min
                    "run:d1,t1,1,p,interrupted,2026-11-25T10:00:00Z,2026-11-25T10:50:00Z,MO-20 work,proj",
                    "run:d2,t1,2,p,completed,2026-11-25T10:51:00Z,2026-11-25T11:00:00Z,MO-20 work,proj",
                    # Held day (2026-11-26 TRT):
                    # h1: healthy 50-min run (45m wall cap kills it -> 6 min lost; progress cut loses 0)
                    "run:h1,t2,1,p,completed,2026-11-26T01:00:00Z,2026-11-26T01:50:00Z,MO-21 long,proj",
                    # h2: hung 30-min mid-model-wait interrupted by run_interrupt_request at 02:30 (t1 is 02:45)
                    "run:h2,t3,1,p,interrupted,2026-11-26T02:00:00Z,2026-11-26T02:45:00Z,MO-22 hung,proj",
                    # h3: healthy run with a 400s tool call (tool_silence=600 spares it; model_silence=300 spares it because it is a tool)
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


if __name__ == "__main__":
    unittest.main()
