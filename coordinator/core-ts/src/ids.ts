import { Effect } from "effect"
import { asFinite, asNonEmptyString, asPosInt, HEAD_RE, isRecord, isSeq, REPO_RE, type UnknownRecord } from "./util"

export const RETRYABLE_OUTCOMES: ReadonlySet<string> = new Set(["lost", "timed_out", "failed", "load_timeout"])
const ACTIVE_EVENTS = new Set(["activity_scheduled", "activity_started", "activity_heartbeat", "attempt_started", "launched", "enqueued", "gate_queued"])
const ENDED_EVENTS = new Set(["activity_ended", "attempt_ended", "job_ended", "thread_ended", "thread_archived", "launch_failed", "dropped", "run_reaped"])
const KIND_RE = /^[a-z][a-z0-9_-]*$/
const ACT_RE = /^([a-z][a-z0-9_-]*):([A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+)#([1-9][0-9]*):(-|[0-9a-fA-F]{7,40}):a([1-9][0-9]*)$/
const LEGACY_TICKET_RE = /^ticket:([A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+)#([1-9][0-9]*):a([1-9][0-9]*)$/
const LEGACY_HEADED_RE = /^(gate|fix|review|prereview|prereview-fix|vote|check|continue):([A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+)#([1-9][0-9]*):([0-9a-fA-F]{7,40})(?::(.+))?$/
const KIND_ALIASES: Readonly<Record<string, string>> = { ticket: "build", "prereview-fix": "fix", prereview: "review", vote: "gate" }

export interface ParsedActivityId { readonly kind: string; readonly raw_kind: string; readonly repo: string; readonly number: number; readonly head: string | null; readonly raw_head?: string | null; readonly suffix?: string | null; readonly attempt: number; readonly canonical: boolean }
export interface AttemptInspection { readonly next_attempt: number; readonly active: boolean; readonly latest_attempt: number | null; readonly latest_outcome: string | null; readonly latest_id: string | null }
export interface FormatActivityOptions { readonly head?: string | null; readonly attempt?: number }
export interface InspectAttemptsOptions { readonly head?: string | null }

const normKind = (kind: string): string => KIND_ALIASES[kind] ?? kind
function normHead7(head: string | null | undefined): string {
  if (head === null || head === undefined) return "-"
  if (typeof head !== "string") throw new Error(`invalid head SHA: ${String(head)}`)
  const s = head.trim()
  if (!s || s === "-") return "-"
  if (!HEAD_RE.test(s)) throw new Error(`invalid head SHA: ${JSON.stringify(head)}`)
  return s.toLowerCase().slice(0, 7)
}
const extractEvents = (streamOrEvents: unknown): Array<unknown> =>
  isRecord(streamOrEvents) ? (isSeq(streamOrEvents.events) ? Array.from(streamOrEvents.events) : []) : isSeq(streamOrEvents) ? Array.from(streamOrEvents) : []

export function formatActivityId(kind: string, repo: string, number: number, headOrOpts: string | null | FormatActivityOptions = null, attemptArg = 1): string {
  const head = typeof headOrOpts === "object" && headOrOpts !== null ? (headOrOpts.head ?? null) : headOrOpts
  const attempt = typeof headOrOpts === "object" && headOrOpts !== null ? (headOrOpts.attempt ?? 1) : attemptArg
  if (typeof kind !== "string" || !KIND_RE.test(kind.trim().toLowerCase())) throw new Error(`invalid activity kind: ${String(kind)}`)
  if (typeof repo !== "string" || !REPO_RE.test(repo.trim())) throw new Error(`invalid repo: ${String(repo)}`)
  if (asPosInt(number) === null) throw new Error(`invalid number: ${String(number)}`)
  if (asPosInt(attempt) === null) throw new Error(`invalid attempt: ${String(attempt)}`)
  return `${kind.trim().toLowerCase()}:${repo.trim()}#${number}:${normHead7(head)}:a${attempt}`
}

export function parseActivityId(value: unknown): ParsedActivityId | null {
  if (typeof value !== "string") return null
  const s = value.trim()
  if (!s) return null
  const mAct = ACT_RE.exec(s)
  if (mAct) {
    const rawHead = mAct[4]!
    return { kind: mAct[1]!, raw_kind: mAct[1]!, repo: mAct[2]!, number: Number.parseInt(mAct[3]!, 10), head: rawHead === "-" ? null : rawHead.toLowerCase().slice(0, 7), raw_head: rawHead === "-" ? null : rawHead, attempt: Number.parseInt(mAct[5]!, 10), canonical: rawHead === "-" || rawHead.length === 7 }
  }
  const mTk = LEGACY_TICKET_RE.exec(s)
  if (mTk) return { kind: "build", raw_kind: "ticket", repo: mTk[1]!, number: Number.parseInt(mTk[2]!, 10), head: null, attempt: Number.parseInt(mTk[3]!, 10), canonical: false }
  const mHead = LEGACY_HEADED_RE.exec(s)
  if (mHead) {
    const rawKind = mHead[1]!, suffix = mHead[5] ?? null
    let attN = 1
    if (suffix && suffix.startsWith("a") && /^[0-9]+$/.test(suffix.slice(1))) { const n = Number.parseInt(suffix.slice(1), 10); if (n > 0) attN = n }
    return { kind: KIND_ALIASES[rawKind] ?? rawKind, raw_kind: rawKind, repo: mHead[2]!, number: Number.parseInt(mHead[3]!, 10), head: mHead[4]!.toLowerCase().slice(0, 7), raw_head: mHead[4]!, suffix, attempt: attN, canonical: false }
  }
  return null
}

export function inspectAttempts(streamOrEvents: unknown, kind: string, repo: string, number: number, headOrOpts: string | null | InspectAttemptsOptions = null): AttemptInspection {
  const head = typeof headOrOpts === "object" && headOrOpts !== null ? (headOrOpts.head ?? null) : headOrOpts
  if (typeof kind !== "string" || !KIND_RE.test(kind.trim().toLowerCase())) throw new Error(`invalid activity kind: ${String(kind)}`)
  if (typeof repo !== "string" || !REPO_RE.test(repo.trim())) throw new Error(`invalid repo: ${String(repo)}`)
  if (asPosInt(number) === null) throw new Error(`invalid number: ${String(number)}`)

  const targetKind = normKind(kind.trim().toLowerCase()), targetRepoL = repo.trim().toLowerCase()
  const tHead7 = normHead7(head), targetHead = tHead7 === "-" ? null : tHead7
  const filtered: Array<readonly [number, UnknownRecord, number | null]> = []
  extractEvents(streamOrEvents).forEach((raw, idx) => { if (isRecord(raw)) filtered.push([idx, raw, asFinite(raw.ts)]) })
  if (filtered.length > 0 && filtered.every((row) => row[2] !== null)) filtered.sort((a, b) => a[2]! - b[2]! || a[0] - b[0])

  const attempts = new Map<number, { attempt: number; status: "active" | "ended"; outcome: string | null; id: string | null }>()
  const thrToAtt = new Map<string, number>(), itemToAtt = new Map<string | number, number>()

  for (const [, raw] of filtered) {
    const ev = asNonEmptyString(raw.event)
    if (!ev || (!ACTIVE_EVENTS.has(ev) && !ENDED_EVENTS.has(ev))) continue
    const d = isRecord(raw.data) ? raw.data : {}, attVal = raw.attempt, thr = raw.thread, item = raw.item
    const attStr = [attVal, d.request, d.run_id, d.job_id].find((c): c is string => typeof c === "string" && c.length > 0) ?? null
    let matchedN: number | null = null
    const parsed = attStr ? parseActivityId(attStr) : null
    if (parsed !== null) {
      if (normKind(parsed.kind) === targetKind && parsed.repo.toLowerCase() === targetRepoL && parsed.number === number && parsed.head === targetHead) matchedN = parsed.attempt
      else continue
    } else {
      const evRepo = raw.repo, evKind = raw.kind, evNum = asPosInt(raw.pr) ?? asPosInt(raw.ticket)
      const evHead7 = typeof raw.head === "string" && HEAD_RE.test(raw.head.trim()) ? raw.head.trim().toLowerCase().slice(0, 7) : null
      const evNormKind = typeof evKind === "string" && evKind.trim().length > 0 ? normKind(evKind.trim().toLowerCase()) : null
      if ((evRepo !== undefined && evRepo !== null) || evNum !== null || evHead7 !== null || evNormKind !== null) {
        const repoOk = typeof evRepo === "string" && evRepo.trim().toLowerCase() === targetRepoL
        const headOk = targetHead !== null ? evHead7 === targetHead : evHead7 === null
        const kindOk = evNormKind === null || evNormKind === targetKind || (targetKind === "build" && evKind === "ticket")
        if (repoOk && evNum === number && headOk && kindOk) {
          const attInt = asPosInt(attVal)
          if (attInt !== null) matchedN = attInt
          else if (typeof thr === "string" && thrToAtt.has(thr)) matchedN = thrToAtt.get(thr)!
          else if ((typeof item === "string" || (typeof item === "number" && Number.isInteger(item))) && itemToAtt.has(item)) matchedN = itemToAtt.get(item)!
          else if (attempts.size > 0) {
            let lastN = 0; for (const k of attempts.keys()) if (k > lastN) lastN = k
            matchedN = ev === "gate_queued" && attempts.get(lastN)!.status === "ended" ? lastN + 1 : lastN
          } else matchedN = 1
        }
      } else if (typeof thr === "string" && thrToAtt.has(thr)) matchedN = thrToAtt.get(thr)!
      else if ((typeof item === "string" || (typeof item === "number" && Number.isInteger(item))) && itemToAtt.has(item)) matchedN = itemToAtt.get(item)!
    }
    if (matchedN === null) continue
    let rec = attempts.get(matchedN)
    if (!rec) { rec = { attempt: matchedN, status: "active", outcome: null, id: attStr }; attempts.set(matchedN, rec) }
    if (attStr && !rec.id) rec.id = attStr
    if (typeof thr === "string" && thr.length > 0) thrToAtt.set(thr, matchedN)
    if (typeof item === "string" || (typeof item === "number" && Number.isInteger(item))) itemToAtt.set(item, matchedN)
    if (ACTIVE_EVENTS.has(ev)) { if (rec.status !== "ended") rec.status = "active" }
    else if (ENDED_EVENTS.has(ev)) {
      const rawOut = d.outcome || d.status || d.reason
      rec.status = "ended"
      rec.outcome = typeof rawOut === "string" && rawOut.trim().length > 0 ? rawOut.trim().toLowerCase() : ev === "launch_failed" ? "failed" : ev === "dropped" ? "dropped" : ev === "run_reaped" ? "reaped" : "ended"
    }
  }
  if (attempts.size === 0) return { next_attempt: 1, active: false, latest_attempt: null, latest_outcome: null, latest_id: null }
  let latestN = 0; for (const k of attempts.keys()) if (k > latestN) latestN = k
  const latest = attempts.get(latestN)!, isActive = latest.status === "active"
  return { next_attempt: isActive ? latestN : latestN + 1, active: isActive, latest_attempt: latestN, latest_outcome: latest.outcome, latest_id: latest.id }
}

export function nextAttemptId(streamOrEvents: unknown, kind: string, repo: string, number: number, headOrOpts: string | null | InspectAttemptsOptions = null): string {
  const head = typeof headOrOpts === "object" && headOrOpts !== null ? (headOrOpts.head ?? null) : headOrOpts
  return formatActivityId(kind, repo, number, head, inspectAttempts(streamOrEvents, kind, repo, number, head).next_attempt)
}
export const inspectAttemptsEffect = (...args: Parameters<typeof inspectAttempts>): Effect.Effect<AttemptInspection> => Effect.sync(() => inspectAttempts(...args))
export const nextAttemptIdEffect = (...args: Parameters<typeof nextAttemptId>): Effect.Effect<string> => Effect.sync(() => nextAttemptId(...args))
