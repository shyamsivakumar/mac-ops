import { Effect } from "effect"
import { asFinite, asNonEmptyString, hasOwn, HEX_SHA_RE, isRecord, isSeq, KNOWN_EVENTS, partition1, round1, round3, rsplit1, type UnknownRecord } from "./util"

export const FIRST_HEARTBEAT_SECONDS = 120.0, MODEL_SILENCE_SECONDS = 600.0, TOOL_SILENCE_SECONDS = 3000.0, BACKSTOP_SECONDS = 8100.0, WARN_SECONDS = 600.0
export const DEFAULT_NO_PR_GRACE = 300.0, MIN_NO_PR_GRACE = 60.0, MAX_NO_PR_GRACE = 900.0, SUPERSEDED_GRACE_SECONDS = 300.0, PARTIAL_MERGE_GRACE = 10.0
export const STALL_CAP = 3, LOOP_FAILURE_CAP = 3, DAILY_RELAUNCH_CAP = 2, EARLY_END_LOOP_CAP = 2

export interface ActivityTimeoutConfig { readonly first_heartbeat_seconds: number; readonly model_silence_seconds: number; readonly tool_silence_seconds: number; readonly wall_cap_seconds: number }
const SEED_TIMEOUTS: ActivityTimeoutConfig = { first_heartbeat_seconds: FIRST_HEARTBEAT_SECONDS, model_silence_seconds: MODEL_SILENCE_SECONDS, tool_silence_seconds: TOOL_SILENCE_SECONDS, wall_cap_seconds: BACKSTOP_SECONDS }
export const ACTIVITY_TIMEOUTS: Readonly<Record<string, ActivityTimeoutConfig>> = Object.fromEntries(["gate", "fix", "build", "review", "prereview", "vote", "check", "panel", "continue", "default"].map((k) => [k, SEED_TIMEOUTS]))

const ACT_ATT_RE = /^([a-z][a-z0-9_-]*):([^#:\s]+)#(\d+):(-|[0-9a-fA-F]{7,40}):a(\d+)$/
const TICKET_ATT_RE = /^ticket:([^#:\s]+)#(\d+):a(\d+)$/
const HEADED_ATT_RE = /^(gate|review|prereview|vote|fix|prereview-fix|check|continue):([^#:\s]+)#(\d+):([0-9a-f]{7,40})(?::(.*))?$/
const CLAIM_OWNER_PR_RE = /^(?:check|fix|continue|prereview-fix|review|prereview|vote):([^#:\s]+)#(\d+)(?::|\s|$)/
const RETRY_SUFFIX_RE = /(?::(?:[a-z0-9._-]+:)?retry\d*)+$/i, COORDQ_ITEM_RE = /\(coordq #(\d+)\)\s*$/, EXEMPT_TITLE_RE = /ascend|herdr|coordinator|staging test and promote/i
const FAILED_OUTCOMES = new Set(["failed", "interrupted", "stopped", "cut", "lost", "timed_out", "load_timeout"])
const RUN_EVENTS = new Set(["enqueued", "attempt_started", "launched", "attempt_ended", "job_ended", "thread_ended", "thread_archived", "dropped", "launch_failed", "run_reaped", "activity_scheduled", "activity_started", "activity_heartbeat", "activity_ended"])
const CLAIM_ACTIONS = new Set(["acquire", "handover", "stuck", "release"])
const ENDED_RUN_STATUSES = new Set(["ended", "dropped", "failed", "reaped"])
const TERMINAL_OUTCOMES = new Set(["ok", "completed", "finished", "interrupted", "failed", "stopped", "cancelled", "rolled_back", "archived", "cut", "lost", "timed_out", "load_timeout", "refused"])

export interface DeadRun { readonly run_id: string; readonly category: string; readonly reason: string; readonly action: string; readonly repo: string | null; readonly ticket: number | null; readonly pr: number | null; readonly head: string | null; readonly thread: string | null; readonly attempt: unknown; readonly kind: string | null; readonly age_seconds: number | null; readonly silence_seconds: number | null; readonly claim_ids: ReadonlyArray<string> }
export interface ClaimToFree { readonly claim_id: string; readonly repo: string | null; readonly ticket: number | null; readonly owner: string; readonly reason: string; readonly thread: string | null; readonly pr: number | null; readonly run_id: string | null }
export interface ReapPlan { readonly runs: ReadonlyArray<DeadRun>; readonly claims: ReadonlyArray<ClaimToFree>; readonly events: ReadonlyArray<UnknownRecord>; readonly unknown: ReadonlyArray<UnknownRecord>; readonly warnings: ReadonlyArray<UnknownRecord> }
export interface CutOptions { readonly kind?: string | null; readonly limits?: UnknownRecord | null; readonly activity_kind?: string | null; readonly activityKind?: string | null; readonly require_first_heartbeat?: boolean; readonly requireFirstHeartbeat?: boolean }

const nonempty = (v: unknown): string | null => (typeof v === "string" && v.trim().length > 0 ? v : null)
const isIntVal = (v: unknown): v is number => typeof v === "number" && Number.isInteger(v)
const posInt = (v: unknown, digits = false): readonly [number | null, boolean] => v == null ? [null, true] : isIntVal(v) ? (v > 0 ? [v, true] : [null, false]) : (digits && typeof v === "string" && /^[0-9]+$/.test(v) ? (Number.parseInt(v, 10) > 0 ? [Number.parseInt(v, 10), true] : [null, false]) : [null, false])
const ownerCoordqItem = (owner: string): number | null => { const m = COORDQ_ITEM_RE.exec(owner); return m?.[1] ? Number.parseInt(m[1], 10) : null }
const claimOwnerPr = (owner: string, repoL: string): number | null => { const m = CLAIM_OWNER_PR_RE.exec(partition1(owner, " (coordq #")[0]); return m?.[1] && m[2] && m[1].toLowerCase() === repoL ? Number.parseInt(m[2], 10) : null }
const sameHead = (a: string | null | undefined, b: string | null | undefined): boolean => { if (!a || !b) return false; const al = a.toLowerCase(), bl = b.toLowerCase(); return al === bl || (HEX_SHA_RE.test(al) && HEX_SHA_RE.test(bl) && (al.startsWith(bl) || bl.startsWith(al))) }

interface AttemptMeta { kind?: string; repo?: string; ticket?: number; pr?: number; head?: string; attempt_num?: number }
const KIND_REMAP: Readonly<Record<string, string>> = { "prereview-fix": "fix", prereview: "review", vote: "gate" }
function parseAttemptMeta(att: unknown): AttemptMeta {
  if (typeof att !== "string" || !att) return {}
  const mAct = ACT_ATT_RE.exec(att)
  if (mAct?.[1] && mAct[2] && mAct[3] && mAct[4] && mAct[5]) {
    const k = KIND_REMAP[mAct[1]] ?? mAct[1], r = mAct[2], n = Number.parseInt(mAct[3], 10), h = mAct[4], a = Number.parseInt(mAct[5], 10)
    return h === "-" ? { kind: k, repo: r, ticket: n, attempt_num: a } : { kind: k, repo: r, pr: n, head: h.toLowerCase(), attempt_num: a }
  }
  const mTk = TICKET_ATT_RE.exec(att)
  if (mTk?.[1] && mTk[2] && mTk[3]) return { kind: "build", repo: mTk[1], ticket: Number.parseInt(mTk[2], 10), attempt_num: Number.parseInt(mTk[3], 10) }
  const mH = HEADED_ATT_RE.exec(att)
  if (mH?.[1] && mH[2] && mH[3] && mH[4]) {
    const suf = mH[5], attN = suf?.startsWith("a") && /^[0-9]+$/.test(suf.slice(1)) && Number.parseInt(suf.slice(1), 10) > 0 ? Number.parseInt(suf.slice(1), 10) : undefined
    return { kind: KIND_REMAP[mH[1]] ?? mH[1], repo: mH[2], pr: Number.parseInt(mH[3], 10), head: mH[4], ...(attN !== undefined ? { attempt_num: attN } : {}) }
  }
  return {}
}
const attNum = (rk: string, att: unknown): number | null => parseAttemptMeta(rk).attempt_num ?? (isIntVal(att) ? att : null)
const exemptRun = (title: string | null | undefined, obs: UnknownRecord, repo: string | null | undefined, excluded: ReadonlySet<string>): boolean =>
  Boolean((repo && excluded.has(repo.toLowerCase())) || (title && EXEMPT_TITLE_RE.test(title)) || (typeof obs.branch === "string" && obs.branch.startsWith("herdr/")) || obs.pinned || obs.blockedOnThreadWait || obs.pendingBackgroundTasks || obs.waiting_heavy)

function timeoutLimits(ak: string | null | undefined, limits: UnknownRecord | null | undefined): readonly [number, number, number, number] {
  const seed = (ak && ACTIVITY_TIMEOUTS[ak]) || ACTIVITY_TIMEOUTS.default!
  const km = limits && ak && isRecord(limits[ak]) ? (limits[ak] as UnknownRecord) : null
  const pick = (k: keyof ActivityTimeoutConfig): number => {
    for (const v of [ak && limits ? asFinite(limits[`${ak}:${k}`]) : null, km ? asFinite(km[k]) : null, limits ? asFinite(limits[k]) : null]) if (v !== null && v > 0) return v
    return seed[k]
  }
  return [pick("first_heartbeat_seconds"), pick("model_silence_seconds"), pick("tool_silence_seconds"), pick("wall_cap_seconds")]
}
export function cutDecision(age: number, silence: number | null, toolInProgress = false, opts?: CutOptions): readonly [boolean, string, number, number] {
  const kind = opts?.kind ?? null, limits = opts?.limits ?? null, ak = opts?.activity_kind ?? opts?.activityKind ?? null, reqHb = opts?.require_first_heartbeat ?? opts?.requireFirstHeartbeat ?? false
  const [firstHb, modelSil, toolSil, wallCap] = timeoutLimits(ak, limits)
  if (age > wallCap) return [true, "backstop_timeout", wallCap, age]
  if (silence === null) return reqHb && age > firstHb ? [true, "first_heartbeat_timeout", firstHb, age] : [false, "backstop_timeout", wallCap, age]
  if (limits && kind) { const lv = asFinite(limits[kind]); if (lv !== null && lv !== 0) return [silence > lv, `learned_${kind}`, lv, silence] }
  const [lim, rsn] = toolInProgress ? [toolSil, "tool_silence"] : [modelSil, "model_silence"]
  return [silence > lim, rsn, lim, silence]
}

interface CoercedReapEvent { ts: number; event: string; ticket: number | null; pr: number | null; item: string | number | null; attempt: string | number | null; data: UnknownRecord; actor: string | null; repo: string | null; head: string | null; thread: string | null; kind: string | null; model: string | null }
function coerceEvent(raw: unknown, idx: number): readonly [CoercedReapEvent | null, UnknownRecord | null] {
  if (!isRecord(raw)) return [null, { index: idx, event: null, reason: "not_a_mapping" }]
  const ev = nonempty(raw.event); if (!ev) return [null, { index: idx, event: null, reason: "missing_event" }]
  const err = (r: string): readonly [null, UnknownRecord] => [null, { index: idx, event: ev, reason: r }]
  const ts = asFinite(raw.ts); if (ts === null) return err("bad_ts"); if (!KNOWN_EVENTS.has(ev)) return err("unknown_event")
  if (raw.data != null && !isRecord(raw.data)) return err("bad_data")
  const d: UnknownRecord = isRecord(raw.data) ? raw.data : {}, [pr, prOk] = posInt(raw.pr, false), [ticket, tkOk] = posInt(raw.ticket, true)
  if (!prOk || !tkOk) return err("bad_target_id")
  const strs: Record<"actor" | "repo" | "head" | "thread" | "kind" | "model", string | null> = { actor: null, repo: null, head: null, thread: null, kind: null, model: null }
  for (const f of ["actor", "repo", "head", "thread", "kind", "model"] as const) { if (raw[f] != null && typeof raw[f] !== "string") return err("bad_field_type"); strs[f] = (raw[f] as string | undefined) ?? null }
  const item = raw.item === undefined ? null : raw.item, attempt = raw.attempt === undefined ? null : raw.attempt
  if ((item !== null && typeof item !== "string" && !isIntVal(item)) || (attempt !== null && typeof attempt !== "string" && !isIntVal(attempt))) return err("bad_identity")
  if (ev === "attempt_ended" || ev === "job_ended" || ev === "thread_ended" || ev === "activity_ended") {
    if ((d.status != null && typeof d.status !== "string") || (d.outcome != null && typeof d.outcome !== "string") || (!nonempty(d.status) && !nonempty(d.outcome))) return err("bad_status")
  }
  if ((ev === "activity_scheduled" || ev === "activity_started" || ev === "activity_heartbeat" || ev === "activity_ended") && !nonempty(attempt) && !nonempty(strs.thread)) return err("bad_identity")
  if (ev === "claim") {
    const exp = asFinite(d.expires_at)
    if (!strs.repo || ticket === null || typeof d.claim_id !== "string" || !d.claim_id || typeof d.action !== "string" || !CLAIM_ACTIONS.has(d.action) || typeof d.owner !== "string" || !Array.isArray(d.files) || !d.files.every((p) => typeof p === "string") || exp === null || exp <= 0 || (hasOwn(d, "hint") && (typeof d.hint !== "string" || typeof d.reason !== "string"))) return err("bad_claim_payload")
  }
  if (ev === "claim_released" && !(d.claim_id != null ? typeof d.claim_id === "string" && d.claim_id.trim().length > 0 : Boolean(strs.repo) && ticket !== null)) return err("bad_claim_payload")
  if (ev === "run_reaped" && !nonempty(d.run_id) && !nonempty(attempt) && !nonempty(strs.thread)) return err("bad_reap_payload")
  return [{ ts, event: ev, ticket, pr, item: item as string | number | null, attempt: attempt as string | number | null, data: d, ...strs }, null]
}

function workTargetKey(ev: CoercedReapEvent, rec: RunRec | null = null): string | null {
  const s = rec ?? ev, m = parseAttemptMeta(ev.attempt ?? s.attempt), kind = ev.kind ?? s.kind ?? m.kind ?? null, repo = ev.repo ?? s.repo ?? m.repo ?? null, head = ev.head ?? s.head ?? m.head ?? null
  const pr = ev.pr ?? s.pr ?? m.pr ?? null, ticket = ev.ticket ?? s.ticket ?? m.ticket ?? null
  if (repo && pr !== null && head) return `pr:${kind ?? "run"}:${repo.toLowerCase()}#${pr}:${head.toLowerCase().slice(0, 7)}`
  if (repo && ticket !== null) return `ticket:${repo.toLowerCase()}#${ticket}`
  const attRaw = ev.attempt ?? s.attempt, att = typeof attRaw === "string" && attRaw ? attRaw : asNonEmptyString(ev.data.request)
  return att ? `att:${att.replace(RETRY_SUFFIX_RE, "")}` : null
}
const makeDead = (r: RunRec, category: string, reason: string, action: string, opts?: { age?: number | null; sil?: number | null; cids?: ReadonlyArray<string> }): DeadRun => ({
  run_id: String(r.run_id), category, reason, action, repo: r.repo, ticket: r.ticket, pr: r.pr, head: r.head, thread: r.thread, attempt: r.attempt, kind: r.kind,
  age_seconds: opts?.age == null ? null : round3(opts.age), silence_seconds: opts?.sil == null ? null : round3(opts.sil), claim_ids: opts?.cids ? [...opts.cids] : []
})
function buildEvents(runs: ReadonlyArray<DeadRun>, claims: ReadonlyArray<ClaimToFree>, now: number): ReadonlyArray<UnknownRecord> {
  const out: Array<UnknownRecord> = []
  for (const dr of runs) out.push({ v: 1, ts: now, event: "run_reaped", actor: "reap", repo: dr.repo, ticket: dr.ticket, pr: dr.pr, head: dr.head, thread: dr.thread, item: null, attempt: dr.attempt, kind: dr.kind, model: null, arm: null, data: { run_id: dr.run_id, category: dr.category, reason: dr.reason, action: dr.action, claim_ids: [...dr.claim_ids], ...(dr.age_seconds !== null ? { age_seconds: round3(dr.age_seconds) } : {}), ...(dr.silence_seconds !== null ? { silence_seconds: round3(dr.silence_seconds) } : {}) } })
  for (const dr of runs) if (dr.category === "no_progress") out.push({ v: 1, ts: now, event: "activity_ended", actor: "reap", repo: dr.repo, ticket: dr.ticket, pr: dr.pr, head: dr.head, thread: dr.thread, item: null, attempt: dr.attempt || dr.run_id, kind: dr.kind, model: null, arm: null, data: { run_id: dr.run_id, outcome: "timed_out", reason: dr.reason, ...(dr.age_seconds !== null ? { age_seconds: round3(dr.age_seconds) } : {}), ...(dr.silence_seconds !== null ? { silence_seconds: round3(dr.silence_seconds) } : {}) } })
  for (const cl of claims) out.push({ v: 1, ts: now, event: "claim_released", actor: "reap", repo: cl.repo, ticket: cl.ticket, pr: cl.pr, head: null, thread: cl.thread, item: null, attempt: null, kind: null, model: null, arm: null, data: { claim_id: cl.claim_id, owner: cl.owner, reason: cl.reason, ...(cl.run_id !== null ? { run_id: cl.run_id } : {}) } })
  return out
}

interface RunRec { run_id: string; explicit_attempt?: string | null; kind: string | null; repo: string | null; ticket: number | null; pr: number | null; head: string | null; thread: string | null; item: string | number | null; attempt: string | number | null; title: string | null; started_ts: number | null; ended_ts: number | null; outcome: string | null; status: string; reaped: boolean; activity_started?: boolean; last_hb_ts?: number | null; hb_tool?: boolean; hb_cmd?: string | null; hb_verified?: unknown }
interface TicketRec { stage: string; attempt: number; open_ts: number | null; saved_open_ts?: number | null; merged_by?: number | null; task_type: string | null; prog_ts: number; merged: readonly [number, number, number, boolean] | number | null; closed_ts: number | null }
interface EvalCtx { runs: Map<string, RunRec>; prStatus: Map<string, readonly [string, number | null]>; prHead: Map<string, readonly [string, number | null]>; tickets: Map<string, TicketRec>; tkOpen: Map<string, Set<number>>; extraOpenPrs: Set<string>; reapedKeys: Set<string>; curThrRun: Map<string, string>; liveClaims: Array<readonly [string, CoercedReapEvent]>; limits: UnknownRecord; activity: Record<string, UnknownRecord>; stallTicks: Record<string, number>; excluded: Set<string>; harnessOnly: Set<string>; noPrGrace: number | null; prCap?: Map<string, readonly [string | null, number]>; prVerdicts?: Map<string, Array<string>>; archivedThrs?: Set<string>; earlyEnds?: Map<string, Array<readonly [number, string]>>; dailyFails?: Map<string, Set<string>>; claimLimits?: Record<string, number>; targetFails?: Map<string, Map<string, RunRec>>; targetReaped?: Set<string> }

function evalRunning(rrec: RunRec, now: number, obs: UnknownRecord, limits: UnknownRecord, cids: ReadonlyArray<string>, warnings: Array<UnknownRecord>): readonly [DeadRun | null, number] {
  const obsRun = nonempty(obs.run_id), eo: UnknownRecord = obsRun === null || obsRun === String(rrec.run_id) ? obs : {}
  const age = Math.max(0.0, now - (rrec.started_ts as number) - Math.max(0.0, asFinite(eo.paused_seconds) ?? 0.0))
  if (age > WARN_SECONDS) warnings.push({ run_id: String(rrec.run_id), reason: "mis_sized", age_seconds: round1(age) })
  const effSil = asFinite(eo.effective_silence_seconds), la = asFinite(eo.last_activity_ts), hbTs = asFinite(rrec.last_hb_ts), ip = Math.max(0.0, asFinite(eo.item_paused_seconds) ?? 0.0)
  let sil: number | null = null, toolInProg = Boolean(eo.tool_in_progress), cmd: string | null = null
  if (effSil !== null || la !== null) { sil = effSil !== null ? Math.max(0.0, effSil) : Math.max(0.0, now - la! - ip); cmd = eo.progress_verified === true && eo.workspace_observable !== false ? nonempty(eo.command_kind) : null }
  else if (hbTs !== null) { sil = Math.max(0.0, now - hbTs - ip); toolInProg ||= Boolean(rrec.hb_tool); cmd = rrec.hb_verified === true ? nonempty(rrec.hb_cmd) : null }
  const [cut, rsn] = cutDecision(age, sil, toolInProg, { kind: cmd, limits, activity_kind: rrec.kind, require_first_heartbeat: Boolean(rrec.activity_started || eo.require_first_heartbeat) })
  return [cut ? makeDead(rrec, "no_progress", rsn, rrec.activity_started || hbTs !== null ? "settle" : "release", { age, sil: sil === null && rsn === "first_heartbeat_timeout" ? age : sil, cids }) : null, age]
}

function evalRuns(ctx: EvalCtx, now: number, fromViews: boolean) {
  const deadRuns: Array<DeadRun> = [], warnings: Array<UnknownRecord> = [], flaggedIds = new Set<string>(), flaggedThrs = new Map<string, string>(), flaggedItems = new Map<number, string>(), claimToRun = new Map<string, string>()
  const matchClaims = (r: RunRec): Array<string> => {
    if (fromViews) return []
    const rThr = r.thread, rId = String(r.run_id ?? ""), rIdL = rId.toLowerCase(), owns = typeof rThr === "string" && rThr.length > 0 && (ctx.curThrRun.get(rThr) === undefined || ctx.curThrRun.get(rThr) === rId)
    return ctx.liveClaims.filter(([, c]) => (Boolean(rIdL) && partition1(String(c.data.owner), " (coordq #")[0].toLowerCase() === rIdL) || (owns && c.data.thread === rThr) || (isIntVal(r.item) && ownerCoordqItem(String(c.data.owner)) === r.item)).map(([cid]) => cid)
  }
  const addDead = (dr: DeadRun, itemId: unknown = null) => {
    if (flaggedIds.has(dr.run_id)) return
    flaggedIds.add(dr.run_id); deadRuns.push(dr)
    if (dr.thread && (ctx.curThrRun.get(dr.thread) === undefined || ctx.curThrRun.get(dr.thread) === dr.run_id)) flaggedThrs.set(dr.thread, dr.run_id)
    if (isIntVal(itemId)) flaggedItems.set(itemId, dr.run_id)
    for (const cid of dr.claim_ids) claimToRun.set(cid, dr.run_id)
  }
  const flag = (r: RunRec, cat: string, rsn: string, act: string, o?: { age?: number | null; sil?: number | null; c?: ReadonlyArray<string> }) =>
    addDead(makeDead(r, cat, rsn, act, { age: o?.age, sil: o?.sil, cids: o?.c }), r.item)

  const dayNow = Math.floor(now / 86400), prCap = ctx.prCap ?? new Map(), prVerdicts = ctx.prVerdicts ?? new Map<string, Array<string>>(), archivedThrs = ctx.archivedThrs ?? new Set()
  for (const [rk, rrec] of ctx.runs.entries()) {
    const thr = rrec.thread; if (rrec.reaped || ctx.reapedKeys.has(rk) || (thr && archivedThrs.has(thr))) continue
    const thrObs = thr && (fromViews || ctx.curThrRun.get(thr) === undefined || ctx.curThrRun.get(thr) === rk) ? ctx.activity[thr] : undefined
    const obs: UnknownRecord = ctx.activity[rk] ?? thrObs ?? {}
    if (exemptRun(rrec.title ?? nonempty(obs.title), obs, rrec.repo, ctx.excluded)) continue
    const { status, repo, ticket, pr, head, kind } = rrec, repoL = typeof repo === "string" && repo ? repo.toLowerCase() : null, cids = matchClaims(rrec)

    if (status === "running" || status === "queued") {
      const started = rrec.started_ts; if (fromViews && started === null) continue
      let age: number | null = fromViews && started !== null ? Math.max(0.0, now - started - Math.max(0.0, asFinite(obs.paused_seconds) ?? 0.0)) : null
      if (status === "running" && started !== null) { const [dr, ea] = evalRunning(rrec, now, obs, ctx.limits, cids, warnings); age = ea; if (dr) { addDead(dr, rrec.item); continue } }
      if (repoL && pr !== null && (head || !fromViews)) {
        const pkey = `${repoL}#${pr}`, grace = kind === "gate" || kind === "review" || status === "queued" ? 0.0 : SUPERSEDED_GRACE_SECONDS
        const pst = ctx.prStatus.get(pkey); if (pst && now - (fromViews ? (pst[1] || started || 0.0) : (pst[1] ?? 0.0)) >= grace) { flag(rrec, "superseded", `pr_${pst[0]}`, "settle", { age, c: cids }); continue }
        const lh = ctx.prHead.get(pkey); if (head && lh && !sameHead(head, lh[0]) && now - (fromViews ? (lh[1] || started || 0.0) : (lh[1] ?? 0.0)) >= grace) { flag(rrec, "superseded", "head_moved", "settle", { age, c: cids }); continue }
        const rc = !fromViews && status === "running" && started !== null ? prCap.get(pkey) : undefined
        if (rc && (kind === "fix" || kind === "gate") && (rc[0] === null || sameHead(head, rc[0])) && started! <= rc[1] && (kind !== "gate" || !(prVerdicts.get(pkey) ?? []).some((vh) => sameHead(head, vh)))) {
          flag(rrec, "looping", "round_cap", "park", { age, c: cids }); continue
        }
      }
      if (status === "running" && repoL && ticket !== null && kind === "build") {
        const trec = ctx.tickets.get(`${repoL}#${ticket}`), an = attNum(rk, rrec.attempt)
        if (trec) {
          if (!fromViews && ["closed", "abandoned", "merged"].includes(trec.stage) && now - (trec.closed_ts ?? trec.prog_ts) >= SUPERSEDED_GRACE_SECONDS) flag(rrec, "superseded", "ticket_closed", "settle", { age, c: cids })
          else if (an !== null && trec.attempt > an) flag(rrec, "superseded", "newer_attempt", "settle", { age, c: cids })
        }
      }
    } else if (status === "ended" || (!fromViews && (status === "dropped" || status === "failed"))) {
      const outS = String(rrec.outcome ?? "")
      if (!fromViews && thr && kind !== "other" && ctx.curThrRun.get(thr) === rk && (ctx.earlyEnds?.get(thr)?.length ?? 0) >= EARLY_END_LOOP_CAP) { flag(rrec, "looping", "early_end_loop", "park", { c: cids }); continue }
      if (kind === "build" && repoL && ticket !== null) {
        const tkey = `${repoL}#${ticket}`, trec = ctx.tickets.get(tkey), an = attNum(rk, rrec.attempt)
        if ((trec && (["closed", "abandoned", "merged"].includes(trec.stage) || (an !== null && trec.attempt > an) || (!fromViews && trec.open_ts === null && cids.length === 0 && !FAILED_OUTCOMES.has(outS)) || (fromViews && trec.merged !== null))) || (ctx.tkOpen.get(tkey)?.size ?? 0) > 0 || ctx.extraOpenPrs.has(tkey)) continue
        const df = fromViews ? 0 : (ctx.dailyFails?.get(`${repoL}#${ticket}#${dayNow}`)?.size ?? 0)
        let rsnB: string, silV: number | null = null
        if (FAILED_OUTCOMES.has(outS) || status === "dropped" || status === "failed") rsnB = `run_${outS || status}`
        else if (rrec.ended_ts !== null) {
          const cl = ctx.claimLimits ?? {}, rawG = ctx.noPrGrace ?? (cl[trec?.task_type ?? ""] ?? cl[""] ?? DEFAULT_NO_PR_GRACE)
          const grace = ctx.noPrGrace !== null || fromViews ? rawG : Math.min(MAX_NO_PR_GRACE, Math.max(MIN_NO_PR_GRACE, rawG))
          const refTs = Math.max(rrec.ended_ts, trec?.prog_ts ?? 0.0); if (now - refTs <= grace) continue
          rsnB = "finished_without_pr"; silV = fromViews ? null : now - refTs
        } else continue
        flag(rrec, df >= DAILY_RELAUNCH_CAP ? "looping" : "finished_no_pr", df >= DAILY_RELAUNCH_CAP ? "relaunch_cap" : rsnB, df >= DAILY_RELAUNCH_CAP || ctx.harnessOnly.has(repoL) ? "park" : "relaunch", { sil: silV, c: cids })
      } else if (!fromViews && (outS === "interrupted" || outS === "stopped")) flag(rrec, "terminal_dead", `run_${outS}`, "release", { c: cids })
    }
  }

  for (const [wt, fails] of (ctx.targetFails ?? new Map()).entries()) {
    if (ctx.targetReaped?.has(wt) || fails.size < LOOP_FAILURE_CAP) continue
    let last: RunRec | undefined; for (const v of fails.values()) last = v; if (!last) continue
    if (wt.startsWith("pr:")) {
      const rest = wt.slice(3), mid = rest.slice(rest.indexOf(":") + 1), pk = mid.slice(0, mid.lastIndexOf(":")), lh = ctx.prHead.get(pk)
      if (ctx.prStatus.has(pk) || (lh && !sameHead(last.head, lh[0]))) continue
    } else if (wt.startsWith("ticket:")) { const tr = ctx.tickets.get(wt.slice(7)); if (tr && ["closed", "abandoned", "merged"].includes(tr.stage)) continue }
    const lastId = String(last.run_id); if (!ctx.reapedKeys.has(lastId) && !flaggedIds.has(lastId)) flag(last, "looping", "retry_loop", "park", { c: matchClaims(last) })
  }
  for (const [sk, ticks] of Object.entries(ctx.stallTicks)) if (ticks >= STALL_CAP && !ctx.reapedKeys.has(sk) && !flaggedIds.has(sk)) {
    addDead({ run_id: sk, category: "looping", reason: "stall_cap", action: "park", repo: null, ticket: null, pr: null, head: null, thread: null, attempt: null, kind: null, age_seconds: null, silence_seconds: null, claim_ids: [] }, null)
  }
  return { deadRuns, warnings, flaggedIds, flaggedThrs, flaggedItems, claimToRun }
}

const iterStateMap = (raw: unknown): Array<readonly [string, UnknownRecord]> =>
  raw instanceof Map ? Array.from(raw.entries()).filter(([, v]) => isRecord(v)).map(([k, v]) => [Array.isArray(k) ? `${k[0]}#${k[1]}` : String(k), v as UnknownRecord] as const)
    : isRecord(raw) ? Object.entries(raw).filter(([, v]) => isRecord(v)) as Array<readonly [string, UnknownRecord]> : []
function keyRepoNum(ks: string, v: UnknownRecord, nf: "pr" | "ticket"): readonly [string, number] | null {
  const r = asNonEmptyString(v.repo), n = v[nf]; if (r && isIntVal(n)) return [r.toLowerCase(), n]
  const p = rsplit1(ks, "#"); return p.length === 2 && /^[0-9]+$/.test(p[1]) ? [p[0].toLowerCase(), Number.parseInt(p[1], 10)] : null
}

function deadFromViews(state: UnknownRecord, now: number, opts: { limits: UnknownRecord; activity: Record<string, UnknownRecord>; stallTicks: Record<string, number>; excluded: Set<string>; harnessOnly: Set<string>; noPrGrace: number | null }, extraOpenPrs: Set<string>): ReapPlan {
  if ((!isRecord(state.runs) && !(state.runs instanceof Map)) || (!isRecord(state.claims) && !(state.claims instanceof Map))) throw new Error("state views must expose mapping runs and claims")
  const toMap = (src: unknown, nf: "pr" | "ticket") => { const m = new Map<string, UnknownRecord>(); for (const [k, v] of iterStateMap(src)) { const rn = keyRepoNum(k, v, nf); if (rn) m.set(`${rn[0]}#${rn[1]}`, v) } return m }
  const openCi = toMap(state.open_prs, "pr"), mergedCi = toMap(state.merged_prs, "pr"), closedCi = toMap(state.closed_prs, "pr"), tkCi = toMap(state.tickets, "ticket")
  const prStatus = new Map<string, readonly [string, number | null]>(), prHead = new Map<string, readonly [string, number | null]>(), fullM = new Map<string, number>(), tkOpen = new Map<string, Set<number>>(), tickets = new Map<string, TicketRec>()
  for (const [k, v] of closedCi.entries()) prStatus.set(k, ["closed", asFinite((openCi.get(k) ?? v).last_ts)])
  for (const [k, v] of mergedCi.entries()) { prStatus.set(k, ["merged", asFinite((openCi.get(k) ?? v).last_ts)]); if (isIntVal(v.ticket) && !v.partial) fullM.set(`${rsplit1(k, "#")[0]}#${v.ticket}`, asFinite(v.merged_ts) || asFinite(v.last_ts) || 0.0) }
  for (const [k, v] of openCi.entries()) { const h = asNonEmptyString(v.head); if (h) prHead.set(k, [h, asFinite(v.last_ts)]); if (isIntVal(v.ticket)) { const [rl, ps] = rsplit1(k, "#"), tk = `${rl}#${v.ticket}`, s = tkOpen.get(tk) ?? new Set(); s.add(Number.parseInt(ps!, 10)); tkOpen.set(tk, s) } }
  for (const k of new Set([...tkCi.keys(), ...fullM.keys()])) { const tv = tkCi.get(k); tickets.set(k, { stage: tv ? String(tv.stage || "started") : "started", attempt: tv && isIntVal(tv.attempt) ? tv.attempt : 0, open_ts: 0.0, prog_ts: 0.0, closed_ts: null, task_type: null, merged: fullM.get(k) ?? null }) }

  const runs = new Map<string, RunRec>(), reapedKeys = new Set<string>(), thrLatest = new Map<string, readonly [number, string]>()
  for (const [rid, rv] of iterStateMap(state.runs)) {
    const started = asFinite(rv.started_ts) || asFinite(rv.last_ts); if (started !== null && started > now) continue
    const runId = String(rv.run_id || rid), rawEnd = asFinite(rv.ended_ts), th = asNonEmptyString(rv.thread)
    let status = String(rv.status || ""); if (status === "reaped") reapedKeys.add(runId)
    if (th) { const prev = thrLatest.get(th); if (!prev || (started || 0.0) >= prev[0]) thrLatest.set(th, [started || 0.0, runId]) }
    let effEnd: number | null = rawEnd !== null && rawEnd <= now ? rawEnd : null
    if ((status === "ended" || status === "dropped" || status === "failed") && rawEnd !== null && rawEnd > now) { status = "running"; effEnd = null }
    runs.set(runId, { run_id: runId, status, thread: th, started_ts: started, ended_ts: effEnd, outcome: String(rv.outcome || ""), reaped: status === "reaped", repo: (rv.repo as string | null) ?? null, ticket: (rv.ticket as number | null) ?? null, pr: (rv.pr as number | null) ?? null, head: (rv.head as string | null) ?? null, kind: (rv.kind as string | null) ?? null, attempt: (rv.attempt as string | number | null) ?? null, item: (rv.item as string | number | null) ?? null, title: (rv.title as string | null) ?? null })
  }
  const curThrRun = new Map<string, string>(); for (const [k, v] of thrLatest.entries()) curThrRun.set(k, v[1])
  const { deadRuns, warnings, flaggedIds, flaggedThrs, flaggedItems } = evalRuns({ ...opts, runs, prStatus, prHead, tickets, tkOpen, extraOpenPrs, reapedKeys, curThrRun, liveClaims: [] }, now, true)

  const claimsOut: Array<ClaimToFree> = [], seen = new Set<string>(), byCid = new Map<string, UnknownRecord>(), claimsList = iterStateMap(state.claims).map(([, cv]) => cv)
  for (const cv of claimsList) { const cid = String(cv.claim_id || ""); if (cid) byCid.set(cid, cv) }
  if (isRecord(state.stale_claims)) for (const [cid, rsn] of Object.entries(state.stale_claims)) if (cid && !seen.has(cid)) {
    seen.add(cid); const cv = byCid.get(cid), tk = cv?.ticket
    claimsOut.push({ claim_id: cid, repo: cv ? nonempty(cv.repo) : null, ticket: isIntVal(tk) ? tk : null, owner: cv ? String(cv.owner || "") : "", reason: String(rsn), thread: (cv?.thread as string | null) ?? null, pr: (cv?.pr as number | null) ?? null, run_id: null })
  }
  for (const cv of claimsList) {
    const cid = String(cv.claim_id || ""); if (!cid || seen.has(cid)) continue
    const crepo = nonempty(cv.repo), cticket = isIntVal(cv.ticket) ? cv.ticket : null, owner = String(cv.owner || ""), cthr = (cv.thread as string | null) ?? null, cpr = (cv.pr as number | null) ?? null, exp = asFinite(cv.expires_at)
    const crepoL = crepo ? crepo.toLowerCase() : "", ownBase = partition1(owner, " (coordq #")[0], itemId = ownerCoordqItem(owner), isTk = owner.toLowerCase().startsWith("ticket:"), fmTs = crepoL && cticket !== null ? (fullM.get(`${crepoL}#${cticket}`) ?? null) : null
    const linked = flaggedIds.has(ownBase) ? ownBase : typeof cthr === "string" && flaggedThrs.has(cthr) ? flaggedThrs.get(cthr)! : itemId !== null && flaggedItems.has(itemId) ? flaggedItems.get(itemId)! : null
    const rsn = exp !== null && exp <= now ? "lease_expired" : ((cpr !== null && mergedCi.has(`${crepoL}#${cpr}`)) || (!isTk && cpr === null && cticket !== null && mergedCi.has(`${crepoL}#${cticket}`)) || (isTk && fmTs !== null && now - fmTs >= PARTIAL_MERGE_GRACE)) ? "pr_merged" : crepoL && cticket !== null && ["closed", "abandoned"].includes(String(tkCi.get(`${crepoL}#${cticket}`)?.stage || "")) ? "ticket_closed" : linked !== null ? "run_reaped" : null
    if (rsn) { seen.add(cid); claimsOut.push({ claim_id: cid, repo: crepo, ticket: cticket, owner, reason: rsn, thread: cthr, pr: cpr, run_id: linked }) }
  }
  return { runs: deadRuns, claims: claimsOut, events: buildEvents(deadRuns, claimsOut, now), unknown: Array.isArray(state.unknown) ? (state.unknown as Array<UnknownRecord>) : [], warnings }
}

export function dead(state: unknown, now: number): ReapPlan {
  const nowF = asFinite(now); if (nowF === null || nowF < 0) throw new Error(`now must be a non-negative finite number, got ${String(now)}`)
  const limits: UnknownRecord = {}, activity: Record<string, UnknownRecord> = {}, stallTicks: Record<string, number> = {}, extraOpenPrs = new Set<string>()
  let excluded = new Set<string>(), harnessOnly = new Set<string>(), noPrGrace: number | null = null, rawEvents: Iterable<unknown> | null = null, streamUnknown: ReadonlyArray<UnknownRecord> = []
  if (isRecord(state)) {
    if (hasOwn(state, "events")) {
      if (!Array.isArray(state.events) && !isSeq(state.events)) throw new Error("state['events'] must be an iterable of events")
      rawEvents = state.events as Iterable<unknown>; if (Array.isArray(state.unknown)) streamUnknown = state.unknown as ReadonlyArray<UnknownRecord>
    } else if (!("runs" in state && "claims" in state)) throw new Error("state mapping must contain 'events' or ('runs' and 'claims')")
    if (isRecord(state.limits)) for (const [k, v] of Object.entries(state.limits)) {
      if (isRecord(v)) { const sub: UnknownRecord = {}; for (const [sk, sv] of Object.entries(v)) { const fv = asFinite(sv); if (fv !== null && fv > 0) sub[sk] = fv } limits[k] = sub }
      else { const fv = asFinite(v); if (fv !== null && fv > 0) limits[k] = fv }
    }
    if (isRecord(state.activity)) for (const [k, v] of Object.entries(state.activity)) if (isRecord(v)) activity[k] = v
    if (isRecord(state.stall_ticks)) for (const [k, v] of Object.entries(state.stall_ticks)) if (isIntVal(v)) stallTicks[k] = v
    if (Array.isArray(state.excluded_repos) || isSeq(state.excluded_repos)) excluded = new Set(Array.from(state.excluded_repos as Iterable<unknown>).filter((r): r is string => typeof r === "string").map((r) => r.toLowerCase()))
    if (Array.isArray(state.harness_only_repos) || isSeq(state.harness_only_repos)) harnessOnly = new Set(Array.from(state.harness_only_repos as Iterable<unknown>).filter((r): r is string => typeof r === "string").map((r) => r.toLowerCase()))
    const g = asFinite(state.no_pr_grace); if (g !== null && g >= 0) noPrGrace = g
    if (Array.isArray(state.open_prs) || isSeq(state.open_prs)) for (const it of state.open_prs as Iterable<unknown>) if (Array.isArray(it) && it.length === 2 && typeof it[0] === "string" && isIntVal(it[1])) extraOpenPrs.add(`${it[0].toLowerCase()}#${it[1]}`)
  } else if (Array.isArray(state) || isSeq(state)) rawEvents = state as Iterable<unknown>
  else throw new Error(`unsupported state type: ${typeof state}`)

  const opts = { limits, activity, stallTicks, excluded, harnessOnly, noPrGrace }
  if (rawEvents === null) return deadFromViews(state as UnknownRecord, nowF, opts, extraOpenPrs)
  const unk: Array<UnknownRecord> = [...streamUnknown], ordered: Array<readonly [number, number, CoercedReapEvent]> = []
  let origIdx = 0; for (const raw of rawEvents) { const [ev, issue] = coerceEvent(raw, origIdx); if (issue) unk.push(issue); else if (ev && ev.ts <= nowF) ordered.push([ev.ts, origIdx, ev]); origIdx += 1 }
  ordered.sort((a, b) => a[0] - b[0] || a[1] - b[1])

  const runs = new Map<string, RunRec>(), runAliases = new Map<string, string>(), curThrRun = new Map<string, string>(), tickets = new Map<string, TicketRec>(), tkOpen = new Map<string, Set<number>>()
  const claims = new Map<string, { ev: CoercedReapEvent; acq: number; th_seq: number | null; th: unknown; held: number | null }>(), claimCur = new Map<string, string>()
  const prHead = new Map<string, readonly [string, number]>(), prSeen = new Map<string, Array<string>>(), prVerdicts = new Map<string, Array<string>>(), prStatus = new Map<string, readonly [string, number]>()
  const prCap = new Map<string, readonly [string | null, number]>(), prTk = new Map<string, number>(), prMseq = new Map<string, number>()
  const targetFails = new Map<string, Map<string, RunRec>>(), earlyEnds = new Map<string, Array<readonly [number, string]>>(), dailyFails = new Map<string, Set<string>>(), endedSeq = new Map<string, number>()
  let claimLimits: Record<string, number> = {}; const reapedKeys = new Set<string>(), archivedThrs = new Set<string>(), targetReaped = new Set<string>(), relClaims = new Set<string>()
  const aliasKey = (tag: string, v: unknown): string | null => v == null || v === "" ? null : tag === "i" ? `i:${typeof v === "number" ? "n" : "s"}:${v}` : `${tag}:${v}`
  const ensureTk = (k: string): TicketRec => { let r = tickets.get(k); if (!r) { r = { stage: "todo", attempt: 0, open_ts: null, saved_open_ts: null, merged_by: null, task_type: null, prog_ts: 0.0, merged: null, closed_ts: null }; tickets.set(k, r) } return r }
  const rebind = (o: string, n: string) => { for (const dm of [runAliases, curThrRun]) for (const [k, v] of dm.entries()) if (v === o) dm.set(k, n) }

  for (let idx = 0; idx < ordered.length; idx += 1) {
    const [ts, , ev] = ordered[idx]!, name = ev.event, d = ev.data, meta = parseAttemptMeta(ev.attempt), repo = ev.repo ?? meta.repo ?? null, head = ev.head ?? meta.head ?? null, kind = ev.kind ?? meta.kind ?? null
    const repoL = repo ? repo.toLowerCase() : null, ticket = ev.ticket ?? meta.ticket ?? null, pr = ev.pr ?? meta.pr ?? null
    if (name === "claim_lease_learned" && isRecord(d.limits)) { const nl: Record<string, number> = {}; for (const [k, v] of Object.entries(d.limits)) { const fv = asFinite(v); if (fv !== null && fv > 0) nl[k] = fv } claimLimits = nl }
    if (name === "thread_archived" && ev.thread) archivedThrs.add(ev.thread)
    if (name === "run_reaped") {
      for (const v of [d.run_id, ev.attempt]) if (typeof v === "string" && v) reapedKeys.add(v)
      if (ev.thread && !nonempty(d.run_id) && !nonempty(ev.attempt)) reapedKeys.add(`thread:${ev.thread}`)
      if (repoL && ticket !== null) { const tr = tickets.get(`${repoL}#${ticket}`); const ea = isIntVal(ev.attempt) ? ev.attempt : (parseAttemptMeta(d.run_id || ev.attempt).attempt_num ?? null); if (tr && (ea === null || tr.attempt === 0 || ea === tr.attempt)) tr.open_ts = null }
      const wt = workTargetKey(ev); if (wt) targetReaped.add(wt)
    }
    if (repoL && pr !== null) {
      const pkey = `${repoL}#${pr}`; if (ticket !== null) prTk.set(pkey, ticket); const effTk = ticket ?? prTk.get(pkey) ?? null
      if (name === "merged" || name === "merged_outside_lane" || name === "partial_merged") {
        prStatus.set(pkey, ["merged", ts]); prMseq.set(pkey, idx); prCap.delete(pkey)
        if (effTk !== null) {
          const tkey = `${repoL}#${effTk}`, tr = ensureTk(tkey); tkOpen.get(tkey)?.delete(pr); tr.prog_ts = Math.max(tr.prog_ts, ts)
          if (name === "partial_merged") { if (tr.stage === "merged" && tr.merged_by === pr) { tr.stage = "started"; tr.open_ts = tr.saved_open_ts ?? null; tr.merged_by = null } if (Array.isArray(tr.merged) && tr.merged[2] === pr) tr.merged = null }
          else { tr.saved_open_ts = tr.open_ts; tr.open_ts = null; tr.stage = "merged"; tr.merged_by = pr; tr.merged = [idx, ts, pr, d.partial === false] }
        }
        if (head) for (const kc of ["gate", "fix", "check"] as const) targetFails.delete(`pr:${kc}:${repoL}#${pr}:${head.toLowerCase().slice(0, 7)}`)
      } else if (name === "pr_closed") { if (prStatus.get(pkey)?.[0] !== "merged") prStatus.set(pkey, ["closed", ts]); prCap.delete(pkey); if (effTk !== null) tkOpen.get(`${repoL}#${effTk}`)?.delete(pr) }
      else if (name === "pr_opened" && prStatus.get(pkey)?.[0] === "closed") prStatus.delete(pkey)
      const isAuthHead = Boolean(head) && ["pr_opened", "pr_updated", "pr_new_head", "gate_queued", "scope_checked", "merged", "merged_outside_lane", "partial_merged"].includes(name)
      if (isAuthHead && head) {
        const seenHs = prSeen.get(pkey) ?? [], curH = prHead.get(pkey); prSeen.set(pkey, seenHs)
        if (curH && sameHead(curH[0], head)) { if (head.length > curH[0].length) prHead.set(pkey, [head, curH[1]]) }
        else if (name === "pr_opened" || name === "pr_updated" || name === "pr_new_head" || !seenHs.some((oh) => sameHead(oh, head))) {
          prHead.set(pkey, [head, ts]); seenHs.push(head)
          if (effTk !== null) { const tkey = `${repoL}#${effTk}`; ensureTk(tkey).prog_ts = Math.max(ensureTk(tkey).prog_ts, ts); targetFails.delete(`ticket:${tkey}`); targetReaped.delete(`ticket:${tkey}`) }
        }
      }
      if (effTk !== null && (prStatus.get(pkey)?.[0] ?? "open") === "open" && (isAuthHead || name === "gate_finding")) { const tkey = `${repoL}#${effTk}`, s = tkOpen.get(tkey) ?? new Set(); s.add(pr); tkOpen.set(tkey, s) }
      if (name === "round_cap") prCap.set(pkey, [head, ts])
      else if (name === "gate_cap_waived" || name === "recut") prCap.delete(pkey)
      else if (name === "round_cap_extended") { const rc = prCap.get(pkey); if (rc && (rc[0] === null || head === null || sameHead(head, rc[0]))) prCap.delete(pkey) }
      else if ((name === "gate_verdict" || name === "gate" || name === "review") && ev.kind !== "prereview") {
        if (head) { const pv = prVerdicts.get(pkey) ?? []; pv.push(head); prVerdicts.set(pkey, pv) }
        if (String(d.verdict || "").toUpperCase() === "PASS") {
          const rc = prCap.get(pkey), curH = prHead.get(pkey)
          if (rc && (rc[0] === null || sameHead(head, rc[0]) || (curH !== undefined && sameHead(head, curH[0])))) prCap.delete(pkey)
          if (head) { const wtG = `pr:gate:${repoL}#${pr}:${head.toLowerCase().slice(0, 7)}`; targetFails.delete(wtG); targetReaped.delete(wtG) }
        }
      }
    }
    if (repoL && ticket !== null) {
      const tkey = `${repoL}#${ticket}`
      if (name === "ticket_started") {
        const tr = ensureTk(tkey), attN = isIntVal(ev.attempt) ? ev.attempt : (meta.attempt_num ?? tr.attempt + 1)
        tr.stage = "started"; tr.attempt = Math.max(tr.attempt, attN); tr.open_ts = ts; tr.prog_ts = Math.max(tr.prog_ts, ts)
        if (typeof d.taskType === "string" && d.taskType) tr.task_type = d.taskType; targetReaped.delete(`ticket:${tkey}`)
      } else if (name === "ticket_closed" || name === "issue_already_closed" || name === "ticket_abandoned") { const tr = ensureTk(tkey); tr.stage = name === "ticket_abandoned" ? "abandoned" : "closed"; tr.open_ts = null; tr.closed_ts = ts }
      else if (name === "attempt_ended" && ev.actor === "ticket") {
        const tr = ensureTk(tkey), ea = isIntVal(ev.attempt) ? ev.attempt : (meta.attempt_num ?? null), stS = String(d.status || d.outcome || "").toLowerCase(), attId = `ticket:${repo || repoL}#${ticket}:a${ea ?? tr.attempt}`
        if (ea === null || tr.attempt === 0 || ea === tr.attempt) { tr.open_ts = null; if (stS === "failed" || stS === "cut" || stS === "stalled") { tr.stage = "todo"; const dk = `${repoL}#${ticket}#${Math.floor(ts / 86400)}`, s = dailyFails.get(dk) ?? new Set(); s.add(attId); dailyFails.set(dk, s) } }
        if (ea !== null && ["failed", "cut", "superseded", "completed"].includes(stS)) reapedKeys.add(attId)
      }
    }
    if (name === "run_early_end" || name === "resend") {
      const ek = ev.thread ?? nonempty(d.key) ?? nonempty(ev.attempt), incK = nonempty(d.run) ?? nonempty(d.key) ?? `ts:${Math.trunc(ts)}`
      if (ek) { const h = earlyEnds.get(ek) ?? []; if (!h.some(([pts, pk]) => pk === incK || (name === "resend" && Math.abs(ts - pts) <= 60.0))) h.push([ts, incK]); earlyEnds.set(ek, h) }
    }
    if (RUN_EVENTS.has(name)) {
      const evExp = typeof ev.attempt === "string" && ev.attempt ? ev.attempt : isIntVal(ev.attempt) && repo && ticket !== null ? `ticket:${repo}#${ticket}:a${ev.attempt}` : null
      const pairs: ReadonlyArray<readonly [string, unknown]> = evExp !== null ? [["a", evExp], ["i", ev.item], ["t", ev.thread]] : [["i", ev.item], ["t", ev.thread]]
      const cands: Array<string> = []
      for (const [tag, val] of pairs) {
        const ak = aliasKey(tag, val), cand = ak ? runAliases.get(ak) : undefined
        if (cand && !cands.includes(cand)) { const ce = runs.get(cand)?.explicit_attempt; if (evExp === null || tag === "a" || ce == null || ce === evExp) cands.push(cand) }
      }
      const rk = evExp ?? (cands.length > 0 ? (cands.find((k) => !k.startsWith("item:") && !k.startsWith("thread:")) ?? cands[0]!) : ev.thread ? `thread:${ev.thread}` : ev.item != null && ev.item !== "" ? `item:${ev.item}` : null)
      if (rk !== null) {
        if (!runs.has(rk) && cands.length > 0 && (cands[0]!.startsWith("item:") || cands[0]!.startsWith("thread:")) && runs.has(cands[0]!)) {
          const sk = cands.shift()!, mv = runs.get(sk)!; runs.delete(sk); mv.run_id = rk; mv.explicit_attempt = evExp ?? mv.explicit_attempt; runs.set(rk, mv); rebind(sk, rk)
        }
        let rr = runs.get(rk); if (!rr) { rr = { kind: null, repo: null, ticket: null, pr: null, head: null, thread: null, item: null, attempt: null, title: null, started_ts: null, ended_ts: null, outcome: null, last_hb_ts: null, hb_cmd: null, hb_verified: null, run_id: rk, explicit_attempt: evExp, status: "queued", reaped: false, activity_started: false, hb_tool: false }; runs.set(rk, rr) }
        if (evExp !== null) rr.explicit_attempt = evExp
        for (const other of cands) if (other !== rk && runs.has(other)) {
          const or = runs.get(other)!; if (or.explicit_attempt != null && rr.explicit_attempt != null && or.explicit_attempt !== rr.explicit_attempt) continue
          runs.delete(other); rebind(other, rk)
          if (or.started_ts !== null && (rr.started_ts === null || or.started_ts < rr.started_ts)) rr.started_ts = or.started_ts
          if (or.ended_ts !== null && (rr.ended_ts === null || or.ended_ts > rr.ended_ts)) rr.ended_ts = or.ended_ts
          if (or.last_hb_ts != null && (rr.last_hb_ts == null || or.last_hb_ts > rr.last_hb_ts)) { rr.last_hb_ts = or.last_hb_ts; rr.hb_tool = Boolean(or.hb_tool); rr.hb_cmd = or.hb_cmd; rr.hb_verified = or.hb_verified }
          rr.activity_started = Boolean(rr.activity_started || or.activity_started)
          if (ENDED_RUN_STATUSES.has(or.status) && (rr.status === "queued" || rr.status === "running")) { rr.status = or.status; rr.outcome = or.outcome || rr.outcome }
          rr.kind ??= or.kind; rr.repo ??= or.repo; rr.ticket ??= or.ticket; rr.pr ??= or.pr; rr.head ??= or.head; rr.thread ??= or.thread; rr.item ??= or.item; rr.attempt ??= or.attempt; rr.title ??= or.title; rr.outcome ??= or.outcome
        }
        for (const [t, v] of [["a", evExp], ["i", ev.item], ["t", ev.thread]] as const) { const ak = aliasKey(t, v); if (ak) runAliases.set(ak, rk) }
        if (ev.thread && (["enqueued", "attempt_started", "launched", "activity_scheduled", "activity_started", "activity_heartbeat"].includes(name) || !curThrRun.has(ev.thread))) curThrRun.set(ev.thread, rk)
        rr.kind = kind ?? rr.kind; rr.repo = repo ?? rr.repo; rr.ticket = ticket ?? rr.ticket; rr.pr = pr ?? rr.pr; rr.head = head ?? rr.head
        rr.thread = ev.thread ?? rr.thread; rr.item = ev.item ?? rr.item; rr.attempt = ev.attempt ?? rr.attempt; if (typeof d.title === "string" && d.title) rr.title = d.title
        if (name === "enqueued" || name === "activity_scheduled") { if (!["running", "ended", "reaped"].includes(rr.status)) rr.status = "queued" }
        else if (name === "attempt_started" || name === "launched" || name === "activity_started") {
          if (!ENDED_RUN_STATUSES.has(rr.status)) rr.status = "running"; if (name === "activity_started") rr.activity_started = true
          const stTs = asFinite(d.started), stC = stTs !== null && stTs <= ts ? stTs : ts; if (rr.started_ts === null || stC < rr.started_ts) rr.started_ts = stC
        } else if (name === "activity_heartbeat") {
          if (!ENDED_RUN_STATUSES.has(rr.status)) rr.status = "running"; rr.started_ts ??= ts
          if (rr.last_hb_ts == null || ts >= rr.last_hb_ts) { rr.last_hb_ts = ts; rr.hb_tool = Boolean(d.tool_in_progress || d.in_tool || d.tool); rr.hb_cmd = nonempty(d.command_kind); if (hasOwn(d, "progress_verified")) rr.hb_verified = d.progress_verified }
        } else if (name === "run_reaped") { rr.status = "reaped"; rr.reaped = true; rr.ended_ts = ts }
        else {
          const isDrop = name === "dropped" || name === "launch_failed", outS = isDrop ? name : String(d.status || d.outcome || (name === "thread_archived" ? "archived" : "")).toLowerCase()
          rr.status = name === "dropped" ? "dropped" : name === "launch_failed" ? "failed" : "ended"
          rr.ended_ts = isDrop || rr.ended_ts === null ? ts : Math.max(rr.ended_ts, ts)
          if (isDrop || (outS && !(name === "job_ended" && rr.outcome && FAILED_OUTCOMES.has(rr.outcome)))) rr.outcome = outS
          if (isDrop || TERMINAL_OUTCOMES.has(outS)) { if (!isDrop && rr.thread) endedSeq.set(`t:${rr.thread}`, idx); if (typeof rr.attempt === "string") endedSeq.set(`a:${rr.attempt}`, idx); if (isIntVal(rr.item)) endedSeq.set(`i:${rr.item}`, idx) }
          if (isDrop || (FAILED_OUTCOMES.has(outS) && ev.actor !== "ticket")) {
            const wt = workTargetKey(ev, rr); if (wt) { const m = targetFails.get(wt) ?? new Map(); if (!m.has(rk)) m.set(rk, { ...rr }); targetFails.set(wt, m) }
            if (!isDrop && rr.repo && rr.ticket !== null && rr.kind === "build") { const fk = `${rr.repo.toLowerCase()}#${rr.ticket}#${Math.floor(ts / 86400)}`, s = dailyFails.get(fk) ?? new Set(); s.add(rk); dailyFails.set(fk, s) }
          }
        }
      }
    }
    if (name === "claim") {
      const cid = String(d.claim_id), act = String(d.action), hs = asFinite(d.held_since), c = claims.get(cid) ?? { ev, acq: -1, th_seq: null, th: null, held: null }
      c.ev = ev; claims.set(cid, c)
      if (act === "acquire" && repoL && ticket !== null) { claimCur.set(`${repoL}#${ticket}`, cid); c.acq = idx; c.th_seq = idx; c.th = d.thread ?? null; c.held = hs ?? ts; relClaims.delete(cid) }
      else if (act === "handover") { if ((d.thread ?? null) !== c.th) { c.th_seq = idx; c.th = d.thread ?? null } c.held ??= hs ?? ts }
      else if (act === "release") relClaims.add(cid)
    } else if (name === "claim_released") {
      if (typeof d.claim_id === "string" && d.claim_id) relClaims.add(d.claim_id)
      else if (repoL && ticket !== null) { const p = claimCur.get(`${repoL}#${ticket}`); if (p) relClaims.add(p) }
    }
  }

  const activeCids = new Set(claimCur.values()), liveClaims: Array<readonly [string, CoercedReapEvent]> = [], supClaims: Array<readonly [string, CoercedReapEvent]> = []
  for (const [cid, c] of claims.entries()) { const cd = c.ev.data, act = String(cd.action); if (!relClaims.has(cid) && act !== "release" && !(act === "stuck" && hasOwn(cd, "hint"))) { if (activeCids.has(cid)) liveClaims.push([cid, c.ev]); else supClaims.push([cid, c.ev]) } }
  const { deadRuns, warnings, flaggedIds, flaggedThrs, flaggedItems, claimToRun } = evalRuns({ ...opts, runs, prStatus, prHead, prCap, prVerdicts, tickets, tkOpen, extraOpenPrs, reapedKeys, archivedThrs, curThrRun, earlyEnds, dailyFails, targetFails, targetReaped, claimLimits, liveClaims }, nowF, false)
  const allReapedL = new Map<string, string>(); for (const k of [...flaggedIds, ...reapedKeys]) allReapedL.set(k.toLowerCase(), k)
  const claimsOut: Array<ClaimToFree> = [], seen = new Set<string>()
  for (const [cid, cev] of supClaims) {
    const cd = cev.data, crepo = cev.repo ?? ""; seen.add(cid)
    claimsOut.push({ claim_id: cid, repo: crepo, ticket: cev.ticket ?? 0, owner: String(cd.owner), reason: "superseded", thread: typeof cd.thread === "string" ? cd.thread : null, pr: isIntVal(cd.pr) ? cd.pr : claimOwnerPr(String(cd.owner), crepo.toLowerCase()), run_id: null })
  }
  for (const [cid, cev] of liveClaims) {
    if (seen.has(cid)) continue
    const c = claims.get(cid)!, cd = cev.data, crepo = cev.repo ?? "", cticket = cev.ticket ?? 0, crepoL = crepo.toLowerCase(), owner = String(cd.owner), ownBase = partition1(owner, " (coordq #")[0]
    const cthr = typeof cd.thread === "string" && cd.thread ? cd.thread : null, cpr = isIntVal(cd.pr) ? cd.pr : claimOwnerPr(owner, crepoL), acq = c.acq, thSeq = c.th_seq ?? c.acq, held = c.held ?? cev.ts, isTk = owner.toLowerCase().startsWith("ticket:"), itemId = ownerCoordqItem(owner)
    const tr = tickets.get(`${crepoL}#${cticket}`), tm = tr && Array.isArray(tr.merged) ? (tr.merged as readonly [number, number, number, boolean]) : null
    const prOk = (cpr !== null && (prMseq.get(`${crepoL}#${cpr}`) ?? -1) > acq) || (!isTk && cpr === null && (prMseq.get(`${crepoL}#${cticket}`) ?? -1) > acq) || (isTk && tm !== null && tm[0] > acq && (tm[3] || nowF - tm[1] >= PARTIAL_MERGE_GRACE))
    const linked = claimToRun.get(cid) ?? allReapedL.get(ownBase.toLowerCase()) ?? (cthr !== null ? flaggedThrs.get(cthr) : undefined) ?? (itemId !== null ? flaggedItems.get(itemId) : undefined) ?? null
    const rsn = prOk ? "pr_merged" : (tr && tr.closed_ts !== null && tr.closed_ts >= held) ? "ticket_closed" : (!isTk && ((cthr !== null && (endedSeq.get(`t:${cthr}`) ?? -1) > thSeq) || (endedSeq.get(`a:${ownBase}`) ?? -1) > acq || (itemId !== null && (endedSeq.get(`i:${itemId}`) ?? -1) > acq))) ? "thread_completed" : Number(cd.expires_at) <= nowF ? "lease_expired" : linked !== null ? "run_reaped" : null
    if (rsn) { seen.add(cid); claimsOut.push({ claim_id: cid, repo: crepo, ticket: cticket, owner, reason: rsn, thread: cthr, pr: cpr, run_id: linked }) }
  }
  return { runs: deadRuns, claims: claimsOut, events: buildEvents(deadRuns, claimsOut, nowF), unknown: unk, warnings }
}
export const deadEffect = (state: unknown, now: number): Effect.Effect<ReapPlan> => Effect.sync(() => dead(state, now))
