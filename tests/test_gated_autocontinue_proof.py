"""Gated auto-continue proof for coordinator.ts (MO-1457)."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / "coordinator/pi/extensions/coordinator.ts"
REAL_STATUS_SCRIPT = ROOT / "coordinator/bin/status_line.py"
REAL_DQ_MOD = ROOT / "coordinator/bin/decision_queue.py"
BUN = shutil.which("bun")

FAKE_STATUS = """#!/bin/sh
set -eu
state_dir="$STATUS_TEST_DIR"
idx_file="$state_dir/idx.txt"
n=0
if [ -f "$idx_file" ]; then
  n=$(cat "$idx_file")
fi
n=$((n + 1))
printf '%s' "$n" > "$idx_file"
printf '%s\\n' "$*" >> "$state_dir/args.log"

step_file="$state_dir/step_${n}.txt"
if [ -f "$step_file" ]; then
  spec=$(cat "$step_file")
elif [ -f "$state_dir/default.txt" ]; then
  spec=$(cat "$state_dir/default.txt")
else
  spec='{"merges":0,"open_prs_at_gate":0,"round_cap_prs":0,"stalled_attempts":0,"blocked_providers":0,"oldest_waiting_on_shyam":null,"unreadable_lines":0}'
fi

case "$spec" in
  FAIL)
    printf 'status boom\\n' >&2
    exit 1
    ;;
  HANG)
    printf '%s\n' "$$" > "$state_dir/ready_${n}"
    read _ < "$state_dir/gate_${n}"
    ;;
  GATE:*)
    printf '%s\n' "$$" > "$state_dir/ready_${n}"
    read _ < "$state_dir/gate_${n}"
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

const extMod = await import(process.argv[2]);
const ext = extMod.default;
const handlers = {};
const commands = {};
const sent = [];
const updates = [];
const stateDir = process.env.STATUS_TEST_DIR;
const logPath = process.env.COORD_AUTOCONTINUE_LOG;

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
const watchers = [];
const watchDir = (dir) => {
  try {
    if (dir && fs.existsSync(dir)) {
      const w = fs.watch(dir, () => scheduleNotify());
      w.unref?.();
      watchers.push(w);
    }
  } catch {}
};
watchDir(stateDir);
if (logPath) watchDir(path.dirname(logPath));

const waitFor = (pred, label, timeoutMs = 15000) => {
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
const waitStarted = (n) => fs.promises.readFile(path.join(stateDir, `ready_${n}`), "utf8");
const release = (n) => fs.promises.writeFile(path.join(stateDir, `gate_${n}`), "go\n");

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
const assistant = (text) => ({ message: { role: "assistant", content: [{ type: "text", text }] } });
const settleTurn = async (prompt, reply, ctx = tui) => {
  if (prompt !== null) {
    await emit("input", { text: prompt }, ctx);
    await emit("before_agent_start", { messageType: "user", prompt }, ctx);
  }
  if (reply !== null) {
    await emit("message_end", assistant(reply), ctx);
  }
  await emit("agent_settled", {}, ctx);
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


def _run_probe(
    body: str,
    steps: list[str] | None = None,
    default_spec: str | None = None,
    extra_env: dict[str, str] | None = None,
    install_status: bool = True,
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
        if steps:
            for i, spec in enumerate(steps, 1):
                (state_dir / f"step_{i}.txt").write_text(spec)
                if spec == "HANG" or spec.startswith("GATE:"):
                    os.mkfifo(state_dir / f"ready_{i}")
                    os.mkfifo(state_dir / f"gate_{i}")
        if default_spec is not None:
            (state_dir / "default.txt").write_text(default_spec)

        if install_status:
            bin_dir = home / ".local/bin"
            bin_dir.mkdir(parents=True)
            script = bin_dir / "status_line.py"
            script.write_text(FAKE_STATUS)
            script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

        log_path = home / "autocontinue.jsonl"
        dq_path = home / "decision-queue.json"
        jdir = home / "journal"
        jdir.mkdir()

        probe = home / "probe.mjs"
        probe.write_text(HARNESS_HEADER + "\n" + body + "\nprocess.exit(0);\n")

        env = {
            **os.environ,
            "HOME": str(home),
            "STATUS_TEST_DIR": str(state_dir),
            "COORD_AUTOCONTINUE_LOG": str(log_path),
            "COORD_DECISION_QUEUE": str(dq_path),
            "COORD_DECISION_QUEUE_MOD": str(REAL_DQ_MOD),
            "COORD_JOURNAL_DIR": str(jdir),
            "COORD_HC_BIN": str(home / "no-hc"),
        }
        env.pop("COORD_WAKE", None)
        env.pop("COORD_AUTOCONTINUE", None)
        env.pop("COORD_TICK_RUN", None)
        env.pop("COORD_STATUS_BIN", None)
        env.pop("COORD_STATUS_TIMEOUT_MS", None)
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
        queue = json.loads(dq_path.read_text()) if dq_path.is_file() else {"items": {}}
        args_file = state_dir / "args.log"
        args_seen = args_file.read_text().splitlines() if args_file.is_file() else []
        return result, logs, queue, args_seen


@unittest.skipIf(BUN is None, "bun is not installed")
class GatedAutoContinueProof(unittest.TestCase):
    def test_helpers_irreversible_ask_and_json_validation(self):
        body = r"""
const asks = [
  "Shyam, can I merge PR #1450?",
  "Ready to merge PR #1450. OK to proceed?",
  "Please approve pushing this branch to main.",
  "Shyam, should I run git push origin main?",
  "Shyam, should I run `git push origin release:main`?",
  "Should I run git push origin feat/x:refs/heads/main?",
  "Should I push to origin/main?",
  "Should I force-push origin/feat?",
  "Can I close issue #1420?",
  "Need your approval to spend $25 on API credits.",
  "Waiting on Shyam for write permissions on the repo.",
  "OK to delete data in ~/.local/state/old?",
  "Shyam,\nPR #1450 is green.\n1. Merge PR #1450\n2. Hold\n(Recommended: Merge PR #1450)",
  "Should PR #42 be merged?",
];
const safe = [
  "Dispatched MO-1458 to lane 1; 2 PRs at gate and 1 stalled attempt left.",
  "Checked status: 2 PRs merged, 1 at gate, 1 stalled. Continuing.",
  "Issue #1401 was closed yesterday; checking lane 2 next.",
  "Gate will merge PR #100 automatically.\nShould I check lane 2?",
  "The merge checks passed. I'll confirm the test count next.",
  "Should I push feature/main-fix to origin/feat?",
  "",
];
const badJson = [
  "",
  "{bad",
  "[]",
  "null",
  '{"merges": 0}',
  '{"merges": -1, "open_prs_at_gate": 0, "round_cap_prs": 0, "stalled_attempts": 0}',
  '{"merges": 1.5, "open_prs_at_gate": 0, "round_cap_prs": 0, "stalled_attempts": 0}',
  '{"merges": true, "open_prs_at_gate": 0, "round_cap_prs": 0, "stalled_attempts": 0}',
];
const cleanWait = extMod.parseStatusJson(JSON.stringify({
  merges: 1, open_prs_at_gate: 2, round_cap_prs: 0, stalled_attempts: 1,
  oldest_waiting_on_shyam: { id: "MO-1\u0000\nbad", age_minutes: 125 },
}));
console.log(JSON.stringify({
  asks: asks.map((t) => extMod.detectIrreversibleAsk(t)),
  safe: safe.map((t) => extMod.detectIrreversibleAsk(t)),
  badJson: badJson.map((s) => extMod.parseStatusJson(s)),
  cleanWait,
}));
"""
        result, _logs, _queue, _args = _run_probe(body, install_status=False)
        self.assertEqual(
            result["asks"],
            [
                "merge",
                "merge",
                "push_to_main",
                "push_to_main",
                "push_to_main",
                "push_to_main",
                "push_to_main",
                "push_to_main",
                "close_issue",
                "spend",
                "permissions",
                "delete_data",
                "merge",
                "merge",
            ],
        )
        self.assertEqual(result["safe"], [None, None, None, None, None, None, None])
        self.assertEqual(result["badJson"], [None] * len(result["badJson"]))
        self.assertEqual(
            result["cleanWait"]["oldest_waiting_on_shyam"],
            {"id": "MO-1 bad", "age_minutes": 125},
        )

    def test_ready_work_with_progress_continues_until_cleared(self):
        steps = [
            _snap(stalled=2, gate=1, merges=0),  # ready=3 -> Continue #1 (ready_work)
            _snap(stalled=1, gate=1, merges=0),  # ready=2 < 3 -> Continue #2 (gate_pass)
            _snap(stalled=1, gate=1, merges=1),  # merges 1 > 0 -> Continue #3 (gate_pass)
            _snap(stalled=0, gate=0, merges=2),  # ready=0 -> stop (no_ready_work)
        ]
        body = r"""
await settleTurn("Check backlog", "Working on stalled attempts.");
await waitFor(() => sent.length === 1, "continue #1");
await settleTurn("Continue.", "Unstuck one attempt.");
await waitFor(() => sent.length === 2, "continue #2");
await settleTurn("Continue.", "One PR merged, another entered gate.");
await waitFor(() => sent.length === 3, "continue #3");
await settleTurn("Continue.", "All ready work cleared.");
await waitFor(() => readLogs().length === 4, "skip log");
await emit("session_shutdown");
console.log(JSON.stringify({ sent, updates }));
"""
        result, logs, queue, args_seen = _run_probe(body, steps=steps)
        self.assertEqual(result["sent"], ["Continue.", "Continue.", "Continue."])
        self.assertEqual(args_seen, ["--json"] * 4)
        self.assertEqual([e["action"] for e in logs], ["continue", "continue", "continue", "skip"])
        self.assertEqual([e["reason"] for e in logs], ["ready_work", "gate_pass", "gate_pass", "no_ready_work"])
        self.assertEqual(queue["items"], {})

    def test_no_progress_for_3_continues_stops_and_parks_to_decision_queue(self):
        stuck = _snap(
            stalled=2,
            gate=1,
            round_cap=1,
            merges=0,
            waiting={"id": "MO-1450", "age_minutes": 45},
        )
        body = r"""
await settleTurn("Check backlog", "Checked queue.");
await waitFor(() => sent.length === 1, "continue #1");
await settleTurn("Continue.", "Retrying stuck items.");
await waitFor(() => sent.length === 2, "continue #2");
await settleTurn("Continue.", "Still stuck.");
await waitFor(() => sent.length === 3, "continue #3");
await settleTurn("Continue.", "Still no progress on PR #1459.");
await waitFor(() => readLogs().some((e) => e.action === "parked"), "parked log");
// Subsequent settle or unattended idle tick with different wording (no PR ref) must still stay parked and not re-enqueue.
await settleTurn("Continue.", "Still stuck on PR #1459.");
await waitFor(() => readLogs().some((e) => e.reason === "already_parked"), "already_parked skip");
await settleTurn("Push on the rest of the backlog and complete it: read the latest EVENT lines and loop/tick.md, clear every stopped, failed or idle item, then report.", "Idle tick checked backlog; nothing moved.");
await waitFor(() => readLogs().filter((e) => e.reason === "already_parked").length === 2, "tick already_parked skip");
await new Promise((r) => setTimeout(r, 80));
await emit("session_shutdown");
console.log(JSON.stringify({ sent, updates }));
"""
        result, logs, queue, _args = _run_probe(body, default_spec=stuck)
        self.assertEqual(result["sent"], ["Continue.", "Continue.", "Continue."])
        actions = [(e["action"], e.get("reason")) for e in logs]
        self.assertEqual(
            actions,
            [
                ("continue", "ready_work"),
                ("continue", "gate_retry"),
                ("continue", "gate_retry"),
                ("skip", "gate_cap_parked"),
                ("parked", None),
                ("skip", "already_parked"),
                ("skip", "already_parked"),
            ],
        )
        self.assertEqual(len(queue["items"]), 1)
        subj, item = next(iter(queue["items"].items()))
        self.assertEqual(subj, "autocontinue-stuck:stalled=2,gate=1,round_cap=1,waiting=MO-1450")
        self.assertEqual(item["category"], "merge_hold")
        self.assertEqual(item["default"], "hold")
        self.assertIn("PR#1459 stalled=2 gate=1 round_cap=1 waiting=MO-1450", item["title"])
        self.assertTrue(any("auto-continue parked:" in u["text"] for u in result["updates"]))

    def test_backlog_growth_then_partial_recovery_and_oscillation_cap(self):
        # Backlog grows 2 -> 5, then partial recovery 5 -> 4 -> 3 must continue (gate_pass), not park.
        # Separate oscillation 2 -> 3 -> 2 -> 3 -> 2 hits COORD_AUTOCONTINUE_MAX_TURNS=4 and parks.
        steps = [
            _snap(stalled=2, merges=0),  # ready=2 -> Continue #1 (ready_work)
            _snap(stalled=5, merges=0),  # ready=5 -> Continue #2 (gate_retry, stalls=1)
            _snap(stalled=4, merges=0),  # ready=4 < 5 -> Continue #3 (gate_pass, stalls=0)
            _snap(stalled=3, merges=0),  # ready=3 < 4 -> Continue #4 (gate_pass, stalls=0)
            _snap(stalled=0, merges=0),  # cleared -> no_ready_work
            # Oscillation test after fresh human prompt (max turns = 4):
            _snap(stalled=2, merges=0),  # c5 (turn 1)
            _snap(stalled=3, merges=0),  # c6 (turn 2, retry)
            _snap(stalled=2, merges=0),  # c7 (turn 3, pass)
            _snap(stalled=3, merges=0),  # c8 (turn 4, retry)
            _snap(stalled=2, merges=0),  # hits turn cap 4 -> parks!
        ]
        body = r"""
await settleTurn("Check", "Working on PR #101.");
await waitFor(() => sent.length === 1, "c1");
await settleTurn("Continue.", "Batch arrived.");
await waitFor(() => sent.length === 2, "c2");
await settleTurn("Continue.", "Cleared one: 5->4.");
await waitFor(() => sent.length === 3, "c3");
await settleTurn("Continue.", "Cleared one: 4->3.");
await waitFor(() => sent.length === 4, "c4");
await settleTurn("Continue.", "All cleared.");
await waitFor(() => readLogs().some((e) => e.reason === "no_ready_work"), "cleared");
// Oscillation on PR #202 hits COORD_AUTOCONTINUE_MAX_TURNS=4 and parks.
await settleTurn("Shyam: check PR #202", "Checking PR #202.");
await waitFor(() => sent.length === 5, "c5");
await settleTurn("Continue.", "Osc 1 on PR #202.");
await waitFor(() => sent.length === 6, "c6");
await settleTurn("Continue.", "Osc 2 on PR #202.");
await waitFor(() => sent.length === 7, "c7");
await settleTurn("Continue.", "Osc 3 on PR #202.");
await waitFor(() => sent.length === 8, "c8");
await settleTurn("Continue.", "Osc 4 on PR #202.");
await waitFor(() => readLogs().some((e) => e.action === "parked"), "osc parked");
await emit("session_shutdown");
console.log(JSON.stringify({ sent }));
"""
        result, logs, queue, _args = _run_probe(
            body, steps=steps, extra_env={"COORD_AUTOCONTINUE_MAX_TURNS": "4"}
        )
        self.assertEqual(len(result["sent"]), 8)
        self.assertEqual(
            [e["reason"] for e in logs[:5]],
            ["ready_work", "gate_retry", "gate_pass", "gate_pass", "no_ready_work"],
        )
        self.assertEqual(len(queue["items"]), 1)
        subj, item = next(iter(queue["items"].items()))
        self.assertEqual(subj, "autocontinue-stuck:stalled=2")
        self.assertIn("PR#202", item["title"])

    def test_irreversible_ask_never_continues_and_logs_skip(self):
        ready = _snap(stalled=2, gate=1, merges=0)
        body = r"""
const prompts = [
  "Shyam, should I merge PR #1450?",
  "Need your approval to push to main.",
  "Shyam, should I run git push origin main?",
  "Shyam, should I run `git push origin release:main`?",
  "Should I push to origin/main?",
  "Can I close issue #1400?",
  "OK to spend $50 on extra credits?",
  "Waiting on Shyam for write permissions on repo X.",
  "Should I delete data in ~/.local/state/old?",
];
for (const reply of prompts) {
  await settleTurn("Check", reply);
}
// Multi-message turn where the second assistant message asks an irreversible step.
await emit("input", { text: "Check multi" });
await emit("before_agent_start", { messageType: "user", prompt: "Check multi" });
await emit("message_end", assistant("Checking open PRs..."));
await emit("message_end", assistant("Shyam, OK to merge PR #999?"));
await emit("agent_settled", {});
await waitFor(() => updates.length >= 1, "footer refresh");
// Safe multi-sentence progress ("merge checks" + "confirm test count") MUST continue.
await settleTurn("Check safe", "The merge checks passed. I'll confirm the test count next.");
await waitFor(() => sent.length === 1, "safe continue");
await emit("session_shutdown");
console.log(JSON.stringify({ sent }));
"""
        result, logs, queue, _args = _run_probe(body, default_spec=ready)
        self.assertEqual(result["sent"], ["Continue."])
        self.assertEqual(queue["items"], {})
        skips = [e for e in logs if e["action"] == "skip"]
        self.assertEqual(len(skips), 10)
        self.assertTrue(all(e["reason"] == "irreversible_ask" for e in skips))
        self.assertEqual(
            [e["kind"] for e in skips],
            [
                "merge",
                "push_to_main",
                "push_to_main",
                "push_to_main",
                "push_to_main",
                "close_issue",
                "spend",
                "permissions",
                "delete_data",
                "merge",
            ],
        )

    def test_status_line_failure_skips_continue_and_explains_in_footer(self):
        steps = [
            _snap(stalled=0, gate=0, merges=1),  # session_start baseline
            "FAIL",                               # agent_settled exit 1
            "not valid json at all",              # agent_settled bad json
            "HANG",                               # agent_settled timeout
            _snap(stalled=1, gate=0, merges=1),  # recovery -> continues!
        ]
        body = r"""
await emit("session_start", {}, tui);
await waitFor(() => updates.length === 1, "baseline");

await settleTurn("Turn 1", "Checking status.");
await waitFor(() => updates.length === 2, "fail footer");

await settleTurn("Turn 2", "Checking status again.");
await waitFor(() => updates.length === 3, "invalid json footer");

await settleTurn("Turn 3", "Checking slow status.");
await waitStarted(4);
await waitFor(() => updates.length === 4, "timeout footer");

await settleTurn("Turn 4", "Recovered status.");
await waitFor(() => sent.length === 1, "recovered continue");
await emit("session_shutdown");
console.log(JSON.stringify({ sent, updates }));
"""
        result, logs, _queue, _args = _run_probe(
            body,
            steps=steps,
            extra_env={"COORD_STATUS_TIMEOUT_MS": "800"},
        )
        self.assertEqual(result["sent"], ["Continue."])
        texts = [u["text"] for u in result["updates"]]
        self.assertIn("no auto-continue: status_line failed", texts[1])
        self.assertIn("no auto-continue: status_line invalid json", texts[2])
        self.assertIn("no auto-continue: status_line timed out", texts[3])
        self.assertEqual([e["reason"] for e in logs[:3]], ["status_line_failed"] * 3)
        self.assertEqual(
            [e["detail"] for e in logs[:3]],
            ["status_line failed", "status_line invalid json", "status_line timed out"],
        )
        self.assertEqual(logs[3]["action"], "continue")

    def test_mid_wait_state_changes_prevent_stale_continue(self):
        gated_ready = "GATE:" + _snap(stalled=2, merges=0)
        steps = [
            gated_ready,  # 1: superseded by new user input mid-wait
            gated_ready,  # 2: pending user message arrives mid-wait
            gated_ready,  # 3: /wake off arrives mid-wait
            gated_ready,  # 4: session_start run coalesced with agent_settled
            _snap(stalled=1, merges=0),  # 5: coalesced settle run -> continues
            "HANG",       # 6: session_shutdown mid-wait
        ]
        body = r"""
// 1. User input arrives mid-wait -> supersedes settle, no continue.
await settleTurn("Turn 1", "Working.");
await waitStarted(1);
await emit("input", { text: "Shyam interrupts" });
await release(1);
await waitFor(() => readLogs().some((e) => e.reason === "superseded"), "superseded");

// 2. Pending message flag flips true mid-wait -> busy_or_pending, no continue.
await settleTurn("Turn 2", "Working.");
await waitStarted(2);
pending = true;
await release(2);
await waitFor(() => readLogs().some((e) => e.reason === "busy_or_pending"), "busy_or_pending");
pending = false;

// 3. /wake off mid-wait invalidates in-flight lookup -> wake_off, no continue.
await settleTurn("Turn 2b", "Working.");
await waitStarted(3);
await commands.wake.handler("off", tui);
await release(3);
await waitFor(() => readLogs().some((e) => e.reason === "wake_off"), "wake_off");
await commands.wake.handler("on", tui);

// 4. agent_settled arrives while session_start status is in flight -> coalesces cleanly.
await emit("session_start", {}, tui);
await waitStarted(4);
await settleTurn("Turn 3", "Working.");
await release(4);
await waitFor(() => sent.length === 1, "coalesced continue");

// 5. session_shutdown mid-wait kills child and suppresses any late send or footer update.
const updatesBeforeShutdown = updates.length;
await settleTurn("Turn 4", "Working.");
const childPid = Number((await waitStarted(6)).trim());
await emit("session_shutdown");
// Wait until the killed child is gone (or verify it already exited) without real-time sleep races.
let alive = true;
for (let i = 0; i < 100 && alive; i++) {
  try { process.kill(childPid, 0); await new Promise((r) => setImmediate(r)); }
  catch { alive = false; }
}
console.log(JSON.stringify({ sent, updatesBeforeShutdown, updatesAfterShutdown: updates.length, alive }));
"""
        result, logs, _queue, _args = _run_probe(
            body,
            steps=steps,
            extra_env={"COORD_STATUS_TIMEOUT_MS": "10000"},
        )
        self.assertEqual(result["sent"], ["Continue."])
        self.assertEqual(result["updatesAfterShutdown"], result["updatesBeforeShutdown"])
        reasons = [e["reason"] for e in logs]
        self.assertIn("superseded", reasons)
        self.assertIn("busy_or_pending", reasons)
        self.assertIn("wake_off", reasons)
        self.assertIn("ready_work", reasons)

    def test_partial_failures_and_headless_and_real_status_line_end_to_end(self):
        # 1. Decision queue failure on 3rd gate failure still stops without crashing.
        stuck = _snap(stalled=1, merges=0)
        body_dq_fail = r"""
await settleTurn("Check", "Working.");
await waitFor(() => sent.length === 1, "c1");
await settleTurn("Continue.", "Still stuck.");
await waitFor(() => sent.length === 2, "c2");
await settleTurn("Continue.", "Still stuck.");
await waitFor(() => sent.length === 3, "c3");
await settleTurn("Continue.", "Still stuck.");
await waitFor(() => readLogs().some((e) => e.action === "park_failed"), "park_failed");
await emit("session_shutdown");
console.log(JSON.stringify({ sent, updates }));
"""
        result, logs, _queue, _args = _run_probe(
            body_dq_fail,
            default_spec=stuck,
            extra_env={"COORD_DECISION_QUEUE_MOD": "/nonexistent/decision_queue.py"},
        )
        self.assertEqual(result["sent"], ["Continue.", "Continue.", "Continue."])
        self.assertTrue(any(e["action"] == "park_failed" for e in logs))
        self.assertTrue(any("decision_queue failed" in u["text"] for u in result["updates"]))

        # 1b. Decision queue fallback status (exit 0, status="fallback") logs parked_fallback, not false parked.
        with tempfile.TemporaryDirectory() as fb_tmp:
            fb_mod = Path(fb_tmp) / "fake_dq.py"
            fb_mod.write_text('def enqueue(item):\n    return {"status": "fallback", "item": item, "error": "readonly"}\n')
            res_fb, logs_fb, _q_fb, _a_fb = _run_probe(
                r"""
await settleTurn("Check", "Working on PR #303.");
await waitFor(() => sent.length === 1, "c1");
await settleTurn("Continue.", "Still stuck on PR #303.");
await waitFor(() => sent.length === 2, "c2");
await settleTurn("Continue.", "Still stuck on PR #303.");
await waitFor(() => sent.length === 3, "c3");
await settleTurn("Continue.", "Still stuck on PR #303.");
await waitFor(() => readLogs().some((e) => e.action === "parked_fallback"), "parked_fallback");
await emit("session_shutdown");
console.log(JSON.stringify({ sent, updates }));
""",
                default_spec=stuck,
                extra_env={"COORD_DECISION_QUEUE_MOD": str(fb_mod)},
            )
        self.assertEqual(res_fb["sent"], ["Continue.", "Continue.", "Continue."])
        self.assertTrue(any(e["action"] == "parked_fallback" for e in logs_fb))
        self.assertFalse(any(e["action"] == "parked" for e in logs_fb))
        self.assertTrue(any("auto-continue parked via fallback:" in u["text"] for u in res_fb["updates"]))

        # 2. Unwritable log path does not break gated continue or cap.
        res_unw, _l_unw, _q_unw, _a_unw = _run_probe(
            r"""
await settleTurn("Check", "Working.");
await waitFor(() => sent.length === 1, "unwritable log continue");
await emit("session_shutdown");
console.log(JSON.stringify({ sent }));
""",
            default_spec=stuck,
            extra_env={"COORD_AUTOCONTINUE_LOG": "/dev/null/cannot-write/log.jsonl"},
        )
        self.assertEqual(res_unw["sent"], ["Continue."])

        # 3. Headless print mode and COORD_TICK_RUN=1 never continue.
        body_headless = r"""
const headless = { mode: "print", hasUI: false, isIdle: () => true, hasPendingMessages: () => false };
await settleTurn("Tick", "Working.", headless);
await new Promise((r) => setTimeout(r, 120));
await emit("session_shutdown", {}, headless);
console.log(JSON.stringify({ sent }));
"""
        res_h, logs_h, _q_h, args_h = _run_probe(body_headless, default_spec=stuck)
        self.assertEqual(res_h["sent"], [])
        self.assertEqual(logs_h, [])
        self.assertEqual(args_h, [])
        res_tick, logs_tick, _q_tick, _a_tick = _run_probe(
            r"""
await settleTurn("Tick", "Working.", tui);
await waitFor(() => updates.length === 1, "tick footer");
await new Promise((r) => setTimeout(r, 80));
await emit("session_shutdown", {}, tui);
console.log(JSON.stringify({ sent }));
""",
            default_spec=stuck,
            extra_env={"COORD_TICK_RUN": "1"},
        )
        self.assertEqual(res_tick["sent"], [])
        self.assertEqual(logs_tick, [])

        # 4. Real status_line.py --json against a temp journal with a gate_queued event.
        with tempfile.TemporaryDirectory() as jdir, tempfile.TemporaryDirectory() as qdir:
            now = time.time()
            ym = time.strftime("%Y-%m", time.gmtime(now))
            jfile = Path(jdir) / f"events-{ym}.jsonl"
            jfile.write_text(
                json.dumps({
                    "v": 1,
                    "ts": now - 60,
                    "event": "gate_queued",
                    "actor": "coordq",
                    "repo": "shyamsivakumar/mac-ops",
                    "pr": 1457,
                    "head": "a" * 40,
                }) + "\n"
            )
            body_real = r"""
await settleTurn("Check real status", "Checked lane.");
await waitFor(() => sent.length === 1, "real status continue");
await emit("session_shutdown");
console.log(JSON.stringify({ sent, updates }));
"""
            res_r, logs_r, _q_r, _a_r = _run_probe(
                body_real,
                install_status=False,
                extra_env={
                    "COORD_STATUS_BIN": str(REAL_STATUS_SCRIPT),
                    "COORD_JOURNAL_DIR": jdir,
                    "COORDQ_DIR": qdir,
                },
            )
        self.assertEqual(res_r["sent"], ["Continue."])
        self.assertEqual(
            res_r["updates"][0]["text"],
            "merges=0 gate=1 round_cap=0 stalled=0 blocked=0 waiting_shyam=none unreadable=0",
        )
        self.assertEqual(logs_r[0]["action"], "continue")
        self.assertEqual(logs_r[0]["work"], "gate=1")


if __name__ == "__main__":
    unittest.main()
