import { afterEach, describe, expect, test } from "bun:test"
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import { Schema } from "effect"
import {
  ACPRunner,
  ACPSupervisor,
  AcpError,
  AcpSession,
  buildAcpLaunchCommand,
  isPidAlive,
  loadAcpRegistry,
  makeAcpAdapter,
  resolveAcpConfigPath,
  serveAcpSupervisor,
  type AcpJob,
  type AcpRunnerSpec
} from "../src/acp"
import { JournalEventSchema } from "../src/events.generated"
import { DEFAULT_BUILDER_HOME } from "../src/sandbox"
import { journalTargetFile, makeRealAdapters, type T3LaunchResult } from "../src/shell"
import { checkGateTamper, verifyWorktreeDelivery } from "../src/tamper"
import { isGateKind } from "../src/util"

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
import json, os, signal, subprocess, sys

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

    if method == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": 1, "agentCapabilities": {}}})
    elif method == "session/new":
        send({"jsonrpc": "2.0", "id": mid, "result": {"sessionId": session_id, "modes": {"currentModeId": "ask"}}})
    elif method == "session/set_mode":
        send({"jsonrpc": "2.0", "id": mid, "result": {"ok": True}})
    elif method == "session/prompt":
        if mode == "crash":
            send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session_id, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "partial before crash"}}}})
            sys.stdout.flush()
            sys.exit(42)
        if mode == "hang_until_cancel" or mode == "orphan_child" or mode == "stay_open_after_turn":
            send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session_id, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "working..."}}}})
            if mode == "stay_open_after_turn":
                send({"jsonrpc": "2.0", "id": mid, "result": {"stopReason": "end_turn"}})
            continue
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

if mode == "stay_open_after_turn":
    log_rpc({"stdin_eof": True})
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

describe("acp.ts registry, config resolution, isolation & launch command", () => {
  test("loads coordinator/config/acp_runners.json with claude, codex, and cursor enabled (antigravity disabled) and expands ~ paths", () => {
    const cfgPath = resolveAcpConfigPath()
    expect(cfgPath.endsWith(path.join("coordinator", "config", "acp_runners.json"))).toBe(true)
    expect(existsSync(cfgPath)).toBe(true)

    const reg = loadAcpRegistry()
    expect(Object.keys(reg)).toEqual(expect.arrayContaining(["antigravity", "claude", "cursor", "codex"]))
    expect(reg.claude?.mode).toBe("bypassPermissions")
    expect(reg.claude?.enabled).toBe(true)
    expect(reg.codex?.mode).toBe("agent-full-access")
    expect(reg.codex?.enabled).toBe(true)
    expect(reg.codex?.note).toBeUndefined()
    expect(reg.codex?.manifest?.delivers).toEqual(["build", "fix", "gate", "review"])
    expect(reg.antigravity?.enabled).toBe(false)
    expect(reg.antigravity?.manifest?.delivers).toEqual(["build", "fix", "gate", "review"])
    expect(reg.cursor?.enabled).toBe(true)
    expect(reg.cursor?.manifest?.delivers).toEqual(["build", "fix", "gate", "review"])

    const launch = buildAcpLaunchCommand(reg.antigravity!, makeJob())
    expect(launch.argv[0]).toBe(path.join(os.homedir(), ".local/opt/agy-acp/current/agy_acp_server.par"))
    expect(launch.env.ANTIGRAVITY_HARNESS_PATH).toBe(
      path.join(os.homedir(), ".local/opt/agy-acp/current/localharness_external")
    )
  })

  test("MAC_OPS_ROOT with acp_runners.json but no tickets.json resolves to that file", () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "acp-root-"))
    const cfg = path.join(root, "coordinator", "config", "acp_runners.json")
    mkdirSync(path.dirname(cfg), { recursive: true })
    writeFileSync(cfg, "{}")
    const prev = process.env.MAC_OPS_ROOT
    process.env.MAC_OPS_ROOT = root
    try {
      expect(resolveAcpConfigPath()).toBe(cfg)
    } finally {
      if (prev === undefined) delete process.env.MAC_OPS_ROOT
      else process.env.MAC_OPS_ROOT = prev
      rmSync(root, { recursive: true, force: true })
    }
  })

  test("isGateKind classifies kinds the same as the old REVIEW_KINDS check", () => {
    const old = (kind?: string | null, taskType?: string | null): boolean =>
      new Set(["gate", "review", "prereview", "vote"]).has((kind ?? "").trim().toLowerCase()) ||
      (taskType ?? "").trim().toLowerCase() === "review"
    const cases: Array<[string | null, string | null, boolean]> = [
      ["gate", null, true], ["review", null, true], ["prereview", null, true], ["vote", null, true],
      ["GATE", null, true], ["build", null, false], ["fix", null, false], [null, null, false],
      ["build", "review", true], ["build", "build", false], ["", "Review", true]
    ]
    for (const [kind, taskType, want] of cases) {
      expect(isGateKind(kind, taskType)).toBe(want)
      expect(old(kind, taskType)).toBe(want)
    }
  })

  test("strips secret env vars via stripSecretEnv, sets COORDINATOR_ROLE=gate, expands runnerHome & skips isDir under isolateCommand", () => {
    const spec: AcpRunnerSpec = {
      command: "~/.local/bin/claude-agent-acp",
      args: ["--config", "~/.claude/cfg.json"],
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

    const builderWorktree = "/Users/agent-builder/worktrees/nonexistent-700-dir"
    let receivedJob: AcpJob | null | undefined
    const buildLaunch = buildAcpLaunchCommand(spec, makeJob({ kind: "build", cwd: builderWorktree }), {
      baseEnv,
      isolateCommand: (argv, cwd, job) => {
        receivedJob = job
        return ["sudo", "-u", "agent-builder", "--cwd", cwd, "--", ...argv]
      }
    })
    expect(receivedJob?.attempt).toBe("build:shyamsivakumar/mac-ops#42:a1")
    expect(buildLaunch.cwd).toBe("/")
    expect(buildLaunch.argv).toEqual([
      "sudo",
      "-u",
      "agent-builder",
      "--cwd",
      builderWorktree,
      "--",
      path.join(DEFAULT_BUILDER_HOME, ".local/bin/claude-agent-acp"),
      "--config",
      path.join(DEFAULT_BUILDER_HOME, ".claude/cfg.json")
    ])
    expect(buildLaunch.env.PATH).toBe("/usr/bin:/bin")
    expect(buildLaunch.env.SAFE_VAR).toBe(path.join(DEFAULT_BUILDER_HOME, "work"))
    expect(buildLaunch.env.COORDINATOR_ROLE).toBeUndefined()
    for (const k of Object.keys(buildLaunch.env)) {
      expect(k).not.toMatch(/(?:API_KEY|_TOKEN|SECRET|ANTHROPIC_|OPENAI_|GEMINI_|GOOGLE_API|CODEX_API)/i)
    }

    const customHomeLaunch = buildAcpLaunchCommand(spec, makeJob({ kind: "gate", taskType: "review" }), {
      baseEnv,
      runnerHome: "/tmp/custom-runner-home",
      isolateCommand: (argv, cwd) => ["wrap", cwd, ...argv]
    })
    expect(customHomeLaunch.env.COORDINATOR_ROLE).toBe("gate")
    expect(customHomeLaunch.env.SAFE_VAR).toBe("/tmp/custom-runner-home/work")
    expect(customHomeLaunch.argv.slice(2)).toEqual([
      "/tmp/custom-runner-home/.local/bin/claude-agent-acp",
      "--config",
      "/tmp/custom-runner-home/.claude/cfg.json"
    ])
  })

  test("ACPRunner rejects enabled:false explicit runner and selects enabled fallback (preferring claude)", async () => {
    const dir = makeTempDir()
    const script = writeFakeAgentScript(dir)
    const rpcDump = path.join(dir, "rpc.jsonl")

    const runnerWithDisabled = new ACPRunner({
      name: "acp",
      logDir: path.join(dir, "logs"),
      baseEnv: { PATH: process.env.PATH, FAKE_ACP_RPC_DUMP: rpcDump, FAKE_ACP_SID: "acp-fb-1" },
      registry: {
        antigravity: { command: ["python3", script], enabled: false },
        cursor: { command: ["python3", script], enabled: false },
        codex: { command: ["python3", script], enabled: false },
        claude: { command: ["python3", script], enabled: true }
      }
    })
    activeRunners.push(runnerWithDisabled)

    await expect(runnerWithDisabled.start(makeJob({ runner: "codex" }))).rejects.toMatchObject({
      code: "runner_disabled"
    })
    await expect(runnerWithDisabled.start(makeJob({ runner: "antigravity" }))).rejects.toMatchObject({
      code: "runner_disabled"
    })

    // Fallback when job.runner is generic "acp" picks enabled "claude"
    const sid = await runnerWithDisabled.start(
      makeJob({ runner: "acp", modelSelection: { instanceId: "claudeAgent", model: "opus" } })
    )
    expect(sid).toBe("acp-fb-1")
    expect(runnerWithDisabled.getSessionMeta(sid)?.runner).toBe("claude")
    await waitFor(() => (runnerWithDisabled.drainEnded().length > 0 ? true : null))

    // When claude (and other default runners) are disabled, picks first remaining enabled runner
    const fallbackRunner = new ACPRunner({
      name: "acp",
      logDir: path.join(dir, "logs2"),
      baseEnv: { PATH: process.env.PATH, FAKE_ACP_SID: "acp-fb-2" },
      registry: {
        antigravity: { command: ["python3", script], enabled: false },
        cursor: { command: ["python3", script], enabled: false },
        codex: { command: ["python3", script], enabled: false },
        claude: { command: ["python3", script], enabled: false },
        custom_enabled: { command: ["python3", script], enabled: true }
      }
    })
    activeRunners.push(fallbackRunner)
    const sid2 = await fallbackRunner.start(makeJob({ runner: "acp", modelSelection: null }))
    expect(fallbackRunner.getSessionMeta(sid2)?.runner).toBe("custom_enabled")
    await waitFor(() => (fallbackRunner.drainEnded().length > 0 ? true : null))
  })

  test("ACPRunner routes cross-vendor modelSelection.instanceId aliases to codex or claude and still rejects disabled cursor", async () => {
    const dir = makeTempDir()
    const script = writeFakeAgentScript(dir)

    const runner = new ACPRunner({
      name: "acp",
      logDir: path.join(dir, "logs"),
      baseEnv: { PATH: process.env.PATH, FAKE_ACP_SID: "acp-alias-1" },
      registry: {
        antigravity: { command: ["python3", script], enabled: false },
        cursor: { command: ["python3", script], enabled: false },
        claude: { command: ["python3", script], enabled: true },
        codex: { command: ["python3", script], enabled: true }
      }
    })
    activeRunners.push(runner)

    const cases: Array<{
      readonly runner?: string
      readonly modelSelection: { readonly instanceId: string; readonly model: string }
      readonly expected: string
    }> = [
      {
        runner: "acp",
        modelSelection: { instanceId: "openai-api", model: "openai/gpt-6.2-astra" },
        expected: "codex"
      },
      {
        runner: undefined,
        modelSelection: { instanceId: "codex", model: "gpt-6.2-sol" },
        expected: "codex"
      },
      {
        runner: "acp",
        modelSelection: { instanceId: "claudeAgent", model: "claude-opus-5-5" },
        expected: "claude"
      },
      {
        runner: undefined,
        modelSelection: { instanceId: "anthropic-api", model: "anthropic/claude-opus-5-5" },
        expected: "claude"
      }
    ]

    for (let i = 0; i < cases.length; i += 1) {
      const c = cases[i]!
      const sid = await runner.start(
        makeJob({
          attempt: `gate:shyamsivakumar/mac-ops#42:a${i + 1}`,
          kind: "gate",
          runner: c.runner,
          modelSelection: c.modelSelection
        }),
        { externalSessionId: `acp-alias-${i + 1}` }
      )
      expect(runner.getSessionMeta(sid)?.runner).toBe(c.expected)
    }

    let totalEnded = 0
    await waitFor(() => {
      totalEnded += runner.drainEnded().length
      return totalEnded >= cases.length ? true : null
    })
    expect(totalEnded).toBe(cases.length)

    // Explicit disabled runner fails closed
    await expect(
      runner.start(makeJob({ runner: "cursor", modelSelection: { instanceId: "openai-api", model: "openai/gpt-6.2-astra" } }))
    ).rejects.toMatchObject({ code: "runner_disabled" })

    // Disabled modelSelection instanceId (legacy models.json) falls back to enabled runner cleanly
    const sidBuildFallback = await runner.start(
      makeJob({ attempt: "build:fb:1", kind: "fix", runner: "acp", modelSelection: { instanceId: "antigravity", model: "gemini-4-neon" } }),
      { externalSessionId: "acp-fb-build" }
    )
    expect(runner.getSessionMeta(sidBuildFallback)?.runner).toBe("claude")

    const sidGateFallback = await runner.start(
      makeJob({ attempt: "gate:fb:1", kind: "gate", runner: "acp", modelSelection: { instanceId: "cursor", model: "gemini-4-neon" } }),
      { externalSessionId: "acp-fb-gate" }
    )
    expect(runner.getSessionMeta(sidGateFallback)?.runner).toBe("codex")

    let fbEnded = 0
    await waitFor(() => {
      fbEnded += runner.drainEnded().length
      return fbEnded >= 2 ? true : null
    })

    // When all 4 runners are enabled, antigravity and cursor instances route directly
    const allEnabled = new ACPRunner({
      name: "acp",
      logDir: path.join(dir, "logs-all4"),
      baseEnv: { PATH: process.env.PATH, FAKE_ACP_SID: "acp-all4-1" },
      registry: {
        antigravity: { command: ["python3", script], enabled: true },
        cursor: { command: ["python3", script], enabled: true },
        claude: { command: ["python3", script], enabled: true },
        codex: { command: ["python3", script], enabled: true }
      }
    })
    activeRunners.push(allEnabled)
    const sidAgy = await allEnabled.start(
      makeJob({ attempt: "build:agy:1", kind: "build", runner: "acp", modelSelection: { instanceId: "antigravity", model: "gemini-4-neon" } }),
      { externalSessionId: "acp-all4-agy" }
    )
    const sidCur = await allEnabled.start(
      makeJob({ attempt: "gate:cur:1", kind: "gate", runner: "acp", modelSelection: { instanceId: "cursor", model: "gemini-4-neon" } }),
      { externalSessionId: "acp-all4-cur" }
    )
    expect(allEnabled.getSessionMeta(sidAgy)?.runner).toBe("antigravity")
    expect(allEnabled.getSessionMeta(sidCur)?.runner).toBe("cursor")
    let all4Ended = 0
    await waitFor(() => {
      all4Ended += allEnabled.drainEnded().length
      return all4Ended >= 2 ? true : null
    })
  })

  test("ACPRunner isolateCommand passes target worktree to session/new while spawning from /", async () => {
    const dir = makeTempDir()
    const script = writeFakeAgentScript(dir)
    const rpcDump = path.join(dir, "rpc.jsonl")
    const pwdDump = path.join(dir, "pwd.txt")
    const fakeBuilderPath = path.join(dir, "nonexistent-builder-worktree")
    const runnerWrapper = path.join(dir, "wrap.sh")
    writeFileSync(
      runnerWrapper,
      `#!/bin/sh\npwd > "${pwdDump}"\nshift\nexec "$@"\n`,
      "utf8"
    )
    chmodSync(runnerWrapper, 0o755)

    const runner = new ACPRunner({
      name: "fake",
      logDir: path.join(dir, "logs"),
      baseEnv: { PATH: process.env.PATH, FAKE_ACP_RPC_DUMP: rpcDump, FAKE_ACP_SID: "acp-iso-1" },
      isolateCommand: (argv, cwd) => [runnerWrapper, cwd, ...argv],
      registry: { fake: { command: ["python3", script] } }
    })
    activeRunners.push(runner)

    const sid = await runner.start(makeJob({ cwd: fakeBuilderPath }))
    expect(sid).toBe("acp-iso-1")
    await waitFor(() => (runner.drainEnded().length > 0 ? true : null))

    expect(readFileSync(pwdDump, "utf8").trim()).toBe("/")
    const rpcs = readFileSync(rpcDump, "utf8").trim().split("\n").map((l) => JSON.parse(l))
    const newRpc = rpcs.find((r) => r.method === "session/new")
    expect(newRpc?.params?.cwd).toBe(fakeBuilderPath)
  })
})

describe("ACPRunner stdio JSON-RPC lifecycle & killPid teardown", () => {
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

  test("AcpSession.finish() closes stdin, invokes killPid, and leaks zero processes", async () => {
    const dir = makeTempDir()
    const script = writeFakeAgentScript(dir)
    const rpcDump = path.join(dir, "rpc.jsonl")
    const killedPids: Array<number> = []

    const runner = new ACPRunner({
      name: "fake",
      logDir: path.join(dir, "logs"),
      killPid: async (pid) => {
        killedPids.push(pid)
        try {
          process.kill(-pid, "SIGTERM")
        } catch {
          try {
            process.kill(pid, "SIGTERM")
          } catch {
            // Ignore.
          }
        }
      },
      baseEnv: {
        PATH: process.env.PATH,
        FAKE_ACP_MODE: "stay_open_after_turn",
        FAKE_ACP_RPC_DUMP: rpcDump,
        FAKE_ACP_SID: "acp-finish-kill-1"
      },
      registry: { fake: { command: ["python3", script] } }
    })
    activeRunners.push(runner)

    const sid = await runner.start(makeJob())
    const pid = runner.getSessionPid(sid)!
    expect(isPidAlive(pid)).toBe(true)

    const ended = await waitFor(() => {
      const batch = runner.drainEnded()
      return batch.length > 0 ? batch : null
    })
    expect(ended[0]?.data?.outcome).toBe("finished")
    expect(killedPids).toContain(pid)
    await Bun.sleep(30)
    expect(isPidAlive(pid)).toBe(false)

    // Direct AcpSession.finish() call also closes stdin & invokes killPid
    const directKilled: Array<number> = []
    const proc = Bun.spawn(["python3", "-c", "import sys, time\nsys.stdin.read()\ntime.sleep(60)"], {
      stdin: "pipe",
      stdout: "pipe",
      stderr: "ignore",
      detached: true
    })
    const directEnded: Array<ReturnType<typeof decodeJournalEvent>> = []
    const sess = new AcpSession(
      "acp-direct-1",
      "fake",
      proc,
      path.join(dir, "direct-logs"),
      makeJob(),
      dir,
      directEnded as never,
      async (kpid) => {
        directKilled.push(kpid)
        try {
          process.kill(-kpid, "SIGTERM")
        } catch {
          // Ignore.
        }
      }
    )
    expect(isPidAlive(proc.pid)).toBe(true)
    await sess.finish("finished")
    await sess.readerDone
    expect(directKilled).toEqual([proc.pid])
    expect(isPidAlive(proc.pid)).toBe(false)
    expect(directEnded).toHaveLength(1)
  })

  test("stop -> session/cancel -> stopped + killPid invoked + process group killed (zero orphan children)", async () => {
    const dir = makeTempDir()
    const script = writeFakeAgentScript(dir)
    const rpcDump = path.join(dir, "rpc.jsonl")
    const childPidFile = path.join(dir, "child.pid")
    const killedPids: Array<number> = []

    const runner = new ACPRunner({
      name: "fake",
      logDir: path.join(dir, "logs"),
      killPid: async (pid) => {
        killedPids.push(pid)
        try {
          process.kill(-pid, "SIGTERM")
        } catch {
          // Ignore.
        }
      },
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
    expect(killedPids).toContain(parentPid)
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

describe("ACPSupervisor failStaleSessions, file inbox, makeAcpAdapter & shell routing", () => {
  test("failStaleSessions kills stale live PIDs, emits validated supervisor_restarted failed events, and clears acp-supervisor.json", async () => {
    const dir = makeTempDir()
    const stateDir = path.join(dir, "state")
    const logDir = path.join(dir, "logs")
    const journalDir = path.join(dir, "journal")
    const statePath = path.join(stateDir, "acp-supervisor.json")
    const killedPids: Array<number> = []

    const staleLive = Bun.spawn(["sleep", "60"], { stdout: "ignore", stderr: "ignore", detached: true })
    const deadProc = Bun.spawn(["true"], { stdout: "ignore", stderr: "ignore" })
    await deadProc.exited

    mkdirSync(stateDir, { recursive: true })
    writeFileSync(
      statePath,
      JSON.stringify({
        version: 1,
        supervisor_pid: 999999,
        updated_at: Date.now() / 1000,
        sessions: {
          "acp-stale-live": {
            session_id: "acp-stale-live",
            runner: "claude",
            pid: staleLive.pid,
            cwd: dir,
            attempt: "build:shyamsivakumar/mac-ops#9:a1",
            kind: "build",
            repo: "shyamsivakumar/mac-ops",
            ticket: 9,
            pr: null,
            head: "a".repeat(40),
            model: "opus",
            title: "Stale live build",
            started_at: Date.now() / 1000
          },
          "acp-stale-dead": {
            session_id: "acp-stale-dead",
            runner: "claude",
            pid: deadProc.pid,
            cwd: dir,
            attempt: "gate:shyamsivakumar/mac-ops#10:a1",
            kind: "gate",
            repo: "shyamsivakumar/mac-ops",
            ticket: 10,
            pr: 10,
            head: "b".repeat(40),
            model: "opus",
            title: "Stale dead gate",
            started_at: Date.now() / 1000
          }
        }
      }),
      "utf8"
    )

    const sup = new ACPSupervisor({
      stateDir,
      logDir,
      journalDir,
      killPid: async (pid) => {
        killedPids.push(pid)
        try {
          process.kill(-pid, "SIGTERM")
        } catch {
          // Ignore.
        }
      }
    })
    activeSupervisors.push(sup)

    const res = await sup.failStaleSessions()
    expect(res.failed).toEqual(["acp-stale-live", "acp-stale-dead"])
    expect(res.events).toHaveLength(2)
    expect(killedPids).toEqual([staleLive.pid])
    await Bun.sleep(50)
    expect(isPidAlive(staleLive.pid)).toBe(false)

    for (const ev of res.events) {
      const decoded = decodeJournalEvent(ev)
      expect(decoded.event).toBe("job_ended")
      expect(decoded.data).toMatchObject({ outcome: "failed", reason: "supervisor_restarted" })
    }

    const cleared = JSON.parse(readFileSync(statePath, "utf8")) as { sessions: Record<string, unknown> }
    expect(cleared.sessions).toEqual({})

    const expectedJournal = journalTargetFile(journalDir, Date.now() / 1000)
    expect(existsSync(expectedJournal)).toBe(true)
    const rows = readFileSync(expectedJournal, "utf8")
      .trim()
      .split("\n")
      .map((l) => decodeJournalEvent(JSON.parse(l)))
    expect(rows.some((r) => r.thread === "acp-stale-live" && r.data?.reason === "supervisor_restarted")).toBe(true)
    expect(rows.some((r) => r.thread === "acp-stale-dead" && r.data?.reason === "supervisor_restarted")).toBe(true)
  })

  test("makeAcpAdapter -> acp-inbox/ -> ACPSupervisor.drainInbox() + poll() -> acp-supervisor.json -> validated job_ended roundtrip", async () => {
    const dir = makeTempDir()
    const script = writeFakeAgentScript(dir)
    const stateDir = path.join(dir, "state")
    const inboxDir = path.join(stateDir, "acp-inbox")
    const logDir = path.join(dir, "logs")
    const journalDir = path.join(dir, "journal")

    const adapter = makeAcpAdapter({ stateDir, runnerName: "fake" })
    const sid = await adapter.start({
      attempt: "build:shyamsivakumar/mac-ops#2215:a1",
      kind: "build",
      title: "MO-2215 roundtrip",
      brief: "Run inbox roundtrip",
      repo: "shyamsivakumar/mac-ops",
      ticket: 2215,
      pr: null,
      head: "c".repeat(40),
      cwd: dir,
      modelSelection: { instanceId: "fake", model: "opus" }
    })
    expect(sid).toMatch(/^acp-[0-9a-f]{16}$/)

    // Before supervisor drains inbox, adapter.list() and status() reflect queued session
    const queuedList = await adapter.list()
    expect(queuedList[sid]).toMatchObject({
      sessionId: sid,
      status: "queued",
      active: true,
      settled: false,
      isLive: true,
      runner: "fake"
    })
    expect((await adapter.status(sid)).status).toBe("queued")

    // Start supervisor in hang_until_cancel mode first so we can verify live acp-supervisor.json + send + stop,
    // and then a second finish-mode roundtrip via serveAcpSupervisor
    const rpcDump = path.join(dir, "rpc.jsonl")
    const sup = new ACPSupervisor({
      stateDir,
      logDir,
      journalDir,
      baseEnv: {
        PATH: process.env.PATH,
        FAKE_ACP_MODE: "hang_until_cancel",
        FAKE_ACP_RPC_DUMP: rpcDump,
        FAKE_ACP_SID: "agent-internal-999"
      },
      registry: { fake: { command: ["python3", script] } }
    })
    activeSupervisors.push(sup)

    await sup.drainInbox()
    // Inbox file claimed and deleted
    expect(readdirSync(inboxDir).filter((f) => f.endsWith(".json"))).toEqual([])
    // Supervisor state persists external deterministic sessionId
    const stateAfterStart = JSON.parse(readFileSync(sup.statePath, "utf8")) as {
      sessions: Record<string, { session_id: string; pid: number }>
    }
    expect(stateAfterStart.sessions[sid]?.session_id).toBe(sid)
    expect((await adapter.list())[sid]?.status).toBe("running")
    expect((await adapter.status(sid)).status).toBe("running")

    // Send & stop via adapter -> inbox -> drainInbox
    await adapter.send(sid, "follow up instructions", "req-1")
    await adapter.stop(sid)
    await sup.drainInbox()
    const endedEvents = await sup.poll()
    expect(endedEvents).toHaveLength(1)
    const stopEv = decodeJournalEvent(endedEvents[0])
    expect(stopEv.event).toBe("job_ended")
    expect(stopEv.thread).toBe(sid)
    expect(stopEv.data).toMatchObject({
      session: sid,
      outcome: "stopped"
    })

    // acp-supervisor.json is empty again and status() throws for unknown session
    const stateAfterStop = JSON.parse(readFileSync(sup.statePath, "utf8")) as { sessions: Record<string, unknown> }
    expect(stateAfterStop.sessions).toEqual({})
    await expect(adapter.status(sid)).rejects.toThrow()

    // Full serveAcpSupervisor loop roundtrip: makeRealAdapters(runner: "acp") -> finish -> validated job_ended
    const real = makeRealAdapters({
      journalPath: journalDir,
      acpStateDir: stateDir,
      acpRunner: "fake"
    })
    const launchRes = (await real.t3Launch(
      {
        activityId: "build:shyamsivakumar/mac-ops#2216:a1",
        kind: "build",
        repo: "shyamsivakumar/mac-ops",
        pr: null,
        ticket: 2216,
        head: "d".repeat(40),
        base: "main",
        model: "opus",
        brief: "Implement via shell adapter",
        dryRun: false,
        runner: "acp",
        cwd: dir
      },
      new AbortController().signal
    )) as T3LaunchResult
    expect(launchRes.status).toBe("started")
    const sid2 = launchRes.threadId
    expect(sid2).toMatch(/^acp-[0-9a-f]{16}$/)

    const polledBatches: Array<unknown> = []
    const controller = new AbortController()
    const servePromise = serveAcpSupervisor({
      stateDir,
      logDir,
      journalDir,
      pollIntervalMs: 30,
      signal: controller.signal,
      baseEnv: {
        PATH: process.env.PATH,
        FAKE_ACP_MODE: "finish",
        FAKE_ACP_SID: "agent-internal-1000"
      },
      registry: { fake: { command: ["python3", script] } },
      onPoll: (batch) => {
        polledBatches.push(...batch)
        if (batch.some((e) => e.thread === sid2)) controller.abort()
      }
    })
    const staleRes = await servePromise
    expect(staleRes.failed).toEqual([])
    expect(polledBatches.length).toBeGreaterThanOrEqual(1)

    const journalFile = journalTargetFile(journalDir, Date.now() / 1000)
    const journalRows = readFileSync(journalFile, "utf8")
      .trim()
      .split("\n")
      .map((l) => decodeJournalEvent(JSON.parse(l)))
    const finishedRow = journalRows.find((r) => r.thread === sid2 && r.event === "job_ended")
    expect(finishedRow).toBeDefined()
    expect(finishedRow?.data).toMatchObject({
      session: sid2,
      outcome: "finished",
      final: "Hello ACP!"
    })

    // Start failure inside drainInbox emits validated job_ended failed with matching thread
    const disabledSid = await adapter.start({
      attempt: "build:shyamsivakumar/mac-ops#2217:a1",
      kind: "build",
      title: "Disabled runner test",
      brief: "Should fail closed"
    })
    const supFail = new ACPSupervisor({
      stateDir,
      logDir,
      journalDir,
      registry: { fake: { command: ["python3", script], enabled: false } }
    })
    activeSupervisors.push(supFail)
    const failEmitted = await supFail.drainInbox()
    expect(failEmitted).toHaveLength(1)
    const failDecoded = decodeJournalEvent(failEmitted[0])
    expect(failDecoded.thread).toBe(disabledSid)
    expect(failDecoded.data).toMatchObject({ session: disabledSid, outcome: "failed" })
  })
})

describe("tamper.ts #2215 gate tamper check and worktree delivery", () => {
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

  test("verifyWorktreeDelivery catches modified tracked file on line 1 of git status --porcelain (' M foo.txt'), zero commits, and disallowed paths", async () => {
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
    writeFileSync(path.join(repoDir, "foo.txt"), "initial\n", "utf8")
    writeFileSync(path.join(repoDir, "src", "index.ts"), "export const v = 1\n", "utf8")
    git(["add", "foo.txt", "src/index.ts"])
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

    // Unstaged modification to tracked file on line 1 of `git status --porcelain` (" M foo.txt")
    writeFileSync(path.join(repoDir, "foo.txt"), "modified unstaged\n", "utf8")
    const modifiedRes = await verifyWorktreeDelivery({ worktree: repoDir, baseRef: "main" })
    expect(modifiedRes.ok).toBe(false)
    expect(modifiedRes.clean).toBe(false)
    expect(modifiedRes.dirtyFiles).toEqual(["foo.txt"])
    expect(modifiedRes.reasons).toContain("dirty_worktree")
  })
})
