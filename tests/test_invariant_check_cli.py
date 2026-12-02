"""CLI tests for coordinator/bin/invariant_check."""
import datetime, importlib.machinery, importlib.util, json, os, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / "coordinator/bin/invariant_check"


def _ev(ts, event, repo="o/r", ticket=None, pr=None, head=None, data=None):
    return {"ts": ts, "event": event, "repo": repo, "ticket": ticket, "pr": pr, "head": head, "data": data or {}}


def _load_checker():
    loader = importlib.machinery.SourceFileLoader("invariant_check_cli", str(CHECKER))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class InvariantCheckCliTests(unittest.TestCase):
    def test_two_month_utc_boundaries(self):
        mod = _load_checker()
        cases = (((2026, 12, 2), ["events-2026-11.jsonl", "events-2026-12.jsonl"]),
                 ((2026, 1, 1), ["events-2025-12.jsonl", "events-2026-01.jsonl"]),
                 ((2026, 3, 31), ["events-2026-02.jsonl", "events-2026-03.jsonl"]))
        for (y, m, d), want in cases:
            ts = datetime.datetime(y, m, d, tzinfo=datetime.timezone.utc).timestamp()
            self.assertEqual([os.path.basename(p) for p in mod.last_two_months("/j", ts)], want)

    def test_unreadable_lines_skipped_strict_json_and_readonly(self):
        with tempfile.TemporaryDirectory() as tmp:
            p1, p2 = Path(tmp) / "events-2026-11.jsonl", Path(tmp) / "events-2026-12.jsonl"
            p1.write_bytes(
                (json.dumps(_ev(100, "ticket_started", "o/r", ticket=1)) + "\n").encode()
                + b'{broken\n\xff\xfe\n[]\n{"ts":101,"repo":"o/r"}\n'
                + b'{"ts":1e999,"event":"merged_outside_lane","repo":"o/r","pr":9}\n'
                + ('{"ts":' + "9" * 400 + ',"event":"merged_outside_lane","repo":"o/r","pr":8}\n').encode()
                + b'{"ts":102,"event":"gate_queued","repo":"o/r","pr":[12],"head":"abcd"}\n')
            p2.write_text("\n".join(json.dumps(r) for r in [
                _ev(200, "ticket_started", "o/r", ticket=1),
                _ev(201, "merged_outside_lane", "o/r", pr=1, head="a" * 40),
                _ev(202, "merged_outside_lane", "o/r", pr=2, head="b" * 40),
                _ev(203, "merged_outside_lane", "o/r", pr=3, head="c" * 40)]) + "\n")
            before = sorted(os.listdir(tmp))
            res = subprocess.run([sys.executable, str(CHECKER), "--json", str(p1), str(p2)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            rep = json.loads(res.stdout, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
            self.assertEqual((rep["events"], rep["skipped"], rep["invariants"]["I0"]["count"], rep["invariants"]["I4"]["count"]), (5, 7, 3, 1))
            self.assertEqual(len(rep["invariants"]["I0"]["examples"]), 2)
            txt = subprocess.run([sys.executable, str(CHECKER), str(p1), str(p2)], capture_output=True, text=True)
            self.assertEqual((txt.returncode, "skipped: 7" in txt.stdout, txt.stdout.count("e.g.")), (0, True, 3))
            self.assertEqual(sorted(os.listdir(tmp)), before)

    def test_partial_failure_missing_file_and_replay_zeroes(self):
        sys.path.insert(0, str(ROOT / "evidence/MO-1404"))
        import replay
        with tempfile.TemporaryDirectory() as tmp:
            good, missing = Path(tmp) / "good.jsonl", Path(tmp) / "missing.jsonl"
            good.write_text(json.dumps(_ev(10, "merged_outside_lane", "o/r", pr=7)) + "\n")
            res = subprocess.run([sys.executable, str(CHECKER), "--json", str(good), str(missing)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 1)
            self.assertIn("cannot read", res.stderr)
            self.assertNotIn("Traceback", res.stderr)
            self.assertEqual(json.loads(res.stdout)["invariants"]["I0"]["count"], 1)
            rep_path = Path(tmp) / "replayed.jsonl"
            rows = [_ev(10, "ticket_started", "o/r", ticket=9), _ev(20, "ticket_started", "o/r", ticket=9),
                    _ev(700, "ticket_started", "o/r", ticket=9), _ev(710, "gate_queued", "o/r", pr=90, head="e" * 40),
                    _ev(720, "gate_verdict", "o/r", pr=90, head="e" * 40, data={"verdict": "PASS"}),
                    _ev(730, "merged_outside_lane", "o/r", pr=90, head="e" * 40),
                    _ev(740, "ticket_closed", "o/r", ticket=9, pr=90, head="e" * 40)]
            rep_path.write_text("\n".join(json.dumps(r) for r in replay.replay(rows)) + "\n")
            out = json.loads(subprocess.check_output([sys.executable, str(CHECKER), "--json", str(rep_path)], text=True))
            self.assertEqual((out["invariants"]["I0"]["count"], out["invariants"]["I4"]["count"], out["invariants"]["I6"]["count"]), (0, 0, 0))


if __name__ == "__main__":
    unittest.main()
