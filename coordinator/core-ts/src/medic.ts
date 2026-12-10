import { appendFileSync, existsSync, mkdirSync, readdirSync, readFileSync, statSync } from "node:fs"
import path from "node:path"
import { DEFAULT_JOURNAL_DIR, DEFAULT_STATE_DIR, isPidAlive as defaultIsPidAlive } from "./acp"
import { state as foldJournalState } from "./journal_views"
import { DEFAULT_MODELS, fold as foldRoute, identity, isRetiredMorph, LISTS, vendorOf, type ModelEntry, type RouteState } from "./route"
import { asFinite, asPosInt, isRecord, sOpt, splitLines, type UnknownRecord } from "./util"

export const HUMAN_DECISION_FENCE: ReadonlySet<string> = new Set([
  "merge_hold", "merge_authority", "accept_plan", "accept_gap", "round_cap",
  "gate_split", "merge_candidate_red", "paid_dependency", "credentials_missing", "archived_restart", "review_exhausted"
])
export type MedicHealKind = "swap_model" | "resume_checkpoint" | "pause_checkpoint" | "reap_and_relaunch" | "diagnose_readonly" | "ask_human"
export interface MedicObservation {
  readonly targetId: string; readonly repo?: string | null; readonly ticket?: number | null; readonly pr?: number | null; readonly sessionId?: string | null
  readonly status: string; readonly kind?: string | null; readonly runner?: string | null; readonly model?: string | null; readonly provider?: string | null
  readonly vendor?: string | null; readonly failureCode?: string | null; readonly failureMessage?: string | null; readonly decisionCategory?: string | null
  readonly quietMs: number; readonly symptomSinceMs?: number | null; readonly pausedBy?: string | null; readonly hasCheckpoint?: boolean; readonly processAlive?: boolean
}
export interface MedicRuleMatch {
  readonly status?: string | ReadonlyArray<string>; readonly decisionCategories?: ReadonlySet<string> | ReadonlyArray<string>; readonly failurePattern?: RegExp
  readonly quietAtLeastMs?: number; readonly pausedBy?: string | ReadonlyArray<string>; readonly hasCheckpoint?: boolean; readonly processAlive?: boolean
  readonly anyOf?: ReadonlyArray<MedicRuleMatch>
}
export interface MedicRule {
  readonly id: string; readonly kind: string; readonly says: string; readonly match: MedicRuleMatch; readonly holdsForMs: number
  readonly heals: ReadonlyArray<MedicHealKind>; readonly ask: { readonly target: "decision" | "provider_setup" | "operator"; readonly choice: string }
}
export interface MedicHealAttempt { readonly targetId: string; readonly ruleId?: string | null; readonly heal?: MedicHealKind | null; readonly tsMs: number }
export interface DiagnoseOptions {
  readonly nowMs?: number; readonly maxHealsPerWindow?: number; readonly windowMs?: number; readonly history?: ReadonlyArray<MedicHealAttempt>
  readonly triedHeals?: ReadonlyArray<MedicHealKind> | ReadonlySet<MedicHealKind> | Readonly<Record<string, ReadonlyArray<MedicHealKind>>>; readonly rules?: ReadonlyArray<MedicRule>
}
export interface MedicDiagnosis {
  readonly targetId: string; readonly matched: boolean; readonly action: "none" | "soaking" | "heal" | "ask_human"; readonly rule: MedicRule | null
  readonly heal: MedicHealKind | null; readonly ask: MedicRule["ask"] | null; readonly waitRemainingMs: number; readonly reason: string; readonly readonlyDiagnosis?: ReadOnlyHealerResult
}

export const MEDIC_RULES: ReadonlyArray<MedicRule> = [
  { id: "human_decision_fence", kind: "human_decision", says: "Protected human decision category must never auto-heal.", match: { decisionCategories: HUMAN_DECISION_FENCE }, holdsForMs: 0, heals: [], ask: { target: "decision", choice: "Resolve fenced human decision" } },
  { id: "credentials_missing", kind: "auth", says: "Provider credentials or auth sign-in missing.", match: { failurePattern: /\b(auth(?:entication)?|unauthorized|unauthenticated|forbidden|invalid[_ -]?api[_ -]?key|api[_ -]?key|credentials?(?:_missing)?|sign[_ -]?in|not logged in|token expired|oauth)\b|401|403/i }, holdsForMs: 0, heals: [], ask: { target: "provider_setup", choice: "Restore provider credentials or sign in" } },
  { id: "review_exhausted", kind: "review_cap", says: "Review or gate round cap reached; requires human decision.", match: { failurePattern: /\b(round[_ ]?cap|review[_ ]?exhausted)\b/i }, holdsForMs: 0, heals: [], ask: { target: "decision", choice: "Waive cap, re-cut, or close PR" } },
  { id: "provider_quota_or_rate_limit", kind: "quota_or_rate_limit", says: "Provider quota, capacity, or rate limit hit.", match: { failurePattern: /\b(quota|rate[_ -]?limit|too many requests|429|overloaded|capacity|usage limit|spend limit|insufficient[_ ]?(?:quota|balance)|no credits|exhausted)\b/i }, holdsForMs: 30_000, heals: ["swap_model", "reap_and_relaunch"], ask: { target: "provider_setup", choice: "Select an available provider or wait for reset" } },
  { id: "paused_interrupted_checkpoint", kind: "interrupted_checkpoint", says: "Interrupted or paused session with checkpoint can resume or swap.", match: { anyOf: [{ pausedBy: "interrupted" }, { status: "paused", hasCheckpoint: true }] }, holdsForMs: 60_000, heals: ["resume_checkpoint", "swap_model"], ask: { target: "operator", choice: "Resume checkpoint or discard paused session" } },
  { id: "stale_silent_worker", kind: "silent_worker", says: "Running worker exceeded silence threshold.", match: { status: "running", quietAtLeastMs: 600_000 }, holdsForMs: 120_000, heals: ["pause_checkpoint", "swap_model", "reap_and_relaunch"], ask: { target: "operator", choice: "Inspect hung worker or relaunch" } },
  { id: "dead_session_process", kind: "dead_process", says: "Running session process is no longer alive.", match: { status: "running", processAlive: false }, holdsForMs: 60_000, heals: ["reap_and_relaunch"], ask: { target: "operator", choice: "Inspect host process failure and relaunch" } },
  { id: "environment_or_port_conflict", kind: "environment", says: "Environment, port conflict, sandbox, or visual inspection error.", match: { failurePattern: /\b(eaddrinuse|eacces|eperm)\b|address already in use|port(?:\s+\d+)?\s+(?:is\s+)?(?:already\s+)?in use|visual inspection unavailable|sandbox\s*(?:error|denied|blocked|failed|unavailable)/i }, holdsForMs: 30_000, heals: ["diagnose_readonly", "ask_human"], ask: { target: "operator", choice: "Resolve port, sandbox, or environment conflict" } },
  { id: "unclassified_failure", kind: "unclassified", says: "Unclassified failure fallback; run read-only diagnosis.", match: { status: "failed" }, holdsForMs: 120_000, heals: ["diagnose_readonly"], ask: { target: "operator", choice: "Review read-only diagnosis and intervene" } }
]

const HEAL_KINDS: ReadonlySet<string> = new Set<MedicHealKind>(["swap_model", "resume_checkpoint", "pause_checkpoint", "reap_and_relaunch", "diagnose_readonly", "ask_human"])
const FAILED_OUTCOMES = new Set(["failed", "refused", "timed_out", "load_timeout", "lost", "cut"])
const SILENT_MS = 600_000

const matchStr = (actual: string | null | undefined, spec: string | ReadonlyArray<string>): boolean =>
  typeof actual === "string" && (typeof spec === "string" ? actual === spec : spec.includes(actual))

function matchesCondition(obs: MedicObservation, m: MedicRuleMatch): boolean {
  if (m.anyOf && m.anyOf.length > 0 && !m.anyOf.some((sub) => matchesCondition(obs, sub))) return false
  if (m.status !== undefined && !matchStr(obs.status, m.status)) return false
  if (m.decisionCategories !== undefined) {
    const cat = obs.decisionCategory?.trim()
    if (!cat || !(m.decisionCategories instanceof Set ? m.decisionCategories.has(cat) : Array.from(m.decisionCategories).includes(cat))) return false
  }
  if (m.failurePattern !== undefined) {
    const text = [obs.failureCode ?? "", obs.failureMessage ?? ""].filter(Boolean).join(" ")
    if (!text || !m.failurePattern.test(text)) return false
  }
  if (m.quietAtLeastMs !== undefined && obs.quietMs < m.quietAtLeastMs) return false
  if (m.pausedBy !== undefined && !matchStr(obs.pausedBy, m.pausedBy)) return false
  if (m.hasCheckpoint !== undefined && Boolean(obs.hasCheckpoint) !== m.hasCheckpoint) return false
  if (m.processAlive !== undefined && obs.processAlive !== m.processAlive) return false
  return true
}

function collectTriedHeals(obs: MedicObservation, rule: MedicRule, opts: DiagnoseOptions | undefined, nowMs: number, windowMs: number): Set<MedicHealKind> {
  const tried = new Set<MedicHealKind>(), raw = opts?.triedHeals
  if (raw instanceof Set || Array.isArray(raw)) for (const h of raw) tried.add(h)
  else if (isRecord(raw)) for (const k of [`${obs.targetId}:${rule.id}`, obs.targetId]) if (Array.isArray(raw[k])) for (const h of raw[k]) if (typeof h === "string" && HEAL_KINDS.has(h)) tried.add(h as MedicHealKind)
  for (const h of opts?.history ?? []) if (h.targetId === obs.targetId && nowMs - h.tsMs < windowMs && h.heal && (!h.ruleId || h.ruleId === rule.id)) tried.add(h.heal)
  return tried
}

export function diagnoseObservation(obs: MedicObservation, opts?: DiagnoseOptions): MedicDiagnosis {
  const nowMs = opts?.nowMs ?? Date.now(), maxHeals = opts?.maxHealsPerWindow ?? 3, windowMs = opts?.windowMs ?? 3_600_000
  const rule = (opts?.rules ?? MEDIC_RULES).find((r) => matchesCondition(obs, r.match)) ?? null
  if (!rule) return { targetId: obs.targetId, matched: false, action: "none", rule: null, heal: null, ask: null, waitRemainingMs: 0, reason: "healthy_or_unmatched" }
  if (obs.symptomSinceMs != null && rule.holdsForMs > 0) {
    const elapsed = nowMs - obs.symptomSinceMs
    if (elapsed < rule.holdsForMs) return { targetId: obs.targetId, matched: true, action: "soaking", rule, heal: null, ask: null, waitRemainingMs: rule.holdsForMs - Math.max(0, elapsed), reason: "soaking" }
  }
  const ask = (reason: string): MedicDiagnosis => ({ targetId: obs.targetId, matched: true, action: "ask_human", rule, heal: "ask_human", ask: rule.ask, waitRemainingMs: 0, reason })
  if (rule.heals.length === 0) return ask("human_decision_required")
  const recentHeals = (opts?.history ?? []).filter((h) => h.targetId === obs.targetId && nowMs - h.tsMs < windowMs && h.heal && h.heal !== "ask_human").length
  if (recentHeals >= maxHeals) return ask("heal_budget_exhausted")
  const tried = collectTriedHeals(obs, rule, opts, nowMs, windowMs), nextHeal = rule.heals.find((h) => !tried.has(h)) ?? null
  if (!nextHeal) return ask("heals_exhausted")
  return nextHeal === "ask_human" ? ask("rule_escalated_to_human") : { targetId: obs.targetId, matched: true, action: "heal", rule, heal: nextHeal, ask: null, waitRemainingMs: 0, reason: "matched" }
}

export interface PickHealerModelOptions { readonly failedProvider?: string | null; readonly failedVendor?: string | null; readonly strictAvoid?: boolean; readonly now?: number; readonly list?: string }
export interface HealerModelPick { readonly entry: ModelEntry; readonly reason: string; readonly avoidedFailedProvider: boolean }

const modelTier = (entry: ModelEntry): number => {
  const tag = `${entry.id} ${entry.selection.model}`.toLowerCase()
  return /carbon|haiku|mini|flash|lite/.test(tag) ? 0 : /terra|sonnet/.test(tag) ? 1 : /neon|sol|opus|astra/.test(tag) ? 3 : 2
}

export function pickHealerModel(routeState: Pick<RouteState, "limits" | "now"> & { readonly models?: RouteState["models"] }, opts?: PickHealerModelOptions): HealerModelPick | null {
  const now = opts?.now ?? routeState.now, catalog: Readonly<Record<string, ReadonlyArray<ModelEntry>>> = routeState.models ?? DEFAULT_MODELS
  const lists = opts?.list ? [opts.list] : [...LISTS, ...Object.keys(catalog).filter((k) => !(LISTS as ReadonlyArray<string>).includes(k))]
  const seen = new Set<string>(), candidates: Array<{ entry: ModelEntry; idx: number }> = []
  for (const ln of lists) for (const entry of catalog[ln] ?? []) {
    const ident = identity(entry.selection)
    if (!ident || seen.has(ident) || isRetiredMorph(entry.selection)) continue
    seen.add(ident)
    if (![ident, String(entry.selection.instanceId), String(entry.vendor)].some((k) => { const lim = routeState.limits[k]; return Boolean(lim && lim.until > now) })) {
      candidates.push({ entry, idx: candidates.length })
    }
  }
  if (candidates.length === 0) return null
  const fp = sOpt(opts?.failedProvider)?.toLowerCase() ?? null, fv = sOpt(opts?.failedVendor)?.toLowerCase() ?? null
  const isFailed = (e: ModelEntry) => Boolean((fp && (e.selection.instanceId.toLowerCase() === fp || identity(e.selection).toLowerCase() === fp)) || (fv && (e.vendor || vendorOf(e.selection) || "").toLowerCase() === fv))
  const bySize = (a: { entry: ModelEntry; idx: number }, b: { entry: ModelEntry; idx: number }) => (modelTier(a.entry) - modelTier(b.entry)) || (a.idx - b.idx)
  const preferred = candidates.filter((c) => !isFailed(c.entry)).sort(bySize)
  if (preferred.length > 0) return { entry: preferred[0]!.entry, reason: fp || fv ? "smallest_ready_avoiding_failed" : "smallest_ready", avoidedFailedProvider: Boolean(fp || fv) }
  return opts?.strictAvoid ? null : { entry: candidates.sort(bySize)[0]!.entry, reason: "fallback_failed_provider", avoidedFailedProvider: false }
}

export interface ReadOnlyInvokeRequest { readonly model: ModelEntry | string | UnknownRecord; readonly prompt: string; readonly readOnly: true; readonly allowWrite: false; readonly allowShell: false }
export type InvokeDirectFn = (req: ReadOnlyInvokeRequest) => Promise<string | { readonly text?: string; readonly output?: string }>
export interface ReadOnlyHealerResult { readonly ok: boolean; readonly diagnosis?: string; readonly rootCause?: string; readonly recommendedHeal: MedicHealKind; readonly confidence?: number; readonly humanAction?: string; readonly parseError?: string }

const cleanText = (v: unknown, maxLen = 400): string => String(v ?? "").replace(/[\u0000-\u001f\u007f]+/g, " ").replace(/```/g, "'''").trim().slice(0, maxLen)

function parseHealerJson(raw: string): Omit<ReadOnlyHealerResult, "ok"> | null {
  const candidates: Array<string> = [raw.trim()], fence = /```(?:json)?\s*([\s\S]*?)```/i.exec(raw)
  if (fence?.[1]) candidates.unshift(fence[1].trim())
  const start = raw.indexOf("{"), end = raw.lastIndexOf("}")
  if (start >= 0 && end > start) candidates.push(raw.slice(start, end + 1))
  for (const cand of candidates) {
    try {
      const obj = JSON.parse(cand); if (!isRecord(obj)) continue
      const diagnosis = sOpt(obj.diagnosis), rootCause = sOpt(obj.rootCause), heal = sOpt(obj.recommendedHeal), conf = asFinite(obj.confidence)
      if (!diagnosis || !rootCause || !heal || !HEAL_KINDS.has(heal) || conf === null || conf < 0 || conf > 1) continue
      const humanAction = sOpt(obj.humanAction) ?? undefined
      return { diagnosis, rootCause, recommendedHeal: heal as MedicHealKind, confidence: conf, ...(humanAction ? { humanAction } : {}) }
    } catch { /* try next candidate */ }
  }
  return null
}

export async function runReadOnlyHealer(obs: MedicObservation, model: ModelEntry | string | UnknownRecord, opts: { readonly invokeDirect: InvokeDirectFn }): Promise<ReadOnlyHealerResult> {
  const summary = JSON.stringify({ targetId: cleanText(obs.targetId, 120), status: cleanText(obs.status, 40), kind: cleanText(obs.kind, 40), repo: cleanText(obs.repo, 80), ticket: obs.ticket ?? null, pr: obs.pr ?? null, runner: cleanText(obs.runner, 40), model: cleanText(obs.model, 80), provider: cleanText(obs.provider, 40), failureCode: cleanText(obs.failureCode, 80), failureMessage: cleanText(obs.failureMessage, 300), quietMs: obs.quietMs })
  const basePrompt = `STRICT READ-ONLY DIAGNOSIS: Do not write files, run shell commands, or mutate state. Respond with ONLY JSON {"diagnosis": string, "rootCause": string, "recommendedHeal": "swap_model"|"resume_checkpoint"|"pause_checkpoint"|"reap_and_relaunch"|"diagnose_readonly"|"ask_human", "confidence": 0..1, "humanAction"?: string}.\nObservation: ${summary}`
  let lastErr = "invalid_healer_json"
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      const res = await opts.invokeDirect({ model, prompt: attempt === 0 ? basePrompt : `${basePrompt}\nPrevious response was invalid JSON. Output ONLY raw JSON.`, readOnly: true, allowWrite: false, allowShell: false })
      const text = typeof res === "string" ? res : (res.text ?? res.output ?? ""), parsed = parseHealerJson(text)
      if (parsed) return { ok: true, ...parsed }
      lastErr = text.trim() ? "invalid_healer_json" : "empty_healer_response"
    } catch (err) { lastErr = err instanceof Error ? err.message : String(err) }
  }
  return { ok: false, recommendedHeal: "ask_human", parseError: lastErr }
}

export interface CollectObservationsOptions { readonly events: Iterable<unknown>; readonly supervisorSessions?: unknown; readonly nowMs?: number; readonly lookbackMs?: number; readonly isPidAlive?: (pid: number) => boolean }
const readSessionMap = (raw: unknown): Record<string, UnknownRecord> => {
  if (!isRecord(raw)) return {}
  const src = isRecord(raw.sessions) ? raw.sessions : raw, out: Record<string, UnknownRecord> = {}
  for (const [k, v] of Object.entries(src)) if (isRecord(v)) out[k] = v
  return out
}
export function collectMedicObservations(opts: CollectObservationsOptions): Array<MedicObservation> {
  const nowMs = opts.nowMs ?? Date.now(), lookbackMs = opts.lookbackMs ?? 86_400_000, checkAlive = opts.isPidAlive ?? defaultIsPidAlive
  const events: Array<unknown> = Array.isArray(opts.events) ? opts.events : Array.from(opts.events)
  const jstate = foldJournalState(events, { now: nowMs / 1000 }), sessions = readSessionMap(opts.supervisorSessions)
  const metaByKey = new Map<string, { lastActMs: number; failureCode: string | null; failureMessage: string | null; provider: string | null; runner: string | null; vendor: string | null; pausedBy: string | null; hasCheckpoint: boolean; decisionCategory: string | null }>(), decisionCat = new Map<string, string>()

  for (const raw of events) {
    if (!isRecord(raw) || typeof raw.event !== "string") continue
    const ts = asFinite(raw.ts), d = isRecord(raw.data) ? raw.data : {}, ev = raw.event
    if (ev === "decision_queued" || ev === "decision_raised" || ev === "decision_shown") { const subj = sOpt(d.subject) ?? sOpt(raw.item), cat = sOpt(d.category) ?? sOpt(d.decisionCategory); if (subj && cat) decisionCat.set(subj, cat) }
    for (const k of [sOpt(raw.attempt), sOpt(raw.thread), typeof raw.item === "string" || typeof raw.item === "number" ? String(raw.item) : null].filter((x): x is string => Boolean(x))) {
      const prev = metaByKey.get(k) ?? { lastActMs: 0, failureCode: null, failureMessage: null, provider: null, runner: null, vendor: null, pausedBy: null, hasCheckpoint: false, decisionCategory: null }
      if (ts !== null && ["activity_heartbeat", "activity_started", "attempt_started", "launched", "job_started"].includes(ev)) prev.lastActMs = Math.max(prev.lastActMs, ts * 1000)
      prev.failureCode = sOpt(d.failureCode) ?? sOpt(d.code) ?? (ev === "job_ended" || ev === "attempt_ended" || ev === "launch_failed" ? sOpt(d.kind) ?? sOpt(d.reason) : ev.startsWith("provider_") ? ev : prev.failureCode) ?? prev.failureCode
      prev.failureMessage = sOpt(d.error) ?? sOpt(d.message) ?? sOpt(d.reason) ?? prev.failureMessage
      prev.provider = sOpt(d.provider) ?? prev.provider; prev.runner = sOpt(d.runner) ?? prev.runner; prev.vendor = sOpt(d.vendor) ?? prev.vendor; prev.pausedBy = sOpt(d.pausedBy) ?? sOpt(d.paused_by) ?? prev.pausedBy
      prev.hasCheckpoint = prev.hasCheckpoint || Boolean(d.hasCheckpoint ?? d.has_checkpoint ?? d.checkpointId ?? d.checkpoint_id)
      prev.decisionCategory = sOpt(d.decisionCategory) ?? sOpt(d.category) ?? prev.decisionCategory; metaByKey.set(k, prev)
    }
  }

  const out: Array<MedicObservation> = [], seenSids = new Set<string>()
  for (const [subj, dec] of Object.entries(jstate.decisions)) if (dec.status === "pending") out.push({ targetId: subj, status: "waiting", decisionCategory: decisionCat.get(subj) ?? null, quietMs: Math.max(0, nowMs - dec.since_ts * 1000), symptomSinceMs: dec.since_ts * 1000 })
  for (const [k, pv] of Object.entries(jstate.open_prs)) {
    if (pv.round_cap && !jstate.decisions[`round-cap:${k}`]) out.push({ targetId: `round-cap:${k}`, repo: pv.repo, pr: pv.pr, ticket: pv.ticket, status: "waiting", decisionCategory: "round_cap", failureCode: "round_cap", quietMs: Math.max(0, nowMs - pv.last_ts * 1000), symptomSinceMs: pv.last_ts * 1000 })
    else if (pv.held_reason && !jstate.decisions[`merge-hold:${k}`]) out.push({ targetId: `merge-hold:${k}`, repo: pv.repo, pr: pv.pr, ticket: pv.ticket, status: "waiting", decisionCategory: "merge_hold", failureMessage: pv.held_reason, quietMs: Math.max(0, nowMs - pv.last_ts * 1000), symptomSinceMs: pv.last_ts * 1000 })
  }
  for (const r of Object.values(jstate.runs)) {
    if (r.status === "reaped" || (r.status === "ended" && !FAILED_OUTCOMES.has(r.outcome ?? "") && r.outcome !== "interrupted")) continue
    if (r.repo && r.pr !== null && (jstate.merged_prs[`${r.repo}#${r.pr}`] || jstate.closed_prs[`${r.repo}#${r.pr}`])) continue
    if (r.repo && r.ticket !== null && ["closed", "abandoned", "merged"].includes(jstate.tickets[`${r.repo}#${r.ticket}`]?.stage ?? "")) continue
    const meta = (typeof r.attempt === "string" ? metaByKey.get(r.attempt) : undefined) ?? (r.thread ? metaByKey.get(r.thread) : undefined) ?? metaByKey.get(r.run_id)
    const sid = r.thread ?? (Object.keys(sessions).find((s) => sessions[s]?.attempt === r.run_id || sessions[s]?.attempt === r.attempt) ?? null), srec = sid ? sessions[sid] : undefined
    if (r.status !== "running" ? nowMs - ((r.ended_ts ?? r.last_ts) * 1000) > lookbackMs : !srec && nowMs - (r.last_ts * 1000) > lookbackMs) continue
    if (sid && srec) seenSids.add(sid)
    const pid = srec && typeof srec.pid === "number" ? srec.pid : null, processAlive = pid !== null ? checkAlive(pid) : undefined
    const isPaused = r.outcome === "interrupted" || meta?.pausedBy != null || meta?.hasCheckpoint
    const status = r.status === "dropped" || (r.status === "ended" && FAILED_OUTCOMES.has(r.outcome ?? "")) ? "failed" : isPaused ? "paused" : r.status
    const lastMs = Math.max(meta?.lastActMs ?? 0, (r.started_ts ?? r.last_ts) * 1000), quietMs = Math.max(0, nowMs - lastMs)
    const symptomSinceMs = status === "running" ? (quietMs >= SILENT_MS && processAlive !== false ? lastMs + SILENT_MS : lastMs) : (r.ended_ts ?? r.last_ts) * 1000
    out.push({ targetId: r.run_id, repo: r.repo, ticket: r.ticket, pr: r.pr, sessionId: sid, status, kind: r.kind, runner: meta?.runner ?? (srec ? sOpt(srec.runner) : null), model: r.model ?? (srec ? sOpt(srec.model) : null), provider: meta?.provider ?? null, vendor: meta?.vendor ?? (r.model ? vendorOf(r.model) : null), failureCode: meta?.failureCode ?? r.outcome, failureMessage: meta?.failureMessage ?? null, decisionCategory: meta?.decisionCategory ?? null, quietMs, symptomSinceMs, pausedBy: meta?.pausedBy ?? (r.outcome === "interrupted" ? "interrupted" : null), hasCheckpoint: meta?.hasCheckpoint ?? false, processAlive })
  }
  for (const [sid, rec] of Object.entries(sessions)) {
    if (seenSids.has(sid)) continue
    const pid = typeof rec.pid === "number" ? rec.pid : null, lastMs = (asFinite(rec.last_activity_at) ?? asFinite(rec.lastActivityAt) ?? asFinite(rec.started_at) ?? asFinite(rec.startedAt) ?? nowMs / 1000) * 1000
    out.push({ targetId: sOpt(rec.attempt) ?? sid, repo: sOpt(rec.repo), ticket: asPosInt(rec.ticket), pr: asPosInt(rec.pr), sessionId: sid, status: sOpt(rec.status) ?? "running", kind: sOpt(rec.kind), runner: sOpt(rec.runner), model: sOpt(rec.model), vendor: sOpt(rec.model) ? vendorOf(rec.model) : null, quietMs: Math.max(0, nowMs - lastMs), symptomSinceMs: lastMs, pausedBy: sOpt(rec.pausedBy ?? rec.paused_by), hasCheckpoint: Boolean(rec.hasCheckpoint ?? rec.has_checkpoint), processAlive: pid !== null ? checkAlive(pid) : undefined })
  }
  return out
}

export interface RunMedicCheckOptions { readonly journalPath?: string; readonly stateDir?: string; readonly models?: Readonly<Record<string, unknown>> | null; readonly dryRun?: boolean; readonly now?: number; readonly lookbackMs?: number; readonly invokeDirect?: InvokeDirectFn; readonly isPidAlive?: (pid: number) => boolean }
export interface MedicCheckResult { readonly checked: number; readonly soaking: number; readonly heals: number; readonly asks: number; readonly diagnoses: ReadonlyArray<MedicDiagnosis> }
const readJsonlLines = (filePath: string): Array<unknown> => !existsSync(filePath) ? [] : splitLines(readFileSync(filePath, "utf8")).flatMap((line) => {
  if (!line.trim()) return []
  try { return [JSON.parse(line)] } catch { return [] }
})
export async function runMedicCheck(opts?: RunMedicCheckOptions): Promise<MedicCheckResult> {
  const nowMs = opts?.now ?? Date.now(), stateDir = opts?.stateDir ?? DEFAULT_STATE_DIR, journalPath = opts?.journalPath ?? DEFAULT_JOURNAL_DIR
  const events = !existsSync(journalPath) ? [] : (statSync(journalPath).isDirectory() ? readdirSync(journalPath).filter((n) => n.startsWith("events-") && n.endsWith(".jsonl")).sort().map((n) => path.join(journalPath, n)) : [journalPath]).flatMap(readJsonlLines)
  const supPath = path.join(stateDir, "acp-supervisor.json"), ledgerPath = path.join(stateDir, "medic-ledger.jsonl")
  let supervisorSessions: Record<string, UnknownRecord> = {}
  if (existsSync(supPath)) try { supervisorSessions = readSessionMap(JSON.parse(readFileSync(supPath, "utf8"))) } catch { /* ignore malformed */ }
  const history = readJsonlLines(ledgerPath).filter((r): r is UnknownRecord => isRecord(r) && typeof r.targetId === "string" && asFinite(r.tsMs) !== null).map((r) => ({ targetId: r.targetId as string, ruleId: sOpt(r.ruleId), heal: (sOpt(r.heal) as MedicHealKind | null), tsMs: r.tsMs as number }))
  const observations = collectMedicObservations({ events, supervisorSessions, nowMs, lookbackMs: opts?.lookbackMs, isPidAlive: opts?.isPidAlive })
  const diagnoses = observations.map((obs) => diagnoseObservation(obs, { nowMs, history }))
  if (opts?.invokeDirect) {
    const routeState = foldRoute(events, { models: opts?.models, now: nowMs / 1000 })
    for (let i = 0; i < diagnoses.length; i += 1) {
      const d = diagnoses[i]!, obs = observations[i]!
      if (d.action === "heal" && d.heal === "diagnose_readonly") {
        const pick = pickHealerModel(routeState, { failedProvider: obs.provider, failedVendor: obs.vendor, now: nowMs / 1000 })
        if (pick) diagnoses[i] = { ...d, readonlyDiagnosis: await runReadOnlyHealer(obs, pick.entry, { invokeDirect: opts.invokeDirect }) }
      }
    }
  }
  if (!opts?.dryRun) {
    const entries = diagnoses.filter((d) => d.action === "heal" || d.action === "ask_human").map((d) => JSON.stringify({ tsMs: nowMs, targetId: d.targetId, ruleId: d.rule?.id ?? null, action: d.action, heal: d.heal, ask: d.ask }))
    if (entries.length > 0) { mkdirSync(stateDir, { recursive: true }); appendFileSync(ledgerPath, `${entries.join("\n")}\n`, "utf8") }
  }
  return { checked: observations.length, soaking: diagnoses.filter((d) => d.action === "soaking").length, heals: diagnoses.filter((d) => d.action === "heal").length, asks: diagnoses.filter((d) => d.action === "ask_human").length, diagnoses }
}
