import { afterEach, describe, expect, spyOn, test } from "bun:test"
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import {
  buildBundleInCommand,
  buildBundleOutCommand,
  buildIsolatedCommand,
  buildPruneWorktreeCommand,
  checkHostLoadHeadroom,
  cleanupAcpWorktree,
  DEFAULT_ACP_CONFIG_PATH,
  deliverAcpWorktree,
  loadAcpRegistry,
  makeAcpAdapter,
  prepareAcpWorktree,
  runIsolationProbes,
  serveAcpSupervisor,
  stripSecretEnv,
  validateWorktreePath,
} from "../src/sandbox"
import { type CoordEvent, JOURNAL_SCHEMA_VERSION, readJournal } from "../src/state"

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
