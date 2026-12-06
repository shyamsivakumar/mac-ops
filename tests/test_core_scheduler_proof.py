from __future__ import annotations

import ast
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from coordinator.bin import core_scheduler
from scripts import mac_ops_fast_check, part_map_check

ROOT = Path(__file__).resolve().parents[1]
BIN_DIR = str(ROOT / "coordinator/bin")
if BIN_DIR not in sys.path:
    sys.path.insert(0, BIN_DIR)

import quota


class CoreSchedulerPurityAndRegistrationProof(unittest.TestCase):
    def test_tier0_purity_stdlib_only_no_local_imports(self) -> None:
        source = (ROOT / "coordinator/bin/core_scheduler.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "Tier-0 module must not use relative imports")
                if node.module:
                    imported.add(node.module.split(".")[0])
        forbidden = {
            "subprocess", "urllib", "http", "socket",
            "core_store", "core_policy", "quota", "models", "route", "coordq", "journal", "tickets_config", "pr_refs",
        }
        self.assertFalse(imported & forbidden, f"forbidden imports: {sorted(imported & forbidden)}")
        coordinator_stems = {p.stem for p in (ROOT / "coordinator").rglob("*") if p.is_file()}
        self.assertFalse(imported & coordinator_stems, f"coordinator imports: {sorted(imported & coordinator_stems)}")
        for name in sorted(imported):
            if name == "__future__":
                continue
            spec = importlib.util.find_spec(name)
            self.assertIsNotNone(spec, f"cannot locate imported module {name}")
            if spec and spec.origin and spec.origin not in ("built-in", "frozen"):
                origin = str(Path(spec.origin).resolve())
                self.assertFalse(origin.startswith(str(ROOT.resolve())), f"repo-local import not allowed: {name}")
                self.assertNotIn("site-packages", origin, f"third-party import not allowed: {name}")

    def test_script_mode_import_and_registrations(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONPATH"] = str(ROOT / "coordinator/bin")
        probe = (
            "import core_scheduler; "
            "ts = core_scheduler.parse_iso('2026-12-02T12:00:00Z'); "
            "print(core_scheduler.day_of(ts), int(ts))"
        )
        result = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=str(ROOT / "coordinator/bin"),
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "2026-12-02 1796212800")
        self.assertEqual(core_scheduler.ROOT, quota.ROOT)
        self.assertIn("coordinator/bin/core_scheduler.py", mac_ops_fast_check.MYPY_TARGETS)
        self.assertIn("coordinator/bin/core_scheduler.py", part_map_check.ADDITIONAL_FILES["Model"])
        self.assertEqual(part_map_check.main([]), 0)


class CoreSchedulerPureHelpersParityProof(unittest.TestCase):
    def test_quota_path_day_of_parse_iso_and_num_match_quota(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("COORD_QUOTA_PATH", None)
            self.assertEqual(core_scheduler.quota_path(), quota.quota_path())
            self.assertEqual(core_scheduler.quota_path("/tmp/custom.jsonl"), quota.quota_path("/tmp/custom.jsonl"))
        with mock.patch.dict(os.environ, {"COORD_QUOTA_PATH": "/tmp/env-quota.jsonl"}):
            self.assertEqual(core_scheduler.quota_path(), quota.quota_path())
            self.assertEqual(core_scheduler.quota_path("/tmp/explicit.jsonl"), quota.quota_path("/tmp/explicit.jsonl"))

        for ts in (0, 1796169600, 1796212800.5, 1796255999):
            self.assertEqual(core_scheduler.day_of(ts), quota.day_of(ts))

        for raw in (1796212800, 1796212800.25, "2026-12-02T12:00:00Z", "2026-12-02T12:00:00+00:00"):
            self.assertEqual(core_scheduler.parse_iso(raw), quota.parse_iso(raw))
        for bad in (True, False, "not-iso", None):
            with self.assertRaises(ValueError):
                core_scheduler.parse_iso(bad)
            with self.assertRaises(ValueError):
                quota.parse_iso(bad)

        for val, cast in ((1, float), (2.5, float), ("3.25", float), ("7", int), (4, int)):
            self.assertEqual(core_scheduler._num(val, cast), quota._num(val, cast))
        self.assertEqual(core_scheduler._num("1.5"), quota._num("1.5"))
        for bad in (True, False, None, [], {}, "abc"):
            with self.assertRaises(ValueError):
                core_scheduler._num(bad)
            with self.assertRaises(ValueError):
                quota._num(bad)

    def test_load_cursor_spend_through_and_turn_match_quota(self) -> None:
        text = '\n  \n{"kind":"usage","spend":1.5}\n[1,2]\n"str"\n{bad\n{"kind":"cursor","files":{"a":1},"journal_ts":9}\n'
        self.assertEqual(core_scheduler._load(text), quota._load(text))

        cursor_cases = [
            [],
            [{"kind": "usage"}],
            [{"kind": "cursor", "files": ["bad"]}],
            [{"kind": "cursor", "files": {"a": 1}}, {"kind": "cursor", "files": {"b": 2}, "journal_ts": 42.5}],
        ]
        for rows in cursor_cases:
            self.assertEqual(core_scheduler._cursor(rows), quota._cursor(rows))

        usage_rows = [
            {"kind": "usage", "provider": "p1", "day": "2026-12-02", "at": 100, "spend": 1.5},
            {"kind": "usage", "provider": "p1", "day": "2026-12-02", "ts": 150, "spend": "2.25"},
            {"kind": "usage", "provider": "p1", "day": "2026-12-02", "at": 200, "spend": 4.0},
            {"kind": "usage", "provider": "p1", "day": "2026-12-02", "at": "bad", "spend": 9.0},
            {"kind": "usage", "provider": "p1", "day": "2026-12-02", "at": 120, "spend": "oops"},
            {"kind": "usage", "provider": "p2", "day": "2026-12-02", "at": 100, "spend": 5.0},
            {"kind": "usage", "provider": "p1", "day": "2026-12-01", "at": 100, "spend": 6.0},
            {"kind": "limit", "provider": "p1", "day": "2026-12-02", "at": 100, "spend": 7.0},
        ]
        for until in (None, 99, 100, 150, 200):
            self.assertEqual(
                core_scheduler.spend_through(usage_rows, "p1", "2026-12-02", until),
                quota.spend_through(usage_rows, "p1", "2026-12-02", until),
            )

        turn_cases = [
            "not-a-dict",
            {"type": "session"},
            {"type": "message", "message": []},
            {"type": "message", "message": {"role": "user", "usage": {}}},
            {"type": "message", "message": {"role": "assistant", "usage": None}},
            {"type": "message", "timestamp": "2026-12-02T01:00:00Z",
             "message": {"role": "assistant", "usage": {"cost": ["bad"]}}},
            {"type": "message", "timestamp": "2026-12-02T01:00:00Z",
             "message": {"role": "assistant", "provider": "p1", "model": "m1",
                         "usage": {"input": 10, "output": 2, "cacheRead": 5, "cost": {"total": 1.25}}}},
            {"type": "message", "timestamp": 1796176800,
             "message": {"role": "assistant", "usage": {"cost": None}}},
            {"type": "message", "timestamp": True,
             "message": {"role": "assistant", "usage": {"input": 1, "cost": {"total": 1}}}},
            {"type": "message", "timestamp": "2026-12-02T01:00:00Z",
             "message": {"role": "assistant", "usage": {"input": True, "cost": {"total": 1}}}},
        ]
        for rec in turn_cases:
            self.assertEqual(core_scheduler._turn(rec), quota._turn(rec))

    def test_runner_rows_matches_quota(self) -> None:
        now = 1796212800.0
        base = 1796200000.0
        events = [
            {"ts": base, "data": "not-dict"},
            {"ts": True, "data": {"job_id": "j", "outcome": "ok", "provider": "p"}},
            {"ts": -1, "data": {"job_id": "j", "outcome": "ok", "provider": "p"}},
            {"ts": base, "head": 123, "data": {"job_id": "j", "outcome": "ok", "provider": "p"}},
            {"ts": base, "data": {"job_id": "", "outcome": "ok", "provider": "p"}},
            {"ts": base, "head": "abc", "data": {
                "job_id": "j1", "outcome": "ok", "provider": "p1", "model": "m1",
                "cost_usd": 1.5, "tokens": {"input": 10, "output": 4},
            }},
            {"ts": base, "head": None, "model": "m-top", "kind": "quota_or_billing", "data": {
                "job_id": "j2", "outcome": "refused", "provider": "p1",
                "cost_usd": 0, "tokens": {"input": 1, "output": 2, "cacheRead": 3},
                "reset": base + 300,
            }},
            {"ts": base, "data": {
                "job_id": "j3", "outcome": "refused", "provider": "p1", "kind": "rate_limit",
                "model": "m2", "cost_usd": float("inf"), "tokens": {"input": 1, "output": 1},
                "reset": base + 600,
            }},
            {"ts": base, "data": {
                "job_id": "j4", "outcome": "refused", "provider": "p1", "kind": "quota_or_billing",
                "model": "m2", "cost_usd": 0.5, "tokens": {"input": True, "output": 1},
                "reset": base - 10,
            }},
            {"ts": base, "data": {
                "job_id": "j5", "outcome": "refused", "provider": "p1", "kind": "other",
                "reset": base + 100,
            }},
        ]
        for ev in events:
            with self.subTest(ev=ev):
                self.assertEqual(
                    list(core_scheduler._runner_rows(ev, now)),
                    list(quota._runner_rows(ev, now)),
                )


class CoreSchedulerLedgerAndStateParityProof(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="core-scheduler-proof-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.noon = core_scheduler.parse_iso("2026-12-02T12:00:00Z")

    def test_locked_uses_builtin_open_seam_and_appends_atomically(self) -> None:
        target = self.root / "nested" / "quota.jsonl"
        writes: list[str] = []
        real_open = open

        def counting_open(path: object, mode: str = "r", *a: object, **k: object) -> object:
            fh = real_open(path, mode, *a, **k)  # type: ignore[call-overload]
            if Path(str(path)) == target and "a" in mode:
                orig = fh.write
                def tracked(data: str) -> int:
                    writes.append(data)
                    return orig(data)
                fh.write = tracked  # type: ignore[method-assign]
            return fh

        with mock.patch("builtins.open", counting_open):
            res1 = core_scheduler._locked(target, lambda rows, bad: ([{"kind": "usage", "n": 1}], (len(rows), bad)))
            res2 = core_scheduler._locked(target, lambda rows, bad: ([], (len(rows), bad)))
        self.assertEqual(res1, (0, 0))
        self.assertEqual(res2, (1, 0))
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0], '{"kind":"usage","n":1}\n')

    def test_runner_enabled_read_rows_refusal_reset_and_state_match_quota(self) -> None:
        cfg = self.root / "tickets.json"
        for payload in ('{"RUNNER_PORT": true}', '{"RUNNER_PORT": false}', '{"RUNNER_PORT": 1}', '{bad'):
            cfg.write_text(payload, encoding="utf-8")
            with mock.patch.dict(os.environ, {"COORDQ_TICKETS_CONFIG": str(cfg)}):
                self.assertEqual(core_scheduler._runner_enabled(), quota._runner_enabled())
        with mock.patch.dict(os.environ, {"COORDQ_TICKETS_CONFIG": str(self.root / "missing.json")}):
            self.assertEqual(core_scheduler._runner_enabled(), quota._runner_enabled())

        q_ours = self.root / "ours.jsonl"
        q_theirs = self.root / "theirs.jsonl"
        day = core_scheduler.day_of(self.noon)
        seed = "\n".join([
            json.dumps({"kind": "usage", "provider": "p1", "model": "m1", "day": day, "spend": 4.0, "input": 10, "output": 2, "cacheRead": 5, "at": self.noon - 300}),
            json.dumps({"kind": "usage", "provider": "p1", "model": "m2", "day": day, "spend": 2.5, "input": 4, "output": 1, "cacheRead": 0, "at": self.noon - 100}),
            json.dumps({"kind": "usage", "provider": "p1", "model": "m1", "day": day, "spend": 1.0, "input": 3, "output": 1, "cacheRead": 0, "at": self.noon - 200, "source": "job_ended"}),
            json.dumps({"kind": "limit", "provider": "p1", "day": day, "at": self.noon - 200, "source": "job_ended"}),
            "{malformed",
        ]) + "\n"
        q_ours.write_text(seed, encoding="utf-8")
        q_theirs.write_text(seed, encoding="utf-8")

        for enabled in (False, True):
            cfg.write_text(json.dumps({"RUNNER_PORT": enabled}), encoding="utf-8")
            with mock.patch.dict(os.environ, {"COORDQ_TICKETS_CONFIG": str(cfg)}):
                self.assertEqual(core_scheduler.read_rows(q_ours), quota.read_rows(q_theirs))
                self.assertEqual(
                    core_scheduler.state("p1", path=q_ours, now=self.noon),
                    quota.state("p1", path=q_theirs, now=self.noon),
                )

        with mock.patch.object(core_scheduler.time, "time", return_value=self.noon), \
             mock.patch.object(quota.time, "time", return_value=self.noon):
            r1 = core_scheduler.refusal("p1", at=self.noon - 150, path=q_ours)
            r2 = quota.refusal("p1", at=self.noon - 150, path=q_theirs)
            self.assertEqual(r1, r2)
            self.assertEqual(
                core_scheduler.refusal("p1", at=self.noon - 50, spend=9.0, path=q_ours, source="manual"),
                quota.refusal("p1", at=self.noon - 50, spend=9.0, path=q_theirs, source="manual"),
            )
            self.assertEqual(
                core_scheduler.reset_event("p1", "2026-12-02T14:00:00Z", "announced", path=q_ours),
                quota.reset_event("p1", "2026-12-02T14:00:00Z", "announced", path=q_theirs),
            )
            self.assertEqual(
                core_scheduler.reset_event("p1", self.noon - 10, "expired", path=q_ours),
                quota.reset_event("p1", self.noon - 10, "expired", path=q_theirs),
            )

        self.assertEqual(q_ours.read_text(encoding="utf-8"), q_theirs.read_text(encoding="utf-8"))
        for enabled in (False, True):
            cfg.write_text(json.dumps({"RUNNER_PORT": enabled}), encoding="utf-8")
            with mock.patch.dict(os.environ, {"COORDQ_TICKETS_CONFIG": str(cfg)}):
                self.assertEqual(
                    core_scheduler.state("p1", path=q_ours, now=self.noon),
                    quota.state("p1", path=q_theirs, now=self.noon),
                )
        self.assertEqual(
            core_scheduler.state("p1", path=self.root / "nonexistent.jsonl", now=self.noon),
            quota.state("p1", path=self.root / "nonexistent.jsonl", now=self.noon),
        )


if __name__ == "__main__":
    unittest.main()
