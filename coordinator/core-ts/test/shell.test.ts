import { afterEach, describe, expect, test } from "bun:test"
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import { Cause, Effect, Exit, Fiber, Schema } from "effect"
import { runCli } from "../src/cli"
import { JournalEventSchema } from "../src/events.generated"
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

const runPyReplay = (journalPath: string, mutate: string | null = null): unknown => {
  const script = `
import json, sys
from pathlib import Path
from coordinator.v2 import replay

lines = Path(sys.argv[1]).read_text(encoding="utf-8").splitlines()
mut = sys.argv[2] if len(sys.argv) > 2 and sys.argv[2] else None
print(json.dumps(replay.replay_events(lines, mutate=mut)))
`
  const proc = Bun.spawnSync(["/usr/bin/python3", "-c", script, journalPath, mutate ?? ""], {
    cwd: repoRoot,
    env: { ...process.env, PYTHONPATH: repoRoot },
    stdout: "pipe",
    stderr: "pipe"
  })
  if (proc.exitCode !== 0) {
    throw new Error(`Python replay failed: ${new TextDecoder().decode(proc.stderr)}`)
  }
  return JSON.parse(new TextDecoder().decode(proc.stdout))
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
