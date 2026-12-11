import { afterEach, describe, expect, spyOn, test } from "bun:test"
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, symlinkSync, writeFileSync } from "node:fs"
import { randomBytes } from "node:crypto"
import os from "node:os"
import path from "node:path"
import { makeAcpWakeHandler, makePrewarmWakeHook, resolveCoordTickCommand } from "../src/cli"
import type { PrewarmHostCheckOptions } from "../src/loop"
import {
  buildBundleInCommand,
  buildBundleOutCommand,
  buildIsolatedCommand,
  buildPruneWorktreeCommand,
  checkHostLoadHeadroom,
  cleanupAcpWorktree,
  DEFAULT_ACP_CONFIG_PATH,
  deliverAcpWorktree,
  isGateJob,
  loadAcpRegistry,
  makeAcpAdapter,
  parseBuilderReply,
  prepareAcpWorktree,
  runHostBlindGate,
  runIsolationProbes,
  serveAcpSupervisor,
  stripSecretEnv,
  validateWorktreePath,
} from "../src/sandbox"
import { type CoordEvent, execCmd, execCmdBytes, HEAD_RE, JOURNAL_SCHEMA_VERSION, journalTargetFile, readJournal } from "../src/state"

const temps: string[] = []
const makeTmp = (prefix: string) => {
  const d = mkdtempSync(path.join(os.tmpdir(), prefix))
  temps.push(d)
  return d
}
afterEach(() => {
  while (temps.length > 0) rmSync(temps.pop()!, { recursive: true, force: true })
})

const SHA_BASE = "1".repeat(40)
const SHA_NEW = "2".repeat(40)

describe("env stripping, path validation, and command builders", () => {
  test("stripSecretEnv removes secrets and undefined values", () => {
    const out = stripSecretEnv({
      PATH: "/usr/bin",
      HOME: "/Users/agent-builder",
      OPENAI_API_KEY: "sk-x",
      GITHUB_TOKEN: "ghp_x",
      MY_SECRET: "s",
      ANTHROPIC_BASE_URL: "x",
      UNSET: undefined,
    })
    expect(out).toEqual({ PATH: "/usr/bin", HOME: "/Users/agent-builder" })
  })

  test("validateWorktreePath rejects .., escapes, and symlinks", () => {
    const root = makeTmp("wt-root-")
    const realSub = path.join(root, "real")
    const linkInside = path.join(root, "link-in")
    const linkOut = path.join(root, "link-out")
    const outside = makeTmp("wt-out-")
    mkdirSync(realSub)
    symlinkSync(realSub, linkInside)
    symlinkSync(outside, linkOut)

    expect(validateWorktreePath(path.join(root, "job-1"), root)).toContain("job-1")
    expect(() => validateWorktreePath("relative/path", root)).toThrow()
    expect(() => validateWorktreePath(`${root}/a/../b`, root)).toThrow("..")
    expect(() => validateWorktreePath(outside, root)).toThrow("escapes root")
    expect(() => validateWorktreePath(path.join(linkOut, "job"), root)).toThrow("escapes root")
    expect(() => validateWorktreePath(path.join(linkInside, "job"), root)).toThrow("symlink")
  })

  test("command builders emit exact wrapper flags", () => {
    expect(() => buildIsolatedCommand({ worktree: "/wt", scratch: "/sc", cmd: [] })).toThrow()
    expect(buildIsolatedCommand({
      worktree: "/wt/1", scratch: "/sc/1", mkdirWorktree: true,
      allowCheckoutWrite: false, allowGitExec: false, role: "gate", wrapperPath: "/w", cmd: ["claude", "-p"],
    })).toEqual([
      "sudo", "-n", "-u", "agent-builder", "-H", "/w",
      "--worktree", "/wt/1", "--scratch", "/sc/1", "--mkdir-worktree",
      "--no-checkout-write", "--no-git-exec", "--role", "gate", "--", "claude", "-p",
    ])
    expect(buildBundleInCommand({ worktree: "/wt/1", branch: "b1", wrapperPath: "/w" })).toEqual([
      "sudo", "-n", "-u", "agent-builder", "-H", "/w", "--bundle-in", "--worktree", "/wt/1", "--branch", "b1",
    ])
    expect(buildBundleOutCommand({ worktree: "/wt/1", base: SHA_BASE, wrapperPath: "/w" })).toEqual([
      "sudo", "-n", "-u", "agent-builder", "-H", "/w", "--bundle-out", SHA_BASE, "--worktree", "/wt/1",
    ])
    expect(buildPruneWorktreeCommand({ worktree: "/wt/1", wrapperPath: "/w" })).toEqual([
      "sudo", "-n", "-u", "agent-builder", "-H", "/w", "--prune-worktree", "--worktree", "/wt/1",
    ])
  })
})

describe("ACP worktree lifecycle with mocked runCmd/runCmdBytes", () => {
  test("prepareAcpWorktree, deliverAcpWorktree (build + gate), and cleanupAcpWorktree", async () => {
    const home = makeTmp("acp-home-"), wtRoot = makeTmp("acp-wt-"), tmpDir = makeTmp("acp-tmp-")
    const checkout = path.join(home, "Code", "demo")
    mkdirSync(path.join(checkout, ".git"), { recursive: true })
    const cmds: string[][] = []
    const runCmd = async (argv: ReadonlyArray<string>) => {
      cmds.push([...argv])
      if (argv.includes("get-url")) return { rc: 0, stdout: "https://example/demo.git\n", stderr: "" }
      if (argv.includes("rev-parse") && argv.includes("--verify")) return { rc: 0, stdout: `${SHA_BASE}\n`, stderr: "" }
      if (argv.includes("bundle") && argv.includes("create")) {
        const bp = argv[argv.indexOf("create") + 1]!
        writeFileSync(bp, "BUNDLE_IN_BYTES")
        return { rc: 0, stdout: "", stderr: "" }
      }
      if (argv.includes("rev-parse") && argv.includes("HEAD")) return { rc: 0, stdout: `${SHA_NEW}\n`, stderr: "" }
      return { rc: 0, stdout: "", stderr: "" }
    }

    const prep = await prepareAcpWorktree(
      { attempt: "att-1", kind: "build", title: "T", brief: "B", repo: "o/demo", ticket: 5 },
      { home, worktreesRoot: wtRoot, tmpDir, wrapperPath: "/w", runCmd },
    )
    expect(prep.baseSha).toBe(SHA_BASE)
    expect(prep.isGate).toBe(false)
    expect(prep.promptSuffix).toContain("Do not push or run gh.")
    expect(cmds.some((c) => c.includes("--bundle-in") && c.includes(prep.worktree))).toBe(true)

    const prepDedupBuild = await prepareAcpWorktree(
      { attempt: "att-1b", kind: "build", title: "T", brief: "Do not call gh.", repo: "o/demo", ticket: 5 },
      { home, worktreesRoot: wtRoot, tmpDir, wrapperPath: "/w", runCmd },
    )
    expect(prepDedupBuild.promptSuffix).toBe("")
    const prepDedupGate = await prepareAcpWorktree(
      { attempt: "att-1g", kind: "gate", title: "G", brief: "Emit VERDICT: PASS", repo: "o/demo", ticket: 5 },
      { home, worktreesRoot: wtRoot, tmpDir, wrapperPath: "/w", runCmd },
    )
    expect(prepDedupGate.promptSuffix).toBe("\n\nSandbox: read-only checkout.")

    const ended: CoordEvent = { v: JOURNAL_SCHEMA_VERSION, ts: 100, event: "run_ended", data: { outcome: "finished" } }
    const delBuild = await deliverAcpWorktree(
      {
        sessionId: "acp-1", runner: "claude", attempt: "att-1", kind: "build", repo: "o/demo",
        ticket: 5, pr: 5, head: null, model: "opus", title: "T", worktree: prep.worktree,
        checkout, baseSha: SHA_BASE, baseBranch: "main", targetBranch: "acp/pr-5", isGate: false,
      },
      ended,
      {
        tmpDir, wrapperPath: "/w", runCmd,
        runCmdBytes: async (argv) => {
          cmds.push([...argv])
          return { rc: 0, stdout: new TextEncoder().encode("BUNDLE_OUT"), stderr: "" }
        },
      },
    )
    expect(delBuild.event.head).toBe(SHA_NEW)
    expect(cmds.some((c) => c.includes("--bundle-out") && c.includes(SHA_BASE))).toBe(true)
    expect(cmds.some((c) => c.includes("push") && c.includes("HEAD:refs/heads/acp/pr-5"))).toBe(true)

    const delGate = await deliverAcpWorktree(
      {
        sessionId: "acp-2", runner: "codex", attempt: "att-2", kind: "gate", repo: "o/demo",
        ticket: 5, pr: 5, head: SHA_NEW, model: "gpt-6.2-sol", title: "G", worktree: prep.worktree,
        checkout, baseSha: SHA_BASE, baseBranch: "main", targetBranch: "acp/pr-5", isGate: true,
      },
      { v: JOURNAL_SCHEMA_VERSION, ts: 200, event: "run_ended", data: { outcome: "finished", final: `CHECK: PASS ${SHA_NEW}\nVERDICT: PASS` } },
    )
    expect(delGate.extraEvents[0]?.event).toBe("gate_verdict")
    expect(delGate.extraEvents[0]?.data?.verdict).toBe("PASS")

    expect(await cleanupAcpWorktree(prep.worktree, { worktreesRoot: wtRoot, wrapperPath: "/w", runCmd })).toBe(true)
    expect(cmds.some((c) => c.includes("--prune-worktree") && c.includes(prep.worktree))).toBe(true)
    expect(await cleanupAcpWorktree("/outside/path", { worktreesRoot: wtRoot, runCmd })).toBe(false)
  })
})

describe("ACP registry, adapter, and supervisor poll/reconcile", () => {
  test("loadAcpRegistry merges overrides and makeAcpAdapter writes inbox / reads state", async () => {
    const reg = loadAcpRegistry({ custom: { command: "my-acp", enabled: true } })
    expect(reg.claude?.enabled).toBe(true)
    expect(reg.custom?.command).toBe("my-acp")

    const stateDir = makeTmp("acp-st-"), inboxDir = path.join(stateDir, "inbox"), statePath = path.join(stateDir, "sup.json")
    const adapter = makeAcpAdapter({ stateDir, inboxDir, statePath, runnerName: "claude" })
    const sid = await adapter.start({ attempt: "att-a", kind: "build", title: "Job A", brief: "Do A" })
    expect(sid).toMatch(/^acp-[0-9a-f]{16}$/)
    await adapter.send(sid, "hello", "req-1")
    await adapter.stop(sid)
    await expect(adapter.status("missing")).rejects.toThrow("unknown ACP session")

    writeFileSync(statePath, JSON.stringify({ sessions: { [sid]: { pid: process.pid, title: "Job A", runner: "claude", started_at: 123 } } }))
    const st = await adapter.status(sid)
    expect(st.active).toBe(true)
    expect(st.runner).toBe("claude")
    expect(Object.keys(await adapter.list())).toEqual([sid])
  })

  test("serveAcpSupervisor reconciles stale state and processes start->prompt->deliver", async () => {
    const root = makeTmp("acp-sup-"), stateDir = path.join(root, "state"), inboxDir = path.join(stateDir, "acp-inbox")
    const logDir = path.join(root, "logs"), journalDir = path.join(root, "journal"), statePath = path.join(stateDir, "acp-supervisor.json")
    const liveWt = path.join(root, "wt-live")
    mkdirSync(liveWt, { recursive: true })
    const mockAgent = path.join(root, "mock-acp.ts")
    writeFileSync(mockAgent, [
      'for await (const line of console) {',
      '  if (!line.trim()) continue; const m = JSON.parse(line);',
      '  if (m.method === "initialize") console.log(JSON.stringify({ jsonrpc: "2.0", id: m.id, result: { protocolVersion: 1 } }));',
      '  else if (m.method === "session/new") console.log(JSON.stringify({ jsonrpc: "2.0", id: m.id, result: { sessionId: "agent-1" } }));',
      '  else if (m.method === "session/prompt") {',
      '    console.log(JSON.stringify({ jsonrpc: "2.0", method: "session/update", params: { update: { sessionUpdate: "agent_message_chunk", content: { text: "OK" } } } }));',
      '    console.log(JSON.stringify({ jsonrpc: "2.0", id: m.id, result: { stopReason: "end_turn" } })); break;',
      '  }',
      '}',
    ].join("\n"))
    mkdirSync(stateDir, { recursive: true })
    writeFileSync(statePath, JSON.stringify({ sessions: { "stale-1": { pid: 999_999_999, cwd: "/wt/stale", repo: "o/r", attempt: "old" } } }))

    const cleaned: string[] = [], delivered: string[] = []
    const ac = new AbortController()
    const adapter = makeAcpAdapter({ stateDir, inboxDir, statePath })
    await adapter.start({ attempt: "att-live", kind: "build", title: "Live", brief: "Run", repo: "o/r", runner: "mock" })

    const res = await serveAcpSupervisor({
      stateDir, statePath, inboxDir, logDir, journalDir, pollIntervalMs: 50, signal: ac.signal,
      registry: { mock: { command: process.execPath, args: [mockAgent], enabled: true } },
      workspaceHooks: {
        prepare: async () => ({ worktree: liveWt, checkout: root, baseSha: SHA_BASE, baseBranch: "main", targetBranch: "acp/live", isGate: false, promptSuffix: "" }),
        deliver: async (m, ev) => { delivered.push(m.sessionId); return { event: ev, extraEvents: [] } },
        cleanup: async (wt) => { cleaned.push(wt) },
      },
      onPoll: (evs) => { if (evs.some((e) => e.event === "run_ended")) ac.abort() },
    })

    expect(res.failed).toEqual(["stale-1"])
    expect(delivered).toHaveLength(1)
    expect(cleaned).toEqual(["/wt/stale", liveWt])
    const j = await readJournal(journalDir)
    expect(j.events.some((e) => e.thread === "stale-1" && e.data?.reason === "supervisor_restarted")).toBe(true)
    expect(j.events.some((e) => e.attempt === "att-live" && e.data?.outcome === "finished")).toBe(true)
    expect(JSON.parse(readFileSync(statePath, "utf8")).sessions).toEqual({})
  })

  test("serveAcpSupervisor preserves ticket, pr, head, model through deliver into run_ended and gate_verdict", async () => {
    const root = makeTmp("acp-meta-"), stateDir = path.join(root, "s"), inboxDir = path.join(stateDir, "in"), logDir = path.join(root, "l"), journalDir = path.join(root, "j"), statePath = path.join(stateDir, "sup.json"), wt = path.join(root, "wt"), mockAgent = path.join(root, "mock.ts")
    mkdirSync(wt, { recursive: true })
    writeFileSync(mockAgent, `for await (const line of console) { if (!line.trim()) continue; const m = JSON.parse(line); if (m.method === "initialize") console.log(JSON.stringify({ jsonrpc: "2.0", id: m.id, result: { protocolVersion: 1 } })); else if (m.method === "session/new") console.log(JSON.stringify({ jsonrpc: "2.0", id: m.id, result: { sessionId: "a1" } })); else if (m.method === "session/set_model") console.log(JSON.stringify({ jsonrpc: "2.0", id: m.id, result: {} })); else if (m.method === "session/prompt") { console.log(JSON.stringify({ jsonrpc: "2.0", method: "session/update", params: { update: { sessionUpdate: "agent_message_chunk", content: { text: "CHECK: PASS ${SHA_NEW}\\nVERDICT: PASS" } } } })); console.log(JSON.stringify({ jsonrpc: "2.0", id: m.id, result: { stopReason: "end_turn" } })); break; } }`)
    const adapter = makeAcpAdapter({ stateDir, inboxDir, statePath })
    await adapter.start({ attempt: "att-b", kind: "build", title: "B", brief: "Go", repo: "o/r", ticket: 42, pr: 9, head: SHA_BASE, runner: "mock", modelSelection: { model: "claude-opus" } })
    await adapter.start({ attempt: "att-g", kind: "gate", title: "G", brief: "Rev", repo: "o/r", ticket: 42, pr: 9, head: SHA_NEW, runner: "mock", taskType: "review", modelSelection: { model: "gpt-6.2-sol" } })
    const ac = new AbortController(), seen: Array<{ ticket: number | null; pr: number | null; head: string | null; model: string | null }> = []
    let endedB = false, gotV = false
    const runCmd = async (argv: ReadonlyArray<string>) => argv.includes("rev-parse") ? { rc: 0, stdout: `${SHA_NEW}\n`, stderr: "" } : { rc: 0, stdout: "", stderr: "" }
    await serveAcpSupervisor({
      stateDir, statePath, inboxDir, logDir, journalDir, pollIntervalMs: 30, signal: ac.signal,
      registry: { mock: { command: process.execPath, args: [mockAgent], enabled: true } },
      workspaceHooks: {
        prepare: async (j) => ({ worktree: wt, checkout: root, baseSha: SHA_BASE, baseBranch: "main", targetBranch: "coord/t-42", isGate: j.kind === "gate", promptSuffix: "" }),
        deliver: async (m, ev) => { seen.push({ ticket: m.ticket, pr: m.pr, head: m.head, model: m.model }); return deliverAcpWorktree(m, ev, { tmpDir: root, wrapperPath: "/w", runCmd, runCmdBytes: async () => ({ rc: 0, stdout: new TextEncoder().encode("B"), stderr: "" }) }) },
      },
      onPoll: (evs) => { if (evs.some((e) => e.event === "run_ended" && e.kind === "build")) endedB = true; if (evs.some((e) => e.event === "gate_verdict")) gotV = true; if (endedB && gotV) ac.abort() },
    })
    const j = await readJournal(journalDir), endedBuild = j.events.find((e) => e.event === "run_ended" && e.kind === "build"), verdict = j.events.find((e) => e.event === "gate_verdict")
    expect(seen).toContainEqual({ ticket: 42, pr: 9, head: SHA_BASE, model: "claude-opus" })
    expect(seen).toContainEqual({ ticket: 42, pr: 9, head: SHA_NEW, model: "gpt-6.2-sol" })
    expect(endedBuild?.model).toBe("claude-opus")
    expect(endedBuild?.data).toMatchObject({ branch: "coord/t-42", base: "main", model: "claude-opus" })
    expect({ m: verdict?.model, rm: verdict?.data?.reviewerModel }).toEqual({ m: "gpt-6.2-sol", rm: "gpt-6.2-sol" })
  })

  test("serveAcpSupervisor enforces runTimeoutMs on hung mock ACP agent", async () => {
    const root = makeTmp("acp-timeout-"), stateDir = path.join(root, "s"), inboxDir = path.join(stateDir, "in")
    const logDir = path.join(root, "l"), journalDir = path.join(root, "j"), statePath = path.join(stateDir, "sup.json")
    const mockAgent = path.join(root, "hung-acp.ts")
    writeFileSync(mockAgent, [
      'for await (const line of console) {',
      '  if (!line.trim()) continue; const m = JSON.parse(line);',
      '  if (m.method === "initialize") console.log(JSON.stringify({ jsonrpc: "2.0", id: m.id, result: { protocolVersion: 1 } }));',
      '  else if (m.method === "session/new") console.log(JSON.stringify({ jsonrpc: "2.0", id: m.id, result: { sessionId: "hung-1" } }));',
      '  else if (m.method === "session/prompt") { await new Promise(() => {}); }',
      '}',
    ].join("\n"))
    const adapter = makeAcpAdapter({ stateDir, inboxDir, statePath })
    await adapter.start({ attempt: "att-timeout", kind: "build", title: "Hung", brief: "Hang", runner: "mock" })
    const ac = new AbortController()
    await serveAcpSupervisor({
      stateDir, statePath, inboxDir, logDir, journalDir, pollIntervalMs: 25, runTimeoutMs: 80, signal: ac.signal,
      registry: { mock: { command: process.execPath, args: [mockAgent], enabled: true } },
      onPoll: (evs) => { if (evs.some((e) => e.event === "run_ended")) ac.abort() },
    })
    const j = await readJournal(journalDir)
    const ev = j.events.find((e) => e.event === "run_ended" && e.attempt === "att-timeout")
    expect(ev?.data).toMatchObject({ outcome: "failed", reason: "run_timeout" })
  })

  test("serveAcpSupervisor captures stderr on non-zero exit and writes .jsonl session log", async () => {
    const root = makeTmp("acp-stderr-"), stateDir = path.join(root, "s"), inboxDir = path.join(stateDir, "in")
    const logDir = path.join(root, "l"), journalDir = path.join(root, "j"), statePath = path.join(stateDir, "sup.json")
    const mockAgent = path.join(root, "err-acp.ts")
    writeFileSync(mockAgent, [
      'for await (const line of console) {',
      '  if (!line.trim()) continue; const m = JSON.parse(line);',
      '  if (m.method === "initialize") console.log(JSON.stringify({ jsonrpc: "2.0", id: m.id, result: { protocolVersion: 1 } }));',
      '  else if (m.method === "session/new") console.log(JSON.stringify({ jsonrpc: "2.0", id: m.id, result: { sessionId: "err-1" } }));',
      '  else if (m.method === "session/prompt") {',
      '    console.log(JSON.stringify({ jsonrpc: "2.0", method: "session/update", params: { update: { sessionUpdate: "agent_message_chunk", content: { text: "partial" } } } }));',
      '    console.error("fatal: boom on stderr");',
      '    process.exit(2);',
      '  }',
      '}',
    ].join("\n"))
    const adapter = makeAcpAdapter({ stateDir, inboxDir, statePath })
    const sid = await adapter.start({ attempt: "att-err", kind: "build", title: "Err", brief: "Crash", runner: "mock" })
    const ac = new AbortController()
    await serveAcpSupervisor({
      stateDir, statePath, inboxDir, logDir, journalDir, pollIntervalMs: 25, signal: ac.signal,
      registry: { mock: { command: process.execPath, args: [mockAgent], enabled: true } },
      onPoll: (evs) => { if (evs.some((e) => e.event === "run_ended")) ac.abort() },
    })
    const j = await readJournal(journalDir)
    const ev = j.events.find((e) => e.event === "run_ended" && e.attempt === "att-err")
    expect(ev?.data).toMatchObject({ outcome: "failed", reason: "agent_exited" })
    expect(String(ev?.data?.stderr ?? "")).toContain("fatal: boom on stderr")
    const jsonlPath = path.join(logDir, `${sid}.jsonl`)
    expect(existsSync(jsonlPath)).toBe(true)
    expect(readFileSync(jsonlPath, "utf8")).toContain("agent_message_chunk")
  })
})

describe("gate reply delegation and BLOCKED_ENV escape hatch", () => {
  const baseMeta = (isGate: boolean) => ({
    sessionId: "acp-g1", runner: "codex", attempt: "att-g1", kind: isGate ? "gate" : "build",
    repo: "o/demo", ticket: 7, pr: 7, head: SHA_NEW, model: "gpt-6.2-sol", title: "T",
    worktree: "/wt/1", checkout: "/co/demo", baseSha: SHA_BASE, baseBranch: "main",
    targetBranch: "acp/pr-7", isGate,
  })

  test("deliverAcpWorktree gate delegates to parseGateReply (minor-only PASS, CONFLICT -> SPLIT, exact head SHA)", async () => {
    const minorPassReply = [
      `CHECK: PASS ${SHA_NEW}`,
      "```json",
      JSON.stringify({ verdict: "FAIL", findings: [{ severity: "minor", path: "a.ts", line: 1, text: "nit" }] }),
      "```",
      "VERDICT: FAIL",
    ].join("\n")
    const resMinor = await deliverAcpWorktree(
      baseMeta(true),
      { v: JOURNAL_SCHEMA_VERSION, ts: 1, event: "run_ended", data: { outcome: "finished", final: minorPassReply } },
    )
    expect(resMinor.extraEvents[0]?.data).toMatchObject({ verdict: "PASS", base: "main", runner: "codex", reviewerModel: "gpt-6.2-sol" })

    const conflictReply = [
      `CHECK: FAIL ${SHA_NEW}`,
      "```json",
      JSON.stringify({ verdict: "PASS", findings: [] }),
      "```",
      "VERDICT: PASS",
    ].join("\n")
    const resConflict = await deliverAcpWorktree(
      baseMeta(true),
      { v: JOURNAL_SCHEMA_VERSION, ts: 2, event: "run_ended", data: { outcome: "finished", final: conflictReply } },
    )
    expect(resConflict.extraEvents[0]?.data).toMatchObject({ verdict: "SPLIT", base: "main" })

    const wrongShaReply = `CHECK: PASS ${SHA_BASE}\nVERDICT: PASS`
    const resWrongSha = await deliverAcpWorktree(
      baseMeta(true),
      { v: JOURNAL_SCHEMA_VERSION, ts: 3, event: "run_ended", data: { outcome: "finished", final: wrongShaReply } },
    )
    expect(resWrongSha.extraEvents[0]?.data).toMatchObject({ verdict: "FAIL", reason: "missing_or_conflicting_verdict", base: "main" })

    const resUiMissing = await deliverAcpWorktree(
      { ...baseMeta(true), uiVisual: true },
      { v: JOURNAL_SCHEMA_VERSION, ts: 4, event: "run_ended", data: { outcome: "finished", final: `CHECK: PASS ${SHA_NEW}\nVERDICT: PASS` } },
    )
    expect(resUiMissing.extraEvents[0]?.data).toMatchObject({ verdict: "FAIL", reason: "missing_or_conflicting_verdict" })
  })

  test("deliverAcpWorktree builder with BLOCKED_ENV emits blocked_env and decision_opened", async () => {
    const res = await deliverAcpWorktree(
      baseMeta(false),
      { v: JOURNAL_SCHEMA_VERSION, ts: 10, event: "run_ended", data: { outcome: "finished", final: "Tried running tests.\nBLOCKED_ENV: missing bun" } },
      { wrapperPath: "/w", runCmdBytes: async () => ({ rc: 0, stdout: new Uint8Array(), stderr: "" }) },
    )
    expect(res.event.data).toMatchObject({ outcome: "blocked_env", reason: "blocked_env", detail: "missing bun" })
    expect(res.extraEvents).toHaveLength(1)
    expect(res.extraEvents[0]).toMatchObject({
      event: "decision_opened",
      kind: "needs_you",
      data: { reason: "blocked_env", detail: "missing bun" },
    })
  })
})

describe("isolation probes and host load headroom", () => {
  test("checkHostLoadHeadroom evaluates load1 against limit", () => {
    expect(checkHostLoadHeadroom(4, [2.5, 2.0]).ok).toBe(true)
    const bad = checkHostLoadHeadroom(4, [4.5, 3.0])
    expect(bad.ok).toBe(false)
    expect(bad.detail).toContain("exceeds headroom")
  })

  test("runIsolationProbes detects VACUOUS when unsandboxed baseline fails", async () => {
    expect((await runIsolationProbes({ skipWrapperProbes: true })).status).toBe("SKIP")

    const fakeWrapper = path.join(makeTmp("wrap-"), "exec")
    writeFileSync(fakeWrapper, "#!/bin/sh\nexit 0\n")
    const spawnSpy = spyOn(Bun, "spawn").mockImplementation(((argv: ReadonlyArray<string>) => {
      const cmd = argv[0] ?? ""
      const isSandbox = cmd === "sudo"
      const isPre = isSandbox && argv.includes("/usr/bin/true")
      const out = isSandbox ? "" : ""
      return {
        exited: Promise.resolve(isPre ? 0 : 1),
        stdout: new ReadableStream({ start(c) { if (out) c.enqueue(new TextEncoder().encode(out)); c.close() } }),
        stderr: new ReadableStream({ start(c) { c.close() } }),
      } as unknown as Bun.Subprocess
    }) as unknown as typeof Bun.spawn)
    try {
      const report = await runIsolationProbes({ wrapperPath: fakeWrapper })
      expect(report.status).toBe("FAIL")
      expect(report.vacuous).toBeGreaterThanOrEqual(4)
      expect(report.probes.some((p) => p.name === "localhost_egress_deny" && p.status === "VACUOUS")).toBe(true)
      expect(report.probes.some((p) => p.name === "stdin_passthrough_fd3" && p.status === "VACUOUS")).toBe(true)
    } finally {
      spawnSpy.mockRestore()
    }
  })

  test("DEFAULT_ACP_CONFIG_PATH resolves to repo coordinator/config/acp_runners.json", () => {
    expect(DEFAULT_ACP_CONFIG_PATH).not.toBe("/config/acp_runners.json")
    expect(DEFAULT_ACP_CONFIG_PATH.endsWith(path.join("coordinator", "config", "acp_runners.json"))).toBe(true)
    expect(existsSync(DEFAULT_ACP_CONFIG_PATH)).toBe(true)
  })
})

describe("blind gate skip, real-git shallow bundle round-trip, and event-driven wakeup", () => {
  test("blind gate prep performs 0 git fetch, 0 git bundle create, and 0 --bundle-in calls", async () => {
    const home = makeTmp("gate-skip-home-"), wtRoot = makeTmp("gate-skip-wt-"), tmpDir = makeTmp("gate-skip-tmp-")
    const checkout = path.join(home, "Code", "demo")
    mkdirSync(path.join(checkout, ".git"), { recursive: true })
    const cmds: string[][] = []
    const runCmd = async (argv: ReadonlyArray<string>) => {
      cmds.push([...argv])
      if (argv.includes("rev-parse") && argv.includes("--verify")) return { rc: 0, stdout: `${SHA_BASE}\n`, stderr: "" }
      return { rc: 0, stdout: "", stderr: "" }
    }

    const prepWithSha = await prepareAcpWorktree(
      { attempt: "gate-sha-1", kind: "gate", title: "Gate", brief: "Blind review", repo: "o/demo", ticket: 12, pr: 12, head: SHA_NEW },
      { home, worktreesRoot: wtRoot, tmpDir, wrapperPath: "/w", runCmd },
    )
    expect(prepWithSha.isGate).toBe(true)
    expect(prepWithSha.baseSha).toBe(SHA_NEW)
    expect(prepWithSha.bundleBaseSha).toBeUndefined()
    expect(prepWithSha.worktree.startsWith(realpathSync(wtRoot))).toBe(true)
    expect(cmds).toHaveLength(0)

    const prepWithoutSha = await prepareAcpWorktree(
      { attempt: "gate-ref-2", kind: "build", taskType: "review", title: "Review", brief: "Emit VERDICT: PASS", repo: "o/demo", ticket: 12 },
      { home, worktreesRoot: wtRoot, tmpDir, wrapperPath: "/w", runCmd },
    )
    expect(prepWithoutSha.isGate).toBe(true)
    expect(prepWithoutSha.baseSha).toBe(SHA_BASE)
    expect(cmds.filter((c) => c.includes("fetch"))).toHaveLength(0)
    expect(cmds.filter((c) => c.includes("bundle"))).toHaveLength(0)
    expect(cmds.filter((c) => c.includes("--bundle-in"))).toHaveLength(0)
    expect(cmds.some((c) => c.includes("rev-parse"))).toBe(true)

    expect(isGateJob("gate")).toBe(true)
    expect(isGateJob("review")).toBe(true)
    expect(isGateJob("build", "review")).toBe(true)
    expect(isGateJob("build")).toBe(false)
  })

  test("real-git shallow bundle round-trips multi-commit repo through bundle-in, builder commits, GC, bundle-out, and host delivery", async () => {
    const root = makeTmp("git-rt-"), home = path.join(root, "home"), wtRoot = path.join(root, "wt"), tmpDir = path.join(root, "tmp")
    const origin = path.join(root, "origin.git"), checkout = path.join(home, "Code", "demo")
    mkdirSync(path.join(home, "Code"), { recursive: true })
    mkdirSync(wtRoot, { recursive: true })
    mkdirSync(tmpDir, { recursive: true })

    const mustGit = async (argv: ReadonlyArray<string>, cwd?: string) => {
      const r = await execCmd(["git", ...argv], { cwd })
      if (r.code !== 0) throw new Error(`git ${argv.join(" ")} failed: ${r.stderr}`)
      return r.stdout.trim()
    }

    await mustGit(["init", "--bare", "-b", "main", origin])
    await mustGit(["clone", origin, checkout])
    await mustGit(["-C", checkout, "config", "user.name", "Host"])
    await mustGit(["-C", checkout, "config", "user.email", "host@local"])

    // Commit 1: 256 KB historical blob that is removed in commit 2 (proves history is not packed)
    writeFileSync(path.join(checkout, "history-blob.bin"), randomBytes(256 * 1024))
    await mustGit(["-C", checkout, "add", "."])
    await mustGit(["-C", checkout, "commit", "-m", "c1: large historical blob"])

    rmSync(path.join(checkout, "history-blob.bin"))
    writeFileSync(path.join(checkout, "app.txt"), "v1\n")
    writeFileSync(path.join(checkout, "remove-me.txt"), "bye\n")
    await mustGit(["-C", checkout, "add", "-A"])
    await mustGit(["-C", checkout, "commit", "-m", "c2: drop blob, add app"])

    writeFileSync(path.join(checkout, "app.txt"), "v2\n")
    await mustGit(["-C", checkout, "add", "-A"])
    await mustGit(["-C", checkout, "commit", "-m", "c3: bump app to v2"])
    await mustGit(["-C", checkout, "push", "-u", "origin", "main"])

    const origHead = await mustGit(["-C", checkout, "rev-parse", "HEAD"])
    let bundleInBytesLen = 0

    // Real git executor + exact agent-builder-exec --bundle-in / --bundle-out shim
    const realRunCmd = async (argv: ReadonlyArray<string>, opts?: { readonly cwd?: string; readonly stdinBytes?: Uint8Array }) => {
      if (argv.includes("--bundle-in")) {
        const wt = argv[argv.indexOf("--worktree") + 1]!
        const branch = argv.includes("--branch") ? argv[argv.indexOf("--branch") + 1] : undefined
        const bp = path.join(tmpDir, `sim-in-${Date.now()}-${Math.random().toString(16).slice(2)}.bundle`)
        bundleInBytesLen = opts?.stdinBytes?.byteLength ?? 0
        writeFileSync(bp, opts?.stdinBytes ?? new Uint8Array())
        try {
          rmSync(wt, { recursive: true, force: true })
          const cl = await execCmd(["git", "clone", bp, wt])
          if (cl.code !== 0) return { rc: cl.code, stdout: cl.stdout, stderr: cl.stderr }
          if (branch) {
            const co = await execCmd(["git", "-C", wt, "checkout", branch])
            if (co.code !== 0) {
              const cob = await execCmd(["git", "-C", wt, "checkout", "-B", branch])
              if (cob.code !== 0) return { rc: cob.code, stdout: cob.stdout, stderr: cob.stderr }
            }
          }
          await execCmd(["git", "-C", wt, "config", "user.name", "agent-builder"])
          await execCmd(["git", "-C", wt, "config", "user.email", "agent-builder@local"])
          return { rc: 0, stdout: "", stderr: "" }
        } finally { rmSync(bp, { force: true }) }
      }
      const r = await execCmd(argv, { cwd: opts?.cwd, stdin: opts?.stdinBytes })
      return { rc: r.code, stdout: r.stdout, stderr: r.stderr }
    }
    const realRunCmdBytes = async (argv: ReadonlyArray<string>, opts?: { readonly cwd?: string; readonly stdinBytes?: Uint8Array }) => {
      if (argv.includes("--bundle-out")) {
        const base = argv[argv.indexOf("--bundle-out") + 1]!
        const wt = argv[argv.indexOf("--worktree") + 1]!
        const r = await execCmdBytes(["git", "-C", wt, "bundle", "create", "-", `${base}..HEAD`])
        return { rc: r.code, stdout: r.stdout, stderr: r.stderr }
      }
      const r = await execCmdBytes(argv, { cwd: opts?.cwd, stdin: opts?.stdinBytes })
      return { rc: r.code, stdout: r.stdout, stderr: r.stderr }
    }

    const prep = await prepareAcpWorktree(
      { attempt: "build-rt-1", kind: "build", title: "Real RT", brief: "Implement", repo: "o/demo", ticket: 99, branch: "coord/t-99" },
      { home, worktreesRoot: wtRoot, tmpDir, wrapperPath: "/w", runCmd: realRunCmd },
    )

    expect(prep.baseSha).toBe(origHead)
    expect(prep.bundleBaseSha).toBeDefined()
    expect(prep.bundleBaseSha).not.toBe(origHead)
    expect(HEAD_RE.test(prep.bundleBaseSha!)).toBe(true)
    // Bundle must NOT contain the 256 KB deleted historical blob
    expect(bundleInBytesLen).toBeGreaterThan(0)
    expect(bundleInBytesLen).toBeLessThan(20_000)
    // Sandbox worktree has exactly 1 root commit and matching working tree
    expect(await mustGit(["-C", prep.worktree, "rev-list", "--count", "HEAD"])).toBe("1")
    expect(readFileSync(path.join(prep.worktree, "app.txt"), "utf8")).toBe("v2\n")

    // Builder creates 2 commits: modify + delete, then add executable script
    writeFileSync(path.join(prep.worktree, "app.txt"), "v3-builder\n")
    rmSync(path.join(prep.worktree, "remove-me.txt"))
    await mustGit(["-C", prep.worktree, "add", "-A"])
    await mustGit(["-C", prep.worktree, "commit", "-m", "feat: update app and delete obsolete file"])

    const scriptPath = path.join(prep.worktree, "run.sh")
    writeFileSync(scriptPath, "#!/bin/sh\necho ok\n")
    chmodSync(scriptPath, 0o755)
    await mustGit(["-C", prep.worktree, "add", "-A"])
    await mustGit(["-C", prep.worktree, "commit", "-m", "chore: add executable helper"])

    // Force aggressive GC on host checkout to prove deterministic snapshot commit recovery
    await mustGit(["-C", checkout, "gc", "--prune=now"])

    const del = await deliverAcpWorktree(
      {
        sessionId: "acp-rt-1", runner: "claude", attempt: "build-rt-1", kind: "build", repo: "o/demo",
        ticket: 99, pr: null, head: null, model: "claude-opus", title: "Real RT",
        worktree: prep.worktree, checkout, baseSha: prep.baseSha, bundleBaseSha: prep.bundleBaseSha,
        baseBranch: prep.baseBranch, targetBranch: prep.targetBranch, isGate: false,
      },
      { v: JOURNAL_SCHEMA_VERSION, ts: Date.now(), event: "run_ended", data: { outcome: "finished" } },
      { tmpDir, wrapperPath: "/w", runCmd: realRunCmd, runCmdBytes: realRunCmdBytes },
    )

    expect(del.event.data?.outcome).toBe("finished")
    expect(del.event.head).toBeTruthy()
    expect(del.event.head).not.toBe(origHead)
    expect(del.event.head).not.toBe(prep.bundleBaseSha)
    expect(await mustGit(["-C", origin, "rev-parse", `refs/heads/${prep.targetBranch}`])).toBe(del.event.head!)
    expect((await execCmd(["git", "-C", origin, "merge-base", "--is-ancestor", origHead, del.event.head!])).code).toBe(0)
    expect(await mustGit(["-C", origin, "rev-list", "--count", `${origHead}..${del.event.head}`])).toBe("2")
    const diffFiles = (await mustGit(["-C", origin, "diff", "--name-only", `${origHead}..${del.event.head}`])).split("\n").sort()
    expect(diffFiles).toEqual(["app.txt", "remove-me.txt", "run.sh"])

    // Security check: forbidden CI workflow commit is still rejected on shallow bundle delivery
    mkdirSync(path.join(prep.worktree, ".github", "workflows"), { recursive: true })
    writeFileSync(path.join(prep.worktree, ".github", "workflows", "ci.yml"), "name: bad\n")
    await mustGit(["-C", prep.worktree, "add", "-A"])
    await mustGit(["-C", prep.worktree, "commit", "-m", "bad: add forbidden workflow"])

    const rejected = await deliverAcpWorktree(
      {
        sessionId: "acp-rt-2", runner: "claude", attempt: "build-rt-1", kind: "build", repo: "o/demo",
        ticket: 99, pr: null, head: null, model: "claude-opus", title: "Real RT",
        worktree: prep.worktree, checkout, baseSha: prep.baseSha, bundleBaseSha: prep.bundleBaseSha,
        baseBranch: prep.baseBranch, targetBranch: "coord/t-99-bad", isGate: false,
      },
      { v: JOURNAL_SCHEMA_VERSION, ts: Date.now(), event: "run_ended", data: { outcome: "finished" } },
      { tmpDir, wrapperPath: "/w", runCmd: realRunCmd, runCmdBytes: realRunCmdBytes },
    )
    expect(rejected.event.data).toMatchObject({ outcome: "failed", reason: "delivery_rejected" })
    expect((await execCmd(["git", "-C", origin, "rev-parse", "--verify", "refs/heads/coord/t-99-bad"])).code).not.toBe(0)
  }, 15_000)

  test("serveAcpSupervisor does NOT fire onWake on idle polls, and fires debounced onWake on run_ended/gate_verdict", async () => {
    const root = makeTmp("acp-wake-"), stateDir = path.join(root, "s"), inboxDir = path.join(stateDir, "in")
    const logDir = path.join(root, "l"), journalDir = path.join(root, "j"), statePath = path.join(stateDir, "sup.json")

    // 1. Idle polls: zero wakes
    const idleWakes: Array<ReadonlyArray<CoordEvent>> = []
    const idleAc = new AbortController()
    setTimeout(() => idleAc.abort(), 140)
    await serveAcpSupervisor({
      stateDir, statePath, inboxDir, logDir, journalDir, pollIntervalMs: 25, wakeDebounceMs: 100, signal: idleAc.signal,
      registry: {},
      onWake: (evs) => { idleWakes.push(evs) },
    })
    expect(idleWakes).toHaveLength(0)

    // 2. Burst of run_ended + gate_verdict: immediate leading wake after appendEvents + coalesced trailing wake
    const wt = path.join(root, "wt")
    mkdirSync(wt, { recursive: true })
    const mockAgent = path.join(root, "mock-wake.ts")
    writeFileSync(mockAgent, [
      'for await (const line of console) {',
      '  if (!line.trim()) continue; const m = JSON.parse(line);',
      '  if (m.method === "initialize") console.log(JSON.stringify({ jsonrpc: "2.0", id: m.id, result: { protocolVersion: 1 } }));',
      '  else if (m.method === "session/new") console.log(JSON.stringify({ jsonrpc: "2.0", id: m.id, result: { sessionId: "w1" } }));',
      '  else if (m.method === "session/prompt") {',
      `    const delay = m.params?.prompt?.[0]?.text?.includes("DELAY") ? 70 : 0;`,
      '    if (delay) await new Promise((r) => setTimeout(r, delay));',
      `    console.log(JSON.stringify({ jsonrpc: "2.0", method: "session/update", params: { update: { sessionUpdate: "agent_message_chunk", content: { text: "CHECK: PASS ${SHA_NEW}\\nVERDICT: PASS" } } } }));`,
      '    console.log(JSON.stringify({ jsonrpc: "2.0", id: m.id, result: { stopReason: "end_turn" } })); break;',
      '  }',
      '}',
    ].join("\n"))

    const adapter = makeAcpAdapter({ stateDir, inboxDir, statePath })
    await adapter.start({ attempt: "wake-1", kind: "build", title: "B1", brief: "FAST", repo: "o/r", runner: "mock" })
    await adapter.start({ attempt: "wake-2", kind: "gate", title: "G1", brief: "DELAY1", repo: "o/r", head: SHA_NEW, runner: "mock" })
    await adapter.start({ attempt: "wake-3", kind: "build", title: "B2", brief: "DELAY2", repo: "o/r", runner: "mock" })

    const wakeBatches: Array<ReadonlyArray<CoordEvent>> = []
    let sawAllJournal = false, persistedBeforeEveryWake = true
    const ac = new AbortController()
    const runCmd = async (argv: ReadonlyArray<string>) => argv.includes("rev-parse") ? { rc: 0, stdout: `${SHA_NEW}\n`, stderr: "" } : { rc: 0, stdout: "", stderr: "" }

    await serveAcpSupervisor({
      stateDir, statePath, inboxDir, logDir, journalDir, pollIntervalMs: 25, wakeDebounceMs: 180, signal: ac.signal,
      registry: { mock: { command: process.execPath, args: [mockAgent], enabled: true } },
      workspaceHooks: {
        prepare: async (j) => ({ worktree: wt, checkout: root, baseSha: SHA_BASE, baseBranch: "main", targetBranch: "coord/w", isGate: j.kind === "gate", promptSuffix: "" }),
        deliver: async (m, ev) => deliverAcpWorktree(m, ev, { tmpDir: root, wrapperPath: "/w", runCmd, runCmdBytes: async () => ({ rc: 0, stdout: new TextEncoder().encode("B"), stderr: "" }) }),
      },
      onWake: (evs) => {
        const jFile = journalTargetFile(journalDir, evs[0]!.ts)
        if (!existsSync(jFile) || readFileSync(jFile, "utf8").trim().length === 0) persistedBeforeEveryWake = false
        wakeBatches.push(evs)
        const totalSeen = wakeBatches.reduce((n, b) => n + b.length, 0)
        // 3 run_ended + 1 gate_verdict = 4 wake events total
        if (totalSeen >= 4) { sawAllJournal = true; ac.abort() }
      },
    })

    expect(sawAllJournal).toBe(true)
    expect(persistedBeforeEveryWake).toBe(true)
    const allWakeEvents = wakeBatches.flat()
    expect(allWakeEvents.every((e) => e.event === "run_ended" || e.event === "gate_verdict")).toBe(true)
    expect(allWakeEvents.some((e) => e.event === "run_ended" && e.attempt === "wake-1")).toBe(true)
    expect(allWakeEvents.some((e) => e.event === "gate_verdict" && e.attempt === "wake-2")).toBe(true)
    expect(allWakeEvents.some((e) => e.event === "run_ended" && e.attempt === "wake-3")).toBe(true)
    // Debouncing coalesced the 4 wake events into fewer wake callbacks (<= 2)
    expect(wakeBatches.length).toBeGreaterThanOrEqual(1)
    expect(wakeBatches.length).toBeLessThanOrEqual(2)
    // Verify journal already has all events persisted
    const j = await readJournal(journalDir)
    expect(j.events.filter((e) => e.event === "run_ended")).toHaveLength(3)
    expect(j.events.filter((e) => e.event === "gate_verdict")).toHaveLength(1)
  })

  test("resolveCoordTickCommand and makeAcpWakeHandler wire detached coord tick and extensible hooks", () => {
    expect(resolveCoordTickCommand({
      execPath: "/Users/me/.local/bin/coord",
      scriptPath: "/$bunfs/root/coord",
      journalDir: "/j",
      stateDir: "/s",
    })).toEqual(["/Users/me/.local/bin/coord", "tick", "--journal", "/j", "--state-dir", "/s"])

    const tmpScript = path.join(makeTmp("cli-script-"), "cli.ts")
    writeFileSync(tmpScript, "// cli\n")
    expect(resolveCoordTickCommand({
      execPath: "/opt/homebrew/bin/bun",
      scriptPath: tmpScript,
      journalDir: "/j",
    })).toEqual(["/opt/homebrew/bin/bun", tmpScript, "tick", "--journal", "/j"])

    const spawned: Array<ReadonlyArray<string>> = []
    const hookEvents: Array<ReadonlyArray<CoordEvent>> = []
    const wake = makeAcpWakeHandler({
      execPath: "/Users/me/.local/bin/coord",
      journalDir: "/j",
      spawnTick: (argv) => { spawned.push(argv) },
      extraHooks: [
        () => { throw new Error("hook error isolated") },
        (evs) => { hookEvents.push(evs) },
      ],
    })
    wake([])
    expect(spawned).toHaveLength(0)

    const ev: CoordEvent = { v: JOURNAL_SCHEMA_VERSION, ts: 1, event: "run_ended", attempt: "a1" }
    wake([ev])
    expect(spawned).toEqual([["/Users/me/.local/bin/coord", "tick", "--journal", "/j"]])
    expect(hookEvents).toEqual([[ev]])
  })

  test("makePrewarmWakeHook triggers prewarm only on successful build/fix run_ended with valid SHA", async () => {
    const calls: Array<PrewarmHostCheckOptions> = []
    const hook = makePrewarmWakeHook({
      stateDir: "/tmp/state",
      prewarm: async (req) => { calls.push(req); return { ok: true, cacheKey: "k", cacheHit: false, fallbackWorktree: false, check: { command: "c", exitCode: 0, output: "" } } },
    })
    const sha1 = "a".repeat(40), sha2 = "b".repeat(40)
    hook([
      { v: JOURNAL_SCHEMA_VERSION, ts: 1, event: "run_ended", kind: "gate", repo: "o/r", head: sha1, data: { outcome: "finished", checkout: "/wt" } },
      { v: JOURNAL_SCHEMA_VERSION, ts: 2, event: "run_ended", kind: "build", repo: "o/r", head: sha1, data: { outcome: "failed", checkout: "/wt" } },
      { v: JOURNAL_SCHEMA_VERSION, ts: 3, event: "run_ended", kind: "build", repo: "o/r", head: "not-a-sha", data: { outcome: "finished" } },
      { v: JOURNAL_SCHEMA_VERSION, ts: 4, event: "gate_verdict", kind: "gate", repo: "o/r", head: sha1, data: { verdict: "PASS" } },
      { v: JOURNAL_SCHEMA_VERSION, ts: 5, event: "run_ended", kind: "build", repo: "o/r", head: sha1, data: { outcome: "finished", checkout: "/co1" } },
      { v: JOURNAL_SCHEMA_VERSION, ts: 6, event: "run_ended", kind: "build", repo: "o/r", head: sha1, data: { outcome: "finished", checkout: "/co1" } },
      { v: JOURNAL_SCHEMA_VERSION, ts: 7, event: "run_ended", kind: "fix", repo: "o/r2", head: sha2, data: { outcome: "completed", checkout: "/co2" } },
    ])
    await new Promise((r) => setTimeout(r, 20))
    expect(calls).toEqual([
      { repo: "o/r", head: sha1, checkout: "/co1", stateDir: "/tmp/state" },
      { repo: "o/r2", head: sha2, checkout: "/co2", stateDir: "/tmp/state" },
    ])
  })
})

describe("parseBuilderReply, runHostBlindGate, and untrusted uid=502 bundle fuzzing", () => {
  test("parseBuilderReply property tests across inline prose, backticks, earlier lines, and empty inputs", () => {
    expect(parseBuilderReply("")).toEqual({ kind: "unparseable" })
    expect(parseBuilderReply("   \n\t\n  ")).toEqual({ kind: "unparseable" })
    expect(parseBuilderReply(null)).toEqual({ kind: "unparseable" })
    expect(parseBuilderReply(undefined)).toEqual({ kind: "unparseable" })
    expect(parseBuilderReply("...before editing props.ts.BLOCKED_ENV: missing file\n\n")).toEqual({ kind: "blocked", reason: "missing file" })
    expect(parseBuilderReply("Remember `BLOCKED_ENV: fake` stays ignored")).toEqual({ kind: "done", text: "Remember `BLOCKED_ENV: fake` stays ignored" })
    expect(parseBuilderReply("BLOCKED_ENV: earlier blocker\nResolved and tests pass.")).toEqual({ kind: "done", text: "BLOCKED_ENV: earlier blocker\nResolved and tests pass." })
    expect(parseBuilderReply("BLOCKED_ENV:   ")).toEqual({ kind: "done", text: "BLOCKED_ENV:" })

    let seed = 0x9e3779b9
    const nextInt = (mod: number) => { seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0; return seed % mod }
    for (let i = 0; i < 200; i++) {
      const reason = `err-${i}-${nextInt(9999)}`, prefix = nextInt(2) === 0 ? `prose-${i}.` : ""
      const trailingBlanks = "\n".repeat(nextInt(3))
      const mode = nextInt(4)
      if (mode === 0) {
        const raw = `line1\n${prefix}BLOCKED_ENV: ${reason}${trailingBlanks}`
        expect(parseBuilderReply(raw)).toEqual({ kind: "blocked", reason })
      } else if (mode === 1) {
        const raw = `note \`BLOCKED_ENV: ${reason}\` end${trailingBlanks}`
        expect(parseBuilderReply(raw)).toEqual({ kind: "done", text: raw.trim() })
      } else if (mode === 2) {
        const raw = `BLOCKED_ENV: ${reason}\nfinal-ok-${i}${trailingBlanks}`
        expect(parseBuilderReply(raw)).toEqual({ kind: "done", text: raw.trim() })
      } else {
        const raw = `${" \t\n".repeat(1 + nextInt(4))}`
        expect(parseBuilderReply(raw)).toEqual({ kind: "unparseable" })
      }
    }
  })

  test("deliverAcpWorktree uses parseBuilderReply so backticked BLOCKED_ENV does not open blocked_env", async () => {
    const meta = {
      sessionId: "acp-b1", runner: "claude", attempt: "att-b1", kind: "build",
      repo: "o/demo", ticket: 8, pr: 8, head: SHA_NEW, model: "opus", title: "T",
      worktree: "/wt/1", checkout: "/co/demo", baseSha: SHA_BASE, baseBranch: "main",
      targetBranch: "acp/pr-8", isGate: false,
    }
    const backticked = await deliverAcpWorktree(
      meta,
      { v: JOURNAL_SCHEMA_VERSION, ts: 1, event: "run_ended", data: { outcome: "finished", final: "Do not emit `BLOCKED_ENV: x`" } },
      { wrapperPath: "/w", runCmdBytes: async () => ({ rc: 0, stdout: new Uint8Array(), stderr: "" }) },
    )
    expect(backticked.event.data).toMatchObject({ outcome: "failed", reason: "no_commits_produced" })
    expect(backticked.extraEvents).toHaveLength(0)

    const inlineBlocked = await deliverAcpWorktree(
      meta,
      { v: JOURNAL_SCHEMA_VERSION, ts: 2, event: "run_ended", data: { outcome: "finished", final: "...before editing props.ts.BLOCKED_ENV: missing file" } },
      { wrapperPath: "/w", runCmdBytes: async () => ({ rc: 0, stdout: new Uint8Array(), stderr: "" }) },
    )
    expect(inlineBlocked.event.data).toMatchObject({ outcome: "blocked_env", reason: "blocked_env", detail: "missing file" })
    expect(inlineBlocked.extraEvents).toHaveLength(1)
  })

  test("runHostBlindGate invokes claude -p --model opus --tools '' with prompt on stdin", async () => {
    const calls: Array<{ argv: ReadonlyArray<string>; opts?: { stdin?: string | Uint8Array; timeoutMs?: number } }> = []
    const prompt = "## Git Diff\n+export const x = 1\n"
    const res = await runHostBlindGate({
      prompt,
      exec: async (argv, opts) => {
        calls.push({ argv, opts })
        return { code: 0, stdout: "  CHECK: PASS\nVERDICT: PASS  \n", stderr: "" }
      },
    })
    expect(calls).toHaveLength(1)
    expect(calls[0]!.argv).toEqual(["claude", "-p", "--model", "opus", "--tools", ""])
    expect(calls[0]!.opts?.stdin).toBe(prompt)
    expect(calls[0]!.opts?.timeoutMs).toBe(180_000)
    expect(res.ok).toBe(true)
    expect(res.reply).toBe("CHECK: PASS\nVERDICT: PASS")
    expect(res.reviewerModel).toBe("opus")
    expect(res.thread).toMatch(/^host-gate-[0-9a-f]{12}$/)
    expect(res.error).toBeUndefined()

    const failRes = await runHostBlindGate({
      prompt,
      model: "sonnet",
      timeoutMs: 5000,
      exec: async (argv, opts) => {
        calls.push({ argv, opts })
        return { code: 2, stdout: "", stderr: "rate limited\n" }
      },
    })
    expect(calls[1]!.argv).toEqual(["claude", "-p", "--model", "sonnet", "--tools", ""])
    expect(calls[1]!.opts?.timeoutMs).toBe(5000)
    expect(failRes).toMatchObject({ ok: false, reply: "", reviewerModel: "sonnet", error: "rate limited" })

    const emptyRes = await runHostBlindGate({ prompt, exec: async () => ({ code: 0, stdout: "   \n", stderr: "" }) })
    expect(emptyRes.ok).toBe(false)
    expect(emptyRes.error).toBeUndefined()
  })

  test("untrusted uid=502 bundle handoff fuzz tests: adversarial branches, symlinks, and forbidden CI workflows", async () => {
    const adversarialBranches = [
      "--upload-pack=/tmp/pwn",
      "-c",
      "../escape",
      "a/../b",
      "foo..bar",
      "/leading",
      "trailing/",
      "a//b",
      "bad.lock",
      "bad@{0}",
      "ctrl\x00null",
      "ctrl\nnl",
      "ctrl\rcr",
      "ctrl\ttab",
      "ctrl\x1besc",
      "has space",
      "semi;colon",
    ]
    const home = makeTmp("fuzz-home-"), wtRoot = makeTmp("fuzz-wt-"), tmpDir = makeTmp("fuzz-tmp-")
    const origin = path.join(tmpDir, "origin.git"), checkout = path.join(home, "Code", "demo")
    mkdirSync(path.join(home, "Code"), { recursive: true })
    const mustGit = async (argv: ReadonlyArray<string>) => {
      const r = await execCmd(["git", ...argv])
      if (r.code !== 0) throw new Error(`git ${argv.join(" ")} failed: ${r.stderr}`)
      return r.stdout.trim()
    }
    await mustGit(["init", "--bare", "-b", "main", origin])
    await mustGit(["clone", origin, checkout])
    await mustGit(["-C", checkout, "config", "user.name", "Host"])
    await mustGit(["-C", checkout, "config", "user.email", "host@local"])
    writeFileSync(path.join(checkout, "README.md"), "init\n")
    await mustGit(["-C", checkout, "add", "-A"])
    await mustGit(["-C", checkout, "commit", "-m", "init"])
    await mustGit(["-C", checkout, "push", "-u", "origin", "main"])
    const baseSha = await mustGit(["-C", checkout, "rev-parse", "HEAD"])

    for (const bad of adversarialBranches) {
      expect(() => buildBundleInCommand({ worktree: "/wt/1", branch: bad, wrapperPath: "/w" })).toThrow()
      expect(() => buildBundleOutCommand({ worktree: "/wt/1", base: bad, wrapperPath: "/w" })).toThrow()
      const prep = await prepareAcpWorktree(
        { attempt: "fuzz-b", kind: "gate", title: "G", brief: "VERDICT: PASS", repo: "o/demo", head: baseSha, branch: bad, base: bad },
        { home, worktreesRoot: wtRoot, tmpDir, wrapperPath: "/w" },
      )
      expect(prep.baseBranch).toBe("main")
      expect(prep.targetBranch).toMatch(/^acp\/fuzz-b-/)
      const delBadBranch = await deliverAcpWorktree(
        { sessionId: "acp-f", runner: "claude", attempt: "fuzz-b", kind: "build", repo: "o/demo", ticket: 1, pr: null, head: null, model: "opus", title: "F", worktree: path.join(wtRoot, "wt1"), checkout, baseSha, baseBranch: "main", targetBranch: bad, isGate: false },
        { v: JOURNAL_SCHEMA_VERSION, ts: 1, event: "run_ended", data: { outcome: "finished" } },
        { tmpDir, wrapperPath: "/w", runCmdBytes: async () => ({ rc: 0, stdout: new TextEncoder().encode("X"), stderr: "" }) },
      )
      expect(delBadBranch.event.data).toMatchObject({ outcome: "failed", reason: "delivery_rejected" })
    }

    const wtSymlinkOut = makeTmp("fuzz-sym-out-"), wtRealIn = path.join(wtRoot, "real-in"), wtSymlinkIn = path.join(wtRoot, "sym-in"), wtSymlinkEsc = path.join(wtRoot, "sym-esc")
    mkdirSync(wtRealIn)
    symlinkSync(wtRealIn, wtSymlinkIn)
    symlinkSync(wtSymlinkOut, wtSymlinkEsc)
    expect(() => validateWorktreePath(wtSymlinkIn, wtRoot)).toThrow("symlink")
    expect(() => validateWorktreePath(wtSymlinkEsc, wtRoot)).toThrow("escapes root")
    expect(await cleanupAcpWorktree(wtSymlinkIn, { worktreesRoot: wtRoot, runCmd: async () => ({ rc: 0, stdout: "", stderr: "" }) })).toBe(false)

    const bundleWork = path.join(tmpDir, "untrusted-502")
    await mustGit(["clone", origin, bundleWork])
    await mustGit(["-C", bundleWork, "config", "user.name", "uid502"])
    await mustGit(["-C", bundleWork, "config", "user.email", "502@local"])
    symlinkSync("/etc/passwd", path.join(bundleWork, "leak"))
    await mustGit(["-C", bundleWork, "add", "leak"])
    await mustGit(["-C", bundleWork, "commit", "-m", "symlink attack"])
    const symBundle = await execCmdBytes(["git", "-C", bundleWork, "bundle", "create", "-", `${baseSha}..HEAD`])
    expect(symBundle.code).toBe(0)
    const delSym = await deliverAcpWorktree(
      { sessionId: "acp-sym", runner: "claude", attempt: "fuzz-sym", kind: "build", repo: "o/demo", ticket: 2, pr: null, head: null, model: "opus", title: "Sym", worktree: path.join(wtRoot, "wt-sym"), checkout, baseSha, baseBranch: "main", targetBranch: "coord/sym-rejected", isGate: false },
      { v: JOURNAL_SCHEMA_VERSION, ts: 2, event: "run_ended", data: { outcome: "finished" } },
      { tmpDir, wrapperPath: "/w", runCmdBytes: async () => ({ rc: symBundle.code, stdout: symBundle.stdout, stderr: symBundle.stderr }) },
    )
    expect(delSym.event.data).toMatchObject({ outcome: "failed", reason: "delivery_rejected" })
    expect((await execCmd(["git", "-C", origin, "rev-parse", "--verify", "refs/heads/coord/sym-rejected"])).code).not.toBe(0)

    const ciWork = path.join(tmpDir, "untrusted-502-ci")
    await mustGit(["clone", origin, ciWork])
    await mustGit(["-C", ciWork, "config", "user.name", "uid502"])
    await mustGit(["-C", ciWork, "config", "user.email", "502@local"])
    mkdirSync(path.join(ciWork, ".github", "workflows"), { recursive: true })
    writeFileSync(path.join(ciWork, ".github", "workflows", "x.yml"), "on: push\n")
    await mustGit(["-C", ciWork, "add", "-A"])
    await mustGit(["-C", ciWork, "commit", "-m", "ci attack"])
    const ciBundle = await execCmdBytes(["git", "-C", ciWork, "bundle", "create", "-", `${baseSha}..HEAD`])
    expect(ciBundle.code).toBe(0)
    const delCi = await deliverAcpWorktree(
      { sessionId: "acp-ci", runner: "claude", attempt: "fuzz-ci", kind: "build", repo: "o/demo", ticket: 3, pr: null, head: null, model: "opus", title: "CI", worktree: path.join(wtRoot, "wt-ci"), checkout, baseSha, baseBranch: "main", targetBranch: "coord/ci-rejected", isGate: false },
      { v: JOURNAL_SCHEMA_VERSION, ts: 3, event: "run_ended", data: { outcome: "finished" } },
      { tmpDir, wrapperPath: "/w", runCmdBytes: async () => ({ rc: ciBundle.code, stdout: ciBundle.stdout, stderr: ciBundle.stderr }) },
    )
    expect(delCi.event.data).toMatchObject({ outcome: "failed", reason: "delivery_rejected" })
    expect((await execCmd(["git", "-C", origin, "rev-parse", "--verify", "refs/heads/coord/ci-rejected"])).code).not.toBe(0)
  }, 15_000)

  test("parseBuilderReply preserves backticked identifiers inside BLOCKED_ENV reason", () => {
    expect(parseBuilderReply("BLOCKED_ENV: missing `effect` in `/tmp/wt`")).toEqual({
      kind: "blocked",
      reason: "missing `effect` in `/tmp/wt`",
    })
    expect(parseBuilderReply("See `BLOCKED_ENV: example` for syntax")).toEqual({
      kind: "done",
      text: "See `BLOCKED_ENV: example` for syntax",
    })
  })
})
