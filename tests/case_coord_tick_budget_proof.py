"""Red-first proof tests for MO-1461: tick wall-clock budget and bash timeout cap under COORD_TICK_RUN=1."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
COORD_TICK = ROOT / "coordinator" / "pi" / "bin" / "coord-tick"
EXTENSION = ROOT / "coordinator" / "pi" / "extensions" / "coordinator.ts"
BUN = shutil.which("bun")


def _load_tick():
    loader = importlib.machinery.SourceFileLoader("coord_tick_budget_proof", str(COORD_TICK))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class FakeProcess:
    def __init__(self, returncode: int, stdout: str = "", stderr: str = ""):
        self.returncode = returncode
        self._stdout = stdout
        self._stderr = stderr
        self.pid = 99999

    def communicate(self, timeout=None):
        return self._stdout, self._stderr

    def poll(self):
        return self.returncode


class CoordTickBudgetEnvProofTests(unittest.TestCase):
    def test_child_env_exports_tick_budget_and_bash_timeout_knobs(self):
        tick = _load_tick()
        clean = {
            k: v
            for k, v in os.environ.items()
            if k not in ("COORD_TICK_BUDGET_S", "COORD_TICK_HARD_BUDGET_S", "COORD_TICK_BASH_TIMEOUT_S")
        }
        with patch.dict(os.environ, clean, clear=True):
            with patch.object(tick, "TIMEOUT_S", 600):
                env = tick.child_env()
            self.assertEqual(env.get("COORD_TICK_RUN"), "1")
            self.assertEqual(env.get("COORD_TICK_BUDGET_S"), "420")
            self.assertEqual(env.get("COORD_TICK_HARD_BUDGET_S"), "540")
            self.assertEqual(env.get("COORD_TICK_BASH_TIMEOUT_S"), "120")

            with patch.object(tick, "TIMEOUT_S", 100):
                short_env = tick.child_env()
            self.assertEqual(short_env.get("COORD_TICK_BUDGET_S"), "70")
            self.assertEqual(short_env.get("COORD_TICK_HARD_BUDGET_S"), "90")
            self.assertEqual(short_env.get("COORD_TICK_BASH_TIMEOUT_S"), "90")

        with patch.dict(
            os.environ,
            {
                **clean,
                "COORD_TICK_BUDGET_S": "300",
                "COORD_TICK_HARD_BUDGET_S": "480",
                "COORD_TICK_BASH_TIMEOUT_S": "90",
            },
            clear=True,
        ):
            with patch.object(tick, "TIMEOUT_S", 600):
                custom = tick.child_env()
            self.assertEqual(custom.get("COORD_TICK_BUDGET_S"), "300")
            self.assertEqual(custom.get("COORD_TICK_HARD_BUDGET_S"), "480")
            self.assertEqual(custom.get("COORD_TICK_BASH_TIMEOUT_S"), "90")

    def test_run_tick_logs_elapsed_seconds(self):
        tick = _load_tick()
        with tempfile.TemporaryDirectory() as td:
            log_path = Path(td) / "tick.log"
            env = {
                "COORDQ_DIR": td,
                "COORDINATOR_MODELS": str(ROOT / "tests/fixtures/models_routing.json"),
                "COORD_TICK_MODELS": "morph/morph-dsv41flash",
            }
            with patch.dict(os.environ, env), \
                 patch.object(tick, "LOG_PATH", log_path), \
                 patch.object(tick, "RUNNING", []), \
                 patch.object(tick, "deliver"), \
                 patch.object(tick.subprocess, "Popen", return_value=FakeProcess(0, stdout="NOOP\n")):
                tick._LAST_MODEL_LIST[0] = None
                code = tick.run_tick({}, os.open(os.devnull, 0))
            self.assertEqual(code, 0)
            written = log_path.read_text()
            self.assertRegex(written, r"exit=0 model=morph/morph-dsv41flash elapsed=\d+s reply=NOOP")


@unittest.skipIf(BUN is None, "bun is not installed")
class CoordinatorTickBudgetExtensionProofTests(unittest.TestCase):
    def _run_probe(self, code: str, extra_env: dict[str, str] | None = None):
        env = dict(os.environ)
        if extra_env:
            env.update(extra_env)
        with tempfile.TemporaryDirectory() as td:
            script = Path(td) / "probe.ts"
            script.write_text(code)
            out = subprocess.run(
                [BUN, "run", str(script)],
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
                check=True,
            )
        return json.loads(out.stdout.strip().splitlines()[-1])

    def test_bash_timeout_injected_and_clamped_only_during_tick(self):
        probe = f"""
import {{ applyTickBudget, tickBudgetConfig }} from "{EXTENSION}";
const coord = process.env.HOME + "/Code/coordinator";

const tickCfg = tickBudgetConfig({{
  COORD_TICK_RUN: "1",
  COORD_TICK_BUDGET_S: "420",
  COORD_TICK_HARD_BUDGET_S: "540",
  COORD_TICK_BASH_TIMEOUT_S: "120",
}}, 1000);

const i1: any = {{ command: "overnight board --json --action" }};
const r1 = applyTickBudget("bash", i1, coord, tickCfg, 1000 + 10_000);

const i2: any = {{ command: "coordq status", timeout: 30 }};
const r2 = applyTickBudget("bash", i2, coord, tickCfg, 1000 + 10_000);

const i3: any = {{ command: "sleep 999", timeout: 999 }};
const r3 = applyTickBudget("bash", i3, coord, tickCfg, 1000 + 10_000);

const i4: any = {{ command: "coordq status" }};
const r4 = applyTickBudget("bash", i4, coord, tickCfg, 1000 + 515_000);

const interactiveCfg = tickBudgetConfig({{}}, 1000);
const i5: any = {{ command: "overnight board --json --action" }};
const r5 = applyTickBudget("bash", i5, coord, interactiveCfg, 1000 + 999_000);
const i6: any = {{ command: "long-cmd", timeout: 300 }};
const r6 = applyTickBudget("bash", i6, coord, interactiveCfg, 1000 + 999_000);

console.log(JSON.stringify({{
  r1: r1 ?? null, t1: i1.timeout ?? null,
  r2: r2 ?? null, t2: i2.timeout ?? null,
  r3: r3 ?? null, t3: i3.timeout ?? null,
  r4: r4 ?? null, t4: i4.timeout ?? null,
  r5: r5 ?? null, t5: i5.timeout ?? null,
  r6: r6 ?? null, t6: i6.timeout ?? null,
}}));
"""
        res = self._run_probe(probe)
        self.assertIsNone(res["r1"])
        self.assertEqual(res["t1"], 120)
        self.assertIsNone(res["r2"])
        self.assertEqual(res["t2"], 30)
        self.assertIsNone(res["r3"])
        self.assertEqual(res["t3"], 120)
        # At 515s (past 420s soft budget), investigative bash is blocked
        self.assertIsNotNone(res["r4"])
        # Interactive mode: no timeout injection, no wall-clock block
        self.assertIsNone(res["r5"])
        self.assertIsNone(res["t5"])
        self.assertIsNone(res["r6"])
        self.assertEqual(res["t6"], 300)

    def test_bash_timeout_clamped_to_remaining_hard_budget_before_soft_cap(self):
        probe = f"""
import {{ applyTickBudget, tickBudgetConfig }} from "{EXTENSION}";
const coord = process.env.HOME + "/Code/coordinator";
const cfg = tickBudgetConfig({{
  COORD_TICK_RUN: "1",
  COORD_TICK_BUDGET_S: "420",
  COORD_TICK_HARD_BUDGET_S: "450",
  COORD_TICK_BASH_TIMEOUT_S: "120",
}}, 0);
const inp: any = {{ command: "coordq status" }};
const why = applyTickBudget("bash", inp, coord, cfg, 405_000);
console.log(JSON.stringify({{ why: why ?? null, timeout: inp.timeout ?? null }}));
"""
        res = self._run_probe(probe)
        self.assertIsNone(res["why"])
        self.assertEqual(res["timeout"], 45)

    def test_soft_budget_blocks_investigation_allows_bounded_wrapup_and_hard_blocks_all(self):
        probe = f"""
import {{ applyTickBudget, tickBudgetConfig }} from "{EXTENSION}";
const coord = process.env.HOME + "/Code/coordinator";
const cfg = tickBudgetConfig({{
  COORD_TICK_RUN: "1",
  COORD_TICK_BUDGET_S: "420",
  COORD_TICK_HARD_BUDGET_S: "540",
  COORD_TICK_BASH_TIMEOUT_S: "120",
}}, 0);

const softNow = 421_000;
const blockedInvestigate = applyTickBudget("bash", {{ command: "overnight board --json --action" }}, coord, cfg, softNow);
const blockedRead = applyTickBudget("read", {{ path: "loop/ticks.log" }}, coord, cfg, softNow);
const blockedCodemode = applyTickBudget("codemode", {{ code: "1+1" }}, coord, cfg, softNow);
const blockedOtherWrite = applyTickBudget("write", {{ path: "notes.md", content: "x" }}, coord, cfg, softNow);
const blockedWriteTicksLog = applyTickBudget("write", {{ path: "loop/ticks.log", content: "x" }}, coord, cfg, softNow);
const blockedCompound = applyTickBudget("bash", {{ command: "echo hi >> loop/ticks.log && gh pr list" }}, coord, cfg, softNow);
const blockedSubshell = applyTickBudget("bash", {{ command: "echo $(gh pr list) >> loop/ticks.log" }}, coord, cfg, softNow);
const blockedClobber = applyTickBudget("bash", {{ command: "echo hi > loop/ticks.log" }}, coord, cfg, softNow);

const wrapBash: any = {{ command: "printf '%s\\\\n' '2026-12-01 11:00 PT | counts' >> loop/ticks.log" }};
const allow1 = applyTickBudget("bash", wrapBash, coord, cfg, softNow);
const allow2 = applyTickBudget("edit", {{ path: "loop/decisions.md" }}, coord, cfg, softNow);
const allow3 = applyTickBudget("write", {{ path: "decisions.json" }}, coord, cfg, softNow);
const block4 = applyTickBudget("edit", {{ path: "loop/ticks.log" }}, coord, cfg, softNow);

const freshCfg = tickBudgetConfig({{
  COORD_TICK_RUN: "1",
  COORD_TICK_BUDGET_S: "420",
  COORD_TICK_HARD_BUDGET_S: "540",
  COORD_TICK_BASH_TIMEOUT_S: "120",
}}, 0);
const hardNow = 541_000;
const hardEdit = applyTickBudget("edit", {{ path: "loop/ticks.log" }}, coord, freshCfg, hardNow);
const hardBash = applyTickBudget("bash", {{ command: "echo hi >> loop/ticks.log" }}, coord, freshCfg, hardNow);

console.log(JSON.stringify({{
  blockedInvestigate: Boolean(blockedInvestigate),
  blockedRead: Boolean(blockedRead),
  blockedCodemode: Boolean(blockedCodemode),
  blockedOtherWrite: Boolean(blockedOtherWrite),
  blockedWriteTicksLog: Boolean(blockedWriteTicksLog),
  blockedCompound: Boolean(blockedCompound),
  blockedSubshell: Boolean(blockedSubshell),
  blockedClobber: Boolean(blockedClobber),
  allow1: allow1 ?? null,
  wrapBashTimeout: wrapBash.timeout ?? null,
  allow2: allow2 ?? null,
  allow3: allow3 ?? null,
  block4: Boolean(block4),
  hardEdit: Boolean(hardEdit),
  hardBash: Boolean(hardBash),
}}));
"""
        res = self._run_probe(probe)
        self.assertTrue(res["blockedInvestigate"])
        self.assertTrue(res["blockedRead"])
        self.assertTrue(res["blockedCodemode"])
        self.assertTrue(res["blockedOtherWrite"])
        self.assertTrue(res["blockedWriteTicksLog"])
        self.assertTrue(res["blockedCompound"])
        self.assertTrue(res["blockedSubshell"])
        self.assertTrue(res["blockedClobber"])
        self.assertIsNone(res["allow1"])
        self.assertEqual(res["wrapBashTimeout"], 15)
        self.assertIsNone(res["allow2"])
        self.assertIsNone(res["allow3"])
        self.assertTrue(res["block4"])
        self.assertTrue(res["hardEdit"])
        self.assertTrue(res["hardBash"])

    def test_extension_tool_call_hook_enforces_bash_timeout_and_budget(self):
        probe = f"""
import ext from "{EXTENSION}";
const handlers: Record<string, Function[]> = {{}};
const fakePi = {{
  on(name: string, fn: Function) {{ (handlers[name] ||= []).push(fn); }},
  registerCommand() {{}},
  sendUserMessage() {{}},
}};
ext(fakePi);
const toolCall = handlers["tool_call"][0];
const coord = process.env.HOME + "/Code/coordinator";

const bashInput: any = {{ command: "coordq status" }};
const res1 = await toolCall({{ toolName: "bash", input: bashInput }}, {{ cwd: coord }});

// Security guard still blocks forbidden writes even if under tick mode
const secretRes = await toolCall({{ toolName: "write", input: {{ path: ".env", content: "x" }} }}, {{ cwd: coord }});

console.log(JSON.stringify({{
  res1: res1 ?? null,
  bashTimeout: bashInput.timeout ?? null,
  secretBlocked: Boolean(secretRes?.block),
}}));
"""
        res = self._run_probe(
            probe,
            extra_env={
                "COORD_TICK_RUN": "1",
                "COORD_TICK_BUDGET_S": "420",
                "COORD_TICK_HARD_BUDGET_S": "540",
                "COORD_TICK_BASH_TIMEOUT_S": "95",
            },
        )
        self.assertIsNone(res["res1"])
        self.assertEqual(res["bashTimeout"], 95)
        self.assertTrue(res["secretBlocked"])


if __name__ == "__main__":
    unittest.main()
