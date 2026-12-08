import { Effect, Schema } from "effect"
import { isRecord, type UnknownRecord } from "./gate"

export const DEFAULT_LEASE = 720.0

export const MERGED_EVENTS: ReadonlySet<string> = new Set([
  "merged",
  "merged_outside_lane",
  "partial_merged"
])

export const TERMINAL_STATUSES: ReadonlySet<string> = new Set([
  "completed",
  "interrupted",
  "failed",
  "cancelled",
  "rolled_back",
  "archived"
])

const CLAIM_ACTIONS: ReadonlySet<string> = new Set([
  "acquire",
  "handover",
  "stuck",
  "release"
])

const OWNER_PR_RE =
  /^(?:check|fix|continue|prereview-fix|review|prereview|vote):([^#:\s]+)#(\d+)(?::|\s|$)/
const GLOB_TAIL_RE = /[^/]*[*?].*/s

export const ClaimSchema = Schema.Struct({
  claim_id: Schema.String,
  repo: Schema.String,
  ticket: Schema.Int,
  owner: Schema.String,
  files: Schema.Array(Schema.String),
  expires_at: Schema.Number,
  acquired_at: Schema.Number,
  thread: Schema.NullOr(Schema.String),
  pr: Schema.NullOr(Schema.Int),
  stale_reason: Schema.NullOr(Schema.String)
})

export interface Claim {
  readonly claim_id: string
  readonly repo: string
  readonly ticket: number
  readonly owner: string
  readonly files: ReadonlyArray<string>
  readonly expires_at: number
  readonly acquired_at: number
  readonly thread: string | null
  readonly pr: number | null
  readonly stale_reason: string | null
}

export interface Request {
  readonly repo: string
  readonly ticket: number
  readonly files: ReadonlyArray<string>
  readonly owner: string
  readonly requested_at: number
  readonly task_type: string | null
}

export interface RequestInput {
  readonly repo: string
  readonly ticket: number
  readonly files: Iterable<string>
  readonly owner?: string
  readonly requested_at?: number
  readonly task_type?: string | null
}

export interface Deferred {
  readonly request: Request
  readonly blockers: ReadonlyArray<Claim | Request>
}

export interface Admission {
  readonly admitted: ReadonlyArray<Request>
  readonly deferred: ReadonlyArray<Deferred>
  readonly yielded: ReadonlyArray<Claim>
}

export interface ClaimUnknown {
  readonly index: number
  readonly event: string | null
  readonly reason: string
}

export interface ClaimsState {
  readonly live: ReadonlyArray<Claim>
  readonly expired: ReadonlyArray<Claim>
  readonly limits: Readonly<Record<string, number>>
  readonly unknown: ReadonlyArray<ClaimUnknown>
  readonly now: number
}

const posInt = (v: unknown): number | null =>
  typeof v === "number" && Number.isInteger(v) && v > 0 ? v : null

const nonempty = (v: unknown): string | null =>
  typeof v === "string" && v.trim().length > 0 ? v : null

const finiteNum = (v: unknown): number | null =>
  typeof v === "number" && Number.isFinite(v) ? v : null

const cmpStr = (a: string, b: string): number => (a < b ? -1 : a > b ? 1 : 0)

function requireState(state: unknown): ClaimsState {
  if (
    !isRecord(state) ||
    !Array.isArray(state.live) ||
    !Array.isArray(state.expired) ||
    !isRecord(state.limits) ||
    !Array.isArray(state.unknown) ||
    typeof state.now !== "number"
  ) {
    throw new Error("state must be a claims.ClaimsState")
  }
  return state as unknown as ClaimsState
}

function posixNormpath(p: string): string {
  if (p === "") return "."
  let initialSlashes = p.startsWith("/") ? 1 : 0
  if (initialSlashes === 1 && p.startsWith("//") && !p.startsWith("///")) {
    initialSlashes = 2
  }
  const comps = p.split("/")
  const newComps: Array<string> = []
  for (const comp of comps) {
    if (comp === "" || comp === ".") continue
    if (
      comp !== ".." ||
      (initialSlashes === 0 && newComps.length === 0) ||
      (newComps.length > 0 && newComps[newComps.length - 1] === "..")
    ) {
      newComps.push(comp)
    } else if (newComps.length > 0) {
      newComps.pop()
    }
  }
  let out = newComps.join("/")
  if (initialSlashes > 0) {
    out = "/".repeat(initialSlashes) + out
  }
  return out || "."
}

export function matches(path: string, scope: string): boolean {
  return scope === "." || path === scope || path.startsWith(scope.replace(/\/+$/, "") + "/")
}

export function entry(raw: string): readonly [string, ReadonlySet<string>] {
  const idx = raw.indexOf("::")
  if (idx === -1) return [raw, new Set()]
  const path = raw.slice(0, idx)
  const names = raw.slice(idx + 2)
  const funcs = new Set<string>()
  for (const part of names.split(",")) {
    const s = part.trim()
    if (s.length > 0) funcs.add(s)
  }
  return [path, funcs]
}

export function overlap(a: string, b: string): boolean {
  const [pa, fa] = entry(a)
  const [pb, fb] = entry(b)
  if (!(matches(pa, pb) || matches(pb, pa))) return false
  if (fa.size === 0 || fb.size === 0) return true
  for (const f of fa) {
    if (fb.has(f)) return true
  }
  return false
}

export function narrowEntries(entries: Iterable<string>): Set<string> {
  const parsed: Array<readonly [string, string, ReadonlySet<string>]> = []
  const narrow = new Set<string>()
  for (const e of new Set(entries)) {
    const [p, funcs] = entry(e)
    parsed.push([e, p, funcs])
    if (funcs.size > 0) narrow.add(p)
  }
  const out = new Set<string>()
  for (const [e, p, funcs] of parsed) {
    if (funcs.size > 0 || !narrow.has(p)) out.add(e)
  }
  return out
}

export function scopePaths(
  files: unknown,
  opts?: { readonly allowRoot?: boolean }
): ReadonlyArray<string> {
  const allowRoot = opts?.allowRoot ?? false
  if (!Array.isArray(files) && !(files instanceof Set)) {
    throw new Error("files must be paths relative to the repository")
  }
  const out = new Set<string>()
  for (const path of files) {
    if (allowRoot && path === ".") {
      out.add(".")
      continue
    }
    if (
      typeof path !== "string" ||
      path.length === 0 ||
      path.startsWith("/") ||
      path.includes("\0") ||
      path.split("/").includes("..")
    ) {
      throw new Error("files must be paths relative to the repository")
    }
    const [base, funcs] = entry(path)
    if (posixNormpath(path) === "." || posixNormpath(base) === ".") {
      throw new Error("files must be paths relative to the repository")
    }
    const stripped =
      base.includes("*") || base.includes("?") ? base.replace(GLOB_TAIL_RE, "") : base
    const clean = posixNormpath(stripped)
    const suffix = funcs.size > 0 ? "::" + [...funcs].sort(cmpStr).join(",") : ""
    out.add(clean + suffix)
  }
  return [...narrowEntries(out)].sort(cmpStr)
}

export function ownerPr(owner: unknown, repo: string): number | null {
  if (typeof owner !== "string") return null
  const m = OWNER_PR_RE.exec(owner)
  if (!m || !m[1] || !m[2]) return null
  return m[1].toLowerCase() === repo ? Number.parseInt(m[2], 10) : null
}

export const tieKey = (req: Request): readonly [number, number, string] => [
  req.ticket,
  req.requested_at,
  req.owner
]

const cmpTieKey = (a: Request, b: Request): number => {
  if (a.ticket !== b.ticket) return a.ticket - b.ticket
  if (a.requested_at !== b.requested_at) return a.requested_at - b.requested_at
  return cmpStr(a.owner, b.owner)
}

export const precedes = (a: Request, b: Request): boolean => cmpTieKey(a, b) < 0

export function leaseSeconds(
  state: ClaimsState,
  taskType: string | null = null,
  defaultLease = DEFAULT_LEASE
): number {
  const lim = requireState(state).limits
  if (taskType && Object.prototype.hasOwnProperty.call(lim, taskType)) {
    return lim[taskType]!
  }
  return Object.prototype.hasOwnProperty.call(lim, "") ? lim[""]! : defaultLease
}

function coerceRequest(raw: Request | RequestInput | UnknownRecord): Request {
  if (!isRecord(raw)) {
    throw new Error("request must be a Request or Mapping")
  }
  const repo = raw.repo
  const ticket = raw.ticket
  const files = raw.files
  const owner = raw.owner === undefined ? "" : raw.owner
  const reqAt = raw.requested_at === undefined ? 0.0 : raw.requested_at
  const taskType = raw.task_type === undefined ? null : raw.task_type

  const repoS = nonempty(repo)
  const ticketI = posInt(ticket)
  const reqF = finiteNum(reqAt)
  if (
    repoS === null ||
    ticketI === null ||
    reqF === null ||
    typeof owner !== "string" ||
    (taskType !== null && typeof taskType !== "string")
  ) {
    throw new Error("invalid request")
  }

  return {
    repo: repoS.toLowerCase(),
    ticket: ticketI,
    files: scopePaths(files),
    owner,
    requested_at: reqF,
    task_type: taskType
  }
}

interface ParsedClaim {
  readonly repoL: string
  readonly ticket: number
  readonly cid: string
  readonly action: string
  readonly owner: string
  readonly paths: ReadonlyArray<string>
  readonly expires: number
}

function parseClaim(raw: UnknownRecord, d: UnknownRecord): ParsedClaim | null {
  const repo = nonempty(raw.repo)
  const ticket = posInt(raw.ticket)
  const cid = nonempty(d.claim_id)
  const action = d.action
  const owner = nonempty(d.owner)
  const expires = finiteNum(d.expires_at)
  if (
    repo === null ||
    ticket === null ||
    cid === null ||
    typeof action !== "string" ||
    !CLAIM_ACTIONS.has(action) ||
    owner === null ||
    expires === null ||
    expires <= 0 ||
    !Array.isArray(d.files) ||
    (Object.prototype.hasOwnProperty.call(d, "hint") &&
      (typeof d.hint !== "string" || typeof d.reason !== "string"))
  ) {
    return null
  }
  try {
    const paths = scopePaths(d.files, { allowRoot: true })
    return {
      repoL: repo.toLowerCase(),
      ticket,
      cid,
      action,
      owner,
      paths,
      expires
    }
  } catch {
    return null
  }
}

interface StoredClaim {
  readonly repoL: string
  readonly ticket: number
  readonly closed: boolean
  readonly owner: string
  readonly paths: ReadonlyArray<string>
  readonly expires: number
  readonly data: UnknownRecord
  readonly aSeq: number
  readonly aTs: number
  readonly thSeq: number
  readonly thVal: unknown
}

const repoTicketKey = (repoL: string, id: number): string => `${repoL}#${id}`

export function reduce(
  events: Iterable<unknown>,
  opts?: { readonly now?: number | null }
): ClaimsState {
  const nowOpt = opts?.now
  let nowF: number | null = null
  if (nowOpt !== undefined && nowOpt !== null) {
    nowF = finiteNum(nowOpt)
    if (nowF === null) {
      throw new Error("now must be a finite number")
    }
  }

  const byId = new Map<string, StoredClaim>()
  const currentIds = new Map<string, string>()
  const releasedIds = new Set<string>()
  const mergedSeq = new Map<string, number>()
  const endedThreads = new Map<string, number>()
  let limits: Record<string, number> = {}
  const unknown: Array<ClaimUnknown> = []
  let latestTs: number | null = null

  const bad = (index: number, event: string | null, reason: string): void => {
    unknown.push({ index, event, reason })
  }

  let seq = -1
  for (const raw of events) {
    seq += 1
    if (!isRecord(raw)) {
      bad(seq, null, "not_a_mapping")
      continue
    }
    const ev = nonempty(raw.event)
    if (ev === null) {
      bad(seq, null, "missing_event")
      continue
    }
    const data = raw.data
    if (data !== undefined && data !== null && !isRecord(data)) {
      bad(seq, ev, "bad_data")
      continue
    }
    const d: UnknownRecord = isRecord(data) ? data : {}
    const tsVal = finiteNum(raw.ts)
    if (tsVal !== null && (latestTs === null || tsVal > latestTs)) {
      latestTs = tsVal
    }

    if (ev === "claim") {
      const parsed = parseClaim(raw, d)
      if (parsed === null) {
        bad(seq, ev, "bad_claim_row")
        continue
      }
      const { repoL, ticket, cid, action, owner, paths, expires } = parsed
      const rtKey = repoTicketKey(repoL, ticket)
      if (action === "acquire") {
        currentIds.set(rtKey, cid)
        releasedIds.delete(cid)
        byId.set(cid, {
          repoL,
          ticket,
          closed: false,
          owner,
          paths,
          expires,
          data: d,
          aSeq: seq,
          aTs: tsVal || 0.0,
          thSeq: seq,
          thVal: d.thread
        })
      } else if (action === "handover") {
        const prev = byId.get(cid)
        if (
          currentIds.get(rtKey) !== cid ||
          releasedIds.has(cid) ||
          prev === undefined ||
          prev.closed
        ) {
          bad(seq, ev, "orphan_handover")
          continue
        }
        const [thS, thV] =
          d.thread !== prev.thVal ? [seq, d.thread] : [prev.thSeq, prev.thVal]
        byId.set(cid, {
          repoL,
          ticket,
          closed: false,
          owner,
          paths,
          expires,
          data: d,
          aSeq: prev.aSeq,
          aTs: prev.aTs,
          thSeq: thS,
          thVal: thV
        })
      } else {
        const prev = byId.get(cid)
        const aSeq = prev !== undefined ? prev.aSeq : -1
        const aTs = prev !== undefined ? prev.aTs : 0.0
        const thS = prev !== undefined ? prev.thSeq : -1
        const thV = prev !== undefined ? prev.thVal : null
        byId.set(cid, {
          repoL,
          ticket,
          closed: action === "release" || Object.prototype.hasOwnProperty.call(d, "hint"),
          owner,
          paths,
          expires,
          data: d,
          aSeq,
          aTs,
          thSeq: thS,
          thVal: thV
        })
      }
    } else if (ev === "claim_released") {
      const cidRel = nonempty(d.claim_id)
      if (
        cidRel === null ||
        (d.reason !== undefined && d.reason !== null && typeof d.reason !== "string")
      ) {
        bad(seq, ev, "bad_claim_released")
      } else {
        releasedIds.add(cidRel)
      }
    } else if (ev === "claim_lease_learned") {
      const rawLim = d.limits
      if (!isRecord(rawLim)) {
        bad(seq, ev, "bad_claim_lease_learned")
      } else {
        const nextLim: Record<string, number> = {}
        let valid = true
        for (const [k, v] of Object.entries(rawLim)) {
          const vf = finiteNum(v)
          if (vf === null || vf <= 0) {
            valid = false
            break
          }
          nextLim[k] = vf
        }
        if (!valid) {
          bad(seq, ev, "bad_claim_lease_learned")
        } else {
          limits = nextLim
        }
      }
    } else if (ev.toLowerCase().includes("claim")) {
      bad(seq, ev, "unknown_claim_event")
    } else if (MERGED_EVENTS.has(ev)) {
      const repoM = nonempty(raw.repo)
      const fields = ev === "partial_merged" ? (["pr"] as const) : (["pr", "ticket"] as const)
      const vals: Array<number> = []
      for (const f of fields) {
        const v = posInt(raw[f])
        if (v !== null) vals.push(v)
      }
      if (repoM === null || vals.length === 0) {
        bad(seq, ev, "bad_merged_row")
      } else {
        const repoLower = repoM.toLowerCase()
        for (const v of vals) mergedSeq.set(repoTicketKey(repoLower, v), seq)
      }
    } else if (ev === "thread_ended" || ev === "attempt_ended") {
      const thr = raw.thread
      const stV =
        d.status !== undefined && d.status !== null ? d.status : d.outcome
      if (stV !== undefined && stV !== null && typeof stV !== "string") {
        bad(seq, ev, "bad_terminal_status")
      } else if (ev === "thread_ended" && nonempty(thr) === null) {
        bad(seq, ev, "bad_thread_ended")
      } else if (
        ev === "attempt_ended" &&
        thr !== undefined &&
        thr !== null &&
        typeof thr !== "string"
      ) {
        bad(seq, ev, "bad_attempt_ended")
      } else if (
        typeof thr === "string" &&
        thr.trim().length > 0 &&
        typeof stV === "string" &&
        TERMINAL_STATUSES.has(stV)
      ) {
        endedThreads.set(thr, seq)
      }
    }
  }

  const effNow = nowF !== null ? nowF : latestTs !== null ? latestTs : 0.0
  const liveList: Array<Claim> = []
  const expiredList: Array<Claim> = []

  for (const cid of currentIds.values()) {
    if (releasedIds.has(cid)) continue
    const rec = byId.get(cid)
    if (!rec || rec.closed) continue
    const { repoL, ticket, owner, paths, expires, data: d, aSeq: acq, aTs, thSeq: thS } = rec
    const prVal = posInt(d.pr) ?? ownerPr(owner, repoL)
    const threadVal = nonempty(d.thread)
    let reason: string | null = null
    if (
      (mergedSeq.get(repoTicketKey(repoL, ticket)) ?? -1) > acq ||
      (prVal !== null && (mergedSeq.get(repoTicketKey(repoL, prVal)) ?? -1) > acq)
    ) {
      reason = "pr_merged"
    } else if (
      threadVal !== null &&
      !owner.toLowerCase().startsWith("ticket:") &&
      (endedThreads.get(threadVal) ?? -1) > thS
    ) {
      reason = "thread_completed"
    } else if (expires <= effNow) {
      reason = "lease_expired"
    }

    const claim: Claim = {
      claim_id: cid,
      repo: repoL,
      ticket,
      owner,
      files: paths,
      expires_at: expires,
      acquired_at: aTs,
      thread: threadVal,
      pr: prVal,
      stale_reason: reason
    }
    if (reason === null) liveList.push(claim)
    else expiredList.push(claim)
  }

  return {
    live: liveList,
    expired: expiredList,
    limits,
    unknown,
    now: effNow
  }
}

export function expire(state: ClaimsState, now: number): ClaimsState {
  const st = requireState(state)
  const nowF = finiteNum(now)
  if (nowF === null) {
    throw new Error("now must be a finite number")
  }
  const still: Array<Claim> = []
  const dead: Array<Claim> = []
  for (const c of st.live) {
    if (c.expires_at > nowF) still.push(c)
    else dead.push({ ...c, stale_reason: "lease_expired" })
  }
  return {
    live: still,
    expired: [...st.expired, ...dead],
    limits: st.limits,
    unknown: st.unknown,
    now: nowF
  }
}

export function releaseEvents(state: ClaimsState): ReadonlyArray<UnknownRecord> {
  return requireState(state).expired.map((c) => ({
    event: "claim_released",
    repo: c.repo,
    ticket: c.ticket,
    data: {
      claim_id: c.claim_id,
      owner: c.owner,
      files: [...c.files],
      reason: c.stale_reason || "lease_expired"
    }
  }))
}

const filesOverlap = (a: ReadonlyArray<string>, b: ReadonlyArray<string>): boolean => {
  for (const x of a) {
    for (const y of b) {
      if (overlap(x, y)) return true
    }
  }
  return false
}

const conflictsOn = (live: Iterable<Claim>, req: Request): Array<Claim> => {
  const hits: Array<Claim> = []
  for (const c of live) {
    if (c.repo === req.repo && c.ticket !== req.ticket && filesOverlap(req.files, c.files)) {
      hits.push(c)
    }
  }
  return hits
}

export function conflicts(
  state: ClaimsState,
  request: Request | RequestInput | UnknownRecord,
  opts?: { readonly now?: number | null }
): ReadonlyArray<Claim> {
  const eff =
    opts?.now !== undefined && opts?.now !== null ? expire(state, opts.now) : requireState(state)
  return conflictsOn(eff.live, coerceRequest(request))
}

export function admit(
  state: ClaimsState,
  requests: Iterable<Request | RequestInput | UnknownRecord>,
  opts?: { readonly now?: number | null }
): Admission {
  const eff =
    opts?.now !== undefined && opts?.now !== null ? expire(state, opts.now) : requireState(state)
  const ordered = Array.from(requests, coerceRequest).sort((a, b) => {
    const repoCmp = cmpStr(a.repo, b.repo)
    return repoCmp !== 0 ? repoCmp : cmpTieKey(a, b)
  })

  const liveNow: Array<Claim> = [...eff.live]
  const yielded: Array<Claim> = []

  while (true) {
    let dropIdx = -1
    for (let idxL = 0; idxL < ordered.length; idxL += 1) {
      const rLose = ordered[idxL]!
      if (conflictsOn(liveNow, rLose).length === 0) continue
      for (let ci = 0; ci < liveNow.length; ci += 1) {
        const c = liveNow[ci]!
        if (c.repo === rLose.repo && c.ticket === rLose.ticket && c.thread === null) {
          let blockedHigher = false
          for (let wi = 0; wi < idxL; wi += 1) {
            const rWin = ordered[wi]!
            if (
              rWin.repo === rLose.repo &&
              precedes(rWin, rLose) &&
              filesOverlap(rWin.files, c.files)
            ) {
              blockedHigher = true
              break
            }
          }
          if (blockedHigher) {
            dropIdx = ci
            break
          }
        }
      }
      if (dropIdx !== -1) break
    }
    if (dropIdx === -1) break
    const [dropped] = liveNow.splice(dropIdx, 1)
    if (dropped) yielded.push(dropped)
  }

  const admitted: Array<Request> = []
  const deferred: Array<Deferred> = []
  for (const req of ordered) {
    const liveHits = conflictsOn(liveNow, req)
    const seen = new Set(liveHits.map((c) => repoTicketKey(c.repo, c.ticket)))
    const blockers: Array<Claim | Request> = [...liveHits]
    for (const o of admitted) {
      if (
        o.repo === req.repo &&
        !seen.has(repoTicketKey(o.repo, o.ticket)) &&
        (o.ticket === req.ticket || filesOverlap(req.files, o.files))
      ) {
        blockers.push(o)
      }
    }
    if (blockers.length > 0) deferred.push({ request: req, blockers })
    else admitted.push(req)
  }

  return { admitted, deferred, yielded }
}

export const reduceEffect = (
  events: Iterable<unknown>,
  opts?: { readonly now?: number | null }
): Effect.Effect<ClaimsState> => Effect.sync(() => reduce(events, opts))

export const admitEffect = (
  state: ClaimsState,
  requests: Iterable<Request | RequestInput | UnknownRecord>,
  opts?: { readonly now?: number | null }
): Effect.Effect<Admission> => Effect.sync(() => admit(state, requests, opts))
