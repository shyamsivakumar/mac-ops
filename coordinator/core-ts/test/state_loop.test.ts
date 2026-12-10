import { afterEach, describe, expect, test } from "bun:test"
import { chmodSync, existsSync, lstatSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, readlinkSync, rmSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import {
  acquireLease, appendEvents, type CoordEvent, execCmd, expireLeases, foldState,
  JOURNAL_SCHEMA_VERSION, parseJournalLines, readJournal, releaseLease,
  renewLease, resolveRepoRoot, sha256Hex,
} from "../src/state"
import {
  ACP_SUPERVISOR_LABEL, buildPureBuilderPrompt, type CompletedRun,
  defaultLaunchBuilder, discoverRepoSkills, ensureCachedNodeModules, installCoordinator, loadTicketRepos,
  prewarmHostCheck, renderLaunchdPlist, runCachedHostCheck, runTick, V2_TICK_LABEL, withWarmCheckWorktree,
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
    const repoRoot = makeTmp("coord-tick-repo-")
    let launched = 0
    const res = await runTick({
      dryRun: true,
      journalDir: jDir,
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
    const repoRoot = makeTmp("coord-tick-repo-")
    const ghCalls: string[][] = []
    let merged = 0
    const run: CompletedRun = {
      repo: "o/r", ticket: 10, pr: 10, head: HEAD_A, worktree: "/tmp/wt-10",
      runner: "claude", model: "claude-opus", thread: "t-build", acceptanceCriteria: "Must pass tests",
    }
    const res = await runTick({
      journalDir: jDir, repoRoot, nowMs: 1_700_000_010_000, maxLoad: 10_000,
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
    const repoRoot = makeTmp("coord-tick-repo-")
    const decisionsPath = path.join(makeTmp("coord-dec-"), "decisions.json")
    const launchKinds: string[] = []
    const run: CompletedRun = {
      repo: "o/r", ticket: 20, pr: 20, head: HEAD_B, worktree: "/tmp/wt-20",
      runner: "codex", model: "gpt-6.2-sol", thread: "t-b", acceptanceCriteria: "Work",
    }
    const baseOpts = {
      journalDir: jDir, repoRoot, maxLoad: 10_000, decisionsPath, issues: [], completedRuns: [run],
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
    const acpPlist = renderLaunchdPlist(ACP_SUPERVISOR_LABEL, home)
    expect(acpPlist).toContain(ACP_SUPERVISOR_LABEL)
    expect(acpPlist).toContain("<string>acp-serve</string>")
    expect(acpPlist).toContain("<key>KeepAlive</key>")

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
    const repoRoot = makeTmp("coord-multi-"), jDir = makeTmp("coord-multi-j-"), ghCalls: string[][] = []
    mkdirSync(path.join(repoRoot, "coordinator", "config"), { recursive: true })
    writeFileSync(path.join(repoRoot, "coordinator", "config", "tickets.json"), JSON.stringify({ maxLiveThreads: 3, repos: { "o/web": { checkout: "~/Code/web" }, "o/ios": { maxBuilders: 0 }, "o/api": {} } }))
    expect(loadTicketRepos(repoRoot).repos.map((r) => r.repo)).toEqual(["o/web", "o/api"])
    expect(loadTicketRepos(repoRoot, "o/ios").repos[0]?.maxBuilders).toBe(0)
    const res = await runTick({
      dryRun: true, journalDir: jDir, repoRoot, maxLoad: 10_000,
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
