from __future__ import annotations

import ast
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from coordinator.bin import core_scheduler, quota

ROOT = Path(__file__).resolve().parents[1]
BIN_DIR = ROOT / "coordinator/bin"
QUOTA_SCRIPT = BIN_DIR / "quota.py"

ALL_DELEGATED_SYMBOLS = (
    "ROOT",
    "quota_path",
    "day_of",
    "parse_iso",
    "_num",
    "_load",
    "_cursor",
    "spend_through",
    "_locked",
    "_turn",
    "_runner_enabled",
    "_runner_rows",
    "read_rows",
    "refusal",
    "reset_event",
    "state",
    "sample",
    "report",
)


def _turn(ts: str, provider: str, model: str, spend: float, inp: int = 10, out: int = 2, cache: int = 50) -> dict[str, object]:
    return {
        "type": "message",
        "timestamp": ts,
        "message": {
            "role": "assistant",
            "provider": provider,
            "model": model,
            "usage": {"input": inp, "output": out, "cacheRead": cache, "cost": {"total": spend}},
        },
    }


class CoreSchedulerSampleReportDelegationProof(unittest.TestCase):
    def test_quota_delegates_sample_and_report_with_no_local_defs(self) -> None:
        self.assertIs(quota.core_scheduler, core_scheduler)
        for name in ALL_DELEGATED_SYMBOLS:
            with self.subTest(symbol=name):
                self.assertTrue(hasattr(core_scheduler, name), f"core_scheduler missing {name}")
                self.assertIs(getattr(quota, name), getattr(core_scheduler, name))

        source = QUOTA_SCRIPT.read_text(encoding="utf-8")
        tree = ast.parse(source)
        local_defs = [
            node.name
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        ]
        self.assertEqual(local_defs, [], f"quota.py should be a thin shim with no local defs, found {local_defs}")
        self.assertLessEqual(len(source.splitlines()), 45)

    def test_sample_open_seam_journal_runner_dedupe_and_report(self) -> None:
        with tempfile.TemporaryDirectory(prefix="core-scheduler-sample-report-") as tmp:
            root = Path(tmp)
            pi_root = root / "pi"
            sessions = pi_root / "agent/sessions/s"
            sessions.mkdir(parents=True)
            journal = root / "journal"
            journal.mkdir()
            quota_file = root / "quota.jsonl"
            cfg = root / "tickets.json"
            cfg.write_text('{"RUNNER_PORT": true}\n', encoding="utf-8")

            noon = core_scheduler.parse_iso("2026-12-02T12:00:00Z")
            exhaust_at = core_scheduler.parse_iso("2026-12-02T03:00:00Z")

            (sessions / "day.jsonl").write_text(
                "\n".join([
                    json.dumps(_turn("2026-12-02T01:00:00Z", "morph", "m-big", 8.0, 100, 10, 200)),
                    json.dumps(_turn("2026-12-02T02:00:00Z", "morph", "m-small", 2.0, 20, 4, 0)),
                    json.dumps(_turn("2026-12-02T04:00:00Z", "morph", "m-big", 4.0, 30, 5, 10)),
                    "{broken",
                ]) + "\n",
                encoding="utf-8",
            )
            outside = root / "outside.jsonl"
            outside.write_text(json.dumps(_turn("2026-12-02T02:30:00Z", "morph", "linked", 99.0)) + "\n", encoding="utf-8")
            os.symlink(outside, sessions / "link.jsonl")

            (journal / "events-2026-12.jsonl").write_text(
                "\n".join([
                    json.dumps({
                        "event": "provider_exhausted",
                        "ts": exhaust_at,
                        "data": {"provider": "morph", "reset_at": noon + 3600},
                    }),
                    json.dumps({
                        "event": "job_ended",
                        "ts": noon - 120,
                        "head": "abc123",
                        "data": {
                            "job_id": "job-1",
                            "outcome": "ok",
                            "provider": "codex",
                            "model": "gpt-5",
                            "cost_usd": 1.25,
                            "tokens": {"input": 50, "output": 12, "cacheRead": 5},
                        },
                    }),
                ]) + "\n",
                encoding="utf-8",
            )

            writes: list[str] = []
            real_open = open

            def counting_open(path: object, mode: str = "r", *a: object, **k: object) -> object:
                fh = real_open(path, mode, *a, **k)  # type: ignore[call-overload]
                if Path(str(path)) == quota_file and "a" in mode:
                    orig = fh.write

                    def tracked(data: str) -> int:
                        writes.append(data)
                        return orig(data)

                    fh.write = tracked  # type: ignore[method-assign]
                return fh

            with mock.patch.dict(os.environ, {"COORDQ_TICKETS_CONFIG": str(cfg)}), \
                 mock.patch("builtins.open", counting_open):
                first = quota.sample(pi_root=pi_root, path=quota_file, now=noon, journal_dir=journal)

            self.assertEqual(len(writes), 1)
            self.assertIn('"kind":"usage"', writes[0])
            self.assertIn('"kind":"limit"', writes[0])
            self.assertIn('"kind":"reset"', writes[0])
            self.assertIn('"kind":"cursor"', writes[0])
            self.assertEqual(first["rows"], 4)
            self.assertEqual(first["malformed"], 1)
            self.assertNotIn("linked", quota_file.read_text(encoding="utf-8"))

            with mock.patch.dict(os.environ, {"COORDQ_TICKETS_CONFIG": str(cfg)}):
                second = core_scheduler.sample(pi_root=pi_root, path=quota_file, now=noon + 60, journal_dir=journal)
                self.assertEqual(second["rows"], 0)

                buf = StringIO()
                quota.report(path=quota_file, now=noon, file=buf)
                rendered = buf.getvalue()

            self.assertIn("quota day 2026-12-02 (UTC)", rendered)
            self.assertIn("codex gpt-5 spend=1.2500 in=50 out=12 cache=5", rendered)
            self.assertIn("morph m-big spend=12.0000 in=130 out=15 cache=210", rendered)
            self.assertIn("morph m-small spend=2.0000 in=20 out=4 cache=0", rendered)
            self.assertLess(rendered.index("morph m-big"), rendered.index("morph m-small"))
            self.assertIn("limit=10.0000", rendered)
            self.assertIn("next_reset=2026-12-02T13:00Z", rendered)
            self.assertIn("malformed_lines=0", rendered)


class CoreSchedulerSampleReportSeamsProof(unittest.TestCase):
    def test_source_file_loader_resolves_sample_and_report_and_cli_works(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        probe = (
            "import importlib.util, sys\n"
            "from importlib.machinery import SourceFileLoader\n"
            "from pathlib import Path\n"
            f"script = Path({str(QUOTA_SCRIPT)!r})\n"
            "bin_dir = str(script.resolve().parent)\n"
            "sys.path[:] = [p for p in sys.path if p and str(Path(p).resolve()) != bin_dir]\n"
            "assert bin_dir not in sys.path\n"
            "loader = SourceFileLoader('quota_under_test', str(script))\n"
            "spec = importlib.util.spec_from_loader(loader.name, loader)\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "loader.exec_module(mod)\n"
            "cs = sys.modules['core_scheduler']\n"
            "assert mod.sample is cs.sample\n"
            "assert mod.report is cs.report\n"
            "print('ok')\n"
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-I", "-c", probe],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "ok")

        with tempfile.TemporaryDirectory(prefix="quota-cli-shim-") as tmp:
            root = Path(tmp)
            pi_root = root / "pi"
            sessions = pi_root / "agent/sessions/s"
            sessions.mkdir(parents=True)
            journal = root / "journal"
            journal.mkdir()
            quota_file = root / "quota.jsonl"
            day = core_scheduler.day_of(core_scheduler.time.time())
            (sessions / "cli.jsonl").write_text(
                json.dumps(_turn(f"{day}T00:05:00Z", "morph", "cli-m", 1.5, 8, 2, 0)) + "\n",
                encoding="utf-8",
            )
            cli_env = {
                **os.environ,
                "COORD_PI_ROOT": str(pi_root),
                "COORD_JOURNAL_DIR": str(journal),
            }
            sample_proc = subprocess.run(
                [sys.executable, str(QUOTA_SCRIPT), "--path", str(quota_file), "sample"],
                cwd=str(ROOT),
                env=cli_env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(sample_proc.returncode, 0, sample_proc.stderr)
            self.assertEqual(json.loads(sample_proc.stdout)["rows"], 1)

            report_proc = subprocess.run(
                [sys.executable, str(QUOTA_SCRIPT), "--path", str(quota_file), "report"],
                cwd=str(ROOT),
                env=cli_env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(report_proc.returncode, 0, report_proc.stderr)
            self.assertIn(f"quota day {day} (UTC)", report_proc.stdout)
            self.assertIn("morph cli-m spend=1.5000", report_proc.stdout)


if __name__ == "__main__":
    unittest.main()
