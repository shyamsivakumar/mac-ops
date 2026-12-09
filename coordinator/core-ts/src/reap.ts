import { Effect } from "effect"
import { asNonEmptyString, isRecord, type UnknownRecord } from "./gate"
import { KNOWN_EVENTS } from "./journal_views"

export const FIRST_HEARTBEAT_SECONDS = 120.0
export const MODEL_SILENCE_SECONDS = 600.0
export const TOOL_SILENCE_SECONDS = 3000.0
export const BACKSTOP_SECONDS = 8100.0
export const WARN_SECONDS = 600.0
export const DEFAULT_NO_PR_GRACE = 300.0
export const MIN_NO_PR_GRACE = 60.0
export const MAX_NO_PR_GRACE = 900.0
export const SUPERSEDED_GRACE_SECONDS = 300.0
export const PARTIAL_MERGE_GRACE = 10.0
export const STALL_CAP = 3
export const LOOP_FAILURE_CAP = 3
export const DAILY_RELAUNCH_CAP = 2
export const EARLY_END_LOOP_CAP = 2

export interface ActivityTimeoutConfig {
  readonly first_heartbeat_seconds: number
  readonly model_silence_seconds: number
  readonly tool_silence_seconds: number
  readonly wall_cap_seconds: number
}

const SEED_TIMEOUTS: ActivityTimeoutConfig = {
  first_heartbeat_seconds: FIRST_HEARTBEAT_SECONDS,
  model_silence_seconds: MODEL_SILENCE_SECONDS,
  tool_silence_seconds: TOOL_SILENCE_SECONDS,
  wall_cap_seconds: BACKSTOP_SECONDS
}

export const ACTIVITY_TIMEOUTS: Readonly<Record<string, ActivityTimeoutConfig>> = {
  gate: SEED_TIMEOUTS,
  fix: SEED_TIMEOUTS,
  build: SEED_TIMEOUTS,
  review: SEED_TIMEOUTS,
  prereview: SEED_TIMEOUTS,
  vote: SEED_TIMEOUTS,
  check: SEED_TIMEOUTS,
  panel: SEED_TIMEOUTS,
  continue: SEED_TIMEOUTS,
  default: SEED_TIMEOUTS
}

const ACT_ATT_RE =
  /^([a-z][a-z0-9_-]*):([^#:\s]+)#(\d+):(-|[0-9a-fA-F]{7,40}):a(\d+)$/
const TICKET_ATT_RE = /^ticket:([^#:\s]+)#(\d+):a(\d+)$/
const HEADED_ATT_RE =
  /^(gate|review|prereview|vote|fix|prereview-fix|check|continue):([^#:\s]+)#(\d+):([0-9a-f]{7,40})(?::(.*))?$/
const CLAIM_OWNER_PR_RE =
  /^(?:check|fix|continue|prereview-fix|review|prereview|vote):([^#:\s]+)#(\d+)(?::|\s|$)/
const HEX_SHA_RE = /^[0-9a-f]{7,40}$/
const RETRY_SUFFIX_RE = /(?::(?:[a-z0-9._-]+:)?retry\d*)+$/i
const COORDQ_ITEM_RE = /\(coordq #(\d+)\)\s*$/
const EXEMPT_TITLE_RE = /ascend|herdr|coordinator|staging test and promote/i

const FAILED_OUTCOMES: ReadonlySet<string> = new Set([
  "failed",
  "interrupted",
  "stopped",
  "cut",
  "lost",
  "timed_out",
  "load_timeout"
])

const RUN_EVENTS: ReadonlySet<string> = new Set([
  "enqueued",
  "attempt_started",
  "launched",
  "attempt_ended",
  "job_ended",
  "thread_ended",
  "thread_archived",
  "dropped",
  "launch_failed",
  "run_reaped",
  "activity_scheduled",
  "activity_started",
  "activity_heartbeat",
  "activity_ended"
])

const CLAIM_ACTIONS = new Set(["acquire", "handover", "stuck", "release"])

export interface DeadRun {
  readonly run_id: string
  readonly category: string
  readonly reason: string
  readonly action: string
  readonly repo: string | null
  readonly ticket: number | null
  readonly pr: number | null
  readonly head: string | null
  readonly thread: string | null
  readonly attempt: unknown
  readonly kind: string | null
  readonly age_seconds: number | null
  readonly silence_seconds: number | null
  readonly claim_ids: ReadonlyArray<string>
}

export interface ClaimToFree {
  readonly claim_id: string
  readonly repo: string | null
  readonly ticket: number | null
  readonly owner: string
  readonly reason: string
  readonly thread: string | null
  readonly pr: number | null
  readonly run_id: string | null
}

export interface ReapPlan {
  readonly runs: ReadonlyArray<DeadRun>
  readonly claims: ReadonlyArray<ClaimToFree>
  readonly events: ReadonlyArray<UnknownRecord>
  readonly unknown: ReadonlyArray<UnknownRecord>
  readonly warnings: ReadonlyArray<UnknownRecord>
}

export interface CutOptions {
  readonly kind?: string | null
  readonly limits?: UnknownRecord | null
  readonly activity_kind?: string | null
  readonly activityKind?: string | null
  readonly require_first_heartbeat?: boolean
  readonly requireFirstHeartbeat?: boolean
}

const finite = (val: unknown): number | null =>
  typeof val === "number" && Number.isFinite(val) ? val : null

const nonempty = (val: unknown): string | null =>
  typeof val === "string" && val.trim().length > 0 ? val : null

const isIntVal = (val: unknown): val is number =>
  typeof val === "number" && Number.isInteger(val)

const isSeq = (val: unknown): val is Iterable<unknown> =>
  typeof val === "object" &&
  val !== null &&
  Symbol.iterator in val &&
  !(val instanceof Uint8Array) &&
  !isRecord(val)

const round3 = (n: number): number => Math.round(n * 1000) / 1000
const round1 = (n: number): number => Math.round(n * 10) / 10

const partition1 = (s: string, sep: string): readonly [string, string, string] => {
  const idx = s.indexOf(sep)
  return idx === -1 ? [s, "", ""] : [s.slice(0, idx), sep, s.slice(idx + sep.length)]
}

const rsplit1 = (s: string, sep: string): readonly [string, string] | readonly [string] => {
  const idx = s.lastIndexOf(sep)
  return idx === -1 ? [s] : [s.slice(0, idx), s.slice(idx + sep.length)]
}

function posInt(val: unknown, digits = false): readonly [number | null, boolean] {
  if (val === undefined || val === null) return [null, true]
  if (isIntVal(val)) return val > 0 ? [val, true] : [null, false]
  if (digits && typeof val === "string" && /^[0-9]+$/.test(val)) {
    const n = Number.parseInt(val, 10)
    return n > 0 ? [n, true] : [null, false]
  }
  return [null, false]
}

function ownerCoordqItem(owner: string): number | null {
  const m = COORDQ_ITEM_RE.exec(owner)
  return m && m[1] ? Number.parseInt(m[1], 10) : null
}

function claimOwnerPr(owner: string, repoL: string): number | null {
  const base = partition1(owner, " (coordq #")[0]
  const m = CLAIM_OWNER_PR_RE.exec(base)
  if (!m || !m[1] || !m[2]) return null
  return m[1].toLowerCase() === repoL ? Number.parseInt(m[2], 10) : null
}

function sameHead(a: string | null | undefined, b: string | null | undefined): boolean {
  if (!a || !b) return false
  const al = a.toLowerCase()
  const bl = b.toLowerCase()
  return (
    al === bl ||
    (HEX_SHA_RE.test(al) && HEX_SHA_RE.test(bl) && (al.startsWith(bl) || bl.startsWith(al)))
  )
}

interface AttemptMeta {
  kind?: string
  repo?: string
  ticket?: number
  pr?: number
  head?: string
  attempt_num?: number
}

const KIND_REMAP: Readonly<Record<string, string>> = {
  "prereview-fix": "fix",
  prereview: "review",
  vote: "gate"
}

function parseAttemptMeta(att: unknown): AttemptMeta {
  if (typeof att !== "string" || att.length === 0) return {}
  const mAct = ACT_ATT_RE.exec(att)
  if (mAct && mAct[1] && mAct[2] && mAct[3] && mAct[4] && mAct[5]) {
    const k = KIND_REMAP[mAct[1]] ?? mAct[1]
    const r = mAct[2]
    const n = Number.parseInt(mAct[3], 10)
    const h = mAct[4]
    const a = Number.parseInt(mAct[5], 10)
    return h === "-"
      ? { kind: k, repo: r, ticket: n, attempt_num: a }
      : { kind: k, repo: r, pr: n, head: h.toLowerCase(), attempt_num: a }
  }
  const mTk = TICKET_ATT_RE.exec(att)
  if (mTk && mTk[1] && mTk[2] && mTk[3]) {
    return {
      kind: "build",
      repo: mTk[1],
      ticket: Number.parseInt(mTk[2], 10),
      attempt_num: Number.parseInt(mTk[3], 10)
    }
  }
  const mHead = HEADED_ATT_RE.exec(att)
  if (mHead && mHead[1] && mHead[2] && mHead[3] && mHead[4]) {
    const suf = mHead[5]
    let attN: number | undefined
    if (suf && suf.startsWith("a") && /^[0-9]+$/.test(suf.slice(1))) {
      const n = Number.parseInt(suf.slice(1), 10)
      if (n > 0) attN = n
    }
    const out: AttemptMeta = {
      kind: KIND_REMAP[mHead[1]] ?? mHead[1],
      repo: mHead[2],
      pr: Number.parseInt(mHead[3], 10),
      head: mHead[4]
    }
    if (attN !== undefined) out.attempt_num = attN
    return out
  }
  return {}
}

function attNum(rk: string, att: unknown): number | null {
  const fromMeta = parseAttemptMeta(rk).attempt_num
  if (fromMeta !== undefined) return fromMeta
  return isIntVal(att) ? att : null
}

function exemptRun(
  title: string | null | undefined,
  obs: UnknownRecord,
  repo: string | null | undefined,
  excluded: ReadonlySet<string>
): boolean {
  const br = obs.branch
  if (repo && excluded.has(repo.toLowerCase())) return true
  if (title && EXEMPT_TITLE_RE.test(title)) return true
  if (typeof br === "string" && br.startsWith("herdr/")) return true
  return Boolean(
    obs.pinned ||
      obs.blockedOnThreadWait ||
      obs.pendingBackgroundTasks ||
      obs.waiting_heavy
  )
}

function timeoutLimits(
  activityKind: string | null | undefined,
  limits: UnknownRecord | null | undefined
): readonly [number, number, number, number] {
  const seed = (activityKind && ACTIVITY_TIMEOUTS[activityKind]) || ACTIVITY_TIMEOUTS.default!
  const dyn: Record<string, number> = {
    first_heartbeat_seconds: seed.first_heartbeat_seconds,
    model_silence_seconds: seed.model_silence_seconds,
    tool_silence_seconds: seed.tool_silence_seconds,
    wall_cap_seconds: seed.wall_cap_seconds
  }
  const kindMap =
    limits && activityKind && isRecord(limits[activityKind])
      ? (limits[activityKind] as UnknownRecord)
      : null

  const pick = (key: string): number => {
    if (limits) {
      if (activityKind) {
        const v = finite(limits[`${activityKind}:${key}`])
        if (v !== null && v > 0) return v
      }
      if (kindMap) {
        const v = finite(kindMap[key])
        if (v !== null && v > 0) return v
      }
      const v = finite(limits[key])
      if (v !== null && v > 0) return v
    }
    return dyn[key]!
  }

  return [
    pick("first_heartbeat_seconds"),
    pick("model_silence_seconds"),
    pick("tool_silence_seconds"),
    pick("wall_cap_seconds")
  ]
}

export function cutDecision(
  age: number,
  silence: number | null,
  toolInProgress = false,
  opts?: CutOptions
): readonly [boolean, string, number, number] {
  const kind = opts?.kind ?? null
  const limits = opts?.limits ?? null
  const activityKind = opts?.activity_kind ?? opts?.activityKind ?? null
  const requireFirstHeartbeat =
    opts?.require_first_heartbeat ?? opts?.requireFirstHeartbeat ?? false

  const [firstHb, modelSil, toolSil, wallCap] = timeoutLimits(activityKind, limits)
  if (age > wallCap) return [true, "backstop_timeout", wallCap, age]
  if (silence === null) {
    if (requireFirstHeartbeat && age > firstHb) {
      return [true, "first_heartbeat_timeout", firstHb, age]
    }
    return [false, "backstop_timeout", wallCap, age]
  }
  if (limits && kind) {
    const lv = finite(limits[kind])
    if (lv !== null && lv !== 0) {
      return [silence > lv, `learned_${kind}`, lv, silence]
    }
  }
  const [lim, rsn] = toolInProgress ? [toolSil, "tool_silence"] : [modelSil, "model_silence"]
  return [silence > lim, rsn, lim, silence]
}

interface CoercedReapEvent {
  ts: number
  event: string
  ticket: number | null
  pr: number | null
  item: string | number | null
  attempt: string | number | null
  data: UnknownRecord
  actor: string | null
  repo: string | null
  head: string | null
  thread: string | null
  kind: string | null
  model: string | null
}

function coerceEvent(
  raw: unknown,
  idx: number
): readonly [CoercedReapEvent | null, UnknownRecord | null] {
  if (!isRecord(raw)) {
    return [null, { index: idx, event: null, reason: "not_a_mapping" }]
  }
  const ev = nonempty(raw.event)
  if (ev === null) {
    return [null, { index: idx, event: null, reason: "missing_event" }]
  }
  const err = (r: string): readonly [null, UnknownRecord] => [
    null,
    { index: idx, event: ev, reason: r }
  ]
  const ts = finite(raw.ts)
  if (ts === null) return err("bad_ts")
  if (!KNOWN_EVENTS.has(ev)) return err("unknown_event")

  const rawData = raw.data
  if (rawData !== undefined && rawData !== null && !isRecord(rawData)) {
    return err("bad_data")
  }
  const data: UnknownRecord = isRecord(rawData) ? rawData : {}

  const [pr, prOk] = posInt(raw.pr, false)
  const [ticket, tkOk] = posInt(raw.ticket, true)
  if (!prOk || !tkOk) return err("bad_target_id")

  const strFields = ["actor", "repo", "head", "thread", "kind", "model"] as const
  const strs: Record<(typeof strFields)[number], string | null> = {
    actor: null,
    repo: null,
    head: null,
    thread: null,
    kind: null,
    model: null
  }
  for (const f of strFields) {
    const v = raw[f]
    if (v !== undefined && v !== null && typeof v !== "string") {
      return err("bad_field_type")
    }
    strs[f] = v ?? null
  }

  const item = raw.item === undefined ? null : raw.item
  const attempt = raw.attempt === undefined ? null : raw.attempt
  if (
    (item !== null && typeof item !== "string" && !isIntVal(item)) ||
    (attempt !== null && typeof attempt !== "string" && !isIntVal(attempt))
  ) {
    return err("bad_identity")
  }

  if (ev === "attempt_ended" || ev === "job_ended" || ev === "thread_ended" || ev === "activity_ended") {
    for (const k of ["status", "outcome"] as const) {
      const v = data[k]
      if (v !== undefined && v !== null && typeof v !== "string") {
        return err("bad_status")
      }
    }
    if (!nonempty(data.status) && !nonempty(data.outcome)) {
      return err("bad_status")
    }
  }

  if (
    (ev === "activity_scheduled" ||
      ev === "activity_started" ||
      ev === "activity_heartbeat" ||
      ev === "activity_ended") &&
    !nonempty(attempt) &&
    !nonempty(strs.thread)
  ) {
    return err("bad_identity")
  }

  if (ev === "claim") {
    const fls = data.files
    const exp = finite(data.expires_at)
    if (
      !strs.repo ||
      ticket === null ||
      typeof data.claim_id !== "string" ||
      data.claim_id.length === 0 ||
      typeof data.action !== "string" ||
      !CLAIM_ACTIONS.has(data.action) ||
      typeof data.owner !== "string" ||
      !Array.isArray(fls) ||
      !fls.every((p) => typeof p === "string") ||
      exp === null ||
      exp <= 0 ||
      (Object.prototype.hasOwnProperty.call(data, "hint") &&
        (typeof data.hint !== "string" || typeof data.reason !== "string"))
    ) {
      return err("bad_claim_payload")
    }
  }

  if (ev === "claim_released") {
    const rc = data.claim_id
    const ok =
      rc !== undefined && rc !== null
        ? typeof rc === "string" && rc.trim().length > 0
        : Boolean(strs.repo) && ticket !== null
    if (!ok) return err("bad_claim_payload")
  }

  if (
    ev === "run_reaped" &&
    !nonempty(data.run_id) &&
    !nonempty(attempt) &&
    !nonempty(strs.thread)
  ) {
    return err("bad_reap_payload")
  }

  return [
    {
      ts,
      event: ev,
      ticket,
      pr,
      item: item as string | number | null,
      attempt: attempt as string | number | null,
      data,
      ...strs
    },
    null
  ]
}

function workTargetKey(
  ev: CoercedReapEvent,
  rec: RunRec | null = null
): string | null {
  const src = rec ?? ev
  const meta = parseAttemptMeta(ev.attempt ?? src.attempt)
  const kind = ev.kind ?? src.kind ?? meta.kind ?? null
  const repo = ev.repo ?? src.repo ?? meta.repo ?? null
  const head = ev.head ?? src.head ?? meta.head ?? null
  const pr = ev.pr !== null ? ev.pr : (src.pr ?? meta.pr ?? null)
  const ticket = ev.ticket !== null ? ev.ticket : (src.ticket ?? meta.ticket ?? null)

  if (repo && pr !== null && head) {
    return `pr:${kind ?? "run"}:${repo.toLowerCase()}#${pr}:${head.toLowerCase().slice(0, 7)}`
  }
  if (repo && ticket !== null) {
    return `ticket:${repo.toLowerCase()}#${ticket}`
  }
  const attRaw = ev.attempt ?? src.attempt
  const att =
    typeof attRaw === "string" && attRaw.length > 0 ? attRaw : asNonEmptyString(ev.data.request)
  if (typeof att === "string" && att.length > 0) {
    return `att:${att.replace(RETRY_SUFFIX_RE, "")}`
  }
  return null
}

function makeDead(
  rrec: RunRec,
  cat: string,
  rsn: string,
  act: string,
  opts?: { age?: number | null; sil?: number | null; cids?: ReadonlyArray<string> }
): DeadRun {
  const age = opts?.age ?? null
  const sil = opts?.sil ?? null
  return {
    run_id: String(rrec.run_id),
    category: cat,
    reason: rsn,
    action: act,
    repo: rrec.repo,
    ticket: rrec.ticket,
    pr: rrec.pr,
    head: rrec.head,
    thread: rrec.thread,
    attempt: rrec.attempt,
    kind: rrec.kind,
    age_seconds: age === null ? null : round3(age),
    silence_seconds: sil === null ? null : round3(sil),
    claim_ids: opts?.cids ? [...opts.cids] : []
  }
}

function buildEvents(
  runs: ReadonlyArray<DeadRun>,
  claims: ReadonlyArray<ClaimToFree>,
  now: number
): ReadonlyArray<UnknownRecord> {
  const out: Array<UnknownRecord> = []
  for (const dr of runs) {
    out.push({
      v: 1,
      ts: now,
      event: "run_reaped",
      actor: "reap",
      repo: dr.repo,
      ticket: dr.ticket,
      pr: dr.pr,
      head: dr.head,
      thread: dr.thread,
      item: null,
      attempt: dr.attempt,
      kind: dr.kind,
      model: null,
      arm: null,
      data: {
        run_id: dr.run_id,
        category: dr.category,
        reason: dr.reason,
        action: dr.action,
        claim_ids: [...dr.claim_ids],
        ...(dr.age_seconds !== null ? { age_seconds: round3(dr.age_seconds) } : {}),
        ...(dr.silence_seconds !== null ? { silence_seconds: round3(dr.silence_seconds) } : {})
      }
    })
  }
  for (const dr of runs) {
    if (dr.category !== "no_progress") continue
    out.push({
      v: 1,
      ts: now,
      event: "activity_ended",
      actor: "reap",
      repo: dr.repo,
      ticket: dr.ticket,
      pr: dr.pr,
      head: dr.head,
      thread: dr.thread,
      item: null,
      attempt: dr.attempt || dr.run_id,
      kind: dr.kind,
      model: null,
      arm: null,
      data: {
        run_id: dr.run_id,
        outcome: "timed_out",
        reason: dr.reason,
        ...(dr.age_seconds !== null ? { age_seconds: round3(dr.age_seconds) } : {}),
        ...(dr.silence_seconds !== null ? { silence_seconds: round3(dr.silence_seconds) } : {})
      }
    })
  }
  for (const cl of claims) {
    out.push({
      v: 1,
      ts: now,
      event: "claim_released",
      actor: "reap",
      repo: cl.repo,
      ticket: cl.ticket,
      pr: cl.pr,
      head: null,
      thread: cl.thread,
      item: null,
      attempt: null,
      kind: null,
      model: null,
      arm: null,
      data: {
        claim_id: cl.claim_id,
        owner: cl.owner,
        reason: cl.reason,
        ...(cl.run_id !== null ? { run_id: cl.run_id } : {})
      }
    })
  }
  return out
}

interface RunRec {
  run_id: string
  explicit_attempt?: string | null
  kind: string | null
  repo: string | null
  ticket: number | null
  pr: number | null
  head: string | null
  thread: string | null
  item: string | number | null
  attempt: string | number | null
  title: string | null
  started_ts: number | null
  ended_ts: number | null
  outcome: string | null
  status: string
  reaped: boolean
  activity_started?: boolean
  last_hb_ts?: number | null
  hb_tool?: boolean
  hb_cmd?: string | null
  hb_verified?: unknown
}

function evalRunning(
  rrec: RunRec,
  now: number,
  obs: UnknownRecord,
  limits: UnknownRecord,
  cids: ReadonlyArray<string>,
  warnings: Array<UnknownRecord>
): readonly [DeadRun | null, number] {
  const obsRun = nonempty(obs.run_id)
  const eo: UnknownRecord = obsRun === null || obsRun === String(rrec.run_id) ? obs : {}
  const age = Math.max(
    0.0,
    now - (rrec.started_ts as number) - Math.max(0.0, finite(eo.paused_seconds) ?? 0.0)
  )
  if (age > WARN_SECONDS) {
    warnings.push({
      run_id: String(rrec.run_id),
      reason: "mis_sized",
      age_seconds: round1(age)
    })
  }

  const effSil = finite(eo.effective_silence_seconds)
  const la = finite(eo.last_activity_ts)
  const hbTs = finite(rrec.last_hb_ts)
  let sil: number | null
  let toolInProg: boolean
  let cmd: string | null
  if (effSil !== null || la !== null) {
    sil =
      effSil !== null
        ? Math.max(0.0, effSil)
        : Math.max(0.0, now - la! - Math.max(0.0, finite(eo.item_paused_seconds) ?? 0.0))
    toolInProg = Boolean(eo.tool_in_progress)
    cmd =
      eo.progress_verified === true && eo.workspace_observable !== false
        ? nonempty(eo.command_kind)
        : null
  } else if (hbTs !== null) {
    sil = Math.max(0.0, now - hbTs - Math.max(0.0, finite(eo.item_paused_seconds) ?? 0.0))
    toolInProg = Boolean(eo.tool_in_progress) || Boolean(rrec.hb_tool)
    cmd = rrec.hb_verified === true ? nonempty(rrec.hb_cmd) : null
  } else {
    sil = null
    toolInProg = Boolean(eo.tool_in_progress)
    cmd = null
  }

  const reqFirstHb = Boolean(rrec.activity_started) || Boolean(eo.require_first_heartbeat)
  const [cut, rsn] = cutDecision(age, sil, toolInProg, {
    kind: cmd,
    limits,
    activity_kind: rrec.kind,
    require_first_heartbeat: reqFirstHb
  })
  const act = rrec.activity_started || hbTs !== null ? "settle" : "release"
  const silOut = sil === null && rsn === "first_heartbeat_timeout" ? age : sil
  return [
    cut ? makeDead(rrec, "no_progress", rsn, act, { age, sil: silOut, cids }) : null,
    age
  ]
}

interface TicketRec {
  stage: string
  attempt: number
  open_ts: number | null
  saved_open_ts?: number | null
  merged_by?: number | null
  task_type: string | null
  prog_ts: number
  merged: readonly [number, number, number, boolean] | number | null
  closed_ts: number | null
}

interface EvalCtx {
  runs: Map<string, RunRec>
  prStatus: Map<string, readonly [string, number | null]>
  prHead: Map<string, readonly [string, number | null]>
  tickets: Map<string, TicketRec>
  tkOpen: Map<string, Set<number>>
  extraOpenPrs: Set<string>
  reapedKeys: Set<string>
  curThrRun: Map<string, string>
  liveClaims: Array<readonly [string, CoercedReapEvent]>
  limits: UnknownRecord
  activity: Record<string, UnknownRecord>
  stallTicks: Record<string, number>
  excluded: Set<string>
  harnessOnly: Set<string>
  noPrGrace: number | null
  prCap?: Map<string, readonly [string | null, number]>
  prVerdicts?: Map<string, Array<string>>
  archivedThrs?: Set<string>
  earlyEnds?: Map<string, Array<readonly [number, string]>>
  dailyFails?: Map<string, Set<string>>
  claimLimits?: Record<string, number>
  targetFails?: Map<string, Map<string, RunRec>>
  targetReaped?: Set<string>
}

function evalRuns(
  ctx: EvalCtx,
  now: number,
  fromViews: boolean
): {
  deadRuns: Array<DeadRun>
  warnings: Array<UnknownRecord>
  flaggedIds: Set<string>
  flaggedThrs: Map<string, string>
  flaggedItems: Map<number, string>
  claimToRun: Map<string, string>
} {
  const deadRuns: Array<DeadRun> = []
  const warnings: Array<UnknownRecord> = []
  const flaggedIds = new Set<string>()
  const flaggedThrs = new Map<string, string>()
  const flaggedItems = new Map<number, string>()
  const claimToRun = new Map<string, string>()

  const matchClaims = (rrec: RunRec): Array<string> => {
    if (fromViews) return []
    const rThr = rrec.thread
    const rId = String(rrec.run_id ?? "")
    const rItem = rrec.item
    const rIdL = rId.toLowerCase()
    const owns =
      typeof rThr === "string" &&
      rThr.length > 0 &&
      (ctx.curThrRun.get(rThr) === undefined || ctx.curThrRun.get(rThr) === rId)
    const out: Array<string> = []
    for (const [cid, cev] of ctx.liveClaims) {
      const ownerBase = partition1(String(cev.data.owner), " (coordq #")[0].toLowerCase()
      const hitOwner = Boolean(rIdL) && ownerBase === rIdL
      const hitThr = owns && cev.data.thread === rThr
      const hitItem = isIntVal(rItem) && ownerCoordqItem(String(cev.data.owner)) === rItem
      if (hitOwner || hitThr || hitItem) out.push(cid)
    }
    return out
  }

  const addDead = (dr: DeadRun, itemId: unknown = null): void => {
    if (flaggedIds.has(dr.run_id)) return
    flaggedIds.add(dr.run_id)
    deadRuns.push(dr)
    if (
      dr.thread &&
      (ctx.curThrRun.get(dr.thread) === undefined || ctx.curThrRun.get(dr.thread) === dr.run_id)
    ) {
      flaggedThrs.set(dr.thread, dr.run_id)
    }
    if (isIntVal(itemId)) flaggedItems.set(itemId, dr.run_id)
    for (const cid of dr.claim_ids) claimToRun.set(cid, dr.run_id)
  }

  const flag = (
    r: RunRec,
    cat: string,
    rsn: string,
    act: string,
    opts?: { age?: number | null; sil?: number | null; c?: ReadonlyArray<string> }
  ): void => {
    addDead(makeDead(r, cat, rsn, act, { age: opts?.age, sil: opts?.sil, cids: opts?.c }), r.item)
  }

  const dayNow = Math.floor(now / 86400)
  const prCap = ctx.prCap ?? new Map<string, readonly [string | null, number]>()
  const prVerdicts = ctx.prVerdicts ?? new Map<string, Array<string>>()
  const archivedThrs = ctx.archivedThrs ?? new Set<string>()

  for (const [rk, rrec] of ctx.runs.entries()) {
    const thr = rrec.thread
    if (rrec.reaped || ctx.reapedKeys.has(rk) || (thr && archivedThrs.has(thr))) continue
    const thrObs =
      thr && (fromViews || ctx.curThrRun.get(thr) === undefined || ctx.curThrRun.get(thr) === rk)
        ? ctx.activity[thr]
        : undefined
    const obs: UnknownRecord = ctx.activity[rk] ?? thrObs ?? {}
    if (exemptRun(rrec.title ?? nonempty(obs.title), obs, rrec.repo, ctx.excluded)) continue

    const { status, repo, ticket, pr, head, kind } = rrec
    const repoL = typeof repo === "string" && repo.length > 0 ? repo.toLowerCase() : null
    const cids = matchClaims(rrec)

    if (status === "running" || status === "queued") {
      const started = rrec.started_ts
      if (fromViews && started === null) continue
      let age: number | null =
        fromViews && started !== null
          ? Math.max(0.0, now - started - Math.max(0.0, finite(obs.paused_seconds) ?? 0.0))
          : null
      if (status === "running" && started !== null) {
        const [dr, evalAge] = evalRunning(rrec, now, obs, ctx.limits, cids, warnings)
        age = evalAge
        if (dr !== null) {
          addDead(dr, rrec.item)
          continue
        }
      }
      if (repoL && pr !== null && (head || !fromViews)) {
        const pkey = `${repoL}#${pr}`
        const grace =
          kind === "gate" || kind === "review" || status === "queued"
            ? 0.0
            : SUPERSEDED_GRACE_SECONDS
        const pst = ctx.prStatus.get(pkey)
        if (pst) {
          const refT = fromViews ? (pst[1] || started || 0.0) : (pst[1] ?? 0.0)
          if (now - refT >= grace) {
            flag(rrec, "superseded", `pr_${pst[0]}`, "settle", { age, c: cids })
            continue
          }
        }
        const lh = ctx.prHead.get(pkey)
        if (head && lh && !sameHead(head, lh[0])) {
          const refT = fromViews ? (lh[1] || started || 0.0) : (lh[1] ?? 0.0)
          if (now - refT >= grace) {
            flag(rrec, "superseded", "head_moved", "settle", { age, c: cids })
            continue
          }
        }
        if (!fromViews && status === "running" && started !== null) {
          const rc = prCap.get(pkey)
          if (
            rc &&
            (kind === "fix" || kind === "gate") &&
            (rc[0] === null || sameHead(head, rc[0])) &&
            started <= rc[1] &&
            (kind !== "gate" || !(prVerdicts.get(pkey) ?? ([] as Array<string>)).some((vh) => sameHead(head, vh)))
          ) {
            flag(rrec, "looping", "round_cap", "park", { age, c: cids })
            continue
          }
        }
      }
      if (status === "running" && repoL && ticket !== null && kind === "build") {
        const trec = ctx.tickets.get(`${repoL}#${ticket}`)
        if (trec) {
          const an = attNum(rk, rrec.attempt)
          if (
            !fromViews &&
            (trec.stage === "closed" || trec.stage === "abandoned" || trec.stage === "merged") &&
            now - (trec.closed_ts !== null ? trec.closed_ts : trec.prog_ts) >=
              SUPERSEDED_GRACE_SECONDS
          ) {
            flag(rrec, "superseded", "ticket_closed", "settle", { age, c: cids })
          } else if (an !== null && trec.attempt > an) {
            flag(rrec, "superseded", "newer_attempt", "settle", { age, c: cids })
          }
        }
      }
    } else if (status === "ended" || (!fromViews && (status === "dropped" || status === "failed"))) {
      const outS = String(rrec.outcome ?? "")
      if (
        !fromViews &&
        thr &&
        kind !== "other" &&
        ctx.curThrRun.get(thr) === rk &&
        (ctx.earlyEnds?.get(thr)?.length ?? 0) >= EARLY_END_LOOP_CAP
      ) {
        flag(rrec, "looping", "early_end_loop", "park", { c: cids })
        continue
      }
      if (kind === "build" && repoL && ticket !== null) {
        const tkey = `${repoL}#${ticket}`
        const trec = ctx.tickets.get(tkey)
        const an = attNum(rk, rrec.attempt)
        const skipTk =
          (trec &&
            (trec.stage === "closed" ||
              trec.stage === "abandoned" ||
              trec.stage === "merged" ||
              (an !== null && trec.attempt > an) ||
              (!fromViews &&
                trec.open_ts === null &&
                cids.length === 0 &&
                !FAILED_OUTCOMES.has(outS)) ||
              (fromViews && trec.merged !== null))) ||
          (ctx.tkOpen.get(tkey)?.size ?? 0) > 0 ||
          ctx.extraOpenPrs.has(tkey)
        if (skipTk) continue

        const df = fromViews
          ? 0
          : (ctx.dailyFails?.get(`${repoL}#${ticket}#${dayNow}`)?.size ?? 0)
        let rsnB: string
        let silV: number | null
        if (FAILED_OUTCOMES.has(outS) || status === "dropped" || status === "failed") {
          rsnB = `run_${outS || status}`
          silV = null
        } else if (rrec.ended_ts !== null) {
          const cl = ctx.claimLimits ?? {}
          const rawG =
            ctx.noPrGrace !== null
              ? ctx.noPrGrace
              : (cl[trec?.task_type ?? ""] ?? cl[""] ?? DEFAULT_NO_PR_GRACE)
          const grace =
            ctx.noPrGrace !== null || fromViews
              ? rawG
              : Math.min(MAX_NO_PR_GRACE, Math.max(MIN_NO_PR_GRACE, rawG))
          const refTs = Math.max(rrec.ended_ts, trec ? trec.prog_ts : 0.0)
          if (now - refTs <= grace) continue
          rsnB = "finished_without_pr"
          silV = fromViews ? null : now - refTs
        } else {
          continue
        }
        flag(
          rrec,
          df >= DAILY_RELAUNCH_CAP ? "looping" : "finished_no_pr",
          df >= DAILY_RELAUNCH_CAP ? "relaunch_cap" : rsnB,
          df >= DAILY_RELAUNCH_CAP || ctx.harnessOnly.has(repoL) ? "park" : "relaunch",
          { sil: silV, c: cids }
        )
      } else if (!fromViews && (outS === "interrupted" || outS === "stopped")) {
        flag(rrec, "terminal_dead", `run_${outS}`, "release", { c: cids })
      }
    }
  }

  for (const [wt, fails] of (ctx.targetFails ?? new Map()).entries()) {
    if (ctx.targetReaped?.has(wt) || fails.size < LOOP_FAILURE_CAP) continue
    let last: RunRec | undefined
    for (const v of fails.values()) last = v
    if (!last) continue
    if (wt.startsWith("pr:")) {
      const rest = wt.slice(3)
      // format: kind:repo_l#pr:head7
      const firstColon = rest.indexOf(":")
      const mid = rest.slice(firstColon + 1)
      const lastColon = mid.lastIndexOf(":")
      const pk = mid.slice(0, lastColon)
      const lh = ctx.prHead.get(pk)
      if (ctx.prStatus.has(pk) || (lh && !sameHead(last.head, lh[0]))) continue
    } else if (wt.startsWith("ticket:")) {
      const tkKey = wt.slice(7)
      const trec = ctx.tickets.get(tkKey)
      if (
        trec &&
        (trec.stage === "closed" || trec.stage === "abandoned" || trec.stage === "merged")
      ) {
        continue
      }
    }
    const lastId = String(last.run_id)
    if (!ctx.reapedKeys.has(lastId) && !flaggedIds.has(lastId)) {
      flag(last, "looping", "retry_loop", "park", { c: matchClaims(last) })
    }
  }

  for (const [skey, ticks] of Object.entries(ctx.stallTicks)) {
    if (ticks >= STALL_CAP && !ctx.reapedKeys.has(skey) && !flaggedIds.has(skey)) {
      addDead(
        {
          run_id: skey,
          category: "looping",
          reason: "stall_cap",
          action: "park",
          repo: null,
          ticket: null,
          pr: null,
          head: null,
          thread: null,
          attempt: null,
          kind: null,
          age_seconds: null,
          silence_seconds: null,
          claim_ids: []
        },
        null
      )
    }
  }

  return { deadRuns, warnings, flaggedIds, flaggedThrs, flaggedItems, claimToRun }
}

function iterStateMap(raw: unknown): Array<readonly [string, UnknownRecord]> {
  const out: Array<readonly [string, UnknownRecord]> = []
  if (raw instanceof Map) {
    for (const [k, v] of raw.entries()) {
      if (!isRecord(v)) continue
      const keyStr = Array.isArray(k) ? `${String(k[0])}#${String(k[1])}` : String(k)
      out.push([keyStr, v])
    }
  } else if (isRecord(raw)) {
    for (const [k, v] of Object.entries(raw)) {
      if (isRecord(v)) out.push([k, v])
    }
  }
  return out
}

function keyRepoNum(
  keyStr: string,
  val: UnknownRecord,
  numField: "pr" | "ticket"
): readonly [string, number] | null {
  const r = asNonEmptyString(val.repo)
  const n = val[numField]
  if (r && isIntVal(n)) return [r.toLowerCase(), n]
  const parts = rsplit1(keyStr, "#")
  if (parts.length === 2 && /^[0-9]+$/.test(parts[1])) {
    return [parts[0].toLowerCase(), Number.parseInt(parts[1], 10)]
  }
  return null
}

function deadFromViews(
  state: UnknownRecord,
  now: number,
  opts: {
    limits: UnknownRecord
    activity: Record<string, UnknownRecord>
    stallTicks: Record<string, number>
    excluded: Set<string>
    harnessOnly: Set<string>
    noPrGrace: number | null
  },
  extraOpenPrs: Set<string>
): ReapPlan {
  const runsMap = state.runs
  const claimsMap = state.claims
  if ((!isRecord(runsMap) && !(runsMap instanceof Map)) || (!isRecord(claimsMap) && !(claimsMap instanceof Map))) {
    throw new Error("state views must expose mapping runs and claims")
  }

  const openCi = new Map<string, UnknownRecord>()
  for (const [k, v] of iterStateMap(state.open_prs)) {
    const rn = keyRepoNum(k, v, "pr")
    if (rn) openCi.set(`${rn[0]}#${rn[1]}`, v)
  }
  const mergedCi = new Map<string, UnknownRecord>()
  for (const [k, v] of iterStateMap(state.merged_prs)) {
    const rn = keyRepoNum(k, v, "pr")
    if (rn) mergedCi.set(`${rn[0]}#${rn[1]}`, v)
  }
  const closedCi = new Map<string, UnknownRecord>()
  for (const [k, v] of iterStateMap(state.closed_prs)) {
    const rn = keyRepoNum(k, v, "pr")
    if (rn) closedCi.set(`${rn[0]}#${rn[1]}`, v)
  }
  const tkCi = new Map<string, UnknownRecord>()
  for (const [k, v] of iterStateMap(state.tickets)) {
    const rn = keyRepoNum(k, v, "ticket")
    if (rn) tkCi.set(`${rn[0]}#${rn[1]}`, v)
  }

  const prStatus = new Map<string, readonly [string, number | null]>()
  for (const [k, v] of closedCi.entries()) {
    const src = openCi.get(k) ?? v
    prStatus.set(k, ["closed", finite(src.last_ts)])
  }
  for (const [k, v] of mergedCi.entries()) {
    const src = openCi.get(k) ?? v
    prStatus.set(k, ["merged", finite(src.last_ts)])
  }

  const prHead = new Map<string, readonly [string, number | null]>()
  for (const [k, v] of openCi.entries()) {
    const h = asNonEmptyString(v.head)
    if (h) prHead.set(k, [h, finite(v.last_ts)])
  }

  const fullM = new Map<string, number>()
  for (const [k, v] of mergedCi.entries()) {
    const tk = v.ticket
    if (isIntVal(tk) && !v.partial) {
      const repoL = rsplit1(k, "#")[0]
      fullM.set(`${repoL}#${tk}`, finite(v.merged_ts) || finite(v.last_ts) || 0.0)
    }
  }

  const tkOpen = new Map<string, Set<number>>()
  for (const [k, pv] of openCi.entries()) {
    const tk = pv.ticket
    if (isIntVal(tk)) {
      const parts = rsplit1(k, "#")
      const repoL = parts[0]
      const prNum = Number.parseInt(parts[1]!, 10)
      const tkey = `${repoL}#${tk}`
      let s = tkOpen.get(tkey)
      if (!s) {
        s = new Set()
        tkOpen.set(tkey, s)
      }
      s.add(prNum)
    }
  }

  const tickets = new Map<string, TicketRec>()
  for (const k of new Set([...tkCi.keys(), ...fullM.keys()])) {
    const tv = tkCi.get(k)
    tickets.set(k, {
      stage: tv ? String(tv.stage || "started") : "started",
      attempt: tv && isIntVal(tv.attempt) ? tv.attempt : 0,
      open_ts: 0.0,
      prog_ts: 0.0,
      closed_ts: null,
      task_type: null,
      merged: fullM.get(k) ?? null
    })
  }

  const runs = new Map<string, RunRec>()
  const reapedKeys = new Set<string>()
  const thrLatest = new Map<string, readonly [number, string]>()

  for (const [rid, rv] of iterStateMap(runsMap)) {
    const started = finite(rv.started_ts) || finite(rv.last_ts)
    if (started !== null && started > now) continue
    const runId = String(rv.run_id || rid)
    let status = String(rv.status || "")
    const rawEnd = finite(rv.ended_ts)
    const th = asNonEmptyString(rv.thread)
    if (status === "reaped") reapedKeys.add(runId)
    if (th) {
      const prev = thrLatest.get(th)
      if (!prev || (started || 0.0) >= prev[0]) {
        thrLatest.set(th, [started || 0.0, runId])
      }
    }
    let effEnd: number | null
    if (
      (status === "ended" || status === "dropped" || status === "failed") &&
      rawEnd !== null &&
      rawEnd > now
    ) {
      status = "running"
      effEnd = null
    } else {
      effEnd = rawEnd !== null && rawEnd <= now ? rawEnd : null
    }
    runs.set(runId, {
      run_id: runId,
      status,
      thread: th,
      started_ts: started,
      ended_ts: effEnd,
      outcome: String(rv.outcome || ""),
      reaped: status === "reaped",
      repo: (rv.repo as string | null) ?? null,
      ticket: (rv.ticket as number | null) ?? null,
      pr: (rv.pr as number | null) ?? null,
      head: (rv.head as string | null) ?? null,
      kind: (rv.kind as string | null) ?? null,
      attempt: (rv.attempt as string | number | null) ?? null,
      item: (rv.item as string | number | null) ?? null,
      title: (rv.title as string | null) ?? null
    })
  }

  const curThrRun = new Map<string, string>()
  for (const [k, v] of thrLatest.entries()) curThrRun.set(k, v[1])

  const { deadRuns, warnings, flaggedIds, flaggedThrs, flaggedItems } = evalRuns(
    {
      ...opts,
      runs,
      prStatus,
      prHead,
      tickets,
      tkOpen,
      extraOpenPrs,
      reapedKeys,
      curThrRun,
      liveClaims: []
    },
    now,
    true
  )

  const claimsOut: Array<ClaimToFree> = []
  const seen = new Set<string>()
  const byCid = new Map<string, UnknownRecord>()
  const claimsList = iterStateMap(claimsMap).map(([, cv]) => cv)
  for (const cv of claimsList) {
    const cid = String(cv.claim_id || "")
    if (cid) byCid.set(cid, cv)
  }

  if (isRecord(state.stale_claims)) {
    for (const [cid, rsn] of Object.entries(state.stale_claims)) {
      if (cid && !seen.has(cid)) {
        seen.add(cid)
        const cv = byCid.get(cid)
        const tk = cv ? cv.ticket : null
        claimsOut.push({
          claim_id: cid,
          repo: cv ? nonempty(cv.repo) : null,
          ticket: isIntVal(tk) ? tk : null,
          owner: cv ? String(cv.owner || "") : "",
          reason: String(rsn),
          thread: cv ? ((cv.thread as string | null) ?? null) : null,
          pr: cv ? ((cv.pr as number | null) ?? null) : null,
          run_id: null
        })
      }
    }
  }

  for (const cv of claimsList) {
    const cid = String(cv.claim_id || "")
    if (!cid || seen.has(cid)) continue
    const crepo = nonempty(cv.repo)
    const tkR = cv.ticket
    const owner = String(cv.owner || "")
    const cthr = (cv.thread as string | null) ?? null
    const cpr = (cv.pr as number | null) ?? null
    const exp = finite(cv.expires_at)
    const cticket = isIntVal(tkR) ? tkR : null
    const crepoL = crepo ? crepo.toLowerCase() : ""
    const ownBase = partition1(owner, " (coordq #")[0]
    const itemId = ownerCoordqItem(owner)
    const isTk = owner.toLowerCase().startsWith("ticket:")
    const fmTs = crepoL && cticket !== null ? (fullM.get(`${crepoL}#${cticket}`) ?? null) : null
    const linked = flaggedIds.has(ownBase)
      ? ownBase
      : typeof cthr === "string" && flaggedThrs.has(cthr)
        ? flaggedThrs.get(cthr)!
        : itemId !== null && flaggedItems.has(itemId)
          ? flaggedItems.get(itemId)!
          : null

    let rsn: string | null = null
    if (exp !== null && exp <= now) {
      rsn = "lease_expired"
    } else if (
      (cpr !== null && mergedCi.has(`${crepoL}#${cpr}`)) ||
      (!isTk && cpr === null && cticket !== null && mergedCi.has(`${crepoL}#${cticket}`)) ||
      (isTk && fmTs !== null && now - fmTs >= PARTIAL_MERGE_GRACE)
    ) {
      rsn = "pr_merged"
    } else if (
      crepoL &&
      cticket !== null &&
      (String(tkCi.get(`${crepoL}#${cticket}`)?.stage || "") === "closed" ||
        String(tkCi.get(`${crepoL}#${cticket}`)?.stage || "") === "abandoned")
    ) {
      rsn = "ticket_closed"
    } else if (linked !== null) {
      rsn = "run_reaped"
    }
    if (rsn !== null) {
      seen.add(cid)
      claimsOut.push({
        claim_id: cid,
        repo: crepo,
        ticket: cticket,
        owner,
        reason: rsn,
        thread: cthr,
        pr: cpr,
        run_id: linked
      })
    }
  }

  const unk = Array.isArray(state.unknown) ? (state.unknown as Array<UnknownRecord>) : []
  return {
    runs: deadRuns,
    claims: claimsOut,
    events: buildEvents(deadRuns, claimsOut, now),
    unknown: unk,
    warnings
  }
}

export function dead(state: unknown, now: number): ReapPlan {
  const nowF = finite(now)
  if (nowF === null || nowF < 0) {
    throw new Error(`now must be a non-negative finite number, got ${String(now)}`)
  }

  const limits: UnknownRecord = {}
  const activity: Record<string, UnknownRecord> = {}
  const stallTicks: Record<string, number> = {}
  let excluded = new Set<string>()
  let harnessOnly = new Set<string>()
  let noPrGrace: number | null = null
  const extraOpenPrs = new Set<string>()
  let rawEvents: Iterable<unknown> | null = null
  let streamUnknown: ReadonlyArray<UnknownRecord> = []

  if (isRecord(state)) {
    if (Object.prototype.hasOwnProperty.call(state, "events")) {
      const evs = state.events
      if (!Array.isArray(evs) && !isSeq(evs)) {
        throw new Error("state['events'] must be an iterable of events")
      }
      rawEvents = evs
      if (Array.isArray(state.unknown)) {
        streamUnknown = state.unknown as ReadonlyArray<UnknownRecord>
      }
    } else if (!("runs" in state && "claims" in state)) {
      throw new Error("state mapping must contain 'events' or ('runs' and 'claims')")
    }
    if (isRecord(state.limits)) {
      for (const [k, v] of Object.entries(state.limits)) {
        if (isRecord(v)) {
          const sub: UnknownRecord = {}
          for (const [sk, sv] of Object.entries(v)) {
            const fv = finite(sv)
            if (fv !== null && fv > 0) sub[sk] = fv
          }
          limits[k] = sub
        } else {
          const fv = finite(v)
          if (fv !== null && fv > 0) limits[k] = fv
        }
      }
    }
    if (isRecord(state.activity)) {
      for (const [k, v] of Object.entries(state.activity)) {
        if (isRecord(v)) activity[k] = v
      }
    }
    if (isRecord(state.stall_ticks)) {
      for (const [k, v] of Object.entries(state.stall_ticks)) {
        if (isIntVal(v)) stallTicks[k] = v
      }
    }
    if (Array.isArray(state.excluded_repos) || isSeq(state.excluded_repos)) {
      excluded = new Set(
        Array.from(state.excluded_repos as Iterable<unknown>)
          .filter((r): r is string => typeof r === "string")
          .map((r) => r.toLowerCase())
      )
    }
    if (Array.isArray(state.harness_only_repos) || isSeq(state.harness_only_repos)) {
      harnessOnly = new Set(
        Array.from(state.harness_only_repos as Iterable<unknown>)
          .filter((r): r is string => typeof r === "string")
          .map((r) => r.toLowerCase())
      )
    }
    const g = finite(state.no_pr_grace)
    if (g !== null && g >= 0) noPrGrace = g
    if (Array.isArray(state.open_prs) || isSeq(state.open_prs)) {
      for (const it of state.open_prs as Iterable<unknown>) {
        if (Array.isArray(it) && it.length === 2 && typeof it[0] === "string" && isIntVal(it[1])) {
          extraOpenPrs.add(`${it[0].toLowerCase()}#${it[1]}`)
        }
      }
    }
  } else if (Array.isArray(state) || isSeq(state)) {
    rawEvents = state as Iterable<unknown>
  } else {
    throw new Error(`unsupported state type: ${typeof state}`)
  }

  const opts = { limits, activity, stallTicks, excluded, harnessOnly, noPrGrace }
  if (rawEvents === null) {
    return deadFromViews(state as UnknownRecord, nowF, opts, extraOpenPrs)
  }

  const unk: Array<UnknownRecord> = [...streamUnknown]
  const ordered: Array<readonly [number, number, CoercedReapEvent]> = []
  let origIdx = 0
  for (const raw of rawEvents) {
    const [ev, issue] = coerceEvent(raw, origIdx)
    if (issue !== null) {
      unk.push(issue)
    } else if (ev !== null && ev.ts <= nowF) {
      ordered.push([ev.ts, origIdx, ev])
    }
    origIdx += 1
  }
  ordered.sort((a, b) => a[0] - b[0] || a[1] - b[1])

  const runs = new Map<string, RunRec>()
  const runAliases = new Map<string, string>()
  const curThrRun = new Map<string, string>()
  const tickets = new Map<string, TicketRec>()
  const tkOpen = new Map<string, Set<number>>()
  const claims = new Map<
    string,
    { ev: CoercedReapEvent; acq: number; th_seq: number | null; th: unknown; held: number | null }
  >()
  const claimCur = new Map<string, string>()
  const prHead = new Map<string, readonly [string, number]>()
  const prSeen = new Map<string, Array<string>>()
  const prVerdicts = new Map<string, Array<string>>()
  const prStatus = new Map<string, readonly [string, number]>()
  const prCap = new Map<string, readonly [string | null, number]>()
  const prTk = new Map<string, number>()
  const prMseq = new Map<string, number>()
  const targetFails = new Map<string, Map<string, RunRec>>()
  const earlyEnds = new Map<string, Array<readonly [number, string]>>()
  const dailyFails = new Map<string, Set<string>>()
  const endedSeq = new Map<string, number>()
  let claimLimits: Record<string, number> = {}
  const reapedKeys = new Set<string>()
  const archivedThrs = new Set<string>()
  const targetReaped = new Set<string>()
  const relClaims = new Set<string>()

  const aliasKey = (tag: string, val: unknown): string | null => {
    if (val === null || val === undefined || val === "") return null
    if (tag === "i") return `i:${typeof val === "number" ? "n" : "s"}:${String(val)}`
    return `${tag}:${String(val)}`
  }

  const ensureTk = (tkey: string): TicketRec => {
    let rec = tickets.get(tkey)
    if (!rec) {
      rec = {
        stage: "todo",
        attempt: 0,
        open_ts: null,
        saved_open_ts: null,
        merged_by: null,
        task_type: null,
        prog_ts: 0.0,
        merged: null,
        closed_ts: null
      }
      tickets.set(tkey, rec)
    }
    return rec
  }

  const rebind = (oldK: string, newK: string): void => {
    for (const dm of [runAliases, curThrRun]) {
      for (const [k, v] of dm.entries()) {
        if (v === oldK) dm.set(k, newK)
      }
    }
  }

  for (let idx = 0; idx < ordered.length; idx += 1) {
    const [ts, , ev] = ordered[idx]!
    const name = ev.event
    const d = ev.data
    const meta = parseAttemptMeta(ev.attempt)
    const repo = ev.repo ?? meta.repo ?? null
    const head = ev.head ?? meta.head ?? null
    const kind = ev.kind ?? meta.kind ?? null
    const repoL = repo ? repo.toLowerCase() : null
    const ticket = ev.ticket !== null ? ev.ticket : (meta.ticket ?? null)
    const pr = ev.pr !== null ? ev.pr : (meta.pr ?? null)

    if (name === "claim_lease_learned" && isRecord(d.limits)) {
      const nextLimits: Record<string, number> = {}
      for (const [k, v] of Object.entries(d.limits)) {
        const fv = finite(v)
        if (fv !== null && fv > 0) nextLimits[k] = fv
      }
      claimLimits = nextLimits
    }
    if (name === "thread_archived" && ev.thread) archivedThrs.add(ev.thread)
    if (name === "run_reaped") {
      for (const v of [d.run_id, ev.attempt]) {
        if (typeof v === "string" && v.length > 0) reapedKeys.add(v)
      }
      if (ev.thread && !nonempty(d.run_id) && !nonempty(ev.attempt)) {
        reapedKeys.add(`thread:${ev.thread}`)
      }
      if (repoL && ticket !== null) {
        const trec = tickets.get(`${repoL}#${ticket}`)
        if (trec) {
          const evAtt = isIntVal(ev.attempt)
            ? ev.attempt
            : (parseAttemptMeta(d.run_id || ev.attempt).attempt_num ?? null)
          if (evAtt === null || trec.attempt === 0 || evAtt === trec.attempt) {
            trec.open_ts = null
          }
        }
      }
      const wt = workTargetKey(ev)
      if (wt) targetReaped.add(wt)
    }

    if (repoL && pr !== null) {
      const pkey = `${repoL}#${pr}`
      if (ticket !== null) prTk.set(pkey, ticket)
      const effTk = ticket !== null ? ticket : (prTk.get(pkey) ?? null)
      if (name === "merged" || name === "merged_outside_lane" || name === "partial_merged") {
        prStatus.set(pkey, ["merged", ts])
        prMseq.set(pkey, idx)
        prCap.delete(pkey)
        if (effTk !== null) {
          const tkey = `${repoL}#${effTk}`
          tkOpen.get(tkey)?.delete(pr)
          const trec = ensureTk(tkey)
          trec.prog_ts = Math.max(trec.prog_ts, ts)
          if (name === "partial_merged") {
            if (trec.stage === "merged" && trec.merged_by === pr) {
              trec.stage = "started"
              trec.open_ts = trec.saved_open_ts ?? null
              trec.merged_by = null
            }
            if (Array.isArray(trec.merged) && trec.merged[2] === pr) {
              trec.merged = null
            }
          } else {
            trec.saved_open_ts = trec.open_ts
            trec.open_ts = null
            trec.stage = "merged"
            trec.merged_by = pr
            trec.merged = [idx, ts, pr, d.partial === false]
          }
        }
        if (head) {
          const h7 = head.toLowerCase().slice(0, 7)
          for (const kc of ["gate", "fix", "check"] as const) {
            targetFails.delete(`pr:${kc}:${repoL}#${pr}:${h7}`)
          }
        }
      } else if (name === "pr_closed") {
        if (prStatus.get(pkey)?.[0] !== "merged") prStatus.set(pkey, ["closed", ts])
        prCap.delete(pkey)
        if (effTk !== null) tkOpen.get(`${repoL}#${effTk}`)?.delete(pr)
      } else if (name === "pr_opened" && prStatus.get(pkey)?.[0] === "closed") {
        prStatus.delete(pkey)
      }

      const isAuthHead =
        Boolean(head) &&
        (name === "pr_opened" ||
          name === "pr_updated" ||
          name === "pr_new_head" ||
          name === "gate_queued" ||
          name === "scope_checked" ||
          name === "merged" ||
          name === "merged_outside_lane" ||
          name === "partial_merged")
      if (isAuthHead && head) {
        let seenHs = prSeen.get(pkey)
        if (!seenHs) {
          seenHs = []
          prSeen.set(pkey, seenHs)
        }
        const curH = prHead.get(pkey)
        if (curH && sameHead(curH[0], head)) {
          if (head.length > curH[0].length) prHead.set(pkey, [head, curH[1]])
        } else if (
          name === "pr_opened" ||
          name === "pr_updated" ||
          name === "pr_new_head" ||
          !seenHs.some((oh) => sameHead(oh, head))
        ) {
          prHead.set(pkey, [head, ts])
          seenHs.push(head)
          if (effTk !== null) {
            const tkey = `${repoL}#${effTk}`
            const trec = ensureTk(tkey)
            trec.prog_ts = Math.max(trec.prog_ts, ts)
            const wtTk = `ticket:${tkey}`
            targetFails.delete(wtTk)
            targetReaped.delete(wtTk)
          }
        }
      }
      if (
        effTk !== null &&
        (prStatus.get(pkey)?.[0] ?? "open") === "open" &&
        (isAuthHead || name === "gate_finding")
      ) {
        const tkey = `${repoL}#${effTk}`
        let s = tkOpen.get(tkey)
        if (!s) {
          s = new Set()
          tkOpen.set(tkey, s)
        }
        s.add(pr)
      }
      if (name === "round_cap") {
        prCap.set(pkey, [head, ts])
      } else if (name === "gate_cap_waived" || name === "recut") {
        prCap.delete(pkey)
      } else if (name === "round_cap_extended") {
        const rc = prCap.get(pkey)
        if (rc && (rc[0] === null || head === null || sameHead(head, rc[0]))) {
          prCap.delete(pkey)
        }
      } else if (
        (name === "gate_verdict" || name === "gate" || name === "review") &&
        ev.kind !== "prereview"
      ) {
        if (head) {
          let pv = prVerdicts.get(pkey)
          if (!pv) {
            pv = []
            prVerdicts.set(pkey, pv)
          }
          pv.push(head)
        }
        if (String(d.verdict || "").toUpperCase() === "PASS") {
          const rc = prCap.get(pkey)
          const curH = prHead.get(pkey)
          if (
            rc &&
            (rc[0] === null || sameHead(head, rc[0]) || (curH !== undefined && sameHead(head, curH[0])))
          ) {
            prCap.delete(pkey)
          }
          if (head) {
            const wtG = `pr:gate:${repoL}#${pr}:${head.toLowerCase().slice(0, 7)}`
            targetFails.delete(wtG)
            targetReaped.delete(wtG)
          }
        }
      }
    }

    if (repoL && ticket !== null) {
      const tkey = `${repoL}#${ticket}`
      if (name === "ticket_started") {
        const trec = ensureTk(tkey)
        const attN = isIntVal(ev.attempt)
          ? ev.attempt
          : (meta.attempt_num ?? trec.attempt + 1)
        trec.stage = "started"
        trec.attempt = Math.max(trec.attempt, attN)
        trec.open_ts = ts
        trec.prog_ts = Math.max(trec.prog_ts, ts)
        if (typeof d.taskType === "string" && d.taskType.length > 0) {
          trec.task_type = d.taskType
        }
        targetReaped.delete(`ticket:${tkey}`)
      } else if (
        name === "ticket_closed" ||
        name === "issue_already_closed" ||
        name === "ticket_abandoned"
      ) {
        const trec = ensureTk(tkey)
        trec.stage = name === "ticket_abandoned" ? "abandoned" : "closed"
        trec.open_ts = null
        trec.closed_ts = ts
      } else if (name === "attempt_ended" && ev.actor === "ticket") {
        const trec = ensureTk(tkey)
        const evAtt = isIntVal(ev.attempt) ? ev.attempt : (meta.attempt_num ?? null)
        const stS = String(d.status || d.outcome || "").toLowerCase()
        const attId = `ticket:${repo || repoL}#${ticket}:a${evAtt !== null ? evAtt : trec.attempt}`
        if (evAtt === null || trec.attempt === 0 || evAtt === trec.attempt) {
          trec.open_ts = null
          if (stS === "failed" || stS === "cut" || stS === "stalled") {
            trec.stage = "todo"
            const dfKey = `${repoL}#${ticket}#${Math.floor(ts / 86400)}`
            let s = dailyFails.get(dfKey)
            if (!s) {
              s = new Set()
              dailyFails.set(dfKey, s)
            }
            s.add(attId)
          }
        }
        if (
          evAtt !== null &&
          (stS === "failed" || stS === "cut" || stS === "superseded" || stS === "completed")
        ) {
          reapedKeys.add(attId)
        }
      }
    }

    if (name === "run_early_end" || name === "resend") {
      const ek = ev.thread ?? nonempty(d.key) ?? nonempty(ev.attempt)
      if (ek) {
        const incK = nonempty(d.run) ?? nonempty(d.key) ?? `ts:${Math.trunc(ts)}`
        let hist = earlyEnds.get(ek)
        if (!hist) {
          hist = []
          earlyEnds.set(ek, hist)
        }
        if (
          !hist.some(
            ([pts, pk]) => pk === incK || (name === "resend" && Math.abs(ts - pts) <= 60.0)
          )
        ) {
          hist.push([ts, incK])
        }
      }
    }

    if (RUN_EVENTS.has(name)) {
      const evExp =
        typeof ev.attempt === "string" && ev.attempt.length > 0
          ? ev.attempt
          : isIntVal(ev.attempt) && repo && ticket !== null
            ? `ticket:${repo}#${ticket}:a${ev.attempt}`
            : null
      const pairs: Array<readonly [string, unknown]> =
        evExp !== null
          ? [
              ["a", evExp],
              ["i", ev.item],
              ["t", ev.thread]
            ]
          : [
              ["i", ev.item],
              ["t", ev.thread]
            ]
      const cands: Array<string> = []
      for (const [tag, val] of pairs) {
        const ak = aliasKey(tag, val)
        if (ak === null) continue
        const cand = runAliases.get(ak)
        if (cand === undefined || cands.includes(cand)) continue
        const candExp = runs.get(cand)?.explicit_attempt
        if (evExp === null || tag === "a" || candExp === null || candExp === undefined || candExp === evExp) {
          cands.push(cand)
        }
      }

      let rk: string | null = null
      if (evExp !== null) {
        rk = evExp
      } else if (cands.length > 0) {
        rk =
          cands.find((k) => !k.startsWith("item:") && !k.startsWith("thread:")) ?? cands[0]!
      } else if (ev.thread) {
        rk = `thread:${ev.thread}`
      } else if (ev.item !== null && ev.item !== "") {
        rk = `item:${String(ev.item)}`
      }

      if (rk !== null) {
        if (
          !runs.has(rk) &&
          cands.length > 0 &&
          (cands[0]!.startsWith("item:") || cands[0]!.startsWith("thread:")) &&
          runs.has(cands[0]!)
        ) {
          const srcK = cands.shift()!
          const moved = runs.get(srcK)!
          runs.delete(srcK)
          moved.run_id = rk
          moved.explicit_attempt = evExp ?? moved.explicit_attempt
          runs.set(rk, moved)
          rebind(srcK, rk)
        }

        let rrec = runs.get(rk)
        if (!rrec) {
          rrec = {
            kind: null,
            repo: null,
            ticket: null,
            pr: null,
            head: null,
            thread: null,
            item: null,
            attempt: null,
            title: null,
            started_ts: null,
            ended_ts: null,
            outcome: null,
            last_hb_ts: null,
            hb_cmd: null,
            hb_verified: null,
            run_id: rk,
            explicit_attempt: evExp,
            status: "queued",
            reaped: false,
            activity_started: false,
            hb_tool: false
          }
          runs.set(rk, rrec)
        }
        if (evExp !== null) rrec.explicit_attempt = evExp

        for (const other of cands) {
          if (other === rk || !runs.has(other)) continue
          const orec = runs.get(other)!
          if (
            orec.explicit_attempt !== null &&
            orec.explicit_attempt !== undefined &&
            rrec.explicit_attempt !== null &&
            rrec.explicit_attempt !== undefined &&
            orec.explicit_attempt !== rrec.explicit_attempt
          ) {
            continue
          }
          runs.delete(other)
          rebind(other, rk)
          if (
            orec.started_ts !== null &&
            (rrec.started_ts === null || orec.started_ts < rrec.started_ts)
          ) {
            rrec.started_ts = orec.started_ts
          }
          if (
            orec.ended_ts !== null &&
            (rrec.ended_ts === null || orec.ended_ts > rrec.ended_ts)
          ) {
            rrec.ended_ts = orec.ended_ts
          }
          if (
            orec.last_hb_ts !== null &&
            orec.last_hb_ts !== undefined &&
            (rrec.last_hb_ts === null ||
              rrec.last_hb_ts === undefined ||
              orec.last_hb_ts > rrec.last_hb_ts)
          ) {
            rrec.last_hb_ts = orec.last_hb_ts
            rrec.hb_tool = Boolean(orec.hb_tool)
            rrec.hb_cmd = orec.hb_cmd
            rrec.hb_verified = orec.hb_verified
          }
          rrec.activity_started = Boolean(rrec.activity_started || orec.activity_started)
          if (
            (orec.status === "ended" ||
              orec.status === "dropped" ||
              orec.status === "failed" ||
              orec.status === "reaped") &&
            (rrec.status === "queued" || rrec.status === "running")
          ) {
            rrec.status = orec.status
            rrec.outcome = orec.outcome || rrec.outcome
          }
          if (rrec.kind === null && orec.kind !== null) rrec.kind = orec.kind
          if (rrec.repo === null && orec.repo !== null) rrec.repo = orec.repo
          if (rrec.ticket === null && orec.ticket !== null) rrec.ticket = orec.ticket
          if (rrec.pr === null && orec.pr !== null) rrec.pr = orec.pr
          if (rrec.head === null && orec.head !== null) rrec.head = orec.head
          if (rrec.thread === null && orec.thread !== null) rrec.thread = orec.thread
          if (rrec.item === null && orec.item !== null) rrec.item = orec.item
          if (rrec.attempt === null && orec.attempt !== null) rrec.attempt = orec.attempt
          if (rrec.title === null && orec.title !== null) rrec.title = orec.title
          if (rrec.outcome === null && orec.outcome !== null) rrec.outcome = orec.outcome
        }

        for (const [t, v] of [
          ["a", evExp],
          ["i", ev.item],
          ["t", ev.thread]
        ] as const) {
          const ak = aliasKey(t, v)
          if (ak !== null) runAliases.set(ak, rk)
        }

        if (
          ev.thread &&
          (name === "enqueued" ||
            name === "attempt_started" ||
            name === "launched" ||
            name === "activity_scheduled" ||
            name === "activity_started" ||
            name === "activity_heartbeat" ||
            !curThrRun.has(ev.thread))
        ) {
          curThrRun.set(ev.thread, rk)
        }

        if (kind !== null) rrec.kind = kind
        if (repo !== null) rrec.repo = repo
        if (ticket !== null) rrec.ticket = ticket
        if (pr !== null) rrec.pr = pr
        if (head !== null) rrec.head = head
        if (ev.thread !== null) rrec.thread = ev.thread
        if (ev.item !== null) rrec.item = ev.item
        if (ev.attempt !== null) rrec.attempt = ev.attempt
        if (typeof d.title === "string" && d.title.length > 0) rrec.title = d.title

        if (name === "enqueued" || name === "activity_scheduled") {
          if (rrec.status !== "running" && rrec.status !== "ended" && rrec.status !== "reaped") {
            rrec.status = "queued"
          }
        } else if (name === "attempt_started" || name === "launched" || name === "activity_started") {
          if (
            rrec.status !== "ended" &&
            rrec.status !== "dropped" &&
            rrec.status !== "failed" &&
            rrec.status !== "reaped"
          ) {
            rrec.status = "running"
          }
          if (name === "activity_started") rrec.activity_started = true
          const stTs = finite(d.started)
          const stC = stTs !== null && stTs <= ts ? stTs : ts
          if (rrec.started_ts === null || stC < rrec.started_ts) rrec.started_ts = stC
        } else if (name === "activity_heartbeat") {
          if (
            rrec.status !== "ended" &&
            rrec.status !== "dropped" &&
            rrec.status !== "failed" &&
            rrec.status !== "reaped"
          ) {
            rrec.status = "running"
          }
          if (rrec.started_ts === null) rrec.started_ts = ts
          if (rrec.last_hb_ts === null || rrec.last_hb_ts === undefined || ts >= rrec.last_hb_ts) {
            rrec.last_hb_ts = ts
            rrec.hb_tool = Boolean(d.tool_in_progress || d.in_tool || d.tool)
            rrec.hb_cmd = nonempty(d.command_kind)
            if (Object.prototype.hasOwnProperty.call(d, "progress_verified")) {
              rrec.hb_verified = d.progress_verified
            }
          }
        } else if (
          name === "attempt_ended" ||
          name === "activity_ended" ||
          name === "job_ended" ||
          name === "thread_ended" ||
          name === "thread_archived" ||
          name === "dropped" ||
          name === "launch_failed"
        ) {
          const isDrop = name === "dropped" || name === "launch_failed"
          const outS = isDrop
            ? name
            : String(
                d.status || d.outcome || (name === "thread_archived" ? "archived" : "")
              ).toLowerCase()
          rrec.status =
            name === "dropped" ? "dropped" : name === "launch_failed" ? "failed" : "ended"
          rrec.ended_ts =
            isDrop || rrec.ended_ts === null ? ts : Math.max(rrec.ended_ts, ts)
          if (
            isDrop ||
            (outS.length > 0 && !(name === "job_ended" && rrec.outcome && FAILED_OUTCOMES.has(rrec.outcome)))
          ) {
            rrec.outcome = outS
          }
          if (
            isDrop ||
            outS === "ok" ||
            outS === "completed" ||
            outS === "finished" ||
            outS === "interrupted" ||
            outS === "failed" ||
            outS === "stopped" ||
            outS === "cancelled" ||
            outS === "rolled_back" ||
            outS === "archived" ||
            outS === "cut" ||
            outS === "lost" ||
            outS === "timed_out" ||
            outS === "load_timeout" ||
            outS === "refused"
          ) {
            if (!isDrop && rrec.thread) endedSeq.set(`t:${rrec.thread}`, idx)
            if (typeof rrec.attempt === "string") endedSeq.set(`a:${rrec.attempt}`, idx)
            if (isIntVal(rrec.item)) endedSeq.set(`i:${rrec.item}`, idx)
          }
          if (isDrop || (FAILED_OUTCOMES.has(outS) && ev.actor !== "ticket")) {
            const wt = workTargetKey(ev, rrec)
            if (wt) {
              let m = targetFails.get(wt)
              if (!m) {
                m = new Map()
                targetFails.set(wt, m)
              }
              if (!m.has(rk)) m.set(rk, { ...rrec })
            }
            if (!isDrop && rrec.repo && rrec.ticket !== null && rrec.kind === "build") {
              const dfKey = `${rrec.repo.toLowerCase()}#${rrec.ticket}#${Math.floor(ts / 86400)}`
              let s = dailyFails.get(dfKey)
              if (!s) {
                s = new Set()
                dailyFails.set(dfKey, s)
              }
              s.add(rk)
            }
          }
        } else if (name === "run_reaped") {
          rrec.status = "reaped"
          rrec.reaped = true
          rrec.ended_ts = ts
        }
      }
    }

    if (name === "claim") {
      const cid = String(d.claim_id)
      const act = String(d.action)
      const hs = finite(d.held_since)
      let c = claims.get(cid)
      if (!c) {
        c = { ev, acq: -1, th_seq: null, th: null, held: null }
        claims.set(cid, c)
      }
      c.ev = ev
      if (act === "acquire" && repoL && ticket !== null) {
        claimCur.set(`${repoL}#${ticket}`, cid)
        c.acq = idx
        c.th_seq = idx
        c.th = d.thread ?? null
        c.held = hs !== null ? hs : ts
        relClaims.delete(cid)
      } else if (act === "handover") {
        if ((d.thread ?? null) !== c.th) {
          c.th_seq = idx
          c.th = d.thread ?? null
        }
        if (c.held === null) c.held = hs !== null ? hs : ts
      } else if (act === "release") {
        relClaims.add(cid)
      }
    } else if (name === "claim_released") {
      const rcid = d.claim_id
      if (typeof rcid === "string" && rcid.length > 0) {
        relClaims.add(rcid)
      } else if (repoL && ticket !== null) {
        const prev = claimCur.get(`${repoL}#${ticket}`)
        if (prev) relClaims.add(prev)
      }
    }
  }

  const activeCids = new Set(claimCur.values())
  const liveClaims: Array<readonly [string, CoercedReapEvent]> = []
  const supClaims: Array<readonly [string, CoercedReapEvent]> = []
  for (const [cid, c] of claims.entries()) {
    const cev = c.ev
    const cd = cev.data
    const act = String(cd.action)
    if (
      !relClaims.has(cid) &&
      act !== "release" &&
      !(act === "stuck" && Object.prototype.hasOwnProperty.call(cd, "hint"))
    ) {
      if (activeCids.has(cid)) liveClaims.push([cid, cev])
      else supClaims.push([cid, cev])
    }
  }

  const { deadRuns, warnings, flaggedIds, flaggedThrs, flaggedItems, claimToRun } = evalRuns(
    {
      ...opts,
      runs,
      prStatus,
      prHead,
      prCap,
      prVerdicts,
      tickets,
      tkOpen,
      extraOpenPrs,
      reapedKeys,
      archivedThrs,
      curThrRun,
      earlyEnds,
      dailyFails,
      targetFails,
      targetReaped,
      claimLimits,
      liveClaims
    },
    nowF,
    false
  )

  const allReapedL = new Map<string, string>()
  for (const k of [...flaggedIds, ...reapedKeys]) {
    allReapedL.set(k.toLowerCase(), k)
  }

  const claimsOut: Array<ClaimToFree> = []
  const seen = new Set<string>()
  for (const [cid, cev] of supClaims) {
    const cd = cev.data
    const crepo = cev.repo ?? ""
    seen.add(cid)
    claimsOut.push({
      claim_id: cid,
      repo: crepo,
      ticket: cev.ticket ?? 0,
      owner: String(cd.owner),
      reason: "superseded",
      thread: typeof cd.thread === "string" ? cd.thread : null,
      pr: isIntVal(cd.pr) ? cd.pr : claimOwnerPr(String(cd.owner), crepo.toLowerCase()),
      run_id: null
    })
  }

  for (const [cid, cev] of liveClaims) {
    if (seen.has(cid)) continue
    const c = claims.get(cid)!
    const cd = cev.data
    const crepo = cev.repo ?? ""
    const cticket = cev.ticket ?? 0
    const crepoL = crepo.toLowerCase()
    const owner = String(cd.owner)
    const ownBase = partition1(owner, " (coordq #")[0]
    const cthr = typeof cd.thread === "string" && cd.thread.length > 0 ? cd.thread : null
    const cpr = isIntVal(cd.pr) ? cd.pr : claimOwnerPr(owner, crepoL)
    const acq = c.acq
    const thSeq = c.th_seq !== null ? c.th_seq : c.acq
    const held = c.held !== null ? c.held : cev.ts
    const isTk = owner.toLowerCase().startsWith("ticket:")
    const itemId = ownerCoordqItem(owner)
    const trec = tickets.get(`${crepoL}#${cticket}`)
    const tm = trec && Array.isArray(trec.merged) ? (trec.merged as readonly [number, number, number, boolean]) : null

    const prOk =
      (cpr !== null && (prMseq.get(`${crepoL}#${cpr}`) ?? -1) > acq) ||
      (!isTk && cpr === null && (prMseq.get(`${crepoL}#${cticket}`) ?? -1) > acq) ||
      (isTk && tm !== null && tm[0] > acq && (tm[3] || nowF - tm[1] >= PARTIAL_MERGE_GRACE))

    const linkedRaw =
      claimToRun.get(cid) ??
      allReapedL.get(ownBase.toLowerCase()) ??
      (cthr !== null ? flaggedThrs.get(cthr) : undefined) ??
      (itemId !== null ? flaggedItems.get(itemId) : undefined)
    const linked = linkedRaw ?? null

    let rsn: string | null = null
    if (prOk) {
      rsn = "pr_merged"
    } else if (trec && trec.closed_ts !== null && trec.closed_ts >= held) {
      rsn = "ticket_closed"
    } else if (
      !isTk &&
      ((cthr !== null && (endedSeq.get(`t:${cthr}`) ?? -1) > thSeq) ||
        (endedSeq.get(`a:${ownBase}`) ?? -1) > acq ||
        (itemId !== null && (endedSeq.get(`i:${itemId}`) ?? -1) > acq))
    ) {
      rsn = "thread_completed"
    } else if (Number(cd.expires_at) <= nowF) {
      rsn = "lease_expired"
    } else if (linked !== null) {
      rsn = "run_reaped"
    }

    if (rsn !== null) {
      seen.add(cid)
      claimsOut.push({
        claim_id: cid,
        repo: crepo,
        ticket: cticket,
        owner,
        reason: rsn,
        thread: cthr,
        pr: cpr,
        run_id: linked
      })
    }
  }

  return {
    runs: deadRuns,
    claims: claimsOut,
    events: buildEvents(deadRuns, claimsOut, nowF),
    unknown: unk,
    warnings
  }
}

export const deadEffect = (state: unknown, now: number): Effect.Effect<ReapPlan> =>
  Effect.sync(() => dead(state, now))
