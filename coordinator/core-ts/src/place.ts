import { Effect } from "effect"
import { asFinite, asInt, isRecord, isSeq, lastPart, sOpt, type UnknownRecord } from "./util"

export const DEFAULT_STALE_AFTER = 90.0
export const DEFAULT_ORDER: ReadonlyArray<string> = ["m4", "m1", "cloud"]
export const IOS_REPOS: ReadonlySet<string> = new Set([
  "shyamsivakumar/scripture-scroll", "scripture-scroll", "shyamsivakumar/cinejar", "cinejar",
  "shyamsivakumar/openscan", "openscan", "shyamsivakumar/recoup", "recoup",
  "shyamsivakumar/catalouge", "catalouge", "shyamsivakumar/tunerise", "tunerise"
])
export const LOCAL_REPOS: ReadonlySet<string> = new Set([...IOS_REPOS, "shyamsivakumar/mac-ops", "mac-ops"])
const WAIT_PRIORITY: Readonly<Record<string, number>> = { over_admission_line: 0, heavy_slots_full: 1, runner_stale: 2, runner_unhealthy: 3, capacity_zero: 4, no_health: 5, missing_capability: 6 }

export interface RunnerHealth {
  readonly runner: string; readonly ts: number; readonly load: number | null; readonly cpus: number | null
  readonly admission_load: number | null; readonly free_memory_mb: number | null; readonly processes: number | null
  readonly heavy_live: number | null; readonly heavy_cap: number | null; readonly heavy_free: number | null
  readonly capacity: number | null; readonly available: boolean; readonly overloaded: boolean
}
export interface Placement {
  readonly status: string; readonly runner: string | null; readonly reason: string
  readonly required_capabilities: ReadonlyArray<string>; readonly candidates_checked: ReadonlyArray<string>
  readonly rejected: Readonly<Record<string, string>>; readonly ts: number | null
}
export const isWaitPlacement = (p: Placement): boolean => p.status === "wait"

function iterEvents(stream: unknown): readonly [Iterable<unknown>, number | null] {
  if (isRecord(stream)) {
    const raw = Object.prototype.hasOwnProperty.call(stream, "events") ? stream.events : (stream.rows ?? [])
    return [Array.isArray(raw) || isSeq(raw) ? (raw as Iterable<unknown>) : [], asFinite(stream.now)]
  }
  return Array.isArray(stream) || isSeq(stream) ? [stream as Iterable<unknown>, null] : [[], null]
}

function parseSlots(d: UnknownRecord): readonly [number | null, number | null, number | null] {
  const hs = Object.prototype.hasOwnProperty.call(d, "heavy_slots") ? d.heavy_slots : d.slots
  let live = (["heavy_live", "heavy_used", "slots_live", "slots_used"] as const).map((k) => asInt(d[k], 0)).find((v) => v !== null) ?? null
  let cap = (["heavy_cap", "heavy_limit", "slots_cap"] as const).map((k) => asInt(d[k], 0)).find((v) => v !== null) ?? null
  let free = (["heavy_free", "slots_free"] as const).map((k) => asInt(d[k], 0)).find((v) => v !== null) ?? null
  if (isRecord(hs)) {
    if (live === null) live = (["live", "used"] as const).map((k) => asInt(hs[k], 0)).find((v) => v !== null) ?? null
    if (cap === null) cap = (["cap", "limit", "total"] as const).map((k) => asInt(hs[k], 0)).find((v) => v !== null) ?? null
    if (free === null) free = asInt(hs.free, 0)
  } else {
    const hsInt = asInt(hs, 0)
    if (hsInt !== null) { if (cap === null && live !== null) cap = hsInt; else if (free === null && cap === null) free = hsInt }
  }
  if (free === null && live !== null && cap !== null) free = Math.max(0, cap - live)
  return [live, cap, free]
}

function parseHealthRow(raw: unknown): RunnerHealth | null {
  if (!isRecord(raw) || raw.event !== "runner_health") return null
  const ts = asFinite(raw.ts); if (ts === null) return null
  const d: UnknownRecord = isRecord(raw.data) ? raw.data : {}
  const runner = sOpt(d.runner) ?? sOpt(raw.runner) ?? sOpt(raw.actor) ?? sOpt(raw.arm); if (!runner) return null
  const load = (["load", "load1", "load5"] as const).map((k) => asFinite(Object.prototype.hasOwnProperty.call(d, k) ? d[k] : raw[k])).find((v) => v !== null) ?? null
  const adm = (["admission_load", "admission_line", "admission_threshold", "max_load"] as const).map((k) => asFinite(d[k])).find((v) => v !== null) ?? null
  const freeMem = (["free_memory_mb", "free_memory", "memory_free"] as const).map((k) => asFinite(d[k])).find((v) => v !== null) ?? null
  const procs = (["processes", "process_count"] as const).map((k) => asInt(d[k], 0)).find((v) => v !== null) ?? null
  const [live, cap, free] = parseSlots(d)
  const capacity = (["capacity", "quota"] as const).map((k) => asFinite(d[k])).find((v) => v !== null) ?? null
  return { runner, ts, load, cpus: asFinite(d.cpus), admission_load: adm, free_memory_mb: freeMem, processes: procs, heavy_live: live, heavy_cap: cap, heavy_free: free, capacity, available: d.available !== false && d.healthy !== false, overloaded: d.overloaded === true || d.over_admission === true }
}

export function latestHealth(stream: unknown, opts?: { readonly now?: number | null }): readonly [Record<string, RunnerHealth>, number] {
  const [rawEvents, stNow] = iterEvents(stream), latest = new Map<string, readonly [number, number, RunnerHealth]>()
  let maxTs = 0.0, idx = -1
  for (const raw of rawEvents) {
    idx += 1
    if (isRecord(raw)) { const rts = asFinite(raw.ts); if (rts !== null && rts > maxTs) maxTs = rts }
    const rh = parseHealthRow(raw); if (!rh) continue
    const prev = latest.get(rh.runner)
    if (!prev || rh.ts > prev[0] || (rh.ts === prev[0] && idx >= prev[1])) latest.set(rh.runner, [rh.ts, idx, rh])
  }
  const effNow = asFinite(opts?.now) ?? (stNow !== null ? stNow : maxTs)
  const out: Record<string, RunnerHealth> = {}; for (const [k, v] of latest.entries()) out[k] = v[2]
  return [out, effNow]
}

export function requiredCapabilities(job: unknown): ReadonlyArray<string> {
  if (!isRecord(job)) return []
  const caps: Array<string> = []
  for (const key of ["required_capabilities", "capabilities", "needs"] as const) {
    const raw = job[key]; if (Array.isArray(raw) || raw instanceof Set) for (const item of raw as Iterable<unknown>) { const s = sOpt(item); if (s) caps.push(s) }
  }
  const repo = (sOpt(job.repo) ?? "").toLowerCase(), shortRepo = repo ? lastPart(repo, "/") : ""
  const platform = (sOpt(job.platform) ?? "").toLowerCase(), kind = (sOpt(job.kind) ?? "").toLowerCase(), workspace = (sOpt(job.workspace) ?? "").toLowerCase()
  if (platform === "ios" || job.ios === true || IOS_REPOS.has(repo) || IOS_REPOS.has(shortRepo)) {
    caps.push("ios_sim", "xcode"); if (job.signing === true) caps.push("signing")
  }
  if (workspace === "local" || ((kind === "build" || kind === "fix" || kind === "proof") && !["cloud", "amp", "remote"].includes(workspace) && (LOCAL_REPOS.has(repo) || LOCAL_REPOS.has(shortRepo)))) {
    caps.push("local_workspace")
  }
  if (caps.length === 0) {
    if (kind === "follow_up") caps.push("follow_up")
    else if (["gate", "review", "prereview", "vote", "read_only"].includes(kind)) caps.push("read_only")
  }
  return Array.from(new Set(caps))
}

function normalizeRunners(runners: unknown): readonly [Record<string, UnknownRecord>, ReadonlyArray<string>, number] {
  if (!isRecord(runners)) return [{}, [], DEFAULT_STALE_AFTER]
  const stale = asFinite(runners.stale_after_seconds) || DEFAULT_STALE_AFTER
  const rawMap = isRecord(runners.runners) ? runners.runners : runners, manifests: Record<string, UnknownRecord> = {}
  for (const [k, v] of Object.entries(rawMap)) if (k.length > 0 && isRecord(v)) manifests[k] = v
  const orderList: Array<string> = Array.isArray(runners.order) ? runners.order.filter((r): r is string => typeof r === "string" && r in manifests) : []
  for (const r of [...DEFAULT_ORDER, ...Object.keys(manifests)]) if (r in manifests && !orderList.includes(r)) orderList.push(r)
  return [manifests, orderList, stale]
}

function checkRunner(cfg: UnknownRecord, health: RunnerHealth | undefined, reqCaps: ReadonlySet<string>, needSlots: number, effNow: number, defaultStale: number): string | null {
  const rcaps = new Set<string>()
  if (Array.isArray(cfg.capabilities) || cfg.capabilities instanceof Set) for (const c of cfg.capabilities as Iterable<unknown>) { const s = sOpt(c); if (s) rcaps.add(s) }
  for (const req of reqCaps) if (!rcaps.has(req)) return "missing_capability"
  const cfgCap = asFinite(cfg.capacity), cfgQuota = asFinite(cfg.quota), cfgSlots = asInt(cfg.heavy_slots, 0)
  if (cfg.enabled === false || (cfgCap !== null && cfgCap <= 0) || (cfgQuota !== null && cfgQuota <= 0) || (cfgSlots !== null && cfgSlots <= 0)) return "capacity_zero"
  if (!health) return "no_health"
  if (effNow - health.ts > (asFinite(cfg.stale_after_seconds) || defaultStale)) return "runner_stale"
  if (!health.available) return "runner_unhealthy"
  if (health.capacity !== null && health.capacity <= 0) return "capacity_zero"
  const cpus = health.cpus || asFinite(cfg.cpus)
  const adm = health.admission_load || asFinite(cfg.admission_load) || asFinite(cfg.admission_threshold) || asFinite(cfg.max_load) || (cpus && cpus > 0 ? 2.0 * cpus : null)
  if (health.overloaded || (health.load !== null && adm !== null && health.load > adm)) return "over_admission_line"
  const cap = health.heavy_cap !== null ? health.heavy_cap : cfgSlots
  if (cap !== null && cap <= 0) return "capacity_zero"
  if ((health.heavy_free !== null && health.heavy_free < needSlots) || (health.heavy_live !== null && cap !== null && health.heavy_live + needSlots > cap)) return "heavy_slots_full"
  return null
}

export function place(stream: unknown, job: unknown, runners: unknown = null, opts?: { readonly now?: number | null }): Placement {
  const [manifests, baseOrder, defaultStale] = normalizeRunners(runners)
  if (Object.keys(manifests).length === 0) return { status: "wait", runner: null, reason: "no_runners", required_capabilities: [], candidates_checked: [], rejected: {}, ts: null }
  if (!isRecord(job)) return { status: "wait", runner: null, reason: "invalid_job", required_capabilities: [], candidates_checked: [], rejected: {}, ts: null }
  const reqCaps = requiredCapabilities(job), reqSet = new Set(reqCaps), needSlots = asInt(job.slots, 1) || 1, [healthMap, effNow] = latestHealth(stream, opts)
  const pref = sOpt(job.preferred_runner)
  const order = pref && pref in manifests ? [pref, ...baseOrder.filter((r) => r !== pref)] : [...baseOrder]
  const rejected: Record<string, string> = {}
  for (const name of order) {
    const err = checkRunner(manifests[name]!, healthMap[name], reqSet, needSlots, effNow, defaultStale)
    if (err === null) return { status: "placed", runner: name, reason: "ok", required_capabilities: reqCaps, candidates_checked: order, rejected, ts: effNow }
    rejected[name] = err
  }
  const capable = Object.values(rejected).filter((r) => r !== "missing_capability")
  let waitReason = "no_capable_runner"
  if (capable.length > 0) {
    waitReason = capable[0]!
    for (const r of capable.slice(1)) if ((WAIT_PRIORITY[r] ?? 99) < (WAIT_PRIORITY[waitReason] ?? 99)) waitReason = r
  }
  return { status: "wait", runner: null, reason: waitReason, required_capabilities: reqCaps, candidates_checked: order, rejected, ts: effNow }
}

export const placeEffect = (...args: Parameters<typeof place>): Effect.Effect<Placement> => Effect.sync(() => place(...args))
