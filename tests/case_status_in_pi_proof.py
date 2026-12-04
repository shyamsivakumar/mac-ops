"""Coordinator pi extension shows live status_line.py output in footer (MO-1472 / #1445)."""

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
REAL_STATUS_SCRIPT = ROOT / "coordinator/bin/status_line.py"
BUN = shutil.which("bun")

FAKE_SCRIPT = """#!/bin/sh
set -eu
state_dir="$STATUS_TEST_DIR"
count_file="$state_dir/count.txt"
n=0
if [ -f "$count_file" ]; then
  n=$(cat "$count_file")
fi
n=$((n + 1))
printf '%s' "$n" > "$count_file"

mode="ok"
if [ -f "$state_dir/mode.txt" ]; then
  mode=$(cat "$state_dir/mode.txt")
fi

case "$mode" in
  ok)
    printf 'merges=%s gate=0 round_cap=0 stalled=0 blocked=0 waiting_shyam=none unreadable=0\\n' "$n"
    ;;
  fail)
    printf 'boom\\n' >&2
    exit 1
    ;;
  empty)
    printf '   \\n\\t  \\n'
    ;;
  multiline)
    printf '\\n  merges=%s gate=1  \\nextra line should be dropped\\n' "$n"
    ;;
  sleep)
    sleep 5
    printf 'merges=%s late=1\\n' "$n"
    ;;
  slow_once)
    printf 'ok' > "$state_dir/mode.txt"
    sleep 0.2
    printf 'merges=%s slow=1\\n' "$n"
    ;;
  *)
    printf '%s\\n' "$mode"
    ;;
esac
"""

PROBE_LIFECYCLE = r"""
const origSetInterval = globalThis.setInterval;
const origClearInterval = globalThis.clearInterval;
const origDateNow = Date.now;
let now = 1_700_000_000_000;
Date.now = () => now;
const intervals = [];
globalThis.setInterval = (fn, ms) => {
  const rec = { fn, ms, cleared: false };
  intervals.push(rec);
  return { unref() {}, _rec: rec };
};
globalThis.clearInterval = (handle) => {
  if (handle && handle._rec) handle._rec.cleared = true;
};

const ext = (await import(process.argv[2])).default;
const handlers = {};
const sent = [];
const updates = [];
const waiters = [];
const waitStatus = (count, timeoutMs = 4000) => {
  if (updates.length >= count) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const t = setTimeout(() => reject(new Error(`timed out waiting for ${count} status updates, got ${updates.length}`)), timeoutMs);
    waiters.push({ count, resolve: () => { clearTimeout(t); resolve(); } });
  });
};
const notifyWaiters = () => {
  for (let i = waiters.length - 1; i >= 0; i--) {
    if (updates.length >= waiters[i].count) {
      const w = waiters.splice(i, 1)[0];
      w.resolve();
    }
  }
};

const pi = {
  on: (e, f) => ((handlers[e] ||= []).push(f)),
  registerCommand: () => {},
  registerTool: () => {},
  sendUserMessage: (m) => sent.push(m),
  sendMessage: (m) => sent.push(m),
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
    setStatus(key, text) {
      updates.push({ key, text });
      notifyWaiters();
    },
  },
};
const emit = async (name, ev = {}, ctx = tui) => {
  for (const f of handlers[name] || []) await f(ev, ctx);
};

await emit("session_start", {}, tui);
await waitStatus(1);
const afterStart = updates[0];

// Idle tick only 10s later must be rate-limited (at most once a minute).
now += 10_000;
const timer = intervals[intervals.length - 1];
timer.fn();
await new Promise((r) => setTimeout(r, 120));
const countAfter10s = updates.length;

// Advancing past 60s refreshes on the idle timer (even with COORD_WAKE=0).
now += 55_000;
timer.fn();
await waitStatus(2);
const afterIdle = updates[1];

// Busy turn or pending messages skip idle timer refresh even past 60s.
now += 65_000;
idle = false;
timer.fn();
idle = true;
pending = true;
timer.fn();
pending = false;
await new Promise((r) => setTimeout(r, 120));
const countWhileBusy = updates.length;

// agent_settled refreshes immediately even within 10s of previous run.
now += 5_000;
await emit("agent_settled", {}, tui);
await waitStatus(3);
const afterSettled = updates[2];

await emit("session_shutdown", {}, tui);
globalThis.setInterval = origSetInterval;
globalThis.clearInterval = origClearInterval;
Date.now = origDateNow;

console.log(JSON.stringify({
  intervalMs: timer ? timer.ms : null,
  timerCleared: timer ? timer.cleared : false,
  afterStart,
  countAfter10s,
  afterIdle,
  countWhileBusy,
  afterSettled,
  sent,
}));
process.exit(0);
"""

PROBE_FAILURES = r"""
import fs from "node:fs";
import path from "node:path";

const stateDir = process.env.STATUS_TEST_DIR;
const setMode = (m) => fs.writeFileSync(path.join(stateDir, "mode.txt"), m);

const ext = (await import(process.argv[2])).default;
const handlers = {};
const sent = [];
const updates = [];
const waiters = [];
const waitStatus = (count, timeoutMs = 4000) => {
  if (updates.length >= count) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const t = setTimeout(() => reject(new Error(`timed out waiting for ${count} updates, got ${updates.length}: ${JSON.stringify(updates)}`)), timeoutMs);
    waiters.push({ count, resolve: () => { clearTimeout(t); resolve(); } });
  });
};
const pi = {
  on: (e, f) => ((handlers[e] ||= []).push(f)),
  registerCommand: () => {},
  registerTool: () => {},
  sendUserMessage: (m) => sent.push(m),
  sendMessage: (m) => sent.push(m),
  getSessionName: () => "Pi - Coordinator",
  setSessionName: () => {},
};
ext(pi);

const tui = {
  mode: "tui",
  hasUI: true,
  isIdle: () => true,
  hasPendingMessages: () => false,
  ui: {
    notify() {},
    setStatus(key, text) {
      updates.push({ key, text });
      for (let i = waiters.length - 1; i >= 0; i--) {
        if (updates.length >= waiters[i].count) waiters.splice(i, 1)[0].resolve();
      }
    },
  },
};
const emit = async (name, ev = {}, ctx = tui) => {
  for (const f of handlers[name] || []) await f(ev, ctx);
};

setMode("ok");
await emit("session_start");
await waitStatus(1);

setMode("fail");
await emit("agent_settled");
await waitStatus(2);

setMode("fail");
await emit("agent_settled");
await waitStatus(3);

setMode("empty");
await emit("agent_settled");
await waitStatus(4);

setMode("multiline");
await emit("agent_settled");
await waitStatus(5);

await emit("session_shutdown");
console.log(JSON.stringify({ updates, sent }));
process.exit(0);
"""

PROBE_SINGLE_START = r"""
const ext = (await import(process.argv[2])).default;
const handlers = {};
const sent = [];
const updates = [];
let resolveWait = () => {};
const waitOne = () => new Promise((resolve, reject) => {
  const t = setTimeout(() => reject(new Error("timed out waiting for status")), 4000);
  resolveWait = () => { clearTimeout(t); resolve(); };
});

const pi = {
  on: (e, f) => ((handlers[e] ||= []).push(f)),
  registerCommand: () => {},
  registerTool: () => {},
  sendUserMessage: (m) => sent.push(m),
  sendMessage: (m) => sent.push(m),
  getSessionName: () => "Pi - Coordinator",
  setSessionName: () => {},
};
ext(pi);

const tui = {
  mode: "tui",
  hasUI: true,
  isIdle: () => true,
  hasPendingMessages: () => false,
  ui: {
    notify() {},
    setStatus(key, text) {
      updates.push({ key, text });
      resolveWait();
    },
  },
};
const p = waitOne();
for (const f of handlers.session_start || []) await f({}, tui);
await p;
for (const f of handlers.session_shutdown || []) await f({}, tui);
console.log(JSON.stringify({ updates, sent }));
process.exit(0);
"""

PROBE_SLOW_AND_MIDWAIT = r"""
import fs from "node:fs";
import path from "node:path";

const stateDir = process.env.STATUS_TEST_DIR;
const setMode = (m) => fs.writeFileSync(path.join(stateDir, "mode.txt"), m);

const ext = (await import(process.argv[2])).default;
const handlers = {};
const sent = [];
const updates = [];
const waiters = [];
const waitStatus = (count, timeoutMs = 4000) => {
  if (updates.length >= count) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const t = setTimeout(() => reject(new Error(`timed out waiting for ${count}, got ${updates.length}: ${JSON.stringify(updates)}`)), timeoutMs);
    waiters.push({ count, resolve: () => { clearTimeout(t); resolve(); } });
  });
};
const pi = {
  on: (e, f) => ((handlers[e] ||= []).push(f)),
  registerCommand: () => {},
  registerTool: () => {},
  sendUserMessage: (m) => sent.push(m),
  sendMessage: (m) => sent.push(m),
  getSessionName: () => "Pi - Coordinator",
  setSessionName: () => {},
};
ext(pi);

const tui = {
  mode: "tui",
  hasUI: true,
  isIdle: () => true,
  hasPendingMessages: () => false,
  ui: {
    notify() {},
    setStatus(key, text) {
      updates.push({ key, text });
      for (let i = waiters.length - 1; i >= 0; i--) {
        if (updates.length >= waiters[i].count) waiters.splice(i, 1)[0].resolve();
      }
    },
  },
};
const emit = async (name, ev = {}, ctx = tui) => {
  for (const f of handlers[name] || []) await f(ev, ctx);
};

// 1. Baseline good line.
setMode("ok");
await emit("session_start");
await waitStatus(1);

// 2. Slow script exceeds timeout: agent_settled must not block, footer becomes stale.
setMode("sleep");
const t0 = Date.now();
await emit("agent_settled");
const settleMs = Date.now() - t0;
await waitStatus(2);

// 3. Recovery after timeout.
setMode("ok");
await emit("agent_settled");
await waitStatus(3);

// 4. Mid-wait state change: agent_settled fires while a slow run is in flight -> coalesces one fresh run.
setMode("slow_once");
await emit("session_start");
await new Promise((r) => setTimeout(r, 40));
const t1 = Date.now();
await emit("agent_settled");
const overlapSettleMs = Date.now() - t1;
await waitStatus(5);

// 5. Mid-wait shutdown: session_shutdown while a slow run is in flight suppresses any late setStatus.
setMode("sleep");
const countBeforeShutdownRun = updates.length;
await emit("agent_settled");
await new Promise((r) => setTimeout(r, 40));
await emit("session_shutdown");
await new Promise((r) => setTimeout(r, 1650));
const countAfterShutdown = updates.length;

console.log(JSON.stringify({
  settleMs,
  overlapSettleMs,
  updates,
  countBeforeShutdownRun,
  countAfterShutdown,
  sent,
}));
process.exit(0);
"""

PROBE_HEADLESS = r"""
const ext = (await import(process.argv[2])).default;
const handlers = {};
const updates = [];
const pi = {
  on: (e, f) => ((handlers[e] ||= []).push(f)),
  registerCommand: () => {},
  registerTool: () => {},
  sendUserMessage: () => {},
  getSessionName: () => "Pi - Coordinator",
  setSessionName: () => {},
};
ext(pi);

const headless = {
  mode: "print",
  hasUI: false,
  isIdle: () => true,
  hasPendingMessages: () => false,
  ui: { setStatus(k, t) { updates.push({ k, t }); } },
};
for (const f of handlers.session_start || []) await f({}, headless);
for (const f of handlers.agent_settled || []) await f({}, headless);
await new Promise((r) => setTimeout(r, 150));
for (const f of handlers.session_shutdown || []) await f({}, headless);

// Invalid env values still work safely when UI is present.
let gotTui = null;
const done = new Promise((resolve, reject) => {
  const t = setTimeout(() => reject(new Error("timed out on invalid env fallback")), 4000);
  const tui = {
    mode: "tui",
    hasUI: true,
    isIdle: () => true,
    hasPendingMessages: () => false,
    ui: { setStatus(k, text) { clearTimeout(t); gotTui = { k, text }; resolve(); } },
  };
  Promise.resolve().then(async () => {
    for (const f of handlers.session_start || []) await f({}, tui);
  });
});
await done;
for (const f of handlers.session_shutdown || []) await f({}, { mode: "tui" });

console.log(JSON.stringify({ headlessUpdates: updates, gotTui }));
process.exit(0);
"""


def _setup_home(home: Path, install_script: bool = True) -> Path:
    ext_dir = home / ".pi/agent-coordinator/extensions"
    ext_dir.mkdir(parents=True)
    ext = ext_dir / "coordinator.ts"
    shutil.copy(EXTENSION, ext)
    (home / ".pi/agent-coordinator/AGENTS.md").write_text("rules\n")
    if install_script:
        bin_dir = home / ".local/bin"
        bin_dir.mkdir(parents=True)
        script = bin_dir / "status_line.py"
        script.write_text(FAKE_SCRIPT)
        script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return ext


def _run_probe(probe_src: str, extra_env: dict[str, str] | None = None, install_script: bool = True):
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        ext = _setup_home(home, install_script=install_script)
        state_dir = home / "state"
        state_dir.mkdir()
        probe = home / "probe.mjs"
        probe.write_text(probe_src)
        env = {
            **os.environ,
            "HOME": str(home),
            "STATUS_TEST_DIR": str(state_dir),
            "COORD_WAKE": "0",
        }
        env.pop("COORD_STATUS_BIN", None)
        env.pop("COORD_STATUS_TIMEOUT_MS", None)
        env.pop("COORD_STATUS_MIN_MS", None)
        if extra_env:
            env.update(extra_env)
        proc = subprocess.run(
            [BUN, str(probe), str(ext)],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            stdin=subprocess.DEVNULL,
        )
        if proc.returncode != 0:
            raise AssertionError(f"bun probe failed ({proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        lines = [line for line in proc.stdout.strip().splitlines() if line.strip()]
        count_file = state_dir / "count.txt"
        runs = int(count_file.read_text().strip()) if count_file.exists() else 0
        return json.loads(lines[-1]), runs


@unittest.skipIf(BUN is None, "bun is not installed")
class CoordinatorStatusInPiProof(unittest.TestCase):
    def test_session_start_agent_settled_and_idle_timer_rate_limit(self):
        result, runs = _run_probe(PROBE_LIFECYCLE)
        self.assertEqual(result["intervalMs"], 60_000)
        self.assertTrue(result["timerCleared"])
        self.assertEqual(result["afterStart"]["text"], "merges=1 gate=0 round_cap=0 stalled=0 blocked=0 waiting_shyam=none unreadable=0")
        self.assertEqual(result["countAfter10s"], 1)
        self.assertEqual(result["afterIdle"]["text"], "merges=2 gate=0 round_cap=0 stalled=0 blocked=0 waiting_shyam=none unreadable=0")
        self.assertEqual(result["countWhileBusy"], 2)
        self.assertEqual(result["afterSettled"]["text"], "merges=3 gate=0 round_cap=0 stalled=0 blocked=0 waiting_shyam=none unreadable=0")
        self.assertEqual(runs, 3)
        self.assertEqual(result["sent"], [])

    def test_failure_modes_keep_last_line_stale_and_recover(self):
        result, runs = _run_probe(PROBE_FAILURES)
        texts = [u["text"] for u in result["updates"]]
        line1 = "merges=1 gate=0 round_cap=0 stalled=0 blocked=0 waiting_shyam=none unreadable=0"
        self.assertEqual(texts[0], line1)
        self.assertEqual(texts[1], f"{line1} (stale)")
        self.assertEqual(texts[2], f"{line1} (stale)")
        self.assertEqual(texts[3], f"{line1} (stale)")
        self.assertEqual(texts[4], "merges=5 gate=1")
        self.assertEqual(runs, 5)
        self.assertEqual(result["sent"], [])

    def test_missing_script_on_startup_shows_stale_without_crashing(self):
        result, runs = _run_probe(PROBE_SINGLE_START, install_script=False)
        self.assertEqual(runs, 0)
        self.assertEqual(len(result["updates"]), 1)
        self.assertIn("(stale)", result["updates"][0]["text"])
        self.assertEqual(result["sent"], [])

    def test_slow_script_times_out_stale_never_blocks_turn_and_coalesces_mid_wait(self):
        # 1500 ms leaves the 0.2 s "slow_once" run room to spawn under full-suite load; "sleep 5" still times out.
        result, _runs = _run_probe(PROBE_SLOW_AND_MIDWAIT, extra_env={"COORD_STATUS_TIMEOUT_MS": "1500"})
        self.assertLess(result["settleMs"], 150)
        self.assertLess(result["overlapSettleMs"], 150)
        texts = [u["text"] for u in result["updates"]]
        line1 = "merges=1 gate=0 round_cap=0 stalled=0 blocked=0 waiting_shyam=none unreadable=0"
        self.assertEqual(texts[0], line1)
        self.assertEqual(texts[1], f"{line1} (stale)")
        self.assertEqual(texts[2], "merges=3 gate=0 round_cap=0 stalled=0 blocked=0 waiting_shyam=none unreadable=0")
        self.assertEqual(texts[3], "merges=4 slow=1")
        self.assertEqual(texts[4], "merges=5 gate=0 round_cap=0 stalled=0 blocked=0 waiting_shyam=none unreadable=0")
        self.assertEqual(result["countAfterShutdown"], result["countBeforeShutdownRun"])
        self.assertEqual(result["sent"], [])

    def test_headless_skips_refresh_and_invalid_env_uses_defaults(self):
        result, runs = _run_probe(
            PROBE_HEADLESS,
            extra_env={"COORD_STATUS_TIMEOUT_MS": "-5", "COORD_STATUS_MIN_MS": "not-a-number"},
        )
        self.assertEqual(result["headlessUpdates"], [])
        self.assertEqual(result["gotTui"]["text"], "merges=1 gate=0 round_cap=0 stalled=0 blocked=0 waiting_shyam=none unreadable=0")
        self.assertEqual(runs, 1)

    def test_real_status_line_script_end_to_end(self):
        with tempfile.TemporaryDirectory() as jdir, tempfile.TemporaryDirectory() as qdir:
            result, _runs = _run_probe(
                PROBE_SINGLE_START,
                extra_env={
                    "COORD_STATUS_BIN": str(REAL_STATUS_SCRIPT),
                    "COORD_JOURNAL_DIR": jdir,
                    "COORDQ_DIR": qdir,
                },
                install_script=False,
            )
        self.assertEqual(
            result["updates"][0]["text"],
            "merges=0 gate=0 round_cap=0 stalled=0 blocked=0 waiting_shyam=none unreadable=0",
        )
        self.assertEqual(result["sent"], [])


if __name__ == "__main__":
    unittest.main()
