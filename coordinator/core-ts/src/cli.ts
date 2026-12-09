import { readdir, readFile, stat } from "node:fs/promises"
import os from "node:os"
import path from "node:path"
import { Cause, Effect, Exit } from "effect"
import * as claims from "./claims"
import { EVENT_KINDS, JOURNAL_SCHEMA_VERSION } from "./events.generated"
import * as fix from "./fix"
import * as gate from "./gate"
import { JournalReadError, readJournal } from "./journal"
import {
  parse as parseJournalStream,
  state as foldJournalState,
  type CoercedEvent,
  type ParsedEventStream
} from "./journal_views"
import * as land from "./land"
import * as props from "./props"
import * as route from "./route"
import * as score from "./score"
import {
  DEFAULT_MAX_IN_FLIGHT,
  collectReplayTargets,
  makeFakeAdapters,
  makeSyntheticDryRunPlan,
  planActivitiesFromJournal,
  runShell,
  type TargetRef
} from "./shell"

export const CLI_VERSION = "0.1.0"

const DEFAULT_JOURNAL_DIR =
  process.env.COORD_JOURNAL_DIR ?? path.join(os.homedir(), ".local", "state", "coordinator", "journal")

const DECIDE_MODULES = ["gate", "land", "claims", "route", "fix", "props", "score"] as const
type DecideModule = (typeof DECIDE_MODULES)[number]

const SUPPORTED_MUTATIONS: ReadonlySet<string> = new Set(["gate-pass-flip"])

interface CliOutput {
  readonly code: number
  readonly stdout?: string
  readonly stderr?: string
}

interface ParsedFlags {
  readonly positional: Array<string>
  readonly json: boolean
  readonly dryRun: boolean
  readonly journalPath?: string
  readonly moduleName?: string
  readonly repo?: string
  readonly pr?: string
  readonly head?: string
  readonly base?: string
  readonly mutate?: string
  readonly maxInFlight?: string
  readonly day?: string
  readonly now?: string
  readonly assertAplus: boolean
  readonly error?: string
}

const VALUE_FLAGS = new Set([
  "--journal",
  "--module",
  "--repo",
  "--pr",
  "--head",
  "--base",
  "--mutate",
  "--max-in-flight",
  "--day",
  "--now"
])

const parseFlags = (
  args: ReadonlyArray<string>,
  allowedFlags: ReadonlySet<string> = new Set(["--json", "--journal"])
): ParsedFlags => {
  const positional: Array<string> = []
  let json = false
  let dryRun = false
  let journalPath: string | undefined
  let moduleName: string | undefined
  let repo: string | undefined
  let pr: string | undefined
  let head: string | undefined
  let base: string | undefined
  let mutate: string | undefined
  let maxInFlight: string | undefined
  let day: string | undefined
  let now: string | undefined
  let assertAplus = false

  const assignValueFlag = (flag: string, val: string): string | undefined => {
    if (flag === "--journal") journalPath = val
    else if (flag === "--module") moduleName = val
    else if (flag === "--repo") repo = val
    else if (flag === "--pr") pr = val
    else if (flag === "--head") head = val
    else if (flag === "--base") base = val
    else if (flag === "--mutate") mutate = val
    else if (flag === "--max-in-flight") maxInFlight = val
    else if (flag === "--day") day = val
    else if (flag === "--now") now = val
    else return `Unknown flag: ${flag}`
    return undefined
  }

  for (let i = 0; i < args.length; i += 1) {
    const arg = args[i]
    if (arg === undefined) continue
    if (arg === "--json" && allowedFlags.has("--json")) {
      json = true
    } else if (arg === "--dry-run" && allowedFlags.has("--dry-run")) {
      dryRun = true
    } else if (arg === "--assert-aplus" && allowedFlags.has("--assert-aplus")) {
      assertAplus = true
    } else if (arg.startsWith("--") && arg.includes("=")) {
      const eqIdx = arg.indexOf("=")
      const flag = arg.slice(0, eqIdx)
      const val = arg.slice(eqIdx + 1)
      if (!allowedFlags.has(flag) || !VALUE_FLAGS.has(flag)) {
        return { positional, json, dryRun, assertAplus, error: `Unknown flag: ${flag}` }
      }
      if (!val) {
        return { positional, json, dryRun, assertAplus, error: `Missing value for ${flag}` }
      }
      const err = assignValueFlag(flag, val)
      if (err) return { positional, json, dryRun, assertAplus, error: err }
    } else if (VALUE_FLAGS.has(arg) && allowedFlags.has(arg)) {
      const next = args[i + 1]
      if (next === undefined || next.startsWith("-")) {
        return { positional, json, dryRun, assertAplus, error: `Missing value for ${arg}` }
      }
      const err = assignValueFlag(arg, next)
      if (err) return { positional, json, dryRun, assertAplus, error: err }
      i += 1
    } else if (arg.startsWith("-")) {
      return { positional, json, dryRun, assertAplus, error: `Unknown flag: ${arg}` }
    } else {
      positional.push(arg)
    }
  }

  return {
    positional,
    json,
    dryRun,
    journalPath,
    moduleName,
    repo,
    pr,
    head,
    base,
    mutate,
    maxInFlight,
    day,
    now,
    assertAplus
  }
}

const formatHelp = (): string =>
  [
    "coord (coordinator CLI)",
    "Usage:",
    "  coord version [--json]",
    "  coord status [--journal <path>] [--json]",
    "  coord journal validate <path> [--json]",
    "  coord replay <journal.jsonl> [--mutate <mode>] [--json]",
    "  coord decide --module <gate|land|claims|route|fix|props|score> --journal <path> [--repo <owner/repo>] [--pr <n>] [--head <sha>] [--base <branch>] [--day YYYY-MM-DD] [--json]",
    "  coord props <journal.jsonl> [--now <ts>] [--json]",
    "  coord score --day YYYY-MM-DD [--journal <path>] [--now <ts>] [--assert-aplus] [--json]",
    "  coord shell --dry-run [--journal <path>] [--json]"
  ].join("\n")

const errorMessage = (cause: unknown): string =>
  cause instanceof Error ? cause.message : String(cause)

const cmpStr = (a: string, b: string): number => (a < b ? -1 : a > b ? 1 : 0)

const resolveJournalTargetFiles = Effect.fn("resolveJournalTargetFiles")(function*(
  targetPath: string
): Effect.fn.Return<ReadonlyArray<string>, JournalReadError> {
  const resolved = path.resolve(targetPath)
  const info = yield* Effect.tryPromise({
    try: () => stat(resolved),
    catch: (cause) =>
      new JournalReadError({
        path: resolved,
        message: `Cannot stat journal path: ${errorMessage(cause)}`
      })
  })

  if (!info.isDirectory()) {
    return [resolved]
  }

  const entries = yield* Effect.tryPromise({
    try: () => readdir(resolved),
    catch: (cause) =>
      new JournalReadError({
        path: resolved,
        message: `Cannot read journal directory: ${errorMessage(cause)}`
      })
  })

  const jsonlFiles = entries
    .filter((name) => name.startsWith("events-") && name.endsWith(".jsonl"))
    .sort()
    .map((name) => path.join(resolved, name))

  if (jsonlFiles.length === 0) {
    return yield* new JournalReadError({
      path: resolved,
      message: `No events-*.jsonl files found in ${resolved}`
    })
  }

  return jsonlFiles
})

const readJournalStream = Effect.fn("readJournalStream")(function*(
  targetPath: string
): Effect.fn.Return<ParsedEventStream, JournalReadError> {
  const files = yield* resolveJournalTargetFiles(targetPath)
  const allLines: Array<string> = []
  for (const filePath of files) {
    const content = yield* Effect.tryPromise({
      try: () => readFile(filePath, "utf8"),
      catch: (cause) =>
        new JournalReadError({
          path: filePath,
          message: `Failed to read journal file: ${errorMessage(cause)}`
        })
    })
    allLines.push(...content.split(/\r?\n/))
  }
  return parseJournalStream(allLines)
})

const pathExists = async (targetPath: string): Promise<boolean> => {
  try {
    await stat(path.resolve(targetPath))
    return true
  } catch {
    return false
  }
}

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

const handleReplay = (
  targetPath: string,
  mutate: string | null,
  json: boolean
): Effect.Effect<CliOutput> => {
  if (mutate !== null && !SUPPORTED_MUTATIONS.has(mutate)) {
    return Effect.succeed({
      code: 1,
      stderr: `coord replay: unknown mutate mode ${mutate}`
    })
  }

  return readJournalStream(targetPath).pipe(
    Effect.map((stream): CliOutput => {
      const jstate = foldJournalState(stream)
      const targets = collectReplayTargets(jstate, stream)
      const prDecisions: Record<
        string,
        {
          readonly gate: gate.GateVerdict
          readonly fix: fix.FixAction
          readonly land: land.LandAction
          readonly land_reason: string
        }
      > = {}

      for (const { repo, pr, head, base } of targets) {
        const gateDec = gate.decide(stream.events, repo, pr, head, { base })
        const fixDec = fix.decide(stream.events, { repo, pr, head, base })
        const landDec = land.decide(stream.events, repo, pr, { head, base })
        const gateVerdict: gate.GateVerdict =
          mutate === "gate-pass-flip" && gateDec.verdict === "PASS" ? "FAIL" : gateDec.verdict
        const key = `${repo}#${pr}@${head}`
        prDecisions[key] = {
          gate: gateVerdict,
          fix: fixDec.action,
          land: landDec.action,
          land_reason: landDec.reason
        }
      }

      const payload = {
        pr_decisions: prDecisions,
        open_prs: Object.keys(jstate.open_prs).sort(cmpStr),
        merged_prs: Object.keys(jstate.merged_prs).sort(cmpStr),
        closed_prs: Object.keys(jstate.closed_prs).sort(cmpStr),
        unknown_count: jstate.unknown.length,
        unreadable: jstate.unreadable,
        mutate
      }

      if (json) {
        return { code: 0, stdout: JSON.stringify(payload) }
      }

      const lines = Object.entries(prDecisions).map(
        ([k, d]) => `${k}: gate=${d.gate} fix=${d.fix} land=${d.land} (${d.land_reason})`
      )
      lines.push(
        `open=${payload.open_prs.length} merged=${payload.merged_prs.length} closed=${payload.closed_prs.length} unknown=${payload.unknown_count} unreadable=${payload.unreadable}`
      )
      return { code: 0, stdout: lines.join("\n") }
    }),
    Effect.catchTag("JournalReadError", (err: JournalReadError) =>
      Effect.succeed<CliOutput>({
        code: 1,
        stderr: `coord replay: ${err.message}`
      })
    )
  )
}

const latestHeadForPr = (
  events: ReadonlyArray<CoercedEvent>,
  repo: string,
  pr: number
): string | null => {
  let latest: string | null = null
  for (const ev of events) {
    if (ev.repo === repo && ev.pr === pr && ev.head) {
      latest = ev.head
    }
  }
  return latest
}

const parseOptionalNow = (raw: string | undefined): { readonly value?: number; readonly error?: string } => {
  if (raw === undefined) return {}
  const num = Number(raw)
  if (!Number.isFinite(num)) return { error: `Invalid numeric --now value: ${raw}` }
  return { value: num }
}

const handleProps = (
  journalPath: string,
  nowTs: number | undefined,
  json: boolean
): Effect.Effect<CliOutput> =>
  readJournalStream(journalPath).pipe(
    Effect.map((stream): CliOutput => {
      const res = props.check(stream.events, nowTs === undefined ? undefined : { now: nowTs })
      const payload = { module: "props", ...props.propsToDict(res) }
      return {
        code: 0,
        stdout: json
          ? JSON.stringify(payload)
          : `props: violations=${res.violations.length} heals=${res.heals.length} fix_tickets=${res.fix_tickets.length}`
      }
    }),
    Effect.catchTag("JournalReadError", (err: JournalReadError) =>
      Effect.succeed<CliOutput>({
        code: 1,
        stderr: `coord props: ${err.message}`
      })
    )
  )

const handleScore = (
  journalPath: string,
  day: string,
  nowTs: number | undefined,
  doAssertAplus: boolean,
  json: boolean
): Effect.Effect<CliOutput> =>
  readJournalStream(journalPath).pipe(
    Effect.map((stream): CliOutput => {
      const card = score.scoreDay(stream.events, day, nowTs === undefined ? undefined : { now: nowTs })
      const aplus = score.assertAplus(card)
      const payload = {
        module: "score",
        scorecard: score.scorecardToDict(card),
        aplus: score.aplusToDict(aplus)
      }
      const code = doAssertAplus && !aplus.ok ? 1 : 0
      return {
        code,
        stdout: json
          ? JSON.stringify(payload)
          : `score ${day}: aplus=${aplus.ok ? "PASS" : "FAIL"} failed_rows=[${aplus.failed_rows.join(",")}]`
      }
    }),
    Effect.catchTag("JournalReadError", (err: JournalReadError) =>
      Effect.succeed<CliOutput>({
        code: 1,
        stderr: `coord score: ${err.message}`
      })
    )
  )

const handleDecide = (args: {
  readonly moduleName: DecideModule
  readonly journalPath: string
  readonly repo?: string
  readonly pr?: number
  readonly head?: string
  readonly base?: string
  readonly day?: string
  readonly now?: number
  readonly assertAplus?: boolean
  readonly json: boolean
}): Effect.Effect<CliOutput> => {
  if (args.moduleName === "props") {
    return handleProps(args.journalPath, args.now, args.json)
  }
  if (args.moduleName === "score") {
    const day = args.day ?? new Date().toISOString().slice(0, 10)
    return handleScore(args.journalPath, day, args.now, Boolean(args.assertAplus), args.json)
  }
  return readJournalStream(args.journalPath).pipe(
    Effect.map((stream): CliOutput => {
      const { moduleName } = args
      if (moduleName === "claims") {
        const res = claims.reduce(stream.events)
        const payload = { module: "claims", ...res }
        return {
          code: 0,
          stdout: args.json
            ? JSON.stringify(payload)
            : `claims: live=${res.live.length} expired=${res.expired.length} unknown=${res.unknown.length}`
        }
      }

      if (moduleName === "route") {
        const st = route.fold(stream.events)
        const res = route.pick(st, { task_type: "standard" })
        const payload = { module: "route", ...res }
        return {
          code: 0,
          stdout: args.json
            ? JSON.stringify(payload)
            : `route: entry=${res.entry_id} identity=${res.identity} reason=${res.reason}`
        }
      }

      const jstate = foldJournalState(stream)

      const decideSingle = (t: {
        readonly repo: string
        readonly pr: number
        readonly head: string | null
        readonly base: string | null
      }): CliOutput => {
        if (moduleName === "gate") {
          if (!t.head) {
            return {
              code: 1,
              stderr: `coord decide: no head found for ${t.repo}#${t.pr}; pass --head <sha>`
            }
          }
          const dec = gate.decide(stream.events, t.repo, t.pr, t.head, { base: t.base })
          const payload = { module: "gate", repo: t.repo, pr: t.pr, head: t.head, base: t.base, ...dec }
          return {
            code: 0,
            stdout: args.json
              ? JSON.stringify(payload)
              : `gate ${t.repo}#${t.pr}@${t.head}: ${dec.verdict}`
          }
        }
        if (moduleName === "land") {
          const dec = land.decide(stream.events, t.repo, t.pr, { head: t.head, base: t.base })
          const payload = { module: "land", repo: t.repo, pr: t.pr, base: t.base, ...dec }
          return {
            code: 0,
            stdout: args.json
              ? JSON.stringify(payload)
              : `land ${t.repo}#${t.pr}@${dec.head ?? "-"}: ${dec.action} (${dec.reason})`
          }
        }
        const dec = fix.decide(stream.events, {
          repo: t.repo,
          pr: t.pr,
          head: t.head,
          base: t.base
        })
        const payload = { module: "fix", repo: t.repo, pr: t.pr, base: t.base, ...dec }
        return {
          code: 0,
          stdout: args.json
            ? JSON.stringify(payload)
            : `fix ${t.repo}#${t.pr}@${dec.head ?? "-"}: ${dec.action} (${dec.reason})`
        }
      }

      if (args.repo && args.pr !== undefined) {
        const key = `${args.repo}#${args.pr}`
        const pv = jstate.open_prs[key] ?? jstate.merged_prs[key] ?? jstate.closed_prs[key]
        const effHead = args.head ?? pv?.head ?? latestHeadForPr(stream.events, args.repo, args.pr)
        const effBase = args.base ?? pv?.base ?? null
        return decideSingle({
          repo: args.repo,
          pr: args.pr,
          head: effHead,
          base: effBase
        })
      }

      const matchingTargets: Array<TargetRef> = collectReplayTargets(jstate, stream).filter(
        (t) =>
          (args.repo === undefined || t.repo === args.repo) &&
          (args.pr === undefined || t.pr === args.pr) &&
          (args.head === undefined || t.head === args.head)
      )

      if (matchingTargets.length === 1) {
        const only = matchingTargets[0]!
        return decideSingle({
          repo: only.repo,
          pr: only.pr,
          head: args.head ?? only.head,
          base: args.base ?? only.base
        })
      }

      if (matchingTargets.length === 0) {
        if (moduleName === "gate") {
          const payload = {
            module: "gate",
            repo: args.repo ?? null,
            pr: args.pr ?? null,
            head: args.head ?? null,
            base: args.base ?? null,
            verdict: "none" as const,
            unknown: [],
            threads: [],
            rejected: []
          }
          return { code: 0, stdout: args.json ? JSON.stringify(payload) : "gate: none (no targets)" }
        }
        if (moduleName === "land") {
          const payload = {
            module: "land",
            repo: args.repo ?? null,
            pr: args.pr ?? null,
            base: args.base ?? null,
            action: "wait" as const,
            reason: "no_head",
            head: null,
            ticket: null,
            unknown: []
          }
          return {
            code: 0,
            stdout: args.json ? JSON.stringify(payload) : "land: wait (no_head)"
          }
        }
        const payload = {
          module: "fix",
          repo: args.repo ?? null,
          pr: args.pr ?? null,
          base: args.base ?? null,
          action: "wait" as const,
          reason: "no_head",
          brief: null,
          head: null,
          rounds: 0,
          findings: [],
          unknown: []
        }
        return { code: 0, stdout: args.json ? JSON.stringify(payload) : "fix: wait (no_head)" }
      }

      const decisions: Record<string, unknown> = {}
      for (const t of matchingTargets) {
        const k = `${t.repo}#${t.pr}@${t.head}`
        const effBase = args.base ?? t.base
        if (moduleName === "gate") {
          decisions[k] = gate.decide(stream.events, t.repo, t.pr, t.head, { base: effBase })
        } else if (moduleName === "land") {
          decisions[k] = land.decide(stream.events, t.repo, t.pr, { head: t.head, base: effBase })
        } else {
          decisions[k] = fix.decide(stream.events, {
            repo: t.repo,
            pr: t.pr,
            head: t.head,
            base: effBase
          })
        }
      }
      const payload = { module: moduleName, decisions }
      return {
        code: 0,
        stdout: args.json
          ? JSON.stringify(payload)
          : `${moduleName}: ${Object.keys(decisions).length} target(s)`
      }
    }),
    Effect.catchTag("JournalReadError", (err: JournalReadError) =>
      Effect.succeed<CliOutput>({
        code: 1,
        stderr: `coord decide: ${err.message}`
      })
    )
  )
}

const handleShellDryRun = (
  journalPath: string | undefined,
  maxInFlight: number,
  json: boolean
): Effect.Effect<CliOutput> =>
  Effect.gen(function*() {
    let source: "journal" | "synthetic_dry_run" = "synthetic_dry_run"
    let resolvedPath: string | null = null
    let plan = makeSyntheticDryRunPlan()

    if (journalPath !== undefined) {
      const stream = yield* readJournalStream(journalPath)
      plan = planActivitiesFromJournal(stream)
      source = "journal"
      resolvedPath = path.resolve(journalPath)
    } else if (process.env.COORD_JOURNAL_DIR) {
      const stream = yield* readJournalStream(process.env.COORD_JOURNAL_DIR)
      plan = planActivitiesFromJournal(stream)
      source = "journal"
      resolvedPath = path.resolve(process.env.COORD_JOURNAL_DIR)
    } else if (yield* Effect.promise(() => pathExists(DEFAULT_JOURNAL_DIR))) {
      const stream = yield* readJournalStream(DEFAULT_JOURNAL_DIR)
      plan = planActivitiesFromJournal(stream)
      source = "journal"
      resolvedPath = path.resolve(DEFAULT_JOURNAL_DIR)
    }

    const fake = makeFakeAdapters({ dryRun: true, baseTs: plan.baseTs })
    const result = yield* runShell(plan.activities, fake.adapters, {
      dryRun: true,
      maxInFlight,
      baseTs: plan.baseTs
    }).pipe(
      Effect.mapError(
        (err) =>
          new JournalReadError({
            path: resolvedPath ?? "<synthetic>",
            message: err.message
          })
      )
    )

    const payload = {
      dry_run: true,
      source,
      journal_path: resolvedPath,
      planned: result.planned.map((a) => ({
        id: a.id,
        kind: a.payload.kind,
        repo: a.payload.repo,
        pr: a.payload.pr,
        head: a.payload.head,
        action: a.payload.actionDetail,
        source: a.payload.source
      })),
      executed: result.executed,
      events: result.events,
      concurrency: {
        max_in_flight: result.concurrency.maxInFlight,
        peak_in_flight: result.concurrency.peakInFlight,
        total: result.concurrency.total,
        succeeded: result.concurrency.succeeded,
        failed: result.concurrency.failed
      }
    }

    if (json) {
      return { code: 0, stdout: JSON.stringify(payload) }
    }

    const lines = [
      `shell --dry-run (${source}${resolvedPath ? `: ${resolvedPath}` : ""})`,
      `planned=${payload.planned.length} executed=${payload.executed.length} events=${payload.events.length} peak_in_flight=${payload.concurrency.peak_in_flight}/${payload.concurrency.max_in_flight}`,
      ...payload.executed.map(
        (e) => `  ${e.activityId} -> ${e.outcome} (attempts=${e.attempts})`
      )
    ]
    return { code: 0, stdout: lines.join("\n") }
  }).pipe(
    Effect.catchTag("JournalReadError", (err: JournalReadError) =>
      Effect.succeed<CliOutput>({
        code: 1,
        stderr: `coord shell: ${err.message}`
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
      const flags = parseFlags(rest, new Set(["--json"]))
      if (flags.error) return { code: 1, stderr: `coord version: ${flags.error}` }
      return handleVersion(flags.json)
    }

    if (cmd === "status") {
      const flags = parseFlags(rest, new Set(["--json", "--journal"]))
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
      const flags = parseFlags(subrest, new Set(["--json"]))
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

    if (cmd === "replay") {
      const flags = parseFlags(rest, new Set(["--json", "--mutate"]))
      if (flags.error) return { code: 1, stderr: `coord replay: ${flags.error}` }
      const target = flags.positional[0]
      if (!target || flags.positional.length > 1) {
        return {
          code: 1,
          stderr: "coord replay: expected exactly one <journal.jsonl> argument"
        }
      }
      return yield* handleReplay(target, flags.mutate ?? null, flags.json)
    }

    if (cmd === "decide") {
      const flags = parseFlags(
        rest,
        new Set(["--json", "--journal", "--module", "--repo", "--pr", "--head", "--base", "--day", "--now", "--assert-aplus"])
      )
      if (flags.error) return { code: 1, stderr: `coord decide: ${flags.error}` }
      if (flags.positional.length > 0) {
        return { code: 1, stderr: `coord decide: unexpected argument ${flags.positional[0]}` }
      }
      const mod = flags.moduleName
      if (!mod || !(DECIDE_MODULES as ReadonlyArray<string>).includes(mod)) {
        return {
          code: 1,
          stderr: `coord decide: --module must be one of ${DECIDE_MODULES.join("|")}`
        }
      }
      if (!flags.journalPath) {
        return { code: 1, stderr: "coord decide: --journal <path> is required" }
      }
      let prNum: number | undefined
      if (flags.pr !== undefined) {
        if (!/^[1-9][0-9]*$/.test(flags.pr)) {
          return { code: 1, stderr: `coord decide: --pr must be a positive integer, got ${flags.pr}` }
        }
        prNum = Number.parseInt(flags.pr, 10)
      }
      const parsedNow = parseOptionalNow(flags.now)
      if (parsedNow.error) return { code: 1, stderr: `coord decide: ${parsedNow.error}` }
      return yield* handleDecide({
        moduleName: mod as DecideModule,
        journalPath: flags.journalPath,
        repo: flags.repo,
        pr: prNum,
        head: flags.head,
        base: flags.base,
        day: flags.day,
        now: parsedNow.value,
        assertAplus: flags.assertAplus,
        json: flags.json
      })
    }

    if (cmd === "props") {
      const flags = parseFlags(rest, new Set(["--json", "--journal", "--now"]))
      if (flags.error) return { code: 1, stderr: `coord props: ${flags.error}` }
      const target = flags.journalPath ?? flags.positional[0]
      if (!target || flags.positional.length > (flags.journalPath ? 0 : 1)) {
        return { code: 1, stderr: "coord props: expected one <journal.jsonl> path" }
      }
      const parsedNow = parseOptionalNow(flags.now)
      if (parsedNow.error) return { code: 1, stderr: `coord props: ${parsedNow.error}` }
      return yield* handleProps(target, parsedNow.value, flags.json)
    }

    if (cmd === "score") {
      const flags = parseFlags(rest, new Set(["--json", "--journal", "--day", "--now", "--assert-aplus"]))
      if (flags.error) return { code: 1, stderr: `coord score: ${flags.error}` }
      if (flags.positional.length > 0) {
        return { code: 1, stderr: `coord score: unexpected argument ${flags.positional[0]}` }
      }
      if (!flags.day || !/^\d{4}-\d{2}-\d{2}$/.test(flags.day)) {
        return { code: 1, stderr: "coord score: --day YYYY-MM-DD is required" }
      }
      const parsedNow = parseOptionalNow(flags.now)
      if (parsedNow.error) return { code: 1, stderr: `coord score: ${parsedNow.error}` }
      return yield* handleScore(
        flags.journalPath ?? DEFAULT_JOURNAL_DIR,
        flags.day,
        parsedNow.value,
        flags.assertAplus,
        flags.json
      )
    }

    if (cmd === "shell") {
      const flags = parseFlags(rest, new Set(["--json", "--journal", "--dry-run", "--max-in-flight"]))
      if (flags.error) return { code: 1, stderr: `coord shell: ${flags.error}` }
      if (flags.positional.length > 0) {
        return { code: 1, stderr: `coord shell: unexpected argument ${flags.positional[0]}` }
      }
      if (!flags.dryRun) {
        return {
          code: 1,
          stderr: "coord shell: --dry-run is required (live shell execution is disabled)"
        }
      }
      let maxInFlight = DEFAULT_MAX_IN_FLIGHT
      if (flags.maxInFlight !== undefined) {
        if (!/^[1-9][0-9]*$/.test(flags.maxInFlight)) {
          return {
            code: 1,
            stderr: `coord shell: --max-in-flight must be a positive integer, got ${flags.maxInFlight}`
          }
        }
        maxInFlight = Number.parseInt(flags.maxInFlight, 10)
      }
      return yield* handleShellDryRun(flags.journalPath, maxInFlight, flags.json)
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
