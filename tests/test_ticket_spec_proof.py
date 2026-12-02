"""Spec proof tests for coordinator/bin/ticket_spec.py."""
import collections, json, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "coordinator/bin"))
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

if __name__ == "__main__":
    unittest.main()
