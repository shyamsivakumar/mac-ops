import path from "node:path"
import { checkInvariants, type CoordEvent, execCmd, foldState, isRecord, sOpt, splitLines, toMs } from "./state"

const UNIT_MS: Readonly<Record<string, number>> = { d: 86_400_000, h: 3_600_000, m: 60_000 }
const round3 = (n: number): number => Math.round(n * 1000) / 1000
const round4 = (n: number): number => Math.round(n * 10000) / 10000
const median = (vals: ReadonlyArray<number>): number | null => {
  if (vals.length === 0) return null
  const s = [...vals].sort((a, b) => a - b), mid = Math.floor(s.length / 2)
  return round3(s.length % 2 === 1 ? s[mid]! : (s[mid - 1]! + s[mid]!) / 2)
}

export interface PrOutcome { readonly repo: string; readonly pr: number; readonly outcome: "merged" | "merged_declared_partial" | "merged_undeclared_partial" | "closed"; readonly closedAt?: number }
export interface GitRevertRef { readonly repo: string; readonly pr?: number | null; readonly head?: string | null; readonly ts: number; readonly kind: "revert" | "caused_by"; readonly ref: string }
export interface GateCalibCounts { readonly labeled: number; readonly agree: number; readonly judge_stricter: number; readonly judge_looser: number; readonly declared_partial: number }
export interface WindowScore {
  readonly since: string; readonly sinceMs: number; readonly nowMs: number
  readonly escaped_defects: { readonly count: number; readonly items: ReadonlyArray<GitRevertRef> }
  readonly gate_calibration: GateCalibCounts & {
    readonly verified: boolean; readonly status: "VERIFIED" | "UNVERIFIED"
    readonly by_model: Readonly<Record<string, GateCalibCounts>>; readonly by_repo: Readonly<Record<string, GateCalibCounts>>
    readonly disagreements: ReadonlyArray<{ readonly repo: string; readonly pr: number; readonly judgeModel: string; readonly judgeVerdict: string; readonly outcome: string; readonly kind: "judge_stricter" | "judge_looser" }>
  }
  readonly zero_touch: { readonly zero_touch_merges: number; readonly admitted_tickets: number; readonly rate: number | null }
  readonly effort: { readonly median_attempts_per_merge: number | null; readonly median_wall_s_per_merge: number | null }
  readonly stuck_leases: number; readonly invariant_violations: number
}
export interface SelfHealProposal { readonly key: string; readonly title: string; readonly body: string; readonly labels: ReadonlyArray<string> }
export interface TickActionSnapshot { readonly kind: string; readonly target: string; readonly detail?: string }
export interface TickDecisionDiff { readonly ts: number; readonly expected: ReadonlyArray<TickActionSnapshot>; readonly actual: ReadonlyArray<TickActionSnapshot> }

/** Parse a relative window like "14d", "24h", or "30m" into a UTC start timestamp in ms. */
export function parseSinceWindowMs(since: string, nowMs: number = Date.now()): number {
  const m = /^(\d+)([dhm])$/i.exec(since.trim())
  const n = m ? Number(m[1]) : 0, unit = m ? UNIT_MS[m[2]!.toLowerCase()] : undefined
  if (!m || !unit || !Number.isSafeInteger(n) || n <= 0) throw new Error(`Invalid since window "${since}": expected Nd, Nh, or Nm`)
  return nowMs - n * unit
}

/** Collect revert and caused-by commits from git history since an ISO date/spec; returns [] outside a git repo. */
export async function collectGitReverts(repoRoot: string, sinceIso: string, repo?: string): Promise<Array<GitRevertRef>> {
  const res = await execCmd(["git", "-C", repoRoot, "log", `--since=${sinceIso}`, "--grep=^Revert \\|caused-by:", "--format=%H%x09%ct%x09%s"])
  if (res.code !== 0) return []
  const resolvedRepo = repo ?? path.basename(path.resolve(repoRoot)), out: Array<GitRevertRef> = []
  for (const line of splitLines(res.stdout)) {
    const [head, ctStr, ...subjParts] = line.split("\t")
    if (!head || !ctStr) continue
    const ct = Number(ctStr), subj = subjParts.join("\t")
    if (!Number.isFinite(ct)) continue
    const prM = /\(#(\d+)\)\s*$/.exec(subj) ?? /#(\d+)/.exec(subj)
    const kind: GitRevertRef["kind"] = /caused-by:/i.test(subj) || !/^revert\b/i.test(subj) ? "caused_by" : "revert"
    out.push({ repo: resolvedRepo, pr: prM ? Number(prM[1]) : null, head, ts: ct * 1000, kind, ref: head })
  }
  return out
}

/** Parse `gh pr list --json number,state,mergedAt,closedAt,title,body` output into PrOutcome rows. */
export function parseGhPrOutcomes(rawJson: string, repo: string, sinceMs = 0): Array<PrOutcome> {
  let rows: unknown; try { rows = JSON.parse(rawJson) } catch { return [] }
  if (!Array.isArray(rows)) return []
  const out: Array<PrOutcome> = []
  for (const r of rows) {
    if (!isRecord(r) || typeof r.number !== "number") continue
    const state = String(r.state ?? "").toUpperCase(), tsRaw = sOpt(r.mergedAt) ?? sOpt(r.closedAt), closedAt = tsRaw ? Date.parse(tsRaw) : undefined
    if (closedAt !== undefined && Number.isFinite(closedAt) && closedAt < sinceMs) continue
    if (state === "MERGED") {
      const partial = /\bpartial\s*:\s*yes\b|\bdeclared partial\b/i.test(`${String(r.title ?? "")}\n${String(r.body ?? "")}`)
      out.push({ repo, pr: r.number, outcome: partial ? "merged_declared_partial" : "merged", ...(closedAt !== undefined && Number.isFinite(closedAt) ? { closedAt } : {}) })
    } else if (state === "CLOSED") out.push({ repo, pr: r.number, outcome: "closed", ...(closedAt !== undefined && Number.isFinite(closedAt) ? { closedAt } : {}) })
  }
  return out
}

/** Collect closed/merged GitHub PR outcomes for gate calibration via `gh`. */
export async function collectGhPrOutcomes(repo: string, sinceMs: number, execFn: typeof execCmd = execCmd): Promise<Array<PrOutcome>> {
  const res = await execFn(["gh", "pr", "list", "-R", repo, "--state", "all", "--limit", "100", "--json", "number,state,mergedAt,closedAt,title,body"])
  return res.code === 0 ? parseGhPrOutcomes(res.stdout, repo, sinceMs) : []
}

type MutableCalib = { -readonly [K in keyof GateCalibCounts]: GateCalibCounts[K] }
const newCalib = (): MutableCalib => ({ labeled: 0, agree: 0, judge_stricter: 0, judge_looser: 0, declared_partial: 0 })

/** Compute raw-count operational, gate calibration, zero-touch, and effort metrics over a time window. */
export function scoreWindow(
  events: ReadonlyArray<CoordEvent>,
  opts?: { readonly since?: string; readonly day?: string; readonly nowMs?: number; readonly prOutcomes?: ReadonlyArray<PrOutcome>; readonly gitReverts?: ReadonlyArray<GitRevertRef> }
): WindowScore {
  let since = opts?.since ?? "14d", nowMs = opts?.nowMs ?? Date.now(), sinceMs: number, endExclusive = false
  if (opts?.day !== undefined) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(opts.day.trim())
    if (!m) throw new Error(`day must be YYYY-MM-DD, got ${opts.day}`)
    const sod = Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])), eod = sod + 86_400_000
    since = opts.day; sinceMs = sod; nowMs = opts.nowMs !== undefined ? Math.min(opts.nowMs, eod) : eod; endExclusive = opts.nowMs === undefined || opts.nowMs >= eod
  } else sinceMs = parseSinceWindowMs(since, nowMs)
  const inWindow = (tsMs: number): boolean => tsMs >= sinceMs && (endExclusive ? tsMs < nowMs : tsMs <= nowMs)
  const ordered = events.map((e) => ({ ...e, ts: toMs(e.ts) })).filter((e) => (endExclusive ? e.ts < nowMs : e.ts <= nowMs)).sort((a, b) => a.ts - b.ts)

  const prToTicket = new Map<string, number>(), firstRunStarted = new Map<string, number>(), buildAttempts = new Map<string, number>()
  const decisionTickets = new Set<string>(), decisionPrs = new Set<string>(), admittedTickets = new Set<string>(), mergedKeys = new Set<string>()
  const latestVerdict = new Map<string, { repo: string; pr: number; verdict: string; model: string; ts: number }>(), windowMergedPrs = new Map<string, PrOutcome>()
  const defects = new Map<string, GitRevertRef>(), wallS: Array<number> = [], attempts: Array<number> = []
  let zeroTouchMerges = 0
  const addDefect = (d: GitRevertRef) => {
    const k = d.pr != null ? `${d.repo}#pr:${d.pr}` : d.head ? `${d.repo}#head:${d.head}` : `${d.repo}#ref:${d.ref}`
    if (!defects.has(k)) defects.set(k, d)
  }

  for (const ev of ordered) {
    const repo = ev.repo ?? "", d = isRecord(ev.data) ? ev.data : {}
    if (repo && ev.pr != null && ev.ticket != null) prToTicket.set(`${repo}#${ev.pr}`, ev.ticket)
    if (repo && ev.ticket != null && (ev.event === "run_started" || ev.event === "attempt_started")) {
      const tk = `${repo}#${ev.ticket}`
      if (!firstRunStarted.has(tk)) firstRunStarted.set(tk, ev.ts)
      if (ev.kind === "build" || !ev.kind) buildAttempts.set(tk, (buildAttempts.get(tk) ?? 0) + 1)
    }
    if (ev.event === "decision_opened" || ev.event === "decision_raised") {
      if (repo && ev.ticket != null) decisionTickets.add(`${repo}#${ev.ticket}`)
      if (repo && ev.pr != null) decisionPrs.add(`${repo}#${ev.pr}`)
    }
    if (ev.event === "gate_verdict" && repo && ev.pr != null) {
      latestVerdict.set(`${repo}#${ev.pr}`, { repo, pr: ev.pr, verdict: (sOpt(d.verdict) ?? "").toUpperCase(), model: sOpt(ev.model) ?? sOpt(d.reviewerModel) ?? sOpt(ev.runner) ?? "unknown", ts: ev.ts })
    }
    if (!inWindow(ev.ts)) continue
    if (ev.event === "pr_reverted") {
      const r = repo || "unknown"
      addDefect({ repo: r, pr: ev.pr ?? null, head: ev.head ?? null, ts: ev.ts, kind: "revert", ref: ev.head ?? (ev.pr != null ? `${r}#${ev.pr}` : `reverted:${ev.ts}`) })
    }
    if ((ev.event === "run_started" && (ev.kind === "build" || !ev.kind)) || ev.event === "lease_acquired" || ev.event === "claim" || ev.event === "ticket_opened") {
      admittedTickets.add(repo && ev.ticket != null ? `${repo}#${ev.ticket}` : sOpt(d.target) ?? `${repo || "unknown"}#${ev.pr ?? ev.ts}`)
    }
    if (ev.event === "pr_merged" || ev.event === "merged" || ev.event === "merged_outside_lane") {
      const r = repo || "unknown", mk = `${r}#${ev.pr ?? ev.ticket ?? ev.head ?? ev.ts}`
      if (!mergedKeys.has(mk)) {
        mergedKeys.add(mk)
        const tkNum = ev.ticket ?? (repo && ev.pr != null ? prToTicket.get(`${repo}#${ev.pr}`) : undefined), tKey = repo && tkNum != null ? `${repo}#${tkNum}` : null
        if (ev.actor !== "backfill") {
          admittedTickets.add(tKey ?? mk)
          if (!(tKey && decisionTickets.has(tKey)) && !(repo && ev.pr != null && decisionPrs.has(`${repo}#${ev.pr}`))) zeroTouchMerges += 1
        }
        if (tKey) {
          const st = firstRunStarted.get(tKey), att = buildAttempts.get(tKey) ?? 0
          if (st !== undefined && ev.ts >= st) wallS.push((ev.ts - st) / 1000)
          if (att > 0) attempts.push(att)
        }
        if ((ev.event === "pr_merged" || ev.event === "merged") && repo && ev.pr != null) windowMergedPrs.set(`${repo}#${ev.pr}`, { repo, pr: ev.pr, outcome: "merged" })
      }
    }
  }
  for (const g of opts?.gitReverts ?? []) { const gTs = toMs(g.ts); if (inWindow(gTs)) addDefect({ ...g, ts: gTs }) }

  const outcomes = new Map(windowMergedPrs)
  for (const o of opts?.prOutcomes ?? []) {
    const k = `${o.repo}#${o.pr}`, v = latestVerdict.get(k)
    if (o.closedAt !== undefined ? inWindow(toMs(o.closedAt)) : Boolean(v && inWindow(v.ts)) || windowMergedPrs.has(k)) outcomes.set(k, o)
  }
  const total = newCalib(), byModel = new Map<string, MutableCalib>(), byRepo = new Map<string, MutableCalib>()
  const disagreements: Array<{ readonly repo: string; readonly pr: number; readonly judgeModel: string; readonly judgeVerdict: string; readonly outcome: string; readonly kind: "judge_stricter" | "judge_looser" }> = []
  const bump = (m: Map<string, MutableCalib>, key: string, field: keyof GateCalibCounts, isLabeled: boolean) => {
    const c = m.get(key) ?? newCalib(); c[field] += 1; if (isLabeled) c.labeled += 1; m.set(key, c)
  }
  for (const [k, o] of outcomes) {
    const v = latestVerdict.get(k); if (!v || (v.verdict !== "PASS" && v.verdict !== "FAIL")) continue
    if (o.outcome === "merged_declared_partial") { total.declared_partial += 1; bump(byModel, v.model, "declared_partial", false); bump(byRepo, v.repo, "declared_partial", false); continue }
    const kind: "agree" | "judge_stricter" | "judge_looser" =
      (v.verdict === "PASS" && o.outcome === "merged") || (v.verdict === "FAIL" && (o.outcome === "closed" || o.outcome === "merged_undeclared_partial")) ? "agree"
        : v.verdict === "FAIL" && o.outcome === "merged" ? "judge_stricter" : "judge_looser"
    total.labeled += 1; total[kind] += 1; bump(byModel, v.model, kind, true); bump(byRepo, v.repo, kind, true)
    if (kind !== "agree") disagreements.push({ repo: v.repo, pr: v.pr, judgeModel: v.model, judgeVerdict: v.verdict, outcome: o.outcome, kind })
  }

  const folded = foldState(ordered, nowMs)
  let stuck_leases = 0
  for (const l of folded.leases.values()) if (toMs(l.expiresAt) <= nowMs || nowMs - toMs(l.acquiredAt) > 900_000) stuck_leases += 1
  const verified = total.labeled >= 20, defectItems = [...defects.values()]
  return {
    since, sinceMs, nowMs, escaped_defects: { count: defectItems.length, items: defectItems },
    gate_calibration: { ...total, verified, status: verified ? "VERIFIED" : "UNVERIFIED", by_model: Object.fromEntries(byModel), by_repo: Object.fromEntries(byRepo), disagreements },
    zero_touch: { zero_touch_merges: zeroTouchMerges, admitted_tickets: admittedTickets.size, rate: admittedTickets.size > 0 ? round4(zeroTouchMerges / admittedTickets.size) : null },
    effort: { median_attempts_per_merge: median(attempts), median_wall_s_per_merge: median(wallS) },
    stuck_leases, invariant_violations: checkInvariants(folded, { nowMs }).violations.length,
  }
}

/** Propose at most 1 deduplicated self-heal ticket per run, capped at maxPerDay (default 3) per 24h. */
export function planSelfHeal(
  events: ReadonlyArray<CoordEvent>,
  violations: ReadonlyArray<{ readonly key: string; readonly detail: string }>,
  opts?: { readonly nowMs?: number; readonly openTickets?: ReadonlyArray<{ readonly title: string; readonly labels?: ReadonlyArray<string> }>; readonly maxPerDay?: number }
): { readonly proposals: ReadonlyArray<SelfHealProposal>; readonly openedToday: number; readonly skippedDuplicates: number; readonly cappedReason?: string } {
  const nowMs = opts?.nowMs ?? Date.now(), dayAgo = nowMs - 86_400_000, maxPerDay = opts?.maxPerDay ?? 3
  const seenKeys = new Set<string>(), openTitles = (opts?.openTickets ?? []).map((t) => t.title)
  let openedToday = 0, skippedDuplicates = 0, cappedReason: string | undefined
  for (const ev of events) {
    if (ev.event !== "selfheal_ticket_opened") continue
    const tsMs = toMs(ev.ts); if (tsMs < dayAgo || tsMs > nowMs) continue
    openedToday += 1
    const d = isRecord(ev.data) ? ev.data : {}, k = sOpt(d.key), title = sOpt(d.title)
    if (k) seenKeys.add(k); if (title) openTitles.push(title)
  }
  const proposals: Array<SelfHealProposal> = []
  for (const v of violations) {
    const title = `[self-heal] ${v.key}`
    if (seenKeys.has(v.key) || openTitles.some((t) => t === title || t.includes(v.key))) { skippedDuplicates += 1; continue }
    if (openedToday >= maxPerDay) { cappedReason = cappedReason ?? "daily_cap_reached"; continue }
    if (proposals.length >= 1) { cappedReason = cappedReason ?? "max_1_per_run"; continue }
    seenKeys.add(v.key)
    proposals.push({ key: v.key, title, body: `Automated self-heal for \`${v.key}\`: ${v.detail}`, labels: ["self-originated", "self-heal"] })
  }
  return { proposals, openedToday, skippedDuplicates, ...(cappedReason ? { cappedReason } : {}) }
}

const normActions = (xs: ReadonlyArray<TickActionSnapshot>): Array<string> => xs.map((a) => `${a.kind}\0${a.target}\0${a.detail ?? ""}`).sort()

/** Compare expected vs actual tick action snapshots across a replay window. */
export function diffTickDecisions(
  expectedTicks: ReadonlyArray<{ readonly ts: number; readonly actions: ReadonlyArray<TickActionSnapshot> }>,
  actualTicks: ReadonlyArray<{ readonly ts: number; readonly actions: ReadonlyArray<TickActionSnapshot> }>
): { readonly totalTicks: number; readonly identicalTicks: number; readonly diffCount: number; readonly diffs: ReadonlyArray<TickDecisionDiff> } {
  const totalTicks = Math.max(expectedTicks.length, actualTicks.length), diffs: Array<TickDecisionDiff> = []
  for (let i = 0; i < totalTicks; i += 1) {
    const exp = expectedTicks[i], act = actualTicks[i], expActions = exp?.actions ?? [], actActions = act?.actions ?? []
    const eN = normActions(expActions), aN = normActions(actActions)
    const same = Boolean(exp && act && exp.ts === act.ts) && eN.length === aN.length && eN.every((v, idx) => v === aN[idx])
    if (!same) diffs.push({ ts: exp?.ts ?? act?.ts ?? 0, expected: expActions, actual: actActions })
  }
  return { totalTicks, identicalTicks: totalTicks - diffs.length, diffCount: diffs.length, diffs }
}
