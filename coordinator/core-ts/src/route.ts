import { Effect, Schema } from "effect"
import { isRecord, type UnknownRecord } from "./gate"
import { KNOWN_EVENTS } from "./journal_views"

export const LISTS = ["build", "fix", "review", "panel"] as const
export type ModelListName = (typeof LISTS)[number]

export const COOLDOWN_BASE_SECONDS = 180.0
export const COOLDOWN_MAX_SECONDS = 900.0
export const QUOTA_BLOCK_SECONDS = 3600.0
const MAX_TS = 253402300799.0

const VENDORS: ReadonlyArray<readonly [string, string]> = [
  ["claude", "anthropic"],
  ["gpt", "openai"],
  ["o3", "openai"],
  ["o4", "openai"],
  ["kimi", "moonshot"],
  ["gemini", "google"],
  ["grok", "xai"],
  ["deepseek", "deepseek"],
  ["glm", "zai"],
  ["qwen", "qwen"],
  ["minimax", "minimax"],
  ["cursor", "cursor"]
]

const QUOTA_WORDS: ReadonlyArray<string> = [
  "spend limit",
  "usage limit",
  "quota exhausted",
  "quota exceeded",
  "insufficient_quota",
  "exceeded your current quota",
  "no credits remaining",
  "credit balance",
  "insufficient balance"
]

const RATE_LIMIT_WORDS: ReadonlyArray<string> = [
  "rate limit",
  "rate_limit",
  "too many requests",
  "service_overloaded",
  "overloaded",
  "retry delay",
  "try again later"
]

const REVIEW_KINDS: ReadonlySet<string> = new Set([
  "review",
  "gate",
  "prereview",
  "vote"
])

const FIX_KINDS: ReadonlySet<string> = new Set([
  "fix",
  "check",
  "prereview-fix"
])

const EV_KIND: Readonly<Record<string, string>> = {
  provider_exhausted: "exhausted",
  provider_blocked: "blocked",
  provider_rate_limited: "rate_limit",
  provider_probe_failed: "probe_failed"
}

const REFUSAL_KINDS: ReadonlySet<string> = new Set(Object.values(EV_KIND))
const LEARNED_KINDS: ReadonlySet<string> = new Set([...Object.values(EV_KIND), "capacity"])

const END_EVS: ReadonlySet<string> = new Set([
  "attempt_ended",
  "job_ended",
  "launch_failed",
  "dropped",
  "thread_ended",
  "run_reaped"
])

const STATUS_RE = /^[1-5][0-9]{2}$/
const RETRY_DELAY_RE = /requested\s+(\d+)\s*s\s+retry delay/
const RESETS_UTC_RE = /resets at\s+(\d{1,2}):(\d{2})\s*UTC/
const ISO_MOMENT_RE =
  /^(\d{4})-(\d{2})-(\d{2})(?:[Tt ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d+))?)?(?:([Zz])|([+-])(\d{2}):?(\d{2}))?)?$/

export interface ModelSelection {
  readonly instanceId: string
  readonly model: string
  readonly options?: ReadonlyArray<UnknownRecord>
}

export interface ModelEntry {
  readonly id: string
  readonly selection: ModelSelection
  readonly vendor: string
  readonly leads?: ReadonlyArray<string>
  readonly only?: ReadonlyArray<string>
}

const SOL_OPT: ReadonlyArray<UnknownRecord> = [{ id: "reasoningEffort", value: "max" }]
const LIGHT = ["quick", "chore", "standard", "ui", "research"] as const
const HARD = ["rca", "risky", "design", "hard"] as const

function makeModel(
  eid: string,
  inst: string,
  model: string,
  opt: ReadonlyArray<UnknownRecord> = [],
  leads: ReadonlyArray<string> = [],
  only: ReadonlyArray<string> = []
): ModelEntry {
  const sel: ModelSelection =
    opt.length > 0
      ? { instanceId: inst, model, options: opt.map((o) => ({ ...o })) }
      : { instanceId: inst, model }
  const leafModel = (model.split("/").pop() ?? "").toLowerCase()
  const vendor = VENDORS.find(([p]) => leafModel.startsWith(p))?.[1] ?? inst
  return {
    id: eid,
    selection: sel,
    vendor,
    ...(leads.length > 0 ? { leads: [...leads] } : {}),
    ...(only.length > 0 ? { only: [...only] } : {})
  }
}

export const DEFAULT_MODELS: Readonly<Record<ModelListName, ReadonlyArray<ModelEntry>>> = {
  build: [
    makeModel("neon", "antigravity", "gemini-4-neon", [], HARD),
    makeModel("cursor", "cursor", "default"),
    makeModel("terra", "codex", "gpt-6.1-terra", [], [], LIGHT),
    makeModel("sonnet", "claudeAgent", "claude-sonnet-5-5", [], [], LIGHT),
    makeModel("carbon", "antigravity", "gemini-4-carbon", [], [], LIGHT),
    makeModel("sol", "codex", "gpt-6.2-sol", SOL_OPT, HARD, HARD),
    makeModel("opus", "claudeAgent", "claude-opus-5-5", [], HARD, HARD)
  ],
  fix: [
    makeModel("neon", "antigravity", "gemini-4-neon"),
    makeModel("sol-max", "codex", "gpt-6.2-sol", SOL_OPT),
    makeModel("cursor", "cursor", "default"),
    makeModel("sonnet", "claudeAgent", "claude-sonnet-5-5"),
    makeModel("carbon", "antigravity", "gemini-4-carbon")
  ],
  review: [
    makeModel("astra-api", "openai-api", "openai/gpt-6.2-astra"),
    makeModel("astra-sub", "codex", "gpt-6.2-astra"),
    makeModel("opus-api", "anthropic-api", "anthropic/claude-opus-5-5"),
    makeModel("opus-sub", "claudeAgent", "claude-opus-5-5"),
    makeModel("neon", "antigravity", "gemini-4-neon"),
    makeModel("sol", "codex", "gpt-6.2-sol")
  ],
  panel: [
    makeModel("fable", "claudeAgent", "claude-fable-5-2"),
    makeModel("astra", "codex", "gpt-6.2-astra"),
    makeModel("grok", "cursor", "grok-4.7"),
    makeModel("sonnet", "claudeAgent", "claude-sonnet-5-5")
  ]
}

export interface ProviderLimit {
  readonly provider: string
  readonly kind: string
  readonly until: number
  readonly since: number
  readonly strikes: number
  readonly reason: string | null
}

export interface OpenRun {
  readonly attempt: string
  readonly identity: string
  readonly item: string | number | null
  readonly thread: string | null
}

export type RouteStatsTuple = readonly [number, number, number, number, number]

export interface RouteUnknown {
  readonly index: number
  readonly event: string | null
  readonly reason: string
}

export interface RouteState {
  readonly models: Readonly<Record<string, ReadonlyArray<ModelEntry>>>
  readonly limits: Readonly<Record<string, ProviderLimit>>
  readonly capacity: Readonly<Record<string, number>>
  readonly active_counts: Readonly<Record<string, number>>
  readonly now: number
  readonly unknown: ReadonlyArray<RouteUnknown>
  readonly open_runs: Readonly<Record<string, OpenRun>>
  readonly stats: Readonly<Record<string, RouteStatsTuple>>
  readonly events_seen: number
}

export const RouteDecisionSchema = Schema.Struct({
  entry_id: Schema.String,
  selection: Schema.Record(Schema.String, Schema.Unknown),
  vendor: Schema.String,
  identity: Schema.String,
  list_name: Schema.String,
  task_type: Schema.String,
  fallback: Schema.Boolean,
  reason: Schema.String,
  why: Schema.Record(Schema.String, Schema.Unknown),
  unknown: Schema.Array(
    Schema.Struct({
      index: Schema.Int,
      event: Schema.NullOr(Schema.String),
      reason: Schema.String
    })
  )
})

export interface RouteDecision {
  readonly entry_id: string
  readonly selection: Readonly<UnknownRecord>
  readonly vendor: string
  readonly identity: string
  readonly list_name: string
  readonly task_type: string
  readonly fallback: boolean
  readonly reason: string
  readonly why: Readonly<UnknownRecord>
  readonly unknown: ReadonlyArray<RouteUnknown>
}

export interface FoldOptions {
  readonly models?: Readonly<Record<string, unknown>> | null
  readonly now?: number | null
  readonly blocked?: unknown
  readonly active_counts?: Readonly<Record<string, unknown>> | null
  readonly base?: RouteState | null
}

export interface RouteTask {
  readonly list?: string
  readonly list_name?: string
  readonly kind?: string
  readonly task_type?: string
  readonly taskType?: string
  readonly type?: string
  readonly preferred?: string
  readonly builder?: string
  readonly reviewer?: string
  readonly now?: number | null
  readonly active_counts?: Readonly<Record<string, unknown>> | null
  readonly builder_models?: ReadonlyArray<unknown>
  readonly builder_model?: unknown
  readonly builder_vendor?: string | null
  readonly exclude_vendors?: ReadonlyArray<unknown>
  readonly allow?: (entry: ModelEntry) => boolean
  readonly refused?: ReadonlyArray<unknown>
  readonly tried?: ReadonlyArray<unknown>
}

const str = (v: unknown): string | null =>
  typeof v === "string" && v.length > 0 ? v : null

const leaf = (s: string): string => {
  const idx = s.lastIndexOf("/")
  return idx >= 0 ? s.slice(idx + 1) : s
}

const isSeq = (v: unknown): v is Iterable<unknown> =>
  typeof v !== "string" &&
  !(v instanceof Uint8Array) &&
  v !== null &&
  v !== undefined &&
  typeof (v as Iterable<unknown>)[Symbol.iterator] === "function"

const itemKey = (v: unknown): string | number | null =>
  (typeof v === "number" && Number.isInteger(v)) || (typeof v === "string" && v.length > 0)
    ? v
    : null

const finiteNum = (v: unknown): number | null =>
  typeof v === "number" && Number.isFinite(v) ? v : null

const firstNum = (d: UnknownRecord, ...keys: ReadonlyArray<string>): number | null => {
  for (const k of keys) {
    const v = finiteNum(d[k])
    if (v !== null) return v
  }
  return null
}

const cooldownDelay = (strikes: number): number =>
  Math.min(
    COOLDOWN_MAX_SECONDS,
    COOLDOWN_BASE_SECONDS * 2 ** Math.min(Math.max(0, strikes - 1), 6)
  )

const nextCooldown = (
  limits: Readonly<Record<string, ProviderLimit>>,
  prov: string,
  now: number
): number => {
  const p = limits[prov]
  return cooldownDelay((p && p.until > now ? p.strikes : 0) + 1)
}

const posCounts = (raw: UnknownRecord): Record<string, number> => {
  const out: Record<string, number> = {}
  for (const [k, v] of Object.entries(raw)) {
    if (typeof v === "number" && Number.isInteger(v) && v > 0) {
      out[k] = v
    }
  }
  return out
}

const copySel = (sel: UnknownRecord): UnknownRecord => {
  const out: UnknownRecord = {
    instanceId: sel.instanceId,
    model: sel.model
  }
  if (Array.isArray(sel.options)) {
    out.options = sel.options.map((o) => (isRecord(o) ? { ...o } : o))
  }
  return out
}

const badNums = (
  d: UnknownRecord,
  nonneg: ReadonlyArray<string> = [],
  pos: ReadonlyArray<string> = [],
  anyF: ReadonlyArray<string> = []
): boolean => {
  const nonnegSet = new Set(nonneg)
  const posSet = new Set(pos)
  for (const k of [...nonneg, ...pos, ...anyF]) {
    if (Object.prototype.hasOwnProperty.call(d, k) && d[k] !== null && d[k] !== undefined) {
      const v = finiteNum(d[k])
      if (v === null || (nonnegSet.has(k) && v < 0) || (posSet.has(k) && v <= 0)) {
        return true
      }
    }
  }
  return false
}

function parseMoment(v: unknown): number | null {
  const s = str(v)
  if (s === null) return null
  const m = ISO_MOMENT_RE.exec(s)
  if (!m) return null
  const year = Number.parseInt(m[1]!, 10)
  const month = Number.parseInt(m[2]!, 10)
  const day = Number.parseInt(m[3]!, 10)
  const hour = m[4] ? Number.parseInt(m[4], 10) : 0
  const min = m[5] ? Number.parseInt(m[5], 10) : 0
  const sec = m[6] ? Number.parseInt(m[6], 10) : 0
  const fracStr = m[7] ?? ""
  if (month < 1 || month > 12 || day < 1 || day > 31 || hour > 23 || min > 59 || sec > 59) {
    return null
  }
  const dt = new Date(Date.UTC(year, month - 1, day, hour, min, sec))
  if (
    dt.getUTCFullYear() !== year ||
    dt.getUTCMonth() !== month - 1 ||
    dt.getUTCDate() !== day
  ) {
    return null
  }
  const fracSec = fracStr ? Number.parseFloat(`0.${(fracStr + "000000").slice(0, 6)}`) : 0
  let offsetSec = 0
  if (m[9] && m[10] && m[11]) {
    const sign = m[9] === "+" ? 1 : -1
    const oh = Number.parseInt(m[10], 10)
    const om = Number.parseInt(m[11], 10)
    if (oh > 23 || om > 59) return null
    offsetSec = sign * (oh * 3600 + om * 60)
  }
  return dt.getTime() / 1000 + fracSec - offsetSec
}

function normTaskType(kind: unknown, taskType: unknown): string {
  const rt = (str(taskType) ?? "").trim().toLowerCase()
  const rk = (str(kind) ?? "").trim().toLowerCase()
  if (REVIEW_KINDS.has(rt) || REVIEW_KINDS.has(rk)) return "review"
  if (FIX_KINDS.has(rt) || FIX_KINDS.has(rk)) return "fix"
  if (rt === "panel" || rk === "panel") return "panel"
  return rt && rt !== "build" ? rt : "standard"
}

export function identity(selection: unknown): string {
  if (!isRecord(selection)) return ""
  const inst = str(selection.instanceId)
  const model = str(selection.model)
  return inst && model ? `${inst}:${leaf(model)}` : ""
}

export function isRetiredMorph(value: unknown): boolean {
  let inst = ""
  let model = ""
  if (isRecord(value)) {
    inst = String(value.instanceId || "").toLowerCase()
    model = String(value.model || "").toLowerCase()
  } else if (typeof value === "string") {
    const idx = value.indexOf(":")
    if (idx === -1) {
      inst = value.toLowerCase()
      model = ""
    } else {
      inst = value.slice(0, idx).toLowerCase()
      model = value.slice(idx + 1).toLowerCase()
    }
  }
  return (
    inst === "morph" ||
    model.startsWith("morph/") ||
    model.startsWith("morph-") ||
    (isRecord(value) && model.includes("/morph-"))
  )
}

export function vendorOf(
  model: unknown,
  models: Readonly<Record<string, unknown>> = DEFAULT_MODELS
): string | null {
  let wantId = ""
  let low = ""
  let names: ReadonlyArray<string> = []

  if (isRecord(model)) {
    wantId = identity(model).toLowerCase()
    low = (str(model.model) ?? "").trim().toLowerCase()
    names = low ? [leaf(low).split(":")[0] ?? ""] : []
  } else {
    low = (str(model) ?? "").trim().toLowerCase()
    const idx = low.indexOf(":")
    if (idx !== -1) {
      const inst = low.slice(0, idx)
      const rest = low.slice(idx + 1)
      const leafRest = leaf(rest)
      wantId = inst && leafRest ? `${inst}:${leafRest}` : ""
      names = [leafRest, leaf(inst)]
    } else {
      names = low ? [leaf(low)] : []
    }
  }

  const entries: Array<UnknownRecord & { selection: UnknownRecord }> = []
  for (const g of Object.values(models)) {
    if (!isSeq(g)) continue
    for (const e of g) {
      if (isRecord(e) && isRecord(e.selection)) {
        entries.push(e as UnknownRecord & { selection: UnknownRecord })
      }
    }
  }

  if (wantId) {
    for (const e of entries) {
      if (identity(e.selection).toLowerCase() === wantId) {
        const v = str(e.vendor)
        if (v) return v
      }
    }
  }

  for (const n of names) {
    if (!n) continue
    for (const e of entries) {
      if (leaf(String(e.selection.model || "")).toLowerCase() === n) {
        const v = str(e.vendor)
        if (v) return v
      }
    }
  }

  for (const n of names) {
    if (!n) continue
    for (const [p, v] of VENDORS) {
      if (n.startsWith(p)) return v
    }
  }

  if (wantId.startsWith("cursor:") || low.startsWith("cursor:") || low.startsWith("cursor/")) {
    return "cursor"
  }
  return null
}

function normalizeModels(
  raw: unknown
): Readonly<Record<ModelListName, ReadonlyArray<ModelEntry>>> {
  if (!isRecord(raw)) return DEFAULT_MODELS
  const out: Record<ModelListName, ReadonlyArray<ModelEntry>> = {
    build: DEFAULT_MODELS.build,
    fix: DEFAULT_MODELS.fix,
    review: DEFAULT_MODELS.review,
    panel: DEFAULT_MODELS.panel
  }
  for (const ln of LISTS) {
    const rawList = raw[ln]
    if (isSeq(rawList)) {
      const filtered: Array<ModelEntry> = []
      for (const e of rawList) {
        if (isRecord(e) && str(e.id) && str(e.vendor) && identity(e.selection)) {
          filtered.push(e as unknown as ModelEntry)
        }
      }
      out[ln] = filtered.length > 0 ? filtered : DEFAULT_MODELS[ln]
    }
  }
  return out
}

function recordLimit(
  limits: Record<string, ProviderLimit>,
  prov: string,
  kind: string,
  until: number,
  since: number,
  reason: string | null = null,
  escalate = false
): void {
  if (!prov || isRetiredMorph(prov)) return
  const prev = limits[prov]
  const active = prev !== undefined && prev.until > since ? prev : undefined
  let effUntil = until
  let effKind = kind
  if (active && active.until > until) {
    effUntil = active.until
    effKind = active.kind
  }
  const strikes =
    active && (escalate || effKind === active.kind) ? active.strikes + 1 : 1
  limits[prov] = {
    provider: prov,
    kind: effKind,
    until: effUntil,
    since: active ? Math.max(since, active.since) : since,
    strikes,
    reason: reason || (active ? active.reason : null)
  }
}

function seedBlocked(
  blocked: unknown,
  limits: Record<string, ProviderLimit>,
  now: number
): void {
  const items: Array<readonly [string, unknown]> = []
  if (isRecord(blocked)) {
    const src = isRecord(blocked.blocked) ? blocked.blocked : blocked
    for (const [k, v] of Object.entries(src)) items.push([k, v])
  } else if (isSeq(blocked)) {
    for (const p of blocked) {
      if (typeof p === "string") items.push([p, null])
    }
  }
  for (const [prov, e] of items) {
    if (!str(prov)) continue
    if (isRecord(e)) {
      const f = finiteNum(e.expires_at)
      const exp = f !== null ? f : parseMoment(e.until)
      recordLimit(
        limits,
        prov,
        e.cooldown ? "rate_limit" : "blocked",
        exp === null ? Infinity : exp,
        finiteNum(e.blocked_at) || now,
        str(e.reason)
      )
    } else {
      recordLimit(limits, prov, "blocked", Infinity, now)
    }
  }
}

function checkShape(
  raw: unknown
): readonly [string | null, UnknownRecord, number | null, string | null] {
  if (!isRecord(raw)) return [null, {}, null, "not_a_mapping"]
  const tsRaw = raw.ts
  const ev = str(raw.event)
  const data = raw.data
  const ts = tsRaw !== undefined && tsRaw !== null ? finiteNum(tsRaw) : null
  if (tsRaw !== undefined && tsRaw !== null && ts === null) {
    return [ev, {}, null, "bad_ts"]
  }
  if (ev === null) {
    if (
      raw.kind === "reset" &&
      str(raw.provider) !== null &&
      finiteNum(raw.at) !== null
    ) {
      return ["_quota_reset", raw, ts, null]
    }
    return [null, {}, ts, "missing_event"]
  }
  if (data !== undefined && data !== null && !isRecord(data)) {
    return [ev, {}, ts, "bad_data"]
  }
  for (const [fld, chk, errCode] of [
    ["item", itemKey, "bad_item"],
    ["attempt", itemKey, "bad_attempt"],
    ["thread", str, "bad_thread"]
  ] as const) {
    if (raw[fld] !== undefined && raw[fld] !== null && chk(raw[fld]) === null) {
      return [ev, {}, ts, errCode]
    }
  }

  const d: UnknownRecord = isRecord(data) ? data : {}
  const hasProv = (str(d.provider) ?? str(raw.provider)) !== null
  let err: string | null = null

  if (
    !KNOWN_EVENTS.has(ev) &&
    (ev.includes("route") ||
      ev.includes("provider") ||
      ev.includes("limit") ||
      ev.includes("quota"))
  ) {
    err = "unknown_route_event"
  } else if (Object.prototype.hasOwnProperty.call(EV_KIND, ev) || ev === "provider_unblocked") {
    err = !hasProv
      ? "bad_provider_event"
      : badNums(d, ["seconds"], [], ["reset_at", "expires_at"])
        ? "bad_limit_value"
        : null
  } else if (
    ev === "route_observed" &&
    (str(d.provider) === null ||
      typeof d.success !== "boolean" ||
      badNums(d, [], ["demand"]))
  ) {
    err = "bad_route_observed"
  } else if (
    ev === "limit_learned" &&
    (!hasProv ||
      (d.kind !== undefined &&
        d.kind !== null &&
        (typeof d.kind !== "string" || !LEARNED_KINDS.has(d.kind))) ||
      badNums(d, ["seconds"], ["capacity", "demand"], ["reset_at", "expires_at"]) ||
      (firstNum(d, "capacity", "demand", "reset_at", "expires_at", "seconds") === null &&
        (typeof d.kind !== "string" || !REFUSAL_KINDS.has(d.kind))))
  ) {
    err = "bad_limit_learned"
  } else if (
    ev === "route_result" &&
    ((Object.prototype.hasOwnProperty.call(d, "verified") &&
      typeof d.verified !== "boolean") ||
      badNums(d, ["cost_usd", "seconds"]))
  ) {
    err = "bad_route_result"
  } else if (
    ev === "job_ended" &&
    d.outcome === "refused" &&
    (d.kind === "quota_or_billing" || d.kind === "rate_limit") &&
    badNums(d, [], [], ["reset"])
  ) {
    err = "bad_limit_value"
  }

  return [ev, d, ts, err]
}

export const statsKey = (
  taskType: string,
  prov: string | null,
  mod: string
): string => JSON.stringify([taskType, prov, mod])

export function fold(events: Iterable<unknown>, opts?: FoldOptions): RouteState {
  const base = opts?.base ?? null
  const catalog = normalizeModels(
    opts?.models !== undefined && opts?.models !== null
      ? opts.models
      : base
        ? base.models
        : DEFAULT_MODELS
  )
  const limits: Record<string, ProviderLimit> = base ? { ...base.limits } : {}
  const capacity: Record<string, number> = base ? { ...base.capacity } : {}
  const openRuns: Record<string, OpenRun> = base ? { ...base.open_runs } : {}
  const stats: Record<string, RouteStatsTuple> = base ? { ...base.stats } : {}
  const unk: Array<RouteUnknown> = base ? [...base.unknown] : []
  let maxTs = base ? base.now : 0.0
  let seen = base ? base.events_seen : 0

  const itemToRun = new Map<string | number, string>()
  const threadToRun = new Map<string, string>()
  for (const [a, r] of Object.entries(openRuns)) {
    if (r.item !== null) itemToRun.set(r.item, a)
    if (r.thread) threadToRun.set(r.thread, a)
  }

  const seedNow = finiteNum(opts?.now)
  if (opts?.blocked !== undefined && opts?.blocked !== null) {
    seedBlocked(opts.blocked, limits, seedNow !== null ? seedNow : maxTs)
  }

  const unlink = (run: OpenRun): void => {
    if (run.item !== null && itemToRun.get(run.item) === run.attempt) {
      itemToRun.delete(run.item)
    }
    if (run.thread && threadToRun.get(run.thread) === run.attempt) {
      threadToRun.delete(run.thread)
    }
  }

  const findRun = (att: unknown, item: unknown, thr: unknown): OpenRun | undefined => {
    const sAtt = str(att)
    if (sAtt) return openRuns[sAtt]
    const ik = itemKey(item)
    const fromItem = ik !== null ? itemToRun.get(ik) : undefined
    if (fromItem) return openRuns[fromItem]
    const sThr = str(thr)
    const fromThr = sThr !== null ? threadToRun.get(sThr) : undefined
    return fromThr ? openRuns[fromThr] : undefined
  }

  for (const raw of events) {
    const [ev, d, ts, err] = checkShape(raw)
    if (err !== null || ev === null) {
      unk.push({ index: seen, event: ev, reason: err ?? "unknown" })
      seen += 1
      continue
    }
    const row = raw as UnknownRecord
    seen += 1
    if (ts !== null && ts > maxTs) maxTs = ts
    const evTs = ts !== null ? ts : maxTs
    const provD = str(d.provider) ?? str(row.provider) ?? ""

    if (ev === "_quota_reset") {
      recordLimit(
        limits,
        String(row.provider),
        "exhausted",
        Number(row.at),
        evTs,
        "quota_reset"
      )
    } else if (ev === "provider_unblocked") {
      delete limits[provD]
    } else if (ev === "provider_probe_failed") {
      recordLimit(limits, provD, "probe_failed", Infinity, evTs, str(d.error), true)
    } else if (Object.prototype.hasOwnProperty.call(EV_KIND, ev) || ev === "limit_learned") {
      if (ev === "limit_learned") {
        const cap = firstNum(d, "capacity", "demand")
        if (cap !== null) {
          const colonIdx = provD.indexOf(":")
          const capKey = colonIdx >= 0 ? provD.slice(0, colonIdx) : provD
          capacity[capKey] = cap
        }
      }
      const reset = firstNum(d, "reset_at", "expires_at")
      const secs = finiteNum(d.seconds)
      const rawK = str(d.kind)
      if (
        ev !== "limit_learned" ||
        reset !== null ||
        secs !== null ||
        (rawK !== null && REFUSAL_KINDS.has(rawK))
      ) {
        const lkind =
          rawK !== null && REFUSAL_KINDS.has(rawK)
            ? rawK
            : (EV_KIND[ev] ??
              (secs !== null ? "rate_limit" : reset !== null ? "exhausted" : "blocked"))
        const until =
          lkind === "rate_limit" && reset === null
            ? evTs + (secs && secs > 0 ? secs : nextCooldown(limits, provD, evTs))
            : reset !== null
              ? reset
              : secs && secs > 0
                ? evTs + secs
                : Infinity
        recordLimit(
          limits,
          provD,
          lkind,
          until,
          evTs,
          str(d.reason) ?? (ev === "provider_exhausted" ? lkind : null),
          lkind === "rate_limit"
        )
      }
    } else if (ev === "route_observed") {
      const prov = String(d.provider)
      const dem = finiteNum(d.demand)
      const ok = Boolean(d.success)
      if (dem && dem > 0) {
        capacity[prov] = ok
          ? Math.max(capacity[prov] ?? dem, dem)
          : Math.max(1.0, Math.min(capacity[prov] ?? dem, dem - 1.0))
      }
      if (!ok) {
        const mod = str(row.model) ?? str(d.model)
        const reset = firstNum(d, "reset_at", "expires_at")
        const secs = finiteNum(d.seconds)
        if (reset !== null || (secs !== null && secs > 0)) {
          const targetProv = mod && !prov.includes(":") ? `${prov}:${leaf(mod)}` : prov
          recordLimit(
            limits,
            targetProv,
            "rate_limit",
            reset !== null ? reset : evTs + (secs ?? 0.0),
            evTs,
            str(d.reason),
            true
          )
        }
      }
    } else if (ev === "route_result") {
      const mod = str(row.model) ?? str(d.model)
      if (mod) {
        const sk = statsKey(
          normTaskType(row.kind, d.taskType || d.task_type),
          provD || null,
          leaf(mod)
        )
        const prev = stats[sk] ?? [0, 0, 0, 0.0, 0.0]
        const [c, v, cp, cost, sec] = prev
        const passed = d.verified === true
        stats[sk] = [
          c + 1,
          v + (passed ? 1 : 0),
          cp + (passed || d.outcome === "completed" ? 1 : 0),
          cost + (finiteNum(d.cost_usd) ?? 0.0),
          sec + (finiteNum(d.seconds) ?? 0.0)
        ]
      }
    } else if (ev === "attempt_started") {
      const att = str(row.attempt)
      const mod = str(row.model)
      if (att && mod && provD) {
        const prev = openRuns[att]
        if (prev) unlink(prev)
        const thr = str(row.thread)
        const item = itemKey(row.item)
        openRuns[att] = {
          attempt: att,
          identity: `${provD}:${leaf(mod)}`,
          item,
          thread: thr
        }
        if (item !== null) itemToRun.set(item, att)
        if (thr) threadToRun.set(thr, att)
      }
    } else if (ev === "launched") {
      const thr = str(row.thread)
      if (thr) {
        const run = findRun(row.attempt, itemKey(row.item), null)
        if (run) {
          if (run.thread && threadToRun.get(run.thread) === run.attempt) {
            threadToRun.delete(run.thread)
          }
          openRuns[run.attempt] = { ...run, thread: thr }
          threadToRun.set(thr, run.attempt)
        }
      }
    } else if (END_EVS.has(ev)) {
      const run = findRun(row.attempt, itemKey(row.item), row.thread)
      if (run) {
        delete openRuns[run.attempt]
        unlink(run)
      }
      if (
        ev === "job_ended" &&
        d.outcome === "refused" &&
        (d.kind === "quota_or_billing" || d.kind === "rate_limit") &&
        provD
      ) {
        const reset = finiteNum(d.reset)
        if (reset !== null && evTs < reset && reset <= MAX_TS) {
          recordLimit(limits, provD, "exhausted", reset, evTs, String(d.kind))
        } else if (d.kind === "quota_or_billing") {
          recordLimit(limits, provD, "blocked", Infinity, evTs, "quota_or_billing")
        } else {
          recordLimit(
            limits,
            provD,
            "rate_limit",
            evTs + nextCooldown(limits, provD, evTs),
            evTs,
            "rate_limit",
            true
          )
        }
      }
    }
  }

  let effCounts: Record<string, number>
  if (isRecord(opts?.active_counts)) {
    effCounts = posCounts(opts.active_counts)
  } else {
    effCounts = {}
    for (const r of Object.values(openRuns)) {
      if (r.identity) {
        effCounts[r.identity] = (effCounts[r.identity] ?? 0) + 1
      }
    }
  }

  return {
    models: catalog,
    limits,
    capacity,
    active_counts: effCounts,
    now: seedNow !== null ? seedNow : maxTs,
    unknown: unk,
    open_runs: openRuns,
    stats,
    events_seen: seen
  }
}

const isRouteState = (v: unknown): v is RouteState =>
  isRecord(v) &&
  isRecord(v.models) &&
  isRecord(v.limits) &&
  isRecord(v.capacity) &&
  isRecord(v.active_counts) &&
  typeof v.now === "number" &&
  Array.isArray(v.unknown) &&
  isRecord(v.open_runs) &&
  isRecord(v.stats)

function asState(state: unknown): RouteState {
  if (isRouteState(state)) return state
  if (isRecord(state)) {
    const rawEv = state.events
    const evOk = isSeq(rawEv)
    const st = fold(evOk ? rawEv : [], {
      models: isRecord(state.models) ? state.models : null,
      now: finiteNum(state.now),
      blocked: state.blocked,
      active_counts: isRecord(state.active_counts) ? state.active_counts : null
    })
    return evOk
      ? st
      : {
          ...st,
          unknown: [{ index: -1, event: null, reason: "bad_events" }, ...st.unknown]
        }
  }
  if (isSeq(state)) return fold(state)
  return {
    models: DEFAULT_MODELS,
    limits: {},
    capacity: {},
    active_counts: {},
    now: 0.0,
    unknown: [{ index: -1, event: null, reason: "bad_state" }],
    open_runs: {},
    stats: {},
    events_seen: 0
  }
}

type ScoreKey = readonly [
  boolean,
  number,
  number,
  number,
  number,
  number,
  number,
  number,
  number
]

function cmpScoreKey(a: ScoreKey, b: ScoreKey): number {
  for (let i = 0; i < a.length; i += 1) {
    const av = a[i]!
    const bv = b[i]!
    const an = typeof av === "boolean" ? (av ? 1 : 0) : av
    const bn = typeof bv === "boolean" ? (bv ? 1 : 0) : bv
    if (an < bn) return -1
    if (an > bn) return 1
  }
  return 0
}

export function pick(state: unknown, task: string | RouteTask | UnknownRecord): RouteDecision {
  const st = asState(state)
  const t: UnknownRecord =
    typeof task === "string" && task.trim().length > 0
      ? { task_type: task.trim().toLowerCase() }
      : isRecord(task)
        ? task
        : {}

  const explicit = str(t.list) ?? str(t.list_name)
  const rawKind = (str(t.kind) ?? "").trim().toLowerCase()
  const rawType = (
    str(t.task_type) ??
    str(t.taskType) ??
    str(t.type) ??
    (rawKind || "")
  )
    .trim()
    .toLowerCase()
  const nt = normTaskType(rawKind, rawType)
  const listName: ModelListName =
    explicit === "build" || explicit === "fix" || explicit === "review" || explicit === "panel"
      ? explicit
      : nt === "review" || nt === "fix" || nt === "panel"
        ? nt
        : "build"
  const taskType =
    listName !== "build"
      ? listName
      : rawType === "" || rawType === "build"
        ? "standard"
        : rawType

  const preferred = str(t.preferred) ?? str(t.builder) ?? str(t.reviewer)
  const tNow = finiteNum(t.now)
  const now = tNow !== null ? tNow : st.now
  const counts = isRecord(t.active_counts) ? posCounts(t.active_counts) : st.active_counts

  const rawPool = st.models[listName] ?? DEFAULT_MODELS[listName]
  let pool: Array<ModelEntry> = []
  for (const e of rawPool) {
    if (
      !isRetiredMorph(e.selection) &&
      !((listName === "build" || listName === "fix") && e.selection.instanceId === "openai-api")
    ) {
      pool.push(e)
    }
  }
  if (pool.length === 0) pool = [...DEFAULT_MODELS[listName]]

  let excludedBy: string | null = null
  if (listName === "review") {
    const bmods: Array<unknown> = []
    if (isSeq(t.builder_models)) {
      for (const bm of t.builder_models) bmods.push(bm)
    }
    if (t.builder_model !== undefined && t.builder_model !== null) {
      bmods.push(t.builder_model)
    }
    const builderV = new Set<string>()
    const bvStr = str(t.builder_vendor)
    if (bvStr) builderV.add(bvStr)
    for (const bm of bmods) {
      const v = vendorOf(bm, st.models)
      if (v) builderV.add(v)
    }
    const excludeV = new Set<string>()
    if (isSeq(t.exclude_vendors)) {
      for (const v of t.exclude_vendors) {
        const sv = str(v)
        if (sv) excludeV.add(sv)
      }
    }
    if (builderV.size > 0 || excludeV.size > 0) {
      const combined = new Set([...builderV, ...excludeV])
      const strictPool = pool.filter((e) => !combined.has(e.vendor))
      pool = strictPool.length > 0 ? strictPool : pool.filter((e) => !builderV.has(e.vendor))
      if (pool.length === 0) excludedBy = "builder_vendor_independence"
    }
  }

  let eligible: Array<ModelEntry> = []
  if (pool.length > 0) {
    const filtered = pool.filter(
      (e) =>
        e.id === preferred ||
        !isSeq(e.only) ||
        Array.from(e.only).includes(taskType)
    )
    eligible = filtered.length > 0 ? filtered : [...pool]
  }
  if (eligible.length > 0 && typeof t.allow === "function") {
    const allowFn = t.allow as (entry: ModelEntry) => boolean
    eligible = eligible.filter((e) => allowFn(e))
    if (eligible.length === 0) excludedBy = "allow_predicate"
  }

  if (eligible.length === 0) {
    return {
      entry_id: "",
      selection: {},
      vendor: "",
      identity: "",
      list_name: listName,
      task_type: taskType,
      fallback: true,
      reason: "no_permitted_model",
      why: { queued: true, excluded_by: excludedBy || "empty_catalog" },
      unknown: st.unknown
    }
  }

  const refRaw = t.refused !== undefined && t.refused !== null ? t.refused : t.tried
  const refused = new Set<string>()
  if (isSeq(refRaw)) {
    for (const r of refRaw) {
      const ident = isRecord(r) ? identity(r) : (str(r) ?? "")
      if (ident) refused.add(ident)
    }
  }

  const ranked = eligible
    .map((entry, idx) => ({
      entry,
      idx,
      tier:
        entry.id === preferred
          ? 0
          : isSeq(entry.leads) && Array.from(entry.leads).includes(taskType)
            ? 1
            : 2
    }))
    .sort((a, b) => (a.tier !== b.tier ? a.tier - b.tier : a.idx - b.idx))
    .map((x) => x.entry)

  const unblocked: Array<readonly [number, ModelEntry]> = []
  const blockedInfo: Array<
    readonly [number, ModelEntry, boolean, number, number, string]
  > = []

  for (let rank = 0; rank < ranked.length; rank += 1) {
    const entry = ranked[rank]!
    const ident = identity(entry.selection)
    const inst = String(entry.selection.instanceId)
    let lim: ProviderLimit | null = null
    for (const k of [ident, inst, String(entry.vendor)]) {
      const candidate = st.limits[k]
      if (candidate !== undefined && candidate.until > now) {
        if (lim === null || candidate.until > lim.until) {
          lim = candidate
        }
      }
    }
    const isRef = refused.has(ident) || refused.has(inst)
    if (lim === null && !isRef) {
      unblocked.push([rank, entry])
    } else {
      blockedInfo.push([
        rank,
        entry,
        isRef,
        lim ? lim.until : Infinity,
        lim ? lim.since : now,
        lim ? lim.kind : "task_refused"
      ])
    }
  }

  const score = (
    rank: number,
    entry: ModelEntry
  ): readonly [ScoreKey, Record<string, unknown>] => {
    const prov = String(entry.selection.instanceId)
    const mod = leaf(String(entry.selection.model))
    const ident = identity(entry.selection)
    const tuple =
      st.stats[statsKey(taskType, prov, mod)] ??
      st.stats[statsKey(taskType, null, mod)] ??
      [0, 0, 0, 0.0, 0.0]
    const [cnt, ver, comp, cost, sec] = tuple
    const cap = Object.prototype.hasOwnProperty.call(st.capacity, prov)
      ? st.capacity[prov]!
      : null
    let pload = 0
    for (const [k, c] of Object.entries(counts)) {
      const colonIdx = k.indexOf(":")
      const kProv = colonIdx >= 0 ? k.slice(0, colonIdx) : k
      if (kProv === prov && c > 0) pload += c
    }
    const pressure = cap !== null && cap > 0 ? pload / cap : 0.0
    const load = counts[ident] ?? 0
    const leads = isSeq(entry.leads) && Array.from(entry.leads).includes(taskType)
    const key: ScoreKey = [
      pressure >= 1.0,
      leads ? 0 : 1,
      cost > 0 ? -(ver / cost) : 0.0,
      cnt > 0 ? (cnt - comp) / cnt : 0.0,
      cnt > 0 ? -(ver / cnt) : 0.0,
      cnt > 0 && sec > 0 ? sec / cnt : Infinity,
      pressure,
      load,
      rank
    ]
    return [
      key,
      {
        provider: prov,
        capacity: cap,
        provider_load: pload,
        provider_pressure: pressure,
        active_on_route: load,
        observations: cnt,
        verified: ver,
        completed: comp,
        cost_usd: cost,
        seconds: sec,
        blocked_skipped: blockedInfo.length
      }
    ]
  }

  let chosen: ModelEntry
  let reason: string
  let fallback: boolean
  let why: Record<string, unknown>

  if (unblocked.length > 0) {
    fallback = false
    const first = unblocked[0]!
    if (preferred !== null && first[1].id === preferred) {
      chosen = first[1]
      reason = "preferred"
      ;[, why] = score(first[0], first[1])
    } else {
      let bestItem: readonly [number, ModelEntry, ScoreKey, Record<string, unknown>] | null =
        null
      for (const [r, e] of unblocked) {
        const [k, w] = score(r, e)
        if (bestItem === null || cmpScoreKey(k, bestItem[2]) < 0) {
          bestItem = [r, e, k, w]
        }
      }
      chosen = bestItem![1]
      why = bestItem![3]
      reason = blockedInfo.length > 0 ? "rerouted_past_limit" : "ranked"
    }
  } else {
    let bestBlk = blockedInfo[0]!
    for (let i = 1; i < blockedInfo.length; i += 1) {
      const cand = blockedInfo[i]!
      const cmpUntil = cand[3] - bestBlk[3]
      if (
        cand[3] < bestBlk[3] ||
        (cand[3] === bestBlk[3] &&
          ((cand[2] ? 1 : 0) < (bestBlk[2] ? 1 : 0) ||
            (cand[2] === bestBlk[2] &&
              (cand[4] < bestBlk[4] || (cand[4] === bestBlk[4] && cand[0] < bestBlk[0])))))
      ) {
        bestBlk = cand
      }
      void cmpUntil
    }
    const [chosenRank, blkChosen, isRef, until, , bReason] = bestBlk
    chosen = blkChosen
    ;[, why] = score(chosenRank, chosen)
    why.fallback_limit = bReason
    why.fallback_until = until === Infinity ? null : until
    why.retry_after = until === Infinity ? null : Math.max(0.0, until - now)
    why.refused_retry = isRef
    reason = until < Infinity ? "all_blocked_earliest_expiry" : "all_blocked_indefinite"
    fallback = true
  }

  return {
    entry_id: String(chosen.id),
    selection: copySel(chosen.selection as unknown as UnknownRecord),
    vendor: String(chosen.vendor),
    identity: identity(chosen.selection),
    list_name: listName,
    task_type: taskType,
    fallback,
    reason,
    why,
    unknown: st.unknown
  }
}

export function observeEvent(
  selection: UnknownRecord,
  opts?: {
    readonly demand?: number
    readonly success?: boolean
    readonly ts?: number | null
    readonly actor?: string
  }
): UnknownRecord {
  const demand = opts?.demand ?? 1
  const success = opts?.success ?? true
  const ts = opts?.ts ?? null
  const actor = opts?.actor ?? "route"
  if (!identity(selection)) {
    throw new Error("selection requires non-empty instanceId and model")
  }
  if (
    typeof demand !== "number" ||
    !Number.isInteger(demand) ||
    demand < 1 ||
    typeof success !== "boolean" ||
    (ts !== null && finiteNum(ts) === null)
  ) {
    throw new Error("invalid observeEvent arguments")
  }
  const ev: UnknownRecord = {
    v: 1,
    event: "route_observed",
    actor,
    model: String(selection.model),
    data: {
      provider: String(selection.instanceId),
      demand,
      success
    }
  }
  if (ts !== null) ev.ts = ts
  return ev
}

export function learnRefusal(
  selection: UnknownRecord,
  failure: unknown,
  opts: {
    readonly now: number
    readonly prevStrikes?: number
    readonly actor?: string
  }
): UnknownRecord | null {
  const ident = identity(selection)
  const now = opts.now
  const prevStrikes = opts.prevStrikes ?? 0
  const actor = opts.actor ?? "route"
  if (!ident || isRetiredMorph(selection) || finiteNum(now) === null) {
    return null
  }

  let parsed: unknown = failure
  if (typeof failure === "string") {
    try {
      parsed = JSON.parse(failure)
    } catch {
      parsed = failure
    }
  }

  let status: number | null = null
  let reset: number | null = null
  let text: string

  if (isRecord(parsed)) {
    let target: UnknownRecord = parsed
    if (isRecord(parsed.thread)) {
      const thr = parsed.thread
      const runs = isSeq(parsed.recentRuns) ? Array.from(parsed.recentRuns) : []
      const matchRun = runs.find(
        (r): r is UnknownRecord => isRecord(r) && r.runId === thr.latestRunId
      )
      target = matchRun ?? thr
      if (target.status !== "failed") return null
    }

    const err = isRecord(target.error) ? target.error : {}
    for (const p of [target, err]) {
      for (const k of ["statusCode", "status", "code"] as const) {
        const c = String(p[k])
        if (STATUS_RE.test(c)) {
          status = Number.parseInt(c, 10)
          break
        }
      }
      if (status !== null) break
    }
    if (status === 400 || status === 422) return null

    const hdrsRaw = target.headers || err.headers
    if (status === 429 && isRecord(hdrsRaw)) {
      const lowH: Record<string, unknown> = {}
      for (const [k, v] of Object.entries(hdrsRaw)) {
        lowH[k.toLowerCase()] = v
      }
      const retry = lowH["retry-after"]
      const cands: Array<readonly [unknown, number]> = [
        [retry, now],
        [lowH["x-ratelimit-reset"], 0.0]
      ]
      if (typeof retry === "string" && retry.includes(",")) {
        const hasTz = /(?:GMT|UTC|[+-]\d{4})\s*$/i.test(retry.trim())
        const ms = hasTz ? Date.parse(retry) : Number.NaN
        cands[0] = [Number.isFinite(ms) ? ms / 1000 : null, 0.0]
      }
      for (const [val, off] of cands) {
        if (typeof val !== "boolean" && val !== null && val !== undefined) {
          const num =
            typeof val === "number"
              ? val
              : typeof val === "string" && val.trim().length > 0
                ? Number(val)
                : Number.NaN
          const cand = off + num
          if (Number.isFinite(cand) && now < cand && cand <= MAX_TS) {
            reset = cand
            break
          }
        }
      }
    }
    text = JSON.stringify(target)
  } else {
    text = typeof failure === "string" ? failure : String(parsed || "")
  }

  if (reset === null) {
    const m = RETRY_DELAY_RE.exec(text)
    if (
      m &&
      m[1] &&
      (Number.parseInt(m[1], 10) > COOLDOWN_BASE_SECONDS ||
        /daily (usage )?limit/i.test(text))
    ) {
      const cand = now + Number.parseInt(m[1], 10)
      reset = cand <= MAX_TS ? cand : null
    } else {
      const m2 = RESETS_UTC_RE.exec(text)
      if (m2 && m2[1] && m2[2]) {
        const h = Number.parseInt(m2[1], 10)
        const mn = Number.parseInt(m2[2], 10)
        if (h >= 0 && h <= 23 && mn >= 0 && mn <= 59 && now >= 0.0 && now <= MAX_TS) {
          const dt = new Date(now * 1000)
          const at =
            Date.UTC(dt.getUTCFullYear(), dt.getUTCMonth(), dt.getUTCDate(), h, mn, 0, 0) /
            1000
          const cand = at > now ? at : at + 86400.0
          reset = cand <= MAX_TS ? cand : null
        }
      }
    }
  }

  const low = text.toLowerCase()
  let data: UnknownRecord
  if (reset !== null) {
    data = { kind: "exhausted", reset_at: reset, reason: "reported_reset" }
  } else {
    const qw = QUOTA_WORDS.find((w) => low.includes(w))
    if (qw !== undefined) {
      data = { kind: "blocked", seconds: QUOTA_BLOCK_SECONDS, reason: qw }
    } else {
      const rw =
        RATE_LIMIT_WORDS.find((w) => low.includes(w)) ??
        (status === 429 ? "http_429" : undefined)
      if (rw !== undefined) {
        data = {
          kind: "rate_limit",
          seconds: cooldownDelay(prevStrikes + 1),
          reason: rw
        }
      } else {
        return null
      }
    }
  }

  return {
    v: 1,
    ts: now,
    event: "limit_learned",
    actor,
    data: { provider: ident, ...data }
  }
}

export const foldEffect = (
  events: Iterable<unknown>,
  opts?: FoldOptions
): Effect.Effect<RouteState> => Effect.sync(() => fold(events, opts))

export const pickEffect = (
  state: unknown,
  task: string | RouteTask | UnknownRecord
): Effect.Effect<RouteDecision> => Effect.sync(() => pick(state, task))
