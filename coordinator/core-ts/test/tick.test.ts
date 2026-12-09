import { afterEach, describe, expect, test } from "bun:test"
import { existsSync, mkdtempSync, readFileSync, rmSync, utimesSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import * as start from "../src/start"
import type { T3Adapter } from "../src/shell"
import { runTick, workflowState } from "../src/tick"

const REPO_MO = "shyamsivakumar/mac-ops"
const REPO_OTHER = "shyamsivakumar/alpha-agent"
const HEAD_A = "a".repeat(40)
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
})
