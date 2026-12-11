import { afterEach, describe, expect, test } from "bun:test"
import { chmodSync, existsSync, lstatSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, readlinkSync, rmSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import { Result, Schema } from "effect"
import {
  acquireLease, appendEvents, checkInvariants, type CoordEvent, EventKindSchema, execCmd, expireLeases, foldFrom,
  foldState, JOURNAL_SCHEMA_VERSION, parseCommitSha, parseJournalLines, parseTreeSha, parseVendor, readJournal,
  releaseLease, renewLease, resolveConfigPath, resolveRepoRoot, resolveSelfRepo, sha256Hex, splitLines, stepEvent, toMs, verifyWarmWorktreeInvariant,
} from "../src/state"
import {
  ACP_SUPERVISOR_LABEL, buildPureBuilderPrompt, type CompletedRun, decideTick,
  defaultLaunchBuilder, discoverRepoSkills, ensureCachedNodeModules, initCoordConfig, installCoordinator, loadTicketRepos,
  prewarmHostCheck, renderLaunchdPlist, replayJournalWindow, runCachedHostCheck, runTick, runWatchdog,
  touchesKernelPath, V2_TICK_LABEL, WATCHDOG_LABEL, withWarmCheckWorktree,
} from "../src/loop"

const temps: string[] = []
const makeTmp = (prefix: string) => {
  const dir = mkdtempSync(path.join(os.tmpdir(), prefix))
  temps.push(dir)
  return dir
}
const makeWritable = (p: string) => {
  try {
    const st = lstatSync(p)
    if (st.isSymbolicLink()) return
    if (st.isDirectory()) {
      chmodSync(p, 0o755)
      for (const ent of readdirSync(p)) makeWritable(path.join(p, ent))
    }
  } catch {}
}
afterEach(() => {
  while (temps.length > 0) {
    const d = temps.pop()!
    makeWritable(d)
    rmSync(d, { recursive: true, force: true })
  }
})

const HEAD_A = "a".repeat(40)
const HEAD_B = "b".repeat(40)

describe("leases and folding", () => {
  test("acquire, compete, renew, expire via TTL, and release", () => {
    const t0 = 1_700_000_000_000
    const s0 = foldState([], t0)
    const a1 = acquireLease(s0, "o/r#1", "w1", 10_000, t0, { repo: "o/r", ticket: 1 })
    expect(a1.ok).toBe(true)
    if (!a1.ok) throw new Error("expected acquire")
    expect(s0.activeLeases(t0)).toHaveLength(1)

    const comp = acquireLease(s0, "o/r#1", "w2", 10_000, t0 + 1000)
    expect(comp.ok).toBe(false)
    if (!comp.ok) expect(comp.heldBy.owner).toBe("w1")

    expect(renewLease(s0, "o/r#1", "w2", 10_000, t0 + 2000)).toEqual({ ok: false, reason: "held_by_w1" })
    expect(renewLease(s0, "o/r#9", "w1", 10_000, t0 + 2000)).toEqual({ ok: false, reason: "not_held" })
    const ren = renewLease(s0, "o/r#1", "w1", 15_000, t0 + 5000)
    expect(ren.ok).toBe(true)
    if (ren.ok) expect(ren.lease.expiresAt).toBe(t0 + 20_000)

    expect(renewLease(s0, "o/r#1", "w1", 5_000, t0 + 20_000)).toEqual({ ok: false, reason: "expired" })
    const exp = expireLeases(s0, t0 + 20_000)
    expect(exp).toHaveLength(1)
    expect(exp[0]?.event).toBe("lease_expired")
    expect(s0.activeLeases(t0 + 20_000)).toHaveLength(0)

    const a2 = acquireLease(s0, "o/r#1", "w2", 10_000, t0 + 20_001)
    expect(a2.ok).toBe(true)
    if (!a2.ok) throw new Error("expected acquire after expiry")

    const rel = releaseLease("o/r#1", "w2", "done", t0 + 21_000)
    const s1 = foldState([a1.event, ren.ok ? ren.event : a1.event, ...exp, a2.event, rel], t0 + 22_000)
    expect(s1.activeLeases(t0 + 22_000)).toHaveLength(0)

    const sExpiredFold = foldState([a1.event], t0 + 10_000)
    expect(sExpiredFold.activeLeases(t0 + 10_000)).toHaveLength(0)
    expect(acquireLease(sExpiredFold, "o/r#1", "w3", 5_000, t0 + 10_000).ok).toBe(true)
  })
})

describe("journal round-trip", () => {
  test("appendEvents, readJournal, and parseJournalLines skip malformed lines", async () => {
    const dir = makeTmp("coord-j-")
    const ts = Date.UTC(2026, 11, 10, 9, 0, 0)
    const events: CoordEvent[] = [
      { v: JOURNAL_SCHEMA_VERSION, ts, event: "run_started", actor: "tick", repo: "o/r", ticket: 7 },
      { v: JOURNAL_SCHEMA_VERSION, ts: ts + 1000, event: "pr_merged", actor: "tick", repo: "o/r", ticket: 7, pr: 11 },
    ]
    await appendEvents(dir, events)
    const file = path.join(dir, "events-2026-12.jsonl")
    expect(existsSync(file)).toBe(true)
    writeFileSync(file, `${readFileSync(file, "utf8")}{not-json\n{"ts":1,"event":""}\n{"ts":2,"event":"tick_ended","data":null}\n`)

    const res = await readJournal(dir)
    expect(res.unreadable).toBe(0)
    expect(res.events).toHaveLength(3)
    expect(res.unknown).toEqual([
      { line: 3, reason: "invalid_json" },
      { line: 4, reason: "schema_mismatch" },
    ])
    const direct = parseJournalLines(["", "bad", '{"ts":5,"event":"decision_opened","data":null}'])
    expect(direct.events).toHaveLength(1)
    expect(direct.unknown).toEqual([{ line: 2, reason: "invalid_json" }])
  })
})

describe("pure builder prompt and skills", () => {
  test("includes repo-local skills and AGENT-RULES without gh/push/gatekeep ceremony", () => {
    const repo = makeTmp("coord-repo-")
    mkdirSync(path.join(repo, "coordinator", "config"), { recursive: true })
    mkdirSync(path.join(repo, ".agents", "skills", "verify-foo"), { recursive: true })
    writeFileSync(path.join(repo, "coordinator", "config", "AGENT-RULES.md"), "1. Keep minimal. [expires: 2027-01-01]\n")
    writeFileSync(path.join(repo, ".agents", "skills", "verify-foo", "SKILL.md"), "---\nname: verify-foo\ndescription: Verify foo invariants\n---\nBody\n")

    const skills = discoverRepoSkills(repo)
    expect(skills.skills.map((s) => s.name)).toEqual(["verify-foo"])
    const prompt = buildPureBuilderPrompt({
      repo: "o/r",
      ticket: 42,
      title: "Fix widget",
      body: "Ensure widget returns 200",
      repoRoot: repo,
      repairFindings: "Missing edge check",
    })
    expect(prompt).toContain("verify-foo: Verify foo invariants (.agents/skills/verify-foo/SKILL.md)")
    expect(prompt).toContain("1. Keep minimal.")
    expect(prompt).toContain("Gate Findings (fix only these):")
    expect(prompt).toContain("Missing edge check")
    expect(prompt).toContain("Time budget: 15m.")
    expect(prompt).toContain("BLOCKED_ENV:")
    for (const banned of ["gh issue", "gh pr", "git push", "coordq gatekeep", "best-of-25"]) {
      expect(prompt.toLowerCase()).not.toContain(banned)
    }

    // Verify omission notice when repo skills exceed the 2048-byte budget
    const bigRepo = makeTmp("coord-big-skills-")
    for (let i = 0; i < 15; i += 1) {
      const sName = `skill-${String(i).padStart(2, "0")}`
      mkdirSync(path.join(bigRepo, ".agents", "skills", sName), { recursive: true })
      writeFileSync(
        path.join(bigRepo, ".agents", "skills", sName, "SKILL.md"),
        `---\nname: ${sName}\ndescription: ${"Long skill description ".repeat(8)}#${i}\n---\nBody\n`,
      )
    }
    const bigSkills = discoverRepoSkills(bigRepo)
    expect(bigSkills.omittedCount).toBeGreaterThan(0)
    const bigPrompt = buildPureBuilderPrompt({ repo: "o/r", ticket: 43, title: "Big", body: "B", repoRoot: bigRepo })
    expect(bigPrompt).toContain(`(${bigSkills.omittedCount} additional repo skill(s) omitted due to byte budget; inspect .agents/skills/ if needed)`)

    const realRoot = resolveRepoRoot()
    const realPrompt = buildPureBuilderPrompt({ repo: "shyam/mac-ops", ticket: 1, title: "T", body: "B", repoRoot: realRoot })
    expect(realPrompt).toContain(".agents/skills/")
    expect(realPrompt).not.toContain("coordq gatekeep")
    expect(realPrompt).not.toContain("best-of-25")
  })
})

describe("runTick hermetic pipeline", () => {
  test("dry-run admits up to maxConcurrent without side effects", async () => {
    const jDir = makeTmp("coord-tick-dry-")
    const sDir = makeTmp("coord-tick-dry-s-")
    const repoRoot = makeTmp("coord-tick-repo-")
    let launched = 0
    const res = await runTick({
      dryRun: true,
      journalDir: jDir,
      stateDir: sDir,
      repoRoot,
      nowMs: 1_700_000_000_000,
      maxConcurrent: 1,
      maxLoad: 10_000,
      issues: [
        { repo: "o/r", number: 1, title: "First", body: "A", labels: ["stage:todo"] },
        { repo: "o/r", number: 2, title: "Second", body: "B", labels: ["stage:todo"] },
      ],
      launchRunner: async () => { launched += 1; return { ok: true } },
    })
    expect(res.ok).toBe(true)
    expect(res.dryRun).toBe(true)
    expect(res.admitted).toEqual(["o/r#1"])
    expect(launched).toBe(0)
    expect((await readJournal(jDir)).events).toHaveLength(0)
  })

  test("mocked 3-stage pipeline merges on cross-vendor PASS and releases lease", async () => {
    const jDir = makeTmp("coord-tick-pass-")
    const sDir = makeTmp("coord-tick-pass-s-")
    const repoRoot = makeTmp("coord-tick-repo-")
    const ghCalls: string[][] = []
    let merged = 0
    const run: CompletedRun = {
      repo: "o/r", ticket: 10, pr: 10, head: HEAD_A, worktree: "/tmp/wt-10",
      runner: "claude", model: "claude-opus", thread: "t-build", acceptanceCriteria: "Must pass tests",
    }
    const res = await runTick({
      journalDir: jDir, stateDir: sDir, repoRoot, nowMs: 1_700_000_010_000, maxLoad: 10_000,
      issues: [{ repo: "o/r", number: 11, title: "New", body: "Do it", labels: ["stage:todo"] }],
      completedRuns: [run],
      gh: async (args) => { ghCalls.push([...args]); return { code: 0, stdout: "", stderr: "" } },
      launchRunner: async () => ({ ok: true, runId: "acp-11" }),
      extractDiff: async () => ({ diff: "+const x = 1\n", bundlePath: "/tmp/out.bundle" }),
      runHostCheck: async () => ({ command: "bun test", exitCode: 0, output: "1 pass" }),
      runGateReviewer: async (req) => {
        expect(req.runner).toBe("codex")
        return {
          reviewerModel: "gpt-6.2-sol",
          thread: "t-gate",
          reply: `\`\`\`json\n{"verdict":"PASS","findings":[]}\n\`\`\`\nCHECK: PASS ${HEAD_A}\nVERDICT: PASS`,
        }
      },
      applyBundleAndMerge: async () => { merged += 1; return { ok: true } },
    })
    expect(res.admitted).toEqual(["o/r#11"])
    expect(res.completed).toEqual(["o/r#10"])
    expect(merged).toBe(1)
    expect(ghCalls.some((a) => a[0] === "issue" && a[1] === "close" && a[2] === "10")).toBe(true)
    const j = await readJournal(jDir)
    const kinds = j.events.map((e) => e.event)
    expect(kinds).toContain("check_ran")
    expect(kinds).toContain("gate_verdict")
    expect(kinds).toContain("pr_merged")
    expect(kinds).toContain("lease_released")
    expect(foldState(j.events).merged.has("o/r#10")).toBe(true)
  })

  test("gate FAIL triggers max 1 fix round then opens decision_opened on second fail", async () => {
    const jDir = makeTmp("coord-tick-fail-")
    const sDir = makeTmp("coord-tick-fail-s-")
    const repoRoot = makeTmp("coord-tick-repo-")
    const decisionsPath = path.join(makeTmp("coord-dec-"), "decisions.json")
    const launchKinds: string[] = []
    const run: CompletedRun = {
      repo: "o/r", ticket: 20, pr: 20, head: HEAD_B, worktree: "/tmp/wt-20",
      runner: "codex", model: "gpt-6.2-sol", thread: "t-b", acceptanceCriteria: "Work",
    }
    const baseOpts = {
      journalDir: jDir, stateDir: sDir, repoRoot, maxLoad: 10_000, decisionsPath, issues: [], completedRuns: [run],
      gh: async () => ({ code: 0, stdout: "", stderr: "" }),
      launchRunner: async (r: { kind: "build" | "fix" }) => { launchKinds.push(r.kind); return { ok: true } },
      extractDiff: async () => ({ diff: "+bad\n" }),
      runHostCheck: async () => ({ command: "bun test", exitCode: 0, output: "1 pass" }),
      runGateReviewer: async () => ({
        reviewerModel: "claude-opus",
        thread: "t-g",
        reply: `\`\`\`json\n{"verdict":"FAIL","findings":[{"severity":"critical","path":"a.ts","line":1,"text":"bad"}]}\n\`\`\`\nCHECK: FAIL ${HEAD_B}\nVERDICT: FAIL`,
      }),
    }
    const r1 = await runTick({ ...baseOpts, nowMs: 1_700_000_020_000 })
    expect(launchKinds).toEqual(["fix"])
    expect(r1.decisionsOpened).toEqual([])

    const r2 = await runTick({ ...baseOpts, nowMs: 1_700_000_030_000 })
    expect(launchKinds).toEqual(["fix"])
    expect(r2.decisionsOpened).toEqual(["o/r#20"])
    const decs = JSON.parse(readFileSync(decisionsPath, "utf8")) as Array<Record<string, unknown>>
    expect(decs).toHaveLength(1)
    expect(decs[0]?.target).toBe("o/r#20")
    expect(foldState((await readJournal(jDir)).events).decisions.has("o/r#20")).toBe(true)
  })

  test("red host check short-circuits directly to fix without calling runGateReviewer or enqueuing ACP gate", async () => {
    const jDir = makeTmp("coord-red-chk-j-")
    const sDir = makeTmp("coord-red-chk-s-")
    const repoRoot = makeTmp("coord-red-chk-r-")
    const launchPrompts: string[] = []
    let gateCalls = 0
    const run: CompletedRun = {
      repo: "o/r", ticket: 21, pr: 21, head: HEAD_B, worktree: "/tmp/wt-21",
      runner: "claude", model: "claude-opus", thread: "t-b", acceptanceCriteria: "Must pass",
    }
    const rInline = await runTick({
      journalDir: jDir, stateDir: sDir, repoRoot, nowMs: 1_700_000_040_000, maxLoad: 10_000,
      issues: [], completedRuns: [run],
      gh: async () => ({ code: 0, stdout: "", stderr: "" }),
      launchRunner: async (r) => { launchPrompts.push(r.prompt); return { ok: true } },
      extractDiff: async () => ({ diff: "+bad\n" }),
      runHostCheck: async () => ({ command: "bun test", exitCode: 1, output: "FAIL test/a.test.ts: expected 1 got 2" }),
      runGateReviewer: async () => { gateCalls += 1; return { reply: "", reviewerModel: "gpt-6.2-sol", thread: "g-1" } },
    })
    expect(gateCalls).toBe(0)
    expect(launchPrompts).toHaveLength(1)
    expect(launchPrompts[0]).toContain("FAIL test/a.test.ts: expected 1 got 2")
    expect(rInline.emitted.some((e) => e.event === "check_ran")).toBe(true)
    expect(rInline.emitted.some((e) => e.event === "gate_verdict")).toBe(false)

    // Also verify async completedBuilders path skips enqueuing an ACP gate job on red host check
    const jAsync = makeTmp("coord-red-async-j-"), sAsync = makeTmp("coord-red-async-s-")
    await appendEvents(jAsync, [
      { v: 2, ts: 1_700_000_090_000, event: "run_started", actor: "tick", repo: "o/r", ticket: 22, pr: 22, runner: "claude", model: "opus", thread: "t-b", attempt: "build:o/r#22:1", kind: "build" },
      { v: 2, ts: 1_700_000_095_000, event: "run_ended", actor: "acp-supervisor", repo: "o/r", ticket: 22, pr: 22, head: HEAD_A, runner: "claude", model: "opus", thread: "t-b", attempt: "build:o/r#22:1", kind: "build", data: { outcome: "finished", branch: "coord/t-22", base: "main", checkout: "/tmp/co", runner: "claude", model: "opus" } },
    ])
    const asyncLaunch: string[] = []
    const rAsync = await runTick({
      journalDir: jAsync, stateDir: sAsync, repoRoot, nowMs: 1_700_000_100_000, maxLoad: 10_000, issues: [],
      gh: async () => ({ code: 0, stdout: "[]", stderr: "" }),
      launchRunner: async (r) => { asyncLaunch.push(r.kind); return { ok: true } },
      extractDiff: async () => ({ diff: "+broken\n" }),
      runHostCheck: async () => ({ command: "bun test", exitCode: 1, output: "typecheck failed line 1\ntypecheck failed line 2" }),
    })
    expect(asyncLaunch).toEqual(["fix"])
    expect(rAsync.emitted.some((e) => e.event === "run_started" && e.kind === "gate")).toBe(false)
    expect(existsSync(path.join(sAsync, "acp-inbox"))).toBe(false)
  })

  test("expired lease triggers best-effort ACP stop when supervisor state matches target", async () => {
    const jDir = makeTmp("coord-exp-j-"), sDir = makeTmp("coord-exp-s-"), repoRoot = makeTmp("coord-exp-r-")
    await appendEvents(jDir, [
      { v: 2, ts: 1_700_000_000_000, event: "lease_acquired", actor: "tick", repo: "o/r", ticket: 77, data: { target: "o/r#77", owner: "tick", acquiredAt: 1_700_000_000_000, expiresAt: 1_700_000_010_000, ttlMs: 10_000 } },
    ])
    writeFileSync(path.join(sDir, "acp-supervisor.json"), JSON.stringify({
      version: 1,
      supervisor_pid: process.pid,
      updated_at: 1_700_000_005_000,
      sessions: {
        "acp-77": { session_id: "acp-77", runner: "claude", pid: process.pid, attempt: "build:o/r#77:1", repo: "o/r", title: "o/r#77", started_at: 1_700_000_001_000 },
        "acp-7": { session_id: "acp-7", runner: "claude", pid: process.pid, attempt: "build:o/r#7:1", repo: "o/r", title: "o/r#7", started_at: 1_700_000_001_000 },
      },
    }))
    const res = await runTick({ journalDir: jDir, stateDir: sDir, repoRoot, nowMs: 1_700_000_020_000, maxLoad: 10_000, issues: [] })
    expect(res.expired).toBe(1)
    const inbox = readdirSync(path.join(sDir, "acp-inbox"))
    expect(inbox).toHaveLength(1)
    const stopMsg = JSON.parse(readFileSync(path.join(sDir, "acp-inbox", inbox[0]!), "utf8")) as Record<string, unknown>
    expect(stopMsg).toEqual({ type: "stop", sessionId: "acp-77" })
  })
})

describe("installCoordinator and renderLaunchdPlist", () => {
  test("renders plists and supports dry-run, live install, and receipt SHA-256 verify", async () => {
    const checkout = makeTmp("coord-co-"), home = makeTmp("coord-home-")
    mkdirSync(path.join(checkout, "coordinator", "core-ts", "dist"), { recursive: true })
    mkdirSync(path.join(checkout, "scripts"), { recursive: true })
    const binBytes = "fake-coord-binary-v2"
    writeFileSync(path.join(checkout, "coordinator", "core-ts", "dist", "coord"), binBytes)
    writeFileSync(path.join(checkout, "scripts", "emit_m1_health.py"), "#!/usr/bin/env python3\n")

    const tickPlist = renderLaunchdPlist(V2_TICK_LABEL, home, 45)
    expect(tickPlist).toContain(V2_TICK_LABEL)
    expect(tickPlist).toContain("<string>tick</string>")
    expect(tickPlist).toContain("<integer>45</integer>")
    const acpPlist = renderLaunchdPlist(ACP_SUPERVISOR_LABEL, home, undefined, checkout)
    expect(acpPlist).toContain(ACP_SUPERVISOR_LABEL)
    expect(acpPlist).toContain("<string>acp-serve</string>")
    expect(acpPlist).toContain("<key>KeepAlive</key>")
    expect(acpPlist).toContain("<key>COORD_ROOT</key>")
    expect(acpPlist).toContain(checkout)

    const dry = await installCoordinator({ checkout, home, dryRun: true, now: 1_700_000_000 })
    expect(dry.ok).toBe(true)
    expect(dry.dryRun).toBe(true)
    expect(dry.wouldWrite?.length).toBeGreaterThanOrEqual(6)
    expect(existsSync(dry.receiptPath)).toBe(false)

    const live = await installCoordinator({ checkout, home, now: 1_700_000_000, reloadLaunchd: false })
    expect(live.ok).toBe(true)
    expect(existsSync(live.binLink)).toBe(true)
    const receipt = JSON.parse(readFileSync(live.receiptPath, "utf8")) as Record<string, unknown>
    expect(receipt.binary_sha256).toBe(sha256Hex(binBytes))

    const okVerify = await installCoordinator({ checkout, home, verifyOnly: true })
    expect(okVerify.ok).toBe(true)
    expect(okVerify.verified).toBe(true)
    expect(okVerify.issues).toEqual([])

    writeFileSync(live.stagedBinary, "tampered")
    const badVerify = await installCoordinator({ checkout, home, verifyOnly: true })
    expect(badVerify.ok).toBe(false)
    expect(badVerify.issues?.some((i) => i.includes("binary_sha256 mismatch"))).toBe(true)
  })
})

describe("live multi-repo discovery, v1 rows, and async 2-tick flow", () => {
  test("v1 epoch-second rows with actor null and merged event fold cleanly", () => {
    const parsed = parseJournalLines([JSON.stringify({ v: 1, ts: 1796900368.592, event: "merged", actor: null, repo: "o/r", ticket: 9, pr: 12 })])
    expect(parsed.unknown).toHaveLength(0); expect(parsed.events).toHaveLength(1); expect(parsed.events[0]?.actor).toBeNull()
    const st = foldState(parsed.events)
    expect(st.merged.has("o/r#9")).toBe(true); expect(st.merged.has("o/r#12")).toBe(true)
  })

  test("loadTicketRepos and Stage 2 skip maxBuilders:0 and always pass -R <repo>", async () => {
    const repoRoot = makeTmp("coord-multi-"), jDir = makeTmp("coord-multi-j-"), sDir = makeTmp("coord-multi-s-"), ghCalls: string[][] = []
    mkdirSync(path.join(repoRoot, "coordinator", "config"), { recursive: true })
    writeFileSync(path.join(repoRoot, "coordinator", "config", "tickets.json"), JSON.stringify({ maxLiveThreads: 3, repos: { "o/web": { checkout: "~/Code/web" }, "o/ios": { maxBuilders: 0 }, "o/api": {} } }))
    expect(loadTicketRepos(repoRoot).repos.map((r) => r.repo)).toEqual(["o/web", "o/api"])
    expect(loadTicketRepos(repoRoot, "o/ios").repos[0]?.maxBuilders).toBe(0)
    const res = await runTick({
      dryRun: true, journalDir: jDir, stateDir: sDir, repoRoot, maxLoad: 10_000,
      gh: async (a) => { ghCalls.push([...a]); return { code: 0, stdout: JSON.stringify(a.includes("o/web") ? [{ number: 1, title: "A", body: "B", labels: ["stage:todo"] }, { number: 2, title: "S", body: "B", labels: ["stage:started"] }] : []), stderr: "" } },
    })
    expect(ghCalls.every((a) => a[0] === "issue" && a[1] === "list" && a.includes("-R"))).toBe(true)
    expect(ghCalls.some((a) => a.includes("o/ios"))).toBe(false)
    expect(res.admitted).toEqual(["o/web#1"])
  })

  test("async 2-tick flow: Tick A enqueues blind gate; Tick B merges PR on PASS", async () => {
    const jDir = makeTmp("coord-2t-j-"), sDir = makeTmp("coord-2t-s-"), repoRoot = makeTmp("coord-2t-r-"), ghA: string[][] = [], ghB: string[][] = []
    await appendEvents(jDir, [
      { v: 2, ts: 1_700_000_090_000, event: "run_started", actor: "tick", repo: "o/r", ticket: 5, pr: 42, runner: "claude", model: "opus", thread: "t-b", attempt: "build:o/r#5:1", kind: "build" },
      { v: 2, ts: 1_700_000_095_000, event: "run_ended", actor: "acp-supervisor", repo: "o/r", ticket: 5, pr: 42, head: HEAD_A, runner: "claude", model: "opus", thread: "t-b", attempt: "build:o/r#5:1", kind: "build", data: { outcome: "finished", branch: "coord/t-5", base: "main", checkout: "/tmp/co", runner: "claude", model: "opus" } },
    ])
    const rA = await runTick({ journalDir: jDir, stateDir: sDir, repoRoot, nowMs: 1_700_000_100_000, maxLoad: 10_000, issues: [], gh: async (a) => { ghA.push([...a]); return { code: 0, stdout: "[]", stderr: "" } }, extractDiff: async () => ({ diff: "+ok\n" }), runHostCheck: async () => ({ command: "bun test", exitCode: 0, output: "pass" }) })
    expect(rA.emitted.some((e) => e.event === "run_started" && e.kind === "gate" && e.runner === "codex")).toBe(true)
    const inboxFiles = readdirSync(path.join(sDir, "acp-inbox"))
    expect(inboxFiles).toHaveLength(1)
    const gateJob = JSON.parse(readFileSync(path.join(sDir, "acp-inbox", inboxFiles[0]!), "utf8")) as Record<string, unknown>
    expect(gateJob.kind).toBe("gate"); expect(gateJob.runner).toBe("codex"); expect(String(gateJob.brief)).toContain("+ok")

    await appendEvents(jDir, [{ v: 2, ts: 1_700_000_110_000, event: "gate_verdict", actor: "acp-supervisor", repo: "o/r", ticket: 5, pr: 42, head: HEAD_A, runner: "codex", model: "gpt-6.2-sol", thread: "t-g", attempt: "gate:o/r#5:aaaaaaa", kind: "gate", data: { verdict: "PASS", reviewerModel: "gpt-6.2-sol", reply: `\`\`\`json\n{"verdict":"PASS","findings":[]}\n\`\`\`\nCHECK: PASS ${HEAD_A}\nVERDICT: PASS` } }])
    const rB = await runTick({ journalDir: jDir, stateDir: sDir, repoRoot, nowMs: 1_700_000_120_000, maxLoad: 10_000, issues: [], gh: async (a) => { ghB.push([...a]); return { code: 0, stdout: "", stderr: "" } } })
    expect(rB.completed).toEqual(["o/r#5"])
    expect(ghB).toContainEqual(["pr", "merge", "42", "-R", "o/r", "--squash", "--match-head-commit", HEAD_A])
    expect(ghB).toContainEqual(["issue", "close", "5", "-R", "o/r", "--comment", `Merged ${HEAD_A}`])
    expect(rB.emitted.map((e) => e.event)).toEqual(expect.arrayContaining(["pr_merged", "lease_released"]))
  })

  test("defaultLaunchBuilder enqueues inbox job without prepareAcpWorktree", async () => {
    const sDir = makeTmp("coord-dlb-"), repoRoot = resolveRepoRoot()
    const out = await defaultLaunchBuilder({ repo: "o/r", ticket: 7, runner: "claude", prompt: "Do 7", attempt: "build:o/r#7:1", kind: "build", checkout: "/tmp/no-git-needed", stateDir: sDir, repoRoot })
    expect(out.ok).toBe(true)
    const files = readdirSync(path.join(sDir, "acp-inbox"))
    expect(files).toHaveLength(1)
    const job = JSON.parse(readFileSync(path.join(sDir, "acp-inbox", files[0]!), "utf8")) as Record<string, unknown>
    expect(job.type).toBe("start"); expect(job.branch).toBe("coord/t-7"); expect(job.checkout).toBe("/tmp/no-git-needed"); expect(job.modelSelection).toEqual({ model: "opus" })
  })

  test("threads uiVisual when repo has uiVisualGate: true and issue has type:ui", async () => {
    const repoRoot = makeTmp("coord-uiv-r-"), jDir = makeTmp("coord-uiv-j-"), sDir = makeTmp("coord-uiv-s-")
    mkdirSync(path.join(repoRoot, "coordinator", "config"), { recursive: true })
    writeFileSync(path.join(repoRoot, "coordinator", "config", "tickets.json"), JSON.stringify({
      maxLiveThreads: 2,
      repos: { "o/web": { uiVisualGate: true }, "o/api": {} },
    }))
    expect(loadTicketRepos(repoRoot).repos).toEqual([
      { repo: "o/web", uiVisualGate: true },
      { repo: "o/api" },
    ])

    let seenPrompt = ""
    const run: CompletedRun = {
      repo: "o/web", ticket: 30, pr: 30, head: HEAD_A, worktree: "/tmp/wt-30",
      runner: "claude", model: "claude-opus", thread: "t-b", acceptanceCriteria: "UI renders",
    }
    const res = await runTick({
      journalDir: jDir, stateDir: sDir, repoRoot, nowMs: 1_700_000_200_000, maxLoad: 10_000,
      issues: [{ repo: "o/web", number: 30, title: "UI card", body: "Render card", labels: ["stage:started", "type:ui"] }],
      completedRuns: [run],
      gh: async () => ({ code: 0, stdout: "", stderr: "" }),
      extractDiff: async () => ({ diff: "+<div>card</div>\n" }),
      runHostCheck: async () => ({ command: "bun test", exitCode: 0, output: "pass" }),
      runGateReviewer: async (req) => {
        seenPrompt = req.prompt
        return {
          reviewerModel: "gpt-6.2-sol",
          thread: "t-g-ui",
          reply: `\`\`\`json\n{"verdict":"PASS","findings":[]}\n\`\`\`\nCHECK: PASS ${HEAD_A}\nUI_VISUAL: PASS ${HEAD_A}\nVERDICT: PASS`,
        }
      },
      applyBundleAndMerge: async () => ({ ok: true }),
    })
    expect(seenPrompt).toContain(`UI_VISUAL: PASS|FAIL ${HEAD_A}`)
    expect(res.completed).toEqual(["o/web#30"])

    // Also verify async ACP gate job payload includes uiVisual: true
    const jAsync = makeTmp("coord-uiv-aj-"), sAsync = makeTmp("coord-uiv-as-")
    await appendEvents(jAsync, [
      { v: 2, ts: 1_700_000_090_000, event: "run_started", actor: "tick", repo: "o/web", ticket: 31, pr: 31, runner: "claude", model: "opus", thread: "t-b", attempt: "build:o/web#31:1", kind: "build" },
      { v: 2, ts: 1_700_000_095_000, event: "run_ended", actor: "acp-supervisor", repo: "o/web", ticket: 31, pr: 31, head: HEAD_B, runner: "claude", model: "opus", thread: "t-b", attempt: "build:o/web#31:1", kind: "build", data: { outcome: "finished", branch: "coord/t-31", base: "main", checkout: "/tmp/co", runner: "claude", model: "opus" } },
    ])
    await runTick({
      journalDir: jAsync, stateDir: sAsync, repoRoot, nowMs: 1_700_000_210_000, maxLoad: 10_000,
      issues: [{ repo: "o/web", number: 31, title: "UI modal", body: "Modal", labels: ["stage:started", "type:ui"] }],
      gh: async () => ({ code: 0, stdout: "[]", stderr: "" }),
      extractDiff: async () => ({ diff: "+<div>modal</div>\n" }),
      runHostCheck: async () => ({ command: "bun test", exitCode: 0, output: "pass" }),
    })
    const inbox = readdirSync(path.join(sAsync, "acp-inbox"))
    expect(inbox).toHaveLength(1)
    const gateJob = JSON.parse(readFileSync(path.join(sAsync, "acp-inbox", inbox[0]!), "utf8")) as Record<string, unknown>
    expect(gateJob.uiVisual).toBe(true)
    expect(String(gateJob.brief)).toContain(`UI_VISUAL: PASS|FAIL ${HEAD_B}`)
  })
})

describe("WatchPaths, warm check worktrees, cached node_modules, receipt cache, and parallel runTick", () => {
  const initGit = async (dir: string) => {
    await execCmd(["git", "init", "-b", "main"], { cwd: dir })
    await execCmd(["git", "config", "user.email", "test@example.com"], { cwd: dir })
    await execCmd(["git", "config", "user.name", "Test"], { cwd: dir })
  }

  test("renderLaunchdPlist includes XML-escaped WatchPaths for V2_TICK_LABEL only and preserves StartInterval", () => {
    const weirdHome = path.join(os.tmpdir(), "home&co<test>")
    const tickPlist = renderLaunchdPlist(V2_TICK_LABEL, weirdHome, 60)
    const expectedJournal = path.join(path.resolve(weirdHome), ".local", "state", "coordinator", "journal")
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    expect(tickPlist).toContain("<key>StartInterval</key>\n  <integer>60</integer>")
    expect(tickPlist).toContain("<key>WatchPaths</key>")
    expect(tickPlist).toContain(`<string>${expectedJournal}</string>`)

    const acpPlist = renderLaunchdPlist(ACP_SUPERVISOR_LABEL, weirdHome)
    expect(acpPlist).not.toContain("<key>WatchPaths</key>")
    expect(acpPlist).toContain("<key>KeepAlive</key>")
  })

  test("withWarmCheckWorktree reuses persistent worktree preserving node_modules and falls back fail-closed if dirty or corrupt", async () => {
    const repo = makeTmp("warm-wt-repo-")
    const wtRoot = makeTmp("warm-wt-root-")
    await initGit(repo)
    writeFileSync(path.join(repo, ".gitignore"), "node_modules/\nbot1/node_modules/\n")
    writeFileSync(path.join(repo, "a.txt"), "v1\n")
    await execCmd(["git", "add", "."], { cwd: repo })
    await execCmd(["git", "commit", "-m", "c1"], { cwd: repo })
    const c1 = (await execCmd(["git", "rev-parse", "HEAD"], { cwd: repo })).stdout.trim()

    writeFileSync(path.join(repo, "a.txt"), "v2\n")
    await execCmd(["git", "add", "a.txt"], { cwd: repo })
    await execCmd(["git", "commit", "-m", "c2"], { cwd: repo })
    const c2 = (await execCmd(["git", "rev-parse", "HEAD"], { cwd: repo })).stdout.trim()

    // First run creates persistent warm worktree; seed node_modules + untracked junk
    let warmPath = ""
    const r1 = await withWarmCheckWorktree({ repo: "o/r", checkout: repo, head: c1, checkWorktreesDir: wtRoot }, async (wt, info) => {
      warmPath = wt
      expect(info.fallback).toBe(false)
      expect(readFileSync(path.join(wt, "a.txt"), "utf8")).toBe("v1\n")
      mkdirSync(path.join(wt, "node_modules", "pkg"), { recursive: true })
      mkdirSync(path.join(wt, "bot1", "node_modules", "bpkg"), { recursive: true })
      writeFileSync(path.join(wt, "node_modules", "pkg", "ok.txt"), "keep1")
      writeFileSync(path.join(wt, "bot1", "node_modules", "bpkg", "ok.txt"), "keep2")
      writeFileSync(path.join(wt, "junk.tmp"), "remove-me")
      return "ok1"
    })
    expect(r1.ok).toBe(true)
    if (r1.ok) expect(r1.fallback).toBe(false)

    // Second run to c2 reuses same warm worktree, cleans junk.tmp, preserves node_modules and bot1/node_modules
    const r2 = await withWarmCheckWorktree({ repo: "o/r", checkout: repo, head: c2, checkWorktreesDir: wtRoot }, async (wt, info) => {
      expect(info.fallback).toBe(false)
      expect(wt).toBe(warmPath)
      expect(readFileSync(path.join(wt, "a.txt"), "utf8")).toBe("v2\n")
      expect(existsSync(path.join(wt, "junk.tmp"))).toBe(false)
      expect(readFileSync(path.join(wt, "node_modules", "pkg", "ok.txt"), "utf8")).toBe("keep1")
      expect(readFileSync(path.join(wt, "bot1", "node_modules", "bpkg", "ok.txt"), "utf8")).toBe("keep2")
      return "ok2"
    })
    expect(r2.ok).toBe(true)
    if (r2.ok) expect(r2.fallback).toBe(false)

    // Dirty warm worktree (git status --porcelain non-empty) MUST fail closed to a fresh detached worktree
    let dirtyFallbackWt = ""
    const rDirty = await withWarmCheckWorktree(
      {
        repo: "o/r",
        checkout: repo,
        head: c2,
        checkWorktreesDir: wtRoot,
        exec: async (argv, o) => {
          if (argv.includes(warmPath) && argv.includes("status") && argv.includes("--porcelain")) {
            return { code: 0, stdout: " M a.txt\n", stderr: "" }
          }
          return execCmd(argv, o)
        },
      },
      async (wt, info) => {
        dirtyFallbackWt = wt
        expect(info.fallback).toBe(true)
        expect(info.reason).toBe("warm_dirty_worktree")
        expect(wt).not.toBe(warmPath)
        expect(readFileSync(path.join(wt, "a.txt"), "utf8")).toBe("v2\n")
        return "ok-dirty-fallback"
      },
    )
    expect(rDirty.ok).toBe(true)
    if (rDirty.ok) expect(rDirty.fallback).toBe(true)
    expect(existsSync(dirtyFallbackWt)).toBe(false)

    // Corrupt warm worktree (.git damaged) MUST fail closed to a fresh detached worktree
    writeFileSync(path.join(warmPath, ".git"), "corrupted-gitdir-pointer\n")
    let corruptFallbackWt = ""
    const rCorrupt = await withWarmCheckWorktree({ repo: "o/r", checkout: repo, head: c1, checkWorktreesDir: wtRoot }, async (wt, info) => {
      corruptFallbackWt = wt
      expect(info.fallback).toBe(true)
      expect(info.reason).toBe("warm_corrupt_worktree")
      expect(wt).not.toBe(warmPath)
      expect(readFileSync(path.join(wt, "a.txt"), "utf8")).toBe("v1\n")
      return "ok-corrupt-fallback"
    })
    expect(rCorrupt.ok).toBe(true)
    if (rCorrupt.ok) expect(rCorrupt.fallback).toBe(true)
    expect(existsSync(corruptFallbackWt)).toBe(false)
  })

  test("ensureCachedNodeModules uses strict npm ci, preserves read-only cache, hits on match, and falls back on stage failure", async () => {
    const cacheRoot = makeTmp("nm-cache-")
    const pkg1 = makeTmp("nm-pkg1-")
    const pkg2 = makeTmp("nm-pkg2-")
    const lock1 = '{"name":"demo","lockfileVersion":3,"packages":{"":{}}}\n'
    writeFileSync(path.join(pkg1, "package.json"), '{"name":"demo","version":"1.0.0"}\n')
    writeFileSync(path.join(pkg1, "package-lock.json"), lock1)
    writeFileSync(path.join(pkg2, "package.json"), '{"name":"demo","version":"1.0.0"}\n')
    writeFileSync(path.join(pkg2, "package-lock.json"), lock1)

    const ciCalls: Array<{ argv: string[]; cwd?: string }> = []
    const mockNpmCi = async (argv: ReadonlyArray<string>, o?: { cwd?: string }) => {
      ciCalls.push({ argv: [...argv], cwd: o?.cwd })
      expect(argv).toEqual(["npm", "ci", "--prefer-offline", "--no-audit", "--no-fund"])
      if (o?.cwd) {
        mkdirSync(path.join(o.cwd, "node_modules", "demo-dep"), { recursive: true })
        writeFileSync(path.join(o.cwd, "node_modules", "demo-dep", "index.js"), "module.exports = 42\n")
      }
      return { code: 0, stdout: "added 1 package", stderr: "" }
    }

    // Cold miss builds cache and symlinks read-only
    const res1 = await ensureCachedNodeModules({ packageDir: pkg1, cacheRoot, nodeVersion: "22.10.0", arch: "arm64", exec: mockNpmCi })
    expect(res1.ok).toBe(true)
    expect(res1.hit).toBe(false)
    expect(res1.key).toMatch(/^[0-9a-f]{64}$/)
    expect(ciCalls).toHaveLength(1)
    const nm1 = path.join(pkg1, "node_modules")
    expect(lstatSync(nm1).isSymbolicLink()).toBe(true)
    expect(readlinkSync(nm1)).toBe(res1.cachePath!)
    expect(readFileSync(path.join(nm1, "demo-dep", "index.js"), "utf8")).toContain("42")
    // Read-only invariant: creating a new top-level file inside cached node_modules fails
    expect(() => writeFileSync(path.join(nm1, "should-fail.txt"), "nope")).toThrow()

    // Warm hit on second packageDir with identical lockfile/node/arch: 0 npm ci calls
    const res2 = await ensureCachedNodeModules({ packageDir: pkg2, cacheRoot, nodeVersion: "22.10.0", arch: "arm64", exec: mockNpmCi })
    expect(res2.ok).toBe(true)
    expect(res2.hit).toBe(true)
    expect(res2.key).toBe(res1.key)
    expect(ciCalls).toHaveLength(1)

    // Different nodeVersion misses cache with a new key
    const res3 = await ensureCachedNodeModules({ packageDir: pkg2, cacheRoot, nodeVersion: "24.0.0", arch: "arm64", exec: mockNpmCi })
    expect(res3.ok).toBe(true)
    expect(res3.hit).toBe(false)
    expect(res3.key).not.toBe(res1.key)
    expect(ciCalls).toHaveLength(2)

    // Staging failure falls back to direct npm ci in packageDir
    const pkg3 = makeTmp("nm-pkg3-")
    writeFileSync(path.join(pkg3, "package.json"), '{"name":"fb","version":"1.0.0"}\n')
    writeFileSync(path.join(pkg3, "package-lock.json"), '{"name":"fb","lockfileVersion":3}\n')
    const fbCalls: string[] = []
    const resFb = await ensureCachedNodeModules({
      packageDir: pkg3,
      cacheRoot,
      nodeVersion: "22.10.0",
      arch: "arm64",
      exec: async (argv, o) => {
        fbCalls.push(o?.cwd ?? "")
        if (o?.cwd !== path.resolve(pkg3)) return { code: 1, stdout: "", stderr: "stage needs repo" }
        mkdirSync(path.join(o.cwd, "node_modules"), { recursive: true })
        return { code: 0, stdout: "fallback ok", stderr: "" }
      },
    })
    expect(resFb.ok).toBe(true)
    expect(resFb.fallback).toBe(true)
    expect(fbCalls).toHaveLength(2)
    expect(fbCalls[1]).toBe(path.resolve(pkg3))
  })

  test("prewarmHostCheck warms receipt store so subsequent runTick returns cached receipt without re-running check.sh", async () => {
    const repo = makeTmp("prewarm-repo-"), stateDir = makeTmp("prewarm-state-"), jDir = makeTmp("prewarm-j-")
    const counterFile = path.join(makeTmp("prewarm-cnt-"), "count.txt")
    writeFileSync(counterFile, "0")
    await initGit(repo)
    mkdirSync(path.join(repo, "scripts"), { recursive: true })
    writeFileSync(
      path.join(repo, "scripts", "check.sh"),
      `#!/usr/bin/env bash\nset -e\nc=$(cat "${counterFile}")\necho $((c + 1)) > "${counterFile}"\necho "CHECK_OK_RUN_$((c + 1))"\n`,
      { mode: 0o755 },
    )
    writeFileSync(path.join(repo, "app.ts"), "export const x = 1\n")
    await execCmd(["git", "add", "."], { cwd: repo })
    await execCmd(["git", "commit", "-m", "base"], { cwd: repo })
    const baseSha = (await execCmd(["git", "rev-parse", "HEAD"], { cwd: repo })).stdout.trim()

    writeFileSync(path.join(repo, "app.ts"), "export const x = 2\n")
    await execCmd(["git", "add", "app.ts"], { cwd: repo })
    await execCmd(["git", "commit", "-m", "feat"], { cwd: repo })
    const headSha = (await execCmd(["git", "rev-parse", "HEAD"], { cwd: repo })).stdout.trim()

    const pre = await prewarmHostCheck({ repo: "o/r", head: headSha, checkout: repo, repoRoot: repo, stateDir })
    expect(pre.ok).toBe(true)
    expect(pre.cacheHit).toBe(false)
    expect(pre.cacheKey).toMatch(/^[0-9a-f]{64}$/)
    expect(readFileSync(counterFile, "utf8").trim()).toBe("1")

    // Second prewarm hits receipt in ~0ms without invoking check.sh again
    const pre2 = await prewarmHostCheck({ repo: "o/r", head: headSha, checkout: repo, repoRoot: repo, stateDir })
    expect(pre2.ok).toBe(true)
    expect(pre2.cacheHit).toBe(true)
    expect(pre2.check.output).toContain("CHECK_OK_RUN_1")
    expect(readFileSync(counterFile, "utf8").trim()).toBe("1")

    // Now runTick on run_ended for headSha: MUST hit stored receipt (counter remains 1) and dispatch strong cross-vendor gate
    await appendEvents(jDir, [
      { v: 2, ts: 1_700_000_090_000, event: "run_started", actor: "tick", repo: "o/r", ticket: 88, pr: 88, runner: "claude", model: "claude-opus", thread: "t-b", attempt: "build:o/r#88:1", kind: "build" },
      { v: 2, ts: 1_700_000_095_000, event: "run_ended", actor: "acp-supervisor", repo: "o/r", ticket: 88, pr: 88, head: headSha, runner: "claude", model: "claude-opus", thread: "t-b", attempt: "build:o/r#88:1", kind: "build", data: { outcome: "finished", branch: "coord/t-88", base: baseSha, checkout: repo, runner: "claude", model: "claude-opus" } },
    ])
    const tickRes = await runTick({
      journalDir: jDir, stateDir, repoRoot: resolveRepoRoot(), nowMs: 1_700_000_100_000, maxLoad: 10_000, issues: [],
      gh: async () => ({ code: 0, stdout: "[]", stderr: "" }),
    })
    expect(readFileSync(counterFile, "utf8").trim()).toBe("1")
    const gateStart = tickRes.emitted.find((e) => e.event === "run_started" && e.kind === "gate")
    expect(gateStart?.runner).toBe("codex")
    expect(gateStart?.model).toBeTruthy()

    // New commit (different tree SHA) MUST miss receipt and execute check.sh (counter becomes 2)
    writeFileSync(path.join(repo, "app.ts"), "export const x = 3\n")
    await execCmd(["git", "add", "app.ts"], { cwd: repo })
    await execCmd(["git", "commit", "-m", "feat2"], { cwd: repo })
    const headSha2 = (await execCmd(["git", "rev-parse", "HEAD"], { cwd: repo })).stdout.trim()
    const pre3 = await prewarmHostCheck({ repo: "o/r", head: headSha2, checkout: repo, repoRoot: repo, stateDir })
    expect(pre3.ok).toBe(true)
    expect(pre3.cacheHit).toBe(false)
    expect(readFileSync(counterFile, "utf8").trim()).toBe("2")

    // Direct runCachedHostCheck also caches FAIL receipts deterministically
    const failReceipts = makeTmp("fail-rec-")
    let failRuns = 0
    const rFail1 = await runCachedHostCheck(repo, repo, {
      receiptsDir: failReceipts,
      skipNodeModulesCache: true,
      runCheck: async () => { failRuns += 1; return { command: "bash scripts/check.sh", exitCode: 1, output: "failed test" } },
    })
    const rFail2 = await runCachedHostCheck(repo, repo, {
      receiptsDir: failReceipts,
      skipNodeModulesCache: true,
      runCheck: async () => { failRuns += 1; return { command: "bash scripts/check.sh", exitCode: 0, output: "should not run" } },
    })
    expect(rFail1.exitCode).toBe(1)
    expect(rFail1.cached).toBe(false)
    expect(rFail2.exitCode).toBe(1)
    expect(rFail2.cached).toBe(true)
    expect(failRuns).toBe(1)
  })

  test("runTick parallelizes gh issue list across repos and overlaps ensureOpenPr with extractLiveDiffAndCheck", async () => {
    const repoRoot = makeTmp("par-r-"), jDir = makeTmp("par-j-"), sDir = makeTmp("par-s-")
    mkdirSync(path.join(repoRoot, "coordinator", "config"), { recursive: true })
    writeFileSync(path.join(repoRoot, "coordinator", "config", "tickets.json"), JSON.stringify({
      maxLiveThreads: 2,
      repos: { "o/r1": {}, "o/r2": {}, "o/r3": {} },
    }))
    await appendEvents(jDir, [
      { v: 2, ts: 1_700_000_090_000, event: "run_started", actor: "tick", repo: "o/r1", ticket: 9, runner: "claude", model: "opus", thread: "t-b", attempt: "build:o/r1#9:1", kind: "build" },
      { v: 2, ts: 1_700_000_095_000, event: "run_ended", actor: "acp-supervisor", repo: "o/r1", ticket: 9, head: HEAD_A, runner: "claude", model: "opus", thread: "t-b", attempt: "build:o/r1#9:1", kind: "build", data: { outcome: "finished", branch: "coord/t-9", base: "main", checkout: "/tmp/co", runner: "claude", model: "opus" } },
    ])

    let activeIssueList = 0, maxIssueListConcurrency = 0
    let inCheck = false, prOverlappedCheck = false

    await runTick({
      dryRun: true,
      journalDir: jDir,
      stateDir: sDir,
      repoRoot,
      nowMs: 1_700_000_100_000,
      maxLoad: 10_000,
      gh: async (args) => {
        if (args[0] === "issue" && args[1] === "list") {
          activeIssueList += 1
          maxIssueListConcurrency = Math.max(maxIssueListConcurrency, activeIssueList)
          await new Promise((r) => setTimeout(r, 25))
          activeIssueList -= 1
          return { code: 0, stdout: "[]", stderr: "" }
        }
        if (args[0] === "pr" && args[1] === "list") {
          if (inCheck) prOverlappedCheck = true
          await new Promise((r) => setTimeout(r, 20))
          if (inCheck) prOverlappedCheck = true
          return { code: 0, stdout: '[{"number":99}]', stderr: "" }
        }
        return { code: 0, stdout: "", stderr: "" }
      },
      extractDiff: async () => ({ diff: "+const a = 1\n" }),
      runHostCheck: async () => {
        inCheck = true
        await new Promise((r) => setTimeout(r, 40))
        inCheck = false
        return { command: "bun test", exitCode: 0, output: "ok" }
      },
    })

    expect(maxIssueListConcurrency).toBe(3)
    expect(prOverlappedCheck).toBe(true)
  })
})

describe("decideTick, retries/fairness/circuit-breaker, watchdog rollback, kernel guard, and 7d replay", () => {
  test("10,000-tick all-fail property test: <= 3 admissions/ticket, 15m/1h/4h backoff, 1 decision_opened, bounded journal", async () => {
    const t0 = 1_700_000_000_000
    const issues = [{ repo: "o/r", number: 7, title: "Flaky", body: "Fail", labels: ["stage:todo"] }]
    let state = foldState([], t0)
    const journal: CoordEvent[] = []
    const admitTimes: number[] = []
    const failTimes: number[] = []
    let decisionCount = 0

    for (let tick = 0; tick < 10_000; tick += 1) {
      const nowMs = t0 + tick * 60_000
      const actions = decideTick(state, { nowMs, headroomOk: true, issues }, { maxConcurrent: 2 })
      for (const a of actions) {
        if (a.kind === "admit_build") {
          admitTimes.push(nowMs)
          const acq = acquireLease(state, a.target, "tick", 900_000, nowMs, { repo: "o/r", ticket: 7 })
          if (!acq.ok) throw new Error("expected acquireLease ok")
          const rs: CoordEvent = { v: 2, ts: nowMs, event: "run_started", actor: "tick", repo: "o/r", ticket: 7, runner: a.runner ?? "claude", attempt: `b:${tick}`, kind: "build" }
          const re: CoordEvent = { v: 2, ts: nowMs + 1000, event: "run_ended", actor: "acp", repo: "o/r", ticket: 7, runner: a.runner ?? "claude", attempt: `b:${tick}`, kind: "build", data: { outcome: "failed", reason: "tests_failed" } }
          failTimes.push(nowMs + 1000)
          journal.push(acq.event, rs, re)
          state = foldFrom(state, [acq.event, rs, re], nowMs + 1000)
        } else if (a.kind === "open_decision") {
          decisionCount += 1
          const dec: CoordEvent = { v: 2, ts: nowMs, event: "decision_opened", actor: "tick", repo: "o/r", ticket: 7, kind: "needs_you", data: { id: a.target, reason: a.detail ?? "max_attempts_reached" } }
          journal.push(dec)
          state = foldFrom(state, [dec], nowMs)
        }
      }
    }

    expect(admitTimes).toHaveLength(3)
    expect(admitTimes[1]! - failTimes[0]!).toBeGreaterThanOrEqual(900_000)
    expect(admitTimes[1]! - failTimes[0]!).toBeLessThan(960_000)
    expect(admitTimes[2]! - failTimes[1]!).toBeGreaterThanOrEqual(3_600_000)
    expect(admitTimes[2]! - failTimes[1]!).toBeLessThan(3_660_000)
    expect(decisionCount).toBe(1)
    expect(journal.length).toBeLessThanOrEqual(12)

    // Also verify 4h backoff step when maxAttempts is raised to 4, and bounded journal via runTick
    const s3 = foldState([
      { v: 2, ts: t0, event: "run_ended", actor: "acp", repo: "o/r", ticket: 8, runner: "claude", kind: "build", data: { outcome: "failed" } },
      { v: 2, ts: t0 + 1_000_000, event: "run_ended", actor: "acp", repo: "o/r", ticket: 8, runner: "claude", kind: "build", data: { outcome: "failed" } },
      { v: 2, ts: t0 + 5_000_000, event: "run_ended", actor: "acp", repo: "o/r", ticket: 8, runner: "claude", kind: "build", data: { outcome: "failed" } },
    ], t0 + 5_000_000)
    const iss8 = [{ repo: "o/r", number: 8, title: "Four", body: "B", labels: ["stage:todo"] }]
    expect(decideTick(s3, { nowMs: t0 + 5_000_000 + 14_399_999, headroomOk: true, issues: iss8 }, { maxAttempts: 4 })).toEqual([])
    expect(decideTick(s3, { nowMs: t0 + 5_000_000 + 14_400_000, headroomOk: true, issues: iss8 }, { maxAttempts: 4 }).some((a) => a.kind === "admit_build")).toBe(true)

    const jDir = makeTmp("coord-10k-j-"), sDir = makeTmp("coord-10k-s-"), repoRoot = makeTmp("coord-10k-r-")
    const decPath = path.join(makeTmp("coord-10k-d-"), "decisions.json")
    await appendEvents(jDir, [
      { v: 2, ts: t0, event: "run_ended", actor: "acp", repo: "o/r", ticket: 9, runner: "claude", kind: "build", data: { outcome: "failed" } },
      { v: 2, ts: t0 + 1000, event: "run_ended", actor: "acp", repo: "o/r", ticket: 9, runner: "claude", kind: "build", data: { outcome: "failed" } },
      { v: 2, ts: t0 + 2000, event: "run_ended", actor: "acp", repo: "o/r", ticket: 9, runner: "claude", kind: "build", data: { outcome: "failed" } },
    ])
    const iss9 = [{ repo: "o/r", number: 9, title: "Maxed", body: "B", labels: ["stage:todo"] }]
    const rFirst = await runTick({ journalDir: jDir, stateDir: sDir, repoRoot, decisionsPath: decPath, nowMs: t0 + 3000, maxLoad: 10_000, issues: iss9 })
    expect(rFirst.decisionsOpened).toEqual(["o/r#9"])
    expect(rFirst.admitted).toEqual([])
    const lenAfterOpen = (await readJournal(jDir)).events.length
    const rSecond = await runTick({ journalDir: jDir, stateDir: sDir, repoRoot, decisionsPath: decPath, nowMs: t0 + 90_000, maxLoad: 10_000, issues: iss9 })
    expect(rSecond.emitted).toEqual([])
    expect((await readJournal(jDir)).events.length).toBe(lenAfterOpen)
  })

  test("slot fairness property test: self-originated capped at 1 while external wait", () => {
    const t0 = 1_700_000_000_000
    const sEmpty = foldState([], t0)
    const self1 = { repo: "o/r", number: 1, title: "[self-heal] Fix A", body: "A", labels: ["stage:todo", "self-originated"] }
    const self2 = { repo: "o/r", number: 2, title: "[self-heal] Fix B", body: "B", labels: ["stage:todo"] }
    const ext1 = { repo: "o/r", number: 3, title: "User feature 1", body: "C", labels: ["stage:todo"] }
    const ext2 = { repo: "o/r", number: 4, title: "User feature 2", body: "D", labels: ["stage:todo"] }

    // 1 self-originated gets slot 1; self2 is skipped while ext1 & ext2 wait; ext1 & ext2 get slots 2 & 3
    const a1 = decideTick(sEmpty, { nowMs: t0, headroomOk: true, issues: [self1, self2, ext1, ext2] }, { maxConcurrent: 3 })
    expect(a1.filter((a) => a.kind === "admit_build").map((a) => a.target)).toEqual(["o/r#1", "o/r#3", "o/r#4"])

    // When 1 self-originated lease is already active, another self-originated is skipped while ext1 waits
    const sActiveSelf = foldState([
      { v: 2, ts: t0, event: "lease_acquired", actor: "tick", repo: "o/r", ticket: 1, data: { target: "o/r#1", owner: "tick", acquiredAt: t0, expiresAt: t0 + 60_000, reason: "self-originated" } },
    ], t0 + 1000)
    const a2 = decideTick(sActiveSelf, { nowMs: t0 + 1000, headroomOk: true, issues: [self2, ext1] }, { maxConcurrent: 3 })
    expect(a2.filter((a) => a.kind === "admit_build").map((a) => a.target)).toEqual(["o/r#3"])

    // When NO external ticket is waiting, self-originated tickets can fill remaining slots
    const a3 = decideTick(sEmpty, { nowMs: t0, headroomOk: true, issues: [self1, self2] }, { maxConcurrent: 2 })
    expect(a3.filter((a) => a.kind === "admit_build").map((a) => a.target)).toEqual(["o/r#1", "o/r#2"])
  })

  test("vendor circuit breaker and invariant halt in decideTick", () => {
    const t0 = 1_700_000_000_000
    const issues = [{ repo: "o/r", number: 1, title: "Task", body: "B", labels: ["stage:todo"] }]
    const authFail = (ts: number, ticket: number, runner: string, model: string): CoordEvent => ({
      v: 2, ts, event: "run_ended", actor: "acp", repo: "o/r", ticket, runner, model, kind: "build", data: { outcome: "failed", reason: "OAuth rate limit 429" },
    })

    // Default decideTick admits via codex (uid=502 safe builder)
    expect(decideTick(foldState([], t0), { nowMs: t0, headroomOk: true, issues }).find((a) => a.kind === "admit_build")?.runner).toBe("codex")

    // 3 anthropic failures within 30m -> skips claude and admits via codex
    const sAnthropicTripped = foldState([
      authFail(t0, 10, "claude", "claude-opus"),
      authFail(t0 + 1000, 11, "claude", "claude-opus"),
      authFail(t0 + 2000, 12, "claude", "claude-opus"),
    ], t0 + 3000)
    const pickCodex = decideTick(sAnthropicTripped, { nowMs: t0 + 3000, headroomOk: true, issues }, { runners: ["claude", "codex"] })
    expect(pickCodex.find((a) => a.kind === "admit_build")?.runner).toBe("codex")

    // Both anthropic and openai tripped -> opens 1 deduplicated vendor_circuit_open decision
    const sBothTripped = foldFrom(sAnthropicTripped, [
      authFail(t0 + 4000, 13, "codex", "gpt-6.2-sol"),
      authFail(t0 + 5000, 14, "codex", "gpt-6.2-sol"),
      authFail(t0 + 6000, 15, "codex", "gpt-6.2-sol"),
    ], t0 + 7000)
    const bothOut = decideTick(sBothTripped, { nowMs: t0 + 7000, headroomOk: true, issues }, { runners: ["claude", "codex"] })
    expect(bothOut).toEqual([{ kind: "open_decision", target: "vendor_circuit_open", detail: "vendor_circuit_open" }])

    // Invariant violation halts and admits nothing
    const badState = foldState([
      { v: 2, ts: t0, event: "lease_acquired", actor: "tick", repo: "o/r", ticket: 99, data: { target: "o/r#99", owner: "tick", acquiredAt: t0, expiresAt: t0 + 950_000 } },
    ], t0)
    const halted = decideTick(badState, { nowMs: t0, headroomOk: true, issues })
    expect(halted.some((a) => a.kind === "halt_invariant")).toBe(true)
    expect(halted.some((a) => a.kind === "admit_build")).toBe(false)
    expect(halted.filter((a) => a.kind === "open_decision")).toHaveLength(1)
  })

  test("watchdog rollback test: broken release N with no tick_ended after 10m rolls current back to previous", async () => {
    const checkout = makeTmp("wd-co-"), home = makeTmp("wd-home-"), jDir = path.join(home, ".local", "state", "coordinator", "journal")
    mkdirSync(path.join(checkout, "coordinator", "core-ts", "dist"), { recursive: true })
    const binPath = path.join(checkout, "coordinator", "core-ts", "dist", "coord")

    const wdPlist = renderLaunchdPlist(WATCHDOG_LABEL, home)
    expect(wdPlist).toContain(WATCHDOG_LABEL)
    expect(wdPlist).toContain(path.join(home, ".local", "lib", "coordinator", "previous", "coord"))
    expect(wdPlist).toContain("<string>watchdog</string>")
    expect(wdPlist).toContain("<integer>300</integer>")

    const binV1 = "coord-binary-v1-good"
    writeFileSync(binPath, binV1)
    const inst1 = await installCoordinator({ checkout, home, now: 1_700_000_000, reloadLaunchd: false })
    expect(inst1.ok).toBe(true)

    const binV2 = "coord-binary-v2-broken"
    writeFileSync(binPath, binV2)
    const inst2 = await installCoordinator({ checkout, home, now: 1_700_000_100, reloadLaunchd: false })
    expect(inst2.ok).toBe(true)

    const libDir = path.join(home, ".local", "lib", "coordinator")
    expect(readlinkSync(path.join(libDir, "previous"))).toBe(`releases/${inst1.releaseTag}`)
    expect(readlinkSync(path.join(libDir, "current"))).toBe(`releases/${inst2.releaseTag}`)

    // Within 10m grace period -> no rollback
    const grace = await runWatchdog({ home, journalDir: jDir, nowMs: 1_700_000_100 * 1000 + 300_000, reloadLaunchd: false })
    expect(grace.action).toBe("grace_period")

    // After 10m with no tick_ended >= installed_at -> rolls current back to previous
    const rb = await runWatchdog({ home, journalDir: jDir, nowMs: 1_700_000_100 * 1000 + 600_001, reloadLaunchd: false })
    expect(rb.ok).toBe(true)
    expect(rb.action).toBe("rolled_back")
    expect(rb.rolledBackFrom).toBe(inst2.releaseTag)
    expect(rb.rolledBackTo).toBe(inst1.releaseTag)
    expect(readlinkSync(path.join(libDir, "current"))).toBe(`releases/${inst1.releaseTag}`)

    const rec = JSON.parse(readFileSync(inst2.receiptPath, "utf8")) as Record<string, unknown>
    expect(rec.rolled_back_from).toBe(inst2.releaseTag)
    expect(rec.binary_sha256).toBe(sha256Hex(binV1))
    const jr = await readJournal(jDir)
    expect(jr.events.some((e) => e.event === "watchdog_rollback")).toBe(true)

    // With a tick_ended >= installed_at -> healthy
    await appendEvents(jDir, [{ v: 2, ts: 1_700_000_200 * 1000, event: "tick_ended", actor: "tick" }])
    const healthy = await runWatchdog({ home, journalDir: jDir, nowMs: 1_700_000_200 * 1000 + 700_000, reloadLaunchd: false })
    expect(healthy.action).toBe("healthy")

    // Idle live runTick emits throttled tick_ended heartbeat every 5m so watchdog stays healthy
    const jIdle = path.join(home, ".local", "state", "coordinator", "journal-idle"), sIdle = makeTmp("idle-s-")
    const rIdle1 = await runTick({ journalDir: jIdle, stateDir: sIdle, repoRoot: checkout, nowMs: 1_700_000_200 * 1000 + 10_000, maxLoad: 10_000, issues: [] })
    expect(rIdle1.emitted.map((e) => e.event)).toEqual(["tick_ended"])
    const rIdle2 = await runTick({ journalDir: jIdle, stateDir: sIdle, repoRoot: checkout, nowMs: 1_700_000_200 * 1000 + 120_000, maxLoad: 10_000, issues: [] })
    expect(rIdle2.emitted).toEqual([])
    const rIdle3 = await runTick({ journalDir: jIdle, stateDir: sIdle, repoRoot: checkout, nowMs: 1_700_000_200 * 1000 + 310_000, maxLoad: 10_000, issues: [] })
    expect(rIdle3.emitted.map((e) => e.event)).toEqual(["tick_ended"])
    const wdIdle = await runWatchdog({ home, journalDir: jIdle, nowMs: 1_700_000_200 * 1000 + 700_000, reloadLaunchd: false })
    expect(wdIdle.action).toBe("healthy")
  })

  test("kernel-path guard and quote grounding: mac-ops diff touching finding_rules.json or state.ts opens decision_opened", async () => {
    expect(touchesKernelPath("diff --git a/scripts/finding_rules.json b/scripts/finding_rules.json\n+rule\n")).toBe("scripts/finding_rules.json")
    expect(touchesKernelPath("diff --git a/coordinator/core-ts/src/state.ts b/coordinator/core-ts/src/state.ts\n+x\n")).toBe("coordinator/core-ts/src/state.ts")
    expect(touchesKernelPath("diff --git a/coordinator/core-ts/src/loop.ts b/coordinator/core-ts/src/loop.ts\n@@ -10,2 +10,2 @@ export async function runWatchdog()\n+x\n")).toBe("coordinator/core-ts/src/loop.ts")
    expect(touchesKernelPath("diff --git a/coordinator/core-ts/src/loop.ts b/coordinator/core-ts/src/loop.ts\n@@ -10,2 +10,2 @@ function helper()\n+const a = 1\n")).toBeNull()

    for (const kernelFile of ["scripts/finding_rules.json", "coordinator/core-ts/src/state.ts"]) {
      const jDir = makeTmp("kern-j-"), sDir = makeTmp("kern-s-"), repoRoot = makeTmp("kern-r-"), decPath = path.join(makeTmp("kern-d-"), "decisions.json")
      let merged = 0
      const run: CompletedRun = { repo: "acme/harness", ticket: 50, pr: 50, head: HEAD_A, worktree: "/tmp/wt-50", runner: "claude", model: "claude-opus", thread: "t-b", acceptanceCriteria: "Kernel change" }
      const res = await runTick({
        journalDir: jDir, stateDir: sDir, repoRoot, selfRepo: "acme/harness", decisionsPath: decPath, nowMs: 1_700_000_050_000, maxLoad: 10_000, issues: [], completedRuns: [run],
        extractDiff: async () => ({ diff: `diff --git a/${kernelFile} b/${kernelFile}\n--- a/${kernelFile}\n+++ b/${kernelFile}\n@@ -1,1 +1,2 @@\n+added\n` }),
        runHostCheck: async () => ({ command: "coord check", exitCode: 0, output: "PASS" }),
        runGateReviewer: async () => ({ reviewerModel: "gpt-6.2-sol", thread: "t-g", reply: `\`\`\`json\n{"verdict":"PASS","findings":[]}\n\`\`\`\nCHECK: PASS ${HEAD_A}\nVERDICT: PASS` }),
        applyBundleAndMerge: async () => { merged += 1; return { ok: true } },
      })
      expect(merged).toBe(0)
      expect(res.completed).toEqual([])
      expect(res.decisionsOpened).toEqual(["acme/harness#50"])
      const jr = await readJournal(jDir)
      expect(jr.events.some((e) => e.event === "decision_opened" && e.data?.reason === "kernel_path_touch")).toBe(true)
    }

    // Ungrounded quote in gate reply fails verifyGateQuoteGrounding -> treated as FAIL (fix round, never PASS)
    const jUng = makeTmp("ung-j-"), sUng = makeTmp("ung-s-"), rUng = makeTmp("ung-r-")
    const launchKinds: string[] = []
    const runUng: CompletedRun = { repo: "o/r", ticket: 51, pr: 51, head: HEAD_B, worktree: "/tmp/wt-51", runner: "claude", model: "claude-opus", thread: "t-b", acceptanceCriteria: "Ok" }
    const resUng = await runTick({
      journalDir: jUng, stateDir: sUng, repoRoot: rUng, nowMs: 1_700_000_060_000, maxLoad: 10_000, issues: [], completedRuns: [runUng],
      extractDiff: async () => ({ diff: "+const realLine = 1\n" }),
      runHostCheck: async () => ({ command: "bun test", exitCode: 0, output: "1 pass" }),
      runGateReviewer: async () => ({ reviewerModel: "gpt-6.2-sol", thread: "t-g", reply: `\`\`\`json\n{"verdict":"PASS","findings":[{"severity":"minor","path":"a.ts","line":1,"text":"see \`fabricated quote not in diff\`"}]}\n\`\`\`\nCHECK: PASS ${HEAD_B}\nVERDICT: PASS` }),
      launchRunner: async (r) => { launchKinds.push(r.kind); return { ok: true } },
    })
    expect(resUng.completed).toEqual([])
    expect(launchKinds).toEqual(["fix"])
    expect(existsSync(path.join(sUng, "gate-prompts", `${sha256Hex(`o/r#51@${HEAD_B}`).slice(0, 16)}.txt`))).toBe(true)
  })

  test("7-day replay test: HEAD replays with 0 diffs; changing retry cap 3 -> 2 yields diffCount > 0", async () => {
    const jDir = makeTmp("rep-j-"), sDir = makeTmp("rep-s-"), repoRoot = makeTmp("rep-r-")
    const t0 = 1_700_000_000_000
    const issues = [{ repo: "o/r", number: 60, title: "Replay target", body: "B", labels: ["stage:todo"] }]

    // Tick 1: admit attempt 1 -> fails
    await runTick({ journalDir: jDir, stateDir: sDir, repoRoot, nowMs: t0, maxLoad: 10_000, issues, launchRunner: async () => ({ ok: true }) })
    await appendEvents(jDir, [{ v: 2, ts: t0 + 1000, event: "run_ended", actor: "acp", repo: "o/r", ticket: 60, runner: "claude", kind: "build", data: { outcome: "failed" } }])

    // Tick 2 (+20m): admit attempt 2 -> fails
    await runTick({ journalDir: jDir, stateDir: sDir, repoRoot, nowMs: t0 + 1_200_000, maxLoad: 10_000, issues, launchRunner: async () => ({ ok: true }) })
    await appendEvents(jDir, [{ v: 2, ts: t0 + 1_201_000, event: "run_ended", actor: "acp", repo: "o/r", ticket: 60, runner: "claude", kind: "build", data: { outcome: "failed" } }])

    // Tick 3 (+2h): admit attempt 3 (retry cap = 3)
    await runTick({ journalDir: jDir, stateDir: sDir, repoRoot, nowMs: t0 + 7_200_000, maxLoad: 10_000, issues, launchRunner: async () => ({ ok: true }) })

    const jr = await readJournal(jDir)
    const nowReplay = t0 + 8_000_000
    const headReplay = replayJournalWindow(jr.events, { days: 7, nowMs: nowReplay })
    expect(headReplay.ok).toBe(true)
    expect(headReplay.totalTicks).toBe(3)
    expect(headReplay.identicalTicks).toBe(3)
    expect(headReplay.diffCount).toBe(0)

    const cap2Replay = replayJournalWindow(jr.events, { days: 7, nowMs: nowReplay, maxAttempts: 2 })
    expect(cap2Replay.ok).toBe(false)
    expect(cap2Replay.diffCount).toBeGreaterThan(0)
  })
})

describe("branded parsers, TicketState transitions, and vendorFailures", () => {
  test("strict branded parsers validate TreeSha, CommitSha, and Vendor", () => {
    const validSha = "0123456789abcdef0123456789abcdef01234567"
    expect(String(parseTreeSha(validSha))).toBe(validSha)
    expect(String(parseCommitSha(validSha))).toBe(validSha)
    for (const bad of ["abc123", "a".repeat(39), "a".repeat(41), "A".repeat(40), "g".repeat(40), ` ${validSha}`, "", null, 42]) {
      expect(parseTreeSha(bad)).toBeNull()
      expect(parseCommitSha(bad)).toBeNull()
    }
    expect(String(parseVendor("anthropic"))).toBe("anthropic")
    expect(String(parseVendor(" OpenAI "))).toBe("openai")
    expect(String(parseVendor("cursor"))).toBe("cursor")
    for (const bad of ["claude-opus", "codex", "unknown", "", "  ", null, 123]) {
      expect(parseVendor(bad)).toBeNull()
    }
  })

  test("run_ended non-success transitions running -> idle/needs_you, drops lease immediately, and tracks vendorFailures", () => {
    const t0 = 1_700_000_000_000
    const acq: CoordEvent = { v: 2, ts: t0, event: "lease_acquired", actor: "tick", repo: "o/r", ticket: 1, data: { target: "o/r#1", owner: "tick", acquiredAt: t0, expiresAt: t0 + 60_000 } }
    const start: CoordEvent = { v: 2, ts: t0 + 100, event: "run_started", actor: "tick", repo: "o/r", ticket: 1, runner: "claude", model: "claude-opus", attempt: "b1", kind: "build" }
    const failAuth: CoordEvent = { v: 2, ts: t0 + 200, event: "run_ended", actor: "acp", repo: "o/r", ticket: 1, runner: "claude", model: "claude-opus", attempt: "b1", kind: "build", data: { outcome: "failed", reason: "Keychain locked" } }

    const s1 = foldState([acq, start, failAuth], t0 + 300)
    expect(s1.leases.size).toBe(0)
    expect(s1.activeLeases(t0 + 300)).toHaveLength(0)
    expect(s1.tickets.get("o/r#1")).toEqual({ kind: "idle", attempts: 1, lastFailedAt: t0 + 200, lastReason: "Keychain locked" })
    expect(s1.vendorFailures.get("anthropic")).toEqual({ consecutive: 1, lastAt: t0 + 200 })

    const failQuota: CoordEvent = { v: 2, ts: t0 + 400, event: "run_ended", actor: "acp", repo: "o/r", ticket: 2, runner: "claude", model: "claude-opus", attempt: "b2", kind: "build", data: { outcome: "agent_exited", error: "OAuth rate limit quota" } }
    const s2 = stepEvent(s1, failQuota, t0 + 500)
    expect(s2.vendorFailures.get("anthropic")).toEqual({ consecutive: 2, lastAt: t0 + 400 })
    // s1 was not mutated by stepEvent
    expect(s1.vendorFailures.get("anthropic")?.consecutive).toBe(1)

    const okRun: CoordEvent = { v: 2, ts: t0 + 600, event: "run_ended", actor: "acp", repo: "o/r", ticket: 1, head: HEAD_A, runner: "claude", model: "claude-opus", attempt: "b3", kind: "build", data: { outcome: "finished" } }
    const s3 = stepEvent(s2, okRun, t0 + 700)
    expect(s3.vendorFailures.get("anthropic")).toEqual({ consecutive: 0, lastAt: t0 + 600 })
    expect(s3.tickets.get("o/r#1")?.kind).toBe("awaiting_gate")

    const blocked: CoordEvent = { v: 2, ts: t0 + 800, event: "run_ended", actor: "acp", repo: "o/r", ticket: 3, runner: "codex", model: "gpt-6.2-sol", attempt: "b4", kind: "build", data: { outcome: "blocked_env", reason: "missing toolchain" } }
    const acq3: CoordEvent = { v: 2, ts: t0 + 750, event: "lease_acquired", actor: "tick", repo: "o/r", ticket: 3, data: { target: "o/r#3", owner: "tick", acquiredAt: t0 + 750, expiresAt: t0 + 90_000 } }
    const s4 = foldState([acq3, blocked], t0 + 900)
    expect(s4.leases.size).toBe(0)
    expect(s4.tickets.get("o/r#3")).toEqual({ kind: "needs_you", reason: "missing toolchain", head: null, pr: null, attempts: 1 })
  })

  test("EventKindSchema accepts new v2/v3 event kinds while parseJournalLines preserves v1/v2 compatibility", () => {
    const decodeKind = Schema.decodeUnknownResult(EventKindSchema)
    for (const k of ["tick_observed", "selfheal_ticket_opened", "watchdog_rollback"]) {
      expect(Result.isSuccess(decodeKind(k))).toBe(true)
    }
    const parsed = parseJournalLines([
      JSON.stringify({ v: 1, ts: 1700000000, event: "merged", actor: null, repo: "o/r", ticket: 4, pr: 4 }),
      JSON.stringify({ v: 2, ts: 1700000001000, event: "tick_observed", actor: "tick" }),
      JSON.stringify({ v: 2, ts: 1700000002000, event: "selfheal_ticket_opened", actor: "watchdog", repo: "o/r", ticket: 5 }),
      JSON.stringify({ v: 2, ts: 1700000003000, event: "watchdog_rollback", actor: "watchdog", repo: "o/r", ticket: 5 }),
    ])
    expect(parsed.unknown).toHaveLength(0)
    expect(parsed.events).toHaveLength(4)
    const st = foldState(parsed.events)
    expect(st.merged.has("o/r#4")).toBe(true)
    expect(st.tickets.get("o/r#5")?.kind).toBe("idle")
  })
})

describe("property, monoid, truncation, fuzz, and invariant tests", () => {
  const mkRng = (seed: number) => {
    let s = seed >>> 0
    return () => {
      s = (s + 0x6d2b79f5) | 0
      let t = Math.imul(s ^ (s >>> 15), 1 | s)
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296
    }
  }

  const genRandomEvents = (seed: number, len: number): CoordEvent[] => {
    const rnd = mkRng(seed), out: CoordEvent[] = [], base = 1_700_000_000_000
    for (let i = 0; i < len; i += 1) {
      const ts = base + i * 1000, ticket = 1 + Math.floor(rnd() * 3), repo = "o/r", target = `${repo}#${ticket}`
      const runner = rnd() < 0.5 ? "claude" : "codex", model = runner === "claude" ? "claude-opus" : "gpt-6.2-sol"
      const head = rnd() < 0.5 ? HEAD_A : HEAD_B, pick = Math.floor(rnd() * 13)
      if (pick === 0) out.push({ v: 2, ts, event: "lease_acquired", actor: "tick", repo, ticket, data: { target, owner: "tick", acquiredAt: ts, expiresAt: ts + 60_000 } })
      else if (pick === 1) out.push({ v: 2, ts, event: "lease_released", actor: "tick", data: { target, owner: "tick", reason: "done" } })
      else if (pick === 2) out.push({ v: 2, ts, event: "lease_expired", actor: "coordinator", data: { target, owner: "tick" } })
      else if (pick === 3) out.push({ v: 2, ts, event: "run_started", actor: "tick", repo, ticket, runner, model, attempt: `b:${i}`, kind: rnd() < 0.8 ? "build" : "fix" })
      else if (pick === 4) out.push({ v: 2, ts, event: "run_ended", actor: "acp", repo, ticket, head, runner, model, attempt: `b:${i}`, kind: "build", data: { outcome: "finished", branch: `coord/t-${ticket}`, base: "main", checkout: "/tmp/c" } })
      else if (pick === 5) out.push({ v: 2, ts, event: "run_ended", actor: "acp", repo, ticket, runner, model, attempt: `b:${i}`, kind: "build", data: { outcome: "failed", reason: rnd() < 0.5 ? "OAuth quota" : "tests_failed" } })
      else if (pick === 6) out.push({ v: 2, ts, event: "run_ended", actor: "acp", repo, ticket, runner, model, attempt: `b:${i}`, kind: "build", data: { outcome: "blocked_env", reason: "missing dep" } })
      else if (pick === 7) out.push({ v: 2, ts, event: "run_started", actor: "tick", repo, ticket, head, runner: runner === "claude" ? "codex" : "claude", attempt: `g:${i}`, kind: "gate" })
      else if (pick === 8) out.push({ v: 2, ts, event: "gate_verdict", actor: "acp", repo, ticket, pr: ticket, head, runner: "codex", model: "gpt-6.2-sol", data: { verdict: rnd() < 0.7 ? "PASS" : "FAIL" } })
      else if (pick === 9) out.push({ v: 2, ts, event: "pr_merged", actor: "tick", repo, ticket, pr: ticket, head, runner })
      else if (pick === 10) out.push({ v: 2, ts, event: "pr_reverted", actor: "tick", repo, ticket, pr: ticket })
      else if (pick === 11) out.push({ v: 2, ts, event: "decision_opened", actor: "tick", repo, ticket, data: { reason: "needs_human" } })
      else out.push({ v: 2, ts, event: "decision_answered", actor: "human", repo, ticket })
    }
    return out
  }

  test("property (250 seeded runs): no non-running ticket holds a lease and run_ended failed always clears lease", () => {
    const now = 1_700_001_000_000
    for (let seed = 1; seed <= 250; seed += 1) {
      const seq = genRandomEvents(seed, 25)
      let st = foldState([], now)
      for (const ev of seq) {
        st = stepEvent(st, ev, now)
        for (const [k, t] of st.tickets) {
          if (t.kind !== "running") {
            for (const lease of st.leases.values()) {
              const lKey = lease.repo && lease.ticket != null ? `${lease.repo}#${lease.ticket}` : lease.target
              expect(lKey).not.toBe(k)
            }
          } else {
            expect(st.leases.get(t.lease.target)).toEqual(t.lease)
          }
        }
        if (ev.event === "run_ended" && ev.data?.outcome === "failed" && ev.repo && ev.ticket != null) {
          const tk = `${ev.repo}#${ev.ticket}`
          expect(st.tickets.get(tk)?.kind).not.toBe("running")
          expect(st.leases.has(tk)).toBe(false)
        }
      }
      expect(st).toEqual(foldState(seq, now))
    }
  })

  test("monoid fold property: foldState([...a, ...b], t) equals foldFrom(foldState(a, t), b, t)", () => {
    const t = 1_700_000_500_000
    for (let seed = 100; seed < 220; seed += 1) {
      const events = genRandomEvents(seed, 20)
      const split = Math.floor(mkRng(seed + 999)() * (events.length + 1))
      const a = events.slice(0, split), b = events.slice(split)
      const sA = foldState(a, t)
      const viaFrom = foldFrom(sA, b, t)
      const viaConcat = foldState([...a, ...b], t)
      expect(viaFrom).toEqual(viaConcat)
      expect(viaFrom.prefixHash).toBe(viaConcat.prefixHash)
    }
  })

  test("crash truncation property: truncating final JSONL line at every byte offset never throws and yields exact prefix state", async () => {
    const t0 = 1_700_000_000_000
    const prefix: CoordEvent[] = [
      { v: 2, ts: t0, event: "lease_acquired", actor: "tick", repo: "o/r", ticket: 1, data: { target: "o/r#1", owner: "tick", acquiredAt: t0, expiresAt: t0 + 60_000 } },
      { v: 2, ts: t0 + 100, event: "run_started", actor: "tick", repo: "o/r", ticket: 1, runner: "claude", attempt: "a1", kind: "build" },
      { v: 2, ts: t0 + 200, event: "run_ended", actor: "acp", repo: "o/r", ticket: 1, head: HEAD_A, runner: "claude", attempt: "a1", kind: "build", data: { outcome: "finished" } },
      { v: 2, ts: t0 + 300, event: "tick_observed", actor: "tick" },
    ]
    const lastEv: CoordEvent = { v: 2, ts: t0 + 400, event: "decision_opened", actor: "tick", repo: "o/r", ticket: 1, data: { reason: "café 🚀 — truncation boundary test" } }
    const prefixText = `${prefix.map((e) => JSON.stringify(e)).join("\n")}\n`
    const prefixBytes = new TextEncoder().encode(prefixText)
    const lastLineBytes = new TextEncoder().encode(JSON.stringify(lastEv))
    const expectedPrefix = foldState(prefix, t0 + 500)

    for (let offset = 0; offset < lastLineBytes.length; offset += 1) {
      const combined = new Uint8Array(prefixBytes.length + offset)
      combined.set(prefixBytes, 0)
      combined.set(lastLineBytes.subarray(0, offset), prefixBytes.length)
      const text = new TextDecoder().decode(combined)
      const parsed = parseJournalLines(splitLines(text))
      const folded = foldState(parsed.events, t0 + 500)
      expect(folded).toEqual(expectedPrefix)
    }
    const fullBytes = new Uint8Array(prefixBytes.length + lastLineBytes.length)
    fullBytes.set(prefixBytes, 0)
    fullBytes.set(lastLineBytes, prefixBytes.length)
    expect(foldState(parseJournalLines(splitLines(new TextDecoder().decode(fullBytes))).events, t0 + 500)).toEqual(
      foldState([...prefix, lastEv], t0 + 500),
    )

    // Also verify readJournal on a real temp file truncated mid-UTF-8 multi-byte character
    const dir = makeTmp("coord-trunc-")
    const fp = path.join(dir, "events-2026-12.jsonl")
    const midEmoji = new Uint8Array(prefixBytes.length + lastLineBytes.length - 10)
    midEmoji.set(prefixBytes, 0)
    midEmoji.set(lastLineBytes.subarray(0, lastLineBytes.length - 10), prefixBytes.length)
    writeFileSync(fp, midEmoji)
    const jr = await readJournal(dir)
    expect(jr.unreadable).toBe(0)
    expect(foldState(jr.events, t0 + 500)).toEqual(expectedPrefix)
  })

  test("decoder fuzz (220 seeded adversarial inputs): partial UTF-8, duplicates, unknown v1/v3 kinds, null/nested data", () => {
    const rnd = mkRng(424242)
    const staticCases = [
      "", "   \n\r\n", "{", "null", "[]", "123", '"hello"',
      JSON.stringify({ ts: 1, event: "" }),
      JSON.stringify({ ts: 1, event: "   " }),
      JSON.stringify({ ts: "bad", event: "tick_ended" }),
      JSON.stringify({ v: 1, ts: 1700000000, event: "legacy_unknown_v1", actor: null, data: null }),
      JSON.stringify({ v: 3, ts: 1700000001000, event: "future_v3_event", data: { nested: { arr: [1, null, { ok: true }] } } }),
      '{"ts":2,"event":"x","data":{"__proto__":{"polluted":true}}}',
    ]
    for (let i = 0; i < 220; i += 1) {
      let line: string
      if (i < staticCases.length) {
        line = staticCases[i]!
      } else {
        const mode = i % 5
        if (mode === 0) {
          const bytes = new Uint8Array(4 + Math.floor(rnd() * 32))
          for (let j = 0; j < bytes.length; j += 1) bytes[j] = Math.floor(rnd() * 256)
          line = new TextDecoder().decode(bytes)
        } else if (mode === 1) {
          const ev = JSON.stringify({ v: 1, ts: 1700000000 + i, event: `v1_custom_${i % 7}`, actor: null, data: null })
          line = `${ev}\n${ev}`
        } else if (mode === 2) {
          line = JSON.stringify({ v: 3, ts: 1700000000000 + i, event: `v3_unknown_${i}`, repo: "o/r", ticket: i % 4, data: { deep: { a: [i, null, "é"] } } })
        } else if (mode === 3) {
          const base = JSON.stringify({ v: 2, ts: 1700000000000 + i, event: "run_ended", data: { outcome: "failed", nested: { x: i } } })
          line = base.slice(0, Math.max(1, Math.floor(rnd() * base.length)))
        } else {
          line = JSON.stringify({ ts: i, event: "gate_verdict", data: i % 2 === 0 ? null : { verdict: "PASS", extra: [1, 2] } })
        }
      }
      const parsed = parseJournalLines(splitLines(line))
      const folded = foldState(parsed.events, 1_700_000_000_000)
      expect(folded.tickets).toBeInstanceOf(Map)
      expect(({} as Record<string, unknown>).polluted).toBeUndefined()
    }
  })

  test("checkInvariants covers all 6 invariants including verifyWarmWorktreeInvariant", async () => {
    const t0 = 1_700_000_000_000
    // Inv 1: valid lease passes; excessive TTL or orphaned lease fails
    const okLeaseEv: CoordEvent = { v: 2, ts: t0, event: "lease_acquired", actor: "tick", repo: "o/r", ticket: 1, data: { target: "o/r#1", owner: "tick", acquiredAt: t0, expiresAt: t0 + 300_000 } }
    const sOk = foldState([okLeaseEv], t0)
    expect(checkInvariants(sOk, { nowMs: t0 }).ok).toBe(true)

    const longLeaseEv: CoordEvent = { v: 2, ts: t0, event: "lease_acquired", actor: "tick", repo: "o/r", ticket: 1, data: { target: "o/r#1", owner: "tick", acquiredAt: t0, expiresAt: t0 + 900_001 } }
    const inv1Ttl = checkInvariants(foldState([longLeaseEv], t0))
    expect(inv1Ttl.ok).toBe(false)
    expect(inv1Ttl.violations.some((v) => v.key.startsWith("lease_ttl_exceeded:"))).toBe(true)

    const sOrphan = foldState([], t0)
    sOrphan.leases.set("o/r#9", { target: "o/r#9", owner: "tick", acquiredAt: t0, expiresAt: t0 + 10_000, repo: "o/r", ticket: 9, pr: null })
    const inv1Orphan = checkInvariants(sOrphan)
    expect(inv1Orphan.ok).toBe(false)
    expect(inv1Orphan.violations.some((v) => v.key === "lease_not_running:o/r#9")).toBe(true)

    // Inv 2: max attempts (contained once escalated to needs_you, reset on decision_answered)
    const failEv = (n: number): CoordEvent => ({ v: 2, ts: t0 + n * 1000, event: "run_ended", actor: "acp", repo: "o/r", ticket: 2, runner: "claude", attempt: `a${n}`, kind: "build", data: { outcome: "failed" } })
    expect(checkInvariants(foldState([failEv(1), failEv(2), failEv(3)])).ok).toBe(true)
    const inv2 = checkInvariants(foldState([failEv(1), failEv(2), failEv(3), failEv(4)]))
    expect(inv2.ok).toBe(false)
    expect(inv2.violations.some((v) => v.key === "max_attempts_exceeded:o/r#2")).toBe(true)
    const escalated = foldState([failEv(1), failEv(2), failEv(3), failEv(4), { v: 2, ts: t0 + 5000, event: "decision_opened", repo: "o/r", ticket: 2, data: { id: "o/r#2", reason: "max_attempts_reached" } }])
    expect(checkInvariants(escalated).ok).toBe(true)
    const reset = foldFrom(escalated, [{ v: 2, ts: t0 + 6000, event: "decision_answered", repo: "o/r", ticket: 2, data: { id: "o/r#2" } }])
    expect(reset.tickets.get("o/r#2")).toEqual({ kind: "idle", attempts: 0, lastFailedAt: null, lastReason: "decision_answered" })

    // Inv 3: cross-vendor merge passes, same-vendor merge fails, legacy pr_merged without gate meta passes
    const crossEvs: CoordEvent[] = [
      { v: 2, ts: t0, event: "run_ended", actor: "acp", repo: "o/r", ticket: 3, pr: 3, head: HEAD_A, runner: "claude", model: "claude-opus", kind: "build", data: { outcome: "finished" } },
      { v: 2, ts: t0 + 100, event: "gate_verdict", actor: "tick", repo: "o/r", ticket: 3, pr: 3, head: HEAD_A, runner: "codex", model: "gpt-6.2-sol", data: { verdict: "PASS" } },
      { v: 2, ts: t0 + 200, event: "pr_merged", actor: "tick", repo: "o/r", ticket: 3, pr: 3, head: HEAD_A, runner: "claude" },
      { v: 2, ts: t0 + 300, event: "pr_merged", actor: "tick", repo: "o/r", ticket: 99, pr: 99 },
    ]
    expect(checkInvariants(foldState(crossEvs)).ok).toBe(true)

    const sameVendorEvs: CoordEvent[] = [
      { v: 2, ts: t0, event: "run_ended", actor: "acp", repo: "o/r", ticket: 4, pr: 4, head: HEAD_B, runner: "claude", model: "claude-opus", kind: "build", data: { outcome: "finished" } },
      { v: 2, ts: t0 + 100, event: "gate_verdict", actor: "tick", repo: "o/r", ticket: 4, pr: 4, head: HEAD_B, runner: "claude", model: "claude-sonnet", data: { verdict: "PASS" } },
      { v: 2, ts: t0 + 200, event: "pr_merged", actor: "tick", repo: "o/r", ticket: 4, pr: 4, head: HEAD_B, runner: "claude" },
    ]
    const inv3 = checkInvariants(foldState(sameVendorEvs))
    expect(inv3.ok).toBe(false)
    expect(inv3.violations.some((v) => v.key === "same_vendor_merge:o/r#4")).toBe(true)

    // Inv 4: binary SHA match / mismatch
    expect(checkInvariants(sOk, { expectedBinarySha: "abc", actualBinarySha: "abc" }).ok).toBe(true)
    const inv4 = checkInvariants(sOk, { expectedBinarySha: "abc", actualBinarySha: "def" })
    expect(inv4.ok).toBe(false)
    expect(inv4.violations.some((v) => v.key === "binary_sha_mismatch")).toBe(true)

    // Inv 5: journal prefix hash continuity
    const sPart = foldState(crossEvs.slice(0, 2))
    const sFull = foldFrom(sPart, crossEvs.slice(2))
    expect(checkInvariants(sFull, { prevPrefixHash: sPart.prefixHash }).ok).toBe(true)
    expect(checkInvariants(sFull, { prevPrefixHash: sFull.prefixHash }).ok).toBe(true)
    const inv5 = checkInvariants(sFull, { prevPrefixHash: "deadbeef".repeat(8) })
    expect(inv5.ok).toBe(false)
    expect(inv5.violations.some((v) => v.key === "prefix_hash_mismatch")).toBe(true)

    // Inv 6: verifyWarmWorktreeInvariant against a real temp git worktree
    const wt = makeTmp("inv6-wt-")
    await execCmd(["git", "init", "-b", "main"], { cwd: wt })
    await execCmd(["git", "config", "user.email", "t@example.com"], { cwd: wt })
    await execCmd(["git", "config", "user.name", "Test"], { cwd: wt })
    writeFileSync(path.join(wt, "f.txt"), "hello\n")
    await execCmd(["git", "add", "f.txt"], { cwd: wt })
    await execCmd(["git", "commit", "-m", "init"], { cwd: wt })
    const treeSha = (await execCmd(["git", "rev-parse", "HEAD^{tree}"], { cwd: wt })).stdout.trim()

    const inv6Ok = await verifyWarmWorktreeInvariant(wt, treeSha)
    expect(inv6Ok).toEqual({ ok: true, treeSha: parseTreeSha(treeSha)! })

    const inv6BadSha = await verifyWarmWorktreeInvariant(wt, "0".repeat(40))
    expect(inv6BadSha.ok).toBe(false)
    expect(inv6BadSha.reason).toContain("tree_sha_mismatch")

    expect((await verifyWarmWorktreeInvariant(wt, "not-a-sha")).reason).toBe("invalid_expected_tree_sha")

    writeFileSync(path.join(wt, "dirty.txt"), "untracked\n")
    const inv6Dirty = await verifyWarmWorktreeInvariant(wt, treeSha)
    expect(inv6Dirty).toEqual({ ok: false, treeSha: null, reason: "dirty_worktree" })
  })

  test("portable resolveConfigPath, resolveSelfRepo, and initCoordConfig", async () => {
    const repo = makeTmp("port-repo-"), cfgDir = makeTmp("port-cfg-")
    mkdirSync(path.join(repo, ".git"), { recursive: true })
    writeFileSync(path.join(repo, ".git", "config"), '[remote "origin"]\n\turl = git@github.com:octo/demo-harness.git\n')
    expect(resolveSelfRepo(repo)).toBe("octo/demo-harness")

    writeFileSync(path.join(repo, ".git", "config"), '[remote "origin"]\n\turl = https://github.com/octo/https-harness.git\n')
    expect(resolveSelfRepo(repo)).toBe("octo/https-harness")

    mkdirSync(path.join(repo, "coordinator", "config"), { recursive: true })
    writeFileSync(path.join(repo, "coordinator", "config", "tickets.json"), JSON.stringify({ selfRepo: "octo/explicit-self", repos: {} }))
    expect(resolveSelfRepo(repo)).toBe("octo/explicit-self")
    expect(resolveConfigPath("tickets.json", repo)).toBe(path.join(repo, "coordinator", "config", "tickets.json"))

    const init1 = await initCoordConfig({ dir: cfgDir, repo: "octo/init-repo", nowMs: Date.UTC(2026, 11, 11) })
    expect(init1.ok).toBe(true)
    expect(init1.created).toHaveLength(3)
    const init2 = await initCoordConfig({ dir: cfgDir, repo: "octo/other", nowMs: Date.UTC(2026, 11, 11) })
    expect(init2.created).toEqual([])
    expect(init2.skipped).toHaveLength(3)
    const tJson = JSON.parse(readFileSync(path.join(cfgDir, "tickets.json"), "utf8")) as Record<string, unknown>
    expect(tJson.selfRepo).toBe("octo/init-repo")
  })

  test("fix run_started clears completedBuilders and decision_answered resets fixRounds", () => {
    const t0 = 1_700_000_000_000
    const s1 = foldState([
      { v: JOURNAL_SCHEMA_VERSION, ts: t0, event: "run_started", actor: "tick", repo: "o/r", ticket: 9, runner: "codex", attempt: "b1", kind: "build" },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 1000, event: "run_ended", actor: "acp-supervisor", repo: "o/r", ticket: 9, head: HEAD_A, runner: "codex", attempt: "b1", kind: "build", data: { outcome: "finished", checkout: "/tmp/co" } },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 2000, event: "run_started", actor: "tick", repo: "o/r", ticket: 9, head: HEAD_A, runner: "codex", attempt: "f1", kind: "fix" },
    ], t0 + 3000)
    expect(s1.completedBuilders.size).toBe(0)
    expect(s1.fixRounds.get("o/r#9")).toBe(1)
    expect(decideTick(s1, { nowMs: t0 + 3000, headroomOk: true, issues: [] }).some((a) => a.kind === "run_gate")).toBe(false)

    const s2 = foldFrom(s1, [
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 4000, event: "decision_opened", actor: "tick", repo: "o/r", ticket: 9, head: HEAD_A, kind: "needs_you", data: { id: "o/r#9", reason: "gate_failed_after_fix" } },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 5000, event: "decision_answered", actor: "human", repo: "o/r", ticket: 9, data: { id: "o/r#9" } },
    ], t0 + 5000)
    expect(s2.fixRounds.get("o/r#9")).toBeUndefined()
    expect(s2.completedBuilders.size).toBe(0)
  })

  test("ensureCachedNodeModules supports bun.lock with read-only cache and warm hit", async () => {
    const cacheRoot = makeTmp("bun-nm-cache-")
    const pkg1 = makeTmp("bun-pkg1-"), pkg2 = makeTmp("bun-pkg2-")
    const bunLock = '{"lockfileVersion":1,"workspaces":{"":{}}}\n'
    writeFileSync(path.join(pkg1, "package.json"), '{"name":"core","private":true}\n')
    writeFileSync(path.join(pkg1, "bun.lock"), bunLock)
    writeFileSync(path.join(pkg2, "package.json"), '{"name":"core","private":true}\n')
    writeFileSync(path.join(pkg2, "bun.lock"), bunLock)

    const calls: Array<Array<string>> = []
    const mockBunInstall = async (argv: ReadonlyArray<string>, o?: { cwd?: string }) => {
      calls.push([...argv])
      expect(argv).toEqual(["bun", "install", "--frozen-lockfile"])
      if (o?.cwd) {
        mkdirSync(path.join(o.cwd, "node_modules", "effect"), { recursive: true })
        writeFileSync(path.join(o.cwd, "node_modules", "effect", "index.js"), "export {}\n")
      }
      return { code: 0, stdout: "installed", stderr: "" }
    }

    const r1 = await ensureCachedNodeModules({ packageDir: pkg1, cacheRoot, arch: "arm64", exec: mockBunInstall })
    expect(r1.ok).toBe(true)
    expect(r1.hit).toBe(false)
    expect(calls).toHaveLength(1)
    expect(lstatSync(path.join(pkg1, "node_modules")).isSymbolicLink()).toBe(true)
    expect(() => writeFileSync(path.join(pkg1, "node_modules", "ro.txt"), "x")).toThrow()

    const r2 = await ensureCachedNodeModules({ packageDir: pkg2, cacheRoot, arch: "arm64", exec: mockBunInstall })
    expect(r2.ok).toBe(true)
    expect(r2.hit).toBe(true)
    expect(r2.key).toBe(r1.key)
    expect(calls).toHaveLength(1)
  })

  test("runTick respects live .tick.lock and recovers stale .tick.lock", async () => {
    const jDir = makeTmp("tick-lock-j-"), sDir = makeTmp("tick-lock-s-"), repoRoot = makeTmp("tick-lock-r-")
    const lockDir = path.join(sDir, ".tick.lock")
    mkdirSync(lockDir, { recursive: true })
    writeFileSync(path.join(lockDir, "pid"), `${process.pid}\n`)
    const locked = await runTick({
      journalDir: jDir, stateDir: sDir, repoRoot, maxLoad: 10_000,
      issues: [{ repo: "o/r", number: 1, title: "A", body: "B", labels: ["stage:todo"] }],
    })
    expect(locked.notes).toContain("tick_locked")
    expect(locked.admitted).toEqual([])
    expect(existsSync(lockDir)).toBe(true)

    writeFileSync(path.join(lockDir, "pid"), "999999\n")
    const recovered = await runTick({
      journalDir: jDir, stateDir: sDir, repoRoot, maxLoad: 10_000,
      issues: [{ repo: "o/r", number: 1, title: "A", body: "B", labels: ["stage:todo"] }],
      launchRunner: async () => ({ ok: true }),
    })
    expect(recovered.notes).not.toContain("tick_locked")
    expect(recovered.admitted).toEqual(["o/r#1"])
    expect(existsSync(lockDir)).toBe(false)
  })

  test("orphaned run_ended preserves needs_you and decision_answered resets non-merged tickets", () => {
    const t0 = 1_700_000_000_000
    const s1 = foldState([
      { v: JOURNAL_SCHEMA_VERSION, ts: t0, event: "decision_opened", actor: "acp-supervisor", repo: "o/r", ticket: 12, kind: "needs_you", data: { id: "o/r#12", reason: "blocked_env" } },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 1000, event: "run_ended", actor: "acp-supervisor", repo: "o/r", ticket: 12, head: HEAD_A, runner: "codex", attempt: "f1", kind: "fix", data: { outcome: "finished", checkout: "/tmp/co" } },
    ], t0 + 2000)
    expect(s1.tickets.get("o/r#12")?.kind).toBe("needs_you")
    expect(s1.completedBuilders.size).toBe(0)

    const s2 = foldFrom(s1, [
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 3000, event: "decision_answered", actor: "human", repo: "o/r", ticket: 12, data: { id: "o/r#12" } },
    ], t0 + 3000)
    expect(s2.tickets.get("o/r#12")).toEqual({ kind: "idle", attempts: 0, lastFailedAt: null, lastReason: "decision_answered" })
    const acts = decideTick(s2, { nowMs: t0 + 3000, headroomOk: true, issues: [{ repo: "o/r", number: 12, title: "T", body: "B", labels: ["stage:todo"] }] })
    expect(acts.map((a) => `${a.kind}:${a.target}`)).toEqual(["admit_build:o/r#12"])
  })

  test("runTick under headroomOk=false fetches issue criteria and type:ui label via gh issue view for stage-3 gate", async () => {
    const repoRoot = makeTmp("hd-r-"), jDir = makeTmp("hd-j-"), sDir = makeTmp("hd-s-")
    mkdirSync(path.join(repoRoot, "coordinator", "config"), { recursive: true })
    writeFileSync(path.join(repoRoot, "coordinator", "config", "tickets.json"), JSON.stringify({
      maxLiveThreads: 2,
      repos: { "o/web": { uiVisualGate: true, checkout: "/tmp/co" } },
    }))
    await appendEvents(jDir, [
      { v: JOURNAL_SCHEMA_VERSION, ts: 1_700_000_090_000, event: "run_started", actor: "tick", repo: "o/web", ticket: 44, pr: 44, runner: "codex", model: "gpt-6.2-sol", thread: "t-b", attempt: "build:o/web#44:1", kind: "build" },
      { v: JOURNAL_SCHEMA_VERSION, ts: 1_700_000_095_000, event: "run_ended", actor: "acp-supervisor", repo: "o/web", ticket: 44, pr: 44, head: HEAD_A, runner: "codex", model: "gpt-6.2-sol", thread: "t-b", attempt: "build:o/web#44:1", kind: "build", data: { outcome: "finished", branch: "coord/t-44", base: "main", checkout: "/tmp/co", runner: "codex", model: "gpt-6.2-sol" } },
    ])
    let seenPrompt = ""
    const res = await runTick({
      journalDir: jDir,
      stateDir: sDir,
      repoRoot,
      nowMs: 1_700_000_100_000,
      maxLoad: 0,
      gh: async (args) => {
        if (args[0] === "issue" && args[1] === "view") {
          return { code: 0, stdout: JSON.stringify({ number: 44, title: "UI", body: "Must show verified badge", labels: [{ name: "stage:todo" }, { name: "type:ui" }], url: "https://example.com/44" }), stderr: "" }
        }
        return { code: 0, stdout: "[]", stderr: "" }
      },
      extractDiff: async () => ({ diff: "+<span>verified</span>\n" }),
      runHostCheck: async () => ({ command: "coord check", exitCode: 0, output: "PASS" }),
      runGateReviewer: async (req) => {
        seenPrompt = req.prompt
        return { reviewerModel: "claude-opus", thread: "t-g", reply: `\`\`\`json\n{"verdict":"PASS","findings":[]}\n\`\`\`\nCHECK: PASS ${HEAD_A}\nUI_VISUAL: PASS ${HEAD_A}\nVERDICT: PASS` }
      },
      applyBundleAndMerge: async () => ({ ok: true }),
    })
    expect(seenPrompt).toContain("Must show verified badge")
    expect(seenPrompt).not.toContain("(none provided)")
    expect(seenPrompt).toContain(`UI_VISUAL: PASS|FAIL ${HEAD_A}`)
    expect(res.completed).toEqual(["o/web#44"])
  })

  test("self-repo merge replay guard baselines at installed_at while coord replay stays full 7d", async () => {
    const repoRoot = makeTmp("sr-r-"), jDir = makeTmp("sr-j-"), sDir = makeTmp("sr-s-"), decPath = path.join(makeTmp("sr-d-"), "decisions.json")
    const t0 = 1_700_000_000_000
    await appendEvents(jDir, [
      { v: JOURNAL_SCHEMA_VERSION, ts: t0, event: "tick_observed", actor: "tick", data: { headroomOk: true, maxConcurrent: 2, issues: [], actions: [{ kind: "admit_build", target: "acme/harness#99", detail: "codex" }] } },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 20_000, event: "tick_observed", actor: "tick", data: { headroomOk: true, maxConcurrent: 2, issues: [], actions: [] } },
    ])
    writeFileSync(path.join(sDir, "coordinator-installation.json"), JSON.stringify({ installed_at: Math.floor((t0 + 10_000) / 1000) }))
    const jr = await readJournal(jDir)
    const fullReplay = replayJournalWindow(jr.events, { days: 7, nowMs: t0 + 30_000 })
    expect(fullReplay.ok).toBe(false)
    expect(fullReplay.diffCount).toBe(1)

    let merged = 0
    const runPass: CompletedRun = { repo: "acme/harness", ticket: 1, pr: 1, head: HEAD_A, worktree: "/tmp/wt-1", runner: "codex", model: "gpt-6.2-sol", thread: "t-b", acceptanceCriteria: "AC" }
    const resOk = await runTick({
      journalDir: jDir, stateDir: sDir, repoRoot, selfRepo: "acme/harness", decisionsPath: decPath, nowMs: t0 + 30_000, maxLoad: 10_000, issues: [], completedRuns: [runPass],
      extractDiff: async () => ({ diff: "+export const help = true\n" }),
      runHostCheck: async () => ({ command: "coord check", exitCode: 0, output: "PASS" }),
      runGateReviewer: async () => ({ reviewerModel: "claude-opus", thread: "t-g", reply: `\`\`\`json\n{"verdict":"PASS","findings":[]}\n\`\`\`\nCHECK: PASS ${HEAD_A}\nVERDICT: PASS` }),
      applyBundleAndMerge: async () => { merged += 1; return { ok: true } },
    })
    expect(merged).toBe(1)
    expect(resOk.completed).toEqual(["acme/harness#1"])
    expect(resOk.decisionsOpened).toEqual([])

    await appendEvents(jDir, [
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 35_000, event: "tick_observed", actor: "tick", data: { headroomOk: true, maxConcurrent: 2, issues: [], actions: [{ kind: "admit_build", target: "acme/harness#100", detail: "codex" }] } },
    ])
    const runFail: CompletedRun = { repo: "acme/harness", ticket: 2, pr: 2, head: HEAD_B, worktree: "/tmp/wt-2", runner: "codex", model: "gpt-6.2-sol", thread: "t-b2", acceptanceCriteria: "AC" }
    const resDiff = await runTick({
      journalDir: jDir, stateDir: sDir, repoRoot, selfRepo: "acme/harness", decisionsPath: decPath, nowMs: t0 + 40_000, maxLoad: 10_000, issues: [], completedRuns: [runFail],
      extractDiff: async () => ({ diff: "+export const help2 = true\n" }),
      runHostCheck: async () => ({ command: "coord check", exitCode: 0, output: "PASS" }),
      runGateReviewer: async () => ({ reviewerModel: "claude-opus", thread: "t-g2", reply: `\`\`\`json\n{"verdict":"PASS","findings":[]}\n\`\`\`\nCHECK: PASS ${HEAD_B}\nVERDICT: PASS` }),
      applyBundleAndMerge: async () => { merged += 1; return { ok: true } },
    })
    expect(merged).toBe(1)
    expect(resDiff.decisionsOpened).toEqual(["acme/harness#2"])
  })
})
