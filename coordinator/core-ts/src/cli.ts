import os from "node:os"
import path from "node:path"
import { Effect, Exit, Cause } from "effect"
import { EVENT_KINDS, JOURNAL_SCHEMA_VERSION } from "./events.generated"
import { readJournal, type JournalReadError } from "./journal"

export const CLI_VERSION = "0.1.0"

const DEFAULT_JOURNAL_DIR =
  process.env.COORD_JOURNAL_DIR ?? path.join(os.homedir(), ".local", "state", "coordinator", "journal")

interface CliOutput {
  readonly code: number
  readonly stdout?: string
  readonly stderr?: string
}

const parseFlags = (args: ReadonlyArray<string>): {
  readonly positional: Array<string>
  readonly json: boolean
  readonly journalPath?: string
  readonly error?: string
} => {
  const positional: Array<string> = []
  let json = false
  let journalPath: string | undefined

  for (let i = 0; i < args.length; i += 1) {
    const arg = args[i]
    if (arg === undefined) continue
    if (arg === "--json") {
      json = true
    } else if (arg === "--journal") {
      const next = args[i + 1]
      if (next === undefined || next.startsWith("-")) {
        return { positional, json, error: "Missing value for --journal" }
      }
      journalPath = next
      i += 1
    } else if (arg.startsWith("--journal=")) {
      const val = arg.slice("--journal=".length)
      if (!val) {
        return { positional, json, error: "Missing value for --journal" }
      }
      journalPath = val
    } else if (arg.startsWith("-")) {
      return { positional, json, error: `Unknown flag: ${arg}` }
    } else {
      positional.push(arg)
    }
  }

  return { positional, json, journalPath }
}

const formatHelp = (): string =>
  [
    "coord (read-only coordinator CLI)",
    "Usage:",
    "  coord version [--json]",
    "  coord status [--journal <path>] [--json]",
    "  coord journal validate <path> [--json]"
  ].join("\n")

const handleVersion = (json: boolean): CliOutput => {
  if (json) {
    return {
      code: 0,
      stdout: JSON.stringify({
        version: CLI_VERSION,
        schema_version: JOURNAL_SCHEMA_VERSION,
        event_kinds: EVENT_KINDS.length
      })
    }
  }
  return {
    code: 0,
    stdout: `coord ${CLI_VERSION} (schema v${JOURNAL_SCHEMA_VERSION}, ${EVENT_KINDS.length} event kinds)`
  }
}

const handleStatus = (journalPath: string, json: boolean): Effect.Effect<CliOutput> =>
  readJournal(journalPath).pipe(
    Effect.map((res): CliOutput => {
      let latestTs: number | null = null
      const countsByKind: Record<string, number> = {}
      for (const ev of res.events) {
        if (latestTs === null || ev.ts > latestTs) {
          latestTs = ev.ts
        }
        countsByKind[ev.event] = (countsByKind[ev.event] ?? 0) + 1
      }

      const payload = {
        path: path.resolve(journalPath),
        events: res.events.length,
        malformed: res.malformedCount,
        unknown_kinds: res.unknownCount,
        latest_ts: latestTs,
        counts_by_kind: countsByKind
      }

      if (json) {
        return { code: 0, stdout: JSON.stringify(payload) }
      }

      return {
        code: 0,
        stdout: [
          `journal: ${payload.path}`,
          `events: ${payload.events}, malformed: ${payload.malformed}, unknown_kinds: ${payload.unknown_kinds}`,
          `latest_ts: ${payload.latest_ts ?? "none"}`
        ].join("\n")
      }
    }),
    Effect.catchTag("JournalReadError", (err: JournalReadError) =>
      Effect.succeed<CliOutput>({
        code: 1,
        stderr: `coord status: ${err.message}`
      })
    )
  )

const handleJournalValidate = (targetPath: string, json: boolean): Effect.Effect<CliOutput> =>
  readJournal(targetPath).pipe(
    Effect.map((res): CliOutput => {
      const ok = res.malformedCount === 0
      const payload = {
        ok,
        path: path.resolve(targetPath),
        events: res.events.length,
        malformed: res.malformedCount,
        unknown_kinds: res.unknownCount,
        unknown_kind_counts: res.unknownKinds
      }

      if (json) {
        return { code: ok ? 0 : 1, stdout: JSON.stringify(payload) }
      }

      return {
        code: ok ? 0 : 1,
        stdout: `${ok ? "VALID" : "INVALID"} ${payload.path}: events=${payload.events} malformed=${payload.malformed} unknown_kinds=${payload.unknown_kinds}`
      }
    }),
    Effect.catchTag("JournalReadError", (err: JournalReadError) =>
      Effect.succeed<CliOutput>({
        code: 1,
        stderr: `coord journal validate: ${err.message}`
      })
    )
  )

export const runCli = (argv: ReadonlyArray<string>): Effect.Effect<CliOutput> =>
  Effect.gen(function*() {
    const [cmd, ...rest] = argv
    if (!cmd || cmd === "help" || cmd === "--help" || cmd === "-h") {
      return { code: 0, stdout: formatHelp() }
    }

    if (cmd === "version" || cmd === "--version") {
      const flags = parseFlags(rest)
      if (flags.error) return { code: 1, stderr: `coord version: ${flags.error}` }
      return handleVersion(flags.json)
    }

    if (cmd === "status") {
      const flags = parseFlags(rest)
      if (flags.error) return { code: 1, stderr: `coord status: ${flags.error}` }
      if (flags.positional.length > 0) {
        return { code: 1, stderr: `coord status: unexpected argument ${flags.positional[0]}` }
      }
      return yield* handleStatus(flags.journalPath ?? DEFAULT_JOURNAL_DIR, flags.json)
    }

    if (cmd === "journal") {
      const [subcmd, ...subrest] = rest
      if (subcmd !== "validate") {
        return {
          code: 1,
          stderr: `coord journal: unknown subcommand ${subcmd ?? "(missing)"}. Expected: validate`
        }
      }
      const flags = parseFlags(subrest)
      if (flags.error) return { code: 1, stderr: `coord journal validate: ${flags.error}` }
      const target = flags.positional[0]
      if (!target || flags.positional.length > 1) {
        return {
          code: 1,
          stderr: "coord journal validate: expected exactly one <path> argument"
        }
      }
      return yield* handleJournalValidate(target, flags.json)
    }

    return {
      code: 1,
      stderr: `coord: unknown command ${cmd}`
    }
  })

if (import.meta.main) {
  const exit = await Effect.runPromiseExit(runCli(process.argv.slice(2)))
  if (Exit.isSuccess(exit)) {
    if (exit.value.stdout !== undefined) console.log(exit.value.stdout)
    if (exit.value.stderr !== undefined) console.error(exit.value.stderr)
    process.exit(exit.value.code)
  } else {
    console.error(`coord: unexpected error: ${Cause.pretty(exit.cause)}`)
    process.exit(1)
  }
}
