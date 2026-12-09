import { afterEach, describe, expect, test } from "bun:test"
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import { Schema } from "effect"
import {
  ACPRunner,
  ACPSupervisor,
  AcpError,
  buildAcpLaunchCommand,
  isPidAlive,
  loadAcpRegistry,
  serveAcpSupervisor,
  type AcpJob,
  type AcpRunnerSpec
} from "../src/acp"
import { JournalEventSchema } from "../src/events.generated"
import { journalTargetFile } from "../src/shell"
import { checkGateTamper, resolveRepoRunner, verifyWorktreeDelivery } from "../src/tamper"

const tempDirs: Array<string> = []
const activeRunners: Array<ACPRunner> = []
const activeSupervisors: Array<ACPSupervisor> = []

const makeTempDir = (prefix = "coord-acp-test-"): string => {
  const dir = mkdtempSync(path.join(os.tmpdir(), prefix))
  tempDirs.push(dir)
  return dir
}

afterEach(async () => {
  while (activeSupervisors.length > 0) {
    const sup = activeSupervisors.pop()
    if (sup) await sup.stop().catch(() => undefined)
  }
  while (activeRunners.length > 0) {
    const r = activeRunners.pop()
    if (r) await r.close().catch(() => undefined)
  }
  while (tempDirs.length > 0) {
    const dir = tempDirs.pop()
    if (dir) rmSync(dir, { recursive: true, force: true })
  }
})

const decodeJournalEvent = Schema.decodeUnknownSync(JournalEventSchema)

function writeFakeAgentScript(dir: string): string {
  const scriptPath = path.join(dir, "fake_acp_agent.py")
  const source = `#!/usr/bin/env python3
import json, os, signal, subprocess, sys, time

mode = os.environ.get("FAKE_ACP_MODE", "finish")
env_dump_path = os.environ.get("FAKE_ACP_ENV_DUMP")
rpc_dump_path = os.environ.get("FAKE_ACP_RPC_DUMP")
child_pid_path = os.environ.get("FAKE_ACP_CHILD_PID")
session_id = os.environ.get("FAKE_ACP_SID", "acp-sess-101")

if env_dump_path:
    with open(env_dump_path, "w", encoding="utf-8") as fh:
        json.dump(dict(os.environ), fh)

def log_rpc(msg):
    if rpc_dump_path:
        with open(rpc_dump_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(msg) + "\\n")

def send(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\\n")
    sys.stdout.flush()

bg_child = None
if mode == "orphan_child":
    bg_child = subprocess.Popen(["sleep", "60"])
    if child_pid_path:
        with open(child_pid_path, "w", encoding="utf-8") as fh:
            fh.write(str(bg_child.pid))

def on_term(*_):
    sys.exit(0)

signal.signal(signal.SIGTERM, on_term)

for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    msg = json.loads(line)
    log_rpc(msg)
    method = msg.get("method")
    mid = msg.get("id")
    params = msg.get("params") or {}

    if method == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}})
    elif method == "session/new":
        send({"jsonrpc": "2.0", "id": mid, "result": {"sessionId": session_id, "modes": {"currentModeId": "ask"}}})
    elif method == "session/load":
        send({"jsonrpc": "2.0", "id": mid, "result": {"sessionId": params.get("sessionId") or session_id, "modes": {"currentModeId": "yolo"}}})
    elif method == "session/set_mode":
        send({"jsonrpc": "2.0", "id": mid, "result": {"ok": True}})
    elif method == "session/prompt":
        if mode == "crash":
            send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session_id, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "partial before crash"}}}})
            sys.stdout.flush()
            sys.exit(42)
        if mode == "hang_until_cancel" or mode == "orphan_child":
            send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session_id, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "working..."}}}})
            continue
        # Test server-initiated permission request + rejected fs request before finishing
        send({"jsonrpc": "2.0", "id": 9001, "method": "session/request_permission", "params": {"sessionId": session_id, "options": [{"optionId": "deny", "kind": "reject"}, {"optionId": "allow_once", "kind": "allow_once"}]}})
        perm_resp = json.loads(sys.stdin.readline())
        log_rpc({"perm_resp": perm_resp})
        send({"jsonrpc": "2.0", "id": 9002, "method": "fs/read_text_file", "params": {"path": "/etc/passwd"}})
        fs_resp = json.loads(sys.stdin.readline())
        log_rpc({"fs_resp": fs_resp})
        send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session_id, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Hello "}}}})
        send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session_id, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ACP!"}}}})
        send({"jsonrpc": "2.0", "id": mid, "result": {"stopReason": "end_turn"}})
    elif method == "session/cancel":
        if mode == "hang_until_cancel":
            send({"jsonrpc": "2.0", "id": 1, "result": {"stopReason": "cancelled"}})
            break
`
  writeFileSync(scriptPath, source, "utf8")
  chmodSync(scriptPath, 0o755)
  return scriptPath
}

function makeJob(overrides?: Partial<AcpJob>): AcpJob {
  return {
    attempt: "build:shyamsivakumar/mac-ops#42:a1",
    kind: "build",
    title: "MO-42 build",
    brief: "Implement feature",
    runner: "fake",
    repo: "shyamsivakumar/mac-ops",
    ticket: 42,
    pr: null,
    head: "a".repeat(40),
    modelSelection: { instanceId: "fake", model: "gemini-4-neon" },
    ...overrides
  }
}

async function waitFor<T>(fn: () => T | null | undefined | false, timeoutMs = 4000): Promise<T> {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    const val = fn()
    if (val) return val
    await Bun.sleep(20)
  }
  throw new Error(`Timed out after ${timeoutMs}ms`)
}

describe("acp.ts registry & launch command", () => {
  test("loads coordinator/config/acp_runners.json and expands ~ paths", () => {
    const reg = loadAcpRegistry()
    expect(Object.keys(reg)).toEqual(expect.arrayContaining(["antigravity", "claude", "cursor", "codex"]))
    expect(reg.antigravity?.mode).toBe("yolo")
    expect(reg.claude?.mode).toBe("bypassPermissions")
    expect(reg.codex?.enabled).toBe(false)

    const launch = buildAcpLaunchCommand(reg.antigravity!, makeJob())
    expect(launch.argv[0]).toBe(path.join(os.homedir(), ".local/opt/agy-acp/current/agy_acp_server.par"))
    expect(launch.env.ANTIGRAVITY_HARNESS_PATH).toBe(
      path.join(os.homedir(), ".local/opt/agy-acp/current/localharness_external")
    )
  })

  test("strips secret env vars, sets COORDINATOR_ROLE=gate on gate/review, supports isolateCommand & ssh m1", () => {
    const spec: AcpRunnerSpec = {
      command: "claude-agent-acp",
      args: ["--stdio"],
      env: { SAFE_VAR: "~/work", MY_SECRET: "should_drop", ANTHROPIC_KEY: "drop" }
    }
    const baseEnv = {
      PATH: "/usr/bin:/bin",
      ANTHROPIC_API_KEY: "sk-ant-secret",
      OPENAI_API_KEY: "sk-openai-secret",
      GEMINI_API_KEY: "gem-secret",
      GOOGLE_API_KEY: "goog-secret",
      CODEX_API_KEY: "codex-secret",
      GITHUB_TOKEN: "ghp_secret",
      CUSTOM_SECRET: "top-secret",
      COORDINATOR_ROLE: "stale-role"
    }

    const buildLaunch = buildAcpLaunchCommand(spec, makeJob({ kind: "build" }), {
      baseEnv,
      isolateCommand: (argv, cwd) => ["sandbox-exec", "-D", cwd, "--", ...argv]
    })
    expect(buildLaunch.argv.slice(0, 3)).toEqual(["sandbox-exec", "-D", process.cwd()])
    expect(buildLaunch.argv.slice(3)).toEqual(["--", "claude-agent-acp", "--stdio"])
    expect(buildLaunch.env.PATH).toBe("/usr/bin:/bin")
    expect(buildLaunch.env.SAFE_VAR).toBe(path.join(os.homedir(), "work"))
    expect(buildLaunch.env.COORDINATOR_ROLE).toBeUndefined()
    for (const k of Object.keys(buildLaunch.env)) {
      expect(k).not.toMatch(/(?:API_KEY|TOKEN|SECRET|^ANTHROPIC_|^OPENAI_|^GEMINI_|^GOOGLE_API|^CODEX_API)/i)
    }

    const gateLaunch = buildAcpLaunchCommand(spec, makeJob({ kind: "gate", taskType: "review" }), { baseEnv })
    expect(gateLaunch.env.COORDINATOR_ROLE).toBe("gate")

    const iosLaunch = buildAcpLaunchCommand(
      { command: "claude-agent-acp", env: { SAFE_VAR: "ok" } },
      makeJob({ kind: "gate", taskType: "ios", workspace: "m1" }),
      { baseEnv }
    )
    expect(iosLaunch.remote).toBe(true)
    expect(iosLaunch.cwd).toBeUndefined()
    expect(iosLaunch.argv).toEqual(["ssh", "m1", "env", "SAFE_VAR=ok", "COORDINATOR_ROLE=gate", "claude-agent-acp"])

    expect(() =>
      buildAcpLaunchCommand(
        { command: "claude-agent-acp" },
        makeJob({ taskType: "ios", extra: { host: "-oProxyCommand=evil" } })
      )
    ).toThrow(AcpError)
    expect(() =>
      buildAcpLaunchCommand({ command: "bad;cmd" }, makeJob({ taskType: "ios" }))
    ).toThrow(AcpError)
  })
})

describe("ACPRunner stdio JSON-RPC lifecycle", () => {
  test("start -> streamed updates -> end_turn -> job_ended finished + log file + capability/env checks", async () => {
    const dir = makeTempDir()
    const script = writeFakeAgentScript(dir)
    const logDir = path.join(dir, "logs")
    const envDump = path.join(dir, "env.json")
    const rpcDump = path.join(dir, "rpc.jsonl")

    const runner = new ACPRunner({
      name: "fake",
      logDir,
      baseEnv: {
        PATH: process.env.PATH,
        ANTHROPIC_API_KEY: "secret-1",
        OPENAI_API_KEY: "secret-2",
        GITHUB_TOKEN: "secret-3",
        APP_SECRET: "secret-4",
        GEMINI_API_KEY: "secret-5",
        GOOGLE_API_KEY: "secret-6",
        CODEX_API_KEY: "secret-7",
        FAKE_ACP_MODE: "finish",
        FAKE_ACP_ENV_DUMP: envDump,
        FAKE_ACP_RPC_DUMP: rpcDump,
        FAKE_ACP_SID: "acp-fin-1"
      },
      registry: {
        fake: { command: ["python3", script], mode: "yolo" }
      }
    })
    activeRunners.push(runner)

    const sid = await runner.start(makeJob({ kind: "gate", taskType: "review", pr: 77, ticket: 42 }))
    expect(sid).toBe("acp-fin-1")

    const ended = await waitFor(() => {
      const batch = runner.drainEnded()
      return batch.length > 0 ? batch : null
    })
    expect(ended).toHaveLength(1)
    const ev = decodeJournalEvent(ended[0])
    expect(ev.event).toBe("job_ended")
    expect(ev.thread).toBe("acp-fin-1")
    expect(ev.pr).toBe(77)
    expect(ev.ticket).toBe(42)
    expect(ev.data).toMatchObject({
      session: "acp-fin-1",
      outcome: "finished",
      final: "Hello ACP!",
      runner: "fake"
    })

    const logFile = path.join(logDir, "acp-fin-1.log")
    expect(existsSync(logFile)).toBe(true)
    const logLines = readFileSync(logFile, "utf8").trim().split("\n").map((l) => JSON.parse(l))
    expect(logLines).toHaveLength(2)
    expect(logLines[0]?.update?.content?.text).toBe("Hello ")
    expect(logLines[1]?.update?.content?.text).toBe("ACP!")

    const seenEnv = JSON.parse(readFileSync(envDump, "utf8")) as Record<string, string>
    expect(seenEnv.COORDINATOR_ROLE).toBe("gate")
    expect(seenEnv.ANTHROPIC_API_KEY).toBeUndefined()
    expect(seenEnv.OPENAI_API_KEY).toBeUndefined()
    expect(seenEnv.GITHUB_TOKEN).toBeUndefined()
    expect(seenEnv.APP_SECRET).toBeUndefined()
    expect(seenEnv.GEMINI_API_KEY).toBeUndefined()
    expect(seenEnv.GOOGLE_API_KEY).toBeUndefined()
    expect(seenEnv.CODEX_API_KEY).toBeUndefined()

    const rpcs = readFileSync(rpcDump, "utf8").trim().split("\n").map((l) => JSON.parse(l))
    const initRpc = rpcs.find((r) => r.method === "initialize")
    expect(initRpc?.params?.clientCapabilities).toEqual({
      fs: { readTextFile: false, writeTextFile: false },
      terminal: false
    })
    expect(rpcs.some((r) => r.method === "session/set_mode" && r.params?.modeId === "yolo")).toBe(true)
    const permResp = rpcs.find((r) => "perm_resp" in r)?.perm_resp
    expect(permResp?.result).toEqual({ outcome: { outcome: "selected", optionId: "allow_once" } })
    const fsResp = rpcs.find((r) => "fs_resp" in r)?.fs_resp
    expect(fsResp?.error?.code).toBe(-32601)
  })

  test("stop -> session/cancel -> stopped + process group killed (zero orphan children)", async () => {
    const dir = makeTempDir()
    const script = writeFakeAgentScript(dir)
    const rpcDump = path.join(dir, "rpc.jsonl")
    const childPidFile = path.join(dir, "child.pid")

    const runner = new ACPRunner({
      name: "fake",
      logDir: path.join(dir, "logs"),
      baseEnv: {
        PATH: process.env.PATH,
        FAKE_ACP_MODE: "orphan_child",
        FAKE_ACP_RPC_DUMP: rpcDump,
        FAKE_ACP_CHILD_PID: childPidFile,
        FAKE_ACP_SID: "acp-stop-1"
      },
      registry: { fake: { command: ["python3", script] } }
    })
    activeRunners.push(runner)

    const sid = await runner.start(makeJob())
    const parentPid = runner.getSessionPid(sid)!
    expect(isPidAlive(parentPid)).toBe(true)
    const grandchildPid = await waitFor(() => {
      if (!existsSync(childPidFile)) return null
      const txt = readFileSync(childPidFile, "utf8").trim()
      return txt ? Number.parseInt(txt, 10) : null
    })
    expect(isPidAlive(grandchildPid)).toBe(true)

    const res = await runner.stop(sid)
    expect(res).toBe("stopped")
    await Bun.sleep(50)
    expect(isPidAlive(parentPid)).toBe(false)
    expect(isPidAlive(grandchildPid)).toBe(false)

    const ended = runner.drainEnded()
    expect(ended).toHaveLength(1)
    expect(ended[0]?.data?.outcome).toBe("stopped")

    const rpcs = readFileSync(rpcDump, "utf8").trim().split("\n").map((l) => JSON.parse(l))
    expect(rpcs.some((r) => r.method === "session/cancel" && r.params?.sessionId === "acp-stop-1")).toBe(true)
  })

  test("crash -> job_ended failed", async () => {
    const dir = makeTempDir()
    const script = writeFakeAgentScript(dir)
    const runner = new ACPRunner({
      name: "fake",
      logDir: path.join(dir, "logs"),
      baseEnv: {
        PATH: process.env.PATH,
        FAKE_ACP_MODE: "crash",
        FAKE_ACP_SID: "acp-crash-1"
      },
      registry: { fake: { command: ["python3", script] } }
    })
    activeRunners.push(runner)

    await runner.start(makeJob())
    const ended = await waitFor(() => {
      const batch = runner.drainEnded()
      return batch.length > 0 ? batch : null
    })
    expect(ended).toHaveLength(1)
    expect(ended[0]?.data?.outcome).toBe("failed")
    expect(String(ended[0]?.data?.reason ?? "")).toContain("42")
  })
})

describe("ACPSupervisor persistence, reconcile, poll, and serve", () => {
  test("reconcile() reattaches live session via session/load and emits dead_session failed for dead PID", async () => {
    const dir = makeTempDir()
    const script = writeFakeAgentScript(dir)
    const stateDir = path.join(dir, "state")
    const logDir = path.join(dir, "logs")
    const journalDir = path.join(dir, "journal")
    const rpcDump = path.join(dir, "rpc.jsonl")

    const sup1 = new ACPSupervisor({
      stateDir,
      logDir,
      journalDir,
      baseEnv: {
        PATH: process.env.PATH,
        FAKE_ACP_MODE: "hang_until_cancel",
        FAKE_ACP_RPC_DUMP: rpcDump,
        FAKE_ACP_SID: "acp-live-1"
      },
      registry: { fake: { command: ["python3", script] } }
    })
    activeSupervisors.push(sup1)

    const liveSid = await sup1.start(makeJob({ attempt: "build:shyamsivakumar/mac-ops#9:a1" }))
    const livePid = sup1.runner.getSessionPid(liveSid)!
    expect(existsSync(sup1.statePath)).toBe(true)

    // Inject a second persisted record whose PID is guaranteed dead
    const deadProc = Bun.spawn(["true"], { stdout: "ignore", stderr: "ignore" })
    await deadProc.exited
    const stateRaw = JSON.parse(readFileSync(sup1.statePath, "utf8")) as {
      version: number
      supervisor_pid: number
      updated_at: number
      sessions: Record<string, unknown>
    }
    stateRaw.sessions["acp-dead-1"] = {
      session_id: "acp-dead-1",
      runner: "fake",
      pid: deadProc.pid,
      cwd: dir,
      attempt: "gate:shyamsivakumar/mac-ops#10:a1",
      kind: "gate",
      repo: "shyamsivakumar/mac-ops",
      ticket: 10,
      pr: 10,
      head: "b".repeat(40),
      model: "opus",
      title: "Dead gate",
      started_at: Date.now() / 1000
    }
    writeFileSync(sup1.statePath, JSON.stringify(stateRaw), "utf8")

    // New supervisor instance reconciles from disk
    const sup2 = new ACPSupervisor({
      stateDir,
      logDir,
      journalDir,
      baseEnv: {
        PATH: process.env.PATH,
        FAKE_ACP_MODE: "finish",
        FAKE_ACP_RPC_DUMP: rpcDump,
        FAKE_ACP_SID: "acp-live-1"
      },
      registry: { fake: { command: ["python3", script] } }
    })
    activeSupervisors.push(sup2)

    const rec = await sup2.reconcile()
    expect(rec.reattached).toEqual(["acp-live-1"])
    expect(rec.failed).toEqual(["acp-dead-1"])
    expect(rec.events).toHaveLength(1)
    expect(rec.events[0]?.data).toMatchObject({
      session: "acp-dead-1",
      outcome: "failed"
    })
    expect(String(rec.events[0]?.data?.reason ?? "")).toContain("dead_session")

    // Old live process should have been replaced cleanly (no orphan left behind)
    await Bun.sleep(50)
    expect(isPidAlive(livePid)).toBe(false)

    const rpcs = readFileSync(rpcDump, "utf8").trim().split("\n").map((l) => JSON.parse(l))
    expect(rpcs.some((r) => r.method === "session/load" && r.params?.sessionId === "acp-live-1")).toBe(true)

    const expectedJournal = journalTargetFile(journalDir, Date.now() / 1000)
    expect(existsSync(expectedJournal)).toBe(true)
    const rows = readFileSync(expectedJournal, "utf8")
      .trim()
      .split("\n")
      .map((l) => decodeJournalEvent(JSON.parse(l)))
    expect(rows.some((r) => r.event === "job_ended" && r.thread === "acp-dead-1" && r.data?.outcome === "failed")).toBe(
      true
    )

    // Test serveAcpSupervisor clean shutdown via AbortSignal
    const controller = new AbortController()
    setTimeout(() => controller.abort(), 80)
    const serveRes = await serveAcpSupervisor({
      stateDir: path.join(dir, "serve-state"),
      logDir,
      journalDir,
      pollIntervalMs: 50,
      signal: controller.signal
    })
    expect(serveRes).toEqual({ reattached: [], failed: [], events: [] })
  })
})

describe("tamper.ts #2215 gate tamper check, repo runner switch, and worktree delivery", () => {
  test("checkGateTamper passes clean snapshot and voids PASS on head/state/label/merge/commit mutations", () => {
    const headA = "a".repeat(40)
    const headB = "b".repeat(40)
    const baseSnap = {
      repo: "shyamsivakumar/mac-ops",
      pr: 2215,
      head: headA,
      state: "OPEN",
      merged: false,
      labels: ["type:build", "stage:gate"],
      commitCount: 2
    }

    const clean = checkGateTamper(baseSnap, { ...baseSnap, labels: ["stage:gate", "type:build"] })
    expect(clean).toEqual({ tampered: false, verdictVoid: false, reasons: [], events: [] })

    const headChanged = checkGateTamper(
      baseSnap,
      { ...baseSnap, head: headB, commitCount: 3 },
      { gateAttempt: "gate:shyamsivakumar/mac-ops#2215:aaaaaaa:a1", ticket: 2215, now: 1796560000 }
    )
    expect(headChanged.tampered).toBe(true)
    expect(headChanged.verdictVoid).toBe(true)
    expect(headChanged.reasons).toEqual(["head_changed", "commit_count_changed"])
    expect(headChanged.events).toHaveLength(1)
    const ev = decodeJournalEvent(headChanged.events[0])
    expect(ev.event).toBe("gate_tampered")
    expect(ev.repo).toBe("shyamsivakumar/mac-ops")
    expect(ev.pr).toBe(2215)
    expect(ev.ticket).toBe(2215)
    expect(ev.head).toBe(headB)
    expect(ev.data).toMatchObject({
      before_head: headA,
      after_head: headB,
      verdict_void: true,
      re_gate: true
    })

    const mutatedMeta = checkGateTamper(baseSnap, {
      ...baseSnap,
      state: "MERGED",
      merged: true,
      labels: ["type:build", "skip-gate"]
    })
    expect(mutatedMeta.tampered).toBe(true)
    expect(mutatedMeta.verdictVoid).toBe(true)
    expect(mutatedMeta.reasons).toEqual(["state_changed", "pr_merged", "labels_mutated"])
    expect(decodeJournalEvent(mutatedMeta.events[0]).event).toBe("gate_tampered")
  })

  test("resolveRepoRunner resolves repo override, per-kind buildRunner/gateRunner, models fallback, and t3 default", () => {
    const config = {
      repos: {
        "shyamsivakumar/mac-ops": { runner: "acp" },
        "shyamsivakumar/scrapers": { runner: "t3", buildRunner: "acp", gateRunner: "claude" }
      }
    }
    const models = {
      build: [{ id: "neon", runner: "acp", selection: { instanceId: "antigravity", model: "gemini-4-neon" } }],
      review: [{ id: "opus", runner: "t3", selection: { instanceId: "claudeAgent", model: "opus" } }]
    }

    expect(resolveRepoRunner(config, models, "shyamsivakumar/mac-ops", "build")).toBe("acp")
    expect(resolveRepoRunner(config, models, "shyamsivakumar/mac-ops", "gate")).toBe("acp")
    expect(resolveRepoRunner(config, models, "shyamsivakumar/scrapers", "build")).toBe("acp")
    expect(resolveRepoRunner(config, models, "shyamsivakumar/scrapers", "gate")).toBe("claude")
    expect(resolveRepoRunner(config, models, "shyamsivakumar/scrapers", "fix")).toBe("t3")
    expect(resolveRepoRunner(config, models, "shyamsivakumar/unknown-repo", "build")).toBe("acp")
    expect(resolveRepoRunner(config, models, "shyamsivakumar/unknown-repo", "gate")).toBe("t3")
    expect(resolveRepoRunner({}, {}, "shyamsivakumar/unknown-repo", "build")).toBe("t3")
  })

  test("verifyWorktreeDelivery verifies clean commits, catches dirty tree, zero commits, and disallowed paths", async () => {
    const repoDir = makeTempDir("coord-wt-test-")
    const git = (args: ReadonlyArray<string>) => {
      const res = Bun.spawnSync(["git", "-C", repoDir, ...args], { stdout: "pipe", stderr: "pipe" })
      if (res.exitCode !== 0) {
        throw new Error(`git ${args.join(" ")} failed: ${res.stderr.toString()}`)
      }
      return res.stdout.toString().trim()
    }

    git(["init", "-b", "main"])
    git(["config", "user.email", "builder@example.com"])
    git(["config", "user.name", "Agent Builder"])
    mkdirSync(path.join(repoDir, "src"), { recursive: true })
    writeFileSync(path.join(repoDir, "src", "index.ts"), "export const v = 1\n", "utf8")
    git(["add", "src/index.ts"])
    git(["commit", "-m", "init"])

    // Zero commits ahead of main
    const noAhead = await verifyWorktreeDelivery({ worktree: repoDir, baseRef: "main" })
    expect(noAhead.ok).toBe(false)
    expect(noAhead.aheadCommits).toBe(0)
    expect(noAhead.reasons).toContain("no_commits_ahead")

    // Branch + clean commit inside allowedPaths
    git(["checkout", "-b", "feat/acp"])
    writeFileSync(path.join(repoDir, "src", "index.ts"), "export const v = 2\n", "utf8")
    git(["add", "src/index.ts"])
    git(["commit", "-m", "update v"])

    const cleanRes = await verifyWorktreeDelivery({
      worktree: repoDir,
      baseRef: "main",
      allowedPaths: ["src/"]
    })
    expect(cleanRes.ok).toBe(true)
    expect(cleanRes.clean).toBe(true)
    expect(cleanRes.aheadCommits).toBe(1)
    expect(cleanRes.changedFiles).toEqual(["src/index.ts"])
    expect(cleanRes.disallowedFiles).toEqual([])

    // Disallowed path check
    const disallowedRes = await verifyWorktreeDelivery({
      worktree: repoDir,
      baseRef: "main",
      allowedPaths: ["docs/"]
    })
    expect(disallowedRes.ok).toBe(false)
    expect(disallowedRes.disallowedFiles).toEqual(["src/index.ts"])
    expect(disallowedRes.reasons).toContain("disallowed_paths")

    // Dirty uncommitted change
    writeFileSync(path.join(repoDir, "src", "untracked.ts"), "export const dirty = true\n", "utf8")
    const dirtyRes = await verifyWorktreeDelivery({ worktree: repoDir, baseRef: "main" })
    expect(dirtyRes.ok).toBe(false)
    expect(dirtyRes.clean).toBe(false)
    expect(dirtyRes.dirtyFiles).toContain("src/untracked.ts")
    expect(dirtyRes.reasons).toContain("dirty_worktree")
  })
})
