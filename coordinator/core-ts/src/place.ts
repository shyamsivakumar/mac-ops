import { Effect } from "effect"
import { isRecord, type UnknownRecord } from "./gate"

export const DEFAULT_STALE_AFTER = 90.0
export const DEFAULT_ORDER: ReadonlyArray<string> = ["m4", "m1", "cloud"]

export const IOS_REPOS: ReadonlySet<string> = new Set([
  "shyamsivakumar/scripture-scroll",
  "scripture-scroll",
  "shyamsivakumar/cinejar",
  "cinejar",
  "shyamsivakumar/openscan",
  "openscan",
  "shyamsivakumar/recoup",
  "recoup",
  "shyamsivakumar/catalouge",
  "catalouge",
  "shyamsivakumar/tunerise",
  "tunerise"
])

export const LOCAL_REPOS: ReadonlySet<string> = new Set([
  ...IOS_REPOS,
  "shyamsivakumar/mac-ops",
  "mac-ops"
])

const WAIT_PRIORITY: Readonly<Record<string, number>> = {
  over_admission_line: 0,
  heavy_slots_full: 1,
  runner_stale: 2,
  runner_unhealthy: 3,
  capacity_zero: 4,
  no_health: 5,
  missing_capability: 6
}

export interface RunnerHealth {
  readonly runner: string
  readonly ts: number
  readonly load: number | null
  readonly cpus: number | null
  readonly admission_load: number | null
  readonly free_memory_mb: number | null
  readonly processes: number | null
  readonly heavy_live: number | null
  readonly heavy_cap: number | null
  readonly heavy_free: number | null
  readonly capacity: number | null
  readonly available: boolean
  readonly overloaded: boolean
}

export interface Placement {
  readonly status: string
  readonly runner: string | null
  readonly reason: string
  readonly required_capabilities: ReadonlyArray<string>
  readonly candidates_checked: ReadonlyArray<string>
  readonly rejected: Readonly<Record<string, string>>
  readonly ts: number | null
}

export const isWaitPlacement = (p: Placement): boolean => p.status === "wait"

const sVal = (v: unknown): string | null =>
  typeof v === "string" && v.trim().length > 0 ? v.trim() : null

const numVal = (v: unknown): number | null =>
  typeof v === "number" && Number.isFinite(v) ? v : null

const intVal = (v: unknown, lo = 0): number | null =>
  typeof v === "number" && Number.isInteger(v) && v >= lo ? v : null

const isSeq = (v: unknown): v is Iterable<unknown> =>
  typeof v === "object" &&
  v !== null &&
  Symbol.iterator in v &&
  !(v instanceof Uint8Array) &&
  !isRecord(v)

const lastPart = (s: string, sep: string): string => {
  const idx = s.lastIndexOf(sep)
  return idx === -1 ? s : s.slice(idx + sep.length)
}

function iterEvents(stream: unknown): readonly [Iterable<unknown>, number | null] {
  if (isRecord(stream)) {
    const raw = Object.prototype.hasOwnProperty.call(stream, "events")
      ? stream.events
      : (stream.rows ?? [])
    const stNow = numVal(stream.now)
    return [Array.isArray(raw) || isSeq(raw) ? (raw as Iterable<unknown>) : [], stNow]
  }
  if (Array.isArray(stream) || isSeq(stream)) {
    return [stream as Iterable<unknown>, null]
  }
  return [[], null]
}

function parseSlots(
  d: UnknownRecord
): readonly [number | null, number | null, number | null] {
  const hs = Object.prototype.hasOwnProperty.call(d, "heavy_slots")
    ? d.heavy_slots
    : d.slots
  let live: number | null = null
  for (const k of ["heavy_live", "heavy_used", "slots_live", "slots_used"] as const) {
    const v = intVal(d[k])
    if (v !== null) {
      live = v
      break
    }
  }
  let cap: number | null = null
  for (const k of ["heavy_cap", "heavy_limit", "slots_cap"] as const) {
    const v = intVal(d[k])
    if (v !== null) {
      cap = v
      break
    }
  }
  let free: number | null = null
  for (const k of ["heavy_free", "slots_free"] as const) {
    const v = intVal(d[k])
    if (v !== null) {
      free = v
      break
    }
  }

  if (isRecord(hs)) {
    if (live === null) {
      for (const k of ["live", "used"] as const) {
        const v = intVal(hs[k])
        if (v !== null) {
          live = v
          break
        }
      }
    }
    if (cap === null) {
      for (const k of ["cap", "limit", "total"] as const) {
        const v = intVal(hs[k])
        if (v !== null) {
          cap = v
          break
        }
      }
    }
    if (free === null) {
      free = intVal(hs.free)
    }
  } else {
    const hsInt = intVal(hs)
    if (hsInt !== null) {
      if (cap === null && live !== null) cap = hsInt
      else if (free === null && cap === null) free = hsInt
    }
  }

  if (free === null && live !== null && cap !== null) {
    free = Math.max(0, cap - live)
  }
  return [live, cap, free]
}

function parseHealthRow(raw: unknown): RunnerHealth | null {
  if (!isRecord(raw) || raw.event !== "runner_health") return null
  const ts = numVal(raw.ts)
  if (ts === null) return null
  const d: UnknownRecord = isRecord(raw.data) ? raw.data : {}
  const runner = sVal(d.runner) ?? sVal(raw.runner) ?? sVal(raw.actor) ?? sVal(raw.arm)
  if (!runner) return null

  let load: number | null = null
  for (const k of ["load", "load1", "load5"] as const) {
    const v = numVal(Object.prototype.hasOwnProperty.call(d, k) ? d[k] : raw[k])
    if (v !== null) {
      load = v
      break
    }
  }
  const cpus = numVal(d.cpus)
  let adm: number | null = null
  for (const k of ["admission_load", "admission_line", "admission_threshold", "max_load"] as const) {
    const v = numVal(d[k])
    if (v !== null) {
      adm = v
      break
    }
  }
  let freeMem: number | null = null
  for (const k of ["free_memory_mb", "free_memory", "memory_free"] as const) {
    const v = numVal(d[k])
    if (v !== null) {
      freeMem = v
      break
    }
  }
  let procs: number | null = null
  for (const k of ["processes", "process_count"] as const) {
    const v = intVal(d[k])
    if (v !== null) {
      procs = v
      break
    }
  }
  const [live, cap, free] = parseSlots(d)
  let capacity: number | null = null
  for (const k of ["capacity", "quota"] as const) {
    const v = numVal(d[k])
    if (v !== null) {
      capacity = v
      break
    }
  }
  const available = d.available !== false && d.healthy !== false
  const overloaded = d.overloaded === true || d.over_admission === true

  return {
    runner,
    ts,
    load,
    cpus,
    admission_load: adm,
    free_memory_mb: freeMem,
    processes: procs,
    heavy_live: live,
    heavy_cap: cap,
    heavy_free: free,
    capacity,
    available,
    overloaded
  }
}

export function latestHealth(
  stream: unknown,
  opts?: { readonly now?: number | null }
): readonly [Record<string, RunnerHealth>, number] {
  const [rawEvents, stNow] = iterEvents(stream)
  const latest = new Map<string, readonly [number, number, RunnerHealth]>()
  let maxTs = 0.0
  let idx = -1
  for (const raw of rawEvents) {
    idx += 1
    if (isRecord(raw)) {
      const rts = numVal(raw.ts)
      if (rts !== null && rts > maxTs) maxTs = rts
    }
    const rh = parseHealthRow(raw)
    if (!rh) continue
    const prev = latest.get(rh.runner)
    if (!prev || rh.ts > prev[0] || (rh.ts === prev[0] && idx >= prev[1])) {
      latest.set(rh.runner, [rh.ts, idx, rh])
    }
  }
  let effNow = numVal(opts?.now)
  if (effNow === null) {
    effNow = stNow !== null ? stNow : maxTs
  }
  const out: Record<string, RunnerHealth> = {}
  for (const [k, v] of latest.entries()) {
    out[k] = v[2]
  }
  return [out, effNow]
}

export function requiredCapabilities(job: unknown): ReadonlyArray<string> {
  if (!isRecord(job)) return []
  const caps: Array<string> = []
  for (const key of ["required_capabilities", "capabilities", "needs"] as const) {
    const raw = job[key]
    if (Array.isArray(raw) || raw instanceof Set) {
      for (const item of raw as Iterable<unknown>) {
        const s = sVal(item)
        if (s) caps.push(s)
      }
    }
  }
  const repo = (sVal(job.repo) ?? "").toLowerCase()
  const shortRepo = repo ? lastPart(repo, "/") : ""
  const platform = (sVal(job.platform) ?? "").toLowerCase()
  const kind = (sVal(job.kind) ?? "").toLowerCase()
  const workspace = (sVal(job.workspace) ?? "").toLowerCase()

  if (
    platform === "ios" ||
    job.ios === true ||
    IOS_REPOS.has(repo) ||
    IOS_REPOS.has(shortRepo)
  ) {
    caps.push("ios_sim", "xcode")
    if (job.signing === true) caps.push("signing")
  }
  if (
    workspace === "local" ||
    ((kind === "build" || kind === "fix" || kind === "proof") &&
      workspace !== "cloud" &&
      workspace !== "amp" &&
      workspace !== "remote" &&
      (LOCAL_REPOS.has(repo) || LOCAL_REPOS.has(shortRepo)))
  ) {
    caps.push("local_workspace")
  }
  if (caps.length === 0) {
    if (kind === "follow_up") {
      caps.push("follow_up")
    } else if (
      kind === "gate" ||
      kind === "review" ||
      kind === "prereview" ||
      kind === "vote" ||
      kind === "read_only"
    ) {
      caps.push("read_only")
    }
  }
  return Array.from(new Set(caps))
}

function normalizeRunners(
  runners: unknown
): readonly [Record<string, UnknownRecord>, ReadonlyArray<string>, number] {
  if (!isRecord(runners)) return [{}, [], DEFAULT_STALE_AFTER]
  const stale = numVal(runners.stale_after_seconds) || DEFAULT_STALE_AFTER
  const rawMap = isRecord(runners.runners) ? runners.runners : runners
  const manifests: Record<string, UnknownRecord> = {}
  for (const [k, v] of Object.entries(rawMap)) {
    if (k.length > 0 && isRecord(v)) manifests[k] = v
  }
  const rawOrder = runners.order
  const orderList: Array<string> = Array.isArray(rawOrder)
    ? rawOrder.filter((r): r is string => typeof r === "string" && r in manifests)
    : []
  for (const r of DEFAULT_ORDER) {
    if (r in manifests && !orderList.includes(r)) orderList.push(r)
  }
  for (const r of Object.keys(manifests)) {
    if (!orderList.includes(r)) orderList.push(r)
  }
  return [manifests, orderList, stale]
}

function checkRunner(
  cfg: UnknownRecord,
  health: RunnerHealth | undefined,
  reqCaps: ReadonlySet<string>,
  needSlots: number,
  effNow: number,
  defaultStale: number
): string | null {
  const rcaps = new Set<string>()
  const rawCaps = cfg.capabilities
  if (Array.isArray(rawCaps) || rawCaps instanceof Set) {
    for (const c of rawCaps as Iterable<unknown>) {
      const s = sVal(c)
      if (s) rcaps.add(s)
    }
  }
  for (const req of reqCaps) {
    if (!rcaps.has(req)) return "missing_capability"
  }

  const cfgCap = numVal(cfg.capacity)
  const cfgQuota = numVal(cfg.quota)
  const cfgSlots = intVal(cfg.heavy_slots)
  if (
    cfg.enabled === false ||
    (cfgCap !== null && cfgCap <= 0) ||
    (cfgQuota !== null && cfgQuota <= 0) ||
    (cfgSlots !== null && cfgSlots <= 0)
  ) {
    return "capacity_zero"
  }
  if (!health) return "no_health"
  const staleAfter = numVal(cfg.stale_after_seconds) || defaultStale
  if (effNow - health.ts > staleAfter) return "runner_stale"
  if (!health.available) return "runner_unhealthy"
  if (health.capacity !== null && health.capacity <= 0) return "capacity_zero"

  const cpus = health.cpus || numVal(cfg.cpus)
  const adm =
    health.admission_load ||
    numVal(cfg.admission_load) ||
    numVal(cfg.admission_threshold) ||
    numVal(cfg.max_load) ||
    (cpus && cpus > 0 ? 2.0 * cpus : null)

  if (
    health.overloaded ||
    (health.load !== null && adm !== null && health.load > adm)
  ) {
    return "over_admission_line"
  }

  const cap = health.heavy_cap !== null ? health.heavy_cap : cfgSlots
  if (cap !== null && cap <= 0) return "capacity_zero"
  if (health.heavy_free !== null && health.heavy_free < needSlots) return "heavy_slots_full"
  if (
    health.heavy_live !== null &&
    cap !== null &&
    health.heavy_live + needSlots > cap
  ) {
    return "heavy_slots_full"
  }
  return null
}

export function place(
  stream: unknown,
  job: unknown,
  runners: unknown = null,
  opts?: { readonly now?: number | null }
): Placement {
  const [manifests, baseOrder, defaultStale] = normalizeRunners(runners)
  if (Object.keys(manifests).length === 0) {
    return {
      status: "wait",
      runner: null,
      reason: "no_runners",
      required_capabilities: [],
      candidates_checked: [],
      rejected: {},
      ts: null
    }
  }
  if (
    job === null ||
    job === undefined ||
    typeof job !== "object" ||
    job instanceof Uint8Array ||
    Array.isArray(job)
  ) {
    return {
      status: "wait",
      runner: null,
      reason: "invalid_job",
      required_capabilities: [],
      candidates_checked: [],
      rejected: {},
      ts: null
    }
  }

  const jobRec = job as UnknownRecord
  const reqCaps = requiredCapabilities(jobRec)
  const reqSet = new Set(reqCaps)
  const needSlots = intVal(jobRec.slots, 1) || 1
  const [healthMap, effNow] = latestHealth(stream, opts)

  let order = [...baseOrder]
  const pref = sVal(jobRec.preferred_runner)
  if (pref && pref in manifests) {
    order = [pref, ...order.filter((r) => r !== pref)]
  }

  const rejected: Record<string, string> = {}
  for (const name of order) {
    const err = checkRunner(
      manifests[name]!,
      healthMap[name],
      reqSet,
      needSlots,
      effNow,
      defaultStale
    )
    if (err === null) {
      return {
        status: "placed",
        runner: name,
        reason: "ok",
        required_capabilities: reqCaps,
        candidates_checked: order,
        rejected,
        ts: effNow
      }
    }
    rejected[name] = err
  }

  const capableReasons = Object.values(rejected).filter((r) => r !== "missing_capability")
  let waitReason: string
  if (capableReasons.length === 0) {
    waitReason = "no_capable_runner"
  } else {
    waitReason = capableReasons[0]!
    let bestPrio = WAIT_PRIORITY[waitReason] ?? 99
    for (const r of capableReasons.slice(1)) {
      const p = WAIT_PRIORITY[r] ?? 99
      if (p < bestPrio) {
        bestPrio = p
        waitReason = r
      }
    }
  }

  return {
    status: "wait",
    runner: null,
    reason: waitReason,
    required_capabilities: reqCaps,
    candidates_checked: order,
    rejected,
    ts: effNow
  }
}

export const placeEffect = (
  stream: unknown,
  job: unknown,
  runners: unknown = null,
  opts?: { readonly now?: number | null }
): Effect.Effect<Placement> => Effect.sync(() => place(stream, job, runners, opts))
