import { afterEach, describe, expect, test } from "bun:test"
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import { Schema } from "effect"
import { ACPSupervisor, makeAcpAdapter, type AcpJob, type AcpRunnerSpec } from "../src/acp"
import {
  cleanupAcpWorktree,
  deliverAcpWorktree,
  prepareAcpWorktree,
  resolveRepoCheckout,
  sanitizeAttemptSlug,
  type AcpDeliveryDeps,
  type AcpDeliveryMeta
} from "../src/acp_delivery"
import { JournalEventSchema, type JournalEvent } from "../src/events.generated"
import * as gate from "../src/gate"
import { journalTargetFile } from "../src/shell"
import { verifyWorktreeDelivery } from "../src/tamper"

const tempDirs: Array<string> = []
const activeSupervisors: Array<ACPSupervisor> = []

const makeTempDir = (prefix = "coord-acp-delivery-"): string => {
  const dir = mkdtempSync(path.join(os.tmpdir(), prefix))
  tempDirs.push(dir)
  return dir
}

afterEach(async () => {
  while (activeSupervisors.length > 0) {
    const sup = activeSupervisors.pop()
    if (sup) await sup.stop().catch(() => undefined)
  }
  while (tempDirs.length > 0) {
    const dir = tempDirs.pop()
    if (dir) rmSync(dir, { recursive: true, force: true })
  }
})

const decodeJournalEvent = Schema.decodeUnknownSync(JournalEventSchema)

const runGit = (cwd: string, args: ReadonlyArray<string>): string => {
  const res = Bun.spawnSync(["git", "-C", cwd, ...args], { stdout: "pipe", stderr: "pipe" })
  const out = new TextDecoder().decode(res.stdout).trim()
  const err = new TextDecoder().decode(res.stderr).trim()
  if (res.exitCode !== 0) throw new Error(`git ${args.join(" ")} failed (${res.exitCode}): ${err || out}`)
  return out
}

function setupRepoAndRemote(baseDir: string, repoSlug = "demo"): { bare: string; checkout: string; headSha: string } {
  const bare = path.join(baseDir, "bare.git")
  const checkout = path.join(baseDir, "Code", repoSlug)
  mkdirSync(path.dirname(checkout), { recursive: true })
  const initBare = Bun.spawnSync(["git", "init", "--bare", "-b", "main", bare], { stdout: "pipe", stderr: "pipe" })
  if (initBare.exitCode !== 0) throw new Error("git init --bare failed")

  runGit(baseDir, ["init", "-b", "main", checkout])
  runGit(checkout, ["config", "user.name", "Test"])
  runGit(checkout, ["config", "user.email", "test@local"])
  writeFileSync(path.join(checkout, "README.md"), "base\n", "utf8")
  runGit(checkout, ["add", "README.md"])
  runGit(checkout, ["commit", "-m", "initial commit"])
  runGit(checkout, ["remote", "add", "origin", bare])
  runGit(checkout, ["push", "-u", "origin", "main"])
  const headSha = runGit(checkout, ["rev-parse", "HEAD"])
  return { bare, checkout, headSha }
}

function makeFakeSandboxDeps(opts: {
  readonly home: string
  readonly worktreesRoot: string
  readonly tmpDir: string
  readonly onGh?: (argv: ReadonlyArray<string>) => { readonly rc: number; readonly stdout: string; readonly stderr: string }
}): { deps: AcpDeliveryDeps; ghCalls: Array<ReadonlyArray<string>> } {
  const ghCalls: Array<ReadonlyArray<string>> = []

  const runCmdBytes: NonNullable<AcpDeliveryDeps["runCmdBytes"]> = async (argv, callOpts) => {
    if (argv[0] === "sudo" && argv.includes("--bundle-in")) {
      const wt = argv[argv.indexOf("--worktree") + 1]!
      const br = argv.includes("--branch") ? argv[argv.indexOf("--branch") + 1]! : null
      const bundleTmp = path.join(opts.tmpDir, `mock-in-${Date.now()}.bundle`)
      writeFileSync(bundleTmp, callOpts?.stdinBytes ?? new Uint8Array())
      try {
        if (existsSync(wt)) rmSync(wt, { recursive: true, force: true })
        mkdirSync(path.dirname(wt), { recursive: true })
        const cl = Bun.spawnSync(["git", "clone", bundleTmp, wt], { stdout: "pipe", stderr: "pipe" })
        if (cl.exitCode !== 0) {
          return { rc: cl.exitCode, stdout: new Uint8Array(), stderr: new TextDecoder().decode(cl.stderr) }
        }
        if (br) {
          runGit(wt, ["checkout", br])
        }
        runGit(wt, ["config", "user.name", "agent-builder"])
        runGit(wt, ["config", "user.email", "agent-builder@local"])
        return { rc: 0, stdout: new Uint8Array(), stderr: "" }
      } finally {
        rmSync(bundleTmp, { force: true })
      }
    }
    if (argv[0] === "sudo" && argv.includes("--bundle-out")) {
      const base = argv[argv.indexOf("--bundle-out") + 1]!
      const wt = argv[argv.indexOf("--worktree") + 1]!
      const res = Bun.spawnSync(["git", "-C", wt, "bundle", "create", "-", `${base}..HEAD`], {
        stdout: "pipe",
        stderr: "pipe"
      })
      return {
        rc: res.exitCode,
        stdout: new Uint8Array(res.stdout),
        stderr: new TextDecoder().decode(res.stderr)
      }
    }
    if (argv[0] === "sudo" && argv.includes("--prune-worktree")) {
      const wt = argv[argv.indexOf("--worktree") + 1]!
      rmSync(wt, { recursive: true, force: true })
      return { rc: 0, stdout: new Uint8Array(), stderr: "" }
    }
    if (argv[0] === "gh") {
      ghCalls.push(argv)
      if (opts.onGh) {
        const res = opts.onGh(argv)
        return { rc: res.rc, stdout: new TextEncoder().encode(res.stdout), stderr: res.stderr }
      }
      return {
        rc: 0,
        stdout: new TextEncoder().encode("https://github.com/shyamsivakumar/demo/pull/42\n"),
        stderr: ""
      }
    }
    const res = Bun.spawnSync([...argv], {
      cwd: callOpts?.cwd,
      stdin: callOpts?.stdinBytes ?? "ignore",
      stdout: "pipe",
      stderr: "pipe"
    })
    return {
      rc: res.exitCode,
      stdout: new Uint8Array(res.stdout),
      stderr: new TextDecoder().decode(res.stderr)
    }
  }

  const runCmd: NonNullable<AcpDeliveryDeps["runCmd"]> = async (argv, callOpts) => {
    const res = await runCmdBytes(argv, callOpts)
    return { rc: res.rc, stdout: new TextDecoder().decode(res.stdout), stderr: res.stderr }
  }

  return {
    deps: {
      home: opts.home,
      worktreesRoot: opts.worktreesRoot,
      tmpDir: opts.tmpDir,
      runCmd,
      runCmdBytes,
      verifyDelivery: verifyWorktreeDelivery
    },
    ghCalls
  }
}

const mkEnded = (overrides?: Partial<JournalEvent> & { readonly outcome?: string; readonly final?: string }): JournalEvent =>
  decodeJournalEvent({
    v: 1,
    ts: 1000,
    event: "job_ended",
    actor: "acp",
    repo: "shyamsivakumar/demo",
    ticket: 7,
    pr: null,
    head: null,
    thread: "acp-1",
    item: null,
    attempt: "ticket:shyamsivakumar/demo#7:a1",
    kind: "build",
    model: "claude",
    arm: null,
    job: null,
    data: {
      session: "acp-1",
      outcome: overrides?.outcome ?? "finished",
      head: null,
      final: overrides?.final ?? "Done",
      runner: "claude"
    }
  })

describe("acp_delivery", () => {
  test("prepareAcpWorktree creates isolated worktree without mutating host HEAD or leaking ephemeral refs", async () => {
    const dir = makeTempDir()
    const { checkout, headSha } = setupRepoAndRemote(dir)
    const wtRoot = realpathSync(mkdirSync(path.join(dir, "wt-root"), { recursive: true }) ? path.join(dir, "wt-root") : path.join(dir, "wt-root"))
    const tmpDir = makeTempDir("coord-acp-tmp-")
    const { deps } = makeFakeSandboxDeps({ home: dir, worktreesRoot: wtRoot, tmpDir })

    // Dirty user file in checkout stays untouched
    writeFileSync(path.join(checkout, "dirty.txt"), "user work", "utf8")

    const buildJob: AcpJob = {
      attempt: "ticket:shyamsivakumar/demo#7:a1",
      kind: "build",
      title: "Build #7",
      brief: "Implement feature",
      repo: "shyamsivakumar/demo",
      ticket: 7,
      base: "main",
      uiVisual: true
    }
    const prepBuild = await prepareAcpWorktree(buildJob, deps)
    expect(prepBuild.baseSha).toBe(headSha)
    expect(prepBuild.baseBranch).toBe("main")
    expect(prepBuild.isGate).toBe(false)
    expect(prepBuild.promptSuffix).toContain("Sandbox delivery instructions:")
    expect(runGit(prepBuild.worktree, ["rev-parse", "HEAD"])).toBe(headSha)
    expect(runGit(checkout, ["branch", "--list", "coord-in-*"])).toBe("")
    expect(runGit(checkout, ["status", "--porcelain"])).toContain("dirty.txt")
    expect(resolveRepoCheckout("shyamsivakumar/demo", null, dir)).toBe(checkout)

    const gateJob: AcpJob = { ...buildJob, attempt: "gate:shyamsivakumar/demo#7:head", kind: "gate", pr: 12, head: headSha, uiVisual: true }
    const prepGate = await prepareAcpWorktree(gateJob, deps)
    expect(prepGate.isGate).toBe(true)
    expect(prepGate.promptSuffix).toContain(`CHECK: PASS/FAIL ${headSha}`)
    expect(prepGate.promptSuffix).toContain(`PROVIDES: PASS/FAIL ${headSha}`)
    expect(prepGate.promptSuffix).toContain(`UI_VISUAL: PASS/FAIL ${headSha}`)
    expect(prepGate.promptSuffix).toContain("VERDICT: PASS or VERDICT: FAIL")
  })

  test("deliverAcpWorktree verifies, pushes, creates PR, and cleans up staging for build & fix", async () => {
    const dir = makeTempDir()
    const { bare, checkout, headSha } = setupRepoAndRemote(dir)
    const wtRoot = realpathSync((mkdirSync(path.join(dir, "wt-root"), { recursive: true }), path.join(dir, "wt-root")))
    const tmpDir = makeTempDir("coord-acp-tmp-")
    const { deps, ghCalls } = makeFakeSandboxDeps({ home: dir, worktreesRoot: wtRoot, tmpDir })

    const prep = await prepareAcpWorktree({
      attempt: "ticket:shyamsivakumar/demo#7:a1",
      kind: "build",
      title: "Build #7",
      brief: "Implement feature",
      repo: "shyamsivakumar/demo",
      ticket: 7,
      base: "main"
    }, deps)

    writeFileSync(path.join(prep.worktree, "src_feat.ts"), "export const x = 1\n", "utf8")
    runGit(prep.worktree, ["add", "src_feat.ts"])
    runGit(prep.worktree, ["commit", "-m", "add feature"])
    const newHead = runGit(prep.worktree, ["rev-parse", "HEAD"])

    const meta: AcpDeliveryMeta = {
      sessionId: "acp-1",
      runner: "claude",
      attempt: "ticket:shyamsivakumar/demo#7:a1",
      kind: "build",
      repo: "shyamsivakumar/demo",
      ticket: 7,
      pr: null,
      head: null,
      model: "opus",
      title: "Build #7",
      worktree: prep.worktree,
      checkout,
      baseSha: prep.baseSha,
      baseBranch: prep.baseBranch,
      targetBranch: prep.targetBranch,
      allowedPaths: ["src_feat.ts"],
      isGate: false
    }

    const res = await deliverAcpWorktree(meta, mkEnded(), deps)
    expect((res.event.data as any).outcome).toBe("finished")
    expect(res.event.head).toBe(newHead)
    expect(res.extraEvents).toHaveLength(1)
    expect(res.extraEvents[0]?.event).toBe("pr_opened")
    expect(res.extraEvents[0]?.pr).toBe(42)
    expect(res.extraEvents[0]?.head).toBe(newHead)
    expect(ghCalls).toHaveLength(1)
    expect(ghCalls[0]).toContain("create")
    expect(runGit(bare, ["rev-parse", `refs/heads/${prep.targetBranch}`])).toBe(newHead)
    // Staging worktrees and temp refs cleaned up
    expect(runGit(checkout, ["worktree", "list", "--porcelain"]).split("\n").filter((l) => l.startsWith("worktree "))).toHaveLength(1)
    expect(runGit(checkout, ["branch", "--list", "coord-out-*"])).toBe("")

    // Fix pushes pr_updated
    writeFileSync(path.join(prep.worktree, "src_feat.ts"), "export const x = 2\n", "utf8")
    runGit(prep.worktree, ["add", "src_feat.ts"])
    runGit(prep.worktree, ["commit", "-m", "fix feature"])
    const fixHead = runGit(prep.worktree, ["rev-parse", "HEAD"])
    const fixRes = await deliverAcpWorktree(
      { ...meta, kind: "fix", pr: 42, head: newHead, baseSha: headSha },
      mkEnded(),
      deps
    )
    expect(fixRes.extraEvents).toHaveLength(1)
    expect(fixRes.extraEvents[0]?.event).toBe("pr_updated")
    expect(fixRes.extraEvents[0]?.pr).toBe(42)
    expect(fixRes.extraEvents[0]?.head).toBe(fixHead)
    expect(runGit(bare, ["rev-parse", `refs/heads/${prep.targetBranch}`])).toBe(fixHead)
  })

  test("deliverAcpWorktree rejects empty bundle and disallowed paths without pushing", async () => {
    const dir = makeTempDir()
    const { bare, checkout } = setupRepoAndRemote(dir)
    const wtRoot = realpathSync((mkdirSync(path.join(dir, "wt-root"), { recursive: true }), path.join(dir, "wt-root")))
    const tmpDir = makeTempDir("coord-acp-tmp-")
    const { deps, ghCalls } = makeFakeSandboxDeps({ home: dir, worktreesRoot: wtRoot, tmpDir })

    const prep = await prepareAcpWorktree({
      attempt: "ticket:shyamsivakumar/demo#8:a1",
      kind: "build",
      title: "Build #8",
      brief: "Test",
      repo: "shyamsivakumar/demo",
      ticket: 8
    }, deps)

    const baseMeta: AcpDeliveryMeta = {
      sessionId: "acp-2",
      runner: "claude",
      attempt: "ticket:shyamsivakumar/demo#8:a1",
      kind: "build",
      repo: "shyamsivakumar/demo",
      ticket: 8,
      pr: null,
      head: null,
      model: "opus",
      title: "Build #8",
      worktree: prep.worktree,
      checkout,
      baseSha: prep.baseSha,
      baseBranch: prep.baseBranch,
      targetBranch: prep.targetBranch,
      allowedPaths: ["allowed.ts"],
      isGate: false
    }

    // No commits produced
    const emptyRes = await deliverAcpWorktree(baseMeta, mkEnded(), deps)
    expect((emptyRes.event.data as any).outcome).toBe("failed")
    expect((emptyRes.event.data as any).reason).toBe("no_commits_produced")
    expect(emptyRes.extraEvents).toHaveLength(0)

    // Out-of-scope edit rejected before push
    writeFileSync(path.join(prep.worktree, "secret_file.ts"), "oops\n", "utf8")
    runGit(prep.worktree, ["add", "secret_file.ts"])
    runGit(prep.worktree, ["commit", "-m", "out of scope"])
    const scopeRes = await deliverAcpWorktree(baseMeta, mkEnded(), deps)
    expect((scopeRes.event.data as any).outcome).toBe("failed")
    expect((scopeRes.event.data as any).reason).toContain("delivery_rejected:disallowed_paths")
    expect(scopeRes.extraEvents).toHaveLength(0)
    expect(ghCalls).toHaveLength(0)
    expect(runGit(bare, ["branch", "--list", prep.targetBranch])).toBe("")
  })

  test("deliverAcpWorktree emits gate_verdict PASS/FAIL or verdict_block_missing for gate jobs", async () => {
    const sha = "a".repeat(40)
    const meta: AcpDeliveryMeta = {
      sessionId: "acp-gate-1",
      runner: "claude",
      attempt: `gate:shyamsivakumar/demo#9:${sha}`,
      kind: "gate",
      repo: "shyamsivakumar/demo",
      ticket: 9,
      pr: 9,
      head: sha,
      model: "gpt-6.2-sol",
      title: "Gate #9",
      worktree: "/Users/agent-builder/worktrees/mock",
      checkout: "/tmp/unused",
      baseSha: sha,
      baseBranch: "main",
      targetBranch: "acp/pr-9",
      isGate: true
    }

    const passReply = [
      "Looks clean.",
      "```json",
      JSON.stringify({ verdict: "PASS", findings: [] }),
      "```",
      `CHECK: PASS ${sha}`,
      `PROVIDES: PASS ${sha}`,
      "VERDICT: PASS"
    ].join("\n")

    const passRes = await deliverAcpWorktree(meta, mkEnded({ final: passReply }), {})
    expect(passRes.extraEvents).toHaveLength(1)
    expect(passRes.extraEvents[0]?.event).toBe("gate_verdict")
    expect(gate.decide(passRes.extraEvents, "shyamsivakumar/demo", 9, sha, { base: "main" }).verdict).toBe("PASS")

    const failReply = [
      "Bug found.",
      "```json",
      JSON.stringify({ verdict: "FAIL", findings: [{ severity: "major", path: "a.ts", line: 1, text: "bug" }] }),
      "```",
      `CHECK: PASS ${sha}`,
      `PROVIDES: PASS ${sha}`,
      "VERDICT: FAIL"
    ].join("\n")
    const failRes = await deliverAcpWorktree(meta, mkEnded({ final: failReply }), {})
    expect(failRes.extraEvents[0]?.event).toBe("gate_verdict")
    expect(gate.decide(failRes.extraEvents, "shyamsivakumar/demo", 9, sha, { base: "main" }).verdict).toBe("FAIL")

    const missingRes = await deliverAcpWorktree(meta, mkEnded({ final: "no verdict markers" }), {})
    expect(missingRes.extraEvents).toHaveLength(1)
    expect(missingRes.extraEvents[0]?.event).toBe("verdict_block_missing")
  })

  test("ACPSupervisor prepares worktree from inbox and emits pr_opened on poll()", async () => {
    const dir = makeTempDir()
    const { bare, checkout } = setupRepoAndRemote(dir)
    const wtRoot = realpathSync((mkdirSync(path.join(dir, "wt-root"), { recursive: true }), path.join(dir, "wt-root")))
    const stateDir = path.join(dir, "state")
    const inboxDir = path.join(stateDir, "acp-inbox")
    const logDir = path.join(dir, "logs")
    const journalDir = path.join(dir, "journal")
    const tmpDir = makeTempDir("coord-acp-tmp-")
    const { deps } = makeFakeSandboxDeps({ home: dir, worktreesRoot: wtRoot, tmpDir })

    // Fake ACP agent that edits a file and commits inside cwd
    const agentPath = path.join(dir, "agent_builder.py")
    writeFileSync(
      agentPath,
      `#!/usr/bin/env python3
import json, os, subprocess, sys
sid = "acp-live-1"
cwd = os.getcwd()
for raw in sys.stdin:
    line = raw.strip()
    if not line: continue
    msg = json.loads(line)
    m = msg.get("method")
    mid = msg.get("id")
    if m == "initialize":
        print(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": 1, "agentCapabilities": {}}}), flush=True)
    elif m == "session/new":
        cwd = (msg.get("params") or {}).get("cwd") or cwd
        print(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"sessionId": sid}}), flush=True)
    elif m == "session/set_mode":
        print(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"ok": True}}), flush=True)
    elif m == "session/prompt":
        with open(os.path.join(cwd, "built.ts"), "w") as f:
            f.write("export const built = true\\n")
        subprocess.run(["git", "-C", cwd, "add", "built.ts"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["git", "-C", cwd, "commit", "-m", "agent commit"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Committed built.ts"}}}}), flush=True)
        print(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"stopReason": "end_turn"}}), flush=True)
`,
      "utf8"
    )
    chmodSync(agentPath, 0o755)

    const registry: Record<string, AcpRunnerSpec> = {
      claude: { command: [agentPath], mode: "bypassPermissions", enabled: true }
    }
    const adapter = makeAcpAdapter({ stateDir, inboxDir })
    const cleanedPaths: Array<string> = []
    const sup = new ACPSupervisor({
      stateDir,
      inboxDir,
      logDir,
      journalDir,
      registry,
      workspaceHooks: {
        prepare: (job) => prepareAcpWorktree(job, deps),
        deliver: (meta, ev) => deliverAcpWorktree(meta, ev, deps),
        cleanup: async (worktree) => {
          cleanedPaths.push(worktree)
          return cleanupAcpWorktree(worktree, deps)
        }
      }
    })
    activeSupervisors.push(sup)

    const sid = await adapter.start({
      attempt: "ticket:shyamsivakumar/demo#15:a1",
      title: "Demo #15",
      brief: "Build built.ts",
      kind: "build",
      repo: "shyamsivakumar/demo",
      ticket: 15,
      base: "main",
      checkout,
      allowedPaths: ["built.ts"]
    })
    expect(sid).toStartWith("acp-")

    await sup.drainInbox()
    const target = journalTargetFile(journalDir, Date.now() / 1000)
    const readRows = () =>
      existsSync(target)
        ? readFileSync(target, "utf8")
            .trim()
            .split("\n")
            .filter(Boolean)
            .map((line) => JSON.parse(line) as JournalEvent)
        : []
    for (let i = 0; i < 40; i += 1) {
      await sup.poll()
      if (readRows().some((e) => e.event === "pr_opened")) break
      await Bun.sleep(50)
    }

    const events = readRows()
    const names = events.map((e) => e.event)
    expect(names).toContain("job_ended")
    expect(names).toContain("pr_opened")
    const opened = events.find((e) => e.event === "pr_opened")!
    expect(opened.pr).toBe(42)
    const slug = sanitizeAttemptSlug("ticket:shyamsivakumar/demo#15:a1")
    expect(runGit(bare, ["rev-parse", `refs/heads/acp/${slug}`])).toBe(String(opened.head))
    expect(cleanedPaths).toHaveLength(1)
    expect(existsSync(cleanedPaths[0]!)).toBe(false)

    // cleanupAcpWorktree returns false without throwing for out-of-root paths
    expect(await cleanupAcpWorktree("/tmp/not-a-worktree", deps)).toBe(false)
  })
})
