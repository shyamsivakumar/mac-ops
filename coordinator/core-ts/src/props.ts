import { Effect } from "effect"
import * as claims from "./claims"
import { JOURNAL_SCHEMA_VERSION } from "./events.generated"
import * as gate from "./gate"
import * as journalViews from "./journal_views"
import { MERGED_EVENTS, type CoercedEvent } from "./journal_views"
import * as land from "./land"
import * as reap from "./reap"
import { asFinite, asPosInt, cmpStr, hasOwn, isRecord, isSeq, round3, rsplit1, type UnknownRecord } from "./util"

export const FIRST_HEARTBEAT_TIMEOUT_S = 120.0, HEARTBEAT_SILENCE_S = reap.MODEL_SILENCE_SECONDS, TOOL_HEARTBEAT_SILENCE_S = reap.TOOL_SILENCE_SECONDS, START_TO_CLOSE_TIMEOUT_S = reap.BACKSTOP_SECONDS, WAIT_CYCLE_MAX_AGE_S = 300.0
export const IRREVERSIBLE_CATEGORIES: ReadonlySet<string> = new Set(["secrets", "secret", "money", "spend", "deploy", "deploys", "key_rotation", "deletions", "delete_data", "ascend", "ascend_merge", "production", "merge_hold", "round_cap", "partial_ticket", "close_failed", "promote_click", "permissions", "merge_authority", "deny_rules", "force_push", "approval"])
const CAT_ALIASES: Readonly<Record<string, string>> = { merge_holds: "merge_hold", deleting_data: "delete_data", deletion: "deletions", permission: "permissions", deny_rule: "deny_rules", "key-rotation": "key_rotation", "ascend-merge": "ascend_merge" }
const ATTEMPT_BASE_RE = /^(.+):a([0-9]+)$/, TICKET_STR_RE = /^(?:ticket:)?([A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+)#([0-9]+)(?::.*)?$/
const ZERO_WITNESS_WORDS_RE = /\b(?:unverified|0\s+matched\s+cases?|0\s+replayed\s+records?|0\s+tests?\s+(?:executed|ran)|0\s+witness(?:es)?|zero[- ]witness(?:es)?|empty\s+sample)\b/i
const RUN_START_EVS = new Set(["activity_scheduled", "activity_started", "enqueued", "attempt_started", "launched"])
const RUN_ACTIVE_EVS = new Set(["activity_started", "attempt_started", "launched"])
const RUN_END_EVS = new Set(["activity_ended", "attempt_ended", "job_ended", "thread_ended", "thread_archived", "dropped", "launch_failed", "run_reaped"])
const CLOSED_TICKET_EVS = new Set(["ticket_closed", "issue_already_closed", "ticket_abandoned"])
const BOARD_RAISE_EVS = new Set(["alarm_raised", "decision_raised", "decision_shown", "board_cli"])
const BOARD_CLOSE_EVS = new Set(["decision", "decision_answered", "decision_cleared", "decision_expired", "decision_queue_cleared", "alarm_withdrawn", "approval_wait_ended"])
const TICKET_EVENTS = new Set(["ticket_opened", "ticket_started", "ticket_closed", "ticket_abandoned", "ticket_stage", "issue_already_closed", "start_deferred", "start_refused", "assigned", "recut", "merged", "merged_outside_lane", "partial_merged", "attempt_ended", "card_stopped", "close_failed"])
const CLAIM_ACTIONS = new Set(["acquire", "handover", "stuck", "release"]), PROP_NAMES = ["L1", "L2", "L3", "S1", "S2", "S3", "S4", "S5", "S6"] as const

export interface PropsResult { readonly violations: ReadonlyArray<UnknownRecord>; readonly heals: ReadonlyArray<UnknownRecord>; readonly fix_tickets: ReadonlyArray<UnknownRecord>; readonly now: number; readonly unknown: ReadonlyArray<UnknownRecord> }
export const propsOk = (res: PropsResult): boolean => res.violations.length === 0
export const propsEvents = (res: PropsResult): ReadonlyArray<UnknownRecord> => [...res.violations, ...res.heals, ...res.fix_tickets]
export function propsCounts(res: PropsResult): Record<string, number> {
  const out: Record<string, number> = Object.fromEntries(PROP_NAMES.map((p) => [p, 0]))
  for (const v of res.violations) { const p = isRecord(v.data) ? String(v.data.property ?? "") : ""; if (p in out) out[p] = (out[p] ?? 0) + 1 }
  return out
}
export const propsByProperty = (res: PropsResult, prop: string): ReadonlyArray<UnknownRecord> => res.violations.filter((v) => isRecord(v.data) && v.data.property === prop)
export const propsToDict = (res: PropsResult): UnknownRecord => ({ ok: propsOk(res), now: res.now, counts: propsCounts(res), violations: [...res.violations], heals: [...res.heals], fix_tickets: [...res.fix_tickets], unknown_count: res.unknown.length })
export const nonempty = (val: unknown): string | null => (typeof val === "string" && val.trim().length > 0 ? val.trim() : null)
export function normCat(raw: unknown): string | null { const s = nonempty(raw); if (!s) return null; const n = s.toLowerCase().replace(/[\s-]+/g, "_"); return CAT_ALIASES[n] ?? n }
const ticketKey = (repo: string | null, ticket: number | null): string | null => (repo && ticket !== null ? `${repo}#${ticket}` : null)

function parseTicketNode(raw: unknown, defaultRepo: string | null = null): readonly [string, string, number] | null {
  if (typeof raw === "number" && Number.isInteger(raw) && raw > 0 && defaultRepo) return [`${defaultRepo}#${raw}`, defaultRepo, raw]
  const s = nonempty(raw); if (!s) return null
  const m = TICKET_STR_RE.exec(s); if (m?.[1] && m[2]) { const n = Number.parseInt(m[2], 10); return [`${m[1]}#${n}`, m[1], n] }
  if (s.startsWith("#") && /^[0-9]+$/.test(s.slice(1)) && defaultRepo) { const n = Number.parseInt(s.slice(1), 10); if (n > 0) return [`${defaultRepo}#${n}`, defaultRepo, n] }
  return null
}
const stageFromLabels = (labels: unknown): string => Array.isArray(labels) ? (labels.find((l): l is string => typeof l === "string" && l.startsWith("stage:"))?.slice(6) || "todo") : "todo"
const validClaimData = (ev: CoercedEvent): boolean => {
  const d = ev.data, exp = asFinite(d.expires_at)
  return Boolean(ev.repo && ev.ticket !== null && typeof d.claim_id === "string" && d.claim_id && typeof d.action === "string" && CLAIM_ACTIONS.has(d.action) && typeof d.owner === "string" && Array.isArray(d.files) && d.files.every((p) => typeof p === "string") && exp !== null && exp > 0 && (!hasOwn(d, "hint") || (typeof d.hint === "string" && typeof d.reason === "string")))
}
const witnessRow = (ev: CoercedEvent): UnknownRecord => ({
  ts: ev.ts, event: ev.event, ...(ev.repo !== null ? { repo: ev.repo } : {}), ...(ev.ticket !== null ? { ticket: ev.ticket } : {}),
  ...(ev.pr !== null ? { pr: ev.pr } : {}), ...(ev.head !== null ? { head: ev.head } : {}), ...(ev.thread !== null ? { thread: ev.thread } : {}),
  ...(ev.attempt !== null ? { attempt: ev.attempt } : {}), ...(Object.keys(ev.data).length > 0 ? { data: { ...ev.data } } : {})
})
const makeViolation = (ts: number, prop: string, subject: string, signature: string, witness: ReadonlyArray<UnknownRecord>, opts?: { repo?: string | null; ticket?: number | null; pr?: number | null; head?: string | null; extra?: UnknownRecord }): UnknownRecord => ({
  v: JOURNAL_SCHEMA_VERSION, ts, event: "property_violated", actor: "props", repo: opts?.repo ?? null, ticket: opts?.ticket ?? null, pr: opts?.pr ?? null, head: opts?.head ?? null,
  data: { property: prop, subject, signature, witness: [...witness], ...(opts?.extra ?? {}) }
})
const makeHeal = (ts: number, prop: string, subject: string, action: string, signature: string, opts?: { repo?: string | null; ticket?: number | null; pr?: number | null; head?: string | null; thread?: string | null; attempt?: unknown; extra?: UnknownRecord }): UnknownRecord => ({
  v: JOURNAL_SCHEMA_VERSION, ts, event: "property_healed", actor: "props", repo: opts?.repo ?? null, ticket: opts?.ticket ?? null, pr: opts?.pr ?? null, head: opts?.head ?? null, thread: opts?.thread ?? null, attempt: opts?.attempt ?? null,
  data: { property: prop, subject, action, signature, ...(opts?.extra ?? {}) }
})
const makeFixTicket = (ts: number, prop: string, subject: string, signature: string, witness: ReadonlyArray<UnknownRecord>, opts?: { repo?: string | null; ticket?: number | null; pr?: number | null; head?: string | null }): UnknownRecord => ({
  v: JOURNAL_SCHEMA_VERSION, ts, event: "fix_ticket_opened", actor: "props", repo: opts?.repo || "shyamsivakumar/mac-ops",
  ticket: asPosInt(opts?.ticket) ?? asPosInt(opts?.pr) ?? 1, pr: opts?.pr ?? null, head: opts?.head ?? null,
  data: { property: prop, subject, signature, title: `[${prop}] ${signature}: ${subject}`, scenario: [...witness] }
})

export function normalizeStream(stream: unknown): readonly [Array<CoercedEvent>, Array<UnknownRecord>, number] {
  const unk: Array<UnknownRecord> = [], items: Array<unknown> = isRecord(stream) && Array.isArray(stream.events) ? [...stream.events] : (Array.isArray(stream) || isSeq(stream)) ? Array.from(stream as Iterable<unknown>) : []
  if (isRecord(stream) && Array.isArray(stream.unknown)) unk.push(...(stream.unknown as Array<UnknownRecord>))
  let events: Array<CoercedEvent> = []
  if (items.length > 0 && items.every((r) => typeof r === "string" || r instanceof Uint8Array)) {
    const parsed = journalViews.parse(items as Array<string | Uint8Array>); unk.push(...(parsed.unknown as unknown as Array<UnknownRecord>)); events = [...parsed.events]
  } else {
    items.forEach((raw, idx) => {
      if (typeof raw === "string" || raw instanceof Uint8Array) { const p = journalViews.parse([raw], { source: `item:${idx}` }); unk.push(...(p.unknown as unknown as Array<UnknownRecord>)); events.push(...p.events) }
      else { const [ev, issue] = journalViews.coerceEvent(raw, null, idx); if (issue || !ev) { if (issue) unk.push(issue as unknown as UnknownRecord) } else events.push(ev) }
    })
  }
  return [events, unk, events.reduce((m, e) => Math.max(m, e.ts), 0.0)]
}

const logicalActivityKey = (ev: CoercedEvent): string | null => {
  const act = nonempty(ev.data.activity) ?? nonempty(ev.data.activity_id); if (act) return act
  if (typeof ev.attempt === "string" && ev.attempt.trim()) { const s = ev.attempt.trim(); return ATTEMPT_BASE_RE.exec(s)?.[1] ?? s }
  return ev.repo && ev.pr !== null && ev.head ? `${ev.kind || "run"}:${ev.repo}#${ev.pr}:${ev.head.slice(0, 7)}` : ev.repo && ev.ticket !== null ? `${ev.kind || "build"}:${ev.repo}#${ev.ticket}` : null
}
const attemptId = (ev: CoercedEvent, seq: number): string | null =>
  typeof ev.attempt === "string" && ev.attempt.trim() ? ev.attempt.trim()
    : typeof ev.attempt === "number" && Number.isInteger(ev.attempt) && ev.repo && ev.ticket !== null ? `ticket:${ev.repo}#${ev.ticket}:a${ev.attempt}`
    : ev.thread ? `thread:${ev.thread}` : ev.item != null && ev.item !== "" ? `item:${ev.item}` : ev.repo && ev.ticket !== null ? `${ev.kind || "run"}:${ev.repo}#${ev.ticket}:seq${seq}` : null
const externalReqId = (ev: CoercedEvent): string | null =>
  (["clientRequestId", "request_id", "external_id", "request"] as const).map((k) => nonempty(ev.data[k])).find((v) => v !== null) ?? (typeof ev.attempt === "string" && ev.attempt.trim() ? ev.attempt.trim() : null)
const attemptIdentity = (ev: CoercedEvent): string | null =>
  typeof ev.data.attempt_num === "number" && Number.isInteger(ev.data.attempt_num) ? `num:${ev.data.attempt_num}`
    : typeof ev.attempt === "string" && ev.attempt.trim() ? `att:${ev.attempt.trim()}`
    : typeof ev.attempt === "number" && Number.isInteger(ev.attempt) ? `num:${ev.attempt}` : ev.item != null && ev.item !== "" ? `item:${ev.item}` : null

function extractWaitTargets(ev: CoercedEvent, claimOwners: Map<string, string>): Array<string> {
  const rawTargets: Array<unknown> = []
  for (const fld of ["waiting_on", "blocked_by", "depends_on", "wait_on", "holder", "holders", "claim_holders"] as const) {
    const val = ev.data[fld]; if (val != null) { if (Array.isArray(val)) rawTargets.push(...val); else rawTargets.push(val) }
  }
  return rawTargets.flatMap((it) => {
    if (typeof it === "string" && claimOwners.has(it)) return [claimOwners.get(it)!]
    const p = parseTicketNode(it, ev.repo); if (p) return [p[0]]
    return typeof it === "string" && it.trim() ? [it.trim()] : []
  })
}

interface WaitEdge { ts: number; witness: UnknownRecord; kind: string }
function findElementaryCycles(edges: Map<string, WaitEdge>): Array<Array<readonly [string, string]>> {
  const adj = new Map<string, Array<string>>(), nodes = new Set<string>()
  const pairs = Array.from(edges.keys()).sort(cmpStr).map((k) => { const i = k.indexOf("\0"); return [k.slice(0, i), k.slice(i + 1)] as const }).sort((a, b) => cmpStr(a[0], b[0]) || cmpStr(a[1], b[1]))
  for (const [src, dst] of pairs) if (src !== dst) { const l = adj.get(src) ?? []; l.push(dst); adj.set(src, l); nodes.add(src); nodes.add(dst) }
  const seen = new Set<string>(), cycles: Array<Array<readonly [string, string]>> = []
  const dfs = (curr: string, start: string, p: Array<string>, onPath: Set<string>) => {
    for (const nxt of adj.get(curr) ?? []) {
      if (nxt < start) continue
      if (nxt === start && p.length >= 2) {
        const c = p.join("\0"); if (!seen.has(c)) { seen.add(c); cycles.push(p.map((n, i) => [n, p[(i + 1) % p.length]!] as const)) }
      } else if (!onPath.has(nxt) && p.length < 16) { onPath.add(nxt); p.push(nxt); dfs(nxt, start, p, onPath); p.pop(); onPath.delete(nxt) }
    }
  }
  for (const s of Array.from(nodes).sort(cmpStr)) dfs(s, s, [s], new Set([s]))
  return cycles
}
type NodeSortKey = readonly [number, number, number, string]
function nodeToRequest(node: string, earliestTs: number): readonly [number, claims.Request | null, NodeSortKey] {
  const p = parseTicketNode(node); if (!p) return [1, null, [1, 0, earliestTs, node]]
  const req: claims.Request = { repo: p[1].toLowerCase(), ticket: p[2], files: [], owner: node, requested_at: earliestTs, task_type: null }, tk = claims.tieKey(req)
  return [0, req, [0, tk[0], tk[1], tk[2]]]
}
const cmpNodeSortKey = (a: NodeSortKey, b: NodeSortKey): number => a[0] - b[0] || a[1] - b[1] || a[2] - b[2] || cmpStr(a[3], b[3])

function isZeroWitnessPass(ev: CoercedEvent, reply: string | null, prProofZero: boolean): readonly [boolean, string] {
  const d = ev.data
  for (const k of ["witness_count", "matched_cases", "cases", "tests_ran", "test_count", "replayed_records"] as const) if (d[k] != null && (asFinite(d[k]) ?? 1) <= 0) return [true, "zero_witness_count"]
  if (Array.isArray(d.witnesses) && d.witnesses.length === 0) return [true, "empty_witnesses"]
  if (d.unverified === true || String(d.status ?? "").toUpperCase() === "UNVERIFIED") return [true, "unverified_pass"]
  if (prProofZero) return [true, "zero_witness_proof_run"]
  if (reply !== null) return ZERO_WITNESS_WORDS_RE.test(reply) || land.hasZeroWitness(reply, false) ? [true, "zero_witness_reply"] : [false, ""]
  const hasExplicit = ["witnesses", "witness_count", "matched_cases", "cases", "tests_ran", "test_count"].some((k) => (Array.isArray(d[k]) && d[k].length > 0) || ((asFinite(d[k]) ?? 0) > 0)) || Boolean(nonempty(d.witness))
  return hasExplicit ? [false, ""] : [true, "missing_witness"]
}

export function check(stream: unknown, opts?: { readonly now?: number | null }): PropsResult {
  const nowArg = opts?.now; let nowF: number | null = null
  if (nowArg != null) { nowF = asFinite(nowArg); if (nowF === null || nowF < 0) throw new Error(`now must be a non-negative finite number, got ${String(nowArg)}`) }
  const [events, unk, latestTs] = normalizeStream(stream), effNow = nowF ?? latestTs, filtered = events.filter((ev) => ev.ts <= effNow)

  interface TicketState { repo: string; ticket: number; stage: string; opened_ts: number; last_ts: number; wait: { reason: string; owner: string | null; deadline: number | null; ts: number; event: string } | null; wait_ev: UnknownRecord | null; events: Array<UnknownRecord>; prs: Set<number>; refused?: boolean }
  interface ActivityRec { act_key: string; status: string; repo: string | null; ticket: number | null; pr: number | null; head: string | null; thread: string | null; attempt: unknown; kind: string | null; started_ts: number | null; last_hb_ts: number | null; hb_count: number; tool_in_progress: boolean; first_hb_timeout_s: number | null; hb_timeout_s: number | null; max_duration_s: number | null; witness: Array<UnknownRecord> }

  const tickets = new Map<string, TicketState>(), prToTicket = new Map<string, number>(), activities = new Map<string, ActivityRec>(), aliasToAct = new Map<string, string>()
  const logicalLive = new Map<string, Map<string, CoercedEvent>>(), s3Recorded = new Set<string>(), waitEdges = new Map<string, WaitEdge>(), nodeReqTs = new Map<string, number>()
  const claimOwners = new Map<string, string>(), liveClaimFiles = new Map<string, readonly [string, number, string, ReadonlyArray<string>, number, CoercedEvent]>()
  const prBuilderThreads = new Map<string, Set<string>>(), prHeadBuilderModels = new Map<string, Set<string>>(), threadModels = new Map<string, string>()
  const prHeadVerdicts = new Map<string, { outs: Array<string>; rejected: Array<string>; events: Array<CoercedEvent> }>(), prCurrentHead = new Map<string, string>(), prProofZero = new Map<string, boolean>()
  const reqIdRecords = new Map<string, { att_ident: string | null; thread: string | null; ended: boolean; events: Array<CoercedEvent> }>(), s4Recorded = new Set<string>()
  const boardRaises = new Map<string, Array<CoercedEvent>>(), boardResolved = new Map<string, boolean>(), openFixTickets = new Map<string, readonly [string, number]>(), fixTicketByRt = new Map<string, Set<string>>()
  const violations: Array<UnknownRecord> = [], heals: Array<UnknownRecord> = [], fixTickets: Array<UnknownRecord> = [], emittedFixKeys = new Set<string>()

  const addFix = (ts: number, prop: string, subj: string, sig: string, wit: ReadonlyArray<UnknownRecord>, extra?: { repo?: string | null; ticket?: number | null; pr?: number | null; head?: string | null }) => {
    const key = `${prop}\0${sig}`; if (!emittedFixKeys.has(key)) { emittedFixKeys.add(key); fixTickets.push(makeFixTicket(ts, prop, subj, sig, wit, extra)) }
  }
  const report = (ts: number, prop: string, subj: string, sig: string, wit: ReadonlyArray<UnknownRecord>, optsV?: { repo?: string | null; ticket?: number | null; pr?: number | null; head?: string | null; extra?: UnknownRecord }) => {
    violations.push(makeViolation(ts, prop, subj, sig, wit, optsV)); addFix(ts, prop, subj, sig, wit, optsV)
  }
  const ensureTicket = (repo: string, tk: number, ts: number): TicketState => tickets.get(`${repo}#${tk}`) ?? (() => { const r: TicketState = { repo, ticket: tk, stage: "todo", opened_ts: ts, last_ts: ts, wait: null, wait_ev: null, events: [], prs: new Set() }; tickets.set(`${repo}#${tk}`, r); return r })()
  const aliasKey = (tag: string, v: unknown): string | null => v == null || v === "" ? null : tag === "i" ? `i:${typeof v === "number" ? "n" : "s"}:${v}` : `${tag}:${v}`
  const resolveActKey = (ev: CoercedEvent, seq: number): string | null => {
    for (const [t, v] of [["a", ev.attempt], ["t", ev.thread], ["i", ev.item]] as const) { const ak = aliasKey(t, v); if (ak && aliasToAct.has(ak)) return aliasToAct.get(ak)! }
    return attemptId(ev, seq)
  }
  const edgeKey = (s: string, d: string) => `${s}\0${d}`
  const addWait = (src: string, dst: string, ts: number, ev: CoercedEvent, kind: string) => { const ek = edgeKey(src, dst); if (src !== dst && !waitEdges.has(ek)) waitEdges.set(ek, { ts, witness: witnessRow(ev), kind }) }
  const delWaitEdges = (pred: (k: string) => boolean) => { for (const k of Array.from(waitEdges.keys())) if (pred(k)) waitEdges.delete(k) }

  for (let seq = 0; seq < filtered.length; seq += 1) {
    const ev = filtered[seq]!, name = ev.event, d = ev.data
    if (name === "fix_ticket_opened") {
      const fProp = nonempty(d.property), fSig = nonempty(d.signature)
      if (fProp && fSig) {
        const fk = `${fProp}\0${fSig}`
        if (ev.repo && ev.ticket !== null) { openFixTickets.set(fk, [ev.repo, ev.ticket]); const rtk = `${ev.repo}#${ev.ticket}`, s = fixTicketByRt.get(rtk) ?? new Set(); s.add(fk); fixTicketByRt.set(rtk, s) }
        else openFixTickets.set(fk, ["", 0])
      }
    } else if (CLOSED_TICKET_EVS.has(name) && ev.repo && ev.ticket !== null) {
      const rtk = `${ev.repo}#${ev.ticket}`; for (const fk of fixTicketByRt.get(rtk) ?? []) openFixTickets.delete(fk); fixTicketByRt.delete(rtk)
    }

    if (ev.repo && ev.pr !== null) {
      if (ev.ticket !== null) prToTicket.set(`${ev.repo}#${ev.pr}`, ev.ticket)
      if (ev.head && ["pr_opened", "pr_updated", "pr_new_head", "gate_queued", "scope_checked", "merged"].includes(name)) prCurrentHead.set(`${ev.repo}#${ev.pr}`, ev.head)
    }
    const effTk = ev.ticket ?? (ev.repo && ev.pr !== null ? (prToTicket.get(`${ev.repo}#${ev.pr}`) ?? null) : null)
    if (ev.repo && effTk !== null && (TICKET_EVENTS.has(name) || ["place_wait", "ticket_parked", "ticket_unparked", "approval_wait_started", "approval_wait_ended", "decision_queued", "decision_raised", "decision_answered", "decision_cleared", "decision_expired", "activity_scheduled", "activity_started", "activity_ended", "claim", "claim_released"].includes(name))) {
      const tkNode = `${ev.repo}#${effTk}`, tr = ensureTicket(ev.repo, effTk, ev.ts)
      tr.last_ts = Math.max(tr.last_ts, ev.ts); tr.events.push(witnessRow(ev)); if (tr.events.length > 16) tr.events = tr.events.slice(-16)
      if (ev.pr !== null) tr.prs.add(ev.pr)
      if (name === "ticket_opened") tr.stage = stageFromLabels(d.labels)
      else if (name === "ticket_stage" && nonempty(d.stage)) tr.stage = String(d.stage)
      else if (name === "ticket_started") { tr.stage = "started"; tr.wait = null; delWaitEdges((k) => k.startsWith(`${tkNode}\0`)) }
      else if (CLOSED_TICKET_EVS.has(name)) { tr.stage = name === "ticket_abandoned" ? "abandoned" : "closed"; tr.wait = null; delWaitEdges((k) => k.startsWith(`${tkNode}\0`) || k.endsWith(`\0${tkNode}`)) }
      else if (["place_wait", "ticket_parked", "start_deferred", "approval_wait_started", "decision_queued", "decision_raised"].includes(name)) {
        tr.wait = { reason: nonempty(d.reason) ?? nonempty(d.wait) ?? name, owner: nonempty(d.owner), deadline: asFinite(d.deadline), ts: ev.ts, event: name }; tr.wait_ev = witnessRow(ev)
      } else if (["ticket_unparked", "approval_wait_ended", "decision_answered", "decision_cleared", "decision_expired"].includes(name)) { tr.wait = null; delWaitEdges((k) => k.startsWith(`${tkNode}\0`)) }
      else if (name === "start_refused") { tr.wait = null; tr.refused = true }
      else if (name === "merged") delWaitEdges((k) => k.endsWith(`\0${tkNode}`))
    }

    let srcNode = ticketKey(ev.repo, ev.ticket) ?? (ev.repo && ev.pr !== null && prToTicket.has(`${ev.repo}#${ev.pr}`) ? `${ev.repo}#${prToTicket.get(`${ev.repo}#${ev.pr}`)}` : null)
    if (name === "claim" && validClaimData(ev)) {
      const cid = String(d.claim_id), act = String(d.action), node = `${ev.repo}#${ev.ticket}`; if (!nodeReqTs.has(node)) nodeReqTs.set(node, ev.ts)
      if (act === "acquire" || act === "handover") { claimOwners.set(cid, node); liveClaimFiles.set(cid, [ev.repo!.toLowerCase(), ev.ticket ?? 0, node, claims.scopePaths(d.files, { allowRoot: true }), ev.ts, ev]); if (act === "acquire") for (const t of extractWaitTargets(ev, claimOwners)) addWait(node, t, ev.ts, ev, "explicit") }
      else if (act === "stuck") for (const t of extractWaitTargets(ev, claimOwners)) addWait(node, t, ev.ts, ev, "explicit")
      else if (act === "release") { liveClaimFiles.delete(cid); delWaitEdges((k) => k.endsWith(`\0${node}`)) }
    }
    if (name === "claim_released") { const c = nonempty(d.claim_id), rn = c ? (claimOwners.get(c) ?? null) : ticketKey(ev.repo, ev.ticket); if (c) liveClaimFiles.delete(c); if (rn) delWaitEdges((k) => k.endsWith(`\0${rn}`)) }
    if (srcNode && ["place_wait", "start_deferred", "start_refused", "ticket_parked", "approval_wait_started", "observed"].includes(name)) {
      if (!nodeReqTs.has(srcNode)) nodeReqTs.set(srcNode, ev.ts)
      const explicitTargets = extractWaitTargets(ev, claimOwners); for (const t of explicitTargets) addWait(srcNode, t, ev.ts, ev, "explicit")
      const reqFiles = d.files ?? d.scope
      if (explicitTargets.length === 0 && ev.repo && Array.isArray(reqFiles) && reqFiles.every((x) => typeof x === "string")) {
        let normReq: ReadonlyArray<string> = []; try { normReq = claims.scopePaths(reqFiles, { allowRoot: true }) } catch { normReq = [] }
        const repoL = ev.repo.toLowerCase(); for (const [cr, , cn, cf] of liveClaimFiles.values()) if (cr === repoL && cn !== srcNode && normReq.some((f1) => cf.some((f2) => claims.overlap(f1, f2)))) addWait(srcNode, cn, ev.ts, ev, "claim_overlap")
      }
    }
    if (name === "observed" && Array.isArray(d.wait_edges)) for (const er of d.wait_edges) if (isRecord(er)) {
      const ef = parseTicketNode(er.from, ev.repo), et = parseTicketNode(er.to, ev.repo), ets = asFinite(er.ts) ?? ev.ts
      if (ef && et && ef[0] !== et[0]) { if (!nodeReqTs.has(ef[0])) nodeReqTs.set(ef[0], ets); if (!nodeReqTs.has(et[0])) nodeReqTs.set(et[0], ets); addWait(ef[0], et[0], ets, ev, "observed") }
    }
    if ((name === "wait_cycle_broken" || name === "property_healed") && (name === "wait_cycle_broken" || d.property === "L2")) {
      const y = nonempty(d.yield_node) ?? nonempty(d.broken_node) ?? nonempty(d.from), k = nonempty(d.keep_node) ?? nonempty(d.to)
      if (y && k) { waitEdges.delete(edgeKey(y, k)); waitEdges.delete(edgeKey(k, y)) } else if (y) delWaitEdges((ek) => ek.startsWith(`${y}\0`))
    }
    if (RUN_START_EVS.has(name) || RUN_END_EVS.has(name) || name === "activity_heartbeat" || name === "gate_queued") {
      const actKey = resolveActKey(ev, seq)
      if (actKey !== null) {
        for (const [t, v] of [["a", ev.attempt], ["t", ev.thread], ["i", ev.item]] as const) { const ak = aliasKey(t, v); if (ak) aliasToAct.set(ak, actKey) }
        let rec = activities.get(actKey)
        if (!rec) { rec = { act_key: actKey, status: "scheduled", repo: ev.repo, ticket: ev.ticket ?? (ev.repo && ev.pr !== null ? (prToTicket.get(`${ev.repo}#${ev.pr}`) ?? null) : null), pr: ev.pr, head: ev.head, thread: ev.thread, attempt: ev.attempt, kind: ev.kind, started_ts: null, last_hb_ts: null, hb_count: 0, tool_in_progress: false, first_hb_timeout_s: null, hb_timeout_s: null, max_duration_s: null, witness: [] }; activities.set(actKey, rec) }
        rec.repo = ev.repo ?? rec.repo; rec.pr = ev.pr ?? rec.pr; rec.head = ev.head ?? rec.head; rec.thread = ev.thread ?? rec.thread; rec.attempt = ev.attempt ?? rec.attempt; rec.kind = ev.kind ?? rec.kind
        if (ev.ticket !== null) rec.ticket = ev.ticket; else if (rec.ticket === null && rec.repo && rec.pr !== null) rec.ticket = prToTicket.get(`${rec.repo}#${rec.pr}`) ?? null
        rec.witness.push(witnessRow(ev)); if (rec.witness.length > 8) rec.witness = rec.witness.slice(-8)
        if (["activity_scheduled", "enqueued", "gate_queued"].includes(name)) { if (rec.status !== "running" && rec.status !== "ended") rec.status = "scheduled" }
        else if (RUN_ACTIVE_EVS.has(name)) {
          rec.status = "running"; rec.started_ts ??= ev.ts
          const fh = asFinite(d.first_heartbeat_timeout_s), hb = asFinite(d.heartbeat_timeout_s ?? d.timeout_s), mx = asFinite(d.max_duration_s)
          if (fh && fh > 0) rec.first_hb_timeout_s = fh; if (hb && hb > 0) rec.hb_timeout_s = hb; if (mx && mx > 0) rec.max_duration_s = mx
          if ("tool_in_progress" in d) rec.tool_in_progress = Boolean(d.tool_in_progress)
        } else if (name === "activity_heartbeat") {
          rec.last_hb_ts = ev.ts; rec.hb_count += 1; if ("tool_in_progress" in d) rec.tool_in_progress = Boolean(d.tool_in_progress)
          const hb = asFinite(d.heartbeat_timeout_s ?? d.timeout_s); if (hb && hb > 0) rec.hb_timeout_s = hb
        } else if (RUN_END_EVS.has(name)) rec.status = "ended"
      }
      const lkey = logicalActivityKey(ev), aid = attemptId(ev, seq)
      if (lkey && aid) {
        const liveMap = logicalLive.get(lkey) ?? new Map(); logicalLive.set(lkey, liveMap)
        if (RUN_START_EVS.has(name) || name === "gate_queued") {
          if (!liveMap.has(aid) && liveMap.size >= 1) {
            const [otherAid, otherEv] = liveMap.entries().next().value!, s3k = `${lkey}\0${aid < otherAid ? aid : otherAid}\0${aid < otherAid ? otherAid : aid}`
            if (!s3Recorded.has(s3k)) { s3Recorded.add(s3k); report(ev.ts, "S3", lkey, `concurrent_attempts:${ev.kind || "activity"}`, [witnessRow(otherEv), witnessRow(ev)], { repo: ev.repo, ticket: ev.ticket, pr: ev.pr, head: ev.head, extra: { attempts: [otherAid, aid].sort(cmpStr) } }) }
          }
          liveMap.set(aid, ev)
        } else if (RUN_END_EVS.has(name)) liveMap.delete(aid)
      }
    }
    if (name === "property_healed" && d.property === "L3") { const s = nonempty(d.subject); if (s && activities.has(s)) activities.get(s)!.status = "ended" }
    if (RUN_START_EVS.has(name) || name === "resend") {
      const reqId = externalReqId(ev)
      if (reqId) {
        const ai = attemptIdentity(ev), recR = reqIdRecords.get(reqId)
        if (!recR) reqIdRecords.set(reqId, { att_ident: ai, thread: ev.thread, ended: false, events: [ev] })
        else {
          recR.events.push(ev)
          if (((ai && recR.att_ident && ai !== recR.att_ident) || (ev.thread && recR.thread && ev.thread !== recR.thread) || (recR.ended && RUN_START_EVS.has(name))) && !s4Recorded.has(reqId)) {
            s4Recorded.add(reqId); report(ev.ts, "S4", reqId, "request_id_reuse", recR.events.slice(-4).map(witnessRow), { repo: ev.repo, ticket: ev.ticket, pr: ev.pr, head: ev.head })
          }
        }
      }
    } else if (RUN_END_EVS.has(name) || name === "worker_timeout") { const reqId = externalReqId(ev); if (reqId && reqIdRecords.has(reqId)) { const r = reqIdRecords.get(reqId)!; r.ended = true; r.events.push(ev) } }

    if (name === "launched" || name === "attempt_started" || name === "activity_started") {
      if (ev.thread && nonempty(ev.model)) threadModels.set(ev.thread, String(ev.model))
      if (ev.repo && ev.pr !== null && ["build", "fix", "continue"].includes(ev.kind ?? "")) {
        if (ev.thread) { const s = prBuilderThreads.get(`${ev.repo}#${ev.pr}`) ?? new Set(); s.add(ev.thread); prBuilderThreads.set(`${ev.repo}#${ev.pr}`, s) }
        if (ev.head && nonempty(ev.model)) { const s = prHeadBuilderModels.get(`${ev.repo}#${ev.pr}#${ev.head}`) ?? new Set(); s.add(String(ev.model)); prHeadBuilderModels.set(`${ev.repo}#${ev.pr}#${ev.head}`, s) }
      }
    }
    if (name === "proof_run" && ev.repo && ev.pr !== null && ev.head) {
      const zeroPr = [d.matched_cases, d.witness_count, d.cases].some((x) => asFinite(x) === 0.0) || (Array.isArray(d.witnesses) && d.witnesses.length === 0) || String(d.status ?? d.verdict ?? "").toUpperCase() === "UNVERIFIED"
      if (zeroPr) prProofZero.set(`${ev.repo}#${ev.pr}#${ev.head}`, true)
      if (String(d.verdict ?? d.outcome ?? "").toUpperCase() === "PASS" && zeroPr) report(ev.ts, "S5", `${ev.repo}#${ev.pr}@${ev.head}`, "zero_witness_proof_run", [witnessRow(ev)], { repo: ev.repo, ticket: ev.ticket, pr: ev.pr, head: ev.head })
    }
    if ((name === "gate" || name === "gate_verdict" || name === "review") && ev.kind !== "prereview" && ev.repo && ev.pr !== null && ev.head) {
      const reply = (["reply", "text", "lines"] as const).map((f) => (typeof d[f] === "string" ? (d[f] as string) : null)).find((v) => v !== null) ?? null
      const declU = typeof d.verdict === "string" ? d.verdict.toUpperCase() : null, parsed = reply !== null ? gate.parseReply(reply, ev.head) : null, out = parsed === "CONFLICT" ? "SPLIT" : (parsed ?? declU)
      if (out === "PASS" || out === "FAIL" || out === "SPLIT") {
        if (out === "PASS") { const [isZw, zwSig] = isZeroWitnessPass(ev, reply, prProofZero.get(`${ev.repo}#${ev.pr}#${ev.head}`) ?? false); if (isZw) report(ev.ts, "S5", `${ev.repo}#${ev.pr}@${ev.head}`, zwSig, [witnessRow(ev)], { repo: ev.repo, ticket: ev.ticket, pr: ev.pr, head: ev.head }) }
        const evBt = new Set(prBuilderThreads.get(`${ev.repo}#${ev.pr}`)), evBm = new Set(prHeadBuilderModels.get(`${ev.repo}#${ev.pr}#${ev.head}`))
        if (nonempty(d.builder_thread)) evBt.add(String(d.builder_thread)); if (nonempty(d.builder_model)) evBm.add(String(d.builder_model))
        if (Array.isArray(d.builder_models)) for (const m of d.builder_models) if (nonempty(m)) evBm.add(String(m))
        const rvs = new Set<string>(), bvs = new Set<string>()
        for (const m of [d.reviewer_model, ev.model, ev.thread ? threadModels.get(ev.thread) : undefined]) if (nonempty(m)) { const v = gate.vendorOf(m); if (v) rvs.add(v) }
        for (const m of evBm) { const v = gate.vendorOf(m); if (v) bvs.add(v) }
        const rejReason = (ev.thread && evBt.has(ev.thread)) ? "same_thread" : Array.from(rvs).some((v) => bvs.has(v)) ? "same_vendor" : (out === "PASS" && bvs.size > 0 && rvs.size === 0) ? "unknown_reviewer_vendor" : null
        const keyV = `${ev.repo}#${ev.pr}#${ev.head}`, recV = prHeadVerdicts.get(keyV) ?? { outs: [], rejected: [], events: [] }; prHeadVerdicts.set(keyV, recV)
        recV.events.push(ev); if (rejReason) recV.rejected.push(rejReason); else recV.outs.push(reply === null && out === "PASS" ? "PASS_NO_REPLY" : out)
        const gLkey = logicalActivityKey(ev), gAid = attemptId(ev, seq); if (gLkey && gAid) logicalLive.get(gLkey)?.delete(gAid)
        const gAct = resolveActKey(ev, seq); if (gAct && activities.has(gAct)) { const ar = activities.get(gAct)!; if (!ar.kind || ar.kind === "gate" || ar.kind === "review") ar.status = "ended" }
      }
    }
    if (MERGED_EVENTS.has(name) && ev.repo && ev.pr !== null) {
      const mTk = ev.ticket ?? (prToTicket.get(`${ev.repo}#${ev.pr}`) ?? null)
      if (!ev.head) report(ev.ts, "S1", `${ev.repo}#${ev.pr}`, "merged_missing_head", [witnessRow(ev)], { repo: ev.repo, ticket: mTk, pr: ev.pr })
      else {
        const recV = prHeadVerdicts.get(`${ev.repo}#${ev.pr}#${ev.head}`), outs = recV?.outs ?? [], rejs = recV?.rejected ?? [], wRows = [...(recV ? recV.events.slice(-3).map(witnessRow) : []), witnessRow(ev)]
        const hasOther = Array.from(prHeadVerdicts.entries()).some(([k, v]) => { const [rp, h] = rsplit1(k, "#"); return rp === `${ev.repo}#${ev.pr}` && h !== ev.head && v.outs.includes("PASS") })
        const s1Sig = (String(d.verdict ?? "").toUpperCase() === "FAIL" || outs.includes("FAIL") || outs.includes("SPLIT")) ? "merged_with_fail_or_split" : !outs.includes("PASS") ? (rejs.length > 0 ? "non_independent_reviewer" : outs.includes("PASS_NO_REPLY") ? "unverified_gate_reply" : hasOther ? "merged_unreviewed_head" : "merged_without_gate_pass") : null
        if (s1Sig) report(ev.ts, "S1", `${ev.repo}#${ev.pr}@${ev.head}`, s1Sig, wRows, { repo: ev.repo, ticket: mTk, pr: ev.pr, head: ev.head })
      }
    }
    if (BOARD_RAISE_EVS.has(name)) {
      let subj: string, rawCat: unknown, titleVal: string | null, reopen: boolean
      if (name === "board_cli") { if (d.verb !== "raise") continue; const cd = isRecord(d.card) ? d.card : {}; if (String(cd.kind ?? "").toLowerCase() === "info") continue; subj = nonempty(d.id) ?? nonempty(ev.item) ?? `board_cli:${seq}`; rawCat = cd.category ?? ev.kind; titleVal = nonempty(cd.title); reopen = Boolean(cd.reopen) }
      else if (name === "alarm_raised") { subj = nonempty(d.alarm) ?? nonempty(ev.item) ?? `alarm:${seq}`; rawCat = d.category ?? ev.kind; titleVal = nonempty(d.title) ?? nonempty(d.why) ?? subj; reopen = Boolean(d.reopen) }
      else { subj = nonempty(d.subject) ?? nonempty(ev.item) ?? `decision:${seq}`; rawCat = d.category ?? ev.kind; titleVal = nonempty(d.title) ?? nonempty(d.summary); reopen = Boolean(d.reopen) }
      const norm = normCat(rawCat), wRows = [witnessRow(ev)]
      if (!norm || !IRREVERSIBLE_CATEGORIES.has(norm)) report(ev.ts, "S6", subj, name === "alarm_raised" ? "non_irreversible_alarm" : "non_irreversible_board_row", wRows, { repo: ev.repo, ticket: ev.ticket, pr: ev.pr, head: ev.head })
      else if (name === "decision_raised" && titleVal === null) report(ev.ts, "S6", subj, "missing_card_summary", wRows, { repo: ev.repo, ticket: ev.ticket, pr: ev.pr, head: ev.head })
      const prevRaises = boardRaises.get(subj) ?? []; boardRaises.set(subj, prevRaises)
      if (prevRaises.length > 0 && !(reopen && boardResolved.get(subj) === true)) report(ev.ts, "S6", subj, "raised_multiple_times", [witnessRow(prevRaises[prevRaises.length - 1]!), witnessRow(ev)], { repo: ev.repo, ticket: ev.ticket, pr: ev.pr, head: ev.head })
      prevRaises.push(ev); boardResolved.set(subj, false)
    } else if (BOARD_CLOSE_EVS.has(name)) { const subj = nonempty(d.subject) ?? nonempty(d.alarm) ?? nonempty(d.wait_id) ?? nonempty(ev.item); if (subj) boardResolved.set(subj, true) }
  }

  const liveTicketsFromActs = new Set<string>()
  for (const actKey of Array.from(activities.keys()).sort(cmpStr)) {
    const rec = activities.get(actKey)!
    if (["scheduled", "queued", "placed", "running"].includes(rec.status) && rec.repo && rec.ticket !== null) liveTicketsFromActs.add(`${rec.repo}#${rec.ticket}`)
    if (rec.status !== "running" || rec.started_ts === null) continue
    let lim = rec.hb_count === 0 ? Number(rec.first_hb_timeout_s || FIRST_HEARTBEAT_TIMEOUT_S) : Number(rec.hb_timeout_s || (rec.tool_in_progress ? TOOL_HEARTBEAT_SILENCE_S : HEARTBEAT_SILENCE_S))
    let silence = effNow - (rec.hb_count === 0 ? rec.started_ts : (rec.last_hb_ts as number))
    let l3Sig = rec.hb_count === 0 ? "missing_first_heartbeat" : (rec.tool_in_progress ? "tool_heartbeat_timeout" : "heartbeat_timeout")
    const maxDur = Number(rec.max_duration_s || START_TO_CLOSE_TIMEOUT_S), age = effNow - rec.started_ts
    if (silence > lim || age > maxDur) {
      if (silence <= lim && age > maxDur) { l3Sig = "start_to_close_timeout"; lim = maxDur; silence = age }
      violations.push(makeViolation(effNow, "L3", actKey, l3Sig, rec.witness, { repo: rec.repo, ticket: rec.ticket, pr: rec.pr, head: rec.head, extra: { silence_s: round3(silence), timeout_s: lim, age_s: round3(age) } }))
      heals.push(makeHeal(effNow, "L3", actKey, "reap_activity", l3Sig, { repo: rec.repo, ticket: rec.ticket, pr: rec.pr, head: rec.head, thread: rec.thread, attempt: rec.attempt, extra: { silence_s: round3(silence), timeout_s: lim } }))
    }
  }
  for (const tkKey of Array.from(tickets.keys()).sort((a, b) => { const ta = tickets.get(a)!, tb = tickets.get(b)!; return cmpStr(ta.repo, tb.repo) || ta.ticket - tb.ticket })) {
    const tr = tickets.get(tkKey)!; if (tr.stage === "closed" || tr.stage === "abandoned" || liveTicketsFromActs.has(tkKey)) continue
    const l1Sig = !tr.wait ? (tr.refused ? "refused_without_wait" : "no_activity_or_wait") : (!nonempty(tr.wait.owner) || asFinite(tr.wait.deadline) === null) ? "wait_missing_owner_or_deadline" : tr.wait.deadline! <= effNow ? "wait_deadline_expired" : null
    if (l1Sig) {
      const subj = `${tr.repo}#${tr.ticket}`
      violations.push(makeViolation(effNow, "L1", subj, l1Sig, tr.events.slice(-6), { repo: tr.repo, ticket: tr.ticket, extra: { age_s: round3(Math.max(0.0, effNow - tr.last_ts)) } }))
      heals.push(makeHeal(effNow, "L1", subj, "reschedule", l1Sig, { repo: tr.repo, ticket: tr.ticket }))
    }
  }
  for (const cycEdges of findElementaryCycles(waitEdges)) {
    const formedTs = cycEdges.reduce((m, [s, d]) => Math.max(m, waitEdges.get(edgeKey(s, d))!.ts), -Infinity), age = effNow - formedTs
    if (age <= WAIT_CYCLE_MAX_AGE_S) continue
    const cycNodes = cycEdges.map((e) => e[0]), scored = cycNodes.map((n) => [nodeToRequest(n, nodeReqTs.get(n) ?? formedTs), n] as const).sort((a, b) => cmpNodeSortKey(a[0][2], b[0][2]))
    const [winInfo, winNode] = scored[0]!, [loseInfo, loseNode] = scored[scored.length - 1]!, subj = [...cycNodes, cycNodes[0]!].join("->"), parsedLose = parseTicketNode(loseNode)
    const wit = cycEdges.map(([s, d]) => waitEdges.get(edgeKey(s, d))!.witness), winTk = winInfo[1] ? [...claims.tieKey(winInfo[1])] : [winNode], loseTk = loseInfo[1] ? [...claims.tieKey(loseInfo[1])] : [loseNode]
    violations.push(makeViolation(effNow, "L2", subj, "wait_cycle", wit, { repo: parsedLose?.[1] ?? null, ticket: parsedLose?.[2] ?? null, extra: { nodes: cycNodes, age_s: round3(age) } }))
    heals.push(makeHeal(effNow, "L2", subj, "break_cycle", "wait_cycle", { repo: parsedLose?.[1] ?? null, ticket: parsedLose?.[2] ?? null, extra: { keep_node: winNode, yield_node: loseNode, keep_tie_key: winTk, yield_tie_key: loseTk, age_s: round3(age) } }))
  }

  const cstate = claims.reduce(filtered, { now: effNow }), liveList: Array<claims.Claim> = [...cstate.live], seenCids = new Set(liveList.map((c) => c.claim_id))
  for (const cid of Array.from(liveClaimFiles.keys()).sort(cmpStr)) if (!seenCids.has(cid)) {
    const [repoL, tk, , cfiles, acqTs, cev] = liveClaimFiles.get(cid)!, exp = asFinite(cev.data.expires_at) ?? 0.0
    if (exp > effNow) liveList.push({ claim_id: cid, repo: repoL, ticket: tk, owner: String(cev.data.owner ?? ""), files: cfiles, expires_at: exp, acquired_at: acqTs, thread: typeof cev.data.thread === "string" ? cev.data.thread : null, pr: asPosInt(cev.data.pr), stale_reason: null })
  }
  liveList.sort((a, b) => cmpStr(a.repo, b.repo) || a.ticket - b.ticket || cmpStr(a.claim_id, b.claim_id))
  for (let i = 0; i < liveList.length; i += 1) for (let j = i + 1; j < liveList.length; j += 1) {
    const ca = liveList[i]!, cb = liveList[j]!; if (ca.repo !== cb.repo) continue
    const ovFiles = ca.files.flatMap((fa) => cb.files.some((fb) => claims.overlap(fa, fb)) ? [fa] : [])
    if (ovFiles.length > 0) {
      const wRows = [{ claim_id: ca.claim_id, repo: ca.repo, ticket: ca.ticket, owner: ca.owner, files: [...ca.files] }, { claim_id: cb.claim_id, repo: cb.repo, ticket: cb.ticket, owner: cb.owner, files: [...cb.files] }]
      report(effNow, "S2", `${ca.repo}:${ca.claim_id}<>${cb.claim_id}`, `overlapping_live_claims:${ca.repo}`, wRows, { repo: ca.repo, ticket: ca.ticket, extra: { overlap_files: Array.from(new Set(ovFiles)).sort(cmpStr) } })
    }
  }
  const dedupFix = fixTickets.filter((ft) => { const fd = isRecord(ft.data) ? ft.data : {}; return !openFixTickets.has(`${String(fd.property ?? "")}\0${String(fd.signature ?? "")}`) })
  return { violations, heals, fix_tickets: dedupFix, now: effNow, unknown: unk }
}
export const checkEffect = (stream: unknown, opts?: { readonly now?: number | null }): Effect.Effect<PropsResult> => Effect.sync(() => check(stream, opts))
