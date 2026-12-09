import { Effect } from "effect"
import { JOURNAL_SCHEMA_VERSION } from "./events.generated"
import { MERGED_EVENTS } from "./claims"
import * as props from "./props"
import { asFinite, hasOwn, isRecord, round3, sOpt, type UnknownRecord } from "./util"

export const UNKNOWN = "unknown" as const
export const METRIC_ORDER = ["human_relays_per_day", "red_main_per_day", "stuck_states", "request_id_reuse", "ticket_to_merge", "tick_p95_ms", "harness_lines", "tests_reading_live_state", "load_induced_failures", "vacuous_proofs_merged", "auto_handled_share", "merges_per_day"] as const
const DAY_RE = /^([0-9]{4})-([0-9]{2})-([0-9]{2})$/
const APLUS_TELEMETRY_EVS = new Set(["tick_ended", "property_violated", "property_healed", "fix_ticket_opened", "main_checked", "runner_health", "placed", "place_wait", "activity_scheduled", "activity_started", "activity_heartbeat", "activity_ended", "scorecard_day"])
const ATTEMPT_EVIDENCE_EVS = new Set(["activity_scheduled", "activity_started", "attempt_started", "launched", "enqueued", "resend"])

export interface APlusResult { readonly ok: boolean; readonly failures: ReadonlyArray<UnknownRecord>; readonly failed_rows: ReadonlyArray<number> }
export interface DayScorecard { readonly day: string; readonly now: number; readonly metrics: UnknownRecord; readonly details: UnknownRecord; readonly event: UnknownRecord; readonly unknown: ReadonlyArray<UnknownRecord> }
export interface ScoreDayOptions { readonly now?: number | null; readonly lines?: number | Readonly<Record<string, number>> | null; readonly live_read_tests?: number | null; readonly liveReadTests?: number | null }

const isNonNegInt = (v: unknown): v is number => typeof v === "number" && Number.isInteger(v) && v >= 0
const round4 = (n: number): number => Math.round(n * 10000) / 10000
export const aplusToDict = (res: APlusResult): UnknownRecord => ({ ok: res.ok, failed_rows: [...res.failed_rows], failures: [...res.failures] })
export const scorecardToDict = (card: DayScorecard): UnknownRecord => ({ day: card.day, now: card.now, metrics: { ...card.metrics }, details: { ...card.details }, event: { ...card.event }, unknown_count: card.unknown.length })

function dayBounds(day: string): readonly [number, number] {
  const m = DAY_RE.exec(typeof day === "string" ? day.trim() : "")
  if (!m) throw new Error(`day must be YYYY-MM-DD, got ${String(day)}`)
  const y = Number.parseInt(m[1]!, 10), mo = Number.parseInt(m[2]!, 10), d = Number.parseInt(m[3]!, 10)
  const dt = new Date(Date.UTC(y, mo - 1, d, 0, 0, 0, 0))
  if (mo < 1 || mo > 12 || d < 1 || d > 31 || dt.getUTCFullYear() !== y || dt.getUTCMonth() !== mo - 1 || dt.getUTCDate() !== d) throw new Error(`day must be YYYY-MM-DD, got ${String(day)}`)
  const sod = dt.getTime() / 1000; return [sod, sod + 86400.0]
}
function percentile(sortedVals: ReadonlyArray<number>, q: number): number | null {
  const n = sortedVals.length; if (n === 0) return null; if (n === 1) return round3(sortedVals[0]!)
  const pos = q * (n - 1), lo = Math.floor(pos), hi = Math.min(n - 1, lo + 1)
  return round3(sortedVals[lo]! + (sortedVals[hi]! - sortedVals[lo]!) * (pos - lo))
}

export function scoreDay(stream: unknown, day: string, opts?: ScoreDayOptions): DayScorecard {
  const [sod, eod] = dayBounds(day), nowArg = opts?.now
  let effNow = eod
  if (nowArg !== undefined && nowArg !== null) {
    const nowF = asFinite(nowArg); if (nowF === null || nowF < 0) throw new Error(`now must be a non-negative finite number, got ${String(nowArg)}`)
    effNow = nowF >= sod ? Math.min(nowF, eod) : nowF
  }
  const [events, unk] = props.normalizeStream(stream)
  events.sort((a, b) => a.ts - b.ts)
  const priorAndDay = events.filter((ev) => ev.ts < eod && (nowArg == null || ev.ts <= effNow))
  const dayEvents = priorAndDay.filter((ev) => ev.ts >= sod)
  const prToTicket = new Map<string, number>(), ticketStartedTs = new Map<string, number>()
  for (const ev of priorAndDay) {
    if (ev.repo && ev.pr !== null && ev.ticket !== null) prToTicket.set(`${ev.repo}#${ev.pr}`, ev.ticket)
    if (ev.event === "ticket_started" && ev.repo && ev.ticket !== null) {
      const k = `${ev.repo}#${ev.ticket}`, prev = ticketStartedTs.get(k); if (prev === undefined || ev.ts < prev) ticketStartedTs.set(k, ev.ts)
    }
  }
  const hasDay = dayEvents.length > 0, hasAplusTelemetry = dayEvents.some((ev) => APLUS_TELEMETRY_EVS.has(ev.event))
  const propsRes = hasDay ? props.check(priorAndDay, { now: effNow }) : null

  let operationalRelays = 0, realDecisions = 0
  for (const ev of dayEvents) if (ev.event === "alarm_raised" || ev.event === "decision_raised") {
    const nc = props.normCat(ev.data.category ?? ev.kind)
    if (nc !== null && props.IRREVERSIBLE_CATEGORIES.has(nc)) { if (ev.event === "decision_raised") realDecisions += 1 } else operationalRelays += 1
  }
  const mainChecked = dayEvents.filter((ev) => ev.event === "main_checked"), autoRevertCount = dayEvents.filter((ev) => ev.event === "auto_revert").length
  const redMainVal: unknown = mainChecked.length > 0 ? mainChecked.filter((ev) => String(ev.data.state ?? ev.data.status ?? "").toLowerCase() === "red").length : UNKNOWN

  const recordedL123 = priorAndDay.filter((ev) => ev.event === "property_violated" && (ev.data.property === "L1" || ev.data.property === "L2" || ev.data.property === "L3"))
  let stuckVal: unknown = UNKNOWN
  if (recordedL123.length > 0) {
    const open = new Map<string, number>(), sigMap = new Map<string, Set<string>>(), mk = (p: string, s: string) => `${p}\0${s}`
    for (const ev of priorAndDay) {
      const prop = String(ev.data.property ?? ""), subj = sOpt(ev.data.subject) ?? "", sig = sOpt(ev.data.signature) ?? "", isL = prop === "L1" || prop === "L2" || prop === "L3"
      if (ev.event === "property_violated" && isL && subj) {
        const k = mk(prop, subj); if (!open.has(k)) open.set(k, ev.ts)
        if (sig) { const sk = mk(prop, sig), set = sigMap.get(sk) ?? new Set(); set.add(k); sigMap.set(sk, set) }
      } else if ((ev.event === "property_healed" || ev.event === "fix_ticket_opened") && isL) {
        if (subj && open.has(mk(prop, subj))) open.delete(mk(prop, subj))
        else if (sig && sigMap.has(mk(prop, sig))) { const sk = mk(prop, sig); for (const k of sigMap.get(sk)!) open.delete(k); sigMap.delete(sk) }
      } else if (ev.event === "wait_cycle_broken") for (const k of Array.from(open.keys())) if (k.startsWith("L2\0") && subj && k.slice(3).includes(subj)) open.delete(k)
    }
    let maxAge = 0.0; for (const ts of open.values()) maxAge = Math.max(maxAge, effNow - ts)
    stuckVal = { open_count: open.size, max_age_s: round3(maxAge) }
  } else if (propsRes) {
    const l123 = propsRes.violations.filter((v) => isRecord(v.data) && (v.data.property === "L1" || v.data.property === "L2" || v.data.property === "L3"))
    if (l123.length > 0) stuckVal = { open_count: l123.length, max_age_s: round3(l123.reduce((m, v) => Math.max(m, isRecord(v.data) ? Number(v.data.age_s || v.data.silence_s || 0.0) : 0.0), 0.0)) }
    else if (hasAplusTelemetry) stuckVal = { open_count: 0, max_age_s: 0.0 }
  }

  const allS4 = new Set<string>()
  dayEvents.forEach((ev, i) => { if (ev.event === "property_violated" && ev.data.property === "S4") allS4.add(sOpt(ev.data.subject) ?? `seq:${i}`) })
  if (propsRes) props.propsByProperty(propsRes, "S4").forEach((v, i) => { if (Number(v.ts || 0.0) >= sod) allS4.add((isRecord(v.data) ? sOpt(v.data.subject) : null) ?? `live:${i}`) })
  const reqReuseVal: unknown = allS4.size > 0 ? allS4.size : hasDay && (dayEvents.some((ev) => ATTEMPT_EVIDENCE_EVS.has(ev.event)) || hasAplusTelemetry) ? 0 : UNKNOWN

  const ttmSamples: Array<number> = [], mergedSeen = new Set<string>()
  for (const ev of dayEvents) if ((ev.event === "merged" || ev.event === "merged_outside_lane") && ev.repo) {
    const tk = ev.ticket ?? (ev.pr !== null ? (prToTicket.get(`${ev.repo}#${ev.pr}`) ?? null) : null)
    if (tk !== null) { const k = `${ev.repo}#${tk}`, st = ticketStartedTs.get(k); if (!mergedSeen.has(k) && st !== undefined && ev.ts >= st) { mergedSeen.add(k); ttmSamples.push(ev.ts - st) } }
  }
  ttmSamples.sort((a, b) => a - b)
  const ttmVal: unknown = ttmSamples.length > 0 ? { median_s: percentile(ttmSamples, 0.5), p90_s: percentile(ttmSamples, 0.9), n: ttmSamples.length } : UNKNOWN

  const tickMs: Array<number> = [], reactVals: Array<number> = []
  let lastObs: number | null = null
  for (const ev of dayEvents) {
    if (ev.event === "tick_ended") { const mv = asFinite(ev.data.ms ?? ev.data.duration_ms); if (mv !== null && mv >= 0.0) tickMs.push(mv) }
    else if (ev.event === "observed") lastObs = ev.ts
    else if (ev.event === "activity_scheduled") { const ot = asFinite(ev.data.observed_ts); if (ot !== null && ev.ts >= ot) reactVals.push(ev.ts - ot); else if (lastObs !== null && ev.ts >= lastObs) reactVals.push(ev.ts - lastObs) }
  }
  tickMs.sort((a, b) => a - b); reactVals.sort((a, b) => a - b)
  const tickP95Val: unknown = tickMs.length > 0 ? percentile(tickMs, 0.95) : UNKNOWN, reactionP95Val: unknown = reactVals.length > 0 ? percentile(reactVals, 0.95) : UNKNOWN

  let recordedLines: unknown = null, recordedLiveReads: number | null = null
  for (const ev of dayEvents) {
    if (ev.event === "scorecard_day") { recordedLines = ev.data.lines ?? ev.data.harness_lines ?? recordedLines; const lrt = ev.data.live_read_tests ?? ev.data.tests_reading_live_state; if (isNonNegInt(lrt)) recordedLiveReads = lrt }
    else if (ev.event === "observed") { const lrt = ev.data.live_read_tests ?? ev.data.tests_reading_live_state; if (isNonNegInt(lrt)) recordedLiveReads = lrt }
  }
  const effLines = opts?.lines ?? recordedLines
  let linesVal: unknown = UNKNOWN, oldLinesVal: number | null = null
  if (isNonNegInt(effLines)) linesVal = effLines
  else if (isRecord(effLines) && isNonNegInt(effLines.runtime)) { linesVal = effLines.runtime; const ol = hasOwn(effLines, "old") ? effLines.old : 0; if (isNonNegInt(ol)) oldLinesVal = ol }
  const effLiveReads = opts?.liveReadTests ?? opts?.live_read_tests ?? recordedLiveReads, liveReadsVal: unknown = isNonNegInt(effLiveReads) ? effLiveReads : UNKNOWN

  let workerTimeouts = 0, loadTimeoutVerdicts = 0, iosOnM4 = 0, hasLoadTelemetry = false
  const m4Loads: Array<number> = []
  for (const ev of dayEvents) {
    if (ev.event === "worker_timeout") workerTimeouts += 1
    else if (ev.event === "activity_ended") {
      hasLoadTelemetry = true
      if (String(ev.data.outcome ?? ev.data.status ?? "").toLowerCase() === "load_timeout" && (ev.data.changed_verdict === true || ev.data.verdict_changed === true || ev.data.refused === true)) loadTimeoutVerdicts += 1
    } else if (ev.event === "runner_health") {
      hasLoadTelemetry = true
      if (String(ev.data.runner || ev.actor || ev.item || "m4").toLowerCase() === "m4") { const ld = asFinite(ev.data.load ?? ev.data.load1); if (ld !== null && ld >= 0.0) m4Loads.push(ld) }
    } else if (ev.event === "placed") {
      hasLoadTelemetry = true
      const needsStr = Array.isArray(ev.data.needs) ? ev.data.needs.map((x) => String(x).toLowerCase()).join(" ") : String(ev.data.needs ?? "").toLowerCase()
      if (String(ev.data.runner ?? "").toLowerCase() === "m4" && (needsStr.includes("ios") || needsStr.includes("xcode") || String(ev.kind ?? "").toLowerCase().includes("ios"))) iosOnM4 += 1
    }
  }
  m4Loads.sort((a, b) => a - b)
  const m4LoadP95: unknown = m4Loads.length > 0 ? percentile(m4Loads, 0.95) : UNKNOWN
  const loadFailVal: unknown = workerTimeouts > 0 || loadTimeoutVerdicts > 0 ? workerTimeouts + loadTimeoutVerdicts : hasLoadTelemetry ? 0 : UNKNOWN

  const dayMerges = dayEvents.filter((ev) => MERGED_EVENTS.has(ev.event))
  const dayVerdicts = dayEvents.filter((ev) => (ev.event === "gate" || ev.event === "gate_verdict" || ev.event === "review") && ev.kind !== "prereview")
  const s5Targets = new Set<string>()
  if (propsRes) for (const v of props.propsByProperty(propsRes, "S5")) if (v.repo && v.pr != null && v.head) s5Targets.add(`${v.repo}#${v.pr}@${v.head}`)
  for (const ev of dayEvents) if (ev.event === "property_violated" && ev.data.property === "S5" && ev.repo && ev.pr !== null && ev.head) s5Targets.add(`${ev.repo}#${ev.pr}@${ev.head}`)
  const vacuousMergedVal: unknown = dayMerges.length > 0 || dayVerdicts.length > 0 || s5Targets.size > 0 ? dayMerges.filter((ev) => ev.repo && ev.pr !== null && ev.head && s5Targets.has(`${ev.repo}#${ev.pr}@${ev.head}`)).length : UNKNOWN

  const dayViols = dayEvents.filter((ev) => ev.event === "property_violated")
  let autoShareVal: unknown = UNKNOWN
  if (dayViols.length > 0) {
    const handledEvs = priorAndDay.filter((ev) => ev.event === "property_healed" || ev.event === "fix_ticket_opened" || ev.event === "wait_cycle_broken")
    let handledCount = 0
    for (const vev of dayViols) {
      const vp = String(vev.data.property ?? ""), vs = sOpt(vev.data.subject) ?? "", vg = sOpt(vev.data.signature) ?? ""
      if (handledEvs.some((hev) => hev.ts >= vev.ts && hev.ts <= vev.ts + 600.0 && ((hev.event === "wait_cycle_broken" && vp === "L2") || (String(hev.data.property ?? "") === vp && ((Boolean(vs) && (sOpt(hev.data.subject) ?? "") === vs) || (Boolean(vg) && (sOpt(hev.data.signature) ?? "") === vg)))))) handledCount += 1
    }
    autoShareVal = round4(handledCount / dayViols.length)
  } else if (propsRes && hasAplusTelemetry) autoShareVal = propsRes.violations.length === 0 ? 1.0 : 0.0

  let mergesVal: unknown = UNKNOWN
  if (hasDay) {
    const seenM = new Set<string>(); for (const ev of dayEvents) if (ev.event === "merged" || ev.event === "partial_merged") seenM.add(JSON.stringify([ev.repo, ev.pr, ev.head, ev.event]))
    mergesVal = seenM.size
  }
  const metrics: UnknownRecord = { human_relays_per_day: hasDay ? operationalRelays : UNKNOWN, red_main_per_day: redMainVal, stuck_states: stuckVal, request_id_reuse: reqReuseVal, ticket_to_merge: ttmVal, tick_p95_ms: tickP95Val, harness_lines: linesVal, tests_reading_live_state: liveReadsVal, load_induced_failures: loadFailVal, vacuous_proofs_merged: vacuousMergedVal, auto_handled_share: autoShareVal, merges_per_day: mergesVal }
  const details: UnknownRecord = { real_decisions_per_day: hasDay ? realDecisions : UNKNOWN, auto_revert_count: hasDay ? autoRevertCount : UNKNOWN, worker_timeout_count: hasDay ? workerTimeouts : UNKNOWN, alarm_raised_count: hasDay ? dayEvents.filter((ev) => ev.event === "alarm_raised").length : UNKNOWN, runner_health_m4_p95: m4LoadP95, ios_on_m4: hasLoadTelemetry ? iosOnM4 : UNKNOWN, reaction_p95_s: reactionP95Val, old_harness_lines: oldLinesVal !== null ? oldLinesVal : UNKNOWN }
  const eventData: UnknownRecord = { day, metrics: { ...metrics }, details: { ...details } }
  if (linesVal !== UNKNOWN) eventData.lines = linesVal; if (liveReadsVal !== UNKNOWN) eventData.live_read_tests = liveReadsVal
  return { day, now: effNow, metrics, details, event: { v: JOURNAL_SCHEMA_VERSION, ts: effNow, event: "scorecard_day", actor: "score", data: eventData }, unknown: unk }
}

export function assertAplus(scorecard: DayScorecard | UnknownRecord): APlusResult {
  if (!isRecord(scorecard)) throw new Error(`unsupported scorecard type: ${typeof scorecard}`)
  const [m, det] = isRecord(scorecard.data) && isRecord(scorecard.data.metrics) ? [scorecard.data.metrics, isRecord(scorecard.data.details) ? scorecard.data.details : {}]
    : isRecord(scorecard.metrics) ? [scorecard.metrics, isRecord(scorecard.details) ? scorecard.details : {}] : [scorecard, {}]
  const failures: Array<UnknownRecord> = []
  const fail = (row: number, metric: string, actual: unknown, target: string, reason: string) => failures.push({ row, metric, actual, target, reason })
  const checkScalar = (row: number, metric: string, target: string, bad: (v: number) => boolean, reason = "above_target") => {
    const raw = m[metric] ?? UNKNOWN, f = asFinite(raw)
    if (raw === UNKNOWN || f === null) fail(row, metric, raw, target, "missing_evidence"); else if (bad(f)) fail(row, metric, raw, target, reason)
  }
  const rdec = det.real_decisions_per_day ?? UNKNOWN, fRdec = asFinite(rdec)
  checkScalar(1, "human_relays_per_day", "0 operational (<=3 real decisions)", (f) => f !== 0.0 || (rdec !== UNKNOWN && fRdec !== null && fRdec > 3.0))
  checkScalar(2, "red_main_per_day", "0", (f) => f !== 0.0)
  const v3 = m.stuck_states ?? UNKNOWN
  if (!isRecord(v3)) fail(3, "stuck_states", v3, "open_count=0, max_age_s<=900", "missing_evidence")
  else { const oc = asFinite(v3.open_count), ma = asFinite(v3.max_age_s); if (oc === null || ma === null) fail(3, "stuck_states", { ...v3 }, "open_count=0, max_age_s<=900", "missing_evidence"); else if (oc !== 0.0 || ma > 900.0) fail(3, "stuck_states", { ...v3 }, "open_count=0, max_age_s<=900", "above_target") }
  checkScalar(4, "request_id_reuse", "0", (f) => f !== 0.0)
  const v5 = m.ticket_to_merge ?? UNKNOWN
  if (!isRecord(v5)) fail(5, "ticket_to_merge", v5, "median_s<=1800, p90_s<=7200, n>0", "missing_evidence")
  else { const med = asFinite(v5.median_s), p90 = asFinite(v5.p90_s), n = asFinite(v5.n); if (med === null || p90 === null || n === null || n <= 0) fail(5, "ticket_to_merge", { ...v5 }, "median_s<=1800, p90_s<=7200, n>0", "missing_evidence"); else if (med > 1800.0 || p90 > 7200.0) fail(5, "ticket_to_merge", { ...v5 }, "median_s<=1800, p90_s<=7200, n>0", "above_target") }
  const react = det.reaction_p95_s ?? UNKNOWN, fReact = asFinite(react)
  checkScalar(6, "tick_p95_ms", "<=2000 ms (reaction<=10s)", (f) => f > 2000.0 || (react !== UNKNOWN && fReact !== null && fReact > 10.0))
  const oldL = det.old_harness_lines ?? UNKNOWN, fOld = asFinite(oldL)
  checkScalar(7, "harness_lines", "<=5000 (old=0)", (f) => f > 5000.0 || (oldL !== UNKNOWN && fOld !== null && fOld !== 0.0))
  checkScalar(8, "tests_reading_live_state", "0", (f) => f !== 0.0)
  const m4p = det.runner_health_m4_p95 ?? UNKNOWN, iosM4 = det.ios_on_m4 ?? UNKNOWN, fM4p = asFinite(m4p), fIos = asFinite(iosM4)
  checkScalar(9, "load_induced_failures", "0 (m4_p95<=28, ios_on_m4=0)", (f) => f !== 0.0 || (m4p !== UNKNOWN && fM4p !== null && fM4p > 28.0) || (iosM4 !== UNKNOWN && fIos !== null && fIos !== 0.0))
  checkScalar(10, "vacuous_proofs_merged", "0", (f) => f !== 0.0)
  checkScalar(11, "auto_handled_share", ">=1.0 (100%)", (f) => f < 1.0, "below_target")
  checkScalar(12, "merges_per_day", ">=150", (f) => f < 150.0, "below_target")
  return { ok: failures.length === 0, failures, failed_rows: failures.map((f) => Number(f.row)) }
}

export const scoreDayEffect = (stream: unknown, day: string, opts?: ScoreDayOptions): Effect.Effect<DayScorecard> => Effect.sync(() => scoreDay(stream, day, opts))
export const assertAplusEffect = (scorecard: DayScorecard | UnknownRecord): Effect.Effect<APlusResult> => Effect.sync(() => assertAplus(scorecard))
