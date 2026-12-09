import { Effect, Schema } from "effect"
import { EVENT_KINDS, JOURNAL_SCHEMA_VERSION } from "./events.generated"
import { asNonEmptyString, isRecord, type UnknownRecord } from "./gate"

export const KNOWN_EVENTS: ReadonlySet<string> = new Set(EVENT_KINDS)

export const COMMON_FIELDS = [
  "repo",
  "ticket",
  "pr",
  "head",
  "thread",
  "item",
  "attempt",
  "kind",
  "model",
  "arm"
] as const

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

const REQ_PR_EVENTS: ReadonlySet<string> = new Set([
  "merged",
  "merged_outside_lane",
  "partial_merged",
  "pr_opened",
  "pr_updated",
  "pr_closed",
  "gate_verdict",
  "gate",
  "review"
])

const REQ_TICKET_EVENTS: ReadonlySet<string> = new Set([
  "ticket_opened",
  "ticket_started",
  "ticket_closed",
  "ticket_abandoned",
  "ticket_stage"
])

const RUN_STATUS_RANK: Readonly<Record<string, number>> = {
  queued: 0,
  running: 1,
  ended: 2,
  dropped: 2,
  failed: 2,
  reaped: 2
}

const GATE_CLEARS: ReadonlySet<string> = new Set([
  "merged",
  "merged_outside_lane",
  "partial_merged",
  "round_cap",
  "recut",
  "fix_sent",
  "fix",
  "gate_skipped"
])

const CAP_CLEARS: ReadonlySet<string> = new Set([
  "merged",
  "merged_outside_lane",
  "partial_merged",
  "gate_cap_waived",
  "recut"
])

const PR_ACTIVE_EVENTS: ReadonlySet<string> = new Set([
  "pr_opened",
  "pr_updated",
  "gate_queued",
  "gate_verdict",
  "gate",
  "review",
  "gate_finding",
  "gate_skipped",
  "gate_cap_waived",
  "prereview_queued",
  "prereview_findings",
  "prereview_skipped",
  "fix",
  "fix_sent",
  "fix_resent",
  "fix_skipped_owned",
  "fix_idle",
  "conflict_sent",
  "merge_intent",
  "merge_held",
  "merge_hold",
  "round_cap",
  "round_cap_extended",
  "scope_checked",
  "scope_read_failed",
  "scope_to_builder",
  "proof_run",
  "proof_fetch_failed",
  "proof_rescoped",
  "older_heads",
  "enqueued",
  "launched",
  "attempt_started",
  "attempt_ended",
  "job_ended",
  "dropped",
  "launch_failed",
  "recut",
  "refused",
  "resend",
  "stack_prepared",
  "stack_base_unreadable",
  "backstop_catch",
  "verdict_block_missing",
  "reviewer_token_missing"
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
  "run_reaped"
])

const CLAIM_ACTIONS: ReadonlySet<string> = new Set([
  "acquire",
  "handover",
  "stuck",
  "release"
])

const REPO_RE = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/
const TICKET_REQ_RE = /^ticket:([^#:\s]+)#(\d+):a(\d+)$/
const CLAIM_OWNER_PR =
  /^(?:check|fix|continue|prereview-fix|review|prereview|vote):([^#:\s]+)#(\d+)(?::|\s|$)/

export interface CoercedEvent {
  readonly ts: number
  readonly event: string
  readonly actor: string | null
  readonly repo: string | null
  readonly ticket: number | null
  readonly pr: number | null
  readonly head: string | null
  readonly thread: string | null
  readonly item: string | number | null
  readonly attempt: string | number | null
  readonly kind: string | null
  readonly model: string | null
  readonly arm: string | null
  readonly data: Readonly<UnknownRecord>
  readonly v: number
  readonly job?: string | null
  readonly source: string | null
}

export interface JournalUnknown {
  readonly source: string | null
  readonly line: number | null
  readonly event: string | null
  readonly reason: string
}

export interface ParsedEventStream {
  readonly events: ReadonlyArray<CoercedEvent>
  readonly unknown: ReadonlyArray<JournalUnknown>
  readonly unreadable: number
}

export const PRViewSchema = Schema.Struct({
  repo: Schema.String,
  pr: Schema.Int,
  status: Schema.String,
  head: Schema.NullOr(Schema.String),
  heads: Schema.Array(Schema.String),
  base: Schema.NullOr(Schema.String),
  landed_base: Schema.NullOr(Schema.String),
  ticket: Schema.NullOr(Schema.Int),
  gate: Schema.NullOr(Schema.String),
  gate_head: Schema.NullOr(Schema.String),
  at_gate: Schema.Boolean,
  round_cap: Schema.Boolean,
  held_reason: Schema.NullOr(Schema.String),
  merge_intent: Schema.Boolean,
  partial: Schema.Boolean,
  outside_lane: Schema.Boolean,
  full_merged: Schema.Boolean,
  merged_ts: Schema.NullOr(Schema.Number),
  actor: Schema.NullOr(Schema.String),
  last_ts: Schema.Number
})

export interface PRView {
  readonly repo: string
  readonly pr: number
  readonly status: string
  readonly head: string | null
  readonly heads: ReadonlyArray<string>
  readonly base: string | null
  readonly landed_base: string | null
  readonly ticket: number | null
  readonly gate: string | null
  readonly gate_head: string | null
  readonly at_gate: boolean
  readonly round_cap: boolean
  readonly held_reason: string | null
  readonly merge_intent: boolean
  readonly partial: boolean
  readonly outside_lane: boolean
  readonly full_merged: boolean
  readonly merged_ts: number | null
  readonly actor: string | null
  readonly last_ts: number
}

export interface TicketView {
  readonly repo: string
  readonly ticket: number
  readonly stage: string
  readonly key: string | null
  readonly labels: ReadonlyArray<string>
  readonly attempt: number | null
  readonly open_attempt_ts: number | null
  readonly prs: ReadonlyArray<number>
  readonly merged_prs: ReadonlyArray<number>
  readonly partial_merges: number
  readonly stalled: boolean
  readonly deferred: boolean
  readonly last_ts: number
}

export interface RunView {
  readonly run_id: string
  readonly status: string
  readonly kind: string | null
  readonly repo: string | null
  readonly ticket: number | null
  readonly pr: number | null
  readonly head: string | null
  readonly thread: string | null
  readonly item: string | number | null
  readonly attempt: string | number | null
  readonly model: string | null
  readonly started_ts: number | null
  readonly ended_ts: number | null
  readonly outcome: string | null
  readonly last_ts: number
}

export interface ClaimView {
  readonly claim_id: string
  readonly repo: string
  readonly ticket: number
  readonly owner: string
  readonly files: ReadonlyArray<string>
  readonly expires_at: number
  readonly action: string
  readonly thread: string | null
  readonly pr: number | null
  readonly ts: number
}

export interface DecisionView {
  readonly subject: string
  readonly status: string
  readonly title: string | null
  readonly default: string | null
  readonly deadline: number | null
  readonly answer: string | null
  readonly by: string | null
  readonly source: string | null
  readonly owner: string | null
  readonly since_ts: number
  readonly resolved_ts: number | null
}

export interface JournalState {
  readonly open_prs: Readonly<Record<string, PRView>>
  readonly merged_prs: Readonly<Record<string, PRView>>
  readonly closed_prs: Readonly<Record<string, PRView>>
  readonly tickets: Readonly<Record<string, TicketView>>
  readonly runs: Readonly<Record<string, RunView>>
  readonly claims: Readonly<Record<string, ClaimView>>
  readonly stale_claims: Readonly<Record<string, string>>
  readonly decisions: Readonly<Record<string, DecisionView>>
  readonly findings: ReadonlyArray<UnknownRecord>
  readonly unknown: ReadonlyArray<JournalUnknown>
  readonly unreadable: number
}

export interface ParseOptions {
  readonly source?: string | null
  readonly unknown?: Array<JournalUnknown>
  readonly since?: number | null
  readonly until?: number | null
}

export interface StateOptions {
  readonly now?: number | null
  readonly stallMinutes?: number
}

export interface RecordMergeOptions {
  readonly ticket?: number | null
  readonly base?: string | null
  readonly landedBase?: string | null
  readonly actor?: string
  readonly ts?: number
  readonly partial?: boolean
  readonly outsideLane?: boolean
}

export interface ReconcileInput {
  readonly open_prs?: Readonly<Record<string, UnknownRecord>> | null
  readonly open_issues?: Readonly<Record<string, UnknownRecord>> | null
  readonly unsettled_threads?: Readonly<Record<string, unknown>> | ReadonlySet<string> | null
}

export const prKey = (repo: string, pr: number): string => `${repo}#${pr}`
export const ticketKey = (repo: string, ticket: number): string => `${repo}#${ticket}`
export const claimKey = (repo: string, ticket: number): string => `${repo.toLowerCase()}#${ticket}`

const finiteNum = (val: unknown): number | null =>
  typeof val === "number" && Number.isFinite(val) ? val : null

const nonEmptyTrimmed = (val: unknown): string | null =>
  typeof val === "string" && val.trim().length > 0 ? val : null

const optStr = (val: unknown): readonly [string | null, boolean] => {
  if (val === undefined || val === null) return [null, true]
  return typeof val === "string" ? [val, true] : [null, false]
}

const optPosInt = (
  val: unknown,
  allowDigits = false
): readonly [number | null, boolean] => {
  if (val === undefined || val === null) return [null, true]
  if (typeof val === "number") {
    return Number.isInteger(val) && val > 0 ? [val, true] : [null, false]
  }
  if (allowDigits && typeof val === "string" && /^\d+$/.test(val)) {
    const num = Number.parseInt(val, 10)
    return num > 0 ? [num, true] : [null, false]
  }
  return [null, false]
}

const isIntVal = (val: unknown): val is number =>
  typeof val === "number" && Number.isInteger(val)

const isItemOrAttempt = (val: unknown): val is string | number =>
  typeof val === "string" || isIntVal(val)

const isCoercedEvent = (raw: unknown): raw is CoercedEvent =>
  isRecord(raw) &&
  typeof raw.v === "number" &&
  typeof raw.ts === "number" &&
  typeof raw.event === "string" &&
  Object.prototype.hasOwnProperty.call(raw, "actor") &&
  Object.prototype.hasOwnProperty.call(raw, "source") &&
  isRecord(raw.data)

export function coerceEvent(
  raw: unknown,
  source: string | null = null,
  line: number | null = null
): readonly [CoercedEvent | null, JournalUnknown | null] {
  const err = (reason: string, evName: string | null = null): readonly [null, JournalUnknown] => [
    null,
    { source, line, event: evName, reason }
  ]

  if (isCoercedEvent(raw)) {
    if (!KNOWN_EVENTS.has(raw.event)) return err("unknown_event", raw.event)
    if (
      (REQ_PR_EVENTS.has(raw.event) && (!raw.repo || raw.pr === null)) ||
      (REQ_TICKET_EVENTS.has(raw.event) && (!raw.repo || raw.ticket === null))
    ) {
      return err("missing_required_fields", raw.event)
    }
    return [raw, null]
  }

  if (!isRecord(raw)) return err("not_a_mapping")
  const ev = nonEmptyTrimmed(raw.event)
  if (ev === null) return err("missing_event")
  const ts = finiteNum(raw.ts)
  if (ts === null) return err("bad_ts", ev)
  if (!KNOWN_EVENTS.has(ev)) return err("unknown_event", ev)

  const rawData = raw.data
  if (rawData !== undefined && rawData !== null && !isRecord(rawData)) {
    return err("bad_data", ev)
  }

  const vVal = raw.v === undefined ? JOURNAL_SCHEMA_VERSION : raw.v
  if (!isIntVal(vVal)) return err("bad_version", ev)

  const [pr, prOk] = optPosInt(raw.pr, false)
  const [ticket, tkOk] = optPosInt(raw.ticket, true)
  if (!prOk || !tkOk) return err("bad_target_id", ev)

  const strKeys = ["actor", "repo", "head", "thread", "kind", "model", "arm", "job"] as const
  const strs: Record<(typeof strKeys)[number], string | null> = {
    actor: null,
    repo: null,
    head: null,
    thread: null,
    kind: null,
    model: null,
    arm: null,
    job: null
  }
  for (const k of strKeys) {
    const [val, ok] = optStr(raw[k])
    if (!ok) return err(`bad_${k}`, ev)
    strs[k] = val
  }

  const item = raw.item === undefined ? null : raw.item
  const attempt = raw.attempt === undefined ? null : raw.attempt
  if (item !== null && !isItemOrAttempt(item)) return err("bad_item", ev)
  if (attempt !== null && !isItemOrAttempt(attempt)) return err("bad_attempt", ev)

  if (
    (REQ_PR_EVENTS.has(ev) && (!strs.repo || pr === null)) ||
    (REQ_TICKET_EVENTS.has(ev) && (!strs.repo || ticket === null))
  ) {
    return err("missing_required_fields", ev)
  }

  return [
    {
      ts,
      event: ev,
      actor: strs.actor,
      repo: strs.repo,
      ticket,
      pr,
      head: strs.head,
      thread: strs.thread,
      item,
      attempt,
      kind: strs.kind,
      model: strs.model,
      arm: strs.arm,
      data: rawData ? { ...rawData } : {},
      v: vVal,
      ...(strs.job !== null ? { job: strs.job } : {}),
      source: source && line !== null ? `${source}:${line}` : source
    },
    null
  ]
}

export function parse(lines: Iterable<string | Uint8Array>, opts?: ParseOptions): ParsedEventStream {
  const source = opts?.source ?? null
  const since = opts?.since ?? null
  const until = opts?.until ?? null
  const events: Array<CoercedEvent> = []
  const unk: Array<JournalUnknown> = []
  let unreadable = 0
  const decoder = new TextDecoder("utf-8", { fatal: true })

  let lineno = 0
  for (const raw of lines) {
    lineno += 1
    let text: string
    if (raw instanceof Uint8Array) {
      try {
        text = decoder.decode(raw)
      } catch {
        unreadable += 1
        unk.push({ source, line: lineno, event: null, reason: "invalid_utf8" })
        continue
      }
    } else if (typeof raw === "string") {
      text = raw
    } else {
      unreadable += 1
      unk.push({ source, line: lineno, event: null, reason: "bad_line_type" })
      continue
    }

    if (text.trim().length === 0) continue

    let row: unknown
    try {
      row = JSON.parse(text)
    } catch {
      unreadable += 1
      unk.push({ source, line: lineno, event: null, reason: "invalid_json" })
      continue
    }

    if (isRecord(row)) {
      const rowTs = finiteNum(row.ts)
      if (rowTs !== null) {
        if ((since !== null && rowTs < since) || (until !== null && rowTs > until)) {
          continue
        }
      }
    }

    const [ev, issue] = coerceEvent(row, source, lineno)
    if (issue !== null || ev === null) {
      if (issue !== null) {
        if (
          issue.reason === "not_a_mapping" ||
          issue.reason === "missing_event" ||
          issue.reason === "bad_ts"
        ) {
          unreadable += 1
        }
        unk.push(issue)
      }
      continue
    }
    events.push(ev)
  }

  if (opts?.unknown) {
    opts.unknown.push(...unk)
  }
  return { events, unknown: unk, unreadable }
}

const validClaimData = (ev: CoercedEvent): boolean => {
  if (!ev.repo || ev.ticket === null) return false
  const d = ev.data
  const expires = finiteNum(d.expires_at)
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

const claimOwnerPr = (owner: string, repoLower: string): number | null => {
  const m = CLAIM_OWNER_PR.exec(owner)
  if (!m || !m[1] || !m[2]) return null
  return m[1].toLowerCase() === repoLower ? Number.parseInt(m[2], 10) : null
}

const stageFromLabels = (labels: unknown): string => {
  if (Array.isArray(labels)) {
    for (const lbl of labels) {
      if (typeof lbl === "string" && lbl.startsWith("stage:")) {
        const rest = lbl.slice("stage:".length)
        return rest.length > 0 ? rest : "todo"
      }
    }
  }
  return "todo"
}

const eventAttemptNum = (ev: CoercedEvent): number | null => {
  if (isIntVal(ev.attempt)) return ev.attempt
  if (typeof ev.attempt === "string") {
    const m = TICKET_REQ_RE.exec(ev.attempt)
    if (m && m[3]) return Number.parseInt(m[3], 10)
  }
  return null
}

const runAliasKeys = (ev: CoercedEvent): Array<string> => {
  const keys: Array<string> = []
  if (typeof ev.attempt === "string" && ev.attempt.length > 0) {
    keys.push(`a:${ev.attempt}`)
    const m = TICKET_REQ_RE.exec(ev.attempt)
    if (m && m[1] && m[2] && m[3]) {
      keys.push(`rt:${m[1]}#${Number.parseInt(m[2], 10)}#${Number.parseInt(m[3], 10)}`)
    }
  } else if (isIntVal(ev.attempt) && ev.repo && ev.ticket !== null) {
    keys.push(`rt:${ev.repo}#${ev.ticket}#${ev.attempt}`)
  }
  if (ev.thread) keys.push(`t:${ev.thread}`)
  if (ev.item !== null && ev.item !== "") {
    keys.push(`i:${typeof ev.item === "number" ? "n" : "s"}:${ev.item}`)
  }
  return keys
}

interface MutablePR {
  repo: string
  pr: number
  status: string
  head: string | null
  heads: Array<string>
  base: string | null
  landed_base: string | null
  ticket: number | null
  gate: string | null
  gate_head: string | null
  at_gate: boolean
  round_cap: boolean
  cap_head?: string | null
  held_reason: string | null
  merge_intent: boolean
  partial: boolean
  outside_lane: boolean
  full_merged: boolean
  merged_ts: number | null
  actor: string | null
  last_ts: number
}

interface MutableTicket {
  repo: string
  ticket: number
  stage: string
  key: string | null
  labels: Array<string>
  attempt: number | null
  open_attempt_ts: number | null
  prs: Array<number>
  merged_prs: Array<number>
  partial_merges: number
  stalled: boolean
  deferred: boolean
  last_ts: number
}

interface MutableRun {
  run_id: string
  status: string
  kind: string | null
  repo: string | null
  ticket: number | null
  pr: number | null
  head: string | null
  thread: string | null
  item: string | number | null
  attempt: string | number | null
  model: string | null
  started_ts: number | null
  ended_ts: number | null
  outcome: string | null
  last_ts: number
}

interface MutableDecision {
  subject: string
  status: string
  title: string | null
  default: string | null
  deadline: number | null
  answer: string | null
  by: string | null
  source: string | null
  owner: string | null
  since_ts: number
  resolved_ts: number | null
}

const isEventStreamInput = (v: unknown): v is ParsedEventStream =>
  isRecord(v) && Array.isArray(v.events) && Array.isArray(v.unknown)

export function state(
  eventsInput: Iterable<unknown> | ParsedEventStream,
  opts?: StateOptions
): JournalState {
  const now = opts?.now ?? null
  const stallMinutes = opts?.stallMinutes ?? 120.0
  const events: Iterable<unknown> = isEventStreamInput(eventsInput)
    ? eventsInput.events
    : eventsInput
  const unk: Array<JournalUnknown> = isEventStreamInput(eventsInput)
    ? [...eventsInput.unknown]
    : []
  const unreadable = isEventStreamInput(eventsInput) ? eventsInput.unreadable : 0

  const prs = new Map<string, MutablePR>()
  const tickets = new Map<string, MutableTicket>()
  const runs = new Map<string, MutableRun>()
  const runAliases = new Map<string, string>()
  const decisions = new Map<string, MutableDecision>()
  const findings: Array<UnknownRecord> = []
  const findingIdx = new Map<string, number>()

  const claimLatest = new Map<string, readonly [CoercedEvent, number]>()
  const claimCurrent = new Map<string, string>()
  const acqSeq = new Map<string, number>()
  const thSeq = new Map<string, number>()
  const thVal = new Map<string, unknown>()
  const mergedSeq = new Map<string, number>()
  const endedThreads = new Map<string, number>()
  const releasedIds = new Set<string>()

  const ensurePr = (repo: string, pr: number, ts: number): MutablePR => {
    const k = prKey(repo, pr)
    let rec = prs.get(k)
    if (!rec) {
      rec = {
        repo,
        pr,
        status: "open",
        head: null,
        heads: [],
        base: null,
        landed_base: null,
        ticket: null,
        gate: null,
        gate_head: null,
        at_gate: false,
        round_cap: false,
        held_reason: null,
        merge_intent: false,
        partial: false,
        outside_lane: false,
        full_merged: false,
        merged_ts: null,
        actor: null,
        last_ts: ts
      }
      prs.set(k, rec)
    } else {
      rec.last_ts = Math.max(rec.last_ts, ts)
    }
    return rec
  }

  const ensureTicket = (repo: string, ticket: number, ts: number): MutableTicket => {
    const k = ticketKey(repo, ticket)
    let rec = tickets.get(k)
    if (!rec) {
      rec = {
        repo,
        ticket,
        stage: "todo",
        key: null,
        labels: [],
        attempt: null,
        open_attempt_ts: null,
        prs: [],
        merged_prs: [],
        partial_merges: 0,
        stalled: false,
        deferred: false,
        last_ts: ts
      }
      tickets.set(k, rec)
    } else {
      rec.last_ts = Math.max(rec.last_ts, ts)
    }
    return rec
  }

  let seq = -1
  for (const raw of events) {
    seq += 1
    const [ev, issue] = coerceEvent(raw, null, seq)
    if (issue !== null || ev === null) {
      if (issue !== null) unk.push(issue)
      continue
    }

    const name = ev.event
    const d = ev.data

    if (ev.repo && ev.pr !== null) {
      const k = prKey(ev.repo, ev.pr)
      if (MERGED_EVENTS.has(name)) {
        const rec = ensurePr(ev.repo, ev.pr, ev.ts)
        rec.status = "merged"
        rec.at_gate = false
        rec.round_cap = false
        rec.merge_intent = false
        if (ev.head) {
          rec.head = ev.head
          if (!rec.heads.includes(ev.head)) rec.heads.push(ev.head)
        }
        if (ev.ticket !== null) rec.ticket = ev.ticket
        if (typeof d.base === "string") rec.base = d.base
        if (typeof d.landed_base === "string") rec.landed_base = d.landed_base
        if (rec.merged_ts === null) {
          rec.merged_ts = ev.ts
          rec.actor = ev.actor
        }
        if (name === "partial_merged") {
          rec.partial = true
        } else {
          rec.full_merged = true
          if (name === "merged_outside_lane") rec.outside_lane = true
        }
      } else if (name === "pr_closed") {
        const rec = ensurePr(ev.repo, ev.pr, ev.ts)
        if (rec.status !== "merged") {
          rec.status = "closed"
          rec.at_gate = false
          rec.round_cap = false
        }
      } else if (
        PR_ACTIVE_EVENTS.has(name) &&
        (prs.get(k) === undefined || prs.get(k)?.status === "open")
      ) {
        const rec = ensurePr(ev.repo, ev.pr, ev.ts)
        if (ev.ticket !== null) rec.ticket = ev.ticket
        if (typeof d.base === "string") rec.base = d.base
        let staleHead = false
        if (ev.head) {
          const isNew =
            !rec.heads.includes(ev.head) ||
            ((name === "pr_opened" || name === "pr_updated") && rec.head !== ev.head)
          if (isNew) {
            if (rec.head && rec.head !== ev.head) {
              rec.gate = null
              rec.gate_head = null
              rec.at_gate = false
              rec.held_reason = null
              rec.merge_intent = false
            }
            rec.head = ev.head
            if (!rec.heads.includes(ev.head)) rec.heads.push(ev.head)
          } else if (rec.head && ev.head !== rec.head) {
            staleHead = true
          }
        }
        if (!staleHead) {
          if (name === "gate_queued") {
            rec.at_gate = true
            rec.gate_head = ev.head
            rec.gate = "queued"
          } else if (
            (name === "gate_verdict" || name === "gate" || name === "review") &&
            ev.kind !== "prereview"
          ) {
            const rawVerdict = d.verdict
            const verdict = rawVerdict ? String(rawVerdict).toUpperCase() : ""
            if (verdict) {
              rec.gate = verdict
              rec.gate_head = ev.head || rec.head
            }
            if (rec.at_gate && (!ev.head || !rec.gate_head || ev.head === rec.gate_head)) {
              rec.at_gate = false
            }
            if (
              verdict === "PASS" &&
              rec.round_cap &&
              (!ev.head || !rec.cap_head || ev.head === rec.cap_head)
            ) {
              rec.round_cap = false
            }
          } else if (GATE_CLEARS.has(name)) {
            rec.at_gate = false
            if (name === "gate_skipped") rec.gate = "skipped"
          }
          if ((name === "merge_held" || name === "merge_hold") && typeof d.reason === "string") {
            rec.held_reason = d.reason
          } else if (name === "merge_intent") {
            rec.merge_intent = true
          }
        }
        if (name === "round_cap") {
          rec.round_cap = true
          rec.cap_head = ev.head
        } else if (CAP_CLEARS.has(name)) {
          rec.round_cap = false
        }
      }
    }

    if (ev.repo && ev.ticket !== null && TICKET_EVENTS.has(name)) {
      const trec = ensureTicket(ev.repo, ev.ticket, ev.ts)
      if (ev.pr !== null && !trec.prs.includes(ev.pr)) trec.prs.push(ev.pr)
      if (name === "ticket_opened") {
        trec.stage = stageFromLabels(d.labels)
        if (typeof d.key === "string") trec.key = d.key
        if (Array.isArray(d.labels)) {
          trec.labels = d.labels.filter((x): x is string => typeof x === "string")
        }
      } else if (name === "ticket_stage" && typeof d.stage === "string" && d.stage.length > 0) {
        trec.stage = d.stage
      } else if (name === "ticket_started") {
        trec.stage = "started"
        trec.open_attempt_ts = ev.ts
        trec.stalled = false
        trec.deferred = false
        if (isIntVal(ev.attempt)) trec.attempt = ev.attempt
      } else if (name === "start_deferred" || name === "start_refused") {
        trec.deferred = true
      } else if (name === "attempt_ended" || name === "card_stopped") {
        const evAtt = eventAttemptNum(ev)
        if (!(name === "attempt_ended" && evAtt !== null && trec.attempt !== null && evAtt !== trec.attempt)) {
          trec.open_attempt_ts = null
          const stStr = (d.status ? String(d.status) : "").toLowerCase()
          const rsnStr = (d.reason ? String(d.reason) : "").toLowerCase()
          if (
            (name === "attempt_ended" && (stStr === "cut" || stStr === "stalled")) ||
            rsnStr.includes("stall")
          ) {
            trec.stalled = true
          } else if (name === "attempt_ended") {
            trec.stalled = false
          }
          if (
            trec.stage === "started" &&
            (stStr === "failed" || stStr === "cut" || stStr === "stalled")
          ) {
            trec.stage = "todo"
          }
        }
      } else if (MERGED_EVENTS.has(name)) {
        trec.open_attempt_ts = null
        trec.stalled = false
        if (name === "partial_merged") trec.partial_merges += 1
        if (ev.pr !== null && !trec.merged_prs.includes(ev.pr)) trec.merged_prs.push(ev.pr)
      } else if (
        name === "ticket_closed" ||
        name === "issue_already_closed" ||
        name === "ticket_abandoned"
      ) {
        trec.stage = name === "ticket_abandoned" ? "abandoned" : "closed"
        trec.open_attempt_ts = null
        trec.stalled = false
      }
    }

    if (RUN_EVENTS.has(name)) {
      const akeys = runAliasKeys(ev)
      const matched: Array<string> = []
      const seenMatched = new Set<string>()
      for (const ak of akeys) {
        const target = runAliases.get(ak)
        if (target !== undefined && !seenMatched.has(target)) {
          seenMatched.add(target)
          matched.push(target)
        }
      }

      let rk: string | null = null
      if (matched.length > 0) {
        const primary =
          matched.find((k) => !k.startsWith("item:") && !k.startsWith("thread:")) ?? matched[0]!
        rk = primary
        for (const other of matched) {
          if (other === primary) continue
          const orec = runs.get(other)
          const keep = runs.get(primary)
          if (!orec || !keep) continue
          runs.delete(other)
          keep.last_ts = Math.max(keep.last_ts, orec.last_ts)
          if (
            orec.started_ts !== null &&
            (keep.started_ts === null || orec.started_ts < keep.started_ts)
          ) {
            keep.started_ts = orec.started_ts
          }
          if (orec.ended_ts !== null && (keep.ended_ts === null || orec.ended_ts > keep.ended_ts)) {
            keep.ended_ts = orec.ended_ts
          }
          if ((RUN_STATUS_RANK[orec.status] ?? 0) > (RUN_STATUS_RANK[keep.status] ?? 0)) {
            keep.status = orec.status
            if (orec.outcome !== null) keep.outcome = orec.outcome
          }
          if (keep.kind === null && orec.kind !== null) keep.kind = orec.kind
          if (keep.repo === null && orec.repo !== null) keep.repo = orec.repo
          if (keep.ticket === null && orec.ticket !== null) keep.ticket = orec.ticket
          if (keep.pr === null && orec.pr !== null) keep.pr = orec.pr
          if (keep.head === null && orec.head !== null) keep.head = orec.head
          if (keep.thread === null && orec.thread !== null) keep.thread = orec.thread
          if (keep.item === null && orec.item !== null) keep.item = orec.item
          if (keep.attempt === null && orec.attempt !== null) keep.attempt = orec.attempt
          if (keep.model === null && orec.model !== null) keep.model = orec.model
          if (keep.outcome === null && orec.outcome !== null) keep.outcome = orec.outcome
          for (const [ak, av] of runAliases.entries()) {
            if (av === other) runAliases.set(ak, primary)
          }
        }
      } else {
        if (typeof ev.attempt === "string" && ev.attempt.length > 0) {
          rk = ev.attempt
        } else if (ev.thread) {
          rk = `thread:${ev.thread}`
        } else if (ev.item !== null && ev.item !== "") {
          rk = `item:${ev.item}`
        } else if (isIntVal(ev.attempt) && ev.repo && ev.ticket !== null) {
          rk = `ticket:${ev.repo}#${ev.ticket}:a${ev.attempt}`
        }
      }

      if (rk !== null) {
        let rrec = runs.get(rk)
        if (!rrec) {
          rrec = {
            run_id: rk,
            status: "queued",
            kind: null,
            repo: null,
            ticket: null,
            pr: null,
            head: null,
            thread: null,
            item: null,
            attempt: null,
            model: null,
            started_ts: null,
            ended_ts: null,
            outcome: null,
            last_ts: ev.ts
          }
          runs.set(rk, rrec)
        }
        for (const k of akeys) runAliases.set(k, rk)
        rrec.last_ts = Math.max(rrec.last_ts, ev.ts)
        if (ev.kind !== null) rrec.kind = ev.kind
        if (ev.repo !== null) rrec.repo = ev.repo
        if (ev.ticket !== null) rrec.ticket = ev.ticket
        if (ev.pr !== null) rrec.pr = ev.pr
        if (ev.head !== null) rrec.head = ev.head
        if (ev.thread !== null) rrec.thread = ev.thread
        if (ev.item !== null) rrec.item = ev.item
        if (ev.attempt !== null) rrec.attempt = ev.attempt
        if (ev.model !== null) rrec.model = ev.model

        if (
          name === "enqueued" &&
          rrec.status !== "running" &&
          rrec.status !== "ended" &&
          rrec.status !== "reaped"
        ) {
          rrec.status = "queued"
        } else if (name === "attempt_started" || name === "launched") {
          rrec.status = "running"
          if (rrec.started_ts === null) rrec.started_ts = ev.ts
        } else if (
          name === "attempt_ended" ||
          name === "job_ended" ||
          name === "thread_ended" ||
          name === "thread_archived"
        ) {
          rrec.status = "ended"
          rrec.ended_ts = ev.ts
          const outVal = d.status || d.outcome
          if (typeof outVal === "string") rrec.outcome = outVal
        } else if (name === "dropped" || name === "launch_failed" || name === "run_reaped") {
          rrec.status =
            name === "dropped" ? "dropped" : name === "launch_failed" ? "failed" : "reaped"
          rrec.ended_ts = ev.ts
          if (name === "run_reaped" && typeof d.reason === "string") {
            rrec.outcome = d.reason
          }
        }
      }
    }

    if (name === "claim") {
      if (!validClaimData(ev)) {
        unk.push({ source: ev.source, line: seq, event: name, reason: "bad_claim_payload" })
      } else {
        const cid = String(d.claim_id)
        const act = String(d.action)
        claimLatest.set(cid, [ev, seq])
        if (act === "acquire" && ev.repo && ev.ticket !== null) {
          claimCurrent.set(claimKey(ev.repo, ev.ticket), cid)
          acqSeq.set(cid, seq)
          thSeq.set(cid, seq)
          thVal.set(cid, d.thread)
          releasedIds.delete(cid)
        } else if (act === "handover" && d.thread !== thVal.get(cid)) {
          thSeq.set(cid, seq)
          thVal.set(cid, d.thread)
        }
      }
    } else if (name === "claim_released") {
      const relCid = d.claim_id
      if (typeof relCid === "string" && relCid.length > 0) {
        releasedIds.add(relCid)
      } else if (ev.repo && ev.ticket !== null) {
        const prev = claimCurrent.get(claimKey(ev.repo, ev.ticket))
        if (prev !== undefined) releasedIds.add(prev)
      }
    } else if (MERGED_EVENTS.has(name) && ev.repo) {
      if (ev.pr !== null) mergedSeq.set(claimKey(ev.repo, ev.pr), seq)
      if (name !== "partial_merged" && ev.ticket !== null) {
        mergedSeq.set(claimKey(ev.repo, ev.ticket), seq)
      }
    } else if ((name === "thread_ended" || name === "attempt_ended") && ev.thread) {
      const stVal = d.status || d.outcome
      if (typeof stVal === "string" && TERMINAL_STATUSES.has(stVal)) {
        endedThreads.set(ev.thread, seq)
      }
    }

    if (
      name === "decision_queued" ||
      name === "decision_raised" ||
      name === "decision_shown" ||
      name === "decision" ||
      name === "decision_answered" ||
      name === "decision_expired" ||
      name === "decision_cleared"
    ) {
      const subj = nonEmptyTrimmed(d.subject) ?? nonEmptyTrimmed(ev.item)
      if (subj !== null) {
        let drec = decisions.get(subj)
        if (!drec) {
          drec = {
            subject: subj,
            status: "pending",
            title: null,
            default: null,
            deadline: null,
            answer: null,
            by: null,
            source: null,
            owner: null,
            since_ts: ev.ts,
            resolved_ts: null
          }
          decisions.set(subj, drec)
        }
        if (
          name === "decision_queued" ||
          name === "decision_raised" ||
          name === "decision_shown"
        ) {
          if (drec.status !== "pending") {
            drec = {
              subject: subj,
              status: "pending",
              title: null,
              default: null,
              deadline: null,
              answer: null,
              by: null,
              source: null,
              owner: null,
              since_ts: ev.ts,
              resolved_ts: null
            }
            decisions.set(subj, drec)
          }
          if (typeof d.title === "string") drec.title = d.title
          if (typeof d.default === "string") drec.default = d.default
          const dl = finiteNum(d.deadline)
          if (dl !== null) drec.deadline = dl
        } else {
          drec.status =
            name === "decision" || name === "decision_answered"
              ? "answered"
              : name === "decision_expired"
                ? "expired"
                : "cleared"
          drec.resolved_ts = ev.ts
          const ans = nonEmptyTrimmed(d.answer)
          if (ans !== null) drec.answer = ans
          const by = nonEmptyTrimmed(d.by)
          if (by !== null) drec.by = by
          const src = nonEmptyTrimmed(d.source)
          if (src !== null) drec.source = src
        }
      }
    } else if (name === "approval_wait_started") {
      const wid = nonEmptyTrimmed(d.wait_id) ?? nonEmptyTrimmed(ev.item)
      if (wid !== null) {
        decisions.set(wid, {
          subject: wid,
          status: "pending",
          title: null,
          default: null,
          deadline: null,
          answer: null,
          by: null,
          source: null,
          owner: String(d.owner || "shyam").toLowerCase(),
          since_ts: ev.ts,
          resolved_ts: null
        })
      }
    } else if (name === "approval_wait_ended") {
      const wid = nonEmptyTrimmed(d.wait_id) ?? nonEmptyTrimmed(ev.item)
      if (wid !== null) {
        const drec = decisions.get(wid)
        if (drec) {
          drec.status = "answered"
          drec.resolved_ts = ev.ts
        }
      }
    }

    if (name === "gate_finding" && ev.repo && ev.pr !== null && ev.head) {
      const fi = d.finding_index
      if (isIntVal(fi)) {
        findingIdx.set(`${ev.repo}#${ev.pr}#${ev.head}#${fi}`, findings.length)
      }
      findings.push({
        ...d,
        repo: ev.repo,
        pr: ev.pr,
        head: ev.head,
        ts: ev.ts
      })
    } else if (name === "gate_finding_label" && ev.repo && ev.pr !== null && ev.head) {
      const fi = d.finding_index
      const mode = d.mode
      if (isIntVal(fi) && typeof mode === "string") {
        const pos = findingIdx.get(`${ev.repo}#${ev.pr}#${ev.head}#${fi}`)
        if (pos !== undefined && findings[pos] !== undefined) {
          findings[pos] = { ...findings[pos], mode }
        }
      }
    }
  }

  const openPrs: Record<string, PRView> = {}
  const mergedPrs: Record<string, PRView> = {}
  const closedPrs: Record<string, PRView> = {}
  for (const [key, rec] of prs.entries()) {
    const { cap_head: _capHead, ...rest } = rec
    const view: PRView = { ...rest, heads: [...rec.heads] }
    if (view.status === "merged") mergedPrs[key] = view
    else if (view.status === "closed") closedPrs[key] = view
    else openPrs[key] = view
  }

  const ticketViews: Record<string, TicketView> = {}
  for (const [key, rec] of tickets.entries()) {
    const stalled = Boolean(
      rec.stalled ||
        (now !== null &&
          rec.open_attempt_ts !== null &&
          now - rec.open_attempt_ts >= stallMinutes * 60.0)
    )
    ticketViews[key] = {
      ...rec,
      labels: [...rec.labels],
      prs: [...rec.prs],
      merged_prs: [...rec.merged_prs],
      stalled
    }
  }

  const liveClaims: Record<string, ClaimView> = {}
  const staleClaims: Record<string, string> = {}
  for (const [ckey, cid] of claimCurrent.entries()) {
    if (releasedIds.has(cid)) continue
    const latest = claimLatest.get(cid)
    if (!latest) continue
    const [cev] = latest
    const cd = cev.data
    const act = String(cd.action)
    if (act === "release" || (act === "stuck" && Object.prototype.hasOwnProperty.call(cd, "hint"))) {
      continue
    }
    const repoL = (cev.repo ?? "").toLowerCase()
    const acq = acqSeq.get(cid) ?? -1
    const cpr = isIntVal(cd.pr) ? cd.pr : claimOwnerPr(String(cd.owner), repoL)
    let stale: string | null = null
    if (
      (cev.ticket !== null && (mergedSeq.get(claimKey(repoL, cev.ticket)) ?? -1) > acq) ||
      (cpr !== null && (mergedSeq.get(claimKey(repoL, cpr)) ?? -1) > acq)
    ) {
      stale = "pr_merged"
    } else if (
      typeof cd.thread === "string" &&
      cd.thread.length > 0 &&
      !String(cd.owner).toLowerCase().startsWith("ticket:") &&
      (endedThreads.get(cd.thread) ?? -1) > (thSeq.get(cid) ?? acq)
    ) {
      stale = "thread_completed"
    }
    const expiresAt = Number(cd.expires_at)
    if (stale === null && now !== null && expiresAt <= now) {
      stale = "lease_expired"
    }
    if (stale !== null) {
      staleClaims[cid] = stale
      continue
    }
    liveClaims[ckey] = {
      claim_id: cid,
      repo: cev.repo ?? "",
      ticket: cev.ticket ?? 0,
      owner: String(cd.owner),
      files: [...(cd.files as Array<string>)],
      expires_at: expiresAt,
      action: act,
      thread: typeof cd.thread === "string" ? cd.thread : null,
      pr: cpr,
      ts: cev.ts
    }
  }

  const runViews: Record<string, RunView> = {}
  for (const [k, r] of runs.entries()) runViews[k] = { ...r }

  const decisionViews: Record<string, DecisionView> = {}
  for (const [k, dec] of decisions.entries()) decisionViews[k] = { ...dec }

  return {
    open_prs: openPrs,
    merged_prs: mergedPrs,
    closed_prs: closedPrs,
    tickets: ticketViews,
    runs: runViews,
    claims: liveClaims,
    stale_claims: staleClaims,
    decisions: decisionViews,
    findings,
    unknown: unk,
    unreadable
  }
}

export function activeRuns(st: JournalState): Record<string, RunView> {
  const out: Record<string, RunView> = {}
  for (const [k, r] of Object.entries(st.runs)) {
    if (r.status === "queued" || r.status === "running") out[k] = r
  }
  return out
}

export function queuedItems(st: JournalState): Record<string, RunView> {
  const out: Record<string, RunView> = {}
  for (const [k, r] of Object.entries(st.runs)) {
    if (r.status === "queued") out[k] = r
  }
  return out
}

export function pendingDecisions(st: JournalState): Record<string, DecisionView> {
  const out: Record<string, DecisionView> = {}
  for (const [k, d] of Object.entries(st.decisions)) {
    if (d.status === "pending") out[k] = d
  }
  return out
}

export function prsAtGate(st: JournalState): Record<string, PRView> {
  const out: Record<string, PRView> = {}
  for (const [k, p] of Object.entries(st.open_prs)) {
    if (p.at_gate) out[k] = p
  }
  return out
}

export function roundCapPrs(st: JournalState): Record<string, PRView> {
  const out: Record<string, PRView> = {}
  for (const [k, p] of Object.entries(st.open_prs)) {
    if (p.round_cap) out[k] = p
  }
  return out
}

export function stalledTickets(st: JournalState): Record<string, TicketView> {
  const out: Record<string, TicketView> = {}
  for (const [k, t] of Object.entries(st.tickets)) {
    if (t.stalled) out[k] = t
  }
  return out
}

const isJournalState = (v: unknown): v is JournalState =>
  isRecord(v) &&
  isRecord(v.open_prs) &&
  isRecord(v.merged_prs) &&
  isRecord(v.closed_prs) &&
  isRecord(v.tickets)

export function recordMerge(
  eventsOrState: JournalState | Iterable<unknown>,
  repo: string,
  pr: number,
  head: string,
  opts?: RecordMergeOptions
): CoercedEvent | null {
  if (typeof repo !== "string" || !REPO_RE.test(repo)) {
    throw new Error(`invalid repo: ${String(repo)}`)
  }
  if (!isIntVal(pr) || pr <= 0) {
    throw new Error(`invalid pr: ${String(pr)}`)
  }
  if (typeof head !== "string" || head.trim().length === 0) {
    throw new Error(`invalid head: ${String(head)}`)
  }
  const ts = opts?.ts ?? 0.0
  const tsNum = finiteNum(ts)
  if (tsNum === null || tsNum < 0) {
    throw new Error(`invalid ts: ${String(ts)}`)
  }
  const [tk, tkOk] = optPosInt(opts?.ticket ?? null, false)
  if (!tkOk) {
    throw new Error(`invalid ticket: ${String(opts?.ticket)}`)
  }

  const st = isJournalState(eventsOrState) ? eventsOrState : state(eventsOrState)
  const existing = st.merged_prs[prKey(repo, pr)]
  const partial = opts?.partial ?? false
  const outsideLane = opts?.outsideLane ?? false

  if (
    (partial && existing !== undefined && existing.partial) ||
    (!partial && existing !== undefined && existing.full_merged)
  ) {
    return null
  }

  const evName = partial ? "partial_merged" : outsideLane ? "merged_outside_lane" : "merged"
  const data: Record<string, string> = {}
  if (opts?.base !== undefined && opts.base !== null) data.base = opts.base
  if (opts?.landedBase !== undefined && opts.landedBase !== null) data.landed_base = opts.landedBase

  return {
    ts: tsNum,
    event: evName,
    actor: opts?.actor ?? "land",
    repo,
    ticket: tk,
    pr,
    head,
    thread: null,
    item: null,
    attempt: null,
    kind: null,
    model: null,
    arm: null,
    data,
    v: JOURNAL_SCHEMA_VERSION,
    source: null
  }
}

export function reconcile(jstate: JournalState, current: ReconcileInput): JournalState {
  const curPrs = current.open_prs ?? {}
  const curIssues = current.open_issues ?? {}
  const unsettledRaw = current.unsettled_threads
  const hasThread = (thr: string): boolean => {
    if (!unsettledRaw) return false
    if (unsettledRaw instanceof Set) return unsettledRaw.has(thr)
    return Object.prototype.hasOwnProperty.call(unsettledRaw, thr)
  }

  const openPrs: Record<string, PRView> = {}
  for (const [key, info] of Object.entries(curPrs)) {
    if (!isRecord(info) || info.draft) continue
    const head = nonEmptyTrimmed(info.head)
    const base = nonEmptyTrimmed(info.base) ?? "main"
    const [tnum] = optPosInt(info.ticket, true)
    const prev = jstate.open_prs[key]
    if (prev !== undefined && head && prev.head === head && (!prev.base || prev.base === base)) {
      openPrs[key] = {
        ...prev,
        status: "open",
        base,
        ticket: tnum !== null ? tnum : prev.ticket
      }
    } else if (head) {
      const hashIdx = key.lastIndexOf("#")
      const repo = hashIdx >= 0 ? key.slice(0, hashIdx) : key
      const prNum = hashIdx >= 0 ? Number.parseInt(key.slice(hashIdx + 1), 10) : 0
      const prevHeads = prev ? prev.heads : []
      const heads =
        !prev || !prevHeads.includes(head) ? [...prevHeads, head] : [...prevHeads]
      openPrs[key] = {
        repo: prev?.repo ?? repo,
        pr: prev?.pr ?? prNum,
        status: "open",
        head,
        heads,
        base,
        landed_base: null,
        ticket: tnum !== null ? tnum : (prev?.ticket ?? null),
        gate: null,
        gate_head: null,
        at_gate: false,
        round_cap: prev?.round_cap ?? false,
        held_reason: null,
        merge_intent: false,
        partial: false,
        outside_lane: false,
        full_merged: false,
        merged_ts: null,
        actor: null,
        last_ts: prev?.last_ts ?? 0.0
      }
    }
  }

  const tickets: Record<string, TicketView> = {}
  for (const [key, tv] of Object.entries(jstate.tickets)) {
    if (Object.prototype.hasOwnProperty.call(curIssues, key)) continue
    tickets[key] =
      tv.stage === "closed" || tv.stage === "abandoned"
        ? tv
        : { ...tv, stage: "closed", open_attempt_ts: null, stalled: false }
  }
  for (const [key, info] of Object.entries(curIssues)) {
    if (!isRecord(info)) continue
    const lbls = Array.isArray(info.labels)
      ? info.labels.filter((x): x is string => typeof x === "string")
      : []
    const prevT = jstate.tickets[key]
    const tkey = nonEmptyTrimmed(info.key) ?? (prevT ? prevT.key : null)
    const stg = stageFromLabels(lbls)
    if (prevT !== undefined) {
      tickets[key] = { ...prevT, stage: stg, key: tkey, labels: lbls }
    } else {
      const hashIdx = key.lastIndexOf("#")
      const repo = hashIdx >= 0 ? key.slice(0, hashIdx) : key
      const tNum = hashIdx >= 0 ? Number.parseInt(key.slice(hashIdx + 1), 10) : 0
      tickets[key] = {
        repo,
        ticket: tNum,
        stage: stg,
        key: tkey,
        labels: lbls,
        attempt: null,
        open_attempt_ts: null,
        prs: [],
        merged_prs: [],
        partial_merges: 0,
        stalled: false,
        deferred: false,
        last_ts: 0.0
      }
    }
  }

  const runs: Record<string, RunView> = {}
  for (const [rk, rv] of Object.entries(jstate.runs)) {
    if (!rv.thread || hasThread(rv.thread) || (rv.status !== "queued" && rv.status !== "running")) {
      runs[rk] = rv
    } else {
      runs[rk] = { ...rv, status: "ended", outcome: rv.outcome || "settled" }
    }
  }

  return {
    ...jstate,
    open_prs: openPrs,
    tickets,
    runs
  }
}

export const stateEffect = (
  events: Iterable<unknown> | ParsedEventStream,
  opts?: StateOptions
): Effect.Effect<JournalState> => Effect.sync(() => state(events, opts))

export const asNonEmpty = asNonEmptyString
