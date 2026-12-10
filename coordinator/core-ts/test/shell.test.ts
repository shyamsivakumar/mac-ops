import { afterEach, describe, expect, test } from "bun:test"
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import { Cause, Effect, Exit, Fiber, Schema } from "effect"
import { runCli } from "../src/cli"
import { answer as answerDecision, enqueue as enqueueDecision, pending as pendingDecisions } from "../src/decision_queue"
import { JournalEventSchema } from "../src/events.generated"
import { readJournal } from "../src/journal"
import { formatStatusLine, summarizeStatus } from "../src/status_line"
import {
  ActivityFailedError,
  ActivityTimeoutError,
  AdapterError,
  DEFAULT_MAX_IN_FLIGHT,
  formatActivityId,
  makeFakeAdapters,
  planActivitiesFromJournal,
  runShell,
  runShellActivity,
  type PlannedActivity
} from "../src/shell"

const coreTsRoot = path.resolve(import.meta.dir, "..")
const repoRoot = path.resolve(coreTsRoot, "../..")
const gatePassFlipJournal = path.join(
  repoRoot,
  "coordinator",
  "replay",
  "scenarios",
  "gate-pass-flip",
  "journal.jsonl"
)
const livenessPropsJournal = path.join(
  repoRoot,
  "coordinator",
  "replay",
  "scenarios",
  "liveness-props",
  "journal.jsonl"
)

const tempDirs: Array<string> = []

const makeTempDir = (): string => {
  const dir = mkdtempSync(path.join(os.tmpdir(), "coord-shell-test-"))
  tempDirs.push(dir)
  return dir
}

afterEach(() => {
  while (tempDirs.length > 0) {
    const dir = tempDirs.pop()
    if (dir) {
      rmSync(dir, { recursive: true, force: true })
    }
  }
})

const makePlanned = (
  kind: "gate" | "fix" | "build" | "land",
  pr: number,
  head = "a".repeat(40),
  attempt = 1
): PlannedActivity => ({
  id: formatActivityId(kind, "shyamsivakumar/mac-ops", pr, head, attempt),
  kind,
  payload: {
    kind,
    repo: "shyamsivakumar/mac-ops",
    pr,
    ticket: pr,
    head,
    base: "main",
    attemptNumber: attempt,
    model: kind === "land" ? null : "claude-opus-5-5",
    source: "decider",
    actionDetail: kind === "land" ? "merge" : kind,
    brief: kind === "fix" ? "Fix findings" : null
  }
})

const goldenReplayDb: Record<string, unknown> = JSON.parse(
  require("node:fs").readFileSync(
    path.join(coreTsRoot, "test", "fixtures", "replay-scenarios-golden.json"),
    "utf8"
  )
)

const runPyReplay = (journalPath: string, mutate: string | null = null): unknown => {
  const scenarioName = path.basename(path.dirname(journalPath))
  const key = mutate ? `${scenarioName}-mutated` : scenarioName
  if (!(key in goldenReplayDb)) throw new Error(`Missing golden replay fixture for ${key}`)
  return goldenReplayDb[key]
}

describe("Effect-TS activity shell (src/shell.ts)", () => {
  test("enforces bounded concurrency <= 8 across 24 mixed gate/fix activities", async () => {
    const activities: Array<PlannedActivity> = Array.from({ length: 24 }, (_, i) =>
      makePlanned(i % 2 === 0 ? "gate" : "fix", 3100 + i)
    )
    const fake = makeFakeAdapters({ delayMs: 15 })

    const res = await Effect.runPromise(
      runShell(activities, fake.adapters, { dryRun: true, maxInFlight: 20 })
    )

    expect(res.concurrency.maxInFlight).toBe(DEFAULT_MAX_IN_FLIGHT)
    expect(res.concurrency.peakInFlight).toBeLessThanOrEqual(8)
    expect(res.concurrency.peakInFlight).toBeGreaterThanOrEqual(2)
    expect(res.concurrency.total).toBe(24)
    expect(res.concurrency.succeeded).toBe(24)
    expect(res.concurrency.failed).toBe(0)
    expect(res.events.length).toBe(24 * 4)
  })

  test("per-activity-kind timeout config times out hung gate while fast fix succeeds", async () => {
    const hungGate = makePlanned("gate", 4001)
    const fastFix = makePlanned("fix", 4002)
    const fake = makeFakeAdapters({ hangIds: [hungGate.id] })

    const res = await Effect.runPromise(
      runShell([hungGate, fastFix], fake.adapters, {
        dryRun: true,
        configOverrides: {
          gate: { timeoutMs: 30, retries: 0 },
          fix: { timeoutMs: 2000, retries: 0 }
        }
      })
    )

    expect(res.concurrency.succeeded).toBe(1)
    expect(res.concurrency.failed).toBe(1)

    const gateRec = res.executed.find((e) => e.activityId === hungGate.id)
    const fixRec = res.executed.find((e) => e.activityId === fastFix.id)
    expect(gateRec?.outcome).toBe("timed_out")
    expect(gateRec?.errorTag).toBe("ActivityTimeoutError")
    expect(fixRec?.outcome).toBe("ok")
    expect(fake.cancelledIds).toContain(hungGate.id)

    const endedGate = fake.emitted.find(
      (ev) => ev.event === "activity_ended" && ev.attempt === hungGate.id
    )
    expect(endedGate?.data?.outcome).toBe("timed_out")
  })

  test("retries transient adapter failures and surfaces ActivityFailedError when exhausted", async () => {
    const recovering = makePlanned("fix", 4010)
    const failing = makePlanned("gate", 4011)
    const fake = makeFakeAdapters({
      failAttemptsById: {
        [recovering.id]: 2,
        [failing.id]: 5
      }
    })

    const okRec = await Effect.runPromise(
      runShellActivity(recovering, fake.adapters, {
        dryRun: true,
        configOverrides: { fix: { timeoutMs: 1000, retries: 2, retryDelayMs: 5 } }
      })
    )
    expect(okRec.outcome).toBe("ok")
    expect(okRec.attempts).toBe(3)

    const exit = await Effect.runPromiseExit(
      runShellActivity(failing, fake.adapters, {
        dryRun: true,
        configOverrides: { gate: { timeoutMs: 1000, retries: 1, retryDelayMs: 5 } }
      })
    )
    expect(Exit.isFailure(exit)).toBe(true)
    if (Exit.isFailure(exit)) {
      const err = Cause.squash(exit.cause)
      expect(err).toBeInstanceOf(ActivityFailedError)
      if (err instanceof ActivityFailedError) {
        expect(err.attempts).toBe(2)
        expect(err.cause).toBeInstanceOf(AdapterError)
      }
    }

    const failEnded = fake.emitted.find(
      (ev) => ev.event === "activity_ended" && ev.attempt === failing.id
    )
    expect(failEnded?.data?.outcome).toBe("failed")
  })

  test("fiber interruption cancels adapter cleanly and writes activity_ended interrupted", async () => {
    const hung = makePlanned("build", 4020)
    const fake = makeFakeAdapters({ hangIds: [hung.id] })

    const exit = await Effect.runPromise(
      Effect.gen(function*() {
        const fiber = yield* Effect.forkChild(
          runShellActivity(hung, fake.adapters, {
            dryRun: true,
            configOverrides: { build: { timeoutMs: 5000, retries: 0 } }
          })
        )
        yield* Effect.sleep("20 millis")
        yield* Fiber.interrupt(fiber)
        return yield* Fiber.await(fiber)
      })
    )

    expect(Exit.isFailure(exit)).toBe(true)
    if (Exit.isFailure(exit)) {
      expect(Exit.hasInterrupts(exit)).toBe(true)
    }
    expect(fake.cancelledIds).toEqual([hung.id])

    const ended = fake.emitted.find(
      (ev) => ev.event === "activity_ended" && ev.attempt === hung.id
    )
    expect(ended?.data?.outcome).toBe("interrupted")
  })

  test("deterministic fake-adapter replay produces repeatable schema-valid event sequences", async () => {
    const head = "c".repeat(40)
    const rows = [
      {
        ts: 1765236000,
        event: "activity_ended",
        repo: "shyamsivakumar/mac-ops",
        pr: 500,
        head,
        kind: "gate",
        attempt: formatActivityId("gate", "shyamsivakumar/mac-ops", 500, head, 1),
        data: { outcome: "timed_out" }
      },
      {
        ts: 1765236010,
        event: "action_planned",
        repo: "shyamsivakumar/mac-ops",
        pr: 500,
        ticket: 500,
        head,
        kind: "gate",
        data: { base: "main", action: "gate_retry" }
      },
      {
        ts: 1765236020,
        event: "action_planned",
        repo: "shyamsivakumar/mac-ops",
        pr: 501,
        ticket: 501,
        head,
        kind: "fix",
        data: { base: "main", brief: "Fix bug" }
      }
    ]

    const plan = planActivitiesFromJournal(rows)
    expect(plan.activities.map((a) => a.id)).toEqual([
      formatActivityId("gate", "shyamsivakumar/mac-ops", 500, head, 2),
      formatActivityId("fix", "shyamsivakumar/mac-ops", 501, head, 1)
    ])

    const fake1 = makeFakeAdapters({ dryRun: true })
    const fake2 = makeFakeAdapters({ dryRun: true })
    const run1 = await Effect.runPromise(
      runShell(plan.activities, fake1.adapters, { dryRun: true, baseTs: plan.baseTs })
    )
    const run2 = await Effect.runPromise(
      runShell(plan.activities, fake2.adapters, { dryRun: true, baseTs: plan.baseTs })
    )

    expect(JSON.stringify(run1.events)).toBe(JSON.stringify(run2.events))
    expect(JSON.stringify(run1.executed)).toBe(JSON.stringify(run2.executed))

    const decodeEvent = Schema.decodeUnknownSync(JournalEventSchema)
    for (const ev of run1.events) {
      expect(() => decodeEvent(ev)).not.toThrow()
    }
    expect(run1.events.map((e) => e.event)).toEqual([
      "activity_scheduled",
      "activity_started",
      "activity_scheduled",
      "activity_started",
      "activity_heartbeat",
      "activity_ended",
      "activity_heartbeat",
      "activity_ended"
    ])
    for (const act of plan.activities) {
      expect(
        run1.events.filter((e) => e.attempt === act.id).map((e) => e.event)
      ).toEqual([
        "activity_scheduled",
        "activity_started",
        "activity_heartbeat",
        "activity_ended"
      ])
    }
  })
})

describe("CLI replay, decide, and shell --dry-run integration", () => {
  test("coord replay matches coordinator/v2/replay.py across parity replay scenarios", async () => {
    const scenariosDir = path.join(repoRoot, "coordinator", "replay", "scenarios")
    const parityScenarioNames = [
      "dead-thread-holds-slot",
      "gate-pass-flip",
      "liveness-props",
      "request-id-reuse",
      "scope-prose-misread"
    ]

    for (const name of parityScenarioNames) {
      const jPath = path.join(scenariosDir, name, "journal.jsonl")
      const cliOut = await Effect.runPromise(runCli(["replay", jPath, "--json"]))
      expect(cliOut.code).toBe(0)
      const tsJson = JSON.parse(cliOut.stdout ?? "")
      const pyJson = runPyReplay(jPath)
      expect(tsJson).toEqual(pyJson)
    }

    const load313Out = await Effect.runPromise(
      runCli(["replay", path.join(scenariosDir, "load-313", "journal.jsonl"), "--json"])
    )
    expect(load313Out.code).toBe(0)
    const load313Json = JSON.parse(load313Out.stdout ?? "") as {
      pr_decisions: Record<string, { gate: string; fix: string; land: string; land_reason: string }>
      open_prs: Array<string>
      unknown_count: number
      unreadable: number
    }
    expect(load313Json.open_prs).toEqual(["shyamsivakumar/mac-ops#2251"])
    expect(load313Json.unknown_count).toBe(0)
    expect(load313Json.unreadable).toBe(0)

    const mutated = await Effect.runPromise(
      runCli(["replay", gatePassFlipJournal, "--mutate", "gate-pass-flip", "--json"])
    )
    expect(mutated.code).toBe(0)
    expect(JSON.parse(mutated.stdout ?? "")).toEqual(
      runPyReplay(gatePassFlipJournal, "gate-pass-flip")
    )
  })

  test("coord decide runs gate, land, fix, claims, and route over journals", async () => {
    const gateRes = await Effect.runPromise(
      runCli(["decide", "--module", "gate", "--journal", gatePassFlipJournal, "--json"])
    )
    expect(gateRes.code).toBe(0)
    const gateJson = JSON.parse(gateRes.stdout ?? "") as { verdict: string; threads: Array<string> }
    expect(gateJson.verdict).toBe("PASS")
    expect(gateJson.threads).toEqual(["gate-s2-thread-1"])

    const landRes = await Effect.runPromise(
      runCli(["decide", "--module", "land", "--journal", gatePassFlipJournal, "--json"])
    )
    expect(landRes.code).toBe(0)
    const landJson = JSON.parse(landRes.stdout ?? "") as { action: string; reason: string }
    expect(landJson.action).toBe("merge")
    expect(landJson.reason).toBe("gate_pass")

    const fixRes = await Effect.runPromise(
      runCli([
        "decide",
        "--module",
        "fix",
        "--journal",
        livenessPropsJournal,
        "--repo",
        "shyamsivakumar/mac-ops",
        "--pr",
        "3005",
        "--json"
      ])
    )
    expect(fixRes.code).toBe(0)
    const fixJson = JSON.parse(fixRes.stdout ?? "") as { action: string }
    expect(fixJson.action).toBe("send-fix")

    const dir = makeTempDir()
    const richJournal = path.join(dir, "events-decide.jsonl")
    writeFileSync(
      richJournal,
      [
        JSON.stringify({
          ts: 100,
          event: "claim",
          repo: "shyamsivakumar/mac-ops",
          ticket: 77,
          data: {
            claim_id: "c-77",
            action: "acquire",
            owner: "ticket:shyamsivakumar/mac-ops#77:a1",
            files: ["coordinator/core-ts/src/shell.ts"],
            expires_at: 9999999999
          }
        }),
        JSON.stringify({
          ts: 110,
          event: "provider_blocked",
          data: { provider: "antigravity:gemini-4-neon", seconds: 600, reason: "quota" }
        })
      ].join("\n") + "\n",
      "utf8"
    )

    const claimsRes = await Effect.runPromise(
      runCli(["decide", "--module", "claims", "--journal", richJournal, "--json"])
    )
    expect(claimsRes.code).toBe(0)
    const claimsJson = JSON.parse(claimsRes.stdout ?? "") as { live: Array<{ claim_id: string }> }
    expect(claimsJson.live.map((c) => c.claim_id)).toEqual(["c-77"])

    const routeRes = await Effect.runPromise(
      runCli(["decide", "--module", "route", "--journal", richJournal, "--json"])
    )
    expect(routeRes.code).toBe(0)
    const routeJson = JSON.parse(routeRes.stdout ?? "") as { entry_id: string; list_name: string }
    expect(routeJson.list_name).toBe("build")
    expect(typeof routeJson.entry_id).toBe("string")
  })

  test("coord shell --dry-run runs over gate-pass-flip without mutating journal and enforces guardrails", async () => {
    const beforeBytes = readFileSync(gatePassFlipJournal, "utf8")

    const shellRes = await Effect.runPromise(
      runCli(["shell", "--dry-run", "--journal", gatePassFlipJournal, "--json"])
    )
    expect(shellRes.code).toBe(0)
    const payload = JSON.parse(shellRes.stdout ?? "") as {
      dry_run: boolean
      source: string
      planned: Array<{ kind: string; pr: number | null }>
      executed: Array<{ outcome: string }>
      events: Array<{ event: string }>
      concurrency: { max_in_flight: number; peak_in_flight: number; succeeded: number; failed: number }
    }

    expect(payload.dry_run).toBe(true)
    expect(payload.source).toBe("journal")
    expect(payload.planned.length).toBe(1)
    expect(payload.planned[0]?.kind).toBe("land")
    expect(payload.planned[0]?.pr).toBe(2196)
    expect(payload.executed[0]?.outcome).toBe("ok")
    expect(payload.events.map((e) => e.event)).toEqual([
      "activity_scheduled",
      "activity_started",
      "activity_heartbeat",
      "activity_ended"
    ])
    expect(payload.concurrency.max_in_flight).toBe(8)
    expect(payload.concurrency.peak_in_flight).toBeLessThanOrEqual(8)
    expect(payload.concurrency.succeeded).toBe(1)
    expect(payload.concurrency.failed).toBe(0)

    expect(readFileSync(gatePassFlipJournal, "utf8")).toBe(beforeBytes)

    const noDryRun = await Effect.runPromise(runCli(["shell"]))
    expect(noDryRun.code).toBe(1)

    const missingReplay = await Effect.runPromise(
      runCli(["replay", path.join(makeTempDir(), "missing.jsonl")])
    )
    expect(missingReplay.code).toBe(1)
    expect(missingReplay.stderr?.trim().split("\n")).toHaveLength(1)
  })

  test("compiled binary supports replay, decide, and shell --dry-run", () => {
    const bin = path.join(coreTsRoot, "dist", "coord")
    const build = Bun.spawnSync(["bun", "build", "--compile", "src/cli.ts", "--outfile", "dist/coord"], {
      cwd: coreTsRoot,
      stdout: "pipe",
      stderr: "pipe"
    })
    expect(build.exitCode).toBe(0)

    const replayProc = Bun.spawnSync([bin, "replay", gatePassFlipJournal, "--json"], {
      stdout: "pipe",
      stderr: "pipe"
    })
    expect(replayProc.exitCode).toBe(0)
    expect(JSON.parse(new TextDecoder().decode(replayProc.stdout))).toEqual(
      runPyReplay(gatePassFlipJournal)
    )

    const decideProc = Bun.spawnSync(
      [bin, "decide", "--module", "gate", "--journal", gatePassFlipJournal, "--json"],
      { stdout: "pipe", stderr: "pipe" }
    )
    expect(decideProc.exitCode).toBe(0)
    expect((JSON.parse(new TextDecoder().decode(decideProc.stdout)) as { verdict: string }).verdict).toBe("PASS")

    const shellProc = Bun.spawnSync(
      [bin, "shell", "--dry-run", "--journal", gatePassFlipJournal, "--json"],
      { stdout: "pipe", stderr: "pipe" }
    )
    expect(shellProc.exitCode).toBe(0)
    const shellOut = JSON.parse(new TextDecoder().decode(shellProc.stdout)) as {
      dry_run: boolean
      concurrency: { max_in_flight: number; peak_in_flight: number }
    }
    expect(shellOut.dry_run).toBe(true)
    expect(shellOut.concurrency.max_in_flight).toBe(8)
    expect(shellOut.concurrency.peak_in_flight).toBeLessThanOrEqual(8)
  })
})

describe("status_line, decision_queue, and coord learn CLI", () => {
  test("summarizeStatus and coord status-line --json match status_line.py semantics", async () => {
    const dir = makeTempDir()
    const jdir = path.join(dir, "journal")
    const blockedPath = path.join(dir, "providers-blocked.json")
    const decisionsPath = path.join(dir, "decisions.json")
    const now = 1765236000

    const journalRows = [
      JSON.stringify({ ts: now - 100, event: "merged", repo: "shyamsivakumar/mac-ops", pr: 1 }),
      JSON.stringify({ ts: now - 90000, event: "merged", repo: "shyamsivakumar/mac-ops", pr: 2 }),
      JSON.stringify({ ts: now - 200, event: "gate_queued", repo: "shyamsivakumar/mac-ops", pr: 10 }),
      JSON.stringify({ ts: now - 150, event: "gate_verdict", repo: "shyamsivakumar/mac-ops", pr: 10, data: { verdict: "PASS" } }),
      JSON.stringify({ ts: now - 140, event: "gate_queued", repo: "shyamsivakumar/mac-ops", pr: 11 }),
      JSON.stringify({ ts: now - 130, event: "gate_verdict", repo: "shyamsivakumar/mac-ops", pr: 11, data: { verdict: "FAIL" } }),
      JSON.stringify({ ts: now - 120, event: "round_cap", repo: "shyamsivakumar/mac-ops", pr: 12 }),
      JSON.stringify({ ts: now - 120, event: "round_cap", repo: "shyamsivakumar/mac-ops", pr: 13 }),
      JSON.stringify({ ts: now - 100, event: "round_cap_extended", repo: "shyamsivakumar/mac-ops", pr: 13 }),
      JSON.stringify({ ts: now - 7500, event: "attempt_started", attempt: "att-stalled" }),
      JSON.stringify({ ts: now - 600, event: "attempt_started", attempt: "att-fresh" }),
      JSON.stringify({ ts: now - 8000, event: "attempt_started", attempt: "att-done" }),
      JSON.stringify({ ts: now - 7900, event: "attempt_ended", attempt: "att-done" }),
      JSON.stringify({ ts: now - 100, event: "provider_blocked", data: { provider: "p1", expires_at: now + 600 } }),
      JSON.stringify({ ts: now - 100, event: "provider_blocked", data: { provider: "p2", expires_at: now + 600 } }),
      "{not-valid-json",
    ]
    mkdirSync(jdir, { recursive: true })
    writeFileSync(path.join(jdir, "events-2025-12.jsonl"), `${journalRows.join("\n")}\n`, "utf8")
    writeFileSync(
      blockedPath,
      JSON.stringify({ blocked: { p2: { expires_at: now - 10 }, p3: { expires_at: now + 1200 } } }),
      "utf8"
    )
    writeFileSync(
      decisionsPath,
      JSON.stringify({
        items: [
          { id: "c-done", status: "answered", created_at: now - 10000 },
          { id: "c-open", status: "open", created_at: now - 95 * 60 },
        ],
      }),
      "utf8"
    )

    const snap = summarizeStatus({ journalDir: jdir, blockedFile: blockedPath, decisionsFile: decisionsPath, now })
    expect(snap).toEqual({
      merges: 1,
      open_prs_at_gate: 1,
      round_cap_prs: 1,
      stalled_attempts: 1,
      blocked_providers: 2,
      unreadable_lines: 1,
      oldest_waiting_on_shyam: { id: "c-open", age_minutes: 95 },
    })
    expect(formatStatusLine(snap)).toBe(
      "merges=1 gate=1 round_cap=1 stalled=1 blocked=2 waiting_shyam=c-open(1h35m) unreadable=1"
    )

    const cliJson = await Effect.runPromise(
      runCli([
        "status-line",
        "--journal-dir", jdir,
        "--blocked-file", blockedPath,
        "--decisions-file", decisionsPath,
        "--now", String(now),
        "--json",
      ])
    )
    expect(cliJson.code).toBe(0)
    expect(JSON.parse(cliJson.stdout ?? "")).toEqual(snap)

    const badCli = await Effect.runPromise(runCli(["status-line", "--hours", "-1"]))
    expect(badCli.code).toBe(1)
  })

  test("decision_queue enqueue, duplicate, answer, and CLI decision-queue enqueue --json", async () => {
    const dir = makeTempDir()
    const queuePath = path.join(dir, "decision-queue.json")
    const jdir = path.join(dir, "journal")
    const now = 1765236000

    await expect(
      enqueueDecision(
        { subject: "bad-cat", category: "ordinary", default: "hold", deadline: now + 600 },
        { queuePath, journalDir: jdir, now }
      )
    ).rejects.toThrow(/irreversible category/)

    const enq1 = await enqueueDecision(
      {
        subject: "hold-pr-1",
        category: "merge_holds",
        title: "Merge PR #1?",
        default: "hold",
        deadline: now + 3600,
        options: ["merge", "hold"],
      },
      { queuePath, journalDir: jdir, now }
    )
    expect(enq1.status).toBe("queued")
    expect(enq1.item.category).toBe("merge_hold")

    const dup = await enqueueDecision(
      {
        subject: "hold-pr-1",
        category: "merge_hold",
        default: "hold",
        deadline: now + 3600,
      },
      { queuePath, journalDir: jdir, now: now + 10 }
    )
    expect(dup.status).toBe("duplicate")
    expect(Object.keys(pendingDecisions({ queuePath, journalDir: jdir }))).toEqual(["hold-pr-1"])

    expect(await answerDecision("hold-pr-1", "invalid-opt", { queuePath, journalDir: jdir, now: now + 20 })).toBeNull()
    expect(await answerDecision("hold-pr-1", "merge", { queuePath, journalDir: jdir, now: now + 4000 })).toBeNull()

    const ans = await answerDecision("hold-pr-1", "merge", { queuePath, journalDir: jdir, now: now + 30 })
    expect(ans?.subject).toBe("hold-pr-1")
    expect(ans?.answer).toBe("merge")
    expect(ans?.by).toBe("shyam")
    expect(pendingDecisions({ queuePath, journalDir: jdir })).toEqual({})

    const cliItem = {
      subject: "cli-spend-1",
      category: "spend",
      title: "Approve $10 spend?",
      default: "deny",
      deadline: "2027-01-01T00:00:00Z",
      options: ["approve", "deny"],
    }
    const cliEnq = await Effect.runPromise(
      runCli([
        "decision-queue",
        "enqueue",
        "--queue", queuePath,
        "--journal-dir", jdir,
        "--now", String(now + 40),
        "--json",
        JSON.stringify(cliItem),
      ])
    )
    expect(cliEnq.code).toBe(0)
    const cliPayload = JSON.parse(cliEnq.stdout ?? "") as { status: string; item: { subject: string; category: string } }
    expect(cliPayload.status).toBe("queued")
    expect(cliPayload.item.subject).toBe("cli-spend-1")
    expect(cliPayload.item.category).toBe("spend")

    const jres = await Effect.runPromise(readJournal(jdir))
    expect(jres.malformedCount).toBe(0)
    expect(jres.unknownCount).toBe(0)
    expect(jres.events.map((e) => e.event)).toEqual([
      "decision_queued",
      "decision",
      "decision_queue_cleared",
      "decision_queued",
    ])
  })

  test("coord learn --cases ... --json runs self-healing eval gate", async () => {
    const seedCases = path.join(coreTsRoot, "evals", "cases", "seed-cases.json")
    const out = await Effect.runPromise(runCli(["learn", "--cases", seedCases, "--json"]))
    expect(out.code).toBe(0)
    const payload = JSON.parse(out.stdout ?? "") as {
      total: number
      precision: number
      precisionGatePassed: boolean
      requiredFnCount: number
    }
    expect(payload.total).toBeGreaterThan(0)
    expect(payload.precisionGatePassed).toBe(true)
    expect(payload.requiredFnCount).toBe(0)
  })

  test("coord auth status/setup/login --dry-run exposes interactive harness auth flows", async () => {
    const statusOut = await Effect.runPromise(runCli(["auth", "status", "--json"]))
    expect(statusOut.code).toBe(0)
    const statusPayload = JSON.parse(statusOut.stdout ?? "") as {
      hostReady: boolean
      pfAnchorInstalled: boolean
      providers: Array<{ name: string; enabled: boolean; loginCommand: string | null }>
    }
    expect(typeof statusPayload.hostReady).toBe("boolean")
    expect(typeof statusPayload.pfAnchorInstalled).toBe("boolean")
    const byName = Object.fromEntries(statusPayload.providers.map((p) => [p.name, p]))
    expect(byName.claude?.enabled).toBe(true)
    expect(byName.claude?.loginCommand).toBe("coord auth claude")
    expect(byName.codex?.enabled).toBe(true)
    expect(byName.codex?.loginCommand).toBe("coord auth codex")
    expect(byName.cursor?.enabled).toBe(true)
    expect(byName.cursor?.loginCommand).toBe("coord auth cursor")
    expect(byName.antigravity?.enabled).toBe(false)

    const setupOut = await Effect.runPromise(runCli(["auth", "setup", "--dry-run", "--json"]))
    expect(setupOut.code).toBe(0)
    const setupPayload = JSON.parse(setupOut.stdout ?? "") as { dryRun: boolean; commands: Array<Array<string>> }
    expect(setupPayload.dryRun).toBe(true)
    expect(setupPayload.commands).toHaveLength(2)
    expect(setupPayload.commands[0]?.[0]).toBe("sudo")
    expect(setupPayload.commands[0]?.[1]).toContain("host-isolation-setup.sh")
    expect(setupPayload.commands[1]?.[1]).toContain("install-agent-builder-pf.sh")

    for (const [provider, binSuffix] of [
      ["claude", "/.local/bin/claude"],
      ["codex", "/.local/bin/codex"],
      ["cursor", "/.local/bin/cursor-agent"]
    ] as const) {
      const dry = await Effect.runPromise(runCli(["auth", provider, "--dry-run", "--json"]))
      expect(dry.code).toBe(0)
      const parsed = JSON.parse(dry.stdout ?? "") as { dryRun: boolean; provider: string; command: Array<string> }
      expect(parsed.dryRun).toBe(true)
      expect(parsed.provider).toBe(provider)
      expect(parsed.command.slice(0, 3)).toEqual(["sudo", "-iu", "agent-builder"])
      expect(parsed.command[3]).toContain(binSuffix)
    }

    const badOut = await Effect.runPromise(runCli(["auth", "unknown-provider"]))
    expect(badOut.code).toBe(1)
  })
})
