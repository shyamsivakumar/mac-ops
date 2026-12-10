import { afterEach, describe, expect, test } from "bun:test"
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import {
  acquireLease, appendEvents, type CoordEvent, expireLeases, foldState,
  JOURNAL_SCHEMA_VERSION, parseJournalLines, readJournal, releaseLease,
  renewLease, resolveRepoRoot, sha256Hex,
} from "../src/state"
import {
  ACP_SUPERVISOR_LABEL, buildPureBuilderPrompt, type CompletedRun,
  defaultLaunchBuilder, discoverRepoSkills, installCoordinator, loadTicketRepos,
  renderLaunchdPlist, runTick, V2_TICK_LABEL,
} from "../src/loop"

const temps: string[] = []
const makeTmp = (prefix: string) => {
  const dir = mkdtempSync(path.join(os.tmpdir(), prefix))
  temps.push(dir)
  return dir
}
afterEach(() => {
  while (temps.length > 0) rmSync(temps.pop()!, { recursive: true, force: true })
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
    expect(prompt).toContain("Missing edge check")
    for (const banned of ["gh issue", "gh pr", "git push", "coordq gatekeep", "best-of-25"]) {
      expect(prompt.toLowerCase()).not.toContain(banned)
    }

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
      runHostCheck: async () => ({ command: "bun test", exitCode: 1, output: "1 fail" }),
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
})
