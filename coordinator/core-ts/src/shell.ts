import { Cause, Duration, Effect, Exit, Fiber, Ref, Schema } from "effect"
import * as fix from "./fix"
import * as gate from "./gate"
import { appendEvent, type JournalValidationError, type JournalWriteError } from "./journal"
import {
  JOURNAL_SCHEMA_VERSION,
  JournalEventSchema,
  type JournalEvent
} from "./events.generated"
import {
  parse as parseJournalStream,
  state as foldJournalState,
  type CoercedEvent,
  type JournalState,
  type ParsedEventStream
} from "./journal_views"
import * as land from "./land"
import {
  ActivityFailedError,
  ActivityTimeoutError,
  runActivity,
  type Activity,
  type ActivityAdapter,
  type ActivityError
} from "./runner"

export { ActivityFailedError, ActivityTimeoutError, type Activity, type ActivityError }

export class AdapterError extends Schema.TaggedError<AdapterError>()("AdapterError", {
  adapter: Schema.String,
  activityId: Schema.String,
  message: Schema.String,
  cause: Schema.optional(Schema.Unknown)
}) {}

export type ShellError = ActivityError | AdapterError

export const ACTIVITY_KINDS = ["gate", "fix", "build", "land"] as const
export type ActivityKind = (typeof ACTIVITY_KINDS)[number]

export const DEFAULT_MAX_IN_FLIGHT = 8

export interface ActivityKindConfig {
  readonly timeoutMs: number
  readonly firstHeartbeatMs: number
  readonly heartbeatIntervalMs: number
  readonly retries: number
  readonly retryDelayMs: number
}

export const DEFAULT_ACTIVITY_CONFIG: Readonly<Record<ActivityKind, ActivityKindConfig>> = {
  gate: {
    timeoutMs: 1_800_000,
    firstHeartbeatMs: 120_000,
    heartbeatIntervalMs: 300_000,
    retries: 2,
    retryDelayMs: 50
  },
  fix: {
    timeoutMs: 3_600_000,
    firstHeartbeatMs: 120_000,
    heartbeatIntervalMs: 300_000,
    retries: 2,
    retryDelayMs: 50
  },
  build: {
    timeoutMs: 8_100_000,
    firstHeartbeatMs: 120_000,
    heartbeatIntervalMs: 300_000,
    retries: 1,
    retryDelayMs: 50
  },
  land: {
    timeoutMs: 300_000,
    firstHeartbeatMs: 60_000,
    heartbeatIntervalMs: 60_000,
    retries: 2,
    retryDelayMs: 25
  }
}

export interface T3LaunchRequest {
  readonly activityId: string
  readonly kind: ActivityKind
  readonly repo: string
  readonly pr: number | null
  readonly ticket: number | null
  readonly head: string | null
  readonly base: string | null
  readonly model: string | null
  readonly brief: string | null
  readonly dryRun: boolean
}

export interface T3LaunchResult {
  readonly threadId: string
  readonly runId: string
  readonly status: "started" | "ok" | "failed"
  readonly summary?: string
}

export interface GhCheckRequest {
  readonly activityId: string
  readonly kind: ActivityKind
  readonly repo: string
  readonly pr: number
  readonly head: string | null
  readonly base: string | null
  readonly action: "check" | "merge" | "close"
  readonly dryRun: boolean
}

export interface GhCheckResult {
  readonly ok: boolean
  readonly head: string | null
  readonly checksPassed?: boolean
  readonly mergeable?: boolean
  readonly merged?: boolean
  readonly closed?: boolean
  readonly reason?: string
}

export interface GitStatusRequest {
  readonly activityId: string
  readonly repo: string
  readonly head: string | null
  readonly base: string | null
  readonly dryRun: boolean
}

export interface GitStatusResult {
  readonly clean: boolean
  readonly branch: string | null
  readonly head: string | null
}

export interface ShellAdapters {
  readonly t3Launch: (
    req: T3LaunchRequest,
    signal: AbortSignal
  ) => Effect.Effect<T3LaunchResult, AdapterError> | Promise<T3LaunchResult>
  readonly ghCheck: (
    req: GhCheckRequest,
    signal: AbortSignal
  ) => Effect.Effect<GhCheckResult, AdapterError> | Promise<GhCheckResult>
  readonly gitStatus: (
    req: GitStatusRequest,
    signal: AbortSignal
  ) => Effect.Effect<GitStatusResult, AdapterError> | Promise<GitStatusResult>
  readonly appendJournalRow: (
    row: JournalEvent
  ) =>
    | Effect.Effect<JournalEvent, AdapterError | JournalWriteError | JournalValidationError>
    | Promise<JournalEvent>
  readonly onCancel?: (activity: Activity<PlannedActivityPayload>) => void | Promise<void>
}

export interface PlannedActivityPayload {
  readonly kind: ActivityKind
  readonly repo: string
  readonly pr: number | null
  readonly ticket: number | null
  readonly head: string | null
  readonly base: string | null
  readonly attemptNumber: number
  readonly model: string | null
  readonly source: "action_planned" | "decider" | "synthetic"
  readonly actionDetail: string
  readonly brief: string | null
}

export type PlannedActivity = Activity<PlannedActivityPayload>

export type ActivityOutcome = "ok" | "failed" | "timed_out" | "interrupted"

export interface ActivityExecutionRecord {
  readonly activityId: string
  readonly kind: ActivityKind
  readonly repo: string
  readonly pr: number | null
  readonly head: string | null
  readonly outcome: ActivityOutcome
  readonly threadId: string | null
  readonly attempts: number
  readonly durationMs: number
  readonly errorTag: string | null
  readonly errorMessage: string | null
}

export interface ShellRunOptions {
  readonly dryRun?: boolean
  readonly maxInFlight?: number
  readonly failFast?: boolean
  readonly baseTs?: number
  readonly configOverrides?: Partial<Record<ActivityKind, Partial<ActivityKindConfig>>>
}

export interface ShellRunResult {
  readonly dryRun: boolean
  readonly planned: ReadonlyArray<PlannedActivity>
  readonly executed: ReadonlyArray<ActivityExecutionRecord>
  readonly events: ReadonlyArray<JournalEvent>
  readonly concurrency: {
    readonly maxInFlight: number
    readonly peakInFlight: number
    readonly total: number
    readonly succeeded: number
    readonly failed: number
  }
}

export interface FakeAdaptersOptions {
  readonly dryRun?: boolean
  readonly baseTs?: number
  readonly delayMs?: number
  readonly failAttemptsById?: Readonly<Record<string, number>>
  readonly hangIds?: ReadonlySet<string> | ReadonlyArray<string>
  readonly overrides?: Partial<ShellAdapters>
}

export interface FakeAdaptersBundle {
  readonly adapters: ShellAdapters
  readonly emitted: Array<JournalEvent>
  readonly cancelledIds: Array<string>
}

const validateEvent = Schema.decodeUnknownEffect(JournalEventSchema)

const formatCause = (cause: unknown): string =>
  cause instanceof Error ? cause.message : String(cause)

const cmpStr = (a: string, b: string): number => (a < b ? -1 : a > b ? 1 : 0)

export function formatActivityId(
  kind: ActivityKind,
  repo: string,
  number: number,
  head: string | null,
  attempt = 1
): string {
  const head7 = head && head.trim() !== "" && head.trim() !== "-" ? head.trim().slice(0, 7).toLowerCase() : "-"
  return `${kind}:${repo}#${number}:${head7}:a${attempt}`
}

export function resolveKindConfig(
  kind: ActivityKind,
  overrides?: Partial<Record<ActivityKind, Partial<ActivityKindConfig>>>
): ActivityKindConfig {
  const base = DEFAULT_ACTIVITY_CONFIG[kind]
  const ov = overrides?.[kind]
  if (!ov) return base
  return {
    timeoutMs: Math.max(1, ov.timeoutMs ?? base.timeoutMs),
    firstHeartbeatMs: Math.max(1, ov.firstHeartbeatMs ?? base.firstHeartbeatMs),
    heartbeatIntervalMs: Math.max(1, ov.heartbeatIntervalMs ?? base.heartbeatIntervalMs),
    retries: Math.max(0, ov.retries ?? base.retries),
    retryDelayMs: Math.max(1, ov.retryDelayMs ?? base.retryDelayMs)
  }
}

const toAdapterEffect = <T>(
  adapter: string,
  activityId: string,
  thunk: () =>
    | Effect.Effect<T, AdapterError | JournalWriteError | JournalValidationError>
    | Promise<T>
): Effect.Effect<T, AdapterError> =>
  Effect.suspend(() => {
    const res = thunk()
    if (Effect.isEffect(res)) {
      return res.pipe(
        Effect.mapError((err) =>
          err instanceof AdapterError
            ? err
            : new AdapterError({
                adapter,
                activityId,
                message: formatCause(err),
                cause: err
              })
        )
      )
    }
    return Effect.tryPromise({
      try: () => res,
      catch: (cause) =>
        cause instanceof AdapterError
          ? cause
          : new AdapterError({
              adapter,
              activityId,
              message: formatCause(cause),
              cause
            })
    })
  })

const abortableSleep = (ms: number, signal: AbortSignal): Promise<void> => {
  if (ms <= 0) return Promise.resolve()
  if (signal.aborted) return Promise.reject(new Error("aborted"))
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort)
      resolve()
    }, ms)
    const onAbort = () => {
      clearTimeout(timer)
      reject(new Error("aborted"))
    }
    signal.addEventListener("abort", onAbort, { once: true })
  })
}

export function makeFakeAdapters(opts?: FakeAdaptersOptions): FakeAdaptersBundle {
  const emitted: Array<JournalEvent> = []
  const cancelledIds: Array<string> = []
  const attemptsById = new Map<string, number>()
  const failTargets = opts?.failAttemptsById ?? {}
  const hangSet = opts?.hangIds ? new Set(opts.hangIds) : new Set<string>()
  const delayMs = Math.max(0, opts?.delayMs ?? 0)
  let seq = 0

  const maybeFailOrHang = async (activityId: string, signal: AbortSignal): Promise<void> => {
    if (hangSet.has(activityId)) {
      await new Promise<void>((_resolve, reject) => {
        if (signal.aborted) {
          reject(new Error(`aborted ${activityId}`))
          return
        }
        signal.addEventListener("abort", () => reject(new Error(`aborted ${activityId}`)), {
          once: true
        })
      })
    }
    if (delayMs > 0) {
      await abortableSleep(delayMs, signal)
    }
    const failCount = failTargets[activityId] ?? 0
    if (failCount > 0) {
      const attempt = (attemptsById.get(activityId) ?? 0) + 1
      attemptsById.set(activityId, attempt)
      if (attempt <= failCount) {
        throw new Error(`simulated transient failure #${attempt} for ${activityId}`)
      }
    }
  }

  const baseAdapters: ShellAdapters = {
    t3Launch: async (req, signal) => {
      await maybeFailOrHang(req.activityId, signal)
      return {
        threadId: `t3-${req.activityId}`,
        runId: `run-${req.activityId}`,
        status: "ok",
        summary: `dry-run ${req.kind} ${req.repo}#${req.pr ?? req.ticket ?? 0}`
      }
    },
    ghCheck: async (req, signal) => {
      await maybeFailOrHang(req.activityId, signal)
      return {
        ok: true,
        head: req.head,
        checksPassed: true,
        mergeable: true,
        merged: req.action === "merge",
        closed: req.action === "close",
        reason: `dry_run_${req.action}`
      }
    },
    gitStatus: async (req, signal) => {
      if (delayMs > 0) {
        await abortableSleep(Math.min(delayMs, 5), signal)
      }
      return {
        clean: true,
        branch: req.base ?? "main",
        head: req.head
      }
    },
    appendJournalRow: (row) =>
      validateEvent(row).pipe(
        Effect.mapError(
          (err) =>
            new AdapterError({
              adapter: "appendJournalRow",
              activityId: typeof row.attempt === "string" ? row.attempt : "unknown",
              message: `Invalid journal event: ${err.message}`,
              cause: err
            })
        ),
        Effect.map((validated) => {
          seq += 1
          const normalized: JournalEvent = {
            v: validated.v ?? JOURNAL_SCHEMA_VERSION,
            ...validated,
            data: {
              ...(validated.data ?? {}),
              seq
            }
          }
          emitted.push(normalized)
          return normalized
        })
      ),
    onCancel: (activity) => {
      cancelledIds.push(activity.id)
    }
  }

  return {
    adapters: {
      ...baseAdapters,
      ...(opts?.overrides ?? {})
    },
    emitted,
    cancelledIds
  }
}

export function makeLiveJournalAdapters(
  journalFilePath: string,
  base: Omit<ShellAdapters, "appendJournalRow">
): ShellAdapters {
  return {
    ...base,
    appendJournalRow: (row) => appendEvent(journalFilePath, row)
  }
}

export interface TargetRef {
  readonly repo: string
  readonly pr: number
  readonly head: string
  readonly base: string | null
}

export function collectReplayTargets(
  jstate: JournalState,
  stream: ParsedEventStream
): Array<TargetRef> {
  const targets = new Map<string, TargetRef>()
  const prBases = new Map<string, string | null>()

  for (const prMap of [jstate.open_prs, jstate.merged_prs, jstate.closed_prs]) {
    const entries = Object.entries(prMap).sort(([a], [b]) => cmpStr(a, b))
    for (const [, pv] of entries) {
      prBases.set(`${pv.repo}#${pv.pr}`, pv.base)
      const heads = [...pv.heads]
      if (pv.head && !heads.includes(pv.head)) {
        heads.push(pv.head)
      }
      for (const head of heads) {
        targets.set(`${pv.repo}#${pv.pr}@${head}`, {
          repo: pv.repo,
          pr: pv.pr,
          head,
          base: pv.base
        })
      }
    }
  }

  for (const ev of stream.events) {
    if (ev.repo && ev.pr !== null && ev.head) {
      const key = `${ev.repo}#${ev.pr}@${ev.head}`
      if (!targets.has(key)) {
        targets.set(key, {
          repo: ev.repo,
          pr: ev.pr,
          head: ev.head,
          base: prBases.get(`${ev.repo}#${ev.pr}`) ?? null
        })
      }
    }
  }

  return Array.from(targets.entries())
    .sort(([a], [b]) => cmpStr(a, b))
    .map(([, ref]) => ref)
}

const normalizePlannedKind = (raw: unknown): ActivityKind | null => {
  if (typeof raw !== "string") return null
  const low = raw.trim().toLowerCase()
  if (low === "gate" || low === "fix" || low === "build" || low === "land") return low
  if (low === "merge" || low === "close") return "land"
  if (low === "send-fix") return "fix"
  return null
}

const ATTEMPT_NUM_RE = /:a([1-9][0-9]*)$/

const computeNextAttemptMap = (events: ReadonlyArray<CoercedEvent>): Map<string, number> => {
  const maxAttempt = new Map<string, number>()
  const endedOutcome = new Map<string, string>()

  for (const ev of events) {
    if (typeof ev.attempt !== "string") continue
    if (ev.event === "activity_ended") {
      const out = typeof ev.data.outcome === "string" ? ev.data.outcome : ""
      endedOutcome.set(ev.attempt, out)
    }
    const m = ATTEMPT_NUM_RE.exec(ev.attempt)
    if (!m || !m[1]) continue
    const prefix = ev.attempt.slice(0, ev.attempt.length - m[0].length)
    const num = Number.parseInt(m[1], 10)
    const prev = maxAttempt.get(prefix) ?? 0
    if (num > prev) maxAttempt.set(prefix, num)
  }

  const nextMap = new Map<string, number>()
  for (const [prefix, maxN] of maxAttempt.entries()) {
    const lastId = `${prefix}:a${maxN}`
    const outcome = endedOutcome.get(lastId)
    nextMap.set(prefix, outcome ? maxN + 1 : maxN)
  }
  return nextMap
}

export interface ActivityPlanResult {
  readonly activities: ReadonlyArray<PlannedActivity>
  readonly targets: ReadonlyArray<TargetRef>
  readonly baseTs: number
}

export function planActivitiesFromJournal(
  eventsOrStream: Iterable<unknown> | ParsedEventStream
): ActivityPlanResult {
  const stream =
    typeof eventsOrStream === "object" &&
    eventsOrStream !== null &&
    "events" in eventsOrStream &&
    "unknown" in eventsOrStream
      ? (eventsOrStream as ParsedEventStream)
      : parseJournalStream(
          Array.from(eventsOrStream, (item) =>
            typeof item === "string" ? item : JSON.stringify(item)
          )
        )

  const jstate = foldJournalState(stream)
  const targets = collectReplayTargets(jstate, stream)
  const nextAttemptMap = computeNextAttemptMap(stream.events)

  const completedAttempts = new Set<string>()
  let maxTs = 1765236000
  for (const ev of stream.events) {
    if (ev.ts > maxTs) maxTs = ev.ts
    if (ev.event === "activity_ended" && typeof ev.attempt === "string") {
      completedAttempts.add(ev.attempt)
    }
  }

  const planned: Array<PlannedActivity> = []
  const coveredKeys = new Set<string>()
  const targetsWithExplicitPlan = new Set<string>()

  for (const ev of stream.events) {
    if (ev.event !== "action_planned") continue
    const kind = normalizePlannedKind(ev.kind ?? ev.data.kind ?? ev.data.action)
    if (!kind || !ev.repo) continue
    const num = ev.pr ?? ev.ticket ?? 1
    targetsWithExplicitPlan.add(`${ev.repo}#${num}`)
    const head7 = ev.head ? ev.head.slice(0, 7).toLowerCase() : "-"
    const prefix = `${kind}:${ev.repo}#${num}:${head7}`
    const attemptNum = nextAttemptMap.get(prefix) ?? 1
    const activityId =
      typeof ev.attempt === "string" && ev.attempt.length > 0
        ? ev.attempt
        : formatActivityId(kind, ev.repo, num, ev.head, attemptNum)

    if (completedAttempts.has(activityId)) continue
    coveredKeys.add(`${kind}:${ev.repo}#${num}@${ev.head ?? "-"}`)
    planned.push({
      id: activityId,
      kind,
      payload: {
        kind,
        repo: ev.repo,
        pr: ev.pr,
        ticket: ev.ticket,
        head: ev.head,
        base: typeof ev.data.base === "string" ? ev.data.base : null,
        attemptNumber: attemptNum,
        model: ev.model,
        source: "action_planned",
        actionDetail: typeof ev.data.action === "string" ? ev.data.action : kind,
        brief: typeof ev.data.brief === "string" ? ev.data.brief : null
      }
    })
  }

  for (const t of targets) {
    const prKey = `${t.repo}#${t.pr}`
    if (targetsWithExplicitPlan.has(prKey)) continue
    const isMergedOrClosed =
      Boolean(jstate.merged_prs[prKey]) || Boolean(jstate.closed_prs[prKey])

    const gateDec = gate.decide(stream.events, t.repo, t.pr, t.head, { base: t.base })
    const fixDec = fix.decide(stream.events, { repo: t.repo, pr: t.pr, head: t.head, base: t.base })
    const landDec = land.decide(stream.events, t.repo, t.pr, { head: t.head, base: t.base })

    const addDeciderActivity = (
      kind: ActivityKind,
      actionDetail: string,
      ticket: number | null,
      brief: string | null
    ) => {
      const coverKey = `${kind}:${t.repo}#${t.pr}@${t.head}`
      if (coveredKeys.has(coverKey)) return
      coveredKeys.add(coverKey)
      const head7 = t.head.slice(0, 7).toLowerCase()
      const prefix = `${kind}:${t.repo}#${t.pr}:${head7}`
      const attemptNum = nextAttemptMap.get(prefix) ?? 1
      const id = formatActivityId(kind, t.repo, t.pr, t.head, attemptNum)
      if (completedAttempts.has(id)) return
      planned.push({
        id,
        kind,
        payload: {
          kind,
          repo: t.repo,
          pr: t.pr,
          ticket,
          head: t.head,
          base: t.base,
          attemptNumber: attemptNum,
          model: null,
          source: "decider",
          actionDetail,
          brief
        }
      })
    }

    if (!isMergedOrClosed && gateDec.verdict === "none") {
      addDeciderActivity("gate", "gate_check", jstate.open_prs[prKey]?.ticket ?? null, null)
    }
    if (!isMergedOrClosed && fixDec.action === "send-fix") {
      addDeciderActivity(
        "fix",
        fixDec.reason,
        jstate.open_prs[prKey]?.ticket ?? null,
        fixDec.brief
      )
    }
    if (landDec.action === "merge" || landDec.action === "close") {
      addDeciderActivity("land", landDec.action, landDec.ticket, null)
    }
  }

  return {
    activities: planned,
    targets,
    baseTs: Math.floor(maxTs) + 1
  }
}

export function makeSyntheticDryRunPlan(): ActivityPlanResult {
  const repo = "shyamsivakumar/mac-ops"
  const head = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  return {
    baseTs: 1765236000,
    targets: [{ repo, pr: 2196, head, base: "main" }],
    activities: [
      {
        id: formatActivityId("gate", repo, 2196, head, 1),
        kind: "gate",
        payload: {
          kind: "gate",
          repo,
          pr: 2196,
          ticket: 2196,
          head,
          base: "main",
          attemptNumber: 1,
          model: "claude-opus-5-5",
          source: "synthetic",
          actionDetail: "gate_check",
          brief: null
        }
      },
      {
        id: formatActivityId("land", repo, 2196, head, 1),
        kind: "land",
        payload: {
          kind: "land",
          repo,
          pr: 2196,
          ticket: 2196,
          head,
          base: "main",
          attemptNumber: 1,
          model: null,
          source: "synthetic",
          actionDetail: "merge",
          brief: null
        }
      }
    ]
  }
}

const makeActivityEvent = (
  ts: number,
  event: "activity_scheduled" | "activity_started" | "activity_heartbeat" | "activity_ended",
  activity: PlannedActivity,
  thread: string | null,
  data: Record<string, unknown>
): JournalEvent => ({
  v: JOURNAL_SCHEMA_VERSION,
  ts,
  event,
  actor: "shell",
  repo: activity.payload.repo,
  ticket: activity.payload.ticket,
  pr: activity.payload.pr,
  head: activity.payload.head,
  thread,
  attempt: activity.id,
  kind: activity.payload.kind,
  model: activity.payload.model,
  data
})

export function runShellActivity(
  activity: PlannedActivity,
  adapters: ShellAdapters,
  options?: {
    readonly dryRun?: boolean
    readonly baseTs?: number
    readonly configOverrides?: Partial<Record<ActivityKind, Partial<ActivityKindConfig>>>
  }
): Effect.Effect<ActivityExecutionRecord, ShellError> {
  const dryRun = options?.dryRun ?? true
  const baseTs = options?.baseTs ?? 1765236000
  const cfg = resolveKindConfig(activity.payload.kind, options?.configOverrides)
  const startedAtMs = Date.now()
  let threadId: string | null = null
  let attemptCount = 0
  let cancelNotified = false

  const notifyCancelOnce = (act: Activity<PlannedActivityPayload>): void | Promise<void> => {
    if (cancelNotified || !adapters.onCancel) return
    cancelNotified = true
    return adapters.onCancel(act)
  }

  const emit = (
    offset: number,
    event: "activity_scheduled" | "activity_started" | "activity_heartbeat" | "activity_ended",
    data: Record<string, unknown>
  ): Effect.Effect<JournalEvent, AdapterError> =>
    toAdapterEffect("appendJournalRow", activity.id, () =>
      adapters.appendJournalRow(makeActivityEvent(baseTs + offset, event, activity, threadId, data))
    )

  const runnerAdapter: ActivityAdapter<PlannedActivityPayload, { threadId: string | null }> = {
    execute: (act, signal) =>
      Effect.gen(function*() {
        attemptCount += 1
        const p = act.payload
        if (p.kind === "land") {
          yield* toAdapterEffect("gitStatus", act.id, () =>
            adapters.gitStatus(
              { activityId: act.id, repo: p.repo, head: p.head, base: p.base, dryRun },
              signal
            )
          )
          const gh = yield* toAdapterEffect("ghCheck", act.id, () =>
            adapters.ghCheck(
              {
                activityId: act.id,
                kind: p.kind,
                repo: p.repo,
                pr: p.pr ?? 1,
                head: p.head,
                base: p.base,
                action: p.actionDetail === "close" ? "close" : "merge",
                dryRun
              },
              signal
            )
          )
          if (!gh.ok) {
            return yield* new AdapterError({
              adapter: "ghCheck",
              activityId: act.id,
              message: gh.reason ?? "ghCheck returned ok=false"
            })
          }
          return { threadId: null }
        }

        if (p.kind === "gate" && p.pr !== null) {
          yield* toAdapterEffect("ghCheck", act.id, () =>
            adapters.ghCheck(
              {
                activityId: act.id,
                kind: p.kind,
                repo: p.repo,
                pr: p.pr!,
                head: p.head,
                base: p.base,
                action: "check",
                dryRun
              },
              signal
            )
          )
        } else {
          yield* toAdapterEffect("gitStatus", act.id, () =>
            adapters.gitStatus(
              { activityId: act.id, repo: p.repo, head: p.head, base: p.base, dryRun },
              signal
            )
          )
        }

        const launched = yield* toAdapterEffect("t3Launch", act.id, () =>
          adapters.t3Launch(
            {
              activityId: act.id,
              kind: p.kind,
              repo: p.repo,
              pr: p.pr,
              ticket: p.ticket,
              head: p.head,
              base: p.base,
              model: p.model,
              brief: p.brief,
              dryRun
            },
            signal
          )
        )
        threadId = launched.threadId
        if (launched.status === "failed") {
          return yield* new AdapterError({
            adapter: "t3Launch",
            activityId: act.id,
            message: launched.summary ?? "t3Launch returned status=failed"
          })
        }
        return { threadId: launched.threadId }
      }),
    onCancel: notifyCancelOnce
  }

  return Effect.gen(function*() {
    yield* emit(0, "activity_scheduled", {
      kind: activity.payload.kind,
      source: activity.payload.source,
      action: activity.payload.actionDetail,
      timeoutMs: cfg.timeoutMs
    })

    yield* emit(1, "activity_started", {
      kind: activity.payload.kind,
      attemptNum: activity.payload.attemptNumber,
      dryRun
    })

    let hbSeq = 0
    const hbFiber = yield* Effect.forkChild(
      Effect.forever(
        Effect.sleep(Duration.millis(cfg.heartbeatIntervalMs)).pipe(
          Effect.andThen(
            Effect.suspend(() => {
              hbSeq += 1
              return emit(2 + hbSeq * 0.01, "activity_heartbeat", {
                progress_signature: `${activity.payload.kind}:running:${hbSeq}`,
                elapsedMs: dryRun ? hbSeq * cfg.heartbeatIntervalMs : Date.now() - startedAtMs
              }).pipe(Effect.ignore)
            })
          )
        )
      )
    )

    const execExit = yield* Effect.exit(
      runActivity(activity, runnerAdapter, {
        timeoutMs: cfg.timeoutMs,
        retries: cfg.retries,
        retryDelayMs: cfg.retryDelayMs
      }).pipe(
        Effect.ensuring(Fiber.interrupt(hbFiber))
      )
    )

    const wallDurationMs = Math.max(0, Date.now() - startedAtMs)
    const eventDurationMs = dryRun ? 0 : wallDurationMs

    if (Exit.isSuccess(execExit)) {
      yield* emit(2, "activity_heartbeat", {
        progress_signature: `${activity.payload.kind}:${activity.payload.actionDetail}`,
        elapsedMs: eventDurationMs
      })
      yield* emit(3, "activity_ended", {
        outcome: "ok",
        attempts: attemptCount,
        durationMs: eventDurationMs
      })
      return {
        activityId: activity.id,
        kind: activity.payload.kind,
        repo: activity.payload.repo,
        pr: activity.payload.pr,
        head: activity.payload.head,
        outcome: "ok" as const,
        threadId: execExit.value.threadId,
        attempts: attemptCount,
        durationMs: eventDurationMs,
        errorTag: null,
        errorMessage: null
      }
    }

    const cause = execExit.cause
    const isInterrupt = Exit.hasInterrupts(execExit)
    const firstFail = cause.reasons.find(Cause.isFailReason)
    const rawErr: unknown = firstFail?.error
    const isTimeout = rawErr instanceof ActivityTimeoutError
    const outcome: ActivityOutcome = isTimeout
      ? "timed_out"
      : isInterrupt
        ? "interrupted"
        : "failed"

    const shellErr: ShellError =
      rawErr instanceof ActivityTimeoutError ||
      rawErr instanceof ActivityFailedError ||
      rawErr instanceof AdapterError
        ? rawErr
        : new ActivityFailedError({
            activityId: activity.id,
            attempts: Math.max(1, attemptCount),
            message: isInterrupt ? `Activity ${activity.id} interrupted` : "Activity failed",
            cause: rawErr
          })

    yield* Effect.uninterruptible(
      emit(3, "activity_ended", {
        outcome,
        attempts: Math.max(1, attemptCount),
        durationMs: eventDurationMs,
        reason: shellErr.message
      }).pipe(Effect.ignore)
    )

    return yield* Effect.fail(shellErr)
  }).pipe(
    Effect.onInterrupt(() =>
      Effect.uninterruptible(
        Effect.gen(function*() {
          if (adapters.onCancel && !cancelNotified) {
            yield* Effect.tryPromise({
              try: () => Promise.resolve(notifyCancelOnce(activity)),
              catch: () => undefined
            }).pipe(Effect.ignore)
          }
          yield* emit(3, "activity_ended", {
            outcome: "interrupted",
            attempts: Math.max(1, attemptCount),
            durationMs: dryRun ? 0 : Math.max(0, Date.now() - startedAtMs),
            reason: "fiber_interrupted"
          }).pipe(Effect.ignore)
        })
      )
    )
  )
}

export function runShell(
  activities: ReadonlyArray<PlannedActivity>,
  adapters: ShellAdapters,
  options?: ShellRunOptions
): Effect.Effect<ShellRunResult, ShellError> {
  const dryRun = options?.dryRun ?? true
  const maxInFlight = Math.min(
    DEFAULT_MAX_IN_FLIGHT,
    Math.max(1, options?.maxInFlight ?? DEFAULT_MAX_IN_FLIGHT)
  )
  const failFast = options?.failFast ?? false
  const baseTs = options?.baseTs ?? 1765236000

  return Effect.gen(function*() {
    const inFlightRef = yield* Ref.make(0)
    const peakRef = yield* Ref.make(0)
    const collectedEvents: Array<JournalEvent> = []

    const trackingAdapters: ShellAdapters = {
      ...adapters,
      appendJournalRow: (row) =>
        toAdapterEffect("appendJournalRow", typeof row.attempt === "string" ? row.attempt : "unknown", () =>
          adapters.appendJournalRow(row)
        ).pipe(
          Effect.tap((saved) =>
            Effect.sync(() => {
              collectedEvents.push(saved)
            })
          )
        )
    }

    const executeOne = (
      act: PlannedActivity,
      idx: number
    ): Effect.Effect<ActivityExecutionRecord, ShellError> =>
      Effect.acquireUseRelease(
        Effect.gen(function*() {
          const cur = yield* Ref.updateAndGet(inFlightRef, (n) => n + 1)
          yield* Ref.update(peakRef, (p) => (cur > p ? cur : p))
        }),
        () =>
          runShellActivity(act, trackingAdapters, {
            dryRun,
            baseTs: baseTs + idx * 10,
            configOverrides: options?.configOverrides
          }),
        () => Ref.update(inFlightRef, (n) => Math.max(0, n - 1))
      )

    if (failFast) {
      const executed = yield* Effect.forEach(activities, executeOne, { concurrency: maxInFlight })
      const peakInFlight = yield* Ref.get(peakRef)
      return {
        dryRun,
        planned: activities,
        executed,
        events: collectedEvents,
        concurrency: {
          maxInFlight,
          peakInFlight,
          total: executed.length,
          succeeded: executed.length,
          failed: 0
        }
      }
    }

    const executed = yield* Effect.forEach(
      activities,
      (act, idx) =>
        Effect.exit(executeOne(act, idx)).pipe(
          Effect.map((exit): ActivityExecutionRecord => {
            if (Exit.isSuccess(exit)) return exit.value
            const firstFail = exit.cause.reasons.find((r) => r._tag === "Fail")
            const err = firstFail && firstFail._tag === "Fail" ? firstFail.error : undefined
            const outcome: ActivityOutcome =
              err instanceof ActivityTimeoutError
                ? "timed_out"
                : Exit.hasInterrupts(exit)
                  ? "interrupted"
                  : "failed"
            return {
              activityId: act.id,
              kind: act.payload.kind,
              repo: act.payload.repo,
              pr: act.payload.pr,
              head: act.payload.head,
              outcome,
              threadId: null,
              attempts: 1,
              durationMs: 0,
              errorTag: err && typeof err === "object" && "_tag" in err ? String(err._tag) : "Error",
              errorMessage: err instanceof Error ? err.message : String(err ?? outcome)
            }
          })
        ),
      { concurrency: maxInFlight }
    )

    const peakInFlight = yield* Ref.get(peakRef)
    const succeeded = executed.filter((r) => r.outcome === "ok").length
    return {
      dryRun,
      planned: activities,
      executed,
      events: collectedEvents,
      concurrency: {
        maxInFlight,
        peakInFlight,
        total: executed.length,
        succeeded,
        failed: executed.length - succeeded
      }
    }
  })
}
