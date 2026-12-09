import { Effect } from "effect"
import * as claims from "./claims"
import { JOURNAL_SCHEMA_VERSION } from "./events.generated"
import * as gate from "./gate"
import { isRecord, type UnknownRecord } from "./gate"
import * as journalViews from "./journal_views"
import { MERGED_EVENTS, type CoercedEvent } from "./journal_views"
import * as land from "./land"
import * as reap from "./reap"

export const FIRST_HEARTBEAT_TIMEOUT_S = 120.0
export const HEARTBEAT_SILENCE_S = reap.MODEL_SILENCE_SECONDS
export const TOOL_HEARTBEAT_SILENCE_S = reap.TOOL_SILENCE_SECONDS
export const START_TO_CLOSE_TIMEOUT_S = reap.BACKSTOP_SECONDS
export const WAIT_CYCLE_MAX_AGE_S = 300.0

export const IRREVERSIBLE_CATEGORIES: ReadonlySet<string> = new Set([
  "secrets",
  "secret",
  "money",
  "spend",
  "deploy",
  "deploys",
  "key_rotation",
  "deletions",
  "delete_data",
  "ascend",
  "ascend_merge",
  "production",
  "merge_hold",
  "round_cap",
  "partial_ticket",
  "close_failed",
  "promote_click",
  "permissions",
  "merge_authority",
  "deny_rules",
  "force_push",
  "approval"
])

const CAT_ALIASES: Readonly<Record<string, string>> = {
  merge_holds: "merge_hold",
  deleting_data: "delete_data",
  deletion: "deletions",
  permission: "permissions",
  deny_rule: "deny_rules",
  "key-rotation": "key_rotation",
  "ascend-merge": "ascend_merge"
}

const ATTEMPT_BASE_RE = /^(.+):a([0-9]+)$/
const TICKET_STR_RE = /^(?:ticket:)?([A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+)#([0-9]+)(?::.*)?$/
const ZERO_WITNESS_WORDS_RE =
  /\b(?:unverified|0\s+matched\s+cases?|0\s+replayed\s+records?|0\s+tests?\s+(?:executed|ran)|0\s+witness(?:es)?|zero[- ]witness(?:es)?|empty\s+sample)\b/i

const RUN_START_EVS: ReadonlySet<string> = new Set([
  "activity_scheduled",
  "activity_started",
  "enqueued",
  "attempt_started",
  "launched"
])
const RUN_ACTIVE_EVS: ReadonlySet<string> = new Set([
  "activity_started",
  "attempt_started",
  "launched"
])
const RUN_END_EVS: ReadonlySet<string> = new Set([
  "activity_ended",
  "attempt_ended",
  "job_ended",
  "thread_ended",
  "thread_archived",
  "dropped",
  "launch_failed",
  "run_reaped"
])
const CLOSED_TICKET_EVS: ReadonlySet<string> = new Set([
  "ticket_closed",
  "issue_already_closed",
  "ticket_abandoned"
])
const BOARD_RAISE_EVS: ReadonlySet<string> = new Set([
  "alarm_raised",
  "decision_raised",
  "decision_shown",
  "board_cli"
])
const BOARD_CLOSE_EVS: ReadonlySet<string> = new Set([
  "decision",
  "decision_answered",
  "decision_cleared",
  "decision_expired",
  "decision_queue_cleared",
  "alarm_withdrawn",
  "approval_wait_ended"
])

const TICKET_EVENTS: ReadonlySet<string> = new Set([
  "ticket_opened",
  "ticket_started",
  "ticket_closed",
  "ticket_abandoned",
  "ticket_stage",
  "issue_already_closed",
  "start_deferred",
  "start_refused",
  "assigned",
  "recut",
  "merged",
  "merged_outside_lane",
  "partial_merged",
  "attempt_ended",
  "card_stopped",
  "close_failed"
])

const CLAIM_ACTIONS = new Set(["acquire", "handover", "stuck", "release"])
const PROP_NAMES = ["L1", "L2", "L3", "S1", "S2", "S3", "S4", "S5", "S6"] as const

export interface PropsResult {
  readonly violations: ReadonlyArray<UnknownRecord>
  readonly heals: ReadonlyArray<UnknownRecord>
  readonly fix_tickets: ReadonlyArray<UnknownRecord>
  readonly now: number
  readonly unknown: ReadonlyArray<UnknownRecord>
}

export const propsOk = (res: PropsResult): boolean => res.violations.length === 0

export const propsEvents = (res: PropsResult): ReadonlyArray<UnknownRecord> => [
  ...res.violations,
  ...res.heals,
  ...res.fix_tickets
]

export function propsCounts(res: PropsResult): Record<string, number> {
  const out: Record<string, number> = {}
  for (const p of PROP_NAMES) out[p] = 0
  for (const v of res.violations) {
    const prop = isRecord(v.data) ? String(v.data.property ?? "") : ""
    if (prop in out) out[prop] = (out[prop] ?? 0) + 1
  }
  return out
}

export function propsByProperty(
  res: PropsResult,
  prop: string
): ReadonlyArray<UnknownRecord> {
  return res.violations.filter((v) => isRecord(v.data) && v.data.property === prop)
}

export function propsToDict(res: PropsResult): UnknownRecord {
  return {
    ok: propsOk(res),
    now: res.now,
    counts: propsCounts(res),
    violations: [...res.violations],
    heals: [...res.heals],
    fix_tickets: [...res.fix_tickets],
    unknown_count: res.unknown.length
  }
}

const finite = (val: unknown): number | null =>
  typeof val === "number" && Number.isFinite(val) ? val : null

export const nonempty = (val: unknown): string | null =>
  typeof val === "string" && val.trim().length > 0 ? val.trim() : null

const posInt = (val: unknown): number | null =>
  typeof val === "number" && Number.isInteger(val) && val > 0 ? val : null

const isSeq = (v: unknown): v is Iterable<unknown> =>
  typeof v === "object" &&
  v !== null &&
  Symbol.iterator in v &&
  !(v instanceof Uint8Array) &&
  !isRecord(v)

const round3 = (n: number): number => Math.round(n * 1000) / 1000
const cmpStr = (a: string, b: string): number => (a < b ? -1 : a > b ? 1 : 0)
const rsplit1 = (s: string, sep: string): readonly [string, string] | readonly [string] => {
  const idx = s.lastIndexOf(sep)
  return idx === -1 ? [s] : [s.slice(0, idx), s.slice(idx + sep.length)]
}

export function normCat(raw: unknown): string | null {
  const s = nonempty(raw)
  if (s === null) return null
  const norm = s.toLowerCase().replace(/[\s-]+/g, "_")
  return CAT_ALIASES[norm] ?? norm
}

function ticketKey(repo: string | null, ticket: number | null): string | null {
  return repo && ticket !== null ? `${repo}#${ticket}` : null
}

function parseTicketNode(
  raw: unknown,
  defaultRepo: string | null = null
): readonly [string, string, number] | null {
  if (typeof raw === "number" && Number.isInteger(raw) && raw > 0 && defaultRepo) {
    return [`${defaultRepo}#${raw}`, defaultRepo, raw]
  }
  const s = nonempty(raw)
  if (s === null) return null
  const m = TICKET_STR_RE.exec(s)
  if (m && m[1] && m[2]) {
    const n = Number.parseInt(m[2], 10)
    return [`${m[1]}#${n}`, m[1], n]
  }
  if (s.startsWith("#") && /^[0-9]+$/.test(s.slice(1)) && defaultRepo) {
    const n = Number.parseInt(s.slice(1), 10)
    if (n > 0) return [`${defaultRepo}#${n}`, defaultRepo, n]
  }
  return null
}

function stageFromLabels(labels: unknown): string {
  if (Array.isArray(labels)) {
    for (const lbl of labels) {
      if (typeof lbl === "string" && lbl.startsWith("stage:")) {
        return lbl.slice("stage:".length) || "todo"
      }
    }
  }
  return "todo"
}

function validClaimData(ev: CoercedEvent): boolean {
  if (!ev.repo || ev.ticket === null) return false
  const d = ev.data
  const expires = finite(d.expires_at)
  const files = d.files
  return (
    typeof d.claim_id === "string" &&
    d.claim_id.length > 0 &&
    typeof d.action === "string" &&
    CLAIM_ACTIONS.has(d.action) &&
    typeof d.owner === "string" &&
    Array.isArray(files) &&
    files.every((p) => typeof p === "string") &&
    expires !== null &&
    expires > 0 &&
    (!Object.prototype.hasOwnProperty.call(d, "hint") ||
      (typeof d.hint === "string" && typeof d.reason === "string"))
  )
}

function witnessRow(ev: CoercedEvent): UnknownRecord {
  const out: UnknownRecord = { ts: ev.ts, event: ev.event }
  if (ev.repo !== null) out.repo = ev.repo
  if (ev.ticket !== null) out.ticket = ev.ticket
  if (ev.pr !== null) out.pr = ev.pr
  if (ev.head !== null) out.head = ev.head
  if (ev.thread !== null) out.thread = ev.thread
  if (ev.attempt !== null) out.attempt = ev.attempt
  if (Object.keys(ev.data).length > 0) out.data = { ...ev.data }
  return out
}

function makeViolation(
  ts: number,
  prop: string,
  subject: string,
  signature: string,
  witness: ReadonlyArray<UnknownRecord>,
  opts?: {
    repo?: string | null
    ticket?: number | null
    pr?: number | null
    head?: string | null
    extra?: UnknownRecord
  }
): UnknownRecord {
  const data: UnknownRecord = {
    property: prop,
    subject,
    signature,
    witness: [...witness],
    ...(opts?.extra ?? {})
  }
  return {
    v: JOURNAL_SCHEMA_VERSION,
    ts,
    event: "property_violated",
    actor: "props",
    repo: opts?.repo ?? null,
    ticket: opts?.ticket ?? null,
    pr: opts?.pr ?? null,
    head: opts?.head ?? null,
    data
  }
}

function makeHeal(
  ts: number,
  prop: string,
  subject: string,
  action: string,
  signature: string,
  opts?: {
    repo?: string | null
    ticket?: number | null
    pr?: number | null
    head?: string | null
    thread?: string | null
    attempt?: unknown
    extra?: UnknownRecord
  }
): UnknownRecord {
  const data: UnknownRecord = {
    property: prop,
    subject,
    action,
    signature,
    ...(opts?.extra ?? {})
  }
  return {
    v: JOURNAL_SCHEMA_VERSION,
    ts,
    event: "property_healed",
    actor: "props",
    repo: opts?.repo ?? null,
    ticket: opts?.ticket ?? null,
    pr: opts?.pr ?? null,
    head: opts?.head ?? null,
    thread: opts?.thread ?? null,
    attempt: opts?.attempt ?? null,
    data
  }
}

function makeFixTicket(
  ts: number,
  prop: string,
  subject: string,
  signature: string,
  witness: ReadonlyArray<UnknownRecord>,
  opts?: {
    repo?: string | null
    ticket?: number | null
    pr?: number | null
    head?: string | null
  }
): UnknownRecord {
  const effRepo = opts?.repo || "shyamsivakumar/mac-ops"
  const tk = opts?.ticket
  const pr = opts?.pr
  const effTicket =
    typeof tk === "number" && Number.isInteger(tk) && tk > 0
      ? tk
      : typeof pr === "number" && Number.isInteger(pr) && pr > 0
        ? pr
        : 1
  return {
    v: JOURNAL_SCHEMA_VERSION,
    ts,
    event: "fix_ticket_opened",
    actor: "props",
    repo: effRepo,
    ticket: effTicket,
    pr: pr ?? null,
    head: opts?.head ?? null,
    data: {
      property: prop,
      subject,
      signature,
      title: `[${prop}] ${signature}: ${subject}`,
      scenario: [...witness]
    }
  }
}

export function normalizeStream(
  stream: unknown
): readonly [Array<CoercedEvent>, Array<UnknownRecord>, number] {
  const unk: Array<UnknownRecord> = []
  let items: Array<unknown> = []
  if (isRecord(stream) && Array.isArray(stream.events)) {
    items = [...stream.events]
    if (Array.isArray(stream.unknown)) {
      unk.push(...(stream.unknown as Array<UnknownRecord>))
    }
  } else if (Array.isArray(stream) || isSeq(stream)) {
    items = Array.from(stream as Iterable<unknown>)
  }

  let events: Array<CoercedEvent> = []
  if (items.length > 0 && items.every((r) => typeof r === "string" || r instanceof Uint8Array)) {
    const parsed = journalViews.parse(items as Array<string | Uint8Array>)
    unk.push(...(parsed.unknown as unknown as Array<UnknownRecord>))
    events = [...parsed.events]
  } else {
    for (let idx = 0; idx < items.length; idx += 1) {
      const raw = items[idx]
      if (typeof raw === "string" || raw instanceof Uint8Array) {
        const parsed = journalViews.parse([raw], { source: `item:${idx}` })
        unk.push(...(parsed.unknown as unknown as Array<UnknownRecord>))
        events.push(...parsed.events)
      } else {
        const [ev, issue] = journalViews.coerceEvent(raw, null, idx)
        if (issue !== null || ev === null) {
          if (issue !== null) unk.push(issue as unknown as UnknownRecord)
        } else {
          events.push(ev)
        }
      }
    }
  }
  let latestTs = 0.0
  for (const ev of events) {
    if (ev.ts > latestTs) latestTs = ev.ts
  }
  return [events, unk, latestTs]
}

function logicalActivityKey(ev: CoercedEvent): string | null {
  const act = nonempty(ev.data.activity) ?? nonempty(ev.data.activity_id)
  if (act) return act
  if (typeof ev.attempt === "string" && ev.attempt.trim().length > 0) {
    const s = ev.attempt.trim()
    const m = ATTEMPT_BASE_RE.exec(s)
    return m && m[1] ? m[1] : s
  }
  if (ev.repo && ev.pr !== null && ev.head) {
    return `${ev.kind || "run"}:${ev.repo}#${ev.pr}:${ev.head.slice(0, 7)}`
  }
  if (ev.repo && ev.ticket !== null) {
    return `${ev.kind || "build"}:${ev.repo}#${ev.ticket}`
  }
  return null
}

function attemptId(ev: CoercedEvent, seq: number): string | null {
  if (typeof ev.attempt === "string" && ev.attempt.trim().length > 0) {
    return ev.attempt.trim()
  }
  if (
    typeof ev.attempt === "number" &&
    Number.isInteger(ev.attempt) &&
    ev.repo &&
    ev.ticket !== null
  ) {
    return `ticket:${ev.repo}#${ev.ticket}:a${ev.attempt}`
  }
  if (ev.thread) return `thread:${ev.thread}`
  if (ev.item !== null && ev.item !== "") return `item:${String(ev.item)}`
  if (ev.repo && ev.ticket !== null) {
    return `${ev.kind || "run"}:${ev.repo}#${ev.ticket}:seq${seq}`
  }
  return null
}

function externalReqId(ev: CoercedEvent): string | null {
  for (const fld of ["clientRequestId", "request_id", "external_id", "request"] as const) {
    const val = nonempty(ev.data[fld])
    if (val !== null) return val
  }
  if (typeof ev.attempt === "string" && ev.attempt.trim().length > 0) {
    return ev.attempt.trim()
  }
  return null
}

function attemptIdentity(ev: CoercedEvent): string | null {
  const attNum = ev.data.attempt_num
  if (typeof attNum === "number" && Number.isInteger(attNum)) return `num:${attNum}`
  if (typeof ev.attempt === "string" && ev.attempt.trim().length > 0) {
    return `att:${ev.attempt.trim()}`
  }
  if (typeof ev.attempt === "number" && Number.isInteger(ev.attempt)) {
    return `num:${ev.attempt}`
  }
  if (ev.item !== null && ev.item !== "") return `item:${String(ev.item)}`
  return null
}

function extractWaitTargets(
  ev: CoercedEvent,
  claimOwners: Map<string, string>
): Array<string> {
  const d = ev.data
  const rawTargets: Array<unknown> = []
  for (const fld of [
    "waiting_on",
    "blocked_by",
    "depends_on",
    "wait_on",
    "holder",
    "holders",
    "claim_holders"
  ] as const) {
    const val = d[fld]
    if (val === undefined || val === null) continue
    if (Array.isArray(val)) rawTargets.push(...val)
    else rawTargets.push(val)
  }
  const out: Array<string> = []
  for (const item of rawTargets) {
    if (typeof item === "string" && claimOwners.has(item)) {
      out.push(claimOwners.get(item)!)
      continue
    }
    const parsed = parseTicketNode(item, ev.repo)
    if (parsed !== null) out.push(parsed[0])
    else if (typeof item === "string" && item.trim().length > 0) out.push(item.trim())
  }
  return out
}

interface WaitEdge {
  ts: number
  witness: UnknownRecord
  kind: string
}

function findElementaryCycles(
  edges: Map<string, WaitEdge>
): Array<Array<readonly [string, string]>> {
  const adj = new Map<string, Array<string>>()
  const nodes = new Set<string>()
  const edgeKeys = Array.from(edges.keys()).sort(cmpStr)
  // Note: edges are keyed by `${src}\0${dst}`
  const pairs: Array<readonly [string, string]> = edgeKeys.map((k) => {
    const idx = k.indexOf("\0")
    return [k.slice(0, idx), k.slice(idx + 1)]
  })
  pairs.sort((a, b) => cmpStr(a[0], b[0]) || cmpStr(a[1], b[1]))

  for (const [src, dst] of pairs) {
    if (src === dst) continue
    let list = adj.get(src)
    if (!list) {
      list = []
      adj.set(src, list)
    }
    list.push(dst)
    nodes.add(src)
    nodes.add(dst)
  }

  const seenCanon = new Set<string>()
  const cycles: Array<Array<readonly [string, string]>> = []
  const sortedNodes = Array.from(nodes).sort(cmpStr)

  const dfs = (curr: string, start: string, path: Array<string>, onPath: Set<string>): void => {
    for (const nxt of adj.get(curr) ?? []) {
      if (nxt < start) continue
      if (nxt === start && path.length >= 2) {
        const canon = path.join("\0")
        if (!seenCanon.has(canon)) {
          seenCanon.add(canon)
          const cycEdges: Array<readonly [string, string]> = []
          for (let i = 0; i < path.length; i += 1) {
            cycEdges.push([path[i]!, path[(i + 1) % path.length]!])
          }
          cycles.push(cycEdges)
        }
      } else if (!onPath.has(nxt) && path.length < 16) {
        onPath.add(nxt)
        path.push(nxt)
        dfs(nxt, start, path, onPath)
        path.pop()
        onPath.delete(nxt)
      }
    }
  }

  for (const start of sortedNodes) {
    dfs(start, start, [start], new Set([start]))
  }
  return cycles
}

type NodeSortKey = readonly [number, number, number, string]

function nodeToRequest(
  node: string,
  earliestTs: number
): readonly [number, claims.Request | null, NodeSortKey] {
  const parsed = parseTicketNode(node)
  if (parsed !== null) {
    const [, repo, tk] = parsed
    const req: claims.Request = {
      repo: repo.toLowerCase(),
      ticket: tk,
      files: [],
      owner: node,
      requested_at: earliestTs,
      task_type: null
    }
    const tkKey = claims.tieKey(req)
    return [0, req, [0, tkKey[0], tkKey[1], tkKey[2]]]
  }
  return [1, null, [1, 0, earliestTs, node]]
}

function cmpNodeSortKey(a: NodeSortKey, b: NodeSortKey): number {
  return a[0] - b[0] || a[1] - b[1] || a[2] - b[2] || cmpStr(a[3], b[3])
}

function isZeroWitnessPass(
  ev: CoercedEvent,
  reply: string | null,
  prProofZero: boolean
): readonly [boolean, string] {
  const d = ev.data
  for (const cntKey of [
    "witness_count",
    "matched_cases",
    "cases",
    "tests_ran",
    "test_count",
    "replayed_records"
  ] as const) {
    if (cntKey in d && d[cntKey] !== undefined && d[cntKey] !== null) {
      const val = finite(d[cntKey])
      if (val !== null && val <= 0) return [true, "zero_witness_count"]
    }
  }
  if ("witnesses" in d && Array.isArray(d.witnesses) && d.witnesses.length === 0) {
    return [true, "empty_witnesses"]
  }
  if (d.unverified === true || String(d.status ?? "").toUpperCase() === "UNVERIFIED") {
    return [true, "unverified_pass"]
  }
  if (prProofZero) return [true, "zero_witness_proof_run"]
  if (reply !== null) {
    if (ZERO_WITNESS_WORDS_RE.test(reply) || land.hasZeroWitness(reply, false)) {
      return [true, "zero_witness_reply"]
    }
    return [false, ""]
  }
  const hasExplicitWitness =
    ["witnesses", "witness_count", "matched_cases", "cases", "tests_ran", "test_count"].some(
      (k) => {
        if (!(k in d)) return false
        const v = d[k]
        if (Array.isArray(v) && v.length > 0) return true
        const fv = finite(v)
        return fv !== null && fv > 0
      }
    ) || Boolean(nonempty(d.witness))
  if (!hasExplicitWitness) return [true, "missing_witness"]
  return [false, ""]
}

export function check(stream: unknown, opts?: { readonly now?: number | null }): PropsResult {
  const nowArg = opts?.now
  let nowF: number | null = null
  if (nowArg !== undefined && nowArg !== null) {
    nowF = finite(nowArg)
    if (nowF === null || nowF < 0) {
      throw new Error(`now must be a non-negative finite number, got ${String(nowArg)}`)
    }
  }

  const [events, unk, latestTs] = normalizeStream(stream)
  const effNow = nowF !== null ? nowF : latestTs
  const filtered = events.filter((ev) => ev.ts <= effNow)

  interface TicketState {
    repo: string
    ticket: number
    stage: string
    opened_ts: number
    last_ts: number
    wait: {
      reason: string
      owner: string | null
      deadline: number | null
      ts: number
      event: string
    } | null
    wait_ev: UnknownRecord | null
    events: Array<UnknownRecord>
    prs: Set<number>
    refused?: boolean
  }

  interface ActivityRec {
    act_key: string
    status: string
    repo: string | null
    ticket: number | null
    pr: number | null
    head: string | null
    thread: string | null
    attempt: unknown
    kind: string | null
    started_ts: number | null
    last_hb_ts: number | null
    hb_count: number
    tool_in_progress: boolean
    first_hb_timeout_s: number | null
    hb_timeout_s: number | null
    max_duration_s: number | null
    witness: Array<UnknownRecord>
  }

  const tickets = new Map<string, TicketState>()
  const prToTicket = new Map<string, number>()
  const activities = new Map<string, ActivityRec>()
  const aliasToAct = new Map<string, string>()
  const logicalLive = new Map<string, Map<string, CoercedEvent>>()
  const s3Recorded = new Set<string>()
  const waitEdges = new Map<string, WaitEdge>()
  const nodeReqTs = new Map<string, number>()
  const claimOwners = new Map<string, string>()
  const liveClaimFiles = new Map<
    string,
    readonly [string, number, string, ReadonlyArray<string>, number, CoercedEvent]
  >()
  const prBuilderThreads = new Map<string, Set<string>>()
  const prHeadBuilderModels = new Map<string, Set<string>>()
  const threadModels = new Map<string, string>()
  const threadBases = new Map<string, readonly [string | null, string | null]>()
  const prHeadVerdicts = new Map<
    string,
    { outs: Array<string>; rejected: Array<string>; events: Array<CoercedEvent> }
  >()
  const prCurrentHead = new Map<string, string>()
  const prProofZero = new Map<string, boolean>()
  const reqIdRecords = new Map<
    string,
    { att_ident: string | null; thread: string | null; ended: boolean; events: Array<CoercedEvent> }
  >()
  const s4Recorded = new Set<string>()
  const boardRaises = new Map<string, Array<CoercedEvent>>()
  const boardResolved = new Map<string, boolean>()
  const openFixTickets = new Map<string, readonly [string, number]>()
  const fixTicketByRt = new Map<string, Set<string>>()

  const violations: Array<UnknownRecord> = []
  const heals: Array<UnknownRecord> = []
  const fixTickets: Array<UnknownRecord> = []
  const emittedFixKeys = new Set<string>()

  const addFixTicket = (
    ts: number,
    prop: string,
    subject: string,
    signature: string,
    witness: ReadonlyArray<UnknownRecord>,
    extra?: { repo?: string | null; ticket?: number | null; pr?: number | null; head?: string | null }
  ): void => {
    const key = `${prop}\0${signature}`
    if (emittedFixKeys.has(key)) return
    emittedFixKeys.add(key)
    fixTickets.push(makeFixTicket(ts, prop, subject, signature, witness, extra))
  }

  const ensureTicket = (repo: string, tk: number, ts: number): TicketState => {
    const k = `${repo}#${tk}`
    let rec = tickets.get(k)
    if (!rec) {
      rec = {
        repo,
        ticket: tk,
        stage: "todo",
        opened_ts: ts,
        last_ts: ts,
        wait: null,
        wait_ev: null,
        events: [],
        prs: new Set()
      }
      tickets.set(k, rec)
    }
    return rec
  }

  const aliasKey = (tag: string, val: unknown): string | null => {
    if (val === null || val === undefined || val === "") return null
    if (tag === "i") return `i:${typeof val === "number" ? "n" : "s"}:${String(val)}`
    return `${tag}:${String(val)}`
  }

  const resolveActKey = (ev: CoercedEvent, seq: number): string | null => {
    for (const [tag, val] of [
      ["a", ev.attempt],
      ["t", ev.thread],
      ["i", ev.item]
    ] as const) {
      const ak = aliasKey(tag, val)
      if (ak !== null && aliasToAct.has(ak)) return aliasToAct.get(ak)!
    }
    return attemptId(ev, seq)
  }

  const edgeKey = (src: string, dst: string): string => `${src}\0${dst}`

  for (let seq = 0; seq < filtered.length; seq += 1) {
    const ev = filtered[seq]!
    const name = ev.event
    const d = ev.data

    if (name === "fix_ticket_opened") {
      const fProp = nonempty(d.property)
      const fSig = nonempty(d.signature)
      if (fProp && fSig) {
        const fkey = `${fProp}\0${fSig}`
        if (ev.repo && ev.ticket !== null) {
          openFixTickets.set(fkey, [ev.repo, ev.ticket])
          const rtk = `${ev.repo}#${ev.ticket}`
          let s = fixTicketByRt.get(rtk)
          if (!s) {
            s = new Set()
            fixTicketByRt.set(rtk, s)
          }
          s.add(fkey)
        } else {
          openFixTickets.set(fkey, ["", 0])
        }
      }
    } else if (CLOSED_TICKET_EVS.has(name) && ev.repo && ev.ticket !== null) {
      const rtk = `${ev.repo}#${ev.ticket}`
      const set = fixTicketByRt.get(rtk)
      if (set) {
        fixTicketByRt.delete(rtk)
        for (const fkey of set) openFixTickets.delete(fkey)
      }
    }

    if (ev.repo && ev.pr !== null) {
      if (ev.ticket !== null) prToTicket.set(`${ev.repo}#${ev.pr}`, ev.ticket)
      if (
        ev.head &&
        (name === "pr_opened" ||
          name === "pr_updated" ||
          name === "pr_new_head" ||
          name === "gate_queued" ||
          name === "scope_checked" ||
          name === "merged")
      ) {
        prCurrentHead.set(`${ev.repo}#${ev.pr}`, ev.head)
      }
    }

    const effTk =
      ev.ticket !== null
        ? ev.ticket
        : ev.repo && ev.pr !== null
          ? (prToTicket.get(`${ev.repo}#${ev.pr}`) ?? null)
          : null
    if (ev.repo && effTk !== null) {
      const tkNode = `${ev.repo}#${effTk}`
      if (
        TICKET_EVENTS.has(name) ||
        name === "place_wait" ||
        name === "ticket_parked" ||
        name === "ticket_unparked" ||
        name === "approval_wait_started" ||
        name === "approval_wait_ended" ||
        name === "decision_queued" ||
        name === "decision_raised" ||
        name === "decision_answered" ||
        name === "decision_cleared" ||
        name === "decision_expired" ||
        name === "activity_scheduled" ||
        name === "activity_started" ||
        name === "activity_ended" ||
        name === "claim" ||
        name === "claim_released"
      ) {
        const trec = ensureTicket(ev.repo, effTk, ev.ts)
        trec.last_ts = Math.max(trec.last_ts, ev.ts)
        trec.events.push(witnessRow(ev))
        if (trec.events.length > 16) trec.events = trec.events.slice(-16)
        if (ev.pr !== null) trec.prs.add(ev.pr)

        if (name === "ticket_opened") {
          trec.stage = stageFromLabels(d.labels)
        } else if (name === "ticket_stage" && nonempty(d.stage)) {
          trec.stage = String(d.stage)
        } else if (name === "ticket_started") {
          trec.stage = "started"
          trec.wait = null
          for (const k of Array.from(waitEdges.keys())) {
            if (k.startsWith(`${tkNode}\0`)) waitEdges.delete(k)
          }
        } else if (CLOSED_TICKET_EVS.has(name)) {
          trec.stage = name === "ticket_abandoned" ? "abandoned" : "closed"
          trec.wait = null
          for (const k of Array.from(waitEdges.keys())) {
            if (k.startsWith(`${tkNode}\0`) || k.endsWith(`\0${tkNode}`)) {
              waitEdges.delete(k)
            }
          }
        } else if (
          name === "place_wait" ||
          name === "ticket_parked" ||
          name === "start_deferred" ||
          name === "approval_wait_started" ||
          name === "decision_queued" ||
          name === "decision_raised"
        ) {
          const reason = nonempty(d.reason) ?? nonempty(d.wait) ?? name
          const owner = nonempty(d.owner)
          const dl = finite(d.deadline)
          trec.wait = { reason, owner, deadline: dl, ts: ev.ts, event: name }
          trec.wait_ev = witnessRow(ev)
        } else if (
          name === "ticket_unparked" ||
          name === "approval_wait_ended" ||
          name === "decision_answered" ||
          name === "decision_cleared" ||
          name === "decision_expired"
        ) {
          trec.wait = null
          for (const k of Array.from(waitEdges.keys())) {
            if (k.startsWith(`${tkNode}\0`)) waitEdges.delete(k)
          }
        } else if (name === "start_refused") {
          trec.wait = null
          trec.refused = true
        } else if (name === "merged") {
          for (const k of Array.from(waitEdges.keys())) {
            if (k.endsWith(`\0${tkNode}`)) waitEdges.delete(k)
          }
        }
      }
    }

    let srcNode = ticketKey(ev.repo, ev.ticket)
    if (srcNode === null && ev.repo && ev.pr !== null && prToTicket.has(`${ev.repo}#${ev.pr}`)) {
      srcNode = `${ev.repo}#${prToTicket.get(`${ev.repo}#${ev.pr}`)}`
    }

    if (name === "claim" && validClaimData(ev)) {
      const cid = String(d.claim_id)
      const act = String(d.action)
      const repoL = (ev.repo ?? "").toLowerCase()
      const nodeName = `${ev.repo}#${ev.ticket}`
      if (!nodeReqTs.has(nodeName)) nodeReqTs.set(nodeName, ev.ts)
      if (act === "acquire" || act === "handover") {
        claimOwners.set(cid, nodeName)
        const cfiles = claims.scopePaths(d.files, { allowRoot: true })
        liveClaimFiles.set(cid, [repoL, ev.ticket ?? 0, nodeName, cfiles, ev.ts, ev])
        if (act === "acquire") {
          for (const target of extractWaitTargets(ev, claimOwners)) {
            if (target !== nodeName) {
              const ek = edgeKey(nodeName, target)
              if (!waitEdges.has(ek)) {
                waitEdges.set(ek, { ts: ev.ts, witness: witnessRow(ev), kind: "explicit" })
              }
            }
          }
        }
      } else if (act === "stuck") {
        for (const target of extractWaitTargets(ev, claimOwners)) {
          if (target !== nodeName) {
            const ek = edgeKey(nodeName, target)
            if (!waitEdges.has(ek)) {
              waitEdges.set(ek, { ts: ev.ts, witness: witnessRow(ev), kind: "explicit" })
            }
          }
        }
      } else if (act === "release") {
        liveClaimFiles.delete(cid)
        for (const k of Array.from(waitEdges.keys())) {
          if (k.endsWith(`\0${nodeName}`)) waitEdges.delete(k)
        }
      }
    }

    if (name === "claim_released") {
      const cidRel = nonempty(d.claim_id)
      const relNode = cidRel
        ? (claimOwners.get(cidRel) ?? null)
        : ticketKey(ev.repo, ev.ticket)
      if (cidRel) liveClaimFiles.delete(cidRel)
      if (relNode) {
        for (const k of Array.from(waitEdges.keys())) {
          if (k.endsWith(`\0${relNode}`)) waitEdges.delete(k)
        }
      }
    }

    if (
      srcNode &&
      (name === "place_wait" ||
        name === "start_deferred" ||
        name === "start_refused" ||
        name === "ticket_parked" ||
        name === "approval_wait_started" ||
        name === "observed")
    ) {
      if (!nodeReqTs.has(srcNode)) nodeReqTs.set(srcNode, ev.ts)
      const explicitTargets = extractWaitTargets(ev, claimOwners)
      for (const target of explicitTargets) {
        if (target !== srcNode) {
          const ek = edgeKey(srcNode, target)
          if (!waitEdges.has(ek)) {
            waitEdges.set(ek, { ts: ev.ts, witness: witnessRow(ev), kind: "explicit" })
          }
        }
      }
      const reqFiles = d.files ?? d.scope
      if (
        explicitTargets.length === 0 &&
        ev.repo &&
        Array.isArray(reqFiles) &&
        reqFiles.every((x) => typeof x === "string")
      ) {
        let normReq: ReadonlyArray<string>
        try {
          normReq = claims.scopePaths(reqFiles, { allowRoot: true })
        } catch {
          normReq = []
        }
        const repoL = ev.repo.toLowerCase()
        for (const [cRepoL, , cNode, cFiles] of liveClaimFiles.values()) {
          if (
            cRepoL === repoL &&
            cNode !== srcNode &&
            normReq.some((f1) => cFiles.some((f2) => claims.overlap(f1, f2)))
          ) {
            const ek = edgeKey(srcNode, cNode)
            if (!waitEdges.has(ek)) {
              waitEdges.set(ek, { ts: ev.ts, witness: witnessRow(ev), kind: "claim_overlap" })
            }
          }
        }
      }
    }

    if (name === "observed" && Array.isArray(d.wait_edges)) {
      for (const edgeRaw of d.wait_edges) {
        if (!isRecord(edgeRaw)) continue
        const ef = parseTicketNode(edgeRaw.from, ev.repo)
        const et = parseTicketNode(edgeRaw.to, ev.repo)
        const ets = finite(edgeRaw.ts) ?? ev.ts
        if (ef && et && ef[0] !== et[0]) {
          if (!nodeReqTs.has(ef[0])) nodeReqTs.set(ef[0], ets)
          if (!nodeReqTs.has(et[0])) nodeReqTs.set(et[0], ets)
          const ek = edgeKey(ef[0], et[0])
          if (!waitEdges.has(ek)) {
            waitEdges.set(ek, { ts: ets, witness: witnessRow(ev), kind: "observed" })
          }
        }
      }
    }

    if (
      (name === "wait_cycle_broken" || name === "property_healed") &&
      (name === "wait_cycle_broken" || d.property === "L2")
    ) {
      const yNode =
        nonempty(d.yield_node) ?? nonempty(d.broken_node) ?? nonempty(d.from)
      const kNode = nonempty(d.keep_node) ?? nonempty(d.to)
      if (yNode && kNode) {
        waitEdges.delete(edgeKey(yNode, kNode))
        waitEdges.delete(edgeKey(kNode, yNode))
      } else if (yNode) {
        for (const k of Array.from(waitEdges.keys())) {
          if (k.startsWith(`${yNode}\0`)) waitEdges.delete(k)
        }
      }
    }

    if (
      RUN_START_EVS.has(name) ||
      RUN_END_EVS.has(name) ||
      name === "activity_heartbeat" ||
      name === "gate_queued"
    ) {
      const actKey = resolveActKey(ev, seq)
      if (actKey !== null) {
        for (const [tag, val] of [
          ["a", ev.attempt],
          ["t", ev.thread],
          ["i", ev.item]
        ] as const) {
          const ak = aliasKey(tag, val)
          if (ak !== null) aliasToAct.set(ak, actKey)
        }
        let rec = activities.get(actKey)
        if (!rec) {
          rec = {
            act_key: actKey,
            status: "scheduled",
            repo: ev.repo,
            ticket:
              ev.ticket !== null
                ? ev.ticket
                : ev.repo && ev.pr !== null
                  ? (prToTicket.get(`${ev.repo}#${ev.pr}`) ?? null)
                  : null,
            pr: ev.pr,
            head: ev.head,
            thread: ev.thread,
            attempt: ev.attempt,
            kind: ev.kind,
            started_ts: null,
            last_hb_ts: null,
            hb_count: 0,
            tool_in_progress: false,
            first_hb_timeout_s: null,
            hb_timeout_s: null,
            max_duration_s: null,
            witness: []
          }
          activities.set(actKey, rec)
        }
        if (ev.repo !== null) rec.repo = ev.repo
        if (ev.pr !== null) rec.pr = ev.pr
        if (ev.head !== null) rec.head = ev.head
        if (ev.thread !== null) rec.thread = ev.thread
        if (ev.attempt !== null) rec.attempt = ev.attempt
        if (ev.kind !== null) rec.kind = ev.kind
        if (ev.ticket !== null) {
          rec.ticket = ev.ticket
        } else if (rec.ticket === null && rec.repo && rec.pr !== null) {
          rec.ticket = prToTicket.get(`${rec.repo}#${rec.pr}`) ?? null
        }
        rec.witness.push(witnessRow(ev))
        if (rec.witness.length > 8) rec.witness = rec.witness.slice(-8)

        if (name === "activity_scheduled" || name === "enqueued" || name === "gate_queued") {
          if (rec.status !== "running" && rec.status !== "ended") rec.status = "scheduled"
        } else if (RUN_ACTIVE_EVS.has(name)) {
          rec.status = "running"
          if (rec.started_ts === null) rec.started_ts = ev.ts
          const fhT = finite(d.first_heartbeat_timeout_s)
          if (fhT !== null && fhT > 0) rec.first_hb_timeout_s = fhT
          const hbT = finite(d.heartbeat_timeout_s ?? d.timeout_s)
          if (hbT !== null && hbT > 0) rec.hb_timeout_s = hbT
          const mxT = finite(d.max_duration_s)
          if (mxT !== null && mxT > 0) rec.max_duration_s = mxT
          if ("tool_in_progress" in d) rec.tool_in_progress = Boolean(d.tool_in_progress)
        } else if (name === "activity_heartbeat") {
          rec.last_hb_ts = ev.ts
          rec.hb_count += 1
          if ("tool_in_progress" in d) rec.tool_in_progress = Boolean(d.tool_in_progress)
          const hbT = finite(d.heartbeat_timeout_s ?? d.timeout_s)
          if (hbT !== null && hbT > 0) rec.hb_timeout_s = hbT
        } else if (RUN_END_EVS.has(name)) {
          rec.status = "ended"
        }
      }

      const lkey = logicalActivityKey(ev)
      const aid = attemptId(ev, seq)
      if (lkey !== null && aid !== null) {
        let liveMap = logicalLive.get(lkey)
        if (!liveMap) {
          liveMap = new Map()
          logicalLive.set(lkey, liveMap)
        }
        if (RUN_START_EVS.has(name) || name === "gate_queued") {
          if (!liveMap.has(aid) && liveMap.size >= 1) {
            const firstEntry = liveMap.entries().next().value!
            const otherAid = firstEntry[0]
            const otherEv = firstEntry[1]
            const loAid = aid < otherAid ? aid : otherAid
            const hiAid = aid < otherAid ? otherAid : aid
            const s3Key = `${lkey}\0${loAid}\0${hiAid}`
            if (!s3Recorded.has(s3Key)) {
              s3Recorded.add(s3Key)
              const wRows = [witnessRow(otherEv), witnessRow(ev)]
              const sig = `concurrent_attempts:${ev.kind || "activity"}`
              violations.push(
                makeViolation(ev.ts, "S3", lkey, sig, wRows, {
                  repo: ev.repo,
                  ticket: ev.ticket,
                  pr: ev.pr,
                  head: ev.head,
                  extra: { attempts: [otherAid, aid].sort(cmpStr) }
                })
              )
              addFixTicket(ev.ts, "S3", lkey, sig, wRows, {
                repo: ev.repo,
                ticket: ev.ticket,
                pr: ev.pr,
                head: ev.head
              })
            }
          }
          liveMap.set(aid, ev)
        } else if (RUN_END_EVS.has(name)) {
          liveMap.delete(aid)
        }
      }
    }

    if (name === "property_healed" && d.property === "L3") {
      const subj = nonempty(d.subject)
      if (subj && activities.has(subj)) {
        activities.get(subj)!.status = "ended"
      }
    }

    if (RUN_START_EVS.has(name) || name === "resend") {
      const reqId = externalReqId(ev)
      if (reqId !== null) {
        const attIdent = attemptIdentity(ev)
        const recR = reqIdRecords.get(reqId)
        if (!recR) {
          reqIdRecords.set(reqId, {
            att_ident: attIdent,
            thread: ev.thread,
            ended: false,
            events: [ev]
          })
        } else {
          recR.events.push(ev)
          const diffAttempt =
            attIdent !== null && recR.att_ident !== null && attIdent !== recR.att_ident
          const diffThread =
            ev.thread !== null && recR.thread !== null && ev.thread !== recR.thread
          const reusedAfterEnd = recR.ended && RUN_START_EVS.has(name)
          if ((diffAttempt || diffThread || reusedAfterEnd) && !s4Recorded.has(reqId)) {
            s4Recorded.add(reqId)
            const wRows = recR.events.slice(-4).map(witnessRow)
            const sig = "request_id_reuse"
            violations.push(
              makeViolation(ev.ts, "S4", reqId, sig, wRows, {
                repo: ev.repo,
                ticket: ev.ticket,
                pr: ev.pr,
                head: ev.head
              })
            )
            addFixTicket(ev.ts, "S4", reqId, sig, wRows, {
              repo: ev.repo,
              ticket: ev.ticket,
              pr: ev.pr,
              head: ev.head
            })
          }
        }
      }
    } else if (RUN_END_EVS.has(name) || name === "worker_timeout") {
      const reqId = externalReqId(ev)
      if (reqId !== null && reqIdRecords.has(reqId)) {
        const recR = reqIdRecords.get(reqId)!
        recR.ended = true
        recR.events.push(ev)
      }
    }

    if (name === "launched" || name === "attempt_started" || name === "activity_started") {
      if (ev.thread && nonempty(ev.model)) {
        threadModels.set(ev.thread, String(ev.model))
      }
      if (ev.thread && (d.base || d.base_sha)) {
        threadBases.set(ev.thread, [nonempty(d.base), nonempty(d.base_sha)])
      }
      if (
        ev.repo &&
        ev.pr !== null &&
        (ev.kind === "build" || ev.kind === "fix" || ev.kind === "continue")
      ) {
        if (ev.thread) {
          const pk = `${ev.repo}#${ev.pr}`
          let s = prBuilderThreads.get(pk)
          if (!s) {
            s = new Set()
            prBuilderThreads.set(pk, s)
          }
          s.add(ev.thread)
        }
        if (ev.head && nonempty(ev.model)) {
          const phk = `${ev.repo}#${ev.pr}#${ev.head}`
          let s = prHeadBuilderModels.get(phk)
          if (!s) {
            s = new Set()
            prHeadBuilderModels.set(phk, s)
          }
          s.add(String(ev.model))
        }
      }
    }

    if (name === "proof_run" && ev.repo && ev.pr !== null && ev.head) {
      const zeroPr =
        finite(d.matched_cases) === 0.0 ||
        finite(d.witness_count) === 0.0 ||
        finite(d.cases) === 0.0 ||
        (Array.isArray(d.witnesses) && d.witnesses.length === 0) ||
        String(d.status ?? d.verdict ?? "").toUpperCase() === "UNVERIFIED"
      if (zeroPr) prProofZero.set(`${ev.repo}#${ev.pr}#${ev.head}`, true)
      if (String(d.verdict ?? d.outcome ?? "").toUpperCase() === "PASS" && zeroPr) {
        const subj = `${ev.repo}#${ev.pr}@${ev.head}`
        const wRows = [witnessRow(ev)]
        violations.push(
          makeViolation(ev.ts, "S5", subj, "zero_witness_proof_run", wRows, {
            repo: ev.repo,
            ticket: ev.ticket,
            pr: ev.pr,
            head: ev.head
          })
        )
        addFixTicket(ev.ts, "S5", subj, "zero_witness_proof_run", wRows, {
          repo: ev.repo,
          ticket: ev.ticket,
          pr: ev.pr,
          head: ev.head
        })
      }
    }

    if (
      (name === "gate" || name === "gate_verdict" || name === "review") &&
      ev.kind !== "prereview" &&
      ev.repo &&
      ev.pr !== null &&
      ev.head
    ) {
      let reply: string | null = null
      for (const f of ["reply", "text", "lines"] as const) {
        if (typeof d[f] === "string") {
          reply = d[f] as string
          break
        }
      }
      const decl = d.verdict
      const declU = typeof decl === "string" ? decl.toUpperCase() : null
      const parsed = reply !== null ? gate.parseReply(reply, ev.head) : null
      const out = parsed === "CONFLICT" ? "SPLIT" : (parsed ?? declU)
      if (out === "PASS" || out === "FAIL" || out === "SPLIT") {
        if (out === "PASS") {
          const [isZw, zwSig] = isZeroWitnessPass(
            ev,
            reply,
            prProofZero.get(`${ev.repo}#${ev.pr}#${ev.head}`) ?? false
          )
          if (isZw) {
            const subj = `${ev.repo}#${ev.pr}@${ev.head}`
            const wRows = [witnessRow(ev)]
            violations.push(
              makeViolation(ev.ts, "S5", subj, zwSig, wRows, {
                repo: ev.repo,
                ticket: ev.ticket,
                pr: ev.pr,
                head: ev.head
              })
            )
            addFixTicket(ev.ts, "S5", subj, zwSig, wRows, {
              repo: ev.repo,
              ticket: ev.ticket,
              pr: ev.pr,
              head: ev.head
            })
          }
        }

        const evBt = new Set(prBuilderThreads.get(`${ev.repo}#${ev.pr}`))
        if (nonempty(d.builder_thread)) evBt.add(String(d.builder_thread))
        const evBm = new Set(prHeadBuilderModels.get(`${ev.repo}#${ev.pr}#${ev.head}`))
        if (nonempty(d.builder_model)) evBm.add(String(d.builder_model))
        if (Array.isArray(d.builder_models)) {
          for (const m of d.builder_models) {
            if (nonempty(m)) evBm.add(String(m))
          }
        }

        const rvs = new Set<string>()
        for (const m of [
          d.reviewer_model,
          ev.model,
          ev.thread ? threadModels.get(ev.thread) : undefined
        ]) {
          if (nonempty(m)) {
            const v = gate.vendorOf(m)
            if (v !== null) rvs.add(v)
          }
        }
        const bvs = new Set<string>()
        for (const m of evBm) {
          const v = gate.vendorOf(m)
          if (v !== null) bvs.add(v)
        }

        let rejReason: string | null = null
        if (ev.thread && evBt.has(ev.thread)) {
          rejReason = "same_thread"
        } else if (Array.from(rvs).some((v) => bvs.has(v))) {
          rejReason = "same_vendor"
        } else if (out === "PASS" && bvs.size > 0 && rvs.size === 0) {
          rejReason = "unknown_reviewer_vendor"
        }

        const keyV = `${ev.repo}#${ev.pr}#${ev.head}`
        let recV = prHeadVerdicts.get(keyV)
        if (!recV) {
          recV = { outs: [], rejected: [], events: [] }
          prHeadVerdicts.set(keyV, recV)
        }
        recV.events.push(ev)
        if (rejReason !== null) {
          recV.rejected.push(rejReason)
        } else if (reply === null && out === "PASS") {
          recV.outs.push("PASS_NO_REPLY")
        } else {
          recV.outs.push(out)
        }

        const gLkey = logicalActivityKey(ev)
        const gAid = attemptId(ev, seq)
        if (gLkey && gAid && logicalLive.has(gLkey)) {
          logicalLive.get(gLkey)!.delete(gAid)
        }
        const gAct = resolveActKey(ev, seq)
        if (gAct && activities.has(gAct)) {
          const actRec = activities.get(gAct)!
          if (actRec.kind === null || actRec.kind === "gate" || actRec.kind === "review") {
            actRec.status = "ended"
          }
        }
      }
    }

    if (MERGED_EVENTS.has(name) && ev.repo && ev.pr !== null) {
      const mTk =
        ev.ticket !== null ? ev.ticket : (prToTicket.get(`${ev.repo}#${ev.pr}`) ?? null)
      if (!ev.head) {
        const subj = `${ev.repo}#${ev.pr}`
        const wRows = [witnessRow(ev)]
        violations.push(
          makeViolation(ev.ts, "S1", subj, "merged_missing_head", wRows, {
            repo: ev.repo,
            ticket: mTk,
            pr: ev.pr
          })
        )
        addFixTicket(ev.ts, "S1", subj, "merged_missing_head", wRows, {
          repo: ev.repo,
          ticket: mTk,
          pr: ev.pr
        })
      } else {
        const subj = `${ev.repo}#${ev.pr}@${ev.head}`
        const recV = prHeadVerdicts.get(`${ev.repo}#${ev.pr}#${ev.head}`)
        const outs = recV ? recV.outs : []
        const rejs = recV ? recV.rejected : []
        const wRows = [
          ...(recV ? recV.events.slice(-3).map(witnessRow) : []),
          witnessRow(ev)
        ]
        let s1Sig: string | null = null
        if (
          String(d.verdict ?? "").toUpperCase() === "FAIL" ||
          outs.includes("FAIL") ||
          outs.includes("SPLIT")
        ) {
          s1Sig = "merged_with_fail_or_split"
        } else if (!outs.includes("PASS")) {
          if (rejs.length > 0) {
            s1Sig = "non_independent_reviewer"
          } else if (outs.includes("PASS_NO_REPLY")) {
            s1Sig = "unverified_gate_reply"
          } else {
            let hasOtherHeadPass = false
            for (const [k, v] of prHeadVerdicts.entries()) {
              const parts = rsplit1(k, "#")
              const repoPr = parts[0]
              const h = parts[1]
              if (repoPr === `${ev.repo}#${ev.pr}` && h !== ev.head && v.outs.includes("PASS")) {
                hasOtherHeadPass = true
                break
              }
            }
            s1Sig = hasOtherHeadPass ? "merged_unreviewed_head" : "merged_without_gate_pass"
          }
        }
        if (s1Sig !== null) {
          violations.push(
            makeViolation(ev.ts, "S1", subj, s1Sig, wRows, {
              repo: ev.repo,
              ticket: mTk,
              pr: ev.pr,
              head: ev.head
            })
          )
          addFixTicket(ev.ts, "S1", subj, s1Sig, wRows, {
            repo: ev.repo,
            ticket: mTk,
            pr: ev.pr,
            head: ev.head
          })
        }
      }
    }

    if (BOARD_RAISE_EVS.has(name)) {
      let subj: string
      let rawCat: unknown
      let titleVal: string | null
      let reopen: boolean
      if (name === "board_cli") {
        if (d.verb !== "raise") continue
        const cd: UnknownRecord = isRecord(d.card) ? d.card : {}
        if (String(cd.kind ?? "").toLowerCase() === "info") continue
        subj = nonempty(d.id) ?? nonempty(ev.item) ?? `board_cli:${seq}`
        rawCat = cd.category ?? ev.kind
        titleVal = nonempty(cd.title)
        reopen = Boolean(cd.reopen)
      } else if (name === "alarm_raised") {
        subj = nonempty(d.alarm) ?? nonempty(ev.item) ?? `alarm:${seq}`
        rawCat = d.category ?? ev.kind
        titleVal = nonempty(d.title) ?? nonempty(d.why) ?? subj
        reopen = Boolean(d.reopen)
      } else {
        subj = nonempty(d.subject) ?? nonempty(ev.item) ?? `decision:${seq}`
        rawCat = d.category ?? ev.kind
        titleVal = nonempty(d.title) ?? nonempty(d.summary)
        reopen = Boolean(d.reopen)
      }

      const norm = normCat(rawCat)
      const wRows = [witnessRow(ev)]
      if (norm === null || !IRREVERSIBLE_CATEGORIES.has(norm)) {
        const sig =
          name === "alarm_raised" ? "non_irreversible_alarm" : "non_irreversible_board_row"
        violations.push(
          makeViolation(ev.ts, "S6", subj, sig, wRows, {
            repo: ev.repo,
            ticket: ev.ticket,
            pr: ev.pr,
            head: ev.head
          })
        )
        addFixTicket(ev.ts, "S6", subj, sig, wRows, {
          repo: ev.repo,
          ticket: ev.ticket,
          pr: ev.pr,
          head: ev.head
        })
      } else if (name === "decision_raised" && titleVal === null) {
        const sig = "missing_card_summary"
        violations.push(
          makeViolation(ev.ts, "S6", subj, sig, wRows, {
            repo: ev.repo,
            ticket: ev.ticket,
            pr: ev.pr,
            head: ev.head
          })
        )
        addFixTicket(ev.ts, "S6", subj, sig, wRows, {
          repo: ev.repo,
          ticket: ev.ticket,
          pr: ev.pr,
          head: ev.head
        })
      }

      let prevRaises = boardRaises.get(subj)
      if (!prevRaises) {
        prevRaises = []
        boardRaises.set(subj, prevRaises)
      }
      if (prevRaises.length > 0 && !(reopen && boardResolved.get(subj) === true)) {
        const dupW = [witnessRow(prevRaises[prevRaises.length - 1]!), witnessRow(ev)]
        const sig = "raised_multiple_times"
        violations.push(
          makeViolation(ev.ts, "S6", subj, sig, dupW, {
            repo: ev.repo,
            ticket: ev.ticket,
            pr: ev.pr,
            head: ev.head
          })
        )
        addFixTicket(ev.ts, "S6", subj, sig, dupW, {
          repo: ev.repo,
          ticket: ev.ticket,
          pr: ev.pr,
          head: ev.head
        })
      }
      prevRaises.push(ev)
      boardResolved.set(subj, false)
    } else if (BOARD_CLOSE_EVS.has(name)) {
      const subj =
        nonempty(d.subject) ??
        nonempty(d.alarm) ??
        nonempty(d.wait_id) ??
        nonempty(ev.item)
      if (subj) boardResolved.set(subj, true)
    }
  }

  // L3
  const liveTicketsFromActs = new Set<string>()
  for (const actKey of Array.from(activities.keys()).sort(cmpStr)) {
    const rec = activities.get(actKey)!
    if (
      (rec.status === "scheduled" ||
        rec.status === "queued" ||
        rec.status === "placed" ||
        rec.status === "running") &&
      rec.repo &&
      rec.ticket !== null
    ) {
      liveTicketsFromActs.add(`${rec.repo}#${rec.ticket}`)
    }
    if (rec.status !== "running" || rec.started_ts === null) continue
    const startedTs = rec.started_ts
    let lim: number
    let silence: number
    let l3Sig: string
    if (rec.hb_count === 0) {
      lim = Number(rec.first_hb_timeout_s || FIRST_HEARTBEAT_TIMEOUT_S)
      silence = effNow - startedTs
      l3Sig = "missing_first_heartbeat"
    } else {
      const lastHb = rec.last_hb_ts as number
      const defaultSil = rec.tool_in_progress ? TOOL_HEARTBEAT_SILENCE_S : HEARTBEAT_SILENCE_S
      lim = Number(rec.hb_timeout_s || defaultSil)
      silence = effNow - lastHb
      l3Sig = rec.tool_in_progress ? "tool_heartbeat_timeout" : "heartbeat_timeout"
    }
    const maxDur = Number(rec.max_duration_s || START_TO_CLOSE_TIMEOUT_S)
    const age = effNow - startedTs
    if (silence > lim || age > maxDur) {
      if (silence <= lim && age > maxDur) {
        l3Sig = "start_to_close_timeout"
        lim = maxDur
        silence = age
      }
      violations.push(
        makeViolation(effNow, "L3", actKey, l3Sig, rec.witness, {
          repo: rec.repo,
          ticket: rec.ticket,
          pr: rec.pr,
          head: rec.head,
          extra: {
            silence_s: round3(silence),
            timeout_s: lim,
            age_s: round3(age)
          }
        })
      )
      heals.push(
        makeHeal(effNow, "L3", actKey, "reap_activity", l3Sig, {
          repo: rec.repo,
          ticket: rec.ticket,
          pr: rec.pr,
          head: rec.head,
          thread: rec.thread,
          attempt: rec.attempt,
          extra: {
            silence_s: round3(silence),
            timeout_s: lim
          }
        })
      )
    }
  }

  // L1
  const sortedTicketKeys = Array.from(tickets.keys()).sort((a, b) => {
    const ta = tickets.get(a)!
    const tb = tickets.get(b)!
    return cmpStr(ta.repo, tb.repo) || ta.ticket - tb.ticket
  })
  for (const tkKey of sortedTicketKeys) {
    const trec = tickets.get(tkKey)!
    if (trec.stage === "closed" || trec.stage === "abandoned") continue
    if (liveTicketsFromActs.has(tkKey)) continue
    const wait = trec.wait
    let l1Sig: string | null = null
    if (wait === null) {
      l1Sig = trec.refused ? "refused_without_wait" : "no_activity_or_wait"
    } else {
      const hasOwner = Boolean(nonempty(wait.owner))
      const dl = finite(wait.deadline)
      if (!hasOwner || dl === null) {
        l1Sig = "wait_missing_owner_or_deadline"
      } else if (dl <= effNow) {
        l1Sig = "wait_deadline_expired"
      }
    }
    if (l1Sig !== null) {
      const subj = `${trec.repo}#${trec.ticket}`
      violations.push(
        makeViolation(effNow, "L1", subj, l1Sig, trec.events.slice(-6), {
          repo: trec.repo,
          ticket: trec.ticket,
          extra: { age_s: round3(Math.max(0.0, effNow - trec.last_ts)) }
        })
      )
      heals.push(
        makeHeal(effNow, "L1", subj, "reschedule", l1Sig, {
          repo: trec.repo,
          ticket: trec.ticket
        })
      )
    }
  }

  // L2
  for (const cycEdges of findElementaryCycles(waitEdges)) {
    let formedTs = -Infinity
    for (const [s, d] of cycEdges) {
      const w = waitEdges.get(edgeKey(s, d))!
      if (w.ts > formedTs) formedTs = w.ts
    }
    const age = effNow - formedTs
    if (age <= WAIT_CYCLE_MAX_AGE_S) continue
    const cycNodes = cycEdges.map((e) => e[0])
    const scored = cycNodes.map((n) => [
      nodeToRequest(n, nodeReqTs.get(n) ?? formedTs),
      n
    ] as const)
    scored.sort((a, b) => cmpNodeSortKey(a[0][2], b[0][2]))
    const [winInfo, winNode] = scored[0]!
    const [loseInfo, loseNode] = scored[scored.length - 1]!
    const subj = [...cycNodes, cycNodes[0]!].join("->")
    const witness = cycEdges.map(([s, d]) => waitEdges.get(edgeKey(s, d))!.witness)
    const winTk = winInfo[1] !== null ? [...claims.tieKey(winInfo[1])] : [winNode]
    const loseTk = loseInfo[1] !== null ? [...claims.tieKey(loseInfo[1])] : [loseNode]
    const parsedLose = parseTicketNode(loseNode)
    violations.push(
      makeViolation(effNow, "L2", subj, "wait_cycle", witness, {
        repo: parsedLose ? parsedLose[1] : null,
        ticket: parsedLose ? parsedLose[2] : null,
        extra: { nodes: cycNodes, age_s: round3(age) }
      })
    )
    heals.push(
      makeHeal(effNow, "L2", subj, "break_cycle", "wait_cycle", {
        repo: parsedLose ? parsedLose[1] : null,
        ticket: parsedLose ? parsedLose[2] : null,
        extra: {
          keep_node: winNode,
          yield_node: loseNode,
          keep_tie_key: winTk,
          yield_tie_key: loseTk,
          age_s: round3(age)
        }
      })
    )
  }

  // S2
  const cstate = claims.reduce(filtered, { now: effNow })
  const liveList: Array<claims.Claim> = [...cstate.live]
  const seenCids = new Set(liveList.map((c) => c.claim_id))
  for (const cid of Array.from(liveClaimFiles.keys()).sort(cmpStr)) {
    if (seenCids.has(cid)) continue
    const [repoL, tk, , cfiles, acqTs, cev] = liveClaimFiles.get(cid)!
    const exp = finite(cev.data.expires_at) ?? 0.0
    if (exp > effNow) {
      liveList.push({
        claim_id: cid,
        repo: repoL,
        ticket: tk,
        owner: String(cev.data.owner ?? ""),
        files: cfiles,
        expires_at: exp,
        acquired_at: acqTs,
        thread: typeof cev.data.thread === "string" ? cev.data.thread : null,
        pr: posInt(cev.data.pr),
        stale_reason: null
      })
    }
  }
  liveList.sort(
    (a, b) => cmpStr(a.repo, b.repo) || a.ticket - b.ticket || cmpStr(a.claim_id, b.claim_id)
  )
  for (let idxA = 0; idxA < liveList.length; idxA += 1) {
    const ca = liveList[idxA]!
    for (let idxB = idxA + 1; idxB < liveList.length; idxB += 1) {
      const cb = liveList[idxB]!
      if (ca.repo !== cb.repo) continue
      const ovFiles: Array<string> = []
      for (const fa of ca.files) {
        for (const fb of cb.files) {
          if (claims.overlap(fa, fb)) ovFiles.push(fa)
        }
      }
      if (ovFiles.length > 0) {
        const subj = `${ca.repo}:${ca.claim_id}<>${cb.claim_id}`
        const wRows: Array<UnknownRecord> = [
          {
            claim_id: ca.claim_id,
            repo: ca.repo,
            ticket: ca.ticket,
            owner: ca.owner,
            files: [...ca.files]
          },
          {
            claim_id: cb.claim_id,
            repo: cb.repo,
            ticket: cb.ticket,
            owner: cb.owner,
            files: [...cb.files]
          }
        ]
        const sig = `overlapping_live_claims:${ca.repo}`
        violations.push(
          makeViolation(effNow, "S2", subj, sig, wRows, {
            repo: ca.repo,
            ticket: ca.ticket,
            extra: { overlap_files: Array.from(new Set(ovFiles)).sort(cmpStr) }
          })
        )
        addFixTicket(effNow, "S2", subj, sig, wRows, {
          repo: ca.repo,
          ticket: ca.ticket
        })
      }
    }
  }

  const dedupFixTickets = fixTickets.filter((ft) => {
    const fd = isRecord(ft.data) ? ft.data : {}
    const k = `${String(fd.property ?? "")}\0${String(fd.signature ?? "")}`
    return !openFixTickets.has(k)
  })

  return {
    violations,
    heals,
    fix_tickets: dedupFixTickets,
    now: effNow,
    unknown: unk
  }
}

export const checkEffect = (
  stream: unknown,
  opts?: { readonly now?: number | null }
): Effect.Effect<PropsResult> => Effect.sync(() => check(stream, opts))
