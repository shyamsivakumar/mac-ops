import { Effect, Schema } from "effect"
import { JOURNAL_SCHEMA_VERSION } from "./events.generated"
import { asFinite, asNonEmptyString, hasOwn, isRecord, KNOWN_EVENTS, REPO_RE, type UnknownRecord } from "./util"

export { KNOWN_EVENTS }
export const COMMON_FIELDS = ["repo", "ticket", "pr", "head", "thread", "item", "attempt", "kind", "model", "arm"] as const
export const MERGED_EVENTS: ReadonlySet<string> = new Set(["merged", "merged_outside_lane", "partial_merged"])
export const TERMINAL_STATUSES: ReadonlySet<string> = new Set(["completed", "interrupted", "failed", "cancelled", "rolled_back", "archived"])

const REQ_PR_EVENTS = new Set(["merged", "merged_outside_lane", "partial_merged", "pr_opened", "pr_updated", "pr_closed", "gate_verdict", "gate", "review"])
const REQ_TICKET_EVENTS = new Set(["ticket_opened", "ticket_started", "ticket_closed", "ticket_abandoned", "ticket_stage"])
const RUN_STATUS_RANK: Readonly<Record<string, number>> = { queued: 0, running: 1, ended: 2, dropped: 2, failed: 2, reaped: 2 }
const GATE_CLEARS = new Set(["merged", "merged_outside_lane", "partial_merged", "round_cap", "recut", "fix_sent", "fix", "gate_skipped"])
const CAP_CLEARS = new Set(["merged", "merged_outside_lane", "partial_merged", "gate_cap_waived", "recut"])
const PR_ACTIVE_EVENTS = new Set(["pr_opened", "pr_updated", "gate_queued", "gate_verdict", "gate", "review", "gate_finding", "gate_skipped", "gate_cap_waived", "prereview_queued", "prereview_findings", "prereview_skipped", "fix", "fix_sent", "fix_resent", "fix_skipped_owned", "fix_idle", "conflict_sent", "merge_intent", "merge_held", "merge_hold", "round_cap", "round_cap_extended", "scope_checked", "scope_read_failed", "scope_to_builder", "proof_run", "proof_fetch_failed", "proof_rescoped", "older_heads", "enqueued", "launched", "attempt_started", "attempt_ended", "job_ended", "dropped", "launch_failed", "recut", "refused", "resend", "stack_prepared", "stack_base_unreadable", "backstop_catch", "verdict_block_missing", "reviewer_token_missing"])
const TICKET_EVENTS = new Set(["ticket_opened", "ticket_started", "ticket_closed", "ticket_abandoned", "ticket_stage", "issue_already_closed", "start_deferred", "start_refused", "assigned", "recut", "merged", "merged_outside_lane", "partial_merged", "attempt_ended", "card_stopped", "close_failed"])
const RUN_EVENTS = new Set(["enqueued", "attempt_started", "launched", "attempt_ended", "job_ended", "thread_ended", "thread_archived", "dropped", "launch_failed", "run_reaped"])
const CLAIM_ACTIONS = new Set(["acquire", "handover", "stuck", "release"])
const TICKET_REQ_RE = /^ticket:([^#:\s]+)#(\d+):a(\d+)$/
const CLAIM_OWNER_PR = /^(?:check|fix|continue|prereview-fix|review|prereview|vote):([^#:\s]+)#(\d+)(?::|\s|$)/

export interface CoercedEvent {
  readonly ts: number; readonly event: string; readonly actor: string | null; readonly repo: string | null
  readonly ticket: number | null; readonly pr: number | null; readonly head: string | null; readonly thread: string | null
  readonly item: string | number | null; readonly attempt: string | number | null; readonly kind: string | null
  readonly model: string | null; readonly arm: string | null; readonly data: Readonly<UnknownRecord>; readonly v: number
  readonly job?: string | null; readonly source: string | null
}
export interface JournalUnknown { readonly source: string | null; readonly line: number | null; readonly event: string | null; readonly reason: string }
export interface ParsedEventStream { readonly events: ReadonlyArray<CoercedEvent>; readonly unknown: ReadonlyArray<JournalUnknown>; readonly unreadable: number }
export const PRViewSchema = Schema.Struct({
  repo: Schema.String, pr: Schema.Int, status: Schema.String, head: Schema.NullOr(Schema.String), heads: Schema.Array(Schema.String),
  base: Schema.NullOr(Schema.String), landed_base: Schema.NullOr(Schema.String), ticket: Schema.NullOr(Schema.Int), gate: Schema.NullOr(Schema.String),
  gate_head: Schema.NullOr(Schema.String), at_gate: Schema.Boolean, round_cap: Schema.Boolean, held_reason: Schema.NullOr(Schema.String),
  merge_intent: Schema.Boolean, partial: Schema.Boolean, outside_lane: Schema.Boolean, full_merged: Schema.Boolean,
  merged_ts: Schema.NullOr(Schema.Number), actor: Schema.NullOr(Schema.String), last_ts: Schema.Number
})
export type PRView = typeof PRViewSchema.Type
export interface TicketView { readonly repo: string; readonly ticket: number; readonly stage: string; readonly key: string | null; readonly labels: ReadonlyArray<string>; readonly attempt: number | null; readonly open_attempt_ts: number | null; readonly prs: ReadonlyArray<number>; readonly merged_prs: ReadonlyArray<number>; readonly partial_merges: number; readonly stalled: boolean; readonly deferred: boolean; readonly last_ts: number }
export interface RunView { readonly run_id: string; readonly status: string; readonly kind: string | null; readonly repo: string | null; readonly ticket: number | null; readonly pr: number | null; readonly head: string | null; readonly thread: string | null; readonly item: string | number | null; readonly attempt: string | number | null; readonly model: string | null; readonly started_ts: number | null; readonly ended_ts: number | null; readonly outcome: string | null; readonly last_ts: number }
export interface ClaimView { readonly claim_id: string; readonly repo: string; readonly ticket: number; readonly owner: string; readonly files: ReadonlyArray<string>; readonly expires_at: number; readonly action: string; readonly thread: string | null; readonly pr: number | null; readonly ts: number }
export interface DecisionView { readonly subject: string; readonly status: string; readonly title: string | null; readonly default: string | null; readonly deadline: number | null; readonly answer: string | null; readonly by: string | null; readonly source: string | null; readonly owner: string | null; readonly since_ts: number; readonly resolved_ts: number | null }
export interface JournalState {
  readonly open_prs: Readonly<Record<string, PRView>>; readonly merged_prs: Readonly<Record<string, PRView>>; readonly closed_prs: Readonly<Record<string, PRView>>
  readonly tickets: Readonly<Record<string, TicketView>>; readonly runs: Readonly<Record<string, RunView>>; readonly claims: Readonly<Record<string, ClaimView>>
  readonly stale_claims: Readonly<Record<string, string>>; readonly decisions: Readonly<Record<string, DecisionView>>; readonly findings: ReadonlyArray<UnknownRecord>
  readonly unknown: ReadonlyArray<JournalUnknown>; readonly unreadable: number
}
export interface ParseOptions { readonly source?: string | null; readonly unknown?: Array<JournalUnknown>; readonly since?: number | null; readonly until?: number | null }
export interface StateOptions { readonly now?: number | null; readonly stallMinutes?: number }
export interface RecordMergeOptions { readonly ticket?: number | null; readonly base?: string | null; readonly landedBase?: string | null; readonly actor?: string; readonly ts?: number; readonly partial?: boolean; readonly outsideLane?: boolean }
export interface ReconcileInput { readonly open_prs?: Readonly<Record<string, UnknownRecord>> | null; readonly open_issues?: Readonly<Record<string, UnknownRecord>> | null; readonly unsettled_threads?: Readonly<Record<string, unknown>> | ReadonlySet<string> | null }

export const prKey = (repo: string, pr: number): string => `${repo}#${pr}`
export const ticketKey = (repo: string, ticket: number): string => `${repo}#${ticket}`
export const claimKey = (repo: string, ticket: number): string => `${repo.toLowerCase()}#${ticket}`
export const asNonEmpty = asNonEmptyString
const strNE = (v: unknown): string | null => (typeof v === "string" && v.trim().length > 0 ? v : null)
const isIntVal = (v: unknown): v is number => typeof v === "number" && Number.isInteger(v)
const optStr = (v: unknown): readonly [string | null, boolean] => v == null ? [null, true] : typeof v === "string" ? [v, true] : [null, false]
const optPosInt = (v: unknown, allowDigits = false): readonly [number | null, boolean] => {
  if (v == null) return [null, true]
  if (typeof v === "number") return Number.isInteger(v) && v > 0 ? [v, true] : [null, false]
  if (allowDigits && typeof v === "string" && /^\d+$/.test(v)) { const n = Number.parseInt(v, 10); return n > 0 ? [n, true] : [null, false] }
  return [null, false]
}
const isItemOrAttempt = (v: unknown): v is string | number => typeof v === "string" || isIntVal(v)
const isCoerced = (raw: unknown): raw is CoercedEvent => isRecord(raw) && typeof raw.v === "number" && typeof raw.ts === "number" && typeof raw.event === "string" && hasOwn(raw, "actor") && hasOwn(raw, "source") && isRecord(raw.data)

export function coerceEvent(raw: unknown, source: string | null = null, line: number | null = null): readonly [CoercedEvent | null, JournalUnknown | null] {
  const err = (reason: string, evName: string | null = null): readonly [null, JournalUnknown] => [null, { source, line, event: evName, reason }]
  if (isCoerced(raw)) {
    if (!KNOWN_EVENTS.has(raw.event)) return err("unknown_event", raw.event)
    if ((REQ_PR_EVENTS.has(raw.event) && (!raw.repo || raw.pr === null)) || (REQ_TICKET_EVENTS.has(raw.event) && (!raw.repo || raw.ticket === null))) return err("missing_required_fields", raw.event)
    return [raw, null]
  }
  if (!isRecord(raw)) return err("not_a_mapping")
  const ev = strNE(raw.event); if (!ev) return err("missing_event")
  const ts = asFinite(raw.ts); if (ts === null) return err("bad_ts", ev)
  if (!KNOWN_EVENTS.has(ev)) return err("unknown_event", ev)
  if (raw.data != null && !isRecord(raw.data)) return err("bad_data", ev)
  const vVal = raw.v === undefined ? JOURNAL_SCHEMA_VERSION : raw.v; if (!isIntVal(vVal)) return err("bad_version", ev)
  const [pr, prOk] = optPosInt(raw.pr, false), [ticket, tkOk] = optPosInt(raw.ticket, true)
  if (!prOk || !tkOk) return err("bad_target_id", ev)
  const strs: Record<string, string | null> = {}
  for (const k of ["actor", "repo", "head", "thread", "kind", "model", "arm", "job"] as const) {
    const [val, ok] = optStr(raw[k]); if (!ok) return err(`bad_${k}`, ev); strs[k] = val
  }
  const item = raw.item === undefined ? null : raw.item, attempt = raw.attempt === undefined ? null : raw.attempt
  if (item !== null && !isItemOrAttempt(item)) return err("bad_item", ev)
  if (attempt !== null && !isItemOrAttempt(attempt)) return err("bad_attempt", ev)
  if ((REQ_PR_EVENTS.has(ev) && (!strs.repo || pr === null)) || (REQ_TICKET_EVENTS.has(ev) && (!strs.repo || ticket === null))) return err("missing_required_fields", ev)
  return [{
    ts, event: ev, actor: strs.actor!, repo: strs.repo!, ticket, pr, head: strs.head!, thread: strs.thread!, item, attempt,
    kind: strs.kind!, model: strs.model!, arm: strs.arm!, data: raw.data ? { ...(raw.data as UnknownRecord) } : {}, v: vVal,
    ...(strs.job !== null ? { job: strs.job! } : {}), source: source && line !== null ? `${source}:${line}` : source
  }, null]
}

export function parse(lines: Iterable<string | Uint8Array>, opts?: ParseOptions): ParsedEventStream {
  const source = opts?.source ?? null, since = opts?.since ?? null, until = opts?.until ?? null
  const events: Array<CoercedEvent> = [], unk: Array<JournalUnknown> = [], decoder = new TextDecoder("utf-8", { fatal: true })
  let unreadable = 0, lineno = 0
  for (const raw of lines) {
    lineno += 1
    let text: string
    if (raw instanceof Uint8Array) { try { text = decoder.decode(raw) } catch { unreadable += 1; unk.push({ source, line: lineno, event: null, reason: "invalid_utf8" }); continue } }
    else if (typeof raw === "string") text = raw
    else { unreadable += 1; unk.push({ source, line: lineno, event: null, reason: "bad_line_type" }); continue }
    if (!text.trim()) continue
    let row: unknown
    try { row = JSON.parse(text) } catch { unreadable += 1; unk.push({ source, line: lineno, event: null, reason: "invalid_json" }); continue }
    if (isRecord(row)) { const rowTs = asFinite(row.ts); if (rowTs !== null && ((since !== null && rowTs < since) || (until !== null && rowTs > until))) continue }
    const [ev, issue] = coerceEvent(row, source, lineno)
    if (issue || !ev) { if (issue) { if (issue.reason === "not_a_mapping" || issue.reason === "missing_event" || issue.reason === "bad_ts") unreadable += 1; unk.push(issue) } continue }
    events.push(ev)
  }
  opts?.unknown?.push(...unk)
  return { events, unknown: unk, unreadable }
}

const validClaimData = (ev: CoercedEvent): boolean => {
  const d = ev.data, expires = asFinite(d.expires_at)
  return Boolean(ev.repo && ev.ticket !== null && typeof d.claim_id === "string" && d.claim_id && typeof d.action === "string" && CLAIM_ACTIONS.has(d.action) && typeof d.owner === "string" && Array.isArray(d.files) && d.files.every((p) => typeof p === "string") && expires !== null && expires > 0 && (!hasOwn(d, "hint") || (typeof d.hint === "string" && typeof d.reason === "string")))
}
const claimOwnerPr = (owner: string, repoL: string): number | null => { const m = CLAIM_OWNER_PR.exec(owner); return m?.[1] && m[2] && m[1].toLowerCase() === repoL ? Number.parseInt(m[2], 10) : null }
const stageFromLabels = (labels: unknown): string => {
  if (Array.isArray(labels)) for (const l of labels) if (typeof l === "string" && l.startsWith("stage:")) return l.slice(6) || "todo"
  return "todo"
}
const eventAttemptNum = (ev: CoercedEvent): number | null => isIntVal(ev.attempt) ? ev.attempt : typeof ev.attempt === "string" ? (TICKET_REQ_RE.exec(ev.attempt)?.[3] ? Number.parseInt(TICKET_REQ_RE.exec(ev.attempt)![3]!, 10) : null) : null
const runAliasKeys = (ev: CoercedEvent): Array<string> => {
  const keys: Array<string> = []
  if (typeof ev.attempt === "string" && ev.attempt) { keys.push(`a:${ev.attempt}`); const m = TICKET_REQ_RE.exec(ev.attempt); if (m?.[1] && m[2] && m[3]) keys.push(`rt:${m[1]}#${Number.parseInt(m[2], 10)}#${Number.parseInt(m[3], 10)}`) }
  else if (isIntVal(ev.attempt) && ev.repo && ev.ticket !== null) keys.push(`rt:${ev.repo}#${ev.ticket}#${ev.attempt}`)
  if (ev.thread) keys.push(`t:${ev.thread}`)
  if (ev.item !== null && ev.item !== "") keys.push(`i:${typeof ev.item === "number" ? "n" : "s"}:${ev.item}`)
  return keys
}

type Mutable<T> = { -readonly [K in keyof T]: T[K] }
type MutablePR = Omit<Mutable<PRView>, "heads"> & { heads: Array<string>; cap_head?: string | null }
type MutableTicket = Omit<Mutable<TicketView>, "labels" | "prs" | "merged_prs"> & { labels: Array<string>; prs: Array<number>; merged_prs: Array<number> }
type MutableRun = Mutable<RunView>
type MutableDecision = Mutable<DecisionView>
const isEventStreamInput = (v: unknown): v is ParsedEventStream => isRecord(v) && Array.isArray(v.events) && Array.isArray(v.unknown)

export function state(eventsInput: Iterable<unknown> | ParsedEventStream, opts?: StateOptions): JournalState {
  const now = opts?.now ?? null, stallMinutes = opts?.stallMinutes ?? 120.0
  const events: Iterable<unknown> = isEventStreamInput(eventsInput) ? eventsInput.events : eventsInput
  const unk: Array<JournalUnknown> = isEventStreamInput(eventsInput) ? [...eventsInput.unknown] : []
  const unreadable = isEventStreamInput(eventsInput) ? eventsInput.unreadable : 0

  const prs = new Map<string, MutablePR>(), tickets = new Map<string, MutableTicket>(), runs = new Map<string, MutableRun>(), runAliases = new Map<string, string>(), decisions = new Map<string, MutableDecision>()
  const findings: Array<UnknownRecord> = [], findingIdx = new Map<string, number>()
  const claimLatest = new Map<string, readonly [CoercedEvent, number]>(), claimCurrent = new Map<string, string>(), acqSeq = new Map<string, number>(), thSeq = new Map<string, number>(), thVal = new Map<string, unknown>(), mergedSeq = new Map<string, number>(), endedThreads = new Map<string, number>(), releasedIds = new Set<string>()

  const ensurePr = (repo: string, pr: number, ts: number): MutablePR => {
    const k = prKey(repo, pr); let r = prs.get(k)
    if (!r) { r = { repo, pr, status: "open", head: null, heads: [], base: null, landed_base: null, ticket: null, gate: null, gate_head: null, at_gate: false, round_cap: false, held_reason: null, merge_intent: false, partial: false, outside_lane: false, full_merged: false, merged_ts: null, actor: null, last_ts: ts }; prs.set(k, r) } else r.last_ts = Math.max(r.last_ts, ts)
    return r
  }
  const ensureTicket = (repo: string, ticket: number, ts: number): MutableTicket => {
    const k = ticketKey(repo, ticket); let r = tickets.get(k)
    if (!r) { r = { repo, ticket, stage: "todo", key: null, labels: [], attempt: null, open_attempt_ts: null, prs: [], merged_prs: [], partial_merges: 0, stalled: false, deferred: false, last_ts: ts }; tickets.set(k, r) } else r.last_ts = Math.max(r.last_ts, ts)
    return r
  }

  let seq = -1
  for (const raw of events) {
    seq += 1
    const [ev, issue] = coerceEvent(raw, null, seq)
    if (issue || !ev) { if (issue) unk.push(issue); continue }
    const name = ev.event, d = ev.data

    if (ev.repo && ev.pr !== null) {
      const k = prKey(ev.repo, ev.pr)
      if (MERGED_EVENTS.has(name)) {
        const r = ensurePr(ev.repo, ev.pr, ev.ts); r.status = "merged"; r.at_gate = false; r.round_cap = false; r.merge_intent = false
        if (ev.head) { r.head = ev.head; if (!r.heads.includes(ev.head)) r.heads.push(ev.head) }
        if (ev.ticket !== null) r.ticket = ev.ticket
        if (typeof d.base === "string") r.base = d.base; if (typeof d.landed_base === "string") r.landed_base = d.landed_base
        if (r.merged_ts === null) { r.merged_ts = ev.ts; r.actor = ev.actor }
        if (name === "partial_merged") r.partial = true; else { r.full_merged = true; if (name === "merged_outside_lane") r.outside_lane = true }
      } else if (name === "pr_closed") {
        const r = ensurePr(ev.repo, ev.pr, ev.ts); if (r.status !== "merged") { r.status = "closed"; r.at_gate = false; r.round_cap = false }
      } else if (PR_ACTIVE_EVENTS.has(name) && (!prs.has(k) || prs.get(k)?.status === "open")) {
        const r = ensurePr(ev.repo, ev.pr, ev.ts)
        if (ev.ticket !== null) r.ticket = ev.ticket; if (typeof d.base === "string") r.base = d.base
        let staleHead = false
        if (ev.head) {
          const isNew = !r.heads.includes(ev.head) || ((name === "pr_opened" || name === "pr_updated") && r.head !== ev.head)
          if (isNew) {
            if (r.head && r.head !== ev.head) { r.gate = null; r.gate_head = null; r.at_gate = false; r.held_reason = null; r.merge_intent = false }
            r.head = ev.head; if (!r.heads.includes(ev.head)) r.heads.push(ev.head)
          } else if (r.head && ev.head !== r.head) staleHead = true
        }
        if (!staleHead) {
          if (name === "gate_queued") { r.at_gate = true; r.gate_head = ev.head; r.gate = "queued" }
          else if ((name === "gate_verdict" || name === "gate" || name === "review") && ev.kind !== "prereview") {
            const v = d.verdict ? String(d.verdict).toUpperCase() : ""; if (v) { r.gate = v; r.gate_head = ev.head || r.head }
            if (r.at_gate && (!ev.head || !r.gate_head || ev.head === r.gate_head)) r.at_gate = false
            if (v === "PASS" && r.round_cap && (!ev.head || !r.cap_head || ev.head === r.cap_head)) r.round_cap = false
          } else if (GATE_CLEARS.has(name)) { r.at_gate = false; if (name === "gate_skipped") r.gate = "skipped" }
          if ((name === "merge_held" || name === "merge_hold") && typeof d.reason === "string") r.held_reason = d.reason
          else if (name === "merge_intent") r.merge_intent = true
        }
        if (name === "round_cap") { r.round_cap = true; r.cap_head = ev.head } else if (CAP_CLEARS.has(name)) r.round_cap = false
      }
    }

    if (ev.repo && ev.ticket !== null && TICKET_EVENTS.has(name)) {
      const tr = ensureTicket(ev.repo, ev.ticket, ev.ts)
      if (ev.pr !== null && !tr.prs.includes(ev.pr)) tr.prs.push(ev.pr)
      if (name === "ticket_opened") { tr.stage = stageFromLabels(d.labels); if (typeof d.key === "string") tr.key = d.key; if (Array.isArray(d.labels)) tr.labels = d.labels.filter((x): x is string => typeof x === "string") }
      else if (name === "ticket_stage" && typeof d.stage === "string" && d.stage) tr.stage = d.stage
      else if (name === "ticket_started") { tr.stage = "started"; tr.open_attempt_ts = ev.ts; tr.stalled = false; tr.deferred = false; if (isIntVal(ev.attempt)) tr.attempt = ev.attempt }
      else if (name === "start_deferred" || name === "start_refused") tr.deferred = true
      else if (name === "attempt_ended" || name === "card_stopped") {
        const evAtt = eventAttemptNum(ev)
        if (!(name === "attempt_ended" && evAtt !== null && tr.attempt !== null && evAtt !== tr.attempt)) {
          tr.open_attempt_ts = null
          const stS = (d.status ? String(d.status) : "").toLowerCase(), rsnS = (d.reason ? String(d.reason) : "").toLowerCase()
          if ((name === "attempt_ended" && (stS === "cut" || stS === "stalled")) || rsnS.includes("stall")) tr.stalled = true
          else if (name === "attempt_ended") tr.stalled = false
          if (tr.stage === "started" && (stS === "failed" || stS === "cut" || stS === "stalled")) tr.stage = "todo"
        }
      } else if (MERGED_EVENTS.has(name)) { tr.open_attempt_ts = null; tr.stalled = false; if (name === "partial_merged") tr.partial_merges += 1; if (ev.pr !== null && !tr.merged_prs.includes(ev.pr)) tr.merged_prs.push(ev.pr) }
      else if (name === "ticket_closed" || name === "issue_already_closed" || name === "ticket_abandoned") { tr.stage = name === "ticket_abandoned" ? "abandoned" : "closed"; tr.open_attempt_ts = null; tr.stalled = false }
    }

    if (RUN_EVENTS.has(name)) {
      const akeys = runAliasKeys(ev), matched: Array<string> = [], seenM = new Set<string>()
      for (const ak of akeys) { const tgt = runAliases.get(ak); if (tgt !== undefined && !seenM.has(tgt)) { seenM.add(tgt); matched.push(tgt) } }
      let rk: string | null = null
      if (matched.length > 0) {
        rk = matched.find((k) => !k.startsWith("item:") && !k.startsWith("thread:")) ?? matched[0]!
        for (const other of matched) if (other !== rk) {
          const orec = runs.get(other), keep = runs.get(rk); if (!orec || !keep) continue; runs.delete(other)
          keep.last_ts = Math.max(keep.last_ts, orec.last_ts)
          if (orec.started_ts !== null && (keep.started_ts === null || orec.started_ts < keep.started_ts)) keep.started_ts = orec.started_ts
          if (orec.ended_ts !== null && (keep.ended_ts === null || orec.ended_ts > keep.ended_ts)) keep.ended_ts = orec.ended_ts
          if ((RUN_STATUS_RANK[orec.status] ?? 0) > (RUN_STATUS_RANK[keep.status] ?? 0)) { keep.status = orec.status; if (orec.outcome !== null) keep.outcome = orec.outcome }
          keep.kind ??= orec.kind; keep.repo ??= orec.repo; keep.ticket ??= orec.ticket; keep.pr ??= orec.pr; keep.head ??= orec.head; keep.thread ??= orec.thread; keep.item ??= orec.item; keep.attempt ??= orec.attempt; keep.model ??= orec.model; keep.outcome ??= orec.outcome
          for (const [ak, av] of runAliases.entries()) if (av === other) runAliases.set(ak, rk)
        }
      } else rk = (typeof ev.attempt === "string" && ev.attempt) ? ev.attempt : ev.thread ? `thread:${ev.thread}` : (ev.item !== null && ev.item !== "") ? `item:${ev.item}` : (isIntVal(ev.attempt) && ev.repo && ev.ticket !== null) ? `ticket:${ev.repo}#${ev.ticket}:a${ev.attempt}` : null

      if (rk !== null) {
        let rrec = runs.get(rk)
        if (!rrec) { rrec = { run_id: rk, status: "queued", kind: null, repo: null, ticket: null, pr: null, head: null, thread: null, item: null, attempt: null, model: null, started_ts: null, ended_ts: null, outcome: null, last_ts: ev.ts }; runs.set(rk, rrec) }
        for (const k of akeys) runAliases.set(k, rk)
        rrec.last_ts = Math.max(rrec.last_ts, ev.ts)
        if (ev.kind !== null) rrec.kind = ev.kind; if (ev.repo !== null) rrec.repo = ev.repo; if (ev.ticket !== null) rrec.ticket = ev.ticket; if (ev.pr !== null) rrec.pr = ev.pr; if (ev.head !== null) rrec.head = ev.head; if (ev.thread !== null) rrec.thread = ev.thread; if (ev.item !== null) rrec.item = ev.item; if (ev.attempt !== null) rrec.attempt = ev.attempt; if (ev.model !== null) rrec.model = ev.model
        if (name === "enqueued" && rrec.status !== "running" && rrec.status !== "ended" && rrec.status !== "reaped") rrec.status = "queued"
        else if (name === "attempt_started" || name === "launched") { rrec.status = "running"; if (rrec.started_ts === null) rrec.started_ts = ev.ts }
        else if (name === "attempt_ended" || name === "job_ended" || name === "thread_ended" || name === "thread_archived") { rrec.status = "ended"; rrec.ended_ts = ev.ts; const ov = d.status || d.outcome; if (typeof ov === "string") rrec.outcome = ov }
        else if (name === "dropped" || name === "launch_failed" || name === "run_reaped") { rrec.status = name === "dropped" ? "dropped" : name === "launch_failed" ? "failed" : "reaped"; rrec.ended_ts = ev.ts; if (name === "run_reaped" && typeof d.reason === "string") rrec.outcome = d.reason }
      }
    }

    if (name === "claim") {
      if (!validClaimData(ev)) unk.push({ source: ev.source, line: seq, event: name, reason: "bad_claim_payload" })
      else {
        const cid = String(d.claim_id), act = String(d.action); claimLatest.set(cid, [ev, seq])
        if (act === "acquire" && ev.repo && ev.ticket !== null) { claimCurrent.set(claimKey(ev.repo, ev.ticket), cid); acqSeq.set(cid, seq); thSeq.set(cid, seq); thVal.set(cid, d.thread); releasedIds.delete(cid) }
        else if (act === "handover" && d.thread !== thVal.get(cid)) { thSeq.set(cid, seq); thVal.set(cid, d.thread) }
      }
    } else if (name === "claim_released") {
      if (typeof d.claim_id === "string" && d.claim_id) releasedIds.add(d.claim_id)
      else if (ev.repo && ev.ticket !== null) { const prev = claimCurrent.get(claimKey(ev.repo, ev.ticket)); if (prev !== undefined) releasedIds.add(prev) }
    } else if (MERGED_EVENTS.has(name) && ev.repo) {
      if (ev.pr !== null) mergedSeq.set(claimKey(ev.repo, ev.pr), seq)
      if (name !== "partial_merged" && ev.ticket !== null) mergedSeq.set(claimKey(ev.repo, ev.ticket), seq)
    } else if ((name === "thread_ended" || name === "attempt_ended") && ev.thread) {
      const sv = d.status || d.outcome; if (typeof sv === "string" && TERMINAL_STATUSES.has(sv)) endedThreads.set(ev.thread, seq)
    }

    if (name === "decision_queued" || name === "decision_raised" || name === "decision_shown" || name === "decision" || name === "decision_answered" || name === "decision_expired" || name === "decision_cleared") {
      const subj = strNE(d.subject) ?? strNE(ev.item)
      if (subj !== null) {
        const blank = (): MutableDecision => ({ subject: subj, status: "pending", title: null, default: null, deadline: null, answer: null, by: null, source: null, owner: null, since_ts: ev.ts, resolved_ts: null })
        let drec = decisions.get(subj); if (!drec) { drec = blank(); decisions.set(subj, drec) }
        if (name === "decision_queued" || name === "decision_raised" || name === "decision_shown") {
          if (drec.status !== "pending") { drec = blank(); decisions.set(subj, drec) }
          if (typeof d.title === "string") drec.title = d.title; if (typeof d.default === "string") drec.default = d.default; const dl = asFinite(d.deadline); if (dl !== null) drec.deadline = dl
        } else {
          drec.status = name === "decision" || name === "decision_answered" ? "answered" : name === "decision_expired" ? "expired" : "cleared"; drec.resolved_ts = ev.ts
          drec.answer = strNE(d.answer) ?? drec.answer; drec.by = strNE(d.by) ?? drec.by; drec.source = strNE(d.source) ?? drec.source
        }
      }
    } else if (name === "approval_wait_started") {
      const wid = strNE(d.wait_id) ?? strNE(ev.item)
      if (wid !== null) decisions.set(wid, { subject: wid, status: "pending", title: null, default: null, deadline: null, answer: null, by: null, source: null, owner: String(d.owner || "shyam").toLowerCase(), since_ts: ev.ts, resolved_ts: null })
    } else if (name === "approval_wait_ended") {
      const wid = strNE(d.wait_id) ?? strNE(ev.item), drec = wid !== null ? decisions.get(wid) : undefined
      if (drec) { drec.status = "answered"; drec.resolved_ts = ev.ts }
    }

    if (name === "gate_finding" && ev.repo && ev.pr !== null && ev.head) {
      if (isIntVal(d.finding_index)) findingIdx.set(`${ev.repo}#${ev.pr}#${ev.head}#${d.finding_index}`, findings.length)
      findings.push({ ...d, repo: ev.repo, pr: ev.pr, head: ev.head, ts: ev.ts })
    } else if (name === "gate_finding_label" && ev.repo && ev.pr !== null && ev.head && isIntVal(d.finding_index) && typeof d.mode === "string") {
      const pos = findingIdx.get(`${ev.repo}#${ev.pr}#${ev.head}#${d.finding_index}`); if (pos !== undefined && findings[pos]) findings[pos] = { ...findings[pos], mode: d.mode }
    }
  }

  const openPrs: Record<string, PRView> = {}, mergedPrs: Record<string, PRView> = {}, closedPrs: Record<string, PRView> = {}
  for (const [k, rec] of prs.entries()) {
    const { cap_head: _, ...rest } = rec, view: PRView = { ...rest, heads: [...rec.heads] }
    if (view.status === "merged") mergedPrs[k] = view; else if (view.status === "closed") closedPrs[k] = view; else openPrs[k] = view
  }
  const ticketViews: Record<string, TicketView> = {}
  for (const [k, rec] of tickets.entries()) {
    ticketViews[k] = { ...rec, labels: [...rec.labels], prs: [...rec.prs], merged_prs: [...rec.merged_prs], stalled: Boolean(rec.stalled || (now !== null && rec.open_attempt_ts !== null && now - rec.open_attempt_ts >= stallMinutes * 60.0)) }
  }
  const liveClaims: Record<string, ClaimView> = {}, staleClaims: Record<string, string> = {}
  for (const [ck, cid] of claimCurrent.entries()) {
    if (releasedIds.has(cid)) continue
    const latest = claimLatest.get(cid); if (!latest) continue
    const [cev] = latest, cd = cev.data, act = String(cd.action)
    if (act === "release" || (act === "stuck" && hasOwn(cd, "hint"))) continue
    const repoL = (cev.repo ?? "").toLowerCase(), acq = acqSeq.get(cid) ?? -1, cpr = isIntVal(cd.pr) ? cd.pr : claimOwnerPr(String(cd.owner), repoL), exp = Number(cd.expires_at)
    const stale = ((cev.ticket !== null && (mergedSeq.get(claimKey(repoL, cev.ticket)) ?? -1) > acq) || (cpr !== null && (mergedSeq.get(claimKey(repoL, cpr)) ?? -1) > acq)) ? "pr_merged"
      : (typeof cd.thread === "string" && cd.thread && !String(cd.owner).toLowerCase().startsWith("ticket:") && (endedThreads.get(cd.thread) ?? -1) > (thSeq.get(cid) ?? acq)) ? "thread_completed"
      : (now !== null && exp <= now) ? "lease_expired" : null
    if (stale !== null) { staleClaims[cid] = stale; continue }
    liveClaims[ck] = { claim_id: cid, repo: cev.repo ?? "", ticket: cev.ticket ?? 0, owner: String(cd.owner), files: [...(cd.files as Array<string>)], expires_at: exp, action: act, thread: typeof cd.thread === "string" ? cd.thread : null, pr: cpr, ts: cev.ts }
  }
  const runViews: Record<string, RunView> = {}; for (const [k, r] of runs.entries()) runViews[k] = { ...r }
  const decisionViews: Record<string, DecisionView> = {}; for (const [k, dc] of decisions.entries()) decisionViews[k] = { ...dc }
  return { open_prs: openPrs, merged_prs: mergedPrs, closed_prs: closedPrs, tickets: ticketViews, runs: runViews, claims: liveClaims, stale_claims: staleClaims, decisions: decisionViews, findings, unknown: unk, unreadable }
}

const filterRec = <T>(src: Readonly<Record<string, T>>, pred: (v: T) => boolean): Record<string, T> => {
  const out: Record<string, T> = {}; for (const [k, v] of Object.entries(src)) if (pred(v)) out[k] = v; return out
}
export const activeRuns = (st: JournalState): Record<string, RunView> => filterRec(st.runs, (r) => r.status === "queued" || r.status === "running")
export const queuedItems = (st: JournalState): Record<string, RunView> => filterRec(st.runs, (r) => r.status === "queued")
export const pendingDecisions = (st: JournalState): Record<string, DecisionView> => filterRec(st.decisions, (d) => d.status === "pending")
export const prsAtGate = (st: JournalState): Record<string, PRView> => filterRec(st.open_prs, (p) => p.at_gate)
export const roundCapPrs = (st: JournalState): Record<string, PRView> => filterRec(st.open_prs, (p) => p.round_cap)
export const stalledTickets = (st: JournalState): Record<string, TicketView> => filterRec(st.tickets, (t) => t.stalled)
const isJournalState = (v: unknown): v is JournalState => isRecord(v) && isRecord(v.open_prs) && isRecord(v.merged_prs) && isRecord(v.closed_prs) && isRecord(v.tickets)

export function recordMerge(eventsOrState: JournalState | Iterable<unknown>, repo: string, pr: number, head: string, opts?: RecordMergeOptions): CoercedEvent | null {
  if (typeof repo !== "string" || !REPO_RE.test(repo)) throw new Error(`invalid repo: ${String(repo)}`)
  if (!isIntVal(pr) || pr <= 0) throw new Error(`invalid pr: ${String(pr)}`)
  if (typeof head !== "string" || !head.trim()) throw new Error(`invalid head: ${String(head)}`)
  const tsNum = asFinite(opts?.ts ?? 0.0); if (tsNum === null || tsNum < 0) throw new Error(`invalid ts: ${String(opts?.ts)}`)
  const [tk, tkOk] = optPosInt(opts?.ticket ?? null, false); if (!tkOk) throw new Error(`invalid ticket: ${String(opts?.ticket)}`)
  const st = isJournalState(eventsOrState) ? eventsOrState : state(eventsOrState), existing = st.merged_prs[prKey(repo, pr)], partial = opts?.partial ?? false, outsideLane = opts?.outsideLane ?? false
  if ((partial && existing?.partial) || (!partial && existing?.full_merged)) return null
  const data: Record<string, string> = {}; if (opts?.base != null) data.base = opts.base; if (opts?.landedBase != null) data.landed_base = opts.landedBase
  return { ts: tsNum, event: partial ? "partial_merged" : outsideLane ? "merged_outside_lane" : "merged", actor: opts?.actor ?? "land", repo, ticket: tk, pr, head, thread: null, item: null, attempt: null, kind: null, model: null, arm: null, data, v: JOURNAL_SCHEMA_VERSION, source: null }
}

export function reconcile(jstate: JournalState, current: ReconcileInput): JournalState {
  const curPrs = current.open_prs ?? {}, curIssues = current.open_issues ?? {}, un = current.unsettled_threads
  const hasThread = (thr: string): boolean => !un ? false : un instanceof Set ? un.has(thr) : hasOwn(un, thr)
  const openPrs: Record<string, PRView> = {}
  for (const [k, info] of Object.entries(curPrs)) {
    if (!isRecord(info) || info.draft) continue
    const head = strNE(info.head), base = strNE(info.base) ?? "main", [tnum] = optPosInt(info.ticket, true), prev = jstate.open_prs[k]
    if (prev && head && prev.head === head && (!prev.base || prev.base === base)) openPrs[k] = { ...prev, status: "open", base, ticket: tnum ?? prev.ticket }
    else if (head) {
      const hi = keySplit(k), prevHeads = prev ? prev.heads : [], heads = !prev || !prevHeads.includes(head) ? [...prevHeads, head] : [...prevHeads]
      openPrs[k] = { repo: prev?.repo ?? hi[0], pr: prev?.pr ?? hi[1], status: "open", head, heads, base, landed_base: null, ticket: tnum ?? prev?.ticket ?? null, gate: null, gate_head: null, at_gate: false, round_cap: prev?.round_cap ?? false, held_reason: null, merge_intent: false, partial: false, outside_lane: false, full_merged: false, merged_ts: null, actor: null, last_ts: prev?.last_ts ?? 0.0 }
    }
  }
  const tickets: Record<string, TicketView> = {}
  for (const [k, tv] of Object.entries(jstate.tickets)) if (!hasOwn(curIssues, k)) tickets[k] = tv.stage === "closed" || tv.stage === "abandoned" ? tv : { ...tv, stage: "closed", open_attempt_ts: null, stalled: false }
  for (const [k, info] of Object.entries(curIssues)) {
    if (!isRecord(info)) continue
    const lbls = Array.isArray(info.labels) ? info.labels.filter((x): x is string => typeof x === "string") : [], prevT = jstate.tickets[k], tkey = strNE(info.key) ?? prevT?.key ?? null, stg = stageFromLabels(lbls)
    if (prevT) tickets[k] = { ...prevT, stage: stg, key: tkey, labels: lbls }
    else { const hi = keySplit(k); tickets[k] = { repo: hi[0], ticket: hi[1], stage: stg, key: tkey, labels: lbls, attempt: null, open_attempt_ts: null, prs: [], merged_prs: [], partial_merges: 0, stalled: false, deferred: false, last_ts: 0.0 } }
  }
  const runs: Record<string, RunView> = {}
  for (const [rk, rv] of Object.entries(jstate.runs)) runs[rk] = (!rv.thread || hasThread(rv.thread) || (rv.status !== "queued" && rv.status !== "running")) ? rv : { ...rv, status: "ended", outcome: rv.outcome || "settled" }
  return { ...jstate, open_prs: openPrs, tickets, runs }
}
const keySplit = (k: string): readonly [string, number] => { const i = k.lastIndexOf("#"); return i >= 0 ? [k.slice(0, i), Number.parseInt(k.slice(i + 1), 10)] : [k, 0] }

export const stateEffect = (events: Iterable<unknown> | ParsedEventStream, opts?: StateOptions): Effect.Effect<JournalState> => Effect.sync(() => state(events, opts))
