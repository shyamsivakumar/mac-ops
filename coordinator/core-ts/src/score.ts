import { Effect } from "effect"
import { JOURNAL_SCHEMA_VERSION } from "./events.generated"
import { isRecord, type UnknownRecord } from "./gate"
import { MERGED_EVENTS } from "./journal_views"
import * as props from "./props"

export const UNKNOWN = "unknown" as const

export const METRIC_ORDER = [
  "human_relays_per_day",
  "red_main_per_day",
  "stuck_states",
  "request_id_reuse",
  "ticket_to_merge",
  "tick_p95_ms",
  "harness_lines",
  "tests_reading_live_state",
  "load_induced_failures",
  "vacuous_proofs_merged",
  "auto_handled_share",
  "merges_per_day"
] as const

const DAY_RE = /^([0-9]{4})-([0-9]{2})-([0-9]{2})$/

const APLUS_TELEMETRY_EVS: ReadonlySet<string> = new Set([
  "tick_ended",
  "property_violated",
  "property_healed",
  "fix_ticket_opened",
  "main_checked",
  "runner_health",
  "placed",
  "place_wait",
  "activity_scheduled",
  "activity_started",
  "activity_heartbeat",
  "activity_ended",
  "scorecard_day"
])

const ATTEMPT_EVIDENCE_EVS: ReadonlySet<string> = new Set([
  "activity_scheduled",
  "activity_started",
  "attempt_started",
  "launched",
  "enqueued",
  "resend"
])

export interface APlusResult {
  readonly ok: boolean
  readonly failures: ReadonlyArray<UnknownRecord>
  readonly failed_rows: ReadonlyArray<number>
}

export interface DayScorecard {
  readonly day: string
  readonly now: number
  readonly metrics: UnknownRecord
  readonly details: UnknownRecord
  readonly event: UnknownRecord
  readonly unknown: ReadonlyArray<UnknownRecord>
}

export interface ScoreDayOptions {
  readonly now?: number | null
  readonly lines?: number | Readonly<Record<string, number>> | null
  readonly live_read_tests?: number | null
  readonly liveReadTests?: number | null
}

const finite = (val: unknown): number | null =>
  typeof val === "number" && Number.isFinite(val) ? val : null

const nonempty = (val: unknown): string | null =>
  typeof val === "string" && val.trim().length > 0 ? val.trim() : null

const isNonNegInt = (val: unknown): val is number =>
  typeof val === "number" && Number.isInteger(val) && val >= 0

const round3 = (n: number): number => Math.round(n * 1000) / 1000
const round4 = (n: number): number => Math.round(n * 10000) / 10000

export function aplusToDict(res: APlusResult): UnknownRecord {
  return {
    ok: res.ok,
    failed_rows: [...res.failed_rows],
    failures: [...res.failures]
  }
}

export function scorecardToDict(card: DayScorecard): UnknownRecord {
  return {
    day: card.day,
    now: card.now,
    metrics: { ...card.metrics },
    details: { ...card.details },
    event: { ...card.event },
    unknown_count: card.unknown.length
  }
}

function dayBounds(day: string): readonly [number, number] {
  const s = typeof day === "string" ? day.trim() : ""
  const m = DAY_RE.exec(s)
  if (!m) {
    throw new Error(`day must be YYYY-MM-DD, got ${String(day)}`)
  }
  const y = Number.parseInt(m[1]!, 10)
  const mo = Number.parseInt(m[2]!, 10)
  const d = Number.parseInt(m[3]!, 10)
  if (mo < 1 || mo > 12 || d < 1 || d > 31) {
    throw new Error(`day must be YYYY-MM-DD, got ${String(day)}`)
  }
  const dt = new Date(Date.UTC(y, mo - 1, d, 0, 0, 0, 0))
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== mo - 1 || dt.getUTCDate() !== d) {
    throw new Error(`day must be YYYY-MM-DD, got ${String(day)}`)
  }
  const sod = dt.getTime() / 1000
  return [sod, sod + 86400.0]
}

function percentile(sortedVals: ReadonlyArray<number>, q: number): number | null {
  const n = sortedVals.length
  if (n === 0) return null
  if (n === 1) return round3(sortedVals[0]!)
  const pos = q * (n - 1)
  const lo = Math.floor(pos)
  const hi = Math.min(n - 1, lo + 1)
  const frac = pos - lo
  return round3(sortedVals[lo]! + (sortedVals[hi]! - sortedVals[lo]!) * frac)
}

export function scoreDay(
  stream: unknown,
  day: string,
  opts?: ScoreDayOptions
): DayScorecard {
  const [sod, eod] = dayBounds(day)
  const nowArg = opts?.now
  let effNow: number
  if (nowArg !== undefined && nowArg !== null) {
    const nowF = finite(nowArg)
    if (nowF === null || nowF < 0) {
      throw new Error(`now must be a non-negative finite number, got ${String(nowArg)}`)
    }
    effNow = nowF >= sod ? Math.min(nowF, eod) : nowF
  } else {
    effNow = eod
  }

  const [events, unk] = props.normalizeStream(stream)
  events.sort((a, b) => a.ts - b.ts)
  const priorAndDay = events.filter(
    (ev) => ev.ts < eod && (nowArg === undefined || nowArg === null || ev.ts <= effNow)
  )
  const dayEvents = priorAndDay.filter((ev) => ev.ts >= sod)

  const prToTicket = new Map<string, number>()
  const ticketStartedTs = new Map<string, number>()
  for (const ev of priorAndDay) {
    if (ev.repo && ev.pr !== null && ev.ticket !== null) {
      prToTicket.set(`${ev.repo}#${ev.pr}`, ev.ticket)
    }
    if (ev.event === "ticket_started" && ev.repo && ev.ticket !== null) {
      const key = `${ev.repo}#${ev.ticket}`
      const prev = ticketStartedTs.get(key)
      if (prev === undefined || ev.ts < prev) {
        ticketStartedTs.set(key, ev.ts)
      }
    }
  }

  const hasDay = dayEvents.length > 0
  const hasAplusTelemetry = dayEvents.some((ev) => APLUS_TELEMETRY_EVS.has(ev.event))
  const propsRes = hasDay ? props.check(priorAndDay, { now: effNow }) : null

  // 1. human_relays_per_day
  let operationalRelays = 0
  let realDecisions = 0
  for (const ev of dayEvents) {
    if (ev.event === "alarm_raised" || ev.event === "decision_raised") {
      const rawCat = ev.data.category ?? ev.kind
      const normCat = props.normCat(rawCat)
      if (normCat !== null && props.IRREVERSIBLE_CATEGORIES.has(normCat)) {
        if (ev.event === "decision_raised") realDecisions += 1
      } else {
        operationalRelays += 1
      }
    }
  }
  const humanRelaysVal: unknown = hasDay ? operationalRelays : UNKNOWN

  // 2. red_main_per_day
  const mainCheckedRows = dayEvents.filter((ev) => ev.event === "main_checked")
  const autoRevertCount = dayEvents.filter((ev) => ev.event === "auto_revert").length
  const redMainVal: unknown =
    mainCheckedRows.length > 0
      ? mainCheckedRows.filter(
          (ev) => String(ev.data.state ?? ev.data.status ?? "").toLowerCase() === "red"
        ).length
      : UNKNOWN

  // 3. stuck_states
  const recordedL123Viols = priorAndDay.filter(
    (ev) =>
      ev.event === "property_violated" &&
      (ev.data.property === "L1" || ev.data.property === "L2" || ev.data.property === "L3")
  )
  let stuckVal: unknown
  if (recordedL123Viols.length > 0) {
    const openL123 = new Map<string, number>()
    const sigMap = new Map<string, Set<string>>()
    const mkKey = (p: string, s: string): string => `${p}\0${s}`
    for (const ev of priorAndDay) {
      const prop = String(ev.data.property ?? "")
      const subj = nonempty(ev.data.subject) ?? ""
      const sig = nonempty(ev.data.signature) ?? ""
      const isL123 = prop === "L1" || prop === "L2" || prop === "L3"
      if (ev.event === "property_violated" && isL123 && subj) {
        const k = mkKey(prop, subj)
        if (!openL123.has(k)) openL123.set(k, ev.ts)
        if (sig) {
          const sk = mkKey(prop, sig)
          let set = sigMap.get(sk)
          if (!set) {
            set = new Set()
            sigMap.set(sk, set)
          }
          set.add(k)
        }
      } else if (
        (ev.event === "property_healed" || ev.event === "fix_ticket_opened") &&
        isL123
      ) {
        if (subj && openL123.has(mkKey(prop, subj))) {
          openL123.delete(mkKey(prop, subj))
        } else if (sig && sigMap.has(mkKey(prop, sig))) {
          const sk = mkKey(prop, sig)
          const set = sigMap.get(sk)!
          sigMap.delete(sk)
          for (const k of set) openL123.delete(k)
        }
      } else if (ev.event === "wait_cycle_broken") {
        for (const k of Array.from(openL123.keys())) {
          if (k.startsWith("L2\0") && subj && k.slice(3).includes(subj)) {
            openL123.delete(k)
          }
        }
      }
    }
    let maxAge = 0.0
    for (const ts of openL123.values()) {
      const age = Math.max(0.0, effNow - ts)
      if (age > maxAge) maxAge = age
    }
    stuckVal = {
      open_count: openL123.size,
      max_age_s: round3(maxAge)
    }
  } else if (propsRes !== null) {
    const l123Live = propsRes.violations.filter((v) => {
      const p = isRecord(v.data) ? String(v.data.property ?? "") : ""
      return p === "L1" || p === "L2" || p === "L3"
    })
    if (l123Live.length > 0) {
      let maxAge = 0.0
      for (const v of l123Live) {
        const vd = isRecord(v.data) ? v.data : {}
        const age = Math.max(0.0, Number(vd.age_s || vd.silence_s || 0.0))
        if (age > maxAge) maxAge = age
      }
      stuckVal = { open_count: l123Live.length, max_age_s: round3(maxAge) }
    } else if (hasAplusTelemetry) {
      stuckVal = { open_count: 0, max_age_s: 0.0 }
    } else {
      stuckVal = UNKNOWN
    }
  } else {
    stuckVal = UNKNOWN
  }

  // 4. request_id_reuse
  const allS4 = new Set<string>()
  for (let idx = 0; idx < dayEvents.length; idx += 1) {
    const ev = dayEvents[idx]!
    if (ev.event === "property_violated" && ev.data.property === "S4") {
      allS4.add(nonempty(ev.data.subject) ?? `seq:${idx}`)
    }
  }
  if (propsRes !== null) {
    const s4Props = props.propsByProperty(propsRes, "S4")
    for (let idx = 0; idx < s4Props.length; idx += 1) {
      const v = s4Props[idx]!
      if (Number(v.ts || 0.0) >= sod) {
        const vd = isRecord(v.data) ? v.data : {}
        allS4.add(nonempty(vd.subject) ?? `live:${idx}`)
      }
    }
  }
  const hasAttempts = dayEvents.some((ev) => ATTEMPT_EVIDENCE_EVS.has(ev.event))
  const reqReuseVal: unknown =
    allS4.size > 0
      ? allS4.size
      : hasDay && (hasAttempts || hasAplusTelemetry)
        ? 0
        : UNKNOWN

  // 5. ticket_to_merge
  const ttmSamples: Array<number> = []
  const mergedTicketsSeen = new Set<string>()
  for (const ev of dayEvents) {
    if ((ev.event === "merged" || ev.event === "merged_outside_lane") && ev.repo) {
      const tk =
        ev.ticket !== null
          ? ev.ticket
          : ev.pr !== null
            ? (prToTicket.get(`${ev.repo}#${ev.pr}`) ?? null)
            : null
      if (tk !== null) {
        const tkey = `${ev.repo}#${tk}`
        if (!mergedTicketsSeen.has(tkey) && ticketStartedTs.has(tkey)) {
          const dur = ev.ts - ticketStartedTs.get(tkey)!
          if (dur >= 0.0) {
            mergedTicketsSeen.add(tkey)
            ttmSamples.push(dur)
          }
        }
      }
    }
  }
  ttmSamples.sort((a, b) => a - b)
  const ttmVal: unknown =
    ttmSamples.length > 0
      ? {
          median_s: percentile(ttmSamples, 0.5),
          p90_s: percentile(ttmSamples, 0.9),
          n: ttmSamples.length
        }
      : UNKNOWN

  // 6. tick_p95_ms
  const tickMsVals: Array<number> = []
  const reactionVals: Array<number> = []
  let lastObservedTs: number | null = null
  for (const ev of dayEvents) {
    if (ev.event === "tick_ended") {
      const rawMs =
        ev.data.ms !== undefined && ev.data.ms !== null ? ev.data.ms : ev.data.duration_ms
      const msVal = finite(rawMs)
      if (msVal !== null && msVal >= 0.0) tickMsVals.push(msVal)
    } else if (ev.event === "observed") {
      lastObservedTs = ev.ts
    } else if (ev.event === "activity_scheduled") {
      const obsTs = finite(ev.data.observed_ts)
      if (obsTs !== null && ev.ts >= obsTs) {
        reactionVals.push(ev.ts - obsTs)
      } else if (lastObservedTs !== null && ev.ts >= lastObservedTs) {
        reactionVals.push(ev.ts - lastObservedTs)
      }
    }
  }
  tickMsVals.sort((a, b) => a - b)
  reactionVals.sort((a, b) => a - b)
  const tickP95Val: unknown = tickMsVals.length > 0 ? percentile(tickMsVals, 0.95) : UNKNOWN
  const reactionP95Val: unknown =
    reactionVals.length > 0 ? percentile(reactionVals, 0.95) : UNKNOWN

  // 7. harness_lines & 8. tests_reading_live_state
  let recordedLines: unknown = null
  let recordedLiveReads: number | null = null
  for (const ev of dayEvents) {
    if (ev.event === "scorecard_day") {
      if (ev.data.lines !== undefined && ev.data.lines !== null) {
        recordedLines = ev.data.lines
      } else if (ev.data.harness_lines !== undefined && ev.data.harness_lines !== null) {
        recordedLines = ev.data.harness_lines
      }
      const lrt =
        ev.data.live_read_tests !== undefined && ev.data.live_read_tests !== null
          ? ev.data.live_read_tests
          : ev.data.tests_reading_live_state
      if (isNonNegInt(lrt)) recordedLiveReads = lrt
    } else if (ev.event === "observed") {
      const lrt =
        ev.data.live_read_tests !== undefined && ev.data.live_read_tests !== null
          ? ev.data.live_read_tests
          : ev.data.tests_reading_live_state
      if (isNonNegInt(lrt)) recordedLiveReads = lrt
    }
  }

  const effLinesRaw =
    opts?.lines !== undefined && opts.lines !== null ? opts.lines : recordedLines
  let linesVal: unknown
  let oldLinesVal: number | null = null
  if (isNonNegInt(effLinesRaw)) {
    linesVal = effLinesRaw
  } else if (isRecord(effLinesRaw)) {
    const rt = effLinesRaw.runtime
    const ol = Object.prototype.hasOwnProperty.call(effLinesRaw, "old") ? effLinesRaw.old : 0
    if (isNonNegInt(rt)) {
      linesVal = rt
      if (isNonNegInt(ol)) oldLinesVal = ol
    } else {
      linesVal = UNKNOWN
    }
  } else {
    linesVal = UNKNOWN
  }

  const optLrt = opts?.liveReadTests ?? opts?.live_read_tests
  const effLiveReads =
    optLrt !== undefined && optLrt !== null ? optLrt : recordedLiveReads
  const liveReadsVal: unknown = isNonNegInt(effLiveReads) ? effLiveReads : UNKNOWN

  // 9. load_induced_failures
  let workerTimeouts = 0
  let loadTimeoutVerdicts = 0
  const m4Loads: Array<number> = []
  let iosOnM4 = 0
  let hasLoadTelemetry = false
  for (const ev of dayEvents) {
    if (ev.event === "worker_timeout") {
      workerTimeouts += 1
    } else if (ev.event === "activity_ended") {
      hasLoadTelemetry = true
      const outS = String(ev.data.outcome ?? ev.data.status ?? "").toLowerCase()
      if (
        outS === "load_timeout" &&
        (ev.data.changed_verdict === true ||
          ev.data.verdict_changed === true ||
          ev.data.refused === true)
      ) {
        loadTimeoutVerdicts += 1
      }
    } else if (ev.event === "runner_health") {
      hasLoadTelemetry = true
      const runnerName = String(
        ev.data.runner || ev.actor || ev.item || "m4"
      ).toLowerCase()
      if (runnerName === "m4") {
        const ld = finite(
          ev.data.load !== undefined && ev.data.load !== null ? ev.data.load : ev.data.load1
        )
        if (ld !== null && ld >= 0.0) m4Loads.push(ld)
      }
    } else if (ev.event === "placed") {
      hasLoadTelemetry = true
      const runnerName = String(ev.data.runner ?? "").toLowerCase()
      const needs = ev.data.needs
      const needsStr = Array.isArray(needs)
        ? needs.map((x) => String(x).toLowerCase()).join(" ")
        : String(needs ?? "").toLowerCase()
      if (
        runnerName === "m4" &&
        (needsStr.includes("ios") ||
          needsStr.includes("xcode") ||
          String(ev.kind ?? "").toLowerCase().includes("ios"))
      ) {
        iosOnM4 += 1
      }
    }
  }
  m4Loads.sort((a, b) => a - b)
  const m4LoadP95: unknown = m4Loads.length > 0 ? percentile(m4Loads, 0.95) : UNKNOWN
  const loadFailVal: unknown =
    workerTimeouts > 0 || loadTimeoutVerdicts > 0
      ? workerTimeouts + loadTimeoutVerdicts
      : hasLoadTelemetry
        ? 0
        : UNKNOWN

  // 10. vacuous_proofs_merged
  const dayMerges = dayEvents.filter((ev) => MERGED_EVENTS.has(ev.event))
  const dayVerdicts = dayEvents.filter(
    (ev) =>
      (ev.event === "gate" || ev.event === "gate_verdict" || ev.event === "review") &&
      ev.kind !== "prereview"
  )
  const s5Targets = new Set<string>()
  if (propsRes !== null) {
    for (const v of props.propsByProperty(propsRes, "S5")) {
      if (v.repo && v.pr !== null && v.pr !== undefined && v.head) {
        s5Targets.add(`${String(v.repo)}#${String(v.pr)}@${String(v.head)}`)
      }
    }
  }
  for (const ev of dayEvents) {
    if (
      ev.event === "property_violated" &&
      ev.data.property === "S5" &&
      ev.repo &&
      ev.pr !== null &&
      ev.head
    ) {
      s5Targets.add(`${ev.repo}#${ev.pr}@${ev.head}`)
    }
  }
  const vacuousMergedVal: unknown =
    dayMerges.length > 0 || dayVerdicts.length > 0 || s5Targets.size > 0
      ? dayMerges.filter(
          (ev) =>
            ev.repo &&
            ev.pr !== null &&
            ev.head &&
            s5Targets.has(`${ev.repo}#${ev.pr}@${ev.head}`)
        ).length
      : UNKNOWN

  // 11. auto_handled_share
  const dayViols = dayEvents.filter((ev) => ev.event === "property_violated")
  let autoShareVal: unknown
  if (dayViols.length > 0) {
    const handledEvs = priorAndDay.filter(
      (ev) =>
        ev.event === "property_healed" ||
        ev.event === "fix_ticket_opened" ||
        ev.event === "wait_cycle_broken"
    )
    let handledCount = 0
    for (const vev of dayViols) {
      const vProp = String(vev.data.property ?? "")
      const vSubj = nonempty(vev.data.subject) ?? ""
      const vSig = nonempty(vev.data.signature) ?? ""
      let matched = false
      for (const hev of handledEvs) {
        if (hev.ts < vev.ts || hev.ts > vev.ts + 600.0) continue
        if (hev.event === "wait_cycle_broken" && vProp === "L2") {
          matched = true
          break
        }
        const hProp = String(hev.data.property ?? "")
        const hSubj = nonempty(hev.data.subject) ?? ""
        const hSig = nonempty(hev.data.signature) ?? ""
        if (
          hProp === vProp &&
          ((Boolean(vSubj) && hSubj === vSubj) || (Boolean(vSig) && hSig === vSig))
        ) {
          matched = true
          break
        }
      }
      if (matched) handledCount += 1
    }
    autoShareVal = round4(handledCount / dayViols.length)
  } else if (propsRes !== null) {
    if (hasAplusTelemetry && propsRes.violations.length === 0) {
      autoShareVal = 1.0
    } else if (propsRes.violations.length > 0 && hasAplusTelemetry) {
      autoShareVal = 0.0
    } else {
      autoShareVal = UNKNOWN
    }
  } else {
    autoShareVal = UNKNOWN
  }

  // 12. merges_per_day
  let mergesVal: unknown
  if (hasDay) {
    const seenMerges = new Set<string>()
    for (const ev of dayEvents) {
      if (ev.event === "merged" || ev.event === "partial_merged") {
        seenMerges.add(
          JSON.stringify([ev.repo, ev.pr, ev.head, ev.event])
        )
      }
    }
    mergesVal = seenMerges.size
  } else {
    mergesVal = UNKNOWN
  }

  const metrics: UnknownRecord = {
    human_relays_per_day: humanRelaysVal,
    red_main_per_day: redMainVal,
    stuck_states: stuckVal,
    request_id_reuse: reqReuseVal,
    ticket_to_merge: ttmVal,
    tick_p95_ms: tickP95Val,
    harness_lines: linesVal,
    tests_reading_live_state: liveReadsVal,
    load_induced_failures: loadFailVal,
    vacuous_proofs_merged: vacuousMergedVal,
    auto_handled_share: autoShareVal,
    merges_per_day: mergesVal
  }
  const details: UnknownRecord = {
    real_decisions_per_day: hasDay ? realDecisions : UNKNOWN,
    auto_revert_count: hasDay ? autoRevertCount : UNKNOWN,
    worker_timeout_count: hasDay ? workerTimeouts : UNKNOWN,
    alarm_raised_count: hasDay
      ? dayEvents.filter((ev) => ev.event === "alarm_raised").length
      : UNKNOWN,
    runner_health_m4_p95: m4LoadP95,
    ios_on_m4: hasLoadTelemetry ? iosOnM4 : UNKNOWN,
    reaction_p95_s: reactionP95Val,
    old_harness_lines: oldLinesVal !== null ? oldLinesVal : UNKNOWN
  }
  const eventData: UnknownRecord = {
    day,
    metrics: { ...metrics },
    details: { ...details }
  }
  if (linesVal !== UNKNOWN) eventData.lines = linesVal
  if (liveReadsVal !== UNKNOWN) eventData.live_read_tests = liveReadsVal

  const scoreEv: UnknownRecord = {
    v: JOURNAL_SCHEMA_VERSION,
    ts: effNow,
    event: "scorecard_day",
    actor: "score",
    data: eventData
  }
  return {
    day,
    now: effNow,
    metrics,
    details,
    event: scoreEv,
    unknown: unk
  }
}

export function assertAplus(scorecard: DayScorecard | UnknownRecord): APlusResult {
  if (!isRecord(scorecard)) {
    throw new Error(`unsupported scorecard type: ${typeof scorecard}`)
  }
  let m: UnknownRecord
  let det: UnknownRecord
  if (isRecord(scorecard.data) && isRecord(scorecard.data.metrics)) {
    m = scorecard.data.metrics
    det = isRecord(scorecard.data.details) ? scorecard.data.details : {}
  } else if (isRecord(scorecard.metrics)) {
    m = scorecard.metrics
    det = isRecord(scorecard.details) ? scorecard.details : {}
  } else {
    m = scorecard
    det = {}
  }

  const failures: Array<UnknownRecord> = []
  const fail = (
    row: number,
    metric: string,
    actual: unknown,
    target: string,
    reason: string
  ): void => {
    failures.push({ row, metric, actual, target, reason })
  }

  // 1
  const v1 = m.human_relays_per_day ?? UNKNOWN
  const rdec = det.real_decisions_per_day ?? UNKNOWN
  const f1 = finite(v1)
  const fRdec = finite(rdec)
  if (v1 === UNKNOWN || f1 === null) {
    fail(1, "human_relays_per_day", v1, "0 operational (<=3 real decisions)", "missing_evidence")
  } else if (f1 !== 0.0 || (rdec !== UNKNOWN && fRdec !== null && fRdec > 3.0)) {
    fail(1, "human_relays_per_day", v1, "0 operational (<=3 real decisions)", "above_target")
  }

  // 2
  const v2 = m.red_main_per_day ?? UNKNOWN
  const f2 = finite(v2)
  if (v2 === UNKNOWN || f2 === null) {
    fail(2, "red_main_per_day", v2, "0", "missing_evidence")
  } else if (f2 !== 0.0) {
    fail(2, "red_main_per_day", v2, "0", "above_target")
  }

  // 3
  const v3 = m.stuck_states ?? UNKNOWN
  if (!isRecord(v3)) {
    fail(3, "stuck_states", v3, "open_count=0, max_age_s<=900", "missing_evidence")
  } else {
    const oc = finite(v3.open_count)
    const ma = finite(v3.max_age_s)
    if (oc === null || ma === null) {
      fail(3, "stuck_states", { ...v3 }, "open_count=0, max_age_s<=900", "missing_evidence")
    } else if (oc !== 0.0 || ma > 900.0) {
      fail(3, "stuck_states", { ...v3 }, "open_count=0, max_age_s<=900", "above_target")
    }
  }

  // 4
  const v4 = m.request_id_reuse ?? UNKNOWN
  const f4 = finite(v4)
  if (v4 === UNKNOWN || f4 === null) {
    fail(4, "request_id_reuse", v4, "0", "missing_evidence")
  } else if (f4 !== 0.0) {
    fail(4, "request_id_reuse", v4, "0", "above_target")
  }

  // 5
  const v5 = m.ticket_to_merge ?? UNKNOWN
  if (!isRecord(v5)) {
    fail(5, "ticket_to_merge", v5, "median_s<=1800, p90_s<=7200, n>0", "missing_evidence")
  } else {
    const med = finite(v5.median_s)
    const p90 = finite(v5.p90_s)
    const n = finite(v5.n)
    if (med === null || p90 === null || n === null || n <= 0) {
      fail(5, "ticket_to_merge", { ...v5 }, "median_s<=1800, p90_s<=7200, n>0", "missing_evidence")
    } else if (med > 1800.0 || p90 > 7200.0) {
      fail(5, "ticket_to_merge", { ...v5 }, "median_s<=1800, p90_s<=7200, n>0", "above_target")
    }
  }

  // 6
  const v6 = m.tick_p95_ms ?? UNKNOWN
  const react = det.reaction_p95_s ?? UNKNOWN
  const f6 = finite(v6)
  const fReact = finite(react)
  if (v6 === UNKNOWN || f6 === null) {
    fail(6, "tick_p95_ms", v6, "<=2000 ms (reaction<=10s)", "missing_evidence")
  } else if (f6 > 2000.0 || (react !== UNKNOWN && fReact !== null && fReact > 10.0)) {
    fail(6, "tick_p95_ms", v6, "<=2000 ms (reaction<=10s)", "above_target")
  }

  // 7
  const v7 = m.harness_lines ?? UNKNOWN
  const oldL = det.old_harness_lines ?? UNKNOWN
  const f7 = finite(v7)
  const fOld = finite(oldL)
  if (v7 === UNKNOWN || f7 === null) {
    fail(7, "harness_lines", v7, "<=5000 (old=0)", "missing_evidence")
  } else if (f7 > 5000.0 || (oldL !== UNKNOWN && fOld !== null && fOld !== 0.0)) {
    fail(7, "harness_lines", v7, "<=5000 (old=0)", "above_target")
  }

  // 8
  const v8 = m.tests_reading_live_state ?? UNKNOWN
  const f8 = finite(v8)
  if (v8 === UNKNOWN || f8 === null) {
    fail(8, "tests_reading_live_state", v8, "0", "missing_evidence")
  } else if (f8 !== 0.0) {
    fail(8, "tests_reading_live_state", v8, "0", "above_target")
  }

  // 9
  const v9 = m.load_induced_failures ?? UNKNOWN
  const m4p = det.runner_health_m4_p95 ?? UNKNOWN
  const iosM4 = det.ios_on_m4 ?? UNKNOWN
  const f9 = finite(v9)
  const fM4p = finite(m4p)
  const fIosM4 = finite(iosM4)
  if (v9 === UNKNOWN || f9 === null) {
    fail(9, "load_induced_failures", v9, "0 (m4_p95<=28, ios_on_m4=0)", "missing_evidence")
  } else if (
    f9 !== 0.0 ||
    (m4p !== UNKNOWN && fM4p !== null && fM4p > 28.0) ||
    (iosM4 !== UNKNOWN && fIosM4 !== null && fIosM4 !== 0.0)
  ) {
    fail(9, "load_induced_failures", v9, "0 (m4_p95<=28, ios_on_m4=0)", "above_target")
  }

  // 10
  const v10 = m.vacuous_proofs_merged ?? UNKNOWN
  const f10 = finite(v10)
  if (v10 === UNKNOWN || f10 === null) {
    fail(10, "vacuous_proofs_merged", v10, "0", "missing_evidence")
  } else if (f10 !== 0.0) {
    fail(10, "vacuous_proofs_merged", v10, "0", "above_target")
  }

  // 11
  const v11 = m.auto_handled_share ?? UNKNOWN
  const f11 = finite(v11)
  if (v11 === UNKNOWN || f11 === null) {
    fail(11, "auto_handled_share", v11, ">=1.0 (100%)", "missing_evidence")
  } else if (f11 < 1.0) {
    fail(11, "auto_handled_share", v11, ">=1.0 (100%)", "below_target")
  }

  // 12
  const v12 = m.merges_per_day ?? UNKNOWN
  const f12 = finite(v12)
  if (v12 === UNKNOWN || f12 === null) {
    fail(12, "merges_per_day", v12, ">=150", "missing_evidence")
  } else if (f12 < 150.0) {
    fail(12, "merges_per_day", v12, ">=150", "below_target")
  }

  return {
    ok: failures.length === 0,
    failures,
    failed_rows: failures.map((f) => Number(f.row))
  }
}

export const scoreDayEffect = (
  stream: unknown,
  day: string,
  opts?: ScoreDayOptions
): Effect.Effect<DayScorecard> => Effect.sync(() => scoreDay(stream, day, opts))

export const assertAplusEffect = (
  scorecard: DayScorecard | UnknownRecord
): Effect.Effect<APlusResult> => Effect.sync(() => assertAplus(scorecard))
