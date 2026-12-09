import { Effect, Schema } from "effect"
import * as gate from "./gate"
import {
  KNOWN_EVENTS,
  UnknownShapeErrorSchema,
  asNonEmptyString,
  asPosInt,
  isRecord,
  splitLines,
  type UnknownRecord,
  type UnknownShapeError
} from "./gate"

export const LandActionSchema = Schema.Literals(["wait", "merge", "hold", "close"])
export type LandAction = typeof LandActionSchema.Type

export const LandDecisionSchema = Schema.Struct({
  action: LandActionSchema,
  reason: Schema.String,
  head: Schema.NullOr(Schema.String),
  ticket: Schema.NullOr(Schema.Int),
  unknown: Schema.Array(UnknownShapeErrorSchema)
})

export interface LandDecision {
  readonly action: LandAction
  readonly reason: string
  readonly head: string | null
  readonly ticket: number | null
  readonly unknown: ReadonlyArray<UnknownShapeError>
}

export interface LandDecideOptions {
  readonly head?: string | null
  readonly base?: string | null
  readonly prBody?: string | null
  readonly loose?: boolean | null
  readonly uiVisual?: boolean
  readonly mergeCandidate?: boolean
}

const FENCE_RE = /(?:```.*?```|~~~.*?~~~)/gs
const JSON_BLOCK_RE = /```json\s*(\{.*?\})\s*```/gs
const PARTIAL_LINE_RE =
  /^[ \t]*(?:[-*>][ \t]+)?\**[ \t]*Partial:\**[ \t]*yes[ \t]*\**[ \t]*\.?[ \t]*$/i
const TITLE_TICKET_RE = /\b[A-Z]{2,6}-(\d+)\s+review\s+#(\d+)\b/
const ZW_RE =
  /\b(?:zero[- ](?:(?!(?:missing|unmatched|failed|failing|skipped|broken|invalid|unexpected|extra|duplicate|spurious|bad|false)\b)\w+[- ]){0,2}witness(?:es)?|0\s+matched\s+cases?|0\s+replayed\s+records?|0\s+tests?\s+(?:executed|ran)|empty\s+sample)\b/i
const NON_FINDING_LINE_RE =
  /^[ \t]*(?:#+[ \t]*|[-*][ \t]+)?\**[ \t]*(?:failure\s+paths?\s+(?:checked|tested)|acceptance\s+\d+\s*:\s*met\b|check\s+record:|prior\s+gate\s+findings:|deleted\s+test|(?:provides|check|verdict):)/i
const FINDING_HEAD_RE = /^[ \t]*#+[ \t]*findings?\b/i
const FINDING_LINE_RE =
  /^[ \t]*(?:[-*][ \t]+)?\**[ \t]*(?:f\d+\b|(?:\d+\.[ \t]+)?\**(?:critical|major|minor|findings?|zero[- ]witness\s+proof)\b|acceptance\s+\d+\s*:\s*unmet\b)/i
const CANT_START_RE =
  /template\s+sections|missing\s+type\s+label|needs\s+exactly\s+one|more\s+than\s+one|unknown\s+(?:type|stage|priority)|already\s+merged|cannot\s+start|keyProblems|not\s+templated/i

const LAND_EVENT_WORDS = ["merge", "close", "round_cap", "land"] as const

const LAND_TARGET: ReadonlySet<string> = new Set([
  "merged",
  "merge_intent",
  "merge_held",
  "merge_hold",
  "merged_outside_lane",
  "partial_merged",
  "ticket_closed",
  "close_failed",
  "round_cap",
  "round_cap_extended"
])

const OBS_HEAD_EVS: ReadonlySet<string> = new Set([
  ...LAND_TARGET,
  "scope_checked",
  "proof_run",
  "gate_queued",
  "prereview_queued",
  "launched",
  "attempt_started",
  "enqueued",
  "gate_cap_waived",
  "pr_head"
])

const TICKET_EVS: ReadonlySet<string> = new Set([
  "merged",
  "merged_outside_lane",
  "partial_merged",
  "ticket_closed",
  "close_failed",
  "gate_finding",
  "launched",
  "enqueued",
  "attempt_started",
  "attempt_ended",
  "ticket_started",
  "claim",
  "pr_head"
])

const TK_STATE_EVS: ReadonlySet<string> = new Set([
  ...TICKET_EVS,
  "ticket_opened",
  "start_refused",
  "refused",
  "issue_already_closed"
])

const LOOSE_REPOS: ReadonlySet<string> = new Set(["shyamsivakumar/mac-ops"])
const LOOSE_CAP = 3
const ROUND_CAP = 3

const replyText = (d: UnknownRecord): string | null => {
  for (const key of ["reply", "text", "lines"] as const) {
    const val = d[key]
    if (typeof val === "string") return val
  }
  return null
}

const isPartialBody = (body: unknown): boolean => {
  if (typeof body !== "string") return false
  const stripped = body.replace(FENCE_RE, "\n")
  return stripped.split("\n").some((ln) => PARTIAL_LINE_RE.test(ln))
}

const unstartableOpen = (d: UnknownRecord): boolean =>
  d.can_start === false ||
  d.templated === false ||
  (Array.isArray(d.labels) &&
    !d.labels.some((x) => typeof x === "string" && x.startsWith("type:")))

export function hasZeroWitness(text: string, isFinding = false): boolean {
  for (const match of text.matchAll(JSON_BLOCK_RE)) {
    const raw = match[1]
    if (raw === undefined) continue
    let parsed: unknown
    try {
      parsed = JSON.parse(raw)
    } catch {
      continue
    }
    if (isRecord(parsed) && Array.isArray(parsed.findings)) {
      for (const f of parsed.findings) {
        if (isRecord(f)) {
          const barClause = typeof f.bar_clause === "string" ? f.bar_clause : ""
          const fText = typeof f.text === "string" ? f.text : ""
          if (ZW_RE.test(`${barClause} ${fText}`)) return true
        }
      }
    }
  }

  let inSec = isFinding
  let inPara = false
  let inSkip = false
  for (const ln of splitLines(text.replace(FENCE_RE, "\n"))) {
    const s = ln.trim()
    if (!s) {
      inPara = false
      continue
    }
    if (NON_FINDING_LINE_RE.test(ln)) {
      inSec = false
      inPara = false
      inSkip = true
      continue
    }
    if (FINDING_HEAD_RE.test(ln)) {
      inSec = true
      inPara = false
      inSkip = false
      continue
    }
    if (FINDING_LINE_RE.test(ln)) {
      inPara = true
      inSkip = false
    } else if (s.startsWith("#")) {
      inSec = false
      inPara = false
      inSkip = false
    }
    if ((inSec || inPara) && !inSkip && ZW_RE.test(ln)) return true
  }
  return false
}

export function shapeError(
  raw: unknown
): readonly [string | null, UnknownRecord, string | null] {
  if (!isRecord(raw)) return [null, {}, "not_a_mapping"]
  const ev = asNonEmptyString(raw.event)
  if (ev === null) return [null, {}, "missing_event"]
  const data = raw.data
  if (data !== undefined && data !== null && !isRecord(data)) {
    return [ev, {}, "bad_data"]
  }
  const d: UnknownRecord = isRecord(data) ? data : {}
  if (LAND_EVENT_WORDS.some((w) => ev.includes(w)) && !KNOWN_EVENTS.has(ev)) {
    return [ev, d, "unknown_land_event"]
  }
  if (
    LAND_TARGET.has(ev) &&
    (!asNonEmptyString(raw.repo) || asPosInt(raw.pr) === null || !asNonEmptyString(raw.head))
  ) {
    return [ev, d, "bad_land_target"]
  }
  if (
    (ev === "ticket_opened" || ev === "start_refused") &&
    (!asNonEmptyString(raw.repo) || asPosInt(raw.ticket) === null)
  ) {
    return [ev, d, "bad_ticket_target"]
  }
  const [gEv, , gErr] = gate.shapeError(raw)
  return gErr !== null ? [gEv, d, gErr] : [ev, d, null]
}

const prHeadKey = (pr: number, head: string): string => `${pr}:${head}`

export function decide(
  events: Iterable<unknown>,
  repo: string,
  pr: number,
  opts?: LandDecideOptions
): LandDecision {
  const headOpt = opts?.head
  const base = opts?.base ?? null
  const prBody = opts?.prBody
  const loose = opts?.loose
  const uiVisual = opts?.uiVisual ?? false
  const mergeCandidate = opts?.mergeCandidate ?? false

  if (
    !asNonEmptyString(repo) ||
    asPosInt(pr) === null ||
    (headOpt !== undefined && headOpt !== null && !asNonEmptyString(headOpt))
  ) {
    return { action: "wait", reason: "invalid_args", head: null, ticket: null, unknown: [] }
  }

  const rows = Array.from(events)
  const unk: Array<UnknownShapeError> = []
  const unkIdx = new Set<number>()
  let obsHead: string | null = null
  let revHead: string | null = null
  let prHeadPin: string | null = null
  const held = new Map<string, string>()
  const headBody = new Map<string, string>()
  const rcap = new Set<string>()
  const waived = new Set<string>()
  const intents = new Set<string>()
  const partial = new Set<string>()
  const zw = new Set<string>()
  const closeFailed = new Set<string>()
  const merged = new Map<string, { verdict?: string }>()
  const headV = new Map<string, string>()
  const prTickets = new Map<number, number>()
  const looseMerges = new Map<number, Set<string>>()
  const mcRed = new Set<string>()
  const laneBusy = new Set<string>()
  let closedPr = false
  let repoRed = false
  let sawMc = false
  const failRounds = new Set<string>()
  const closedTickets = new Set<number>()
  const cantStart = new Set<number>()
  const ticketsSeen = new Set<number>()

  for (let idx = 0; idx < rows.length; idx += 1) {
    const raw = rows[idx]
    const [ev, d, err] = shapeError(raw)
    if (err !== null || ev === null) {
      unk.push({ index: idx, event: ev, reason: err })
      unkIdx.add(idx)
      continue
    }

    const row = raw as UnknownRecord
    const rRepo = row.repo
    const rPr = asPosInt(row.pr)
    const rHead = asNonEmptyString(row.head)
    const rTk = asPosInt(row.ticket)
    const isRev =
      (ev === "gate" || ev === "gate_verdict" || ev === "review") && row.kind !== "prereview"

    if (rRepo === repo) {
      if (ev === "main_checked") {
        sawMc = true
        const isRed = d.state === "red" || d.ok === false
        const isOk = d.state === "green" || d.ok === true
        if (rHead && (rPr === null || rPr === pr)) {
          if (isRed) mcRed.add(rHead)
          else if (isOk) mcRed.delete(rHead)
        } else if (!rHead && (rPr === null || rPr === pr)) {
          repoRed = isRed
        }
      }
      if (
        rPr !== null &&
        rPr !== pr &&
        rHead &&
        (ev === "merge_intent" ||
          ev === "merged" ||
          ev === "merged_outside_lane" ||
          ev === "partial_merged" ||
          ev === "merge_held" ||
          ev === "merge_hold" ||
          ev === "ticket_closed" ||
          ev === "pr_closed")
      ) {
        if (ev === "merge_intent") laneBusy.add(prHeadKey(rPr, rHead))
        else laneBusy.delete(prHeadKey(rPr, rHead))
      }
      if (rPr !== null && rTk !== null && TICKET_EVS.has(ev)) {
        prTickets.set(rPr, rTk)
      } else if (
        rPr !== null &&
        !prTickets.has(rPr) &&
        (ev === "launched" || ev === "enqueued")
      ) {
        const title = asNonEmptyString(d.title)
        if (title) {
          const m = TITLE_TICKET_RE.exec(title)
          if (m && m[1] && m[2] && Number.parseInt(m[2], 10) === rPr) {
            prTickets.set(rPr, Number.parseInt(m[1], 10))
          }
        }
      }

      if (rPr !== null && rHead && isRev) {
        const rtxt = replyText(d)
        const pv = rtxt !== null ? gate.parseReply(rtxt, rHead, { uiVisual }) : null
        const effV =
          pv === "PASS" || pv === "FAIL"
            ? pv
            : d.verdict === "PASS" || d.verdict === "FAIL"
              ? d.verdict
              : null
        if (effV) headV.set(prHeadKey(rPr, rHead), effV)
      }

      const effTk =
        rTk !== null && TK_STATE_EVS.has(ev)
          ? rTk
          : rPr !== null
            ? (prTickets.get(rPr) ?? null)
            : null

      if (effTk !== null) {
        if (ev === "ticket_closed" || ev === "issue_already_closed") {
          closedTickets.add(effTk)
        } else if (ev === "ticket_started") {
          cantStart.delete(effTk)
        } else if (
          ev === "start_refused" ||
          (ev === "refused" &&
            CANT_START_RE.test(
              `${d.reason || ""} ${d.error || ""} ${d.why || ""}`
            ))
        ) {
          cantStart.add(effTk)
        } else if (ev === "ticket_opened" && unstartableOpen(d)) {
          cantStart.add(effTk)
        } else if (ev === "merged" && rPr !== null && rHead) {
          const dv = asNonEmptyString(d.verdict)
          const isLooseFail =
            dv !== null ? dv === "FAIL" : headV.get(prHeadKey(rPr, rHead)) === "FAIL"
          if (isLooseFail) {
            let set = looseMerges.get(effTk)
            if (!set) {
              set = new Set<string>()
              looseMerges.set(effTk, set)
            }
            set.add(prHeadKey(rPr, rHead))
          }
        }
      }
    }

    if (rRepo !== repo || rPr !== pr) continue
    if (rTk !== null && TICKET_EVS.has(ev)) {
      ticketsSeen.add(rTk)
    } else if (ticketsSeen.size === 0) {
      const mapped = prTickets.get(pr)
      if (mapped !== undefined) ticketsSeen.add(mapped)
    }

    if (rHead && OBS_HEAD_EVS.has(ev)) obsHead = rHead
    if (rHead && ev === "pr_head") prHeadPin = rHead
    if (rHead && isRev) revHead = rHead
    if (!rHead) continue

    if (typeof d.body === "string") headBody.set(rHead, d.body)
    if (d.partial === true || ev === "partial_merged") partial.add(rHead)

    if (ev === "merge_held" || ev === "merge_hold") {
      held.set(rHead, asNonEmptyString(d.reason) ?? "merge_held")
    } else if (ev === "round_cap") {
      rcap.add(rHead)
    } else if (ev === "gate_cap_waived" || ev === "round_cap_extended") {
      rcap.delete(rHead)
      waived.add(rHead)
    } else if (ev === "merge_intent") {
      intents.add(rHead)
    } else if (ev === "merged" || ev === "merged_outside_lane" || ev === "partial_merged") {
      let info = merged.get(rHead)
      if (!info) {
        info = {}
        merged.set(rHead, info)
      }
      const dv = asNonEmptyString(d.verdict)
      if (dv) info.verdict = dv
    } else if (ev === "ticket_closed" || ev === "issue_already_closed") {
      closedPr = true
    } else if (ev === "close_failed") {
      closeFailed.add(rHead)
    } else if (ev === "gate_finding") {
      const txt = asNonEmptyString(d.text)
      if (txt && hasZeroWitness(txt, true)) zw.add(rHead)
    } else if (isRev) {
      if (headV.get(prHeadKey(pr, rHead)) === "FAIL") {
        failRounds.add(JSON.stringify([rHead, asNonEmptyString(row.thread) ?? ""]))
      }
      const txt = replyText(d)
      if (txt && hasZeroWitness(txt, false)) zw.add(rHead)
    }
  }

  const target =
    headOpt !== undefined && headOpt !== null ? headOpt : (obsHead || revHead || null)
  const ticket =
    ticketsSeen.size === 1 ? (ticketsSeen.values().next().value ?? null) : null

  if (target === null) {
    return { action: "wait", reason: "no_head", head: null, ticket, unknown: unk }
  }

  const bodyForPartial =
    prBody !== undefined && prBody !== null ? prBody : headBody.get(target)
  if (isPartialBody(bodyForPartial)) partial.add(target)

  const gUnk: Array<UnknownShapeError> = []
  const v = gate.verdict(rows, repo, pr, target, {
    base,
    unknown: gUnk,
    uiVisual
  })
  for (const u of gUnk) {
    if (!unkIdx.has(u.index)) unk.push(u)
  }
  const ut = [...unk].sort((a, b) => a.index - b.index)

  if (ticketsSeen.size > 1) {
    return { action: "hold", reason: "ticket_conflict", head: target, ticket: null, unknown: ut }
  }

  const mergedInfo = merged.get(target)
  if (mergedInfo !== undefined) {
    if (closedPr || (ticket !== null && closedTickets.has(ticket))) {
      return { action: "wait", reason: "already_closed", head: target, ticket, unknown: ut }
    }
    if (ticket === null) {
      return { action: "wait", reason: "merged_no_ticket", head: target, ticket: null, unknown: ut }
    }
    if (closeFailed.has(target)) {
      return { action: "hold", reason: "close_failed", head: target, ticket, unknown: ut }
    }
    if (zw.has(target)) {
      return { action: "hold", reason: "zero_witness_proof", head: target, ticket, unknown: ut }
    }
    if (partial.has(target)) {
      return { action: "wait", reason: "partial_kept_open", head: target, ticket, unknown: ut }
    }
    if (v === "PASS") {
      return { action: "close", reason: "merged_pass", head: target, ticket, unknown: ut }
    }
    if (v === "FAIL" || (v === "none" && mergedInfo.verdict === "FAIL")) {
      if (cantStart.has(ticket)) {
        return {
          action: "close",
          reason: "loose_merge_cannot_start_redo",
          head: target,
          ticket,
          unknown: ut
        }
      }
      const lm = new Set(looseMerges.get(ticket))
      lm.add(prHeadKey(pr, target))
      return lm.size > LOOSE_CAP
        ? { action: "close", reason: "loose_merge_cap_redo", head: target, ticket, unknown: ut }
        : { action: "wait", reason: "loose_merge_requeue", head: target, ticket, unknown: ut }
    }
    return v === "running"
      ? { action: "wait", reason: "gate_running", head: target, ticket, unknown: ut }
      : { action: "hold", reason: "merged_without_gate_pass", head: target, ticket, unknown: ut }
  }

  if (prHeadPin !== null && target !== prHeadPin) {
    return { action: "wait", reason: "stale_head", head: target, ticket, unknown: ut }
  }
  if (zw.has(target)) {
    return { action: "hold", reason: "zero_witness_proof", head: target, ticket, unknown: ut }
  }
  const heldReason = held.get(target)
  if (heldReason !== undefined) {
    return { action: "hold", reason: heldReason, head: target, ticket, unknown: ut }
  }
  if (intents.has(target)) {
    return { action: "wait", reason: "merge_in_flight", head: target, ticket, unknown: ut }
  }
  if (mcRed.has(target) || repoRed) {
    return { action: "hold", reason: "merge_candidate_red", head: target, ticket, unknown: ut }
  }

  const isLoose =
    loose === undefined || loose === null
      ? LOOSE_REPOS.has(repo) && ticket !== null
      : Boolean(loose) && ticket !== null
  if (
    (mergeCandidate || sawMc) &&
    laneBusy.size > 0 &&
    (v === "PASS" || (v === "FAIL" && isLoose))
  ) {
    return { action: "wait", reason: "single_lane_in_flight", head: target, ticket, unknown: ut }
  }

  if (v === "PASS") {
    return { action: "merge", reason: "gate_pass", head: target, ticket, unknown: ut }
  }
  if (v === "SPLIT") {
    return { action: "hold", reason: "gate_split", head: target, ticket, unknown: ut }
  }
  if (v === "running") {
    return { action: "wait", reason: "gate_running", head: target, ticket, unknown: ut }
  }

  if (v === "FAIL" && isLoose) {
    return { action: "merge", reason: "loose_merge_fail", head: target, ticket, unknown: ut }
  }

  if (
    rcap.has(target) ||
    (v === "FAIL" && failRounds.size >= ROUND_CAP && !waived.has(target))
  ) {
    return { action: "hold", reason: "round_cap", head: target, ticket, unknown: ut }
  }

  return {
    action: "wait",
    reason: v === "FAIL" ? "gate_fail" : "no_gate_verdict",
    head: target,
    ticket,
    unknown: ut
  }
}

export const decideEffect = (
  events: Iterable<unknown>,
  repo: string,
  pr: number,
  opts?: LandDecideOptions
): Effect.Effect<LandDecision> => Effect.sync(() => decide(events, repo, pr, opts))
