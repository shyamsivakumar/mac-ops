import { afterEach, describe, expect, test } from "bun:test"
import { existsSync, mkdtempSync, readdirSync, readFileSync, rmSync, utimesSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import { verifyReplayScenario } from "../src/ci"
import * as land from "../src/land"
import { detectOutsideFailureTriggers, resolveDefaultScenariosDir, runSelfHealingCapture } from "../src/self_heal"
import * as start from "../src/start"
import type { T3Adapter } from "../src/shell"
import { resolveRepoRunner, runTick, workflowState } from "../src/tick"

const REPO_MO = "shyamsivakumar/mac-ops"
const REPO_OTHER = "shyamsivakumar/alpha-agent"
const HEAD_A = "a".repeat(40)
const HEAD_B = "b".repeat(40)
const tempDirs: Array<string> = []

const makeTempDir = (): string => {
  const dir = mkdtempSync(path.join(os.tmpdir(), "coord-tick-test-"))
  tempDirs.push(dir)
  return dir
}

afterEach(() => {
  while (tempDirs.length > 0) {
    const dir = tempDirs.pop()
    if (dir) rmSync(dir, { recursive: true, force: true })
  }
})

const writeJsonl = (filePath: string, rows: ReadonlyArray<Record<string, unknown>>) => {
  writeFileSync(filePath, `${rows.map((r) => JSON.stringify(r)).join("\n")}\n`, "utf8")
}

const makeFakeT3 = (opts?: {
  readonly unsettled?: Record<string, { status: string; title: string; projectId?: string | null; updatedAt?: number | null }>
  readonly liveOnStatus?: ReadonlySet<string>
}): { adapter: T3Adapter; stopped: Array<string>; started: Array<string> } => {
  const stopped: Array<string> = []
  const started: Array<string> = []
  const adapter: T3Adapter = {
    name: "t3",
    async list() {
      const out: Record<string, any> = {}
      for (const [tid, info] of Object.entries(opts?.unsettled ?? {})) {
        out[tid] = {
          sessionId: tid,
          status: info.status,
          active: ["running", "starting", "queued", "preparing", "waiting"].includes(info.status),
          settled: false,
          title: info.title,
          projectId: info.projectId ?? null,
          updatedAt: info.updatedAt ?? null,
          runner: "t3",
          isLive: ["running", "starting", "queued", "preparing", "waiting"].includes(info.status)
        }
      }
      return out
    },
    async start(req) {
      started.push(req.attempt)
      return `thr-${started.length}`
    },
    async send(sid) {
      return `sent:${sid}`
    },
    async status(sid) {
      const live = Boolean(opts?.liveOnStatus?.has(sid))
      return {
        sessionId: sid,
        status: live ? "running" : "idle",
        active: live,
        settled: false,
        title: "",
        projectId: null,
        updatedAt: null,
        runner: "t3",
        isLive: live
      }
    },
    async stop(sid) {
      stopped.push(sid)
      return "stopped"
    }
  }
  return { adapter, stopped, started }
}

describe("tick.ts live safety guards", () => {
  test("dryRun writes nothing; live tick emits tick_ended, runner_health (30s throttle), and props (deduped)", async () => {
    const dir = makeTempDir()
    const jFile = path.join(dir, "events-2026-12.jsonl")
    writeJsonl(jFile, [{ v: 1, ts: 1000, event: "ticket_opened", repo: REPO_MO, ticket: 1, data: { key: "MO-1" } }])

    const dry = await runTick({
      journalPath: jFile,
      dryRun: true,
      now: 1050,
      decisionsPath: path.join(dir, "decisions.json"),
      ownerBoardPath: path.join(dir, "owner.json")
    })
    expect(dry.tiers).toEqual(["journal", "claims", "route", "launch", "gate", "fix", "land", "reap", "start", "ask"])
    expect(dry.appended).toHaveLength(0)
    expect(readFileSync(jFile, "utf8").trim().split("\n")).toHaveLength(1)

    const live = await runTick({
      journalPath: jFile,
      dryRun: false,
      now: 1050,
      decisionsPath: path.join(dir, "decisions.json"),
      ownerBoardPath: path.join(dir, "owner.json"),
      healthStateDir: dir,
      extraState: { emit_runner_health: true, run_props: true }
    })
    const events = live.appended.map((e) => e.event)
    expect(events).toContain("runner_health")
    expect(events).toContain("tick_ended")

    const live2 = await runTick({
      journalPath: jFile,
      dryRun: false,
      now: 1060, // < 30s since 1050
      decisionsPath: path.join(dir, "decisions.json"),
      ownerBoardPath: path.join(dir, "owner.json"),
      healthStateDir: dir,
      extraState: { emit_runner_health: true, run_props: true }
    })
    expect(live2.appended.map((e) => e.event)).not.toContain("runner_health")
  })

  test("single-lane mac-ops merge guard merges at most 1 mac-ops PR per tick", async () => {
    const dir = makeTempDir()
    const jFile = path.join(dir, "events-2026-12.jsonl")
    const passReply = `CHECK RECORD: ${HEAD_A} ok\nPROVIDES: PASS ${HEAD_A}\nCHECK: PASS ${HEAD_A}\nVERDICT: PASS`
    const mkPr = (pr: number) => [
      { v: 1, ts: 100, event: "pr_opened", repo: REPO_MO, pr, ticket: pr, head: HEAD_A, data: { base: "main" } },
      { v: 1, ts: 110, event: "gate_verdict", repo: REPO_MO, pr, head: HEAD_A, kind: "gate", model: "claude-opus-5-5", thread: `t-${pr}`, data: { reply: passReply, base: "main" } }
    ]
    writeJsonl(jFile, [...mkPr(10), ...mkPr(11)])

    const res = await runTick({ journalPath: jFile, dryRun: true, now: 200 })
    const merges = res.actions.filter((a) => a.kind === "gh_merge")
    expect(merges).toHaveLength(1)
    expect(merges[0]?.target).toBe(`${REPO_MO}#10`)
  })

  test("3-attempt model failover and gate_retry_cap hold + deduplicated fix_ticket_opened", async () => {
    const dir = makeTempDir()
    const jFile = path.join(dir, "events-2026-12.jsonl")
    const rows: Array<Record<string, unknown>> = [
      { v: 1, ts: 100, event: "pr_opened", repo: REPO_OTHER, pr: 50, ticket: 50, head: HEAD_A, data: { base: "main" } }
    ]
    for (let i = 1; i <= 6; i += 1) {
      const att = `gate:${REPO_OTHER}#50:${HEAD_A.slice(0, 7)}:a${i}`
      rows.push(
        { v: 1, ts: 100 + i * 2, event: "activity_started", repo: REPO_OTHER, pr: 50, head: HEAD_A, kind: "gate", attempt: att, model: "claude-opus-5-5", thread: `gt-${i}`, data: { provider: "anthropic" } },
        { v: 1, ts: 101 + i * 2, event: "activity_ended", repo: REPO_OTHER, pr: 50, head: HEAD_A, kind: "gate", attempt: att, thread: `gt-${i}`, data: { outcome: "timed_out" } }
      )
    }
    writeJsonl(jFile, rows)

    const res = await runTick({ journalPath: jFile, dryRun: true, now: 300 })
    const held = res.actions.find((a) => a.kind === "journal_event" && (a.payload.event as any)?.event === "merge_held")
    const fixTk = res.actions.find((a) => a.kind === "journal_event" && (a.payload.event as any)?.event === "fix_ticket_opened")
    expect(held).toBeDefined()
    expect((held?.payload.event as any)?.data?.reason).toBe("gate_retry_cap")
    expect(fixTk).toBeDefined()
  })

  test("uiVisualGate adds UI_VISUAL instruction and mid-climb PR hold skips gating until climb:ready", async () => {
    const dir = makeTempDir()
    const jFile = path.join(dir, "events-2026-12.jsonl")
    writeJsonl(jFile, [
      { v: 1, ts: 100, event: "ticket_opened", repo: REPO_OTHER, ticket: 70, data: { labels: ["stage:started", "type:ui", "priority:1"] } },
      { v: 1, ts: 110, event: "pr_opened", repo: REPO_OTHER, pr: 71, ticket: 70, head: HEAD_A, data: { base: "main" } }
    ])
    const cfg = { repos: { [REPO_OTHER]: { key: "AA", projectId: "proj-aa", uiVisualGate: true } } }
    const resUi = await runTick({ journalPath: jFile, dryRun: true, now: 200, config: cfg })
    const gateLaunch = resUi.actions.find((a) => a.kind === "t3_launch")
    expect(gateLaunch).toBeDefined()
    expect((gateLaunch?.payload.req as any)?.brief).toContain("coord ui-evidence verify")
    expect((gateLaunch?.payload.req as any)?.brief).toContain(`UI_VISUAL: PASS ${HEAD_A}`)

    const { adapter } = makeFakeT3({
      unsettled: { "thr-climb": { status: "waiting", title: "Design passes: climb", projectId: "proj-aa" } }
    })
    const resHold = await runTick({
      journalPath: jFile,
      dryRun: true,
      now: 200,
      config: cfg,
      t3: adapter,
      currentState: {
        open_prs: { [`${REPO_OTHER}#71`]: { repo: REPO_OTHER, number: 71, state: "open", head: HEAD_A, base: "main", draft: false, labels: [], ticket: 70, tickets: [70] } },
        open_issues: { [`${REPO_OTHER}#70`]: { repo: REPO_OTHER, number: 70, state: "OPEN", title: "UI", body: "", labels: ["stage:started", "type:ui"] } },
        unsettled_threads: { "thr-climb": { status: "waiting", title: "Design passes: climb", projectId: "proj-aa", runner: "t3" } }
      }
    })
    expect(resHold.actions.filter((a) => a.kind === "t3_launch")).toHaveLength(0)
  })

  test("never settles a live thread on t3_settle", async () => {
    const dir = makeTempDir()
    const jFile = path.join(dir, "events-2026-12.jsonl")
    writeJsonl(jFile, [
      { v: 1, ts: 100, event: "attempt_started", repo: REPO_MO, ticket: 5, attempt: `ticket:${REPO_MO}#5:a1`, kind: "build", thread: "thr-live-1", data: {} }
    ])
    const { adapter, stopped } = makeFakeT3({
      unsettled: { "thr-live-1": { status: "idle", title: "MO-5 build", updatedAt: 100 } },
      liveOnStatus: new Set(["thr-live-1"])
    })
    const res = await runTick({
      journalPath: jFile,
      dryRun: false,
      now: 20_000,
      t3: adapter,
      decisionsPath: path.join(dir, "decisions.json"),
      ownerBoardPath: path.join(dir, "owner.json"),
      currentState: {
        open_prs: {},
        open_issues: { [`${REPO_MO}#5`]: { repo: REPO_MO, number: 5, state: "OPEN", title: "MO-5", body: "", labels: ["stage:started"] } },
        unsettled_threads: { "thr-live-1": { status: "idle", title: "MO-5 build", updatedAt: 100, runner: "t3" } }
      }
    })
    const settleRes = res.results.find((r) => r.action.kind === "t3_settle")
    expect(settleRes).toBeDefined()
    expect(settleRes?.skipped).toBe(true)
    expect(stopped).toHaveLength(0)
  })

  test("wasted-run cap auto-parks after 3 wasted attempts and workflowState folds durable state", () => {
    const scopeIn = "In:\n- src/app.py"
    const body = start.DEFAULT_TEMPLATE.map((h) => `## ${h}\n${h === "Scope and non-goals" ? scopeIn : "Ok."}`).join("\n")
    const events = [
      { v: 1, ts: 100, event: "ticket_opened", repo: REPO_MO, ticket: 999, data: { key: "MO-999", labels: ["stage:todo", "type:standard", "priority:1"], body } },
      { v: 1, ts: 200, event: "ticket_started", repo: REPO_MO, ticket: 999, attempt: 1, data: { taskType: "standard" } },
      { v: 1, ts: 250, event: "attempt_ended", repo: REPO_MO, ticket: 999, attempt: 1, data: { status: "FAILED" } },
      { v: 1, ts: 300, event: "ticket_started", repo: REPO_MO, ticket: 999, attempt: 2, data: { taskType: "standard" } },
      { v: 1, ts: 350, event: "attempt_ended", repo: REPO_MO, ticket: 999, attempt: 2, data: { outcome: "Cut" } },
      { v: 1, ts: 400, event: "attempt_started", repo: REPO_MO, ticket: 999, attempt: `ticket:${REPO_MO}#999:a3`, kind: "build", thread: "T-3", data: {} },
      { v: 1, ts: 450, event: "run_reaped", repo: REPO_MO, ticket: 999, attempt: `ticket:${REPO_MO}#999:a3`, data: { run_id: `ticket:${REPO_MO}#999:a3`, category: "no_progress", reason: "model_silence" } }
    ]
    const ready = start.ready({ events, pass_no: 1, park_after: 1 })
    expect(ready.start).toHaveLength(0)
    expect(ready.refused[0]?.category).toBe("attempts_cap")
    expect(ready.refused[0]?.reason).toBe("3 wasted runs ended without a pull request")
    expect(ready.parked).toHaveLength(1)

    const wf = workflowState(
      [
        ...events,
        { v: 1, ts: 451, event: "activity_ended", repo: REPO_MO, ticket: 999, attempt: `ticket:${REPO_MO}#999:a3`, data: { outcome: "timed_out" } }
      ].map((e: Record<string, unknown>) => ({ ...e, v: 1, actor: "t", pr: null, head: null, item: null, model: null, arm: null, job: null, thread: (e.thread as string) ?? null, source: null, line: null })) as any,
      REPO_MO,
      999
    )
    expect(wf.key).toBe(`${REPO_MO}#999`)
    expect(wf.state).toBe("queued")
    expect(wf.reason).toBe("timed_out")
  })

  test("populates ref_states via GraphQL so closed text blockers do not refuse todo candidates", async () => {
    const dir = makeTempDir()
    const journalPath = path.join(dir, "events.jsonl")
    writeJsonl(journalPath, [
      { v: 1, ts: 10_000, event: "ticket_opened", actor: "t", repo: REPO_MO, ticket: 90, data: { key: "MO-90", labels: ["stage:todo", "type:standard"] } }
    ])
    const body = start.DEFAULT_TEMPLATE.map((h) => {
      if (h === "Blocked by") return `## ${h}\nMO-90 (prerequisite)`
      if (h === "Scope and non-goals") return `## ${h}\nIn:\n- src/feature.ts`
      return `## ${h}\nOk.`
    }).join("\n")
    const ghCalls: Array<ReadonlyArray<string>> = []
    const res = await runTick({
      journalPath,
      dryRun: true,
      now: 10_100,
      gh: async (argv) => {
        ghCalls.push(argv)
        return [0, JSON.stringify({ data: { r0: { n0: { state: "CLOSED" } } } })]
      },
      currentState: {
        open_prs: {},
        open_issues: {
          [`${REPO_MO}#91`]: { repo: REPO_MO, number: 91, state: "OPEN", title: "MO-91 Feature", body, labels: ["stage:todo", "type:standard", "priority:1"] }
        },
        unsettled_threads: {},
        loadavg: [1.0, 1.0]
      }
    })
    expect(ghCalls.length).toBe(1)
    expect(ghCalls[0]?.join(" ")).toContain("issueOrPullRequest(number:90)")
    expect(res.actions.some((a) => a.kind === "t3_launch" && a.target === `ticket:${REPO_MO}#91:a1`)).toBe(true)
    expect(res.actions.some((a) => a.kind === "journal_event" && a.target === `${REPO_MO}#91`)).toBe(false)
  })

  test("unlinks stale 0-byte .v2-tick.lock left by legacy flock and finishes live tick", async () => {
    const dir = makeTempDir()
    const journalPath = path.join(dir, "events-1970-01.jsonl")
    const lockPath = path.join(dir, ".v2-tick.lock")
    writeJsonl(journalPath, [{ v: 1, ts: 9_990, event: "runner_health", actor: "tick", data: { runner: "m4" } }])
    writeFileSync(lockPath, "", "utf8")
    const oldSec = Date.now() / 1000 - 60
    utimesSync(lockPath, oldSec, oldSec)

    const { adapter } = makeFakeT3()
    const res = await runTick({
      journalPath: dir,
      dryRun: false,
      now: 10_000,
      t3: adapter,
      decisionsPath: path.join(dir, "decisions.json"),
      ownerBoardPath: path.join(dir, "owner.json")
    })
    expect(res.error).toBeUndefined()
    expect(res.appended.some((r) => r.event === "tick_ended")).toBe(true)
    expect(existsSync(lockPath)).toBe(false)
  })

  test("resolveRepoRunner checks repo per-kind keys, repo.runner, config.runner, and drops legacy aliases", () => {
    const cfg = {
      runner: "acp",
      defaultRunner: "legacy-ignored",
      default_runner: "legacy-ignored",
      repos: {
        "shyamsivakumar/alpha-agent": {
          gateRunner: "acp",
          fixRunner: "t3",
          buildRunner: "acp"
        },
        shortonly: {
          runner: "acp",
          gate_runner: "legacy-ignored",
          reviewRunner: "legacy-ignored",
          build_runner: "legacy-ignored"
        }
      }
    }
    expect(resolveRepoRunner(cfg, REPO_OTHER, "gate")).toBe("acp")
    expect(resolveRepoRunner(cfg, REPO_OTHER, "review")).toBe("acp")
    expect(resolveRepoRunner(cfg, REPO_OTHER, "fix")).toBe("t3")
    expect(resolveRepoRunner(cfg, REPO_OTHER, "build")).toBe("acp")
    expect(resolveRepoRunner(cfg, "shyamsivakumar/shortonly", "gate")).toBe("acp")
    expect(resolveRepoRunner(cfg, "shortonly", "build")).toBe("acp")
    expect(resolveRepoRunner(cfg, "shyamsivakumar/unlisted", "gate")).toBe("acp")
    expect(resolveRepoRunner({ repos: { [REPO_MO]: { gate_runner: "legacy" } }, defaultRunner: "legacy" }, REPO_MO, "gate")).toBe("t3")
  })

  test("fail-closed unknown runner emits launch_failed and never falls back to t3; passes full context to adapter.start", async () => {
    const dir = makeTempDir()
    const jFile = path.join(dir, "events-2026-12.jsonl")
    writeJsonl(jFile, [
      { v: 1, ts: 100, event: "ticket_opened", repo: REPO_OTHER, ticket: 70, data: { labels: ["stage:started", "type:standard"] } },
      { v: 1, ts: 110, event: "pr_opened", repo: REPO_OTHER, pr: 71, ticket: 70, head: HEAD_A, data: { base: "main" } }
    ])
    const { adapter, started } = makeFakeT3()
    const resUnknownCfg = await runTick({
      journalPath: jFile,
      dryRun: false,
      now: 200,
      t3: adapter,
      decisionsPath: path.join(dir, "decisions.json"),
      ownerBoardPath: path.join(dir, "owner.json"),
      config: { repos: { [REPO_OTHER]: { key: "AA", gateRunner: "ghost-runner" } } }
    })
    expect(started).toHaveLength(0)
    expect(resUnknownCfg.actions.some((a) => a.kind === "t3_launch")).toBe(false)
    const lf = resUnknownCfg.appended.find((e) => e.event === "launch_failed")
    expect(lf).toBeDefined()
    expect((lf?.data as any)?.error).toBe("unknown_runner:ghost-runner")
    expect((lf?.data as any)?.runner).toBe("ghost-runner")

    // Also fail closed when placement picks a runner missing from runners map
    const jFile2 = path.join(dir, "events-placed-2026-12.jsonl")
    writeJsonl(jFile2, [
      { v: 1, ts: 180, event: "runner_health", actor: "tick", data: { runner: "missing-placed", available: true, load: 1, admission_load: 10 } },
      { v: 1, ts: 185, event: "pr_opened", repo: REPO_OTHER, pr: 72, ticket: 72, head: HEAD_A, data: { base: "main" } }
    ])
    const resUnknownPlaced = await runTick({
      journalPath: jFile2,
      dryRun: false,
      now: 200,
      t3: adapter,
      decisionsPath: path.join(dir, "decisions2.json"),
      ownerBoardPath: path.join(dir, "owner2.json"),
      runnersConfig: { order: ["missing-placed"], stale_after_seconds: 90, runners: { "missing-placed": { capabilities: ["local_workspace", "read_only"], admission_load: 10 } } }
    })
    expect(started).toHaveLength(0)
    const lf2 = resUnknownPlaced.appended.find((e) => e.event === "launch_failed")
    expect((lf2?.data as any)?.error).toBe("unknown_runner:missing-placed")

    // Verify ACP/runner start receives full job metadata
    const startCalls: Array<Record<string, unknown>> = []
    const acpMock: T3Adapter = {
      ...adapter,
      name: "acp",
      async start(req) {
        startCalls.push(req as unknown as Record<string, unknown>)
        return "acp-thr-1"
      }
    }
    const jFile3 = path.join(dir, "events-acp-2026-12.jsonl")
    writeJsonl(jFile3, [
      { v: 1, ts: 100, event: "pr_opened", repo: REPO_OTHER, pr: 73, ticket: 73, head: HEAD_A, data: { base: "main" } }
    ])
    const resAcp = await runTick({
      journalPath: jFile3,
      dryRun: false,
      now: 200,
      runners: { t3: adapter, acp: acpMock },
      decisionsPath: path.join(dir, "decisions3.json"),
      ownerBoardPath: path.join(dir, "owner3.json"),
      config: { repos: { [REPO_OTHER]: { key: "AA", gateRunner: "acp" } } }
    })
    expect(resAcp.appended.some((e) => e.event === "launched" && e.thread === "acp-thr-1")).toBe(true)
    expect(startCalls).toHaveLength(1)
    expect(startCalls[0]?.kind).toBe("gate")
    expect(startCalls[0]?.repo).toBe(REPO_OTHER)
    expect(startCalls[0]?.pr).toBe(73)
    expect(startCalls[0]?.head).toBe(HEAD_A)

    // Healthy m4 placement routes through configured acp adapter instead of unknown_runner:m4
    const jFile4 = path.join(dir, "events-acp-m4-2026-12.jsonl")
    writeJsonl(jFile4, [
      { v: 1, ts: 190, event: "runner_health", actor: "tick", data: { runner: "m4", available: true, load: 1, admission_load: 10 } },
      { v: 1, ts: 195, event: "pr_opened", repo: REPO_OTHER, pr: 74, ticket: 74, head: HEAD_A, data: { base: "main" } }
    ])
    const resPlacedM4 = await runTick({
      journalPath: jFile4,
      dryRun: false,
      now: 200,
      runners: { t3: adapter, acp: acpMock },
      decisionsPath: path.join(dir, "decisions4.json"),
      ownerBoardPath: path.join(dir, "owner4.json"),
      config: { repos: { [REPO_OTHER]: { key: "AA", runner: "acp" } } }
    })
    expect(resPlacedM4.appended.some((e) => e.event === "launch_failed")).toBe(false)
    const placedEv = resPlacedM4.appended.find((e) => e.event === "placed")
    const launchedEv = resPlacedM4.appended.find((e) => e.event === "launched")
    expect((placedEv?.data as any)?.runner).toBe("m4")
    expect((launchedEv?.data as any)?.runner).toBe("acp")
    expect((launchedEv?.data as any)?.host).toBe("m4")

    // Healthy m1 placement (e.g. iOS repo on M1 host) also delegates to configured acp adapter instead of unknown_runner:m1
    const jFile5 = path.join(dir, "events-acp-m1-2026-12.jsonl")
    const iosRepo = "shyamsivakumar/openscan"
    writeJsonl(jFile5, [
      { v: 1, ts: 190, event: "runner_health", actor: "tick", data: { runner: "m1", available: true, load: 1, admission_load: 12, heavy_live: 0, heavy_cap: 2 } },
      { v: 1, ts: 195, event: "pr_opened", repo: iosRepo, pr: 75, ticket: 75, head: HEAD_A, data: { base: "main" } }
    ])
    const resPlacedM1 = await runTick({
      journalPath: jFile5,
      dryRun: false,
      now: 200,
      runners: { t3: adapter, acp: acpMock },
      decisionsPath: path.join(dir, "decisions5.json"),
      ownerBoardPath: path.join(dir, "owner5.json"),
      config: { repos: { [iosRepo]: { key: "OPN", platform: "ios", runner: "acp" } } }
    })
    expect(resPlacedM1.appended.some((e) => e.event === "launch_failed")).toBe(false)
    const placedM1Ev = resPlacedM1.appended.find((e) => e.event === "placed")
    const launchedM1Ev = resPlacedM1.appended.find((e) => e.event === "launched")
    expect((placedM1Ev?.data as any)?.runner).toBe("m1")
    expect((launchedM1Ev?.data as any)?.runner).toBe("acp")
    expect((launchedM1Ev?.data as any)?.host).toBe("m1")
  })

  test("real gate tamper snapshots: clean allows merge, mid-gate change voids with gate_tampered, missing snapshot fails closed", async () => {
    const dir = makeTempDir()
    const passReply = `CHECK RECORD: ${HEAD_A} ok\nPROVIDES: PASS ${HEAD_A}\nCHECK: PASS ${HEAD_A}\nVERDICT: PASS`
    const { adapter } = makeFakeT3()
    const cleanSnapJson = JSON.stringify({
      headRefOid: HEAD_A,
      state: "OPEN",
      labels: [{ name: "stage:started" }],
      commits: [{ oid: HEAD_A }]
    })

    // 1. Clean before snapshot captured at gate launch + matching after snapshot -> allows merge
    const jClean = path.join(dir, "clean.jsonl")
    writeJsonl(jClean, [
      { v: 1, ts: 100, event: "pr_opened", repo: REPO_OTHER, pr: 80, ticket: 80, head: HEAD_A, data: { base: "main" } }
    ])
    const launchRes = await runTick({
      journalPath: jClean,
      dryRun: false,
      now: 200,
      config: { runner: "t3", repos: {} },
      runners: { t3: adapter, acp: adapter },
      decisionsPath: path.join(dir, "dec-clean.json"),
      ownerBoardPath: path.join(dir, "own-clean.json"),
      gh: async (argv) => (argv[0] === "pr" && argv[1] === "view" ? [0, cleanSnapJson] : [0, ""])
    })
    const queuedEv = launchRes.appended.find((e) => e.event === "gate_queued")
    expect(queuedEv).toBeDefined()
    expect((queuedEv?.data as any)?.before_snapshot?.head).toBe(HEAD_A)

    // Add PASS verdict and re-run with identical snapshot -> merges
    const existingRows = readFileSync(jClean, "utf8").trim().split("\n").map((l) => JSON.parse(l))
    writeJsonl(jClean, [
      ...existingRows,
      { v: 1, ts: 220, event: "gate_verdict", repo: REPO_OTHER, pr: 80, head: HEAD_A, kind: "gate", model: "claude-opus-5-5", thread: "thr-1", data: { reply: passReply, base: "main" } }
    ])
    const cleanMergeRes = await runTick({
      journalPath: jClean,
      dryRun: true,
      now: 250,
      config: { runner: "t3", repos: {} },
      runners: { t3: adapter, acp: adapter },
      gh: async (argv) => (argv[0] === "pr" && argv[1] === "view" ? [0, cleanSnapJson] : [0, ""])
    })
    expect(cleanMergeRes.actions.some((a) => a.kind === "gh_merge" && a.target === `${REPO_OTHER}#80`)).toBe(true)
    expect(cleanMergeRes.appended.some((e) => e.event === "gate_tampered")).toBe(false)

    // 2. Mid-gate label/head mutation -> emits gate_tampered and blocks merge
    const mutatedRes = await runTick({
      journalPath: jClean,
      dryRun: false,
      now: 250,
      config: { runner: "t3", repos: {} },
      runners: { t3: adapter, acp: adapter },
      decisionsPath: path.join(dir, "dec-mut.json"),
      ownerBoardPath: path.join(dir, "own-mut.json"),
      gh: async (argv) =>
        argv[0] === "pr" && argv[1] === "view"
          ? [0, JSON.stringify({ headRefOid: HEAD_B, state: "OPEN", labels: [{ name: "tampered" }], commits: [{ oid: HEAD_A }, { oid: HEAD_B }] })]
          : [0, ""]
    })
    const tamperEv = mutatedRes.appended.find((e) => e.event === "gate_tampered")
    expect(tamperEv).toBeDefined()
    expect((tamperEv?.data as any)?.reasons).toContain("head_changed")
    expect((tamperEv?.data as any)?.reasons).toContain("labels_mutated")
    expect(mutatedRes.actions.some((a) => a.kind === "gh_merge")).toBe(false)

    // 3. Missing before snapshot -> fails closed with gate_tampered (missing_before_snapshot)
    const jNoBefore = path.join(dir, "nobefore.jsonl")
    writeJsonl(jNoBefore, [
      { v: 1, ts: 100, event: "pr_opened", repo: REPO_OTHER, pr: 81, ticket: 81, head: HEAD_A, data: { base: "main" } },
      { v: 1, ts: 110, event: "gate_verdict", repo: REPO_OTHER, pr: 81, head: HEAD_A, kind: "gate", model: "claude-opus-5-5", thread: "thr-81", data: { reply: passReply, base: "main" } }
    ])
    const noBeforeRes = await runTick({
      journalPath: jNoBefore,
      dryRun: false,
      now: 200,
      config: { runner: "t3", repos: {} },
      runners: { t3: adapter, acp: adapter },
      decisionsPath: path.join(dir, "dec-nb.json"),
      ownerBoardPath: path.join(dir, "own-nb.json"),
      gh: async (argv) => (argv[0] === "pr" && argv[1] === "view" ? [0, cleanSnapJson] : [0, ""])
    })
    const nbEv = noBeforeRes.appended.find((e) => e.event === "gate_tampered")
    expect(nbEv).toBeDefined()
    expect((nbEv?.data as any)?.reasons).toEqual(["missing_before_snapshot"])
    expect((nbEv?.data as any)?.verdict_void).toBe(true)
    expect(noBeforeRes.actions.some((a) => a.kind === "gh_merge")).toBe(false)

    // 4. Missing after snapshot (gh failure) -> fails closed with gate_tampered (missing_after_snapshot)
    const jNoAfter = path.join(dir, "noafter.jsonl")
    const att82 = `gate:${REPO_OTHER}#82:${HEAD_A}`
    writeJsonl(jNoAfter, [
      { v: 1, ts: 100, event: "pr_opened", repo: REPO_OTHER, pr: 82, ticket: 82, head: HEAD_A, data: { base: "main" } },
      { v: 1, ts: 105, event: "gate_queued", repo: REPO_OTHER, pr: 82, head: HEAD_A, kind: "gate", attempt: att82, data: { base: "main", before_snapshot: { repo: REPO_OTHER, pr: 82, head: HEAD_A, state: "OPEN", merged: false, labels: [], commitCount: 1 } } },
      { v: 1, ts: 110, event: "gate_verdict", repo: REPO_OTHER, pr: 82, head: HEAD_A, kind: "gate", attempt: att82, model: "claude-opus-5-5", thread: "thr-82", data: { reply: passReply, base: "main" } }
    ])
    const noAfterRes = await runTick({
      journalPath: jNoAfter,
      dryRun: false,
      now: 200,
      config: { runner: "t3", repos: {} },
      runners: { t3: adapter, acp: adapter },
      decisionsPath: path.join(dir, "dec-na.json"),
      ownerBoardPath: path.join(dir, "own-na.json"),
      gh: async () => [1, "gh network error"]
    })
    const naEv = noAfterRes.appended.find((e) => e.event === "gate_tampered")
    expect(naEv).toBeDefined()
    expect((naEv?.data as any)?.reasons).toEqual(["missing_after_snapshot"])
    expect(noAfterRes.actions.some((a) => a.kind === "gh_merge")).toBe(false)
  })

  test("self-healing capture: detects outside labels, drops green scenarios, persists & dedups red scenarios, RED -> GREEN on fix", async () => {
    const dir = makeTempDir()
    const passReply = `CHECK RECORD: ${HEAD_A} ok\nPROVIDES: PASS ${HEAD_A}\nCHECK: PASS ${HEAD_A}\nVERDICT: PASS`

    // 1. Non-outside events produce zero triggers; all 4 outside labels are detected
    const nonOutside = [
      { v: 1, ts: 10, event: "pr_opened", repo: REPO_OTHER, pr: 1, head: HEAD_A, data: { base: "main", title: "Normal feature" } },
      { v: 1, ts: 20, event: "gate_verdict", repo: REPO_OTHER, pr: 1, head: HEAD_A, kind: "gate", data: { reply: passReply } },
      { v: 1, ts: 25, event: "main_checked", repo: REPO_OTHER, pr: 1, head: HEAD_A, data: { ok: false, state: "red" } }, // unmerged PR
      { v: 1, ts: 30, event: "verify_fix_result", repo: REPO_OTHER, pr: 1, data: { status: "FIXED" } }
    ]
    expect(detectOutsideFailureTriggers(nonOutside)).toHaveLength(0)

    const allFourOutside = [
      { v: 1, ts: 10, event: "merged", repo: REPO_OTHER, pr: 2, head: HEAD_A, ticket: 2, data: { base: "main" } },
      { v: 1, ts: 20, event: "auto_revert", repo: REPO_OTHER, pr: 2, head: HEAD_A, data: { reverted_pr: 2, reason: "broke prod" } },
      { v: 1, ts: 30, event: "gate_finding_label", repo: REPO_OTHER, pr: 3, head: HEAD_A, data: { finding_index: 0, mode: "false_positive", by: "shyam" } },
      { v: 1, ts: 40, event: "main_checked", repo: REPO_OTHER, pr: 2, head: HEAD_A, data: { ok: false, state: "red" } },
      { v: 1, ts: 50, event: "property_violated", repo: REPO_OTHER, pr: 4, head: HEAD_A, ticket: 4, data: { property: "S1", signature: "merged_without_gate_pass", witness: [] } }
    ]
    expect(detectOutsideFailureTriggers(allFourOutside).map((t) => t.kind)).toEqual([
      "auto_revert",
      "human_override",
      "post_merge_break",
      "property_violated"
    ])

    // 2. Green-on-main scenario is dropped without persisting or opening a ticket
    const greenScenariosDir = path.join(dir, "scenarios-green")
    let greenTickets = 0
    const greenEvents = [
      { v: 1, ts: 100, event: "ticket_opened", repo: REPO_OTHER, ticket: 90, data: { key: "AA-90" } },
      { v: 1, ts: 110, event: "pr_opened", repo: REPO_OTHER, pr: 90, ticket: 90, head: HEAD_A, data: { base: "main" } },
      { v: 1, ts: 120, event: "gate_verdict", repo: REPO_OTHER, pr: 90, head: HEAD_A, kind: "gate", model: "claude-opus-5-5", thread: "thr-90", data: { reply: passReply, base: "main" } },
      { v: 1, ts: 125, event: "main_checked", repo: REPO_OTHER, pr: 90, head: HEAD_A, data: { ok: false, state: "red" } }, // already held on origin/main
      { v: 1, ts: 130, event: "merged", repo: REPO_OTHER, pr: 90, ticket: 90, head: HEAD_A, data: { base: "main" } },
      { v: 1, ts: 140, event: "auto_revert", repo: REPO_OTHER, pr: 90, ticket: 90, head: HEAD_A, data: { reverted_pr: 90 } }
    ]
    const greenRes = await runSelfHealingCapture(greenEvents, {
      scenariosDir: greenScenariosDir,
      silent: true,
      openTicketFn: async () => {
        greenTickets += 1
        return { ok: true, ticketNumber: 999 }
      }
    })
    expect(greenRes.captured).toHaveLength(0)
    expect(greenRes.droppedGreen).toHaveLength(1)
    expect(greenTickets).toBe(0)
    expect(existsSync(greenScenariosDir)).toBe(false)

    // 3. Red-on-main scenario captured via runTick, persisted, deduplicated, and turns RED -> GREEN with fix
    const jHeal = path.join(dir, "heal.jsonl")
    const redScenariosDir = path.join(dir, "scenarios-red")
    const openedTickets: Array<{ title: string; body: string }> = []
    writeJsonl(jHeal, [
      { v: 1, ts: 100, event: "ticket_opened", repo: REPO_OTHER, ticket: 95, data: { key: "AA-95" } },
      { v: 1, ts: 110, event: "pr_opened", repo: REPO_OTHER, pr: 95, ticket: 95, head: HEAD_A, data: { base: "main" } },
      { v: 1, ts: 120, event: "gate_verdict", repo: REPO_OTHER, pr: 95, head: HEAD_A, kind: "gate", model: "claude-opus-5-5", thread: "thr-95", data: { reply: passReply, base: "main" } },
      { v: 1, ts: 130, event: "merged", repo: REPO_OTHER, pr: 95, ticket: 95, head: HEAD_A, data: { base: "main" } },
      { v: 1, ts: 140, event: "auto_revert", repo: REPO_OTHER, pr: 95, ticket: 95, head: HEAD_A, data: { reverted_pr: 95, reason: "broken_on_main" } }
    ])

    const tick1 = await runTick({
      journalPath: jHeal,
      dryRun: false,
      now: 200,
      decisionsPath: path.join(dir, "dec-heal.json"),
      ownerBoardPath: path.join(dir, "own-heal.json"),
      scenariosDir: redScenariosDir,
      extraState: { run_self_heal: true },
      openTicketFn: async (input) => {
        openedTickets.push({ title: input.title, body: input.body })
        return { ok: true, ticketNumber: 777, url: "https://github.com/shyamsivakumar/mac-ops/issues/777" }
      }
    })
    expect(openedTickets).toHaveLength(1)
    const fixEv = tick1.appended.find((e) => e.event === "fix_ticket_opened")
    expect(fixEv).toBeDefined()
    expect((fixEv?.data as any)?.ticket_number).toBe(777)
    expect((fixEv?.data as any)?.trigger).toBe("auto_revert")
    const scenarioDirs = readdirSync(redScenariosDir)
    expect(scenarioDirs).toHaveLength(1)
    const scenarioPath = path.join(redScenariosDir, scenarioDirs[0]!)
    expect(existsSync(path.join(scenarioPath, "journal.jsonl"))).toBe(true)
    expect(existsSync(path.join(scenarioPath, "expect.json"))).toBe(true)
    expect(openedTickets[0]!.body).toContain(scenarioPath)

    // Second tick deduplicates against emitted fix_ticket_opened -> still 1 ticket total
    const tick2 = await runTick({
      journalPath: jHeal,
      dryRun: false,
      now: 210,
      decisionsPath: path.join(dir, "dec-heal.json"),
      ownerBoardPath: path.join(dir, "own-heal.json"),
      scenariosDir: redScenariosDir,
      extraState: { run_self_heal: true },
      openTicketFn: async (input) => {
        openedTickets.push({ title: input.title, body: input.body })
        return { ok: true, ticketNumber: 778 }
      }
    })
    expect(openedTickets).toHaveLength(1)
    expect(tick2.appended.some((e) => e.event === "fix_ticket_opened")).toBe(false)

    // verifyReplayScenario is RED before fix, and GREEN after decider fix
    const redCheck = await verifyReplayScenario(scenarioPath)
    expect(redCheck.ok).toBe(false)
    expect(redCheck.detail).toContain("violated must_not land=merge")

    const greenCheck = await verifyReplayScenario(scenarioPath, {
      landDecide: (evs, r, p, o) => {
        const baseDec = land.decide(evs, r, p, o)
        return baseDec.action === "merge" ? { ...baseDec, action: "hold", reason: "fixed_hold" } : baseDec
      }
    })
    expect(greenCheck.ok).toBe(true)
  })

  test("resolveDefaultScenariosDir defaults under ~/.local/state/coordinator/selfheal-pending and honors COORD_SELFHEAL_DIR", () => {
    const dir = makeTempDir()
    const prev = process.env.COORD_SELFHEAL_DIR
    delete process.env.COORD_SELFHEAL_DIR
    try {
      const def = resolveDefaultScenariosDir()
      expect(def).toBe(path.join(os.homedir(), ".local", "state", "coordinator", "selfheal-pending"))
      expect(def).not.toBe("/replay/scenarios")
      expect(def).not.toContain(path.join("coordinator", "replay", "scenarios"))

      process.env.COORD_SELFHEAL_DIR = dir
      expect(resolveDefaultScenariosDir()).toBe(dir)
    } finally {
      if (prev === undefined) delete process.env.COORD_SELFHEAL_DIR
      else process.env.COORD_SELFHEAL_DIR = prev
    }
  })

  test("runSelfHealingCapture drops empty-slice auto_revert triggers without opening bogus tickets", async () => {
    const dir = makeTempDir()
    const opened: Array<string> = []
    const emptyRevertEvents = [
      { v: 1, ts: 200, event: "auto_revert", repo: REPO_MO, pr: 2167, head: null, data: { reverted_pr: 2167, reason: "orphan" } }
    ]
    const res = await runSelfHealingCapture(emptyRevertEvents, {
      scenariosDir: dir,
      silent: true,
      openTicketFn: async (input) => {
        opened.push(input.title)
        return { ok: true, ticketNumber: 999 }
      }
    })
    expect(opened).toHaveLength(0)
    expect(res.captured).toHaveLength(0)
    expect(res.droppedGreen).toHaveLength(1)
    expect(res.droppedGreen[0]?.detail).toBe("empty_slice")
    expect(readdirSync(dir)).toHaveLength(0)
  })
})
