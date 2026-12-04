"""Spec and CLI proof tests for coordinator/bin/ticket_spec.py and coordinator/bin/invariant_check."""
import collections, datetime, importlib.machinery, importlib.util, json, os, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / "coordinator/bin/invariant_check"
sys.path.insert(0, str(ROOT / "coordinator/bin"))
import ticket_spec  # noqa: E402


def _ev(ts, event, repo="o/r", ticket=None, pr=None, head=None, data=None):
    return {"ts": ts, "event": event, "repo": repo, "ticket": ticket, "pr": pr, "head": head, "data": data or {}}


def _clean(t, repo, tk, pr, h, retry=False):
    rows = [_ev(t, "ticket_opened", repo, ticket=tk), _ev(t + 1, "ticket_started", repo, ticket=tk)]
    if retry:
        rows += [_ev(t + 2, "attempt_ended", repo, ticket=tk, data={"status": "superseded"}), _ev(t + 3, "ticket_started", repo, ticket=tk)]
    return rows + [_ev(t + 4, "gate_queued", repo, pr=pr, head=h), _ev(t + 5, "gate_verdict", repo, pr=pr, head=h, data={"verdict": "PASS"}),
                   _ev(t + 6, "merged", repo, pr=pr, head=h), _ev(t + 7, "attempt_ended", repo, ticket=tk, data={"status": "completed"}),
                   _ev(t + 8, "ticket_closed", repo, ticket=tk, pr=pr, head=h)]


def _load_checker():
    loader = importlib.machinery.SourceFileLoader("invariant_check_proof", str(CHECKER))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class TicketSpecProofTests(unittest.TestCase):
    def test_clean_attempt_ended_purity_and_edge_cases(self):
        self.assertEqual(set(ticket_spec.INVARIANTS), {"I0", "I1", "I2", "I3", "I4", "I6"})
        self.assertIn("attempt_ended", ticket_spec.TRANSITIONS["ticket"])
        trace = _clean(100, "o/r", 1, 10, "a" * 40, retry=True) + [
            _ev(200, "gate_verdict", "o/r", pr=12, head="b" * 40, data={"verdict": "PASS"}),
            _ev(201, "merged", "o/r", pr="12", head="b" * 40, data={"via": "outside_lane"}),
            _ev(202, "merged", "o/r", pr=12, head="b" * 40), _ev(203, "ticket_closed", "o/r", ticket=2, pr=12, head="b" * 40)]
        snap = json.dumps(trace)
        self.assertEqual(ticket_spec.check(trace), [])
        self.assertEqual(json.dumps(trace), snap)
        bad = [{"ts": 10**400, "event": "merged_outside_lane", "repo": "o/r", "pr": 1},
               {"ts": float("inf"), "event": "merged_outside_lane", "repo": "o/r", "pr": 2},
               {"ts": 1, "event": "gate_queued", "repo": "o/r", "pr": [12], "head": "a" * 40}]
        self.assertEqual(ticket_spec.check(bad), [])

    def test_each_invariant_fires_individually(self):
        cases = {
            "I0": [_ev(1, "merged_outside_lane", "o/r", pr=1, head="a" * 40)],
            "I1": [_ev(1, "gate_queued", "o/r", pr=2, head="b" * 40), _ev(2, "gate_verdict", "o/r", pr=2, head="b" * 40, data={"verdict": "FAIL"}),
                   _ev(3, "merged", "o/r", pr=2, head="b" * 40)],
            "I2": [_ev(1, "gate_queued", "o/r", pr=3, head="c" * 40), _ev(2, "fix_sent", "o/r", pr="3", head="d" * 40),
                   _ev(3, "gate_verdict", "o/r", pr=3, head="c" * 40, data={"verdict": "PASS"})],
            "I3": [_ev(1, "ticket_started", "o/r", ticket=4), _ev(2, "ticket_abandoned", "o/r", ticket=4), _ev(3, "ticket_started", "o/r", ticket=4)],
            "I4": [_ev(1, "ticket_started", "o/r", ticket=5), _ev(2, "ticket_started", "o/r", ticket=5)],
            "I6": [_ev(1, "ticket_started", "o/r", ticket=6), _ev(2, "ticket_closed", "o/r", ticket=6, pr=60)]}
        for code, trace in cases.items():
            self.assertEqual([v["invariant"] for v in ticket_spec.check(trace)], [code])

    def test_seeded_violations_exact_counts(self):
        base = [r for k in range(1, 5) for r in _clean(k * 100, f"o/r{k % 2}", k, 100 + k, f"{k:040x}", retry=(k % 2 == 0))]
        self.assertEqual(ticket_spec.check(base), [])
        want = {"I0": 3, "I1": 2, "I2": 4, "I3": 2, "I4": 5, "I6": 3}
        seeded = list(base)
        for i in range(want["I0"]): seeded.append(_ev(1000 + i, "merged_outside_lane", "o/s", pr=200 + i))
        for i in range(want["I1"]): seeded.append(_ev(2000 + i, "merged", "o/s", pr=300 + i, head=f"b{i:039x}"))
        for i in range(want["I2"]):
            seeded += [_ev(3000 + i * 3, "gate_queued", "o/s", pr=400 + i, head=f"c{i:039x}"), _ev(3001 + i * 3, "fix_sent", "o/s", pr=400 + i, head=f"d{i:039x}"),
                       _ev(3002 + i * 3, "gate_verdict", "o/s", pr=400 + i, head=f"c{i:039x}", data={"verdict": "PASS"})]
        for i in range(want["I3"]):
            seeded += [_ev(4000 + i * 3, "ticket_started", "o/s", ticket=500 + i),
                       _ev(4001 + i * 3, "ticket_closed" if i % 2 == 0 else "ticket_abandoned", "o/s", ticket=500 + i),
                       _ev(4002 + i * 3, "ticket_started", "o/s", ticket=500 + i)]
        for i in range(want["I4"]): seeded += [_ev(5000 + i * 2, "ticket_started", "o/s", ticket=600 + i), _ev(5001 + i * 2, "ticket_started", "o/s", ticket=600 + i)]
        for i in range(want["I6"]): seeded += [_ev(6000 + i * 2, "ticket_started", "o/s", ticket=700 + i), _ev(6001 + i * 2, "ticket_closed", "o/s", ticket=700 + i, pr=700 + i)]
        self.assertEqual(dict(collections.Counter(v["invariant"] for v in ticket_spec.check(list(reversed(seeded))))), want)


class InvariantCheckCliProofTests(unittest.TestCase):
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
