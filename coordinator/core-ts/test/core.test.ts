import { afterEach, describe, expect, test } from "bun:test"
import { appendFileSync, existsSync, mkdtempSync, rmSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import { Cause, Effect, Exit } from "effect"
import { EVENT_FIELDS, EVENT_KINDS, JOURNAL_SCHEMA_VERSION } from "../src/events.generated"
import { appendEvent, readJournal } from "../src/journal"
import {
  ActivityFailedError,
  ActivityTimeoutError,
  runActivities,
  type Activity
} from "../src/runner"

const coreTsRoot = path.resolve(import.meta.dir, "..")
const repoRoot = path.resolve(coreTsRoot, "../..")
const tempDirs: Array<string> = []

const makeTempDir = (): string => {
  const dir = mkdtempSync(path.join(os.tmpdir(), "coord-core-test-"))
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

describe("events.generated schema parity", () => {
  test("matches coordinator/v2/journal.py --dump-registry with zero drift", () => {
    const journalPy = path.join(repoRoot, "coordinator", "v2", "journal.py")
    const proc = Bun.spawnSync(["/usr/bin/python3", journalPy, "--dump-registry"], {
      cwd: repoRoot,
      env: { ...process.env, PYTHONPATH: repoRoot },
      stdout: "pipe",
      stderr: "pipe"
    })
    expect(proc.exitCode).toBe(0)

    const registry = JSON.parse(new TextDecoder().decode(proc.stdout)) as {
      version: number
      events: Record<string, Array<string>>
    }
    const pythonKinds = Object.keys(registry.events).sort()

    expect<number>(JOURNAL_SCHEMA_VERSION).toBe(registry.version)
    expect<Array<string>>([...EVENT_KINDS]).toEqual(pythonKinds)
    for (const kind of EVENT_KINDS) {
      expect<Array<string>>([...EVENT_FIELDS[kind]]).toEqual(registry.events[kind] ?? [])
    }
  })
})

describe("journal reader & writer", () => {
  test("appendEvent and readJournal handle valid, malformed, and unknown event lines", async () => {
    const dir = makeTempDir()
    const journalFile = path.join(dir, "events-2026-12.jsonl")

    await Effect.runPromise(
      appendEvent(journalFile, {
        ts: 1700000001.5,
        event: "ticket_opened",
        repo: "org/repo",
        ticket: 42,
        actor: "core-ts"
      })
    )
    await Effect.runPromise(
      appendEvent(journalFile, {
        ts: 1700000002,
        event: "gate_verdict",
        repo: "org/repo",
        pr: 7,
        head: "deadbeef",
        data: { verdict: "PASS" }
      })
    )

    appendFileSync(journalFile, "{not valid json\n", "utf8")
    appendFileSync(journalFile, `${JSON.stringify({ ts: "bad", event: "tick" })}\n`, "utf8")
    appendFileSync(journalFile, `${JSON.stringify({ ts: 1700000003, event: "future_custom_event", data: { ok: true } })}\n`, "utf8")

    const result = await Effect.runPromise(readJournal(journalFile))
    expect(result.events).toHaveLength(2)
    expect(result.events[0]?.event).toBe("ticket_opened")
    expect(result.events[0]?.ticket).toBe(42)
    expect(result.events[1]?.event).toBe("gate_verdict")
    expect(result.events[1]?.pr).toBe(7)
    expect(result.malformedCount).toBe(2)
    expect(result.unknownCount).toBe(1)
    expect(result.unknownKinds).toEqual({ future_custom_event: 1 })
  })

  test("readJournal fails with JournalReadError on missing path", async () => {
    const missing = path.join(makeTempDir(), "does-not-exist.jsonl")
    const exit = await Effect.runPromiseExit(readJournal(missing))
    expect(Exit.isFailure(exit)).toBe(true)
    if (Exit.isFailure(exit)) {
      const err = Cause.squash(exit.cause)
      expect((err as { _tag?: string })._tag).toBe("JournalReadError")
    }
  })

  test("appendEvent fails with JournalValidationError on invalid event", async () => {
    const file = path.join(makeTempDir(), "events.jsonl")
    const exit = await Effect.runPromiseExit(
      appendEvent(file, { ts: Number.NaN, event: "tick" })
    )
    expect(Exit.isFailure(exit)).toBe(true)
    if (Exit.isFailure(exit)) {
      const err = Cause.squash(exit.cause)
      expect((err as { _tag?: string })._tag).toBe("JournalValidationError")
    }
  })
})

describe("bounded Effect activity runner", () => {
  test("enforces maxInFlight <= 8 across 20 concurrent tasks against fake T3 adapter", async () => {
    const activities: Array<Activity<{ threadId: string }>> = Array.from({ length: 20 }, (_, i) => ({
      id: `t3-${i}`,
      kind: "t3.dispatch",
      payload: { threadId: `T-${i}` }
    }))

    let inFlight = 0
    let maxInFlight = 0

    const results = await Effect.runPromise(
      runActivities(
        activities,
        {
          execute: async (activity) => {
            inFlight += 1
            if (inFlight > maxInFlight) {
              maxInFlight = inFlight
            }
            await Bun.sleep(15)
            inFlight -= 1
            return `ok:${activity.payload.threadId}`
          }
        },
        { concurrency: 8, timeoutMs: 2000, retries: 0 }
      )
    )

    expect(results).toHaveLength(20)
    expect(results[0]).toBe("ok:T-0")
    expect(results[19]).toBe("ok:T-19")
    expect(maxInFlight).toBeLessThanOrEqual(8)
    expect(maxInFlight).toBeGreaterThanOrEqual(2)
  })

  test("retries transient gh adapter failures and recovers", async () => {
    const attemptsById = new Map<string, number>()
    const activities: Array<Activity<{ pr: number }>> = [
      { id: "gh-1", kind: "gh.check", payload: { pr: 101 } }
    ]

    const results = await Effect.runPromise(
      runActivities(
        activities,
        {
          execute: async (activity) => {
            const count = (attemptsById.get(activity.id) ?? 0) + 1
            attemptsById.set(activity.id, count)
            if (count < 3) {
              throw new Error(`gh 502 transient failure #${count}`)
            }
            return { pr: activity.payload.pr, merged: true }
          }
        },
        { concurrency: 8, timeoutMs: 1000, retries: 2, retryDelayMs: 5 }
      )
    )

    expect(attemptsById.get("gh-1")).toBe(3)
    expect(results).toEqual([{ pr: 101, merged: true }])
  })

  test("fails with ActivityFailedError when retries are exhausted", async () => {
    const exit = await Effect.runPromiseExit(
      runActivities(
        [{ id: "gh-fail", kind: "gh.check", payload: { pr: 404 } }],
        {
          execute: async () => {
            throw new Error("gh rate limit")
          }
        },
        { concurrency: 8, timeoutMs: 1000, retries: 2, retryDelayMs: 5 }
      )
    )

    expect(Exit.isFailure(exit)).toBe(true)
    if (Exit.isFailure(exit)) {
      const err = Cause.squash(exit.cause)
      expect(err).toBeInstanceOf(ActivityFailedError)
      if (err instanceof ActivityFailedError) {
        expect(err.activityId).toBe("gh-fail")
        expect(err.attempts).toBe(3)
      }
    }
  })

  test("fails with ActivityTimeoutError and runs interruption cleanup when hung", async () => {
    let signalAborted = false
    let cancelledId: string | null = null

    const exit = await Effect.runPromiseExit(
      runActivities(
        [{ id: "t3-hang", kind: "t3.wait", payload: {} }],
        {
          execute: (activity, signal) =>
            new Promise((_resolve, reject) => {
              signal.addEventListener(
                "abort",
                () => {
                  signalAborted = true
                  reject(new Error(`aborted ${activity.id}`))
                },
                { once: true }
              )
            }),
          onCancel: (activity) => {
            cancelledId = activity.id
          }
        },
        { concurrency: 8, timeoutMs: 35, retries: 0 }
      )
    )

    expect(Exit.isFailure(exit)).toBe(true)
    if (Exit.isFailure(exit)) {
      const err = Cause.squash(exit.cause)
      expect(err).toBeInstanceOf(ActivityTimeoutError)
      if (err instanceof ActivityTimeoutError) {
        expect(err.activityId).toBe("t3-hang")
        expect(err.timeoutMs).toBe(35)
      }
    }
    expect(signalAborted).toBe(true)
    expect<string | null>(cancelledId).toBe("t3-hang")
  })
})

describe("compiled ./dist/coord binary smoke test", () => {
  const binaryPath = path.join(coreTsRoot, "dist", "coord")

  const ensureBinary = (): string => {
    if (!existsSync(binaryPath)) {
      const build = Bun.spawnSync(["bun", "build", "--compile", "src/cli.ts", "--outfile", "dist/coord"], {
        cwd: coreTsRoot,
        stdout: "pipe",
        stderr: "pipe"
      })
      expect(build.exitCode).toBe(0)
    }
    return binaryPath
  }

  test("version, journal validate, status, and read-only guard", () => {
    const bin = ensureBinary()

    const ver = Bun.spawnSync([bin, "version"], { stdout: "pipe", stderr: "pipe" })
    expect(ver.exitCode).toBe(0)
    expect(new TextDecoder().decode(ver.stdout)).toContain("coord 0.1.0")

    const dir = makeTempDir()
    const validFile = path.join(dir, "events-valid.jsonl")
    writeFileSync(
      validFile,
      [
        JSON.stringify({ ts: 100, event: "tick" }),
        JSON.stringify({ ts: 101, event: "unknown_future_event" })
      ].join("\n") + "\n",
      "utf8"
    )

    const validateOk = Bun.spawnSync([bin, "journal", "validate", validFile, "--json"], {
      stdout: "pipe",
      stderr: "pipe"
    })
    expect(validateOk.exitCode).toBe(0)
    const okPayload = JSON.parse(new TextDecoder().decode(validateOk.stdout)) as {
      ok: boolean
      events: number
      malformed: number
      unknown_kinds: number
    }
    expect(okPayload.ok).toBe(true)
    expect(okPayload.events).toBe(1)
    expect(okPayload.malformed).toBe(0)
    expect(okPayload.unknown_kinds).toBe(1)

    const statusOk = Bun.spawnSync([bin, "status", "--journal", validFile, "--json"], {
      stdout: "pipe",
      stderr: "pipe"
    })
    expect(statusOk.exitCode).toBe(0)
    const statusPayload = JSON.parse(new TextDecoder().decode(statusOk.stdout)) as {
      events: number
      unknown_kinds: number
      latest_ts: number
    }
    expect(statusPayload.events).toBe(1)
    expect(statusPayload.unknown_kinds).toBe(1)
    expect(statusPayload.latest_ts).toBe(100)

    const malformedFile = path.join(dir, "events-bad.jsonl")
    writeFileSync(malformedFile, `${JSON.stringify({ ts: 100, event: "tick" })}\n{broken\n`, "utf8")
    const validateBad = Bun.spawnSync([bin, "journal", "validate", malformedFile, "--json"], {
      stdout: "pipe",
      stderr: "pipe"
    })
    expect(validateBad.exitCode).toBe(1)
    const badPayload = JSON.parse(new TextDecoder().decode(validateBad.stdout)) as {
      ok: boolean
      events: number
      malformed: number
    }
    expect(badPayload.ok).toBe(false)
    expect(badPayload.events).toBe(1)
    expect(badPayload.malformed).toBe(1)

    const missingValidate = Bun.spawnSync([bin, "journal", "validate", path.join(dir, "missing.jsonl")], {
      stdout: "pipe",
      stderr: "pipe"
    })
    expect(missingValidate.exitCode).toBe(1)
    expect(new TextDecoder().decode(missingValidate.stderr).trim().split("\n")).toHaveLength(1)

    const runBlocked = Bun.spawnSync([bin, "run"], { stdout: "pipe", stderr: "pipe" })
    expect(runBlocked.exitCode).toBe(1)
  })
})
