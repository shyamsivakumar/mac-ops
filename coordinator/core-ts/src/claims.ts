import { Effect, Schema } from "effect"
import { asFinite, asPosInt, cmpStr, hasOwn, isRecord, posixNormpath, sOpt, type UnknownRecord } from "./util"

export const DEFAULT_LEASE = 720.0
export const MERGED_EVENTS: ReadonlySet<string> = new Set(["merged", "merged_outside_lane", "partial_merged"])
export const TERMINAL_STATUSES: ReadonlySet<string> = new Set(["completed", "interrupted", "failed", "cancelled", "rolled_back", "archived"])
const CLAIM_ACTIONS = new Set(["acquire", "handover", "stuck", "release"])
const OWNER_PR_RE = /^(?:check|fix|continue|prereview-fix|review|prereview|vote):([^#:\s]+)#(\d+)(?::|\s|$)/
const GLOB_TAIL_RE = /[^/]*[*?].*/s

export const ClaimSchema = Schema.Struct({
  claim_id: Schema.String, repo: Schema.String, ticket: Schema.Int, owner: Schema.String, files: Schema.Array(Schema.String),
  expires_at: Schema.Number, acquired_at: Schema.Number, thread: Schema.NullOr(Schema.String), pr: Schema.NullOr(Schema.Int), stale_reason: Schema.NullOr(Schema.String)
})
export type Claim = typeof ClaimSchema.Type
export interface Request { readonly repo: string; readonly ticket: number; readonly files: ReadonlyArray<string>; readonly owner: string; readonly requested_at: number; readonly task_type: string | null }
export interface RequestInput { readonly repo: string; readonly ticket: number; readonly files: Iterable<string>; readonly owner?: string; readonly requested_at?: number; readonly task_type?: string | null }
export interface Deferred { readonly request: Request; readonly blockers: ReadonlyArray<Claim | Request> }
export interface Admission { readonly admitted: ReadonlyArray<Request>; readonly deferred: ReadonlyArray<Deferred>; readonly yielded: ReadonlyArray<Claim> }
export interface ClaimUnknown { readonly index: number; readonly event: string | null; readonly reason: string }
export interface ClaimsState { readonly live: ReadonlyArray<Claim>; readonly expired: ReadonlyArray<Claim>; readonly limits: Readonly<Record<string, number>>; readonly unknown: ReadonlyArray<ClaimUnknown>; readonly now: number }

const rtKey = (repoL: string, id: number): string => `${repoL}#${id}`
function requireState(state: unknown): ClaimsState {
  if (!isRecord(state) || !Array.isArray(state.live) || !Array.isArray(state.expired) || !isRecord(state.limits) || !Array.isArray(state.unknown) || typeof state.now !== "number") {
    throw new Error("state must be a claims.ClaimsState")
  }
  return state as unknown as ClaimsState
}

export const matches = (path: string, scope: string): boolean => scope === "." || path === scope || path.startsWith(scope.replace(/\/+$/, "") + "/")
export function entry(raw: string): readonly [string, ReadonlySet<string>] {
  const i = raw.indexOf("::"); if (i === -1) return [raw, new Set()]
  const funcs = new Set<string>(); for (const p of raw.slice(i + 2).split(",")) { const s = p.trim(); if (s) funcs.add(s) }
  return [raw.slice(0, i), funcs]
}
export function overlap(a: string, b: string): boolean {
  const [pa, fa] = entry(a), [pb, fb] = entry(b)
  if (!(matches(pa, pb) || matches(pb, pa))) return false
  if (fa.size === 0 || fb.size === 0) return true
  for (const f of fa) if (fb.has(f)) return true
  return false
}
export function narrowEntries(entries: Iterable<string>): Set<string> {
  const parsed: Array<readonly [string, string, ReadonlySet<string>]> = [], narrow = new Set<string>(), out = new Set<string>()
  for (const e of new Set(entries)) { const [p, funcs] = entry(e); parsed.push([e, p, funcs]); if (funcs.size > 0) narrow.add(p) }
  for (const [e, p, funcs] of parsed) if (funcs.size > 0 || !narrow.has(p)) out.add(e)
  return out
}
export function scopePaths(files: unknown, opts?: { readonly allowRoot?: boolean }): ReadonlyArray<string> {
  const allowRoot = opts?.allowRoot ?? false
  if (!Array.isArray(files) && !(files instanceof Set)) throw new Error("files must be paths relative to the repository")
  const out = new Set<string>()
  for (const p of files) {
    if (allowRoot && p === ".") { out.add("."); continue }
    if (typeof p !== "string" || !p || p.startsWith("/") || p.includes("\0") || p.split("/").includes("..")) throw new Error("files must be paths relative to the repository")
    const [base, funcs] = entry(p)
    if (posixNormpath(p) === "." || posixNormpath(base) === ".") throw new Error("files must be paths relative to the repository")
    const clean = posixNormpath(base.includes("*") || base.includes("?") ? base.replace(GLOB_TAIL_RE, "") : base)
    out.add(clean + (funcs.size > 0 ? "::" + [...funcs].sort(cmpStr).join(",") : ""))
  }
  return [...narrowEntries(out)].sort(cmpStr)
}
export function ownerPr(owner: unknown, repo: string): number | null {
  if (typeof owner !== "string") return null
  const m = OWNER_PR_RE.exec(owner); return m?.[1] && m[2] && m[1].toLowerCase() === repo ? Number.parseInt(m[2], 10) : null
}
export const tieKey = (req: Request): readonly [number, number, string] => [req.ticket, req.requested_at, req.owner]
const cmpTieKey = (a: Request, b: Request): number => a.ticket !== b.ticket ? a.ticket - b.ticket : a.requested_at !== b.requested_at ? a.requested_at - b.requested_at : cmpStr(a.owner, b.owner)
export const precedes = (a: Request, b: Request): boolean => cmpTieKey(a, b) < 0
export function leaseSeconds(state: ClaimsState, taskType: string | null = null, defaultLease = DEFAULT_LEASE): number {
  const lim = requireState(state).limits
  return taskType && hasOwn(lim, taskType) ? lim[taskType]! : hasOwn(lim, "") ? lim[""]! : defaultLease
}
function coerceRequest(raw: Request | RequestInput | UnknownRecord): Request {
  if (!isRecord(raw)) throw new Error("request must be a Request or Mapping")
  const repoS = sOpt(raw.repo), ticketI = asPosInt(raw.ticket), owner = raw.owner ?? "", reqF = asFinite(raw.requested_at ?? 0.0), taskType = raw.task_type ?? null
  if (repoS === null || ticketI === null || reqF === null || typeof owner !== "string" || (taskType !== null && typeof taskType !== "string")) throw new Error("invalid request")
  return { repo: repoS.toLowerCase(), ticket: ticketI, files: scopePaths(raw.files), owner, requested_at: reqF, task_type: taskType }
}
function parseClaim(raw: UnknownRecord, d: UnknownRecord) {
  const repo = sOpt(raw.repo), ticket = asPosInt(raw.ticket), cid = sOpt(d.claim_id), action = d.action, owner = sOpt(d.owner), expires = asFinite(d.expires_at)
  if (!repo || ticket === null || !cid || typeof action !== "string" || !CLAIM_ACTIONS.has(action) || !owner || expires === null || expires <= 0 || !Array.isArray(d.files) || (hasOwn(d, "hint") && (typeof d.hint !== "string" || typeof d.reason !== "string"))) return null
  try { return { repoL: repo.toLowerCase(), ticket, cid, action, owner, paths: scopePaths(d.files, { allowRoot: true }), expires } } catch { return null }
}
interface StoredClaim { readonly repoL: string; readonly ticket: number; readonly closed: boolean; readonly owner: string; readonly paths: ReadonlyArray<string>; readonly expires: number; readonly data: UnknownRecord; readonly aSeq: number; readonly aTs: number; readonly thSeq: number; readonly thVal: unknown }

export function reduce(events: Iterable<unknown>, opts?: { readonly now?: number | null }): ClaimsState {
  let nowF: number | null = null
  if (opts?.now !== undefined && opts.now !== null) { nowF = asFinite(opts.now); if (nowF === null) throw new Error("now must be a finite number") }
  const byId = new Map<string, StoredClaim>(), currentIds = new Map<string, string>(), releasedIds = new Set<string>(), mergedSeq = new Map<string, number>(), endedThreads = new Map<string, number>(), unknown: Array<ClaimUnknown> = []
  let limits: Record<string, number> = {}, latestTs: number | null = null, seq = -1
  const bad = (index: number, event: string | null, reason: string) => unknown.push({ index, event, reason })
  for (const raw of events) {
    seq += 1
    if (!isRecord(raw)) { bad(seq, null, "not_a_mapping"); continue }
    const ev = sOpt(raw.event); if (!ev) { bad(seq, null, "missing_event"); continue }
    if (raw.data !== undefined && raw.data !== null && !isRecord(raw.data)) { bad(seq, ev, "bad_data"); continue }
    const d: UnknownRecord = isRecord(raw.data) ? raw.data : {}, tsVal = asFinite(raw.ts)
    if (tsVal !== null && (latestTs === null || tsVal > latestTs)) latestTs = tsVal
    if (ev === "claim") {
      const p = parseClaim(raw, d); if (!p) { bad(seq, ev, "bad_claim_row"); continue }
      const k = rtKey(p.repoL, p.ticket), prev = byId.get(p.cid)
      if (p.action === "acquire") {
        currentIds.set(k, p.cid); releasedIds.delete(p.cid)
        byId.set(p.cid, { ...p, closed: false, data: d, aSeq: seq, aTs: tsVal || 0.0, thSeq: seq, thVal: d.thread })
      } else if (p.action === "handover") {
        if (currentIds.get(k) !== p.cid || releasedIds.has(p.cid) || !prev || prev.closed) { bad(seq, ev, "orphan_handover"); continue }
        const [thSeq, thVal] = d.thread !== prev.thVal ? [seq, d.thread] : [prev.thSeq, prev.thVal]
        byId.set(p.cid, { ...p, closed: false, data: d, aSeq: prev.aSeq, aTs: prev.aTs, thSeq, thVal })
      } else {
        byId.set(p.cid, { ...p, closed: p.action === "release" || hasOwn(d, "hint"), data: d, aSeq: prev?.aSeq ?? -1, aTs: prev?.aTs ?? 0.0, thSeq: prev?.thSeq ?? -1, thVal: prev?.thVal ?? null })
      }
    } else if (ev === "claim_released") {
      const cidRel = sOpt(d.claim_id)
      if (!cidRel || (d.reason !== undefined && d.reason !== null && typeof d.reason !== "string")) bad(seq, ev, "bad_claim_released")
      else releasedIds.add(cidRel)
    } else if (ev === "claim_lease_learned") {
      if (!isRecord(d.limits)) bad(seq, ev, "bad_claim_lease_learned")
      else {
        const next: Record<string, number> = {}; let ok = true
        for (const [k, v] of Object.entries(d.limits)) { const vf = asFinite(v); if (vf === null || vf <= 0) { ok = false; break } next[k] = vf }
        if (!ok) bad(seq, ev, "bad_claim_lease_learned"); else limits = next
      }
    } else if (ev.toLowerCase().includes("claim")) { bad(seq, ev, "unknown_claim_event") }
    else if (MERGED_EVENTS.has(ev)) {
      const repoM = sOpt(raw.repo), vals = (ev === "partial_merged" ? ["pr"] : ["pr", "ticket"]).map((f) => asPosInt(raw[f])).filter((v): v is number => v !== null)
      if (!repoM || vals.length === 0) bad(seq, ev, "bad_merged_row")
      else for (const v of vals) mergedSeq.set(rtKey(repoM.toLowerCase(), v), seq)
    } else if (ev === "thread_ended" || ev === "attempt_ended") {
      const thr = raw.thread, stV = d.status !== undefined && d.status !== null ? d.status : d.outcome
      if (stV !== undefined && stV !== null && typeof stV !== "string") bad(seq, ev, "bad_terminal_status")
      else if (ev === "thread_ended" && !sOpt(thr)) bad(seq, ev, "bad_thread_ended")
      else if (ev === "attempt_ended" && thr !== undefined && thr !== null && typeof thr !== "string") bad(seq, ev, "bad_attempt_ended")
      else if (typeof thr === "string" && thr.trim() && typeof stV === "string" && TERMINAL_STATUSES.has(stV)) endedThreads.set(thr, seq)
    }
  }
  const effNow = nowF ?? latestTs ?? 0.0, live: Array<Claim> = [], expired: Array<Claim> = []
  for (const cid of currentIds.values()) {
    if (releasedIds.has(cid)) continue
    const r = byId.get(cid); if (!r || r.closed) continue
    const pr = asPosInt(r.data.pr) ?? ownerPr(r.owner, r.repoL), thread = sOpt(r.data.thread)
    const stale_reason = ((mergedSeq.get(rtKey(r.repoL, r.ticket)) ?? -1) > r.aSeq || (pr !== null && (mergedSeq.get(rtKey(r.repoL, pr)) ?? -1) > r.aSeq)) ? "pr_merged"
      : (thread && !r.owner.toLowerCase().startsWith("ticket:") && (endedThreads.get(thread) ?? -1) > r.thSeq) ? "thread_completed"
      : r.expires <= effNow ? "lease_expired" : null
    const c: Claim = { claim_id: cid, repo: r.repoL, ticket: r.ticket, owner: r.owner, files: r.paths, expires_at: r.expires, acquired_at: r.aTs, thread, pr, stale_reason }
    if (stale_reason === null) live.push(c); else expired.push(c)
  }
  return { live, expired, limits, unknown, now: effNow }
}

export function expire(state: ClaimsState, now: number): ClaimsState {
  const st = requireState(state), nowF = asFinite(now); if (nowF === null) throw new Error("now must be a finite number")
  const live: Array<Claim> = [], dead: Array<Claim> = []
  for (const c of st.live) if (c.expires_at > nowF) live.push(c); else dead.push({ ...c, stale_reason: "lease_expired" })
  return { live, expired: [...st.expired, ...dead], limits: st.limits, unknown: st.unknown, now: nowF }
}
export const releaseEvents = (state: ClaimsState): ReadonlyArray<UnknownRecord> =>
  requireState(state).expired.map((c) => ({ event: "claim_released", repo: c.repo, ticket: c.ticket, data: { claim_id: c.claim_id, owner: c.owner, files: [...c.files], reason: c.stale_reason || "lease_expired" } }))
const filesOverlap = (a: ReadonlyArray<string>, b: ReadonlyArray<string>): boolean => a.some((x) => b.some((y) => overlap(x, y)))
const conflictsOn = (live: Iterable<Claim>, req: Request): Array<Claim> => Array.from(live).filter((c) => c.repo === req.repo && c.ticket !== req.ticket && filesOverlap(req.files, c.files))
export const conflicts = (state: ClaimsState, request: Request | RequestInput | UnknownRecord, opts?: { readonly now?: number | null }): ReadonlyArray<Claim> =>
  conflictsOn((opts?.now !== undefined && opts.now !== null ? expire(state, opts.now) : requireState(state)).live, coerceRequest(request))

export function admit(state: ClaimsState, requests: Iterable<Request | RequestInput | UnknownRecord>, opts?: { readonly now?: number | null }): Admission {
  const eff = opts?.now !== undefined && opts.now !== null ? expire(state, opts.now) : requireState(state)
  const ordered = Array.from(requests, coerceRequest).sort((a, b) => cmpStr(a.repo, b.repo) || cmpTieKey(a, b))
  const liveNow: Array<Claim> = [...eff.live], yielded: Array<Claim> = []
  while (true) {
    let dropIdx = -1
    for (let i = 0; i < ordered.length && dropIdx === -1; i += 1) {
      const rLose = ordered[i]!; if (conflictsOn(liveNow, rLose).length === 0) continue
      for (let ci = 0; ci < liveNow.length; ci += 1) {
        const c = liveNow[ci]!
        if (c.repo === rLose.repo && c.ticket === rLose.ticket && c.thread === null && ordered.slice(0, i).some((rWin) => rWin.repo === rLose.repo && precedes(rWin, rLose) && filesOverlap(rWin.files, c.files))) { dropIdx = ci; break }
      }
    }
    if (dropIdx === -1) break
    const [dropped] = liveNow.splice(dropIdx, 1); if (dropped) yielded.push(dropped)
  }
  const admitted: Array<Request> = [], deferred: Array<Deferred> = []
  for (const req of ordered) {
    const liveHits = conflictsOn(liveNow, req), seen = new Set(liveHits.map((c) => rtKey(c.repo, c.ticket))), blockers: Array<Claim | Request> = [...liveHits]
    for (const o of admitted) if (o.repo === req.repo && !seen.has(rtKey(o.repo, o.ticket)) && (o.ticket === req.ticket || filesOverlap(req.files, o.files))) blockers.push(o)
    if (blockers.length > 0) deferred.push({ request: req, blockers }); else admitted.push(req)
  }
  return { admitted, deferred, yielded }
}
export const reduceEffect = (events: Iterable<unknown>, opts?: { readonly now?: number | null }): Effect.Effect<ClaimsState> => Effect.sync(() => reduce(events, opts))
export const admitEffect = (state: ClaimsState, requests: Iterable<Request | RequestInput | UnknownRecord>, opts?: { readonly now?: number | null }): Effect.Effect<Admission> => Effect.sync(() => admit(state, requests, opts))
