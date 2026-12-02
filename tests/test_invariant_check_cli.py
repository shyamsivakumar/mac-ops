"""CLI proof tests for coordinator/bin/invariant_check."""
import datetime, importlib.machinery, importlib.util, json, os, subprocess, sys, tempfile, time, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / "coordinator/bin/invariant_check"
_ev = lambda ts, event, repo="o/r", ticket=None, pr=None, head=None, data=None: {
    "ts": ts, "event": event, "repo": repo, "ticket": ticket, "pr": pr, "head": head, "data": data or {}}
_run = lambda *args: subprocess.run([sys.executable, str(CHECKER), *args], capture_output=True, text=True)
_strict_json = lambda text: json.loads(text, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))


def _clean(t, repo, tk, pr, h, retry=False):
    rows = [_ev(t, "ticket_opened", repo, ticket=tk), _ev(t + 1, "ticket_started", repo, ticket=tk)]
    if retry:
        rows += [_ev(t + 2, "attempt_ended", repo, ticket=tk, data={"status": "superseded"}), _ev(t + 3, "ticket_started", repo, ticket=tk)]
    return rows + [
        _ev(t + 4, "gate_queued", repo, pr=pr, head=h), _ev(t + 5, "gate_verdict", repo, pr=pr, head=h, data={"verdict": "PASS"}),
        _ev(t + 6, "merged", repo, pr=pr, head=h), _ev(t + 7, "attempt_ended", repo, ticket=tk, data={"status": "completed"}),
        _ev(t + 8, "ticket_closed", repo, ticket=tk, pr=pr, head=h)]


def _load_checker():
    loader = importlib.machinery.SourceFileLoader("invariant_check_cli_test", str(CHECKER))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(mod)
    return mod


class InvariantCheckCliTests(unittest.TestCase):
    def test_clean_attempt_ended_and_individual_invariants(self):
        with tempfile.TemporaryDirectory() as tmp:
            clean_rows = _clean(100, "o/r", 1, 10, "a" * 40, retry=True)
            p = Path(tmp) / "clean.jsonl"
            p.write_text("\n".join(json.dumps(r) for r in clean_rows) + "\n")
            rep = _strict_json(_run("--json", str(p)).stdout)
            self.assertEqual((rep["events"], rep["skipped"], rep["total_violations"]), (len(clean_rows), 0, 0))
            cases = {
                "I0": [_ev(1, "merged_outside_lane", "o/r", pr=1, head="a" * 40)],
                "I1": [_ev(1, "gate_queued", "o/r", pr=2, head="b" * 40),
                       _ev(2, "gate_verdict", "o/r", pr=2, head="b" * 40, data={"verdict": "FAIL"}), _ev(3, "merged", "o/r", pr=2, head="b" * 40)],
                "I2": [_ev(1, "gate_queued", "o/r", pr=3, head="c" * 40), _ev(2, "fix_sent", "o/r", pr=3, head="d" * 40),
                       _ev(3, "gate_verdict", "o/r", pr=3, head="c" * 40, data={"verdict": "PASS"})],
                "I3": [_ev(1, "ticket_started", "o/r", ticket=4), _ev(2, "ticket_abandoned", "o/r", ticket=4), _ev(3, "ticket_started", "o/r", ticket=4)],
                "I4": [_ev(1, "ticket_started", "o/r", ticket=5), _ev(2, "ticket_started", "o/r", ticket=5)],
                "I6": [_ev(1, "ticket_started", "o/r", ticket=6), _ev(2, "ticket_closed", "o/r", ticket=6, pr=60)],
            }
            for code, rows in cases.items():
                cp = Path(tmp) / f"{code}.jsonl"
                cp.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
                out = _strict_json(_run("--json", str(cp)).stdout)
                self.assertEqual({k: v["count"] for k, v in out["invariants"].items() if v["count"]}, {code: 1})

    def test_seeded_exact_counts_and_two_month_dir(self):
        mod = _load_checker()
        for (y, m, d), want in (((2026, 12, 2), ["events-2026-11.jsonl", "events-2026-12.jsonl"]),
                                ((2026, 1, 1), ["events-2025-12.jsonl", "events-2026-01.jsonl"]),
                                ((2026, 3, 31), ["events-2026-02.jsonl", "events-2026-03.jsonl"])):
            ts = datetime.datetime(y, m, d, tzinfo=datetime.timezone.utc).timestamp()
            self.assertEqual([os.path.basename(p) for p in mod.last_two_months("/j", ts)], want)
        base = [r for k in range(1, 5) for r in _clean(k * 100, f"o/r{k % 2}", k, 100 + k, f"{k:040x}", retry=(k % 2 == 0))]
        want = {"I0": 3, "I1": 2, "I2": 4, "I3": 2, "I4": 5, "I6": 3}
        seeded = list(base)
        for i in range(want["I0"]): seeded.append(_ev(1000 + i, "merged_outside_lane", "o/s", pr=200 + i, head=f"a{i:039x}"))
        for i in range(want["I1"]): seeded.append(_ev(2000 + i, "merged", "o/s", pr=300 + i, head=f"b{i:039x}"))
        for i in range(want["I2"]):
            seeded += [_ev(3000 + i * 3, "gate_queued", "o/s", pr=400 + i, head=f"c{i:039x}"), _ev(3001 + i * 3, "fix_sent", "o/s", pr=400 + i, head=f"d{i:039x}"),
                       _ev(3002 + i * 3, "gate_verdict", "o/s", pr=400 + i, head=f"c{i:039x}", data={"verdict": "PASS"})]
        for i in range(want["I3"]):
            seeded += [_ev(4000 + i * 3, "ticket_started", "o/s", ticket=500 + i),
                       _ev(4001 + i * 3, "ticket_closed" if i % 2 == 0 else "ticket_abandoned", "o/s", ticket=500 + i), _ev(4002 + i * 3, "ticket_started", "o/s", ticket=500 + i)]
        for i in range(want["I4"]): seeded += [_ev(5000 + i * 2, "ticket_started", "o/s", ticket=600 + i), _ev(5001 + i * 2, "ticket_started", "o/s", ticket=600 + i)]
        for i in range(want["I6"]): seeded += [_ev(6000 + i * 2, "ticket_started", "o/s", ticket=700 + i), _ev(6001 + i * 2, "ticket_closed", "o/s", ticket=700 + i, pr=700 + i)]
        with tempfile.TemporaryDirectory() as tmp:
            prev_path, cur_path = [Path(p) for p in mod.last_two_months(tmp, time.time())]
            prev_path.write_text("\n".join(json.dumps(r) for r in base) + "\n")
            self.assertEqual(_strict_json(_run("--json", "--dir", tmp).stdout)["total_violations"], 0)
            rev = list(reversed(seeded))
            prev_path.write_text("\n".join(json.dumps(r) for r in rev[:len(rev) // 2]) + "\n")
            cur_path.write_text("\n".join(json.dumps(r) for r in rev[len(rev) // 2:]) + "\n")
            res = _run("--json", "--dir", tmp)
            self.assertEqual(res.returncode, 0, res.stderr)
            rep = _strict_json(res.stdout)
            self.assertEqual(({k: v["count"] for k, v in rep["invariants"].items()}, rep["total_violations"]), (want, sum(want.values())))
            self.assertTrue(all(len(v["examples"]) <= 2 for v in rep["invariants"].values()))
            txt = _run("--dir", tmp)
            self.assertEqual((txt.returncode, txt.stdout.count("e.g.")), (0, 12))

    def test_unreadable_and_deeply_nested_lines_skipped_readonly(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "mixed.jsonl"
            p.write_bytes(
                b'{broken\n\xff\xfe\n[]\n{"ts":11,"repo":"o/r"}\n{"ts":1e999,"event":"merged_outside_lane","repo":"o/r","pr":2}\n'
                + b'{"ts":NaN,"event":"merged_outside_lane","repo":"o/r","pr":3}\n{"ts":12,"event":"gate_queued","repo":"o/r","pr":[12],"head":"abcd"}\n'
                + b'{"ts":13,"repo":"bad\\ud800","event":"merged_outside_lane"}\n'
                + ('{"ts":' + "9" * 400 + ' ,"event":"merged_outside_lane","repo":"o/r","pr":4}\n').replace(" ,", ",").encode()
                + ("[" * 2000 + "]" * 2000 + "\n").encode()
                + (json.dumps(_ev(14, "merged_outside_lane", "o/r", pr=1, head="a" * 40)) + "\n").encode())
            before = sorted(os.listdir(tmp))
            res, txt = _run("--json", str(p)), _run(str(p))
            self.assertEqual((res.returncode, res.stderr, txt.returncode, txt.stderr), (0, "", 0, ""))
            rep = _strict_json(res.stdout)
            self.assertEqual((rep["events"], rep["skipped"], rep["invariants"]["I0"]["count"]), (1, 10, 1))
            self.assertEqual(("skipped: 10" in txt.stdout, "o/r pr#1" in txt.stdout, sorted(os.listdir(tmp))), (True, True, before))

    def test_missing_dir_partial_failure_and_replay_zeroes(self):
        sys.path.insert(0, str(ROOT / "evidence/MO-1404"))
        import replay
        with tempfile.TemporaryDirectory() as tmp:
            bad_dir = _run("--json", "--dir", str(Path(tmp) / "no-such-dir"))
            self.assertEqual((bad_dir.returncode, "cannot read" in bad_dir.stderr, "Traceback" in bad_dir.stderr), (1, True, False))
            self.assertEqual(_strict_json(bad_dir.stdout)["events"], 0)
            good, missing = Path(tmp) / "good.jsonl", Path(tmp) / "missing.jsonl"
            good.write_text(json.dumps(_ev(10, "merged_outside_lane", "o/r", pr=7)) + "\n")
            partial = _run("--json", str(good), str(missing))
            self.assertEqual((partial.returncode, "cannot read" in partial.stderr, "Traceback" in partial.stderr), (1, True, False))
            self.assertEqual(_strict_json(partial.stdout)["invariants"]["I0"]["count"], 1)
            rows = [_ev(10, "ticket_started", "o/r", ticket=9), _ev(20, "ticket_started", "o/r", ticket=9),
                    _ev(700, "ticket_started", "o/r", ticket=9), _ev(710, "gate_queued", "o/r", pr=90, head="e" * 40),
                    _ev(720, "gate_verdict", "o/r", pr=90, head="e" * 40, data={"verdict": "PASS"}),
                    _ev(730, "merged_outside_lane", "o/r", pr=90, head="e" * 40), _ev(740, "ticket_closed", "o/r", ticket=9, pr=90, head="e" * 40)]
            rep_path = Path(tmp) / "replayed.jsonl"
            rep_path.write_text("\n".join(json.dumps(r) for r in replay.replay(rows)) + "\n")
            rep_out = _strict_json(_run("--json", str(rep_path)).stdout)
            self.assertEqual((rep_out["invariants"]["I0"]["count"], rep_out["invariants"]["I4"]["count"], rep_out["invariants"]["I6"]["count"]), (0, 0, 0))


if __name__ == "__main__":
    unittest.main()
