import { appendFile, mkdir, readFile, rename, unlink, writeFile } from "node:fs/promises"
import path from "node:path"
import { Cause, Duration, Effect, Exit, Fiber, Ref, Schema } from "effect"
import { makeAcpAdapter } from "./acp"
import * as fix from "./fix"
import * as gate from "./gate"
import { appendEvent, type JournalValidationError, type JournalWriteError } from "./journal"
import { JOURNAL_SCHEMA_VERSION, JournalEventSchema, type JournalEvent } from "./events.generated"
import { parse as parseJournalStream, state as foldJournalState, type CoercedEvent, type JournalState, type ParsedEventStream } from "./journal_views"
import * as land from "./land"
import { ActivityFailedError, ActivityTimeoutError, runActivity, type Activity, type ActivityAdapter, type ActivityError } from "./runner"
import { cmpStr, HEAD_RE, isRecord, REPO_RE, type UnknownRecord } from "./util"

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
  gate: { timeoutMs: 1_800_000, firstHeartbeatMs: 120_000, heartbeatIntervalMs: 300_000, retries: 2, retryDelayMs: 50 },
  fix: { timeoutMs: 3_600_000, firstHeartbeatMs: 120_000, heartbeatIntervalMs: 300_000, retries: 2, retryDelayMs: 50 },
  build: { timeoutMs: 8_100_000, firstHeartbeatMs: 120_000, heartbeatIntervalMs: 300_000, retries: 1, retryDelayMs: 50 },
  land: { timeoutMs: 300_000, firstHeartbeatMs: 60_000, heartbeatIntervalMs: 60_000, retries: 2, retryDelayMs: 25 }
}

export interface T3LaunchRequest {
  readonly activityId: string; readonly kind: ActivityKind; readonly repo: string; readonly pr: number | null
  readonly ticket: number | null; readonly head: string | null; readonly base: string | null
  readonly model: string | null; readonly brief: string | null; readonly dryRun: boolean
  readonly runner?: string | null; readonly cwd?: string | null
}
export interface T3LaunchResult { readonly threadId: string; readonly runId: string; readonly status: "started" | "ok" | "failed"; readonly summary?: string }
export interface GhCheckRequest {
  readonly activityId: string; readonly kind: ActivityKind; readonly repo: string; readonly pr: number
  readonly head: string | null; readonly base: string | null; readonly action: "check" | "merge" | "close"; readonly dryRun: boolean
}
export interface GhCheckResult {
  readonly ok: boolean; readonly head: string | null; readonly checksPassed?: boolean
  readonly mergeable?: boolean; readonly merged?: boolean; readonly closed?: boolean; readonly reason?: string
}
export interface GitStatusRequest { readonly activityId: string; readonly repo: string; readonly head: string | null; readonly base: string | null; readonly dryRun: boolean }
export interface GitStatusResult { readonly clean: boolean; readonly branch: string | null; readonly head: string | null }
export interface ShellAdapters {
  readonly t3Launch: (req: T3LaunchRequest, signal: AbortSignal) => Effect.Effect<T3LaunchResult, AdapterError> | Promise<T3LaunchResult>
  readonly ghCheck: (req: GhCheckRequest, signal: AbortSignal) => Effect.Effect<GhCheckResult, AdapterError> | Promise<GhCheckResult>
  readonly gitStatus: (req: GitStatusRequest, signal: AbortSignal) => Effect.Effect<GitStatusResult, AdapterError> | Promise<GitStatusResult>
  readonly appendJournalRow: (row: JournalEvent) => Effect.Effect<JournalEvent, AdapterError | JournalWriteError | JournalValidationError> | Promise<JournalEvent>
  readonly onCancel?: (activity: Activity<PlannedActivityPayload>) => void | Promise<void>
}
export interface PlannedActivityPayload {
  readonly kind: ActivityKind; readonly repo: string; readonly pr: number | null; readonly ticket: number | null
  readonly head: string | null; readonly base: string | null; readonly attemptNumber: number; readonly model: string | null
  readonly source: "action_planned" | "decider" | "synthetic"; readonly actionDetail: string; readonly brief: string | null
}
export type PlannedActivity = Activity<PlannedActivityPayload>
export type ActivityOutcome = "ok" | "failed" | "timed_out" | "interrupted"
export interface ActivityExecutionRecord {
  readonly activityId: string; readonly kind: ActivityKind; readonly repo: string; readonly pr: number | null
  readonly head: string | null; readonly outcome: ActivityOutcome; readonly threadId: string | null
  readonly attempts: number; readonly durationMs: number; readonly errorTag: string | null; readonly errorMessage: string | null
}
export interface ShellRunOptions {
  readonly dryRun?: boolean; readonly maxInFlight?: number; readonly failFast?: boolean; readonly baseTs?: number
  readonly configOverrides?: Partial<Record<ActivityKind, Partial<ActivityKindConfig>>>
}
export interface ShellRunResult {
  readonly dryRun: boolean; readonly planned: ReadonlyArray<PlannedActivity>; readonly executed: ReadonlyArray<ActivityExecutionRecord>
  readonly events: ReadonlyArray<JournalEvent>
  readonly concurrency: { readonly maxInFlight: number; readonly peakInFlight: number; readonly total: number; readonly succeeded: number; readonly failed: number }
}
export interface FakeAdaptersOptions {
  readonly dryRun?: boolean; readonly baseTs?: number; readonly delayMs?: number
  readonly failAttemptsById?: Readonly<Record<string, number>>; readonly hangIds?: ReadonlySet<string> | ReadonlyArray<string>
  readonly overrides?: Partial<ShellAdapters>
}
export interface FakeAdaptersBundle { readonly adapters: ShellAdapters; readonly emitted: Array<JournalEvent>; readonly cancelledIds: Array<string> }

const validateEvent = Schema.decodeUnknownEffect(JournalEventSchema)
const fmtErr = (cause: unknown): string => (cause instanceof Error ? cause.message : String(cause))

export function formatActivityId(kind: ActivityKind, repo: string, number: number, head: string | null, attempt = 1): string {
  const head7 = head && head.trim() !== "" && head.trim() !== "-" ? head.trim().slice(0, 7).toLowerCase() : "-"
  return `${kind}:${repo}#${number}:${head7}:a${attempt}`
}

export function resolveKindConfig(kind: ActivityKind, overrides?: Partial<Record<ActivityKind, Partial<ActivityKindConfig>>>): ActivityKindConfig {
  const b = DEFAULT_ACTIVITY_CONFIG[kind]
  const o = overrides?.[kind]
  return o
    ? {
        timeoutMs: Math.max(1, o.timeoutMs ?? b.timeoutMs),
        firstHeartbeatMs: Math.max(1, o.firstHeartbeatMs ?? b.firstHeartbeatMs),
        heartbeatIntervalMs: Math.max(1, o.heartbeatIntervalMs ?? b.heartbeatIntervalMs),
        retries: Math.max(0, o.retries ?? b.retries),
        retryDelayMs: Math.max(1, o.retryDelayMs ?? b.retryDelayMs)
      }
    : b
}

const toAdapterEffect = <T>(
  adapter: string,
  activityId: string,
  thunk: () => Effect.Effect<T, AdapterError | JournalWriteError | JournalValidationError> | Promise<T>
): Effect.Effect<T, AdapterError> =>
  Effect.suspend(() => {
    const wrap = (err: unknown) => (err instanceof AdapterError ? err : new AdapterError({ adapter, activityId, message: fmtErr(err), cause: err }))
    const res = thunk()
    return Effect.isEffect(res) ? res.pipe(Effect.mapError(wrap)) : Effect.tryPromise({ try: () => res, catch: wrap })
  })

const abortableSleep = (ms: number, signal: AbortSignal): Promise<void> => {
  if (ms <= 0) return Promise.resolve()
  if (signal.aborted) return Promise.reject(new Error("aborted"))
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => { signal.removeEventListener("abort", onAbort); resolve() }, ms)
    const onAbort = () => { clearTimeout(timer); reject(new Error("aborted")) }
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
      await new Promise<void>((_, reject) => {
        if (signal.aborted) return reject(new Error(`aborted ${activityId}`))
        signal.addEventListener("abort", () => reject(new Error(`aborted ${activityId}`)), { once: true })
      })
    }
    if (delayMs > 0) await abortableSleep(delayMs, signal)
    const failCount = failTargets[activityId] ?? 0
    if (failCount > 0) {
      const n = (attemptsById.get(activityId) ?? 0) + 1
      attemptsById.set(activityId, n)
      if (n <= failCount) throw new Error(`simulated transient failure #${n} for ${activityId}`)
    }
  }

  const baseAdapters: ShellAdapters = {
    t3Launch: async (req, signal) => {
      await maybeFailOrHang(req.activityId, signal)
      return { threadId: `t3-${req.activityId}`, runId: `run-${req.activityId}`, status: "ok", summary: `dry-run ${req.kind} ${req.repo}#${req.pr ?? req.ticket ?? 0}` }
    },
    ghCheck: async (req, signal) => {
      await maybeFailOrHang(req.activityId, signal)
      return { ok: true, head: req.head, checksPassed: true, mergeable: true, merged: req.action === "merge", closed: req.action === "close", reason: `dry_run_${req.action}` }
    },
    gitStatus: async (req, signal) => {
      if (delayMs > 0) await abortableSleep(Math.min(delayMs, 5), signal)
      return { clean: true, branch: req.base ?? "main", head: req.head }
    },
    appendJournalRow: (row) =>
      validateEvent(row).pipe(
        Effect.mapError((err) => new AdapterError({ adapter: "appendJournalRow", activityId: typeof row.attempt === "string" ? row.attempt : "unknown", message: `Invalid journal event: ${err.message}`, cause: err })),
        Effect.map((v) => {
          seq += 1
          const norm: JournalEvent = { v: v.v ?? JOURNAL_SCHEMA_VERSION, ...v, data: { ...(v.data ?? {}), seq } }
          emitted.push(norm)
          return norm
        })
      ),
    onCancel: (activity) => { cancelledIds.push(activity.id) }
  }
  return { adapters: { ...baseAdapters, ...(opts?.overrides ?? {}) }, emitted, cancelledIds }
}

export function makeLiveJournalAdapters(journalFilePath: string, base: Omit<ShellAdapters, "appendJournalRow">): ShellAdapters {
  return { ...base, appendJournalRow: (row) => appendEvent(journalFilePath, row) }
}

export const DEFAULT_GH_BIN = process.env.COORD_GH_BIN ?? "gh"
export const DEFAULT_T3_BIN = process.env.COORDQ_T3MCP ?? "t3mcp"
export const DEFAULT_CMD_TIMEOUT_MS = 60_000
export const LIVE_T3_STATUSES: ReadonlySet<string> = new Set(["running", "starting", "queued", "preparing", "waiting"])
const SESSION_ID_RE = /^[A-Za-z0-9_.:%-]{1,256}$/
export const validSessionId = (v: unknown): string | null => (typeof v === "string" && !v.startsWith("-") && SESSION_ID_RE.test(v) ? v : null)

export interface CmdResult { readonly code: number; readonly stdout: string; readonly stderr: string }

export async function runSubprocess(
  argv: ReadonlyArray<string>,
  opts?: { readonly cwd?: string; readonly stdin?: string; readonly timeoutMs?: number; readonly signal?: AbortSignal }
): Promise<CmdResult> {
  const timeoutMs = opts?.timeoutMs ?? DEFAULT_CMD_TIMEOUT_MS
  const controller = new AbortController()
  const onParentAbort = () => controller.abort()
  opts?.signal?.addEventListener("abort", onParentAbort, { once: true })
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  try {
    const proc = Bun.spawn([...argv], { cwd: opts?.cwd, stdin: opts?.stdin !== undefined ? new TextEncoder().encode(opts.stdin) : undefined, stdout: "pipe", stderr: "pipe", signal: controller.signal })
    const [stdout, stderr, code] = await Promise.all([new Response(proc.stdout).text(), new Response(proc.stderr).text(), proc.exited])
    return { code, stdout, stderr }
  } catch (cause) {
    return { code: 1, stdout: "", stderr: controller.signal.aborted ? `${argv[0] ?? "cmd"} aborted or timed out after ${timeoutMs}ms` : fmtErr(cause) }
  } finally {
    clearTimeout(timer)
    opts?.signal?.removeEventListener("abort", onParentAbort)
  }
}

export async function runGh(args: ReadonlyArray<string>, opts?: { readonly ghBin?: string; readonly timeoutMs?: number; readonly signal?: AbortSignal }): Promise<readonly [number, string]> {
  const res = await runSubprocess([opts?.ghBin ?? DEFAULT_GH_BIN, ...args], opts)
  return [res.code, (res.code === 0 ? res.stdout : res.stderr || res.stdout).trim()]
}

export async function runT3(tool: string, args: UnknownRecord, opts?: { readonly t3Bin?: string; readonly timeoutMs?: number; readonly signal?: AbortSignal }): Promise<readonly [number, string]> {
  const res = await runSubprocess([opts?.t3Bin ?? DEFAULT_T3_BIN, "call", tool, "-"], { stdin: JSON.stringify(args), timeoutMs: opts?.timeoutMs, signal: opts?.signal })
  return [res.code, (res.code === 0 ? res.stdout : res.stderr || res.stdout).trim()]
}

export interface T3SessionStatus {
  readonly sessionId: string; readonly status: string; readonly active: boolean; readonly settled: boolean
  readonly title: string; readonly projectId: string | null; readonly updatedAt: number | null; readonly runner: string; readonly isLive: boolean
}
export interface T3Adapter {
  readonly name: string
  readonly list: (signal?: AbortSignal) => Promise<Record<string, T3SessionStatus>>
  readonly start: (req: { readonly attempt: string; readonly title: string; readonly brief: string; readonly runtimeMode?: string; readonly projectId?: string | null; readonly modelSelection?: UnknownRecord | null; readonly workspaceStrategy?: UnknownRecord | null; readonly kind?: string; readonly repo?: string | null; readonly ticket?: number | null; readonly pr?: number | null; readonly head?: string | null; readonly cwd?: string | null; readonly base?: string | null; readonly branch?: string | null; readonly checkout?: string | null; readonly allowedPaths?: ReadonlyArray<string> | null; readonly uiVisual?: boolean }, signal?: AbortSignal) => Promise<string>
  readonly send: (sessionId: string, text: string, requestId?: string | null, signal?: AbortSignal) => Promise<string>
  readonly status: (sessionId: string, signal?: AbortSignal) => Promise<T3SessionStatus>
  readonly stop: (sessionId: string, signal?: AbortSignal) => Promise<string>
}

const parseIsoTsSec = (val: unknown): number | null => {
  if (typeof val === "number" && Number.isFinite(val)) return val
  if (typeof val !== "string" || !val.trim()) return null
  const ms = Date.parse(val.trim())
  return Number.isFinite(ms) ? ms / 1000 : null
}

export const extractThreadId = (raw: string): string | null => {
  try {
    const obj = raw ? (JSON.parse(raw) as UnknownRecord) : null
    if (!isRecord(obj)) return null
    const thr = isRecord(obj.thread) ? obj.thread : null
    for (const cand of [obj.threadId, thr?.threadId, obj.id]) {
      const tid = validSessionId(cand)
      if (tid) return tid
    }
    return null
  } catch { return null }
}

export function makeT3Adapter(opts?: {
  readonly name?: string
  readonly t3Fn?: (tool: string, args: UnknownRecord, signal?: AbortSignal) => Promise<readonly [number, string]>
  readonly t3Bin?: string; readonly timeoutMs?: number
}): T3Adapter {
  const name = opts?.name ?? "t3"
  const callT3 = opts?.t3Fn ?? ((tool: string, args: UnknownRecord, signal?: AbortSignal) => runT3(tool, args, { t3Bin: opts?.t3Bin, timeoutMs: opts?.timeoutMs, signal }))
  const reqTid = (sid: string): string => { const tid = validSessionId(sid); if (!tid) throw new Error("invalid thread id"); return tid }

  return {
    name,
    async start(req, signal) {
      const args: UnknownRecord = { title: req.title, message: req.brief, runtimeMode: req.runtimeMode ?? "full-access", clientRequestId: req.attempt }
      if (req.projectId) args.projectId = req.projectId
      if (req.modelSelection) args.modelSelection = req.modelSelection
      if (req.workspaceStrategy) args.workspaceStrategy = req.workspaceStrategy
      const [rc, out] = await callT3("t3_thread_launch", args, signal)
      if (rc !== 0) throw new Error(out || `t3_thread_launch exited ${rc}`)
      const tid = extractThreadId(out)
      if (!tid) throw new Error("missing_thread_id_in_launch_response")
      return tid
    },
    async send(sessionId, text, requestId, signal) {
      const args: UnknownRecord = { threadId: reqTid(sessionId), message: text, ...(requestId ? { clientRequestId: requestId } : {}) }
      const [rc, out] = await callT3("t3_thread_send", args, signal)
      if (rc !== 0) throw new Error(out || `t3_thread_send exited ${rc}`)
      return out
    },
    async stop(sessionId, signal) {
      const [rc, out] = await callT3("t3_thread_organize", { threadId: reqTid(sessionId), action: "settle" }, signal)
      if (rc !== 0) throw new Error(out || `t3_thread_organize exited ${rc}`)
      return out
    },
    async status(sessionId, signal) {
      const tid = reqTid(sessionId)
      const [rc, out] = await callT3("t3_thread_read", { threadId: tid, limit: 1 }, signal)
      if (rc !== 0) throw new Error(out || `t3_thread_read exited ${rc}`)
      let obj: UnknownRecord
      try { obj = out ? (JSON.parse(out) as UnknownRecord) : {} } catch { throw new Error("t3_thread_read returned malformed JSON") }
      const th = isRecord(obj.thread) ? obj.thread : {}
      const st = String(th.status ?? "")
      const active = Boolean(th.activeRunId) || LIVE_T3_STATUSES.has(st)
      return { sessionId: tid, status: st, active, settled: Boolean(th.settled), title: String(th.title ?? ""), projectId: typeof th.projectId === "string" ? th.projectId : null, updatedAt: parseIsoTsSec(th.updatedAt), runner: name, isLive: active }
    },
    async list(signal) {
      const unsettled: Record<string, T3SessionStatus> = {}
      let cursor: unknown = null
      for (let page = 0; page < 10; page += 1) {
        const [rc, out] = await callT3("t3_thread_list", { allProjects: true, settled: false, limit: 200, ...(cursor !== null && cursor !== undefined ? { cursor } : {}) }, signal)
        if (rc !== 0) throw new Error(`t3 current state read failed: ${out.slice(0, 200) || `exit ${rc}`}`)
        let td: UnknownRecord
        try { td = JSON.parse(out) as UnknownRecord } catch { throw new Error("t3 current state returned malformed JSON") }
        if (!isRecord(td) || !Array.isArray(td.threads)) throw new Error("t3 current state missing threads list")
        for (const thr of td.threads as Array<UnknownRecord>) {
          const tid = isRecord(thr) ? validSessionId(thr.threadId) : null
          if (!tid || typeof thr.settled !== "boolean" || typeof thr.status !== "string" || !thr.status) throw new Error("t3 current state malformed thread row")
          if (!thr.settled) {
            const active = LIVE_T3_STATUSES.has(thr.status)
            unsettled[tid] = { sessionId: tid, status: thr.status, active, settled: false, title: String(thr.title ?? ""), projectId: typeof thr.projectId === "string" ? thr.projectId : null, updatedAt: parseIsoTsSec(thr.updatedAt), runner: name, isLive: active }
          }
        }
        cursor = td.nextCursor ?? null
        if (cursor === null || cursor === undefined) return unsettled
      }
      throw new Error("t3 current state truncated (>10 pages)")
    }
  }
}

export const journalTargetFile = (basePath: string, tsSec: number): string => {
  if (basePath.endsWith(".jsonl")) return basePath
  const d = new Date(tsSec * 1000)
  return path.join(basePath, `events-${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, "0")}.jsonl`)
}

export async function appendJournalRows(basePath: string, rows: ReadonlyArray<UnknownRecord>): Promise<void> {
  if (rows.length === 0) return
  const byTarget = new Map<string, Array<string>>()
  const nowSec = Date.now() / 1000
  for (const row of rows) {
    const target = journalTargetFile(basePath, typeof row.ts === "number" && Number.isFinite(row.ts) ? row.ts : nowSec)
    const list = byTarget.get(target) ?? []
    list.push(`${JSON.stringify(row)}\n`)
    byTarget.set(target, list)
  }
  for (const [target, lines] of byTarget.entries()) {
    await mkdir(path.dirname(target), { recursive: true })
    await appendFile(target, lines.join(""), "utf8")
  }
}

export async function readBoardItems(boardPath: string): Promise<Array<UnknownRecord> | null> {
  try {
    const parsed = JSON.parse(await readFile(boardPath, "utf8")) as UnknownRecord
    return isRecord(parsed) && Array.isArray(parsed.items) ? parsed.items.filter(isRecord) : null
  } catch (err) {
    return (err as NodeJS.ErrnoException)?.code === "ENOENT" ? [] : null
  }
}

type BoardCardEntry = { readonly id: string; readonly legacy_ids: ReadonlyArray<string>; readonly toBoard: UnknownRecord }

export function reconcileBoard(
  existing: ReadonlyArray<UnknownRecord>,
  cards: ReadonlyArray<BoardCardEntry>,
  withdrawals: ReadonlyArray<{ readonly id: string }>
): { readonly items: Array<UnknownRecord>; readonly changed: boolean } {
  const withdrawn = new Set(withdrawals.map((w) => w.id))
  const legacy = new Map<string, string>()
  const desired = new Map<string, UnknownRecord>()
  for (const c of cards) {
    desired.set(c.id, c.toBoard)
    for (const lid of c.legacy_ids) legacy.set(lid, c.id)
  }
  const kept: Array<UnknownRecord> = []
  const placed = new Set<string>()
  for (const item of existing) {
    if (typeof item.id !== "string") { kept.push(item); continue }
    if (withdrawn.has(item.id)) continue
    const mapped = legacy.get(item.id) ?? item.id
    const want = desired.get(mapped)
    if (want) { if (!placed.has(mapped)) { kept.push(want); placed.add(mapped) } }
    else kept.push(item)
  }
  for (const c of cards) if (!placed.has(c.id)) { kept.push(c.toBoard); placed.add(c.id) }
  return { items: kept, changed: JSON.stringify(kept) !== JSON.stringify(existing) }
}

export async function syncBoardFile(boardPath: string, cards: ReadonlyArray<BoardCardEntry>, withdrawals: ReadonlyArray<{ readonly id: string }>, nowSec: number): Promise<boolean> {
  await mkdir(path.dirname(boardPath), { recursive: true })
  const existing = await readBoardItems(boardPath)
  if (existing === null) throw new Error(`unreadable or malformed board file: ${boardPath}`)
  const { items, changed } = reconcileBoard(existing, cards, withdrawals)
  if (!changed) return false
  const updated = new Date(nowSec * 1000).toISOString().replace(/\.\d{3}Z$/, "Z")
  const tmpPath = path.join(path.dirname(boardPath), `.${path.basename(boardPath)}.${process.pid}.${Date.now()}.tmp`)
  try {
    await writeFile(tmpPath, `${JSON.stringify({ updated, items }, null, 2)}\n`, "utf8")
    await rename(tmpPath, boardPath)
    return true
  } catch (err) {
    await unlink(tmpPath).catch(() => undefined)
    throw err
  }
}

export function makeRealAdapters(opts?: { readonly journalPath: string; readonly ghBin?: string; readonly t3Bin?: string; readonly repoDir?: string; readonly acpStateDir?: string; readonly acpInboxDir?: string; readonly acpStatePath?: string; readonly acpRunner?: string }): ShellAdapters {
  const t3 = makeT3Adapter({ t3Bin: opts?.t3Bin })
  const acp = makeAcpAdapter({ stateDir: opts?.acpStateDir, inboxDir: opts?.acpInboxDir, statePath: opts?.acpStatePath, runnerName: opts?.acpRunner })
  return {
    t3Launch: async (req, signal) => {
      if (req.dryRun) return { threadId: `t3-${req.activityId}`, runId: `run-${req.activityId}`, status: "ok", summary: "dry-run" }
      const launcher = req.runner === "acp" ? acp : t3
      const tid = await launcher.start({
        attempt: req.activityId,
        title: `${req.kind} ${req.repo}#${req.pr ?? req.ticket ?? 0}`,
        brief: req.brief ?? `${req.kind} ${req.repo}#${req.pr ?? req.ticket ?? 0}`,
        kind: req.kind,
        repo: req.repo,
        ticket: req.ticket,
        pr: req.pr,
        head: req.head,
        cwd: req.cwd ?? null,
        modelSelection: req.model ? { model: req.model } : null
      }, signal)
      return { threadId: tid, runId: tid, status: "started" }
    },
    ghCheck: async (req, signal) => {
      if (!REPO_RE.test(req.repo) || (req.head && !HEAD_RE.test(req.head))) return { ok: false, head: req.head, reason: "invalid_repo_or_head" }
      if (req.dryRun) return { ok: true, head: req.head, checksPassed: true, mergeable: true, reason: `dry_run_${req.action}` }
      if (req.action === "merge") {
        if (!req.head) return { ok: false, head: null, reason: "missing_head" }
        const [rc, out] = await runGh(["pr", "merge", String(req.pr), "-R", req.repo, "--squash", "--match-head-commit", req.head], { ghBin: opts?.ghBin, signal })
        return { ok: rc === 0, head: req.head, merged: rc === 0, reason: out }
      }
      if (req.action === "close") {
        const [rc, out] = await runGh(["issue", "close", String(req.pr), "-R", req.repo], { ghBin: opts?.ghBin, signal })
        return { ok: rc === 0, head: req.head, closed: rc === 0, reason: out }
      }
      const [rc, out] = await runGh(["pr", "view", String(req.pr), "-R", req.repo, "--json", "state,headRefOid,baseRefName,mergeable"], { ghBin: opts?.ghBin, signal })
      if (rc !== 0) return { ok: false, head: req.head, reason: out }
      try {
        const v = JSON.parse(out) as UnknownRecord
        return { ok: true, head: typeof v.headRefOid === "string" ? v.headRefOid : req.head, mergeable: v.mergeable === "MERGEABLE", reason: String(v.state ?? "OPEN") }
      } catch { return { ok: false, head: req.head, reason: "malformed_gh_json" } }
    },
    gitStatus: async (req, signal) => {
      if (req.dryRun) return { clean: true, branch: req.base ?? "main", head: req.head }
      const cwd = opts?.repoDir ?? process.cwd()
      const [st, hd] = await Promise.all([runSubprocess(["git", "-C", cwd, "status", "--porcelain"], { signal }), runSubprocess(["git", "-C", cwd, "rev-parse", "--abbrev-ref", "HEAD"], { signal })])
      return { clean: st.code === 0 && st.stdout.trim() === "", branch: hd.code === 0 ? hd.stdout.trim() : req.base, head: req.head }
    },
    appendJournalRow: (row) => appendEvent(journalTargetFile(opts?.journalPath ?? ".", typeof row.ts === "number" ? row.ts : Date.now() / 1000), row)
  }
}

export interface TargetRef { readonly repo: string; readonly pr: number; readonly head: string; readonly base: string | null }

export function collectReplayTargets(jstate: JournalState, stream: ParsedEventStream): Array<TargetRef> {
  const targets = new Map<string, TargetRef>()
  const prBases = new Map<string, string | null>()
  for (const prMap of [jstate.open_prs, jstate.merged_prs, jstate.closed_prs]) {
    for (const [, pv] of Object.entries(prMap).sort(([a], [b]) => cmpStr(a, b))) {
      prBases.set(`${pv.repo}#${pv.pr}`, pv.base)
      const heads = pv.head && !pv.heads.includes(pv.head) ? [...pv.heads, pv.head] : [...pv.heads]
      for (const head of heads) targets.set(`${pv.repo}#${pv.pr}@${head}`, { repo: pv.repo, pr: pv.pr, head, base: pv.base })
    }
  }
  for (const ev of stream.events) {
    if (ev.repo && ev.pr !== null && ev.head) {
      const k = `${ev.repo}#${ev.pr}@${ev.head}`
      if (!targets.has(k)) targets.set(k, { repo: ev.repo, pr: ev.pr, head: ev.head, base: prBases.get(`${ev.repo}#${ev.pr}`) ?? null })
    }
  }
  return Array.from(targets.entries()).sort(([a], [b]) => cmpStr(a, b)).map(([, ref]) => ref)
}

const normalizePlannedKind = (raw: unknown): ActivityKind | null => {
  if (typeof raw !== "string") return null
  const low = raw.trim().toLowerCase()
  if (low === "gate" || low === "fix" || low === "build" || low === "land") return low
  return low === "merge" || low === "close" ? "land" : low === "send-fix" ? "fix" : null
}

const ATTEMPT_NUM_RE = /:a([1-9][0-9]*)$/
const computeNextAttemptMap = (events: ReadonlyArray<CoercedEvent>): Map<string, number> => {
  const maxAttempt = new Map<string, number>()
  const endedOutcome = new Map<string, string>()
  for (const ev of events) {
    if (typeof ev.attempt !== "string") continue
    if (ev.event === "activity_ended") endedOutcome.set(ev.attempt, typeof ev.data.outcome === "string" ? ev.data.outcome : "")
    const m = ATTEMPT_NUM_RE.exec(ev.attempt)
    if (!m?.[1]) continue
    const prefix = ev.attempt.slice(0, ev.attempt.length - m[0].length)
    const num = Number.parseInt(m[1], 10)
    if (num > (maxAttempt.get(prefix) ?? 0)) maxAttempt.set(prefix, num)
  }
  const next = new Map<string, number>()
  for (const [prefix, maxN] of maxAttempt) next.set(prefix, endedOutcome.get(`${prefix}:a${maxN}`) ? maxN + 1 : maxN)
  return next
}

export interface ActivityPlanResult { readonly activities: ReadonlyArray<PlannedActivity>; readonly targets: ReadonlyArray<TargetRef>; readonly baseTs: number }

export function planActivitiesFromJournal(eventsOrStream: Iterable<unknown> | ParsedEventStream): ActivityPlanResult {
  const stream =
    typeof eventsOrStream === "object" && eventsOrStream !== null && "events" in eventsOrStream && "unknown" in eventsOrStream
      ? (eventsOrStream as ParsedEventStream)
      : parseJournalStream(Array.from(eventsOrStream, (item) => (typeof item === "string" ? item : JSON.stringify(item))))
  const jstate = foldJournalState(stream)
  const targets = collectReplayTargets(jstate, stream)
  const nextAttemptMap = computeNextAttemptMap(stream.events)
  const completedAttempts = new Set<string>()
  let maxTs = 1765236000
  for (const ev of stream.events) {
    if (ev.ts > maxTs) maxTs = ev.ts
    if (ev.event === "activity_ended" && typeof ev.attempt === "string") completedAttempts.add(ev.attempt)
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
    const prefix = `${kind}:${ev.repo}#${num}:${ev.head ? ev.head.slice(0, 7).toLowerCase() : "-"}`
    const attemptNumber = nextAttemptMap.get(prefix) ?? 1
    const id = typeof ev.attempt === "string" && ev.attempt.length > 0 ? ev.attempt : formatActivityId(kind, ev.repo, num, ev.head, attemptNumber)
    if (completedAttempts.has(id)) continue
    coveredKeys.add(`${kind}:${ev.repo}#${num}@${ev.head ?? "-"}`)
    planned.push({ id, kind, payload: { kind, repo: ev.repo, pr: ev.pr, ticket: ev.ticket, head: ev.head, base: typeof ev.data.base === "string" ? ev.data.base : null, attemptNumber, model: ev.model, source: "action_planned", actionDetail: typeof ev.data.action === "string" ? ev.data.action : kind, brief: typeof ev.data.brief === "string" ? ev.data.brief : null } })
  }
  for (const t of targets) {
    const pk = `${t.repo}#${t.pr}`
    if (targetsWithExplicitPlan.has(pk)) continue
    const closed = Boolean(jstate.merged_prs[pk] || jstate.closed_prs[pk])
    const gateDec = gate.decide(stream.events, t.repo, t.pr, t.head, { base: t.base })
    const fixDec = fix.decide(stream.events, { repo: t.repo, pr: t.pr, head: t.head, base: t.base })
    const landDec = land.decide(stream.events, t.repo, t.pr, { head: t.head, base: t.base })
    const addAct = (kind: ActivityKind, actionDetail: string, ticket: number | null, brief: string | null) => {
      const ck = `${kind}:${t.repo}#${t.pr}@${t.head}`
      if (coveredKeys.has(ck)) return
      coveredKeys.add(ck)
      const attemptNumber = nextAttemptMap.get(`${kind}:${t.repo}#${t.pr}:${t.head.slice(0, 7).toLowerCase()}`) ?? 1
      const id = formatActivityId(kind, t.repo, t.pr, t.head, attemptNumber)
      if (!completedAttempts.has(id)) planned.push({ id, kind, payload: { kind, repo: t.repo, pr: t.pr, ticket, head: t.head, base: t.base, attemptNumber, model: null, source: "decider", actionDetail, brief } })
    }
    if (!closed && gateDec.verdict === "none") addAct("gate", "gate_check", jstate.open_prs[pk]?.ticket ?? null, null)
    if (!closed && fixDec.action === "send-fix") addAct("fix", fixDec.reason, jstate.open_prs[pk]?.ticket ?? null, fixDec.brief)
    if (landDec.action === "merge" || landDec.action === "close") addAct("land", landDec.action, landDec.ticket, null)
  }
  return { activities: planned, targets, baseTs: Math.floor(maxTs) + 1 }
}

export function makeSyntheticDryRunPlan(): ActivityPlanResult {
  const repo = "shyamsivakumar/mac-ops"
  const head = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  return {
    baseTs: 1765236000,
    targets: [{ repo, pr: 2196, head, base: "main" }],
    activities: [
      { id: formatActivityId("gate", repo, 2196, head, 1), kind: "gate", payload: { kind: "gate", repo, pr: 2196, ticket: 2196, head, base: "main", attemptNumber: 1, model: "claude-opus-5-5", source: "synthetic", actionDetail: "gate_check", brief: null } },
      { id: formatActivityId("land", repo, 2196, head, 1), kind: "land", payload: { kind: "land", repo, pr: 2196, ticket: 2196, head, base: "main", attemptNumber: 1, model: null, source: "synthetic", actionDetail: "merge", brief: null } }
    ]
  }
}

export function runShellActivity(
  activity: PlannedActivity,
  adapters: ShellAdapters,
  options?: { readonly dryRun?: boolean; readonly baseTs?: number; readonly configOverrides?: Partial<Record<ActivityKind, Partial<ActivityKindConfig>>> }
): Effect.Effect<ActivityExecutionRecord, ShellError> {
  const dryRun = options?.dryRun ?? true
  const baseTs = options?.baseTs ?? 1765236000
  const cfg = resolveKindConfig(activity.payload.kind, options?.configOverrides)
  const startedAtMs = Date.now()
  let threadId: string | null = null
  let attemptCount = 0
  let cancelNotified = false
  const notifyCancelOnce = (act: Activity<PlannedActivityPayload>): void | Promise<void> => {
    if (!cancelNotified && adapters.onCancel) { cancelNotified = true; return adapters.onCancel(act) }
  }
  const emit = (offset: number, event: "activity_scheduled" | "activity_started" | "activity_heartbeat" | "activity_ended", data: UnknownRecord): Effect.Effect<JournalEvent, AdapterError> =>
    toAdapterEffect("appendJournalRow", activity.id, () =>
      adapters.appendJournalRow({ v: JOURNAL_SCHEMA_VERSION, ts: baseTs + offset, event, actor: "shell", repo: activity.payload.repo, ticket: activity.payload.ticket, pr: activity.payload.pr, head: activity.payload.head, thread: threadId, attempt: activity.id, kind: activity.payload.kind, model: activity.payload.model, data })
    )

  const runnerAdapter: ActivityAdapter<PlannedActivityPayload, { threadId: string | null }> = {
    execute: (act, signal) =>
      Effect.gen(function*() {
        attemptCount += 1
        const p = act.payload
        if (p.kind === "land") {
          yield* toAdapterEffect("gitStatus", act.id, () => adapters.gitStatus({ activityId: act.id, repo: p.repo, head: p.head, base: p.base, dryRun }, signal))
          const gh = yield* toAdapterEffect("ghCheck", act.id, () => adapters.ghCheck({ activityId: act.id, kind: p.kind, repo: p.repo, pr: p.pr ?? 1, head: p.head, base: p.base, action: p.actionDetail === "close" ? "close" : "merge", dryRun }, signal))
          if (!gh.ok) return yield* new AdapterError({ adapter: "ghCheck", activityId: act.id, message: gh.reason ?? "ghCheck returned ok=false" })
          return { threadId: null }
        }
        if (p.kind === "gate" && p.pr !== null) {
          yield* toAdapterEffect("ghCheck", act.id, () => adapters.ghCheck({ activityId: act.id, kind: p.kind, repo: p.repo, pr: p.pr!, head: p.head, base: p.base, action: "check", dryRun }, signal))
        } else {
          yield* toAdapterEffect("gitStatus", act.id, () => adapters.gitStatus({ activityId: act.id, repo: p.repo, head: p.head, base: p.base, dryRun }, signal))
        }
        const launched = yield* toAdapterEffect("t3Launch", act.id, () => adapters.t3Launch({ activityId: act.id, kind: p.kind, repo: p.repo, pr: p.pr, ticket: p.ticket, head: p.head, base: p.base, model: p.model, brief: p.brief, dryRun }, signal))
        threadId = launched.threadId
        if (launched.status === "failed") return yield* new AdapterError({ adapter: "t3Launch", activityId: act.id, message: launched.summary ?? "t3Launch returned status=failed" })
        return { threadId: launched.threadId }
      }),
    onCancel: notifyCancelOnce
  }

  return Effect.gen(function*() {
    yield* emit(0, "activity_scheduled", { kind: activity.payload.kind, source: activity.payload.source, action: activity.payload.actionDetail, timeoutMs: cfg.timeoutMs })
    yield* emit(1, "activity_started", { kind: activity.payload.kind, attemptNum: activity.payload.attemptNumber, dryRun })
    let hbSeq = 0
    const hbFiber = yield* Effect.forkChild(Effect.forever(Effect.sleep(Duration.millis(cfg.heartbeatIntervalMs)).pipe(Effect.andThen(Effect.suspend(() => {
      hbSeq += 1
      return emit(2 + hbSeq * 0.01, "activity_heartbeat", { progress_signature: `${activity.payload.kind}:running:${hbSeq}`, elapsedMs: dryRun ? hbSeq * cfg.heartbeatIntervalMs : Date.now() - startedAtMs }).pipe(Effect.ignore)
    })))))
    const execExit = yield* Effect.exit(runActivity(activity, runnerAdapter, { timeoutMs: cfg.timeoutMs, retries: cfg.retries, retryDelayMs: cfg.retryDelayMs }).pipe(Effect.ensuring(Fiber.interrupt(hbFiber))))
    const eventDurationMs = dryRun ? 0 : Math.max(0, Date.now() - startedAtMs)
    if (Exit.isSuccess(execExit)) {
      yield* emit(2, "activity_heartbeat", { progress_signature: `${activity.payload.kind}:${activity.payload.actionDetail}`, elapsedMs: eventDurationMs })
      yield* emit(3, "activity_ended", { outcome: "ok", attempts: attemptCount, durationMs: eventDurationMs })
      return { activityId: activity.id, kind: activity.payload.kind, repo: activity.payload.repo, pr: activity.payload.pr, head: activity.payload.head, outcome: "ok" as const, threadId: execExit.value.threadId, attempts: attemptCount, durationMs: eventDurationMs, errorTag: null, errorMessage: null }
    }
    const isInterrupt = Exit.hasInterrupts(execExit)
    const rawErr: unknown = execExit.cause.reasons.find(Cause.isFailReason)?.error
    const outcome: ActivityOutcome = rawErr instanceof ActivityTimeoutError ? "timed_out" : isInterrupt ? "interrupted" : "failed"
    const shellErr: ShellError = rawErr instanceof ActivityTimeoutError || rawErr instanceof ActivityFailedError || rawErr instanceof AdapterError
      ? rawErr : new ActivityFailedError({ activityId: activity.id, attempts: Math.max(1, attemptCount), message: isInterrupt ? `Activity ${activity.id} interrupted` : "Activity failed", cause: rawErr })
    yield* Effect.uninterruptible(emit(3, "activity_ended", { outcome, attempts: Math.max(1, attemptCount), durationMs: eventDurationMs, reason: shellErr.message }).pipe(Effect.ignore))
    return yield* Effect.fail(shellErr)
  }).pipe(Effect.onInterrupt(() => Effect.uninterruptible(Effect.gen(function*() {
    if (adapters.onCancel && !cancelNotified) yield* Effect.tryPromise({ try: () => Promise.resolve(notifyCancelOnce(activity)), catch: () => undefined }).pipe(Effect.ignore)
    yield* emit(3, "activity_ended", { outcome: "interrupted", attempts: Math.max(1, attemptCount), durationMs: dryRun ? 0 : Math.max(0, Date.now() - startedAtMs), reason: "fiber_interrupted" }).pipe(Effect.ignore)
  }))))
}

export function runShell(activities: ReadonlyArray<PlannedActivity>, adapters: ShellAdapters, options?: ShellRunOptions): Effect.Effect<ShellRunResult, ShellError> {
  const dryRun = options?.dryRun ?? true
  const maxInFlight = Math.min(DEFAULT_MAX_IN_FLIGHT, Math.max(1, options?.maxInFlight ?? DEFAULT_MAX_IN_FLIGHT))
  const failFast = options?.failFast ?? false
  const baseTs = options?.baseTs ?? 1765236000
  return Effect.gen(function*() {
    const inFlightRef = yield* Ref.make(0)
    const peakRef = yield* Ref.make(0)
    const collectedEvents: Array<JournalEvent> = []
    const trackingAdapters: ShellAdapters = {
      ...adapters,
      appendJournalRow: (row) => toAdapterEffect("appendJournalRow", typeof row.attempt === "string" ? row.attempt : "unknown", () => adapters.appendJournalRow(row)).pipe(Effect.tap((saved) => Effect.sync(() => { collectedEvents.push(saved) })))
    }
    const executeOne = (act: PlannedActivity, idx: number): Effect.Effect<ActivityExecutionRecord, ShellError> =>
      Effect.acquireUseRelease(
        Effect.gen(function*() { const c = yield* Ref.updateAndGet(inFlightRef, (n) => n + 1); yield* Ref.update(peakRef, (p) => (c > p ? c : p)) }),
        () => runShellActivity(act, trackingAdapters, { dryRun, baseTs: baseTs + idx * 10, configOverrides: options?.configOverrides }),
        () => Ref.update(inFlightRef, (n) => Math.max(0, n - 1))
      )
    const executed = failFast
      ? yield* Effect.forEach(activities, executeOne, { concurrency: maxInFlight })
      : yield* Effect.forEach(activities, (act, idx) => Effect.exit(executeOne(act, idx)).pipe(Effect.map((exit): ActivityExecutionRecord => {
          if (Exit.isSuccess(exit)) return exit.value
          const firstFail = exit.cause.reasons.find((r) => r._tag === "Fail")
          const err = firstFail && firstFail._tag === "Fail" ? firstFail.error : undefined
          const outcome: ActivityOutcome = err instanceof ActivityTimeoutError ? "timed_out" : Exit.hasInterrupts(exit) ? "interrupted" : "failed"
          return { activityId: act.id, kind: act.payload.kind, repo: act.payload.repo, pr: act.payload.pr, head: act.payload.head, outcome, threadId: null, attempts: 1, durationMs: 0, errorTag: err && typeof err === "object" && "_tag" in err ? String(err._tag) : "Error", errorMessage: fmtErr(err ?? outcome) }
        })), { concurrency: maxInFlight })
    const peakInFlight = yield* Ref.get(peakRef)
    const succeeded = executed.filter((r) => r.outcome === "ok").length
    return { dryRun, planned: activities, executed, events: collectedEvents, concurrency: { maxInFlight, peakInFlight, total: executed.length, succeeded, failed: executed.length - succeeded } }
  })
}
