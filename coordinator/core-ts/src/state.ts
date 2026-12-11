import { createHash, randomBytes } from "node:crypto"
import { closeSync, existsSync, fsyncSync, mkdirSync, openSync, readFileSync, renameSync, unlinkSync, writeFileSync } from "node:fs"
import { appendFile, mkdir, readdir, readFile, stat } from "node:fs/promises"
import os from "node:os"
import path from "node:path"
import { Result, Schema } from "effect"

export const JOURNAL_SCHEMA_VERSION = 2, DEFAULT_STATE_DIR = path.join(os.homedir(), ".local", "state", "coordinator")
export const DEFAULT_CONFIG_DIR = process.env.COORD_CONFIG_DIR ?? path.join(os.homedir(), ".config", "coord")
export const DEFAULT_JOURNAL_DIR = process.env.COORD_JOURNAL_DIR ?? path.join(DEFAULT_STATE_DIR, "journal")
export const DEFAULT_DECISIONS_PATH = process.env.COORDINATOR_DECISIONS ?? (existsSync(path.join(os.homedir(), "Code", "coordinator", "decisions.json")) ? path.join(os.homedir(), "Code", "coordinator", "decisions.json") : path.join(DEFAULT_STATE_DIR, "decisions.json"))
export const SHA_RE = /^[0-9a-f]{40}$/, HEAD_RE = /^[0-9a-fA-F]{7,40}$/, REPO_RE = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/
const SESSION_ID_RE = /^[A-Za-z0-9_.:%-]{1,256}$/, AUTH_INFRA_RE = /keychain|oauth|quota|rate[ _-]?limit|agent_exited|\b401\b|\b403\b|\b429\b|blocked_env/i
export type UnknownRecord = Record<string, unknown>
export type TreeSha = string & { readonly __brand: "TreeSha" }
export type CommitSha = string & { readonly __brand: "CommitSha" }
const VENDOR_NAMES = ["anthropic", "openai", "google", "xai", "moonshot", "deepseek", "zai", "qwen", "minimax", "cursor"] as const
export type VendorName = (typeof VENDOR_NAMES)[number]
export type Vendor = VendorName & { readonly __brand: "Vendor" }
const VENDOR_SET: ReadonlySet<string> = new Set(VENDOR_NAMES)
export const parseTreeSha = (v: unknown): TreeSha | null => (typeof v === "string" && SHA_RE.test(v) ? (v as TreeSha) : null)
export const parseCommitSha = (v: unknown): CommitSha | null => (typeof v === "string" && SHA_RE.test(v) ? (v as CommitSha) : null)
export const parseVendor = (v: unknown): Vendor | null => (typeof v === "string" && VENDOR_SET.has(v.trim().toLowerCase()) ? (v.trim().toLowerCase() as Vendor) : null)

export const EventKindSchema = Schema.Literals([
  "lease_acquired", "lease_released", "lease_expired", "run_started", "run_ended", "check_ran",
  "gate_verdict", "pr_merged", "pr_reverted", "friction_recorded", "decision_opened", "decision_answered",
  "tick_ended", "tick_observed", "selfheal_ticket_opened", "watchdog_rollback"
])
export const EventSchema = Schema.Struct({
  v: Schema.optional(Schema.Number), ts: Schema.Number, event: Schema.String, actor: Schema.optional(Schema.NullOr(Schema.String)),
  repo: Schema.optional(Schema.NullOr(Schema.String)), ticket: Schema.optional(Schema.NullOr(Schema.Number)),
  pr: Schema.optional(Schema.NullOr(Schema.Number)), head: Schema.optional(Schema.NullOr(Schema.String)),
  model: Schema.optional(Schema.NullOr(Schema.String)), runner: Schema.optional(Schema.NullOr(Schema.String)),
  thread: Schema.optional(Schema.NullOr(Schema.String)), attempt: Schema.optional(Schema.NullOr(Schema.String)),
  kind: Schema.optional(Schema.NullOr(Schema.String)), data: Schema.optional(Schema.Record(Schema.String, Schema.Unknown))
})
export type CoordEvent = typeof EventSchema.Type
export interface Lease { readonly target: string; readonly owner: string; readonly acquiredAt: number; readonly expiresAt: number; readonly repo: string | null; readonly ticket: number | null; readonly pr: number | null; readonly reason?: string }
export type TicketState =
  | { readonly kind: "idle"; readonly attempts: number; readonly lastFailedAt: number | null; readonly lastReason?: string }
  | { readonly kind: "running"; readonly lease: Lease; readonly attempt: string; readonly runner: string; readonly model: string | null; readonly attempts: number }
  | { readonly kind: "awaiting_gate"; readonly head: string; readonly pr: number | null; readonly runner: string; readonly model: string | null; readonly branch: string; readonly base: string; readonly checkout: string; readonly attempts: number; readonly thread: string | null }
  | { readonly kind: "gating"; readonly head: string; readonly pr: number | null; readonly builderRunner: string; readonly builderModel: string | null; readonly builderThread: string | null; readonly gateRunner: string; readonly branch: string; readonly base: string; readonly checkout: string; readonly attempts: number }
  | { readonly kind: "merged"; readonly head: string | null; readonly pr: number | null }
  | { readonly kind: "needs_you"; readonly reason: string; readonly head: string | null; readonly pr: number | null; readonly attempts: number }
export interface VendorFailure { readonly consecutive: number; readonly lastAt: number }
export interface MergeGateAuditEntry { readonly target: string; readonly head: string | null; readonly pr: number | null; readonly builderVendor: string | null; readonly gateVendor: string | null; readonly verdict: string | null; readonly hasGateMeta: boolean }
export interface FoldedState {
  readonly leases: Map<string, Lease>; activeLeases: (nowMs?: number) => Lease[]; readonly runs: Map<string, CoordEvent>; readonly verdicts: Map<string, CoordEvent>
  readonly merged: Set<string>; readonly decisions: Map<string, CoordEvent>; readonly fixRounds: Map<string, number>
  readonly completedBuilders: Map<string, CoordEvent>; readonly inFlightGates: Set<string>; readonly unhandledVerdicts: Map<string, CoordEvent>
  readonly tickets: Map<string, TicketState>; readonly vendorFailures: Map<string, VendorFailure>; readonly prefixHash: string; readonly mergeGateAudit: Array<MergeGateAuditEntry>
}

export const isRecord = (v: unknown): v is UnknownRecord => typeof v === "object" && v !== null && !Array.isArray(v)
export const sOpt = (v: unknown): string | null => (typeof v === "string" && v.trim() ? v.trim() : null)
export const errMsg = (err: unknown): string => (err instanceof Error ? err.message : String(err))
export const sha256Hex = (data: string | Uint8Array): string => createHash("sha256").update(data).digest("hex")
export const validSessionId = (v: unknown): string | null => (typeof v === "string" && !v.startsWith("-") && SESSION_ID_RE.test(v) ? v : null)
export const expandHome = (p: string, home: string = os.homedir()): string => p === "~" ? home : p.startsWith("~/") ? path.join(home, p.slice(2)) : p
export const splitLines = (s: string): Array<string> => !s ? [] : (s.endsWith("\r\n") ? s.slice(0, -2) : s.endsWith("\n") || s.endsWith("\r") ? s.slice(0, -1) : s).split(/\r\n|\n|\r/)
export function isPidAlive(pid: number): boolean {
  if (!Number.isInteger(pid) || pid < 2) return false
  try { process.kill(pid, 0); return true } catch (err) { return isRecord(err) && err.code === "EPERM" }
}
const VENDORS: ReadonlyArray<readonly [string, VendorName]> = [
  ["claude", "anthropic"], ["opus", "anthropic"], ["sonnet", "anthropic"], ["haiku", "anthropic"], ["gpt", "openai"], ["codex", "openai"],
  ["o1", "openai"], ["o3", "openai"], ["o4", "openai"], ["gemini", "google"], ["grok", "xai"], ["kimi", "moonshot"],
  ["deepseek", "deepseek"], ["glm", "zai"], ["qwen", "qwen"], ["minimax", "minimax"], ["cursor", "cursor"]
]
export function vendorOf(model: string | null | undefined): Vendor | null {
  const s = sOpt(model); if (!s) return null; const low = s.toLowerCase()
  if (low.startsWith("cursor:") || low.startsWith("cursor/")) return "cursor" as Vendor
  const name = (low.split("/").pop() ?? "").split(":")[0] ?? ""
  for (const [prefix, vendor] of VENDORS) if (name.startsWith(prefix)) return vendor as Vendor
  return null
}

const numOpt = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null)
export const toMs = (ts: number): number => (ts > 1e11 ? ts : ts * 1000)
const inferVendor = (model?: string | null, runner?: string | null, explicit?: string | null): string | null =>
  parseVendor(explicit) ?? vendorOf(explicit) ?? vendorOf(model) ?? (runner === "claude" ? "anthropic" : runner === "codex" ? "openai" : vendorOf(runner))
const clearMatching = (map: Map<string, CoordEvent>, ev: CoordEvent) => {
  if (!ev.repo) return
  for (const [k, v] of map) if ((ev.ticket != null && k.startsWith(`${ev.repo}#${ev.ticket}@`)) || (ev.head && k.startsWith(`${ev.repo}#`) && k.endsWith(`@${ev.head}`)) || (ev.pr != null && v.repo === ev.repo && v.pr === ev.pr)) map.delete(k)
}
const PREFIX_HISTORY = new WeakMap<FoldedState, ReadonlySet<string>>(), DEFAULT_NOW = new WeakMap<FoldedState, number | undefined>(), GENESIS_HASH = sha256Hex("")
function activeLeasesMethod(this: FoldedState, nowMs?: number): Lease[] { return Array.from(this.leases.values()).filter((l) => l.expiresAt > (nowMs ?? DEFAULT_NOW.get(this) ?? Date.now())) }
type MutableState = { -readonly [K in Exclude<keyof FoldedState, "activeLeases">]: FoldedState[K] }
const cloneMutable = (s?: FoldedState): MutableState => s
  ? { leases: new Map(s.leases), runs: new Map(s.runs), verdicts: new Map(s.verdicts), merged: new Set(s.merged), decisions: new Map(s.decisions), fixRounds: new Map(s.fixRounds), completedBuilders: new Map(s.completedBuilders), inFlightGates: new Set(s.inFlightGates), unhandledVerdicts: new Map(s.unhandledVerdicts), tickets: new Map(s.tickets), vendorFailures: new Map(s.vendorFailures), prefixHash: s.prefixHash, mergeGateAudit: [...s.mergeGateAudit] }
  : { leases: new Map(), runs: new Map(), verdicts: new Map(), merged: new Set(), decisions: new Map(), fixRounds: new Map(), completedBuilders: new Map(), inFlightGates: new Set(), unhandledVerdicts: new Map(), tickets: new Map(), vendorFailures: new Map(), prefixHash: GENESIS_HASH, mergeGateAudit: [] }
const finalize = (m: MutableState, nowMs: number | undefined, hist: ReadonlySet<string>): FoldedState => { const out: FoldedState = { ...m, activeLeases: activeLeasesMethod }; PREFIX_HISTORY.set(out, hist); DEFAULT_NOW.set(out, nowMs); return out }
const leaseTicketKey = (l: Lease): string => (l.repo && l.ticket != null ? `${l.repo}#${l.ticket}` : l.target)
const ticketKey = (ev: CoordEvent, d: UnknownRecord): string | null => ev.repo && ev.ticket != null ? `${ev.repo}#${ev.ticket}` : (sOpt(d.repo) && numOpt(d.ticket) != null ? `${sOpt(d.repo)}#${numOpt(d.ticket)}` : sOpt(d.target))
const setTicket = (m: MutableState, k: string, next: TicketState) => {
  const prev = m.tickets.get(k); if (prev?.kind === "running" && (next.kind !== "running" || next.lease.target !== prev.lease.target)) m.leases.delete(prev.lease.target)
  if (next.kind === "running") m.leases.set(next.lease.target, next.lease); m.tickets.set(k, next)
}
const failTicket = (prev: TicketState | undefined, ev: CoordEvent, d: UnknownRecord, outcome: string | null, tsMs: number): TicketState => {
  const attempts = (prev && "attempts" in prev ? prev.attempts : 0) + 1, reason = sOpt(d.reason) ?? outcome ?? "failed"
  return outcome === "blocked_env" ? { kind: "needs_you", reason, head: ev.head ?? (prev && "head" in prev ? prev.head : null), pr: ev.pr ?? (prev && "pr" in prev ? prev.pr : null), attempts } : { kind: "idle", attempts, lastFailedAt: tsMs, lastReason: reason }
}
const bumpVendor = (m: MutableState, vendor: string | null, ok: boolean, tsMs: number) => { if (vendor) m.vendorFailures.set(vendor, ok ? { consecutive: 0, lastAt: tsMs } : { consecutive: (m.vendorFailures.get(vendor)?.consecutive ?? 0) + 1, lastAt: tsMs }) }

function applyEvent(m: MutableState, ev: CoordEvent, hist: Set<string>): void {
  m.prefixHash = sha256Hex(`${m.prefixHash}\n${JSON.stringify(ev)}`); hist.add(m.prefixHash)
  const d = isRecord(ev.data) ? ev.data : {}, tsMs = toMs(ev.ts), repoKey = `${ev.repo ?? ""}#${ev.pr ?? ev.ticket ?? ""}`
  const headKey = ev.repo && ev.ticket != null && ev.head ? `${ev.repo}#${ev.ticket}@${ev.head}` : null
  const key = ticketKey(ev, d), prev = key ? m.tickets.get(key) : undefined, prevAttempts = prev && "attempts" in prev ? prev.attempts : 0
  if (ev.event === "lease_acquired") {
    const target = sOpt(d.target); if (!target) return
    const rawAcq = numOpt(d.acquiredAt), rawExp = numOpt(d.expiresAt), acquiredAt = rawAcq !== null ? toMs(rawAcq) : tsMs
    const lease: Lease = { target, owner: sOpt(d.owner) ?? sOpt(ev.actor) ?? "unknown", acquiredAt, expiresAt: rawExp !== null ? toMs(rawExp) : acquiredAt + (numOpt(d.ttlMs) ?? 0), repo: ev.repo ?? sOpt(d.repo) ?? null, ticket: ev.ticket ?? numOpt(d.ticket) ?? null, pr: ev.pr ?? numOpt(d.pr) ?? null, ...(sOpt(d.reason) ? { reason: sOpt(d.reason)! } : {}) }
    const tk = key ?? target, cur = m.tickets.get(tk); if (cur?.kind === "merged") return
    setTicket(m, tk, cur?.kind === "running" ? { ...cur, lease, attempt: sOpt(ev.attempt) ?? cur.attempt, runner: sOpt(ev.runner) ?? cur.runner, model: ev.model !== undefined ? sOpt(ev.model) : cur.model } : { kind: "running", lease, attempt: sOpt(ev.attempt) ?? "", runner: sOpt(ev.runner) ?? lease.owner, model: sOpt(ev.model), attempts: cur && "attempts" in cur ? cur.attempts : 0 })
  } else if (ev.event === "lease_released" || ev.event === "lease_expired") {
    const target = sOpt(d.target); if (!target) return
    const curLease = m.leases.get(target), dOwner = sOpt(d.owner); if (!curLease || (dOwner && curLease.owner !== dOwner)) return
    const tk = leaseTicketKey(curLease), cur = m.tickets.get(tk)
    if (cur?.kind === "running" && cur.lease.target === target) setTicket(m, tk, { kind: "idle", attempts: cur.attempts, lastFailedAt: ev.event === "lease_expired" ? tsMs : null, ...(sOpt(d.reason) ? { lastReason: sOpt(d.reason)! } : ev.event === "lease_expired" ? { lastReason: "lease_expired" } : {}) })
    else m.leases.delete(target)
  } else if (ev.event === "run_started") {
    m.runs.set(sOpt(ev.attempt) ?? sOpt(ev.thread) ?? `${repoKey}:${ev.ts}`, ev)
    if (ev.kind === "fix") { m.fixRounds.set(repoKey, (m.fixRounds.get(repoKey) ?? 0) + 1); if (ev.repo && ev.ticket != null) { clearMatching(m.completedBuilders, { ...ev, head: null, pr: null }); clearMatching(m.unhandledVerdicts, { ...ev, head: null, pr: null }) } }
    if (ev.kind === "gate" && headKey) { m.completedBuilders.delete(headKey); m.inFlightGates.add(headKey) }
    if (!key) return
    if (ev.kind === "gate" && (prev?.kind === "awaiting_gate" || ev.head)) {
      const b = prev?.kind === "awaiting_gate" ? prev : null
      setTicket(m, key, { kind: "gating", head: ev.head ?? b!.head, pr: ev.pr ?? b?.pr ?? null, builderRunner: b?.runner ?? sOpt(d.builderRunner) ?? "claude", builderModel: b?.model ?? sOpt(d.builderModel), builderThread: b?.thread ?? sOpt(d.builderThread), gateRunner: sOpt(ev.runner) ?? "codex", branch: b?.branch ?? sOpt(d.branch) ?? (ev.ticket != null ? `coord/t-${ev.ticket}` : "main"), base: b?.base ?? sOpt(d.base) ?? "main", checkout: b?.checkout ?? sOpt(d.checkout) ?? "", attempts: prevAttempts })
    } else if (prev?.kind === "running") setTicket(m, key, { ...prev, attempt: sOpt(ev.attempt) ?? prev.attempt, runner: sOpt(ev.runner) ?? prev.runner, model: sOpt(ev.model) ?? prev.model })
  } else if (ev.event === "run_ended") {
    m.runs.set(sOpt(ev.attempt) ?? sOpt(ev.thread) ?? `${repoKey}:${ev.ts}`, ev)
    const outcome = sOpt(d.outcome), ok = outcome === "finished" || outcome === "completed", vModel = ev.model ?? sOpt(d.model) ?? (prev?.kind === "running" ? prev.model : null)
    const vRunner = ev.runner ?? sOpt(d.runner) ?? (ev.kind === "gate" && prev?.kind === "gating" ? prev.gateRunner : prev?.kind === "running" ? prev.runner : null)
    const vendor = inferVendor(vModel, vRunner), failTxt = [outcome, sOpt(d.reason), sOpt(d.error), sOpt(d.message)].filter(Boolean).join(" ")
    if (ok) bumpVendor(m, vendor, true, tsMs); else if (AUTH_INFRA_RE.test(failTxt)) bumpVendor(m, vendor, false, tsMs)
    if (ev.kind === "gate") { if (headKey) m.inFlightGates.delete(headKey); if (!ok && key && prev?.kind !== "merged") setTicket(m, key, failTicket(prev, ev, d, outcome, tsMs)); return }
    if (ok && headKey && prev?.kind !== "needs_you" && (!key || !m.decisions.has(key))) m.completedBuilders.set(headKey, ev)
    if (!key || prev?.kind === "merged" || prev?.kind === "needs_you") return
    if (ok && ev.head && !m.decisions.has(key)) setTicket(m, key, { kind: "awaiting_gate", head: ev.head, pr: ev.pr ?? (prev && "pr" in prev ? prev.pr : null), runner: sOpt(ev.runner) ?? sOpt(d.runner) ?? (prev?.kind === "running" ? prev.runner : "claude"), model: vModel, branch: sOpt(d.branch) ?? (ev.ticket != null ? `coord/t-${ev.ticket}` : "main"), base: sOpt(d.base) ?? "main", checkout: sOpt(d.checkout) ?? "", attempts: prevAttempts, thread: sOpt(ev.thread) ?? null })
    else if (ok && prev?.kind === "running") setTicket(m, key, { kind: "idle", attempts: prevAttempts, lastFailedAt: null })
    else if (!ok) setTicket(m, key, failTicket(prev, ev, d, outcome, tsMs))
  } else if (ev.event === "gate_verdict") {
    m.verdicts.set(`${repoKey}@${ev.head ?? ""}`, ev)
    if (headKey) { m.inFlightGates.delete(headKey); m.completedBuilders.delete(headKey); m.unhandledVerdicts.set(headKey, ev) }
    const gv = inferVendor(ev.model ?? sOpt(d.reviewerModel), ev.runner), vStr = sOpt(d.verdict)
    if (sOpt(d.rejected) === "error" || AUTH_INFRA_RE.test(sOpt(d.reason) ?? "")) bumpVendor(m, gv, false, tsMs); else if (vStr === "PASS" || vStr === "FAIL") bumpVendor(m, gv, true, tsMs)
    if (key && prev?.kind === "gating") setTicket(m, key, { kind: "awaiting_gate", head: ev.head ?? prev.head, pr: ev.pr ?? prev.pr, runner: prev.builderRunner, model: prev.builderModel, branch: prev.branch, base: prev.base, checkout: prev.checkout, attempts: prev.attempts, thread: prev.builderThread })
  } else if (ev.event === "pr_merged" || ev.event === "merged" || ev.event === "merged_outside_lane") {
    if (ev.repo && ev.pr != null) m.merged.add(`${ev.repo}#${ev.pr}`); if (ev.repo && ev.ticket != null) m.merged.add(`${ev.repo}#${ev.ticket}`)
    clearMatching(m.completedBuilders, ev); clearMatching(m.unhandledVerdicts, ev)
    if (ev.event === "pr_merged") {
      const vEv = m.verdicts.get(`${repoKey}@${ev.head ?? ""}`) ?? [...m.verdicts.values()].find((v) => v.repo === ev.repo && (!ev.head || v.head === ev.head) && ((ev.pr != null && v.pr === ev.pr) || (ev.ticket != null && v.ticket === ev.ticket)))
      const vd = vEv && isRecord(vEv.data) ? vEv.data : {}
      const gateVendor = inferVendor(sOpt(d.reviewerModel) ?? vEv?.model ?? sOpt(vd.reviewerModel), sOpt(d.gateRunner) ?? vEv?.runner, sOpt(d.gateVendor) ?? sOpt(d.reviewerVendor))
      const builderVendor = inferVendor(sOpt(d.builderModel) ?? ev.model ?? (prev && "model" in prev ? prev.model : prev?.kind === "gating" ? prev.builderModel : null), ev.runner ?? (prev?.kind === "awaiting_gate" || prev?.kind === "running" ? prev.runner : prev?.kind === "gating" ? prev.builderRunner : null), sOpt(d.builderVendor) ?? sOpt(vd.builderVendor))
      const verdict = sOpt(d.verdict) ?? sOpt(vd.verdict), hasGateMeta = Boolean(vEv || sOpt(d.gateVendor) || sOpt(d.reviewerVendor) || sOpt(d.reviewerModel) || sOpt(d.gateRunner) || sOpt(d.verdict))
      m.mergeGateAudit.push({ target: key ?? repoKey, head: ev.head ?? null, pr: ev.pr ?? null, builderVendor, gateVendor, verdict, hasGateMeta })
    }
    if (key) setTicket(m, key, { kind: "merged", head: ev.head ?? (prev && "head" in prev ? prev.head : null), pr: ev.pr ?? (prev && "pr" in prev ? prev.pr : null) })
  } else if (ev.event === "pr_reverted") {
    if (ev.repo && ev.pr != null) m.merged.delete(`${ev.repo}#${ev.pr}`); if (ev.repo && ev.ticket != null) m.merged.delete(`${ev.repo}#${ev.ticket}`)
    if (key && prev?.kind === "merged") setTicket(m, key, { kind: "idle", attempts: 0, lastFailedAt: tsMs, lastReason: "pr_reverted" })
  } else if (ev.event === "decision_opened") {
    m.decisions.set(sOpt(d.id) ?? sOpt(d.decisionId) ?? repoKey, ev); clearMatching(m.completedBuilders, ev); clearMatching(m.unhandledVerdicts, ev)
    if (key) setTicket(m, key, { kind: "needs_you", reason: sOpt(d.reason) ?? "decision_opened", head: ev.head ?? (prev && "head" in prev ? prev.head : null), pr: ev.pr ?? (prev && "pr" in prev ? prev.pr : null), attempts: prevAttempts })
  } else if (ev.event === "decision_answered") {
    m.decisions.delete(sOpt(d.id) ?? sOpt(d.decisionId) ?? repoKey); m.fixRounds.delete(repoKey)
    if (key) { m.fixRounds.delete(key); if (ev.repo && ev.ticket != null) { clearMatching(m.completedBuilders, { ...ev, head: null, pr: null }); clearMatching(m.unhandledVerdicts, { ...ev, head: null, pr: null }) } }
    if (key && prev && prev.kind !== "merged") setTicket(m, key, { kind: "idle", attempts: 0, lastFailedAt: null, lastReason: "decision_answered" })
  } else if (ev.event === "watchdog_rollback" && key && prev?.kind === "running") {
    setTicket(m, key, { kind: "idle", attempts: prev.attempts, lastFailedAt: tsMs, lastReason: sOpt(d.reason) ?? "watchdog_rollback" })
  } else if (ev.event === "selfheal_ticket_opened" && key && !prev) setTicket(m, key, { kind: "idle", attempts: 0, lastFailedAt: null, lastReason: "selfheal_ticket_opened" })
}

export const stepEvent = (acc: FoldedState, ev: CoordEvent, nowMs?: number): FoldedState => foldFrom(acc, [ev], nowMs)
export function foldFrom(prev: FoldedState, events: ReadonlyArray<CoordEvent>, nowMs?: number): FoldedState {
  const m = cloneMutable(prev), hist = new Set(PREFIX_HISTORY.get(prev) ?? [prev.prefixHash]); for (const ev of events) applyEvent(m, ev, hist); return finalize(m, nowMs, hist)
}
export function foldState(events: ReadonlyArray<CoordEvent>, nowMs?: number): FoldedState {
  const m = cloneMutable(), hist = new Set([m.prefixHash]); for (const ev of events) applyEvent(m, ev, hist); return finalize(m, nowMs, hist)
}

export function checkInvariants(state: FoldedState, opts?: { readonly nowMs?: number; readonly maxAttempts?: number; readonly maxLeaseTtlMs?: number; readonly expectedBinarySha?: string | null; readonly actualBinarySha?: string | null; readonly prevPrefixHash?: string | null }): { readonly ok: boolean; readonly violations: Array<{ readonly key: string; readonly detail: string }> } {
  const violations: Array<{ readonly key: string; readonly detail: string }> = [], maxAttempts = opts?.maxAttempts ?? 3, maxTtl = opts?.maxLeaseTtlMs ?? 900_000
  for (const [target, lease] of state.leases) {
    const t = state.tickets.get(leaseTicketKey(lease)) ?? [...state.tickets.values()].find((x) => x.kind === "running" && x.lease.target === target)
    if (!t || t.kind !== "running" || t.lease.target !== lease.target) violations.push({ key: `lease_not_running:${target}`, detail: `lease held by ${t?.kind ?? "missing"}` })
    const ttl = lease.expiresAt - lease.acquiredAt; if (ttl > maxTtl || ttl < 0) violations.push({ key: `lease_ttl_exceeded:${target}`, detail: `ttl ${ttl}ms exceeds ${maxTtl}ms` })
  }
  for (const [tk, t] of state.tickets) {
    if (t.kind === "running" && !state.leases.has(t.lease.target)) violations.push({ key: `lease_missing:${tk}`, detail: `running ticket missing lease ${t.lease.target}` })
    if (t.kind !== "needs_you" && "attempts" in t && t.attempts > maxAttempts) violations.push({ key: `max_attempts_exceeded:${tk}`, detail: `attempts ${t.attempts} > ${maxAttempts}` })
  }
  for (const e of state.mergeGateAudit) if (e.hasGateMeta && ((e.verdict && e.verdict !== "PASS") || !e.builderVendor || !e.gateVendor || e.builderVendor === e.gateVendor)) violations.push({ key: `same_vendor_merge:${e.target}`, detail: `builder=${e.builderVendor ?? "none"} gate=${e.gateVendor ?? "none"} verdict=${e.verdict ?? "none"}` })
  if (opts?.expectedBinarySha !== undefined && opts?.actualBinarySha !== undefined && opts.expectedBinarySha !== opts.actualBinarySha) violations.push({ key: "binary_sha_mismatch", detail: `expected=${opts.expectedBinarySha ?? "none"} actual=${opts.actualBinarySha ?? "none"}` })
  if (opts?.prevPrefixHash != null && state.prefixHash !== opts.prevPrefixHash && !PREFIX_HISTORY.get(state)?.has(opts.prevPrefixHash)) violations.push({ key: "prefix_hash_mismatch", detail: `prevPrefixHash ${opts.prevPrefixHash} not in chain` })
  return { ok: violations.length === 0, violations }
}

export async function verifyWarmWorktreeInvariant(wt: string, expectedTreeSha: TreeSha | string, execFn: typeof execCmd = execCmd): Promise<{ readonly ok: boolean; readonly treeSha: TreeSha | null; readonly reason?: string }> {
  const expected = parseTreeSha(expectedTreeSha); if (!expected) return { ok: false, treeSha: null, reason: "invalid_expected_tree_sha" }
  const st = await execFn(["git", "-C", wt, "status", "--porcelain"]); if (st.code !== 0) return { ok: false, treeSha: null, reason: `git_status_failed:${st.stderr.trim() || st.code}` }
  if (st.stdout.trim().length > 0) return { ok: false, treeSha: null, reason: "dirty_worktree" }
  const tr = await execFn(["git", "-C", wt, "rev-parse", "HEAD^{tree}"]); if (tr.code !== 0) return { ok: false, treeSha: null, reason: `rev_parse_failed:${tr.stderr.trim() || tr.code}` }
  const actual = parseTreeSha(tr.stdout.trim()); return actual && actual === expected ? { ok: true, treeSha: actual } : { ok: false, treeSha: actual, reason: `tree_sha_mismatch:${actual ?? "invalid"}!=${expected}` }
}
export function acquireLease(state: FoldedState, target: string, owner: string, ttlMs: number, nowMs?: number, meta?: { repo?: string | null; ticket?: number | null; pr?: number | null }): { readonly ok: true; readonly lease: Lease; readonly event: CoordEvent } | { readonly ok: false; readonly heldBy: Lease } {
  const now = nowMs ?? Date.now(), existing = state.leases.get(target); if (existing && existing.expiresAt > now) return { ok: false, heldBy: existing }
  const lease: Lease = { target, owner, acquiredAt: now, expiresAt: now + ttlMs, repo: meta?.repo ?? null, ticket: meta?.ticket ?? null, pr: meta?.pr ?? null }
  const tk = leaseTicketKey(lease), prev = state.tickets.get(tk); state.leases.set(target, lease)
  state.tickets.set(tk, prev?.kind === "running" ? { ...prev, lease } : { kind: "running", lease, attempt: "", runner: owner, model: null, attempts: prev && "attempts" in prev ? prev.attempts : 0 })
  return { ok: true, lease, event: { v: JOURNAL_SCHEMA_VERSION, ts: now, event: "lease_acquired", actor: owner, repo: lease.repo, ticket: lease.ticket, pr: lease.pr, data: { target, owner, acquiredAt: now, expiresAt: lease.expiresAt, ttlMs } } }
}
export function renewLease(state: FoldedState, target: string, owner: string, ttlMs: number, nowMs?: number): { readonly ok: true; readonly lease: Lease; readonly event: CoordEvent } | { readonly ok: false; readonly reason: string } {
  const now = nowMs ?? Date.now(), existing = state.leases.get(target)
  if (!existing) return { ok: false, reason: "not_held" }; if (existing.expiresAt <= now) return { ok: false, reason: "expired" }; if (existing.owner !== owner) return { ok: false, reason: `held_by_${existing.owner}` }
  const lease: Lease = { ...existing, expiresAt: now + ttlMs }, prev = state.tickets.get(leaseTicketKey(lease)); state.leases.set(target, lease)
  if (prev?.kind === "running") state.tickets.set(leaseTicketKey(lease), { ...prev, lease })
  return { ok: true, lease, event: { v: JOURNAL_SCHEMA_VERSION, ts: now, event: "lease_acquired", actor: owner, repo: lease.repo, ticket: lease.ticket, pr: lease.pr, data: { target, owner, acquiredAt: lease.acquiredAt, expiresAt: lease.expiresAt, ttlMs, renewed: true } } }
}
export function expireLeases(state: FoldedState, nowMs?: number): Array<CoordEvent> {
  const now = nowMs ?? Date.now(), out: Array<CoordEvent> = []
  for (const [target, lease] of [...state.leases.entries()]) {
    if (lease.expiresAt > now) continue; state.leases.delete(target); const tk = leaseTicketKey(lease), prev = state.tickets.get(tk)
    if (prev?.kind === "running") state.tickets.set(tk, { kind: "idle", attempts: prev.attempts, lastFailedAt: now, lastReason: "lease_expired" })
    out.push({ v: JOURNAL_SCHEMA_VERSION, ts: now, event: "lease_expired", actor: "coordinator", repo: lease.repo, ticket: lease.ticket, pr: lease.pr, data: { target, owner: lease.owner, acquiredAt: lease.acquiredAt, expiresAt: lease.expiresAt } })
  }
  return out
}
export const releaseLease = (target: string, owner: string, reason: string, nowMs?: number): CoordEvent => ({ v: JOURNAL_SCHEMA_VERSION, ts: nowMs ?? Date.now(), event: "lease_released", actor: owner, data: { target, owner, reason } })
const decodeEvent = Schema.decodeUnknownResult(EventSchema)
export function parseJournalLines(lines: ReadonlyArray<string>): { readonly events: Array<CoordEvent>; readonly unknown: Array<{ readonly line: number; readonly reason: string }> } {
  const events: Array<CoordEvent> = [], unknown: Array<{ readonly line: number; readonly reason: string }> = []
  for (let i = 0; i < lines.length; i += 1) {
    const raw = lines[i]?.trim(); if (!raw) continue
    let parsed: unknown; try { parsed = JSON.parse(raw) } catch { unknown.push({ line: i + 1, reason: "invalid_json" }); continue }
    const res = decodeEvent(isRecord(parsed) && parsed.data === null ? (({ data: _d, ...rest }) => rest)(parsed) : parsed)
    if (Result.isSuccess(res) && res.success.event.trim().length > 0) events.push(res.success); else unknown.push({ line: i + 1, reason: "schema_mismatch" })
  }
  return { events, unknown }
}
export async function readJournal(dirOrFile: string): Promise<{ readonly events: Array<CoordEvent>; readonly unknown: Array<{ readonly line: number; readonly reason: string }>; readonly unreadable: number }> {
  const resolved = path.resolve(expandHome(dirOrFile)), st = await stat(resolved).catch((err: NodeJS.ErrnoException) => (err.code === "ENOENT" ? null : "unreadable" as const))
  if (st === null) return { events: [], unknown: [], unreadable: 0 }; if (st === "unreadable") return { events: [], unknown: [], unreadable: 1 }
  let files: Array<string> = []
  if (st.isDirectory()) { try { files = (await readdir(resolved)).filter((n) => !n.startsWith(".") && n.endsWith(".jsonl")).sort().map((n) => path.join(resolved, n)) } catch { return { events: [], unknown: [], unreadable: 1 } } } else files = [resolved]
  const events: Array<CoordEvent> = [], unknown: Array<{ readonly line: number; readonly reason: string }> = []; let unreadable = 0
  for (const fp of files) { let text: string; try { text = await readFile(fp, "utf8") } catch { unreadable += 1; continue }; const p = parseJournalLines(splitLines(text)); events.push(...p.events); unknown.push(...p.unknown) }
  return { events, unknown, unreadable }
}
export const journalTargetFile = (basePath: string, tsVal: number): string => basePath.endsWith(".jsonl") ? basePath : path.join(basePath, `events-${new Date(toMs(tsVal)).getUTCFullYear()}-${String(new Date(toMs(tsVal)).getUTCMonth() + 1).padStart(2, "0")}.jsonl`)
export async function appendEvents(journalDir: string, events: ReadonlyArray<CoordEvent>, nowMs?: number): Promise<void> {
  if (events.length === 0) return
  const byFile = new Map<string, Array<string>>(), fallbackTs = nowMs ?? Date.now()
  for (const ev of events) { const row: CoordEvent = { ...ev, v: ev.v ?? JOURNAL_SCHEMA_VERSION }, target = journalTargetFile(expandHome(journalDir), Number.isFinite(row.ts) ? row.ts : fallbackTs), b = byFile.get(target) ?? []; b.push(`${JSON.stringify(row)}\n`); byFile.set(target, b) }
  await Promise.all(Array.from(byFile.entries(), async ([fp, lines]) => { await mkdir(path.dirname(fp), { recursive: true }); await appendFile(fp, lines.join(""), "utf8") }))
}
export function atomicWriteJsonSync(targetPath: string, payload: unknown): void {
  const dir = path.dirname(targetPath); mkdirSync(dir, { recursive: true })
  const tmp = path.join(dir, `.${path.basename(targetPath)}.${process.pid}.${randomBytes(4).toString("hex")}.tmp`); let fd: number | null = null
  try { fd = openSync(tmp, "w", 0o644); writeFileSync(fd, JSON.stringify(payload), "utf8"); fsyncSync(fd); closeSync(fd); fd = null; renameSync(tmp, targetPath) }
  catch (err) { if (fd !== null) try { closeSync(fd) } catch {} try { unlinkSync(tmp) } catch {} throw err }
}
export async function execCmdBytes(argv: ReadonlyArray<string>, opts?: { readonly cwd?: string; readonly stdin?: string | Uint8Array; readonly env?: Record<string, string | undefined>; readonly timeoutMs?: number }): Promise<{ readonly code: number; readonly stdout: Uint8Array; readonly stderr: string }> {
  const controller = opts?.timeoutMs !== undefined ? new AbortController() : null, timer = controller && opts?.timeoutMs !== undefined ? setTimeout(() => controller.abort(), opts.timeoutMs) : null
  try {
    const stdin = opts?.stdin === undefined ? "ignore" : typeof opts.stdin === "string" ? new TextEncoder().encode(opts.stdin) : opts.stdin
    const proc = Bun.spawn([...argv], { cwd: opts?.cwd, stdin, stdout: "pipe", stderr: "pipe", env: opts?.env, signal: controller?.signal })
    const [code, stdoutBuf, stderr] = await Promise.all([proc.exited, new Response(proc.stdout).arrayBuffer(), new Response(proc.stderr).text()])
    return { code, stdout: new Uint8Array(stdoutBuf), stderr }
  } catch (err) { return { code: 1, stdout: new Uint8Array(), stderr: controller?.signal.aborted && opts?.timeoutMs !== undefined ? `${argv[0] ?? "cmd"} timed out after ${opts?.timeoutMs}ms` : errMsg(err) } }
  finally { if (timer !== null) clearTimeout(timer) }
}
export async function execCmd(argv: ReadonlyArray<string>, opts?: { readonly cwd?: string; readonly stdin?: string | Uint8Array; readonly env?: Record<string, string | undefined>; readonly timeoutMs?: number }): Promise<{ readonly code: number; readonly stdout: string; readonly stderr: string }> {
  const res = await execCmdBytes(argv, opts); return { code: res.code, stdout: new TextDecoder().decode(res.stdout), stderr: res.stderr }
}
const hasCoordConfig = (root: string): boolean => existsSync(path.join(root, "coordinator", "config", "tickets.json"))
export function resolveRepoRoot(startDir?: string): string {
  for (const envVar of [process.env.COORD_ROOT, process.env.MAC_OPS_ROOT]) {
    const envRoot = sOpt(envVar); if (envRoot) { const r = path.resolve(expandHome(envRoot)); if (hasCoordConfig(r)) return r }
  }
  for (let cur = path.resolve(startDir ?? process.cwd()); ; cur = path.dirname(cur)) { if (hasCoordConfig(cur)) return cur; if (path.dirname(cur) === cur) break }
  const metaDir = typeof import.meta.dir === "string" ? import.meta.dir : ""; if (metaDir && !metaDir.startsWith("/$bunfs")) { const c = path.resolve(metaDir, "..", "..", ".."); if (hasCoordConfig(c)) return c }
  if (!startDir) {
    try { const rec: unknown = JSON.parse(readFileSync(path.join(DEFAULT_STATE_DIR, "coordinator-installation.json"), "utf8")); if (isRecord(rec) && typeof rec.checkout === "string" && hasCoordConfig(rec.checkout)) return rec.checkout } catch {}
  }
  return path.resolve(startDir ?? process.cwd())
}
export function resolveConfigPath(filename: string, repoRoot?: string): string {
  const envDir = sOpt(process.env.COORD_CONFIG_DIR)
  if (envDir) { const p = path.join(path.resolve(expandHome(envDir)), filename); if (existsSync(p)) return p }
  const root = path.resolve(repoRoot ?? resolveRepoRoot()), repoPath = path.join(root, "coordinator", "config", filename)
  if (existsSync(repoPath)) return repoPath
  const cfgPath = path.join(DEFAULT_CONFIG_DIR, filename); return existsSync(cfgPath) ? cfgPath : repoPath
}
export function resolveSelfRepo(repoRoot?: string): string | null {
  const envRepo = sOpt(process.env.COORD_SELF_REPO); if (envRepo && REPO_RE.test(envRepo)) return envRepo
  try { const p: unknown = JSON.parse(readFileSync(resolveConfigPath("tickets.json", repoRoot), "utf8")); if (isRecord(p) && typeof p.selfRepo === "string" && REPO_RE.test(p.selfRepo.trim())) return p.selfRepo.trim() } catch {}
  try {
    const gitCfg = readFileSync(path.join(path.resolve(repoRoot ?? resolveRepoRoot()), ".git", "config"), "utf8")
    const m = /\[remote "origin"\][\s\S]*?\burl\s*=\s*(\S+)/.exec(gitCfg), slug = m?.[1] ? /[:/]([A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+?)(?:\.git)?$/.exec(m[1])?.[1] ?? null : null
    if (slug && REPO_RE.test(slug)) return slug
  } catch {}
  return null
}
