import { Effect } from "effect"
import { asNonEmptyString, isRecord, type UnknownRecord } from "./gate"

export const RETRYABLE_OUTCOMES: ReadonlySet<string> = new Set([
  "lost",
  "timed_out",
  "failed",
  "load_timeout"
])

const ACTIVE_EVENTS: ReadonlySet<string> = new Set([
  "activity_scheduled",
  "activity_started",
  "activity_heartbeat",
  "attempt_started",
  "launched",
  "enqueued",
  "gate_queued"
])

const ENDED_EVENTS: ReadonlySet<string> = new Set([
  "activity_ended",
  "attempt_ended",
  "job_ended",
  "thread_ended",
  "thread_archived",
  "launch_failed",
  "dropped",
  "run_reaped"
])

const KIND_RE = /^[a-z][a-z0-9_-]*$/
const REPO_RE = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/
const HEX_RE = /^[0-9a-f]{7,40}$/i
const ACT_RE =
  /^([a-z][a-z0-9_-]*):([A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+)#([1-9][0-9]*):(-|[0-9a-fA-F]{7,40}):a([1-9][0-9]*)$/
const LEGACY_TICKET_RE = /^ticket:([A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+)#([1-9][0-9]*):a([1-9][0-9]*)$/
const LEGACY_HEADED_RE =
  /^(gate|fix|review|prereview|prereview-fix|vote|check|continue):([A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+)#([1-9][0-9]*):([0-9a-fA-F]{7,40})(?::(.+))?$/

const KIND_ALIASES: Readonly<Record<string, string>> = {
  ticket: "build",
  "prereview-fix": "fix",
  prereview: "review",
  vote: "gate"
}

export interface ParsedActivityId {
  readonly kind: string
  readonly raw_kind: string
  readonly repo: string
  readonly number: number
  readonly head: string | null
  readonly raw_head?: string | null
  readonly suffix?: string | null
  readonly attempt: number
  readonly canonical: boolean
}

export interface AttemptInspection {
  readonly next_attempt: number
  readonly active: boolean
  readonly latest_attempt: number | null
  readonly latest_outcome: string | null
  readonly latest_id: string | null
}

export interface FormatActivityOptions {
  readonly head?: string | null
  readonly attempt?: number
}

export interface InspectAttemptsOptions {
  readonly head?: string | null
}

const normKind = (kind: string): string => KIND_ALIASES[kind] ?? kind

const posInt = (val: unknown): number | null =>
  typeof val === "number" && Number.isInteger(val) && val > 0 ? val : null

const finiteTs = (val: unknown): number | null =>
  typeof val === "number" && Number.isFinite(val) ? val : null

const isIter = (val: unknown): val is Iterable<unknown> =>
  typeof val === "object" &&
  val !== null &&
  Symbol.iterator in val &&
  !(val instanceof Uint8Array)

function normHead7(head: string | null | undefined): string {
  if (head === null || head === undefined) return "-"
  if (typeof head !== "string") {
    throw new Error(`invalid head SHA: ${String(head)}`)
  }
  const s = head.trim()
  if (s.length === 0 || s === "-") return "-"
  if (!HEX_RE.test(s)) {
    throw new Error(`invalid head SHA: ${JSON.stringify(head)}`)
  }
  return s.toLowerCase().slice(0, 7)
}

function extractEvents(streamOrEvents: unknown): Array<unknown> {
  if (isRecord(streamOrEvents)) {
    const raw = streamOrEvents.events
    return isIter(raw) && !isRecord(raw) ? Array.from(raw) : []
  }
  if (isIter(streamOrEvents)) {
    return Array.from(streamOrEvents)
  }
  return []
}

export function formatActivityId(
  kind: string,
  repo: string,
  number: number,
  headOrOpts: string | null | FormatActivityOptions = null,
  attemptArg = 1
): string {
  const head =
    typeof headOrOpts === "object" && headOrOpts !== null
      ? (headOrOpts.head ?? null)
      : headOrOpts
  const attempt =
    typeof headOrOpts === "object" && headOrOpts !== null
      ? (headOrOpts.attempt ?? 1)
      : attemptArg

  if (typeof kind !== "string" || !KIND_RE.test(kind.trim().toLowerCase())) {
    throw new Error(`invalid activity kind: ${String(kind)}`)
  }
  if (typeof repo !== "string" || !REPO_RE.test(repo.trim())) {
    throw new Error(`invalid repo: ${String(repo)}`)
  }
  if (posInt(number) === null) {
    throw new Error(`invalid number: ${String(number)}`)
  }
  if (posInt(attempt) === null) {
    throw new Error(`invalid attempt: ${String(attempt)}`)
  }
  const head7 = normHead7(head)
  return `${kind.trim().toLowerCase()}:${repo.trim()}#${number}:${head7}:a${attempt}`
}

export function parseActivityId(value: unknown): ParsedActivityId | null {
  if (typeof value !== "string") return null
  const s = value.trim()
  if (s.length === 0) return null

  const mAct = ACT_RE.exec(s)
  if (mAct && mAct[1] && mAct[2] && mAct[3] && mAct[4] && mAct[5]) {
    const rawHead = mAct[4]
    return {
      kind: mAct[1],
      raw_kind: mAct[1],
      repo: mAct[2],
      number: Number.parseInt(mAct[3], 10),
      head: rawHead === "-" ? null : rawHead.toLowerCase().slice(0, 7),
      raw_head: rawHead === "-" ? null : rawHead,
      attempt: Number.parseInt(mAct[5], 10),
      canonical: rawHead === "-" || rawHead.length === 7
    }
  }

  const mLegacyTk = LEGACY_TICKET_RE.exec(s)
  if (mLegacyTk && mLegacyTk[1] && mLegacyTk[2] && mLegacyTk[3]) {
    return {
      kind: "build",
      raw_kind: "ticket",
      repo: mLegacyTk[1],
      number: Number.parseInt(mLegacyTk[2], 10),
      head: null,
      attempt: Number.parseInt(mLegacyTk[3], 10),
      canonical: false
    }
  }

  const mLegacyHead = LEGACY_HEADED_RE.exec(s)
  if (mLegacyHead && mLegacyHead[1] && mLegacyHead[2] && mLegacyHead[3] && mLegacyHead[4]) {
    const rawKind = mLegacyHead[1]
    const suffix = mLegacyHead[5] ?? null
    let attN = 1
    if (suffix && suffix.startsWith("a")) {
      const rest = suffix.slice(1)
      if (/^[0-9]+$/.test(rest)) {
        const parsedN = Number.parseInt(rest, 10)
        if (parsedN > 0) attN = parsedN
      }
    }
    return {
      kind: KIND_ALIASES[rawKind] ?? rawKind,
      raw_kind: rawKind,
      repo: mLegacyHead[2],
      number: Number.parseInt(mLegacyHead[3], 10),
      head: mLegacyHead[4].toLowerCase().slice(0, 7),
      raw_head: mLegacyHead[4],
      suffix,
      attempt: attN,
      canonical: false
    }
  }

  return null
}

interface MutableAttemptRec {
  attempt: number
  status: "active" | "ended"
  outcome: string | null
  id: string | null
}

export function inspectAttempts(
  streamOrEvents: unknown,
  kind: string,
  repo: string,
  number: number,
  headOrOpts: string | null | InspectAttemptsOptions = null
): AttemptInspection {
  const head =
    typeof headOrOpts === "object" && headOrOpts !== null
      ? (headOrOpts.head ?? null)
      : headOrOpts

  if (typeof kind !== "string" || !KIND_RE.test(kind.trim().toLowerCase())) {
    throw new Error(`invalid activity kind: ${String(kind)}`)
  }
  if (typeof repo !== "string" || !REPO_RE.test(repo.trim())) {
    throw new Error(`invalid repo: ${String(repo)}`)
  }
  if (posInt(number) === null) {
    throw new Error(`invalid number: ${String(number)}`)
  }

  const targetKind = normKind(kind.trim().toLowerCase())
  const targetRepoL = repo.trim().toLowerCase()
  const targetHead7 = normHead7(head)
  const targetHead = targetHead7 === "-" ? null : targetHead7

  const rawEvents = extractEvents(streamOrEvents)
  const filtered: Array<readonly [number, UnknownRecord, number | null]> = []
  for (let idx = 0; idx < rawEvents.length; idx += 1) {
    const raw = rawEvents[idx]
    if (isRecord(raw)) {
      filtered.push([idx, raw, finiteTs(raw.ts)])
    }
  }
  if (filtered.length > 0 && filtered.every((row) => row[2] !== null)) {
    filtered.sort((a, b) => a[2]! - b[2]! || a[0] - b[0])
  }
  const ordered = filtered.map((row) => row[1])

  const attempts = new Map<number, MutableAttemptRec>()
  const thrToAtt = new Map<string, number>()
  const itemToAtt = new Map<string | number, number>()

  const matchesTarget = (p: ParsedActivityId): boolean =>
    normKind(p.kind) === targetKind &&
    p.repo.toLowerCase() === targetRepoL &&
    p.number === number &&
    p.head === targetHead

  for (const raw of ordered) {
    const ev = asNonEmptyString(raw.event)
    if (!ev || (!ACTIVE_EVENTS.has(ev) && !ENDED_EVENTS.has(ev))) continue

    const d = isRecord(raw.data) ? raw.data : {}
    const attVal = raw.attempt
    const thr = raw.thread
    const item = raw.item

    let attStr: string | null = null
    for (const cand of [attVal, d.request, d.run_id, d.job_id]) {
      if (typeof cand === "string" && cand.length > 0) {
        attStr = cand
        break
      }
    }

    let matchedN: number | null = null
    const parsed = attStr ? parseActivityId(attStr) : null
    if (parsed !== null) {
      if (matchesTarget(parsed)) {
        matchedN = parsed.attempt
      } else {
        continue
      }
    } else {
      const evRepo = raw.repo
      const evKind = raw.kind
      const evPr = posInt(raw.pr)
      const evTk = posInt(raw.ticket)
      const evHead = raw.head
      const evHead7 =
        typeof evHead === "string" && HEX_RE.test(evHead.trim())
          ? evHead.trim().toLowerCase().slice(0, 7)
          : null
      const evNum = evPr !== null ? evPr : evTk
      const evNormKind =
        typeof evKind === "string" && evKind.trim().length > 0
          ? normKind(evKind.trim().toLowerCase())
          : null

      if (
        (evRepo !== undefined && evRepo !== null) ||
        evNum !== null ||
        evHead7 !== null ||
        evNormKind !== null
      ) {
        const repoOk =
          typeof evRepo === "string" && evRepo.trim().toLowerCase() === targetRepoL
        const numOk = evNum === number
        const headOk = targetHead !== null ? evHead7 === targetHead : evHead7 === null
        const kindOk =
          evNormKind === null ||
          evNormKind === targetKind ||
          (targetKind === "build" && evKind === "ticket")
        if (repoOk && numOk && headOk && kindOk) {
          const attInt = posInt(attVal)
          if (attInt !== null) {
            matchedN = attInt
          } else if (typeof thr === "string" && thrToAtt.has(thr)) {
            matchedN = thrToAtt.get(thr)!
          } else if (
            (typeof item === "string" || (typeof item === "number" && Number.isInteger(item))) &&
            itemToAtt.has(item)
          ) {
            matchedN = itemToAtt.get(item)!
          } else if (attempts.size > 0) {
            let lastN = 0
            for (const k of attempts.keys()) {
              if (k > lastN) lastN = k
            }
            matchedN =
              ev === "gate_queued" && attempts.get(lastN)!.status === "ended"
                ? lastN + 1
                : lastN
          } else {
            matchedN = 1
          }
        }
      } else if (typeof thr === "string" && thrToAtt.has(thr)) {
        matchedN = thrToAtt.get(thr)!
      } else if (
        (typeof item === "string" || (typeof item === "number" && Number.isInteger(item))) &&
        itemToAtt.has(item)
      ) {
        matchedN = itemToAtt.get(item)!
      }
    }

    if (matchedN === null) continue

    let rec = attempts.get(matchedN)
    if (!rec) {
      rec = { attempt: matchedN, status: "active", outcome: null, id: attStr }
      attempts.set(matchedN, rec)
    }
    if (attStr && !rec.id) {
      rec.id = attStr
    }
    if (typeof thr === "string" && thr.length > 0) {
      thrToAtt.set(thr, matchedN)
    }
    if (typeof item === "string" || (typeof item === "number" && Number.isInteger(item))) {
      itemToAtt.set(item, matchedN)
    }

    if (ACTIVE_EVENTS.has(ev)) {
      if (rec.status !== "ended") {
        rec.status = "active"
      }
    } else if (ENDED_EVENTS.has(ev)) {
      const rawOut = d.outcome || d.status || d.reason
      const outS =
        typeof rawOut === "string" && rawOut.trim().length > 0
          ? rawOut.trim().toLowerCase()
          : ev === "launch_failed"
            ? "failed"
            : ev === "dropped"
              ? "dropped"
              : ev === "run_reaped"
                ? "reaped"
                : "ended"
      rec.status = "ended"
      rec.outcome = outS
    }
  }

  if (attempts.size === 0) {
    return {
      next_attempt: 1,
      active: false,
      latest_attempt: null,
      latest_outcome: null,
      latest_id: null
    }
  }

  let latestN = 0
  for (const k of attempts.keys()) {
    if (k > latestN) latestN = k
  }
  const latest = attempts.get(latestN)!
  const isActive = latest.status === "active"
  const nextN = isActive ? latestN : latestN + 1
  return {
    next_attempt: nextN,
    active: isActive,
    latest_attempt: latestN,
    latest_outcome: latest.outcome,
    latest_id: latest.id
  }
}

export function nextAttemptId(
  streamOrEvents: unknown,
  kind: string,
  repo: string,
  number: number,
  headOrOpts: string | null | InspectAttemptsOptions = null
): string {
  const head =
    typeof headOrOpts === "object" && headOrOpts !== null
      ? (headOrOpts.head ?? null)
      : headOrOpts
  const info = inspectAttempts(streamOrEvents, kind, repo, number, head)
  return formatActivityId(kind, repo, number, head, info.next_attempt)
}

export const inspectAttemptsEffect = (
  streamOrEvents: unknown,
  kind: string,
  repo: string,
  number: number,
  headOrOpts: string | null | InspectAttemptsOptions = null
): Effect.Effect<AttemptInspection> =>
  Effect.sync(() => inspectAttempts(streamOrEvents, kind, repo, number, headOrOpts))

export const nextAttemptIdEffect = (
  streamOrEvents: unknown,
  kind: string,
  repo: string,
  number: number,
  headOrOpts: string | null | InspectAttemptsOptions = null
): Effect.Effect<string> =>
  Effect.sync(() => nextAttemptId(streamOrEvents, kind, repo, number, headOrOpts))
