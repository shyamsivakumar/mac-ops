"""Proof tests for coordinator/bin/ticket_spec.py and coordinator/bin/invariant_check."""
import collections
import datetime
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "coordinator/bin"
CHECKER = BIN / "invariant_check"
sys.path.insert(0, str(BIN))
import ticket_spec  # noqa: E402


def _load_checker():
    loader = importlib.machinery.SourceFileLoader("invariant_check_mod", str(CHECKER))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _ev(ts, event, repo="o/r", ticket=None, pr=None, head=None, data=None):
    return {"ts": ts, "event": event, "repo": repo, "ticket": ticket,
            "pr": pr, "head": head, "data": data or {}}


def _clean_lifecycle(base_ts, repo, tk, pr, head, with_retry=False):
    rows = [_ev(base_ts, "ticket_opened", repo, ticket=tk),
            _ev(base_ts + 1, "ticket_started", repo, ticket=tk)]
    t = base_ts + 2
    if with_retry:
        rows.append(_ev(t, "attempt_ended", repo, ticket=tk, data={"status": "superseded"}))
        rows.append(_ev(t + 1, "ticket_started", repo, ticket=tk))
        t += 2
    rows += [
        _ev(t, "gate_queued", repo, pr=pr, head=head),
        _ev(t + 1, "gate_verdict", repo, pr=pr, head=head, data={"verdict": "PASS"}),
        _ev(t + 2, "merged", repo, pr=pr, head=head),
        _ev(t + 3, "attempt_ended", repo, ticket=tk, data={"status": "completed"}),
        _ev(t + 4, "ticket_closed", repo, ticket=tk, pr=pr, head=head),
    ]
    return rows


class TicketSpecUnitTests(unittest.TestCase):
    def test_spec_data_and_purity(self):
        self.assertIn("ticket", ticket_spec.STATES)
        self.assertIn("pr", ticket_spec.STATES)
        self.assertIn("attempt_ended", ticket_spec.TRANSITIONS["ticket"])
        self.assertEqual(set(ticket_spec.INVARIANTS), {"I0", "I1", "I2", "I3", "I4", "I6"})
        trace = _clean_lifecycle(100, "o/r", 1, 10, "a" * 40, with_retry=True)
        snapshot = json.dumps(trace)
        self.assertEqual(ticket_spec.check(trace), [])
        self.assertEqual(json.dumps(trace), snapshot)

    def test_clean_traces_and_attempt_ended_between_starts(self):
        trace = _clean_lifecycle(100, "o/r", 1, 10, "a" * 40, with_retry=True)
        # Out-of-order input and merged via outside_lane after PASS verdict are also clean.
        trace += [
            _ev(202, "merged", "o/r", pr=11, head="b" * 40, data={"via": "outside_lane"}),
            _ev(200, "gate_queued", "o/r", pr=11, head="b" * 40),
            _ev(201, "gate_verdict", "o/r", pr=11, head="b" * 40, data={"verdict": "PASS"}),
            _ev(201.5, "gate_queued", "o/r", pr=11, head="b" * 40),
            _ev(203, "ticket_closed", "o/r", ticket=2, pr=11, head="b" * 40),
        ]
        self.assertEqual(ticket_spec.check(trace), [])

    def test_each_invariant_fires_on_violation(self):
        cases = {
            "I0": [_ev(1, "merged_outside_lane", "o/r", pr=1, head="a" * 40)],
            "I1": [_ev(1, "gate_queued", "o/r", pr=2, head="b" * 40),
                   _ev(2, "gate_verdict", "o/r", pr=2, head="b" * 40, data={"verdict": "FAIL"}),
                   _ev(3, "merged", "o/r", pr=2, head="b" * 40)],
            "I2": [_ev(1, "gate_queued", "o/r", pr=3, head="c" * 40),
                   _ev(2, "fix_sent", "o/r", pr=3, head="d" * 40),
                   _ev(3, "gate_verdict", "o/r", pr=3, head="c" * 40, data={"verdict": "PASS"})],
            "I3": [_ev(1, "ticket_started", "o/r", ticket=4),
                   _ev(2, "ticket_abandoned", "o/r", ticket=4),
                   _ev(3, "ticket_started", "o/r", ticket=4)],
            "I4": [_ev(1, "ticket_started", "o/r", ticket=5),
                   _ev(2, "ticket_started", "o/r", ticket=5)],
            "I6": [_ev(1, "ticket_started", "o/r", ticket=6),
                   _ev(2, "ticket_closed", "o/r", ticket=6, pr=60)],
        }
        for code, trace in cases.items():
            found = [v["invariant"] for v in ticket_spec.check(trace)]
            self.assertEqual(found, [code], f"expected only {code}, got {found}")

    def test_seeded_violations_exact_counts(self):
        clean = []
        for idx in range(1, 6):
            clean += _clean_lifecycle(idx * 100, f"o/r{idx % 2}", idx, 100 + idx, f"{idx:040x}", with_retry=(idx % 2 == 0))
        self.assertEqual(ticket_spec.check(clean), [])

        expected = {"I0": 3, "I1": 2, "I2": 4, "I3": 2, "I4": 5, "I6": 3}
        seeded = list(clean)
        ts = 10000
        for i in range(expected["I0"]):
            seeded.append(_ev(ts + i, "merged_outside_lane", "o/seed", pr=200 + i, head=f"a{i:039x}"))
        ts += 100
        for i in range(expected["I1"]):
            seeded.append(_ev(ts + i * 2, "gate_queued", "o/seed", pr=300 + i, head=f"b{i:039x}"))
            seeded.append(_ev(ts + i * 2 + 1, "merged", "o/seed", pr=300 + i, head=f"b{i:039x}"))
        ts += 100
        for i in range(expected["I2"]):
            old_h, new_h = f"c{i:039x}", f"d{i:039x}"
            seeded += [_ev(ts + i * 3, "gate_queued", "o/seed", pr=400 + i, head=old_h),
                       _ev(ts + i * 3 + 1, "fix_sent", "o/seed", pr=400 + i, head=new_h),
                       _ev(ts + i * 3 + 2, "gate_verdict", "o/seed", pr=400 + i, head=old_h, data={"verdict": "PASS"})]
        ts += 100
        for i in range(expected["I3"]):
            end_ev = "ticket_closed" if i % 2 == 0 else "ticket_abandoned"
            seeded += [_ev(ts + i * 3, "ticket_started", "o/seed", ticket=500 + i),
                       _ev(ts + i * 3 + 1, end_ev, "o/seed", ticket=500 + i),
                       _ev(ts + i * 3 + 2, "ticket_started", "o/seed", ticket=500 + i)]
        ts += 100
        for i in range(expected["I4"]):
            seeded += [_ev(ts + i * 2, "ticket_started", "o/seed", ticket=600 + i),
                       _ev(ts + i * 2 + 1, "ticket_started", "o/seed", ticket=600 + i)]
        ts += 100
        for i in range(expected["I6"]):
            seeded += [_ev(ts + i * 2, "ticket_started", "o/seed", ticket=700 + i),
                       _ev(ts + i * 2 + 1, "ticket_closed", "o/seed", ticket=700 + i, pr=700 + i)]

        counts = collections.Counter(v["invariant"] for v in ticket_spec.check(list(reversed(seeded))))
        self.assertEqual(dict(counts), expected)

    def test_post_attempt_end_replay_clears_i0_and_i4(self):
        sys.path.insert(0, str(ROOT / "evidence/MO-1404"))
        import replay
        rows = [
            _ev(10, "ticket_started", "o/r", ticket=9),
            _ev(20, "ticket_started", "o/r", ticket=9),
            _ev(700, "ticket_started", "o/r", ticket=9),
            _ev(710, "gate_queued", "o/r", pr=90, head="e" * 40),
            _ev(720, "gate_verdict", "o/r", pr=90, head="e" * 40, data={"verdict": "PASS"}),
            _ev(730, "merged_outside_lane", "o/r", pr=90, head="e" * 40),
            _ev(740, "ticket_closed", "o/r", ticket=9, pr=90, head="e" * 40),
        ]
        before = collections.Counter(v["invariant"] for v in ticket_spec.check(rows))
        self.assertEqual(before["I0"], 1)
        self.assertEqual(before["I4"], 2)
        after = collections.Counter(v["invariant"] for v in ticket_spec.check(replay.replay(rows)))
        self.assertEqual(after["I0"], 0)
        self.assertEqual(after["I4"], 0)
        self.assertEqual(after["I6"], 0)

    def test_pr_normalization_pass_before_queue_and_repeat_merge(self):
        # Int and string PR ids share one history across verdict, merge, close, and stale-head checks.
        clean_mixed_pr = [
            _ev(1, "gate_verdict", "o/r", pr=12, head="a" * 40, data={"verdict": "PASS"}),
            _ev(2, "merged", "o/r", pr="12", head="a" * 40),
            _ev(3, "merged", "o/r", pr=12, head="a" * 40),
            _ev(4, "ticket_closed", "o/r", ticket=12, pr=12, head="a" * 40),
        ]
        self.assertIn(None, ticket_spec.TRANSITIONS["pr"]["gate_verdict:PASS"][0])
        self.assertEqual(ticket_spec.check(clean_mixed_pr), [])
        stale_mixed_pr = [
            _ev(1, "gate_queued", "o/r", pr=13, head="a" * 40),
            _ev(2, "fix_sent", "o/r", pr="13", head="b" * 40),
            _ev(3, "gate_verdict", "o/r", pr=13, head="a" * 40, data={"verdict": "PASS"}),
        ]
        self.assertEqual([v["invariant"] for v in ticket_spec.check(stale_mixed_pr)], ["I2"])
        # Unapproved repeated merge still flags I1 rather than marking the head merged.
        unapproved = [_ev(1, "merged", "o/r", pr=14, head="c" * 40),
                      _ev(2, "merged", "o/r", pr=14, head="c" * 40)]
        self.assertEqual([v["invariant"] for v in ticket_spec.check(unapproved)], ["I1", "I1"])

    def test_malformed_shapes_and_huge_or_nonfinite_timestamps_never_crash(self):
        bad_rows = [
            {"ts": 10**400, "event": "merged_outside_lane", "repo": "o/r", "pr": 1},
            {"ts": float("inf"), "event": "merged_outside_lane", "repo": "o/r", "pr": 2},
            {"ts": 1, "event": "gate_queued", "repo": "o/r", "pr": [12], "head": "a" * 40},
            {"ts": 2, "event": "ticket_started", "repo": ["o/r"], "ticket": 1},
        ]
        self.assertEqual(ticket_spec.check(bad_rows), [])


class InvariantCheckCliTests(unittest.TestCase):
    def test_last_two_months_calendar_boundaries(self):
        mod = _load_checker()
        dec2 = datetime.datetime(2026, 12, 2, tzinfo=datetime.timezone.utc).timestamp()
        jan1 = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc).timestamp()
        mar31 = datetime.datetime(2026, 3, 31, tzinfo=datetime.timezone.utc).timestamp()
        self.assertEqual([os.path.basename(p) for p in mod.last_two_months("/j", dec2)],
                         ["events-2026-11.jsonl", "events-2026-12.jsonl"])
        self.assertEqual([os.path.basename(p) for p in mod.last_two_months("/j", jan1)],
                         ["events-2025-12.jsonl", "events-2026-01.jsonl"])
        self.assertEqual([os.path.basename(p) for p in mod.last_two_months("/j", mar31)],
                         ["events-2026-02.jsonl", "events-2026-03.jsonl"])

    def test_unreadable_lines_counted_and_skipped_multi_file_and_readonly(self):
        with tempfile.TemporaryDirectory() as tmp:
            p1, p2 = Path(tmp) / "events-2026-11.jsonl", Path(tmp) / "events-2026-12.jsonl"
            p1.write_bytes(
                (json.dumps(_ev(100, "ticket_started", "o/r", ticket=1)) + "\n").encode()
                + b"{broken json\n"
                + b"\xff\xfe\n"
                + b"[]\n"
                + (json.dumps({"ts": 101, "repo": "o/r"}) + "\n").encode()
                + b'{"ts": 1e999, "event": "merged_outside_lane", "repo": "o/r", "pr": 99}\n'
                + ('{"ts": ' + "9" * 400 + ', "event": "merged_outside_lane", "repo": "o/r", "pr": 98}\n').encode()
                + b'{"ts": 102, "event": "gate_queued", "repo": "o/r", "pr": [12], "head": "abcd"}\n'
            )
            p2.write_text(
                "\n".join(json.dumps(r) for r in [
                    _ev(200, "ticket_started", "o/r", ticket=1),
                    _ev(201, "merged_outside_lane", "o/r", pr=1, head="a" * 40),
                    _ev(202, "merged_outside_lane", "o/r", pr=2, head="b" * 40),
                    _ev(203, "merged_outside_lane", "o/r", pr=3, head="c" * 40),
                ]) + "\n"
            )
            before_files = sorted(os.listdir(tmp))
            res = subprocess.run([sys.executable, str(CHECKER), "--json", str(p1), str(p2)],
                                 capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, res.stderr)
            report = json.loads(res.stdout, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
            self.assertEqual(report["events"], 5)
            self.assertEqual(report["skipped"], 7)
            self.assertEqual(report["invariants"]["I0"]["count"], 3)
            self.assertEqual(len(report["invariants"]["I0"]["examples"]), 2)
            self.assertEqual(report["invariants"]["I4"]["count"], 1)
            # Text mode also succeeds and prints two examples max.
            txt = subprocess.run([sys.executable, str(CHECKER), str(p1), str(p2)],
                                 capture_output=True, text=True, check=False)
            self.assertEqual(txt.returncode, 0)
            self.assertIn("skipped: 7", txt.stdout)
            self.assertEqual(txt.stdout.count("e.g."), 3)
            # Read-only guarantee: no marker/lock files created in journal dir.
            self.assertEqual(sorted(os.listdir(tmp)), before_files)

    def test_partial_failure_missing_file_reports_error_and_checks_readable(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "good.jsonl"
            good.write_text(json.dumps(_ev(10, "merged_outside_lane", "o/r", pr=7)) + "\n")
            missing = Path(tmp) / "missing.jsonl"
            res = subprocess.run([sys.executable, str(CHECKER), "--json", str(good), str(missing)],
                                 capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 1)
            self.assertIn("cannot read", res.stderr)
            self.assertNotIn("Traceback", res.stderr)
            report = json.loads(res.stdout)
            self.assertEqual(report["invariants"]["I0"]["count"], 1)


if __name__ == "__main__":
    unittest.main()
