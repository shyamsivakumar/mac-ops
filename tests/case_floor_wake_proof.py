"""Floor-wake proof for coordinator.ts (MO-1485 / #1474)."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / "coordinator/pi/extensions/coordinator.ts"
BUN = shutil.which("bun")

FAKE_STATUS = """#!/bin/sh
set -eu
state_dir="$STATUS_TEST_DIR"
idx_file="$state_dir/status_idx.txt"
n=0
if [ -f "$idx_file" ]; then
  n=$(cat "$idx_file")
fi
n=$((n + 1))
printf '%s' "$n" > "$idx_file"
printf '%s\\n' "$*" >> "$state_dir/status_args.log"

step_file="$state_dir/status_${n}.txt"
if [ -f "$step_file" ]; then
  spec=$(cat "$step_file")
elif [ -f "$state_dir/status_default.txt" ]; then
  spec=$(cat "$state_dir/status_default.txt")
else
  spec='{"merges":0,"open_prs_at_gate":0,"round_cap_prs":0,"stalled_attempts":0,"blocked_providers":0,"oldest_waiting_on_shyam":null,"unreadable_lines":0}'
fi

case "$spec" in
  FAIL)
    printf 'status boom\\n' >&2
    exit 1
    ;;
  HANG)
    printf '%s\\n' "$$" > "$state_dir/status_ready_${n}"
    read _ < "$state_dir/status_gate_${n}"
    ;;
  GATE:*)
    printf '%s\\n' "$$" > "$state_dir/status_ready_${n}"
    read _ < "$state_dir/status_gate_${n}"
    printf '%s\\n' "${spec#GATE:}"
    ;;
  *)
    printf '%s\\n' "$spec"
    ;;
esac
"""

FAKE_T3MCP = """#!/bin/sh
set -eu
state_dir="$STATUS_TEST_DIR"
idx_file="$state_dir/t3_idx.txt"
n=0
if [ -f "$idx_file" ]; then
  n=$(cat "$idx_file")
fi
n=$((n + 1))
printf '%s' "$n" > "$idx_file"
printf '%s\\t%s\\t%s\\n' "${1:-}" "${2:-}" "${3:-}" >> "$state_dir/t3_args.log"

step_file="$state_dir/t3_${n}.txt"
if [ -f "$step_file" ]; then
  spec=$(cat "$step_file")
elif [ -f "$state_dir/t3_default.txt" ]; then
  spec=$(cat "$state_dir/t3_default.txt")
else
  spec='{"total":0,"threads":[]}'
fi

case "$spec" in
  FAIL)
    printf 't3mcp boom\\n' >&2
    exit 1
    ;;
  HANG)
    printf '%s\\n' "$$" > "$state_dir/t3_ready_${n}"
    read _ < "$state_dir/t3_gate_${n}"
    ;;
  GATE:*)
    printf '%s\\n' "$$" > "$state_dir/t3_ready_${n}"
    read _ < "$state_dir/t3_gate_${n}"
    printf '%s\\n' "${spec#GATE:}"
    ;;
  *)
    printf '%s\\n' "$spec"
    ;;
esac
"""

HARNESS_HEADER = r"""
import fs from "node:fs";
import path from "node:path";

const origSetInterval = globalThis.setInterval;
const origClearInterval = globalThis.clearInterval;
const origDateNow = Date.now;
const origPerfNow = performance.now.bind(performance);
let now = 1_700_000_000_000;
let mono = 10_000;
Date.now = () => now;
performance.now = () => mono;
const advance = (ms) => { now += ms; mono += ms; };
const intervals = [];
globalThis.setInterval = (fn, ms) => {
  const rec = { fn, ms, cleared: false };
  intervals.push(rec);
  return { unref() {}, _rec: rec };
};
globalThis.clearInterval = (handle) => {
  if (handle && handle._rec) handle._rec.cleared = true;
};

const extMod = await import(process.argv[2]);
const ext = extMod.default;
const handlers = {};
const commands = {};
const sent = [];
const updates = [];
const stateDir = process.env.STATUS_TEST_DIR;
const logPath = process.env.COORD_FLOOR_WAKE_LOG;

const readLogs = () => {
  if (!logPath || !fs.existsSync(logPath)) return [];
  return fs.readFileSync(logPath, "utf8").trim().split("\n").filter(Boolean).map((l) => JSON.parse(l));
};
const waiters = [];
const notify = () => {
  for (let i = waiters.length - 1; i >= 0; i--) {
    if (waiters[i].pred()) waiters.splice(i, 1)[0].resolve();
  }
};
const scheduleNotify = () => queueMicrotask(notify);
const watchDir = (dir) => {
  try {
    if (dir && fs.existsSync(dir)) {
      const w = fs.watch(dir, () => scheduleNotify());
      w.unref?.();
    }
  } catch {}
};
watchDir(stateDir);
if (logPath) watchDir(path.dirname(logPath));

const waitFor = (pred, label, timeoutMs = 300000) => {  // hang guard only; slow hosts are not failures (no time caps, 2026-12-07)
  if (pred()) return Promise.resolve();
  return new Promise((resolve, reject) => {
    let settled = false;
    const entry = {
      pred,
      resolve: () => {
        if (settled) return;
        settled = true;
        clearTimeout(t);
        resolve();
      },
    };
    const t = setTimeout(() => {
      if (settled) return;
      settled = true;
      const idx = waiters.indexOf(entry);
      if (idx >= 0) waiters.splice(idx, 1);
      reject(new Error(`timed out waiting for ${label}; sent=${JSON.stringify(sent)} updates=${JSON.stringify(updates)} logs=${JSON.stringify(readLogs())}`));
    }, timeoutMs);
    waiters.push(entry);
  });
};
const waitT3Started = (n) => fs.promises.readFile(path.join(stateDir, `t3_ready_${n}`), "utf8");
const releaseT3 = (n) => fs.promises.writeFile(path.join(stateDir, `t3_gate_${n}`), "go\n");
const waitStatusStarted = (n) => fs.promises.readFile(path.join(stateDir, `status_ready_${n}`), "utf8");

const pi = {
  on: (e, f) => ((handlers[e] ||= []).push(f)),
  registerCommand: (n, c) => (commands[n] = c),
  registerTool: () => {},
  sendUserMessage: (m) => { sent.push(m); scheduleNotify(); },
  sendMessage: (m) => { sent.push(m); scheduleNotify(); },
  getSessionName: () => "Pi - Coordinator",
  setSessionName: () => {},
};
ext(pi);

let idle = true;
let pending = false;
const tui = {
  mode: "tui",
  hasUI: true,
  isIdle: () => idle,
  hasPendingMessages: () => pending,
  ui: {
    notify() {},
    setStatus(key, text) { updates.push({ key, text }); scheduleNotify(); },
  },
};
const emit = async (name, ev = {}, ctx = tui) => {
  for (const f of handlers[name] || []) await f(ev, ctx);
};
const fireTimer = () => {
  const rec = intervals[intervals.length - 1];
  if (!rec || rec.cleared) throw new Error("no active idle timer");
  rec.fn();
};
const cleanup = async (ctx = tui) => {
  await emit("session_shutdown", {}, ctx);
  globalThis.setInterval = origSetInterval;
  globalThis.clearInterval = origClearInterval;
  Date.now = origDateNow;
  performance.now = origPerfNow;
};
"""


def _snap(gate=0, round_cap=0, stalled=0, merges=0, waiting=None, blocked=0, unreadable=0):
    return json.dumps({
        "merges": merges,
        "open_prs_at_gate": gate,
        "round_cap_prs": round_cap,
        "stalled_attempts": stalled,
        "blocked_providers": blocked,
        "oldest_waiting_on_shyam": waiting,
        "unreadable_lines": unreadable,
    })


def _t3(total: int) -> str:
    return json.dumps({"total": total, "threads": []})


def _run_probe(
    body: str,
    status_steps: list[str] | None = None,
    status_default: str | None = None,
    t3_steps: list[str] | None = None,
    t3_default: str | None = None,
    extra_env: dict[str, str] | None = None,
    install_t3: bool = True,
):
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        ext_dir = home / ".pi/agent-coordinator/extensions"
        ext_dir.mkdir(parents=True)
        ext = ext_dir / "coordinator.ts"
        shutil.copy(EXTENSION, ext)
        (home / ".pi/agent-coordinator/AGENTS.md").write_text("rules\n")

        state_dir = home / "state"
        state_dir.mkdir()
        if status_steps:
            for i, spec in enumerate(status_steps, 1):
                (state_dir / f"status_{i}.txt").write_text(spec)
                if spec == "HANG" or spec.startswith("GATE:"):
                    os.mkfifo(state_dir / f"status_ready_{i}")
                    os.mkfifo(state_dir / f"status_gate_{i}")
        if status_default is not None:
            (state_dir / "status_default.txt").write_text(status_default)

        if t3_steps:
            for i, spec in enumerate(t3_steps, 1):
                (state_dir / f"t3_{i}.txt").write_text(spec)
                if spec == "HANG" or spec.startswith("GATE:"):
                    os.mkfifo(state_dir / f"t3_ready_{i}")
                    os.mkfifo(state_dir / f"t3_gate_{i}")
        if t3_default is not None:
            (state_dir / "t3_default.txt").write_text(t3_default)

        bin_dir = home / ".local/bin"
        bin_dir.mkdir(parents=True)
        status_script = bin_dir / "status_line.py"
        status_script.write_text(FAKE_STATUS)
        status_script.chmod(status_script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        if install_t3:
            t3_script = bin_dir / "t3mcp"
            t3_script.write_text(FAKE_T3MCP)
            t3_script.chmod(t3_script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

        log_path = home / "floor-wake.jsonl"
        ac_log = home / "autocontinue.jsonl"
        probe = home / "probe.mjs"
        probe.write_text(HARNESS_HEADER + "\n" + body + "\nprocess.exit(0);\n")

        env = {
            **os.environ,
            "HOME": str(home),
            "STATUS_TEST_DIR": str(state_dir),
            "COORD_FLOOR_WAKE_LOG": str(log_path),
            "COORD_AUTOCONTINUE_LOG": str(ac_log),
            "COORD_HC_BIN": str(home / "no-hc"),
        }
        for key in (
            "COORD_WAKE",
            "COORD_WAKE_MIN",
            "COORD_TICK_RUN",
            "COORD_STATUS_BIN",
            "COORD_STATUS_TIMEOUT_MS",
            "COORD_STATUS_MIN_MS",
            "COORD_T3MCP_BIN",
            "COORD_FLOOR_WAKE",
            "COORD_FLOOR_MIN_LIVE",
            "COORD_FLOOR_COOLDOWN_MS",
        ):
            env.pop(key, None)
        if extra_env:
            env.update(extra_env)

        proc = subprocess.run(
            [BUN, str(probe), str(ext)],
            env=env,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        )
        if proc.returncode != 0:
            raise AssertionError(
                f"bun probe failed ({proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            )
        lines = [line for line in proc.stdout.strip().splitlines() if line.strip()]
        result = json.loads(lines[-1])
        logs = (
            [json.loads(line) for line in log_path.read_text().splitlines() if line.strip()]
            if log_path.is_file()
            else []
        )
        t3_args_file = state_dir / "t3_args.log"
        t3_args = t3_args_file.read_text().splitlines() if t3_args_file.is_file() else []
        return result, logs, t3_args


@unittest.skipIf(BUN is None, "bun is not installed")
class CoordinatorFloorWakeProof(unittest.TestCase):
    def test_idle_below_floor_ticks_once_cooldown_above_floor_and_mid_turn(self):
        ready = _snap(gate=1, stalled=0, round_cap=0)
        body = r"""
await emit("session_start", {}, tui);
await waitFor(() => updates.length === 1, "start status");

// 1. Idle, 3 live, ready work -> one tick.
advance(60_000);
fireTimer();
await waitFor(() => sent.length === 1, "first floor tick");

// 2. Still low (3 live) 5 minutes later -> no second tick (cooldown).
advance(5 * 60_000);
fireTimer();
await waitFor(() => readLogs().some((e) => e.reason === "cooldown"), "cooldown skip");

// 3. 5 more minutes later (10 min since tick #1), 12 live -> no tick (above_floor).
advance(5 * 60_000);
fireTimer();
await waitFor(() => readLogs().filter((e) => e.reason === "above_floor").length === 1, "12 live skip");

// 4. Exact floor boundary (10 live) -> no tick (above_floor).
advance(60_000);
fireTimer();
await waitFor(() => readLogs().filter((e) => e.reason === "above_floor").length === 2, "10 live skip");

// 5. Mid-turn (idle=false) with 3 live -> no tick, no t3mcp call.
advance(60_000);
idle = false;
fireTimer();
idle = true;
// Pending message (pending=true) -> no tick.
advance(60_000);
pending = true;
fireTimer();
pending = false;

// 6. Idle again, 9 live (under floor), cooldown elapsed -> second tick!
advance(60_000);
fireTimer();
await waitFor(() => sent.length === 2, "second floor tick");

await cleanup();
console.log(JSON.stringify({ sent, updates }));
"""
        result, logs, t3_args = _run_probe(
            body,
            status_default=ready,
            t3_steps=[_t3(3), _t3(12), _t3(10), _t3(9)],
        )
        self.assertEqual(len(result["sent"]), 2)
        self.assertTrue(all("loop/tick.md" in m for m in result["sent"]))
        self.assertEqual(
            [(e["action"], e["reason"]) for e in logs],
            [
                ("tick", "below_floor"),
                ("skip", "cooldown"),
                ("skip", "above_floor"),
                ("skip", "above_floor"),
                ("tick", "below_floor"),
            ],
        )
        self.assertEqual(logs[0]["live"], 3)
        self.assertEqual(logs[0]["floor"], 10)
        self.assertEqual(logs[0]["ready"], 1)
        self.assertEqual(logs[2]["live"], 12)
        self.assertEqual(logs[3]["live"], 10)
        self.assertEqual(logs[4]["live"], 9)
        self.assertEqual(len(t3_args), 4)
        cmd, tool, payload = t3_args[0].split("\t")
        self.assertEqual((cmd, tool), ("call", "t3_thread_list"))
        parsed_payload = json.loads(payload)
        self.assertEqual(parsed_payload["statuses"], ["running", "starting", "queued"])
        self.assertTrue(parsed_payload["allProjects"])
        self.assertFalse(parsed_payload["includeSubagents"])

    def test_ready_work_kinds_and_no_ready_work_skips(self):
        status_steps = [
            _snap(gate=0, round_cap=0, stalled=0, merges=5, blocked=2),  # session_start
            _snap(gate=0, round_cap=0, stalled=0, merges=5, blocked=2),  # idle #1 -> no ready work
            _snap(gate=0, round_cap=1, stalled=0),                       # idle #2 -> round_cap ticks
            _snap(gate=0, round_cap=0, stalled=2),                       # idle #3 -> stalled ticks
            _snap(gate=2, round_cap=1, stalled=1),                       # idle #4 -> multi-value ticks
        ]
        t3_steps = [
            _t3(2),
            _t3(0),
            json.dumps({"threads": [{"status": "running"}, {"status": "queued"}]}),
        ]
        body = r"""
await emit("session_start", {}, tui);
await waitFor(() => updates.length === 1, "start status");

advance(60_000);
fireTimer();
await waitFor(() => readLogs().some((e) => e.reason === "no_ready_work"), "no ready work skip");

advance(60_000);
fireTimer();
await waitFor(() => sent.length === 1, "round_cap tick");

advance(10 * 60_000);
fireTimer();
await waitFor(() => sent.length === 2, "stalled tick");

advance(10 * 60_000);
fireTimer();
await waitFor(() => sent.length === 3, "multi-value tick");

await cleanup();
console.log(JSON.stringify({ sent }));
"""
        result, logs, t3_args = _run_probe(body, status_steps=status_steps, t3_steps=t3_steps)
        self.assertEqual(len(result["sent"]), 3)
        self.assertEqual(
            [(e["action"], e["reason"]) for e in logs],
            [
                ("skip", "no_ready_work"),
                ("tick", "below_floor"),
                ("tick", "below_floor"),
                ("tick", "below_floor"),
            ],
        )
        self.assertEqual(logs[1]["work"], "round_cap=1")
        self.assertEqual(logs[2]["work"], "stalled=2")
        self.assertEqual(logs[3]["ready"], 4)
        self.assertEqual(logs[3]["live"], 2)
        self.assertEqual(len(t3_args), 3)

    def test_unreadable_counts_send_no_tick_and_footer_explains_why(self):
        ready = _snap(gate=1, stalled=1)
        status_steps = [
            ready,                  # 1: session_start baseline
            ready,                  # 2: t3mcp FAIL
            ready,                  # 3: t3mcp bad json
            ready,                  # 4: t3mcp negative total
            ready,                  # 5: t3mcp paginated without total
            ready,                  # 6: t3mcp timeout
            "FAIL",                 # 7: status_line FAIL
            "not valid json",       # 8: status_line invalid json
            "HANG",                 # 9: status_line timeout
            ready,                  # 10: recovery -> ticks!
        ]
        t3_steps = [
            "FAIL",
            "not json",
            '{"total": -1}',
            '{"threads": [{}], "nextCursor": 1}',
            "HANG",
            _t3(3),
        ]
        body = r"""
await emit("session_start", {}, tui);
await waitFor(() => updates.length === 1, "baseline");

for (let i = 1; i <= 5; i++) {
  advance(60_000);
  fireTimer();
  if (i === 5) await waitT3Started(5);
  await waitFor(() => readLogs().length === i, `t3 failure #${i}`);
}

for (let i = 6; i <= 8; i++) {
  advance(60_000);
  fireTimer();
  if (i === 8) await waitStatusStarted(9);
  await waitFor(() => readLogs().length === i, `status failure #${i}`);
}

// Recovery after unreadable counts.
advance(60_000);
fireTimer();
await waitFor(() => sent.length === 1, "recovered tick");

await cleanup();
console.log(JSON.stringify({ sent, updates }));
"""
        result, logs, _t3_args = _run_probe(
            body,
            status_steps=status_steps,
            t3_steps=t3_steps,
            extra_env={"COORD_STATUS_TIMEOUT_MS": "500"},
        )
        self.assertEqual(len(result["sent"]), 1)
        texts = [u["text"] for u in result["updates"]]
        self.assertTrue(any("no floor-wake: t3mcp failed" in t for t in texts))
        self.assertTrue(any("no floor-wake: t3mcp invalid json" in t for t in texts))
        self.assertTrue(any("no floor-wake: t3mcp timed out" in t for t in texts))
        self.assertTrue(any("no floor-wake: status_line failed" in t for t in texts))
        self.assertTrue(any("no floor-wake: status_line invalid json" in t for t in texts))
        self.assertTrue(any("no floor-wake: status_line timed out" in t for t in texts))
        self.assertEqual(
            [e["detail"] for e in logs[:8]],
            [
                "t3mcp failed",
                "t3mcp invalid json",
                "t3mcp invalid json",
                "t3mcp invalid json",
                "t3mcp timed out",
                "status_line failed",
                "status_line invalid json",
                "status_line timed out",
            ],
        )
        self.assertEqual(logs[8]["action"], "tick")

    def test_mid_wait_state_changes_prevent_stale_or_mid_turn_tick(self):
        ready = _snap(stalled=1)
        gated_low = "GATE:" + _t3(3)
        body = r"""
await emit("session_start", {}, tui);
await waitFor(() => updates.length === 1, "baseline");

// 1. agent_start mid-wait (turn starts while t3mcp is in flight) -> superseded, no tick.
advance(60_000);
fireTimer();
await waitT3Started(1);
await emit("agent_start", {}, tui);
await releaseT3(1);
await waitFor(() => readLogs().some((e) => e.reason === "superseded"), "superseded");

// 2. isIdle flips false mid-wait -> busy_or_pending, no tick.
advance(60_000);
fireTimer();
await waitT3Started(2);
idle = false;
await releaseT3(2);
await waitFor(() => readLogs().some((e) => e.reason === "busy_or_pending"), "busy_or_pending");
idle = true;

// 3. /wake off mid-wait -> wake_off, no tick.
advance(60_000);
fireTimer();
await waitT3Started(3);
await commands.wake.handler("off", tui);
await releaseT3(3);
await waitFor(() => readLogs().some((e) => e.reason === "wake_off"), "wake_off");
await commands.wake.handler("on", tui);

// 4. session_shutdown mid-wait kills t3mcp child and suppresses late tick/footer.
advance(60_000);
fireTimer();
const childPid = Number((await waitT3Started(4)).trim());
const updatesBeforeShutdown = updates.length;
await cleanup();
let alive = true;
const reapDeadline = origDateNow() + 2000;
while (alive && origDateNow() < reapDeadline) {
  try { process.kill(childPid, 0); await new Promise((r) => setTimeout(r, 10)); }
  catch { alive = false; }
}
console.log(JSON.stringify({ sent, updatesBeforeShutdown, updatesAfterShutdown: updates.length, alive }));
"""
        result, logs, _t3_args = _run_probe(
            body,
            status_default=ready,
            t3_steps=[gated_low, gated_low, gated_low, "HANG"],
            extra_env={"COORD_STATUS_TIMEOUT_MS": "10000"},
        )
        self.assertEqual(result["sent"], [])
        self.assertEqual(result["updatesAfterShutdown"], result["updatesBeforeShutdown"])
        self.assertFalse(result["alive"])
        self.assertEqual([e["reason"] for e in logs], ["superseded", "busy_or_pending", "wake_off"])

    def test_partial_failures_helpers_and_cooldown_shared_with_tick_command(self):
        ready = _snap(gate=1)
        body_shared = r"""
const badCounts = ["", "{bad", "[]", "null", "{}", '{"total":-1}', '{"total":1.5}', '{"total":"3"}', '{"total":true}', '{"total":null}', '{"threads":[{}],"nextCursor":1}'];
const goodCounts = ['{"total":0}', '{"total":3,"threads":[{}],"nextCursor":1}', '{"threads":[{},{}]}'];

await emit("session_start", {}, tui);
await waitFor(() => updates.length === 1, "baseline");

// Manual /tick starts the 10-min cooldown so floor-wake does not double-tick 5 min later.
await commands.tick.handler("", tui);
advance(5 * 60_000);
fireTimer();
await waitFor(() => updates.length === 2, "5m status");
// After 10 min cooldown expires, floor-wake fires once (even with unwritable log path).
advance(5 * 60_000);
fireTimer();
await waitFor(() => sent.length === 2 && updates.length === 3, "post-cooldown floor tick");

await cleanup();
console.log(JSON.stringify({
  sent,
  badParsed: badCounts.map((s) => extMod.parseLiveThreadCount(s)),
  goodParsed: goodCounts.map((s) => extMod.parseLiveThreadCount(s)),
}));
"""
        result, _logs, _t3_args = _run_probe(
            body_shared,
            status_default=ready,
            t3_default=_t3(3),
            extra_env={
                "COORD_FLOOR_WAKE_LOG": "/dev/null/cannot-write/floor.jsonl",
                "COORD_FLOOR_MIN_LIVE": "-5",
                "COORD_FLOOR_COOLDOWN_MS": "not-a-number",
            },
        )
        self.assertEqual(len(result["sent"]), 2)
        self.assertEqual(result["badParsed"], [None] * 11)
        self.assertEqual(result["goodParsed"], [0, 3, 2])

        # Shortened COORD_FLOOR_COOLDOWN_MS=60000 is clamped to 10 min, and backward wall-clock jump cannot expire cooldown.
        body_clamp_clock = r"""
await emit("session_start", {}, tui);
await waitFor(() => updates.length === 1, "baseline");
advance(60_000);
fireTimer();
await waitFor(() => sent.length === 1 && updates.length === 2, "floor tick #1");

// 5 minutes later with COORD_FLOOR_COOLDOWN_MS=60000 -> still clamped to 10 min, no second tick.
advance(5 * 60_000);
fireTimer();
await waitFor(() => readLogs().filter((e) => e.reason === "cooldown").length === 1, "clamped 10m cooldown");

// Wall clock jumps backward 1 hour while monotonic clock only advances 2 min (7 min total) -> still in cooldown.
now -= 3_600_000;
mono += 2 * 60_000;
fireTimer();
await waitFor(() => readLogs().filter((e) => e.reason === "cooldown").length === 2, "backward clock cooldown");

// Monotonic clock crosses 10 min (+3 min = 10 min total) -> ticks!
advance(3 * 60_000);
fireTimer();
await waitFor(() => sent.length === 2, "post-10m monotonic tick");

await cleanup();
console.log(JSON.stringify({ sent }));
"""
        res_cap, logs_cap, _t3_cap = _run_probe(
            body_clamp_clock,
            status_default=ready,
            t3_default=_t3(3),
            extra_env={"COORD_FLOOR_COOLDOWN_MS": "60000", "COORD_WAKE_MIN": "5"},
        )
        self.assertEqual(len(res_cap["sent"]), 2)
        self.assertEqual([e["reason"] for e in logs_cap], ["below_floor", "cooldown", "cooldown", "below_floor"])

        # At 30-min idle expiry: 12 live threads still sends no tick, and failed status read sends no tick + explains why in footer.
        body_idle_expiry = r"""
await emit("session_start", {}, tui);
await waitFor(() => updates.length === 1, "baseline");

// 30 minutes idle, 12 live -> no tick (above_floor).
advance(30 * 60_000);
fireTimer();
await waitFor(() => readLogs().some((e) => e.reason === "above_floor"), "30m expiry 12 live skip");

// Another 30 minutes idle, status_line fails -> no tick, footer explains why.
advance(30 * 60_000);
fireTimer();
await waitFor(() => readLogs().some((e) => e.reason === "status_line_failed"), "30m expiry status fail");

await cleanup();
console.log(JSON.stringify({ sent, updates }));
"""
        res_exp, logs_exp, _t3_exp = _run_probe(
            body_idle_expiry,
            status_steps=[ready, ready, "FAIL"],
            t3_steps=[_t3(12)],
        )
        self.assertEqual(res_exp["sent"], [])
        self.assertEqual([e["reason"] for e in logs_exp], ["above_floor", "status_line_failed"])
        self.assertTrue(any("no floor-wake: status_line failed" in u["text"] for u in res_exp["updates"]))

        # COORD_WAKE=0 and COORD_TICK_RUN=1 never call t3mcp or floor-tick.
        body_off = r"""
await emit("session_start", {}, tui);
await waitFor(() => updates.length === 1, "baseline");
advance(60_000);
fireTimer();
await waitFor(() => updates.length === 2, "idle status");
await cleanup();
console.log(JSON.stringify({ sent }));
"""
        res_off, logs_off, t3_off = _run_probe(
            body_off,
            status_default=ready,
            t3_default=_t3(1),
            extra_env={"COORD_WAKE": "0"},
            install_t3=False,
        )
        self.assertEqual(res_off["sent"], [])
        self.assertEqual(logs_off, [])
        self.assertEqual(t3_off, [])

        res_tick_run, logs_tick_run, t3_tick_run = _run_probe(
            body_off,
            status_default=ready,
            t3_default=_t3(1),
            extra_env={"COORD_TICK_RUN": "1"},
            install_t3=False,
        )
        self.assertEqual(res_tick_run["sent"], [])
        self.assertEqual(logs_tick_run, [])
        self.assertEqual(t3_tick_run, [])

    def test_rpc_session_applies_floor_check_before_and_at_idle_expiry(self):
        ready = _snap(gate=1, stalled=0, round_cap=0)
        body = r"""
const rpc = {
  mode: "rpc",
  hasUI: true,
  isIdle: () => idle,
  hasPendingMessages: () => pending,
  ui: {
    notify() {},
    setStatus(key, text) { updates.push({ key, text }); scheduleNotify(); },
  },
};

await emit("session_start", {}, rpc);
await waitFor(() => updates.length === 1, "rpc start status");

// 1. Before idle expiry: idle, 3 live, ready work -> wakes with one tick.
advance(60_000);
fireTimer();
await waitFor(() => sent.length === 1, "rpc below-floor tick");

// 2. 5 minutes later -> cooldown blocks second tick.
advance(5 * 60_000);
fireTimer();
await waitFor(() => readLogs().some((e) => e.reason === "cooldown"), "rpc cooldown skip");

// 3. At 30-min idle expiry with 12 live -> no tick (above_floor).
advance(30 * 60_000);
fireTimer();
await waitFor(() => readLogs().some((e) => e.reason === "above_floor"), "rpc 30m 12 live skip");

// 4. At 30-min idle expiry with failed status_line -> no tick, footer says why.
advance(30 * 60_000);
fireTimer();
await waitFor(() => readLogs().some((e) => e.reason === "status_line_failed"), "rpc 30m status fail");

// 5. At 30-min idle expiry with failed t3mcp -> no tick, footer says why.
advance(30 * 60_000);
fireTimer();
await waitFor(() => readLogs().some((e) => e.reason === "t3mcp_failed"), "rpc 30m t3mcp fail");

await cleanup(rpc);
console.log(JSON.stringify({ sent, updates }));
"""
        result, logs, _t3_args = _run_probe(
            body,
            status_steps=[ready, ready, ready, ready, "FAIL", ready],
            t3_steps=[_t3(3), _t3(12), "FAIL"],
        )
        self.assertEqual(len(result["sent"]), 1)
        self.assertEqual(
            [(e["action"], e["reason"]) for e in logs],
            [
                ("tick", "below_floor"),
                ("skip", "cooldown"),
                ("skip", "above_floor"),
                ("skip", "status_line_failed"),
                ("skip", "t3mcp_failed"),
            ],
        )
        texts = [u["text"] for u in result["updates"]]
        self.assertTrue(any("no floor-wake: status_line failed" in t for t in texts))
        self.assertTrue(any("no floor-wake: t3mcp failed" in t for t in texts))


if __name__ == "__main__":
    unittest.main()
