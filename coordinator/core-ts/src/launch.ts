import { Effect } from "effect"
import * as ids from "./ids"
import { asFinite, asInt, asNonEmptyString, firstStr, hasOwn, isRecord, isSeq, KNOWN_EVENTS, lastPart, partition1, round3, SHA_RE, type UnknownRecord } from "./util"

export const DEFAULT_BASE_REF = "origin/main", DEFAULT_CAP = 999, DEFAULT_REVIEW_MAX = 999, DEFAULT_LOCAL_SLOTS = 4, DEFAULT_CPUS = 14, MAX_ATTEMPTS = 3, EARLY_END_LOOP_CAP = 2
export const BUILD_TASK_TYPES: ReadonlySet<string> = new Set(["standard", "risky", "design", "large", "ui", "research", "rca", "chore", "worker", "quick", "hard"])
export const TASK_TYPES: ReadonlySet<string> = new Set([...BUILD_TASK_TYPES, "fix", "review", "panel"])
export const REVIEW_KINDS: ReadonlySet<string> = new Set(["gate", "review", "prereview", "vote"])
export const REVIEW_PREFIXES = ["gate:", "prereview:", "review:", "vote:"] as const
export const DISPATCHABLE_TOOLS: ReadonlySet<string> = new Set(["t3_thread_launch", "t3_thread_send"])
export const RUNTIME_MODES: ReadonlySet<string> = new Set(["approval-required", "auto-accept-edits", "auto", "full-access"])
export const LOCAL_REPOS: ReadonlySet<string> = new Set(["cinejar", "catalouge", "openscan", "recoup", "tunerise", "mac-ops"])
export const AMP_UNSUPPORTED: ReadonlySet<string> = new Set(["openai/gpt-6.1-terra", "openai/gpt-6.2-terra", "google-vertex/gemini-4-carbon"])
const AMP_PREFIXES: Readonly<Record<string, string>> = { gpt: "openai", claude: "anthropic", gemini: "google-vertex", grok: "xai" }
const DOMAIN_TOKENS = ["launch", "attempt", "enqueue", "dispatch", "placement", "provider_", "slots"] as const
const VENDORS: ReadonlyArray<readonly [string, string]> = [["claude", "anthropic"], ["gpt", "openai"], ["o3", "openai"], ["o4", "openai"], ["kimi", "moonshot"], ["gemini", "google"], ["grok", "xai"], ["deepseek", "deepseek"], ["glm", "zai"], ["qwen", "qwen"], ["minimax", "minimax"], ["cursor", "cursor"]]
const PROVIDER_EVENTS = new Set(["provider_blocked", "provider_exhausted", "provider_rate_limited", "provider_probe_failed", "provider_unblocked"])
const STATE_EVENTS = new Set([...PROVIDER_EVENTS, "attempt_started", "launched", "attempt_ended", "job_ended", "thread_ended", "dropped", "launch_failed", "limit_learned", "route_observed", "run_early_end", "run_reaped", "activity_scheduled", "activity_started", "activity_ended"])
const BASE_REF_RE = /^[A-Za-z0-9._/-]+$/, SOL_OPT: ReadonlyArray<UnknownRecord> = [{ id: "reasoningEffort", value: "max" }], LIGHT = ["quick", "chore", "standard", "ui", "research"] as const, HARD = ["rca", "risky", "design", "hard"] as const

export interface ModelSelection { readonly instanceId: string; readonly model: string; readonly options?: ReadonlyArray<UnknownRecord> }
export interface ModelEntry { readonly id: string; readonly selection: ModelSelection; readonly vendor: string; readonly leads?: ReadonlyArray<string>; readonly only?: ReadonlyArray<string> }
function buildModels(rows: ReadonlyArray<string>): ReadonlyArray<ModelEntry> {
  return rows.map((row) => {
    const r = row.split(/\s+/), fl = r.slice(4)
    return { id: r[0]!, selection: fl.includes("M") ? { instanceId: r[1]!, model: r[2]!, options: SOL_OPT.map((o) => ({ ...o })) } : { instanceId: r[1]!, model: r[2]! }, vendor: r[3]!, ...(fl.includes("L") ? { leads: [...HARD] } : {}), ...(fl.includes("l") ? { only: [...LIGHT] } : fl.includes("H") ? { only: [...HARD] } : {}) }
  })
}
export const DEFAULT_MODELS: Readonly<Record<string, ReadonlyArray<ModelEntry>>> = {
  build: buildModels(["neon antigravity gemini-4-neon google L", "cursor cursor default cursor", "terra codex gpt-6.1-terra openai l", "sonnet claudeAgent claude-sonnet-5-5 anthropic l", "carbon antigravity gemini-4-carbon google l", "sol codex gpt-6.2-sol openai M L H", "opus claudeAgent claude-opus-5-5 anthropic L H"]),
  fix: buildModels(["neon antigravity gemini-4-neon google", "sol-max codex gpt-6.2-sol openai M", "cursor cursor default cursor", "sonnet claudeAgent claude-sonnet-5-5 anthropic", "carbon antigravity gemini-4-carbon google"]),
  review: buildModels(["astra-api openai-api openai/gpt-6.2-astra openai", "astra-sub codex gpt-6.2-astra openai", "opus-api anthropic-api anthropic/claude-opus-5-5 anthropic", "opus-sub claudeAgent claude-opus-5-5 anthropic", "neon antigravity gemini-4-neon google", "sol codex gpt-6.2-sol openai"]),
  panel: buildModels(["fable claudeAgent claude-fable-5-2 anthropic", "astra codex gpt-6.2-astra openai", "grok cursor grok-4.7 xai", "sonnet claudeAgent claude-sonnet-5-5 anthropic"])
}
export interface RepoEntry { readonly key: string; readonly projectId: string; readonly platform?: string }
export const DEFAULT_REPOS: Readonly<Record<string, RepoEntry>> = Object.fromEntries([
  "strategy-replay-workbench SRW a187512a-ba4d-430a-826c-e305adc8f72e", "mac-ops MO a55b7217-1c6b-462c-806f-81c1b9604f33", "scrapers SCR 6c792995-7da6-49cf-88ac-53188fb1cfbd",
  "sams-llm-wiki LMW 53d72301-944e-470c-aced-9ecbca84bd8e", "scripture-scroll STS a064ca62-3006-4afd-af51-1061d21ab29b ios", "CineJar JAR 44f6ef91-82c0-4022-8f8a-ccccdbde2b67 ios",
  "fantasy-football-toolkit FFBT 81c77e25-64b1-48ee-a4ef-1b9ca2b50407", "openscan OPN 443142ae-f2b3-4c2e-8d12-8774042fd47c ios", "recoup RCP 7a64fb00-f498-43c2-a560-e792deb71715 ios",
  "catalouge CTL 5aa90db1-b09a-4637-903f-7057b9a4fea1 ios", "tunerise TNR de991f1e-33dc-4570-86d9-5a0a8a47a8f5 ios", "digitized/Concerning NING fd6cecd8-8494-41bb-9d42-63dac0ae1a8d"
].map((row) => { const r = row.split(" "); return [r[0]!.includes("/") ? r[0]! : `shyamsivakumar/${r[0]!}`, { key: r[1]!, projectId: `mcp:${r[2]!}`, ...(r.length > 3 ? { platform: "ios" } : {}) }] }))

export interface LaunchRequest {
  readonly attempt: string; readonly tool: string; readonly kind: string; readonly task_type: string | null; readonly model_selection: ModelSelection | null
  readonly workspace: string; readonly workspace_reason: string; readonly workspace_strategy: UnknownRecord | null; readonly brief: string; readonly title: string
  readonly project_id: string | null; readonly repo: string | null; readonly ticket: number | null; readonly pr: number | null; readonly head: string | null
  readonly thread_id: string | null; readonly runtime_mode: string
}
export interface Plan { readonly requests: ReadonlyArray<LaunchRequest>; readonly attempts: ReadonlyArray<UnknownRecord>; readonly skipped: ReadonlyArray<UnknownRecord>; readonly unknown: ReadonlyArray<UnknownRecord> }

const gs = (m: UnknownRecord, ...keys: ReadonlyArray<string>): string | null => firstStr([m], keys) ?? keys.map((k) => asNonEmptyString(m[k])).find((v) => v !== null) ?? null
const copySel = (sel: UnknownRecord): ModelSelection => Array.isArray(sel.options) ? { instanceId: String(sel.instanceId), model: String(sel.model), options: sel.options.map((o) => (isRecord(o) ? { ...o } : (o as UnknownRecord))) } : { instanceId: String(sel.instanceId), model: String(sel.model) }

export function identity(sel: unknown): string {
  if (!isRecord(sel)) return ""; const inst = asNonEmptyString(sel.instanceId), mod = asNonEmptyString(sel.model); return inst && mod ? `${inst}:${lastPart(mod, "/")}` : ""
}
export function modelShapeOk(sel: unknown): boolean {
  if (!isRecord(sel)) return false; const inst = asNonEmptyString(sel.instanceId), m = asNonEmptyString(sel.model)
  return Boolean(inst && m && inst === inst.trim() && m === m.trim() && m.split("/").every((p) => p.length > 0 && p === p.trim()) && (inst === "router" || !m.startsWith("task/")))
}
export function isRetired(sel: unknown): boolean {
  let inst = "", m = ""
  if (isRecord(sel)) { inst = String(sel.instanceId ?? "").toLowerCase(); m = String(sel.model ?? "").toLowerCase() }
  else if (typeof sel === "string") { const [a, , b] = partition1(sel.toLowerCase(), ":"); inst = a; m = b }
  if (inst === "morph" || m.startsWith("morph/") || m.startsWith("morph-")) return true
  return isRecord(sel) && (m.includes("/morph-") || ((inst === "router" || inst === "pi") && m.startsWith("task/") && TASK_TYPES.has(m.slice(5)) && m.slice(5) !== "review" && m.slice(5) !== "panel"))
}
export function vendorOf(model: unknown, models: Readonly<Record<string, unknown>> = DEFAULT_MODELS): string | null {
  const wantId = isRecord(model) ? identity(model) : "", low = (asNonEmptyString(isRecord(model) ? model.model : model) ?? "").trim().toLowerCase()
  if (low.startsWith("cursor:") || low.startsWith("cursor/")) return "cursor"
  const name = partition1(lastPart(low, "/"), ":")[0]
  for (const grp of Object.values(models)) if (Array.isArray(grp) || isSeq(grp)) for (const e of grp as Iterable<unknown>) {
    if (!isRecord(e) || !isRecord(e.selection)) continue
    const sel = e.selection, modLeaf = lastPart(String(sel.model ?? ""), "/").toLowerCase()
    if ((wantId && identity(sel) === wantId) || (name && modLeaf === name)) return asNonEmptyString(e.vendor)
  }
  return name ? (VENDORS.find(([p]) => name.startsWith(p))?.[1] ?? null) : null
}
export function supportsAmp(sel: unknown): boolean {
  if (!modelShapeOk(sel) || !isRecord(sel)) return false
  let m = String(sel.model); if (m.startsWith("antigravity-acp/")) m = m.slice(16)
  if (!m.includes("/")) { const p = partition1(m, "-")[0]; m = p in AMP_PREFIXES ? `${AMP_PREFIXES[p]}/${m}` : "" }
  return (m.startsWith("openai/") || m.startsWith("anthropic/") || m.startsWith("google-vertex/") || m.startsWith("xai/")) && !AMP_UNSUPPORTED.has(m)
}

interface ParsedReq { kind?: string; repo?: string; ticket?: number; pr?: number; head?: string | null; suffix?: string | null; attempt_num?: number }
function parseReq(cid: string): ParsedReq {
  const p = ids.parseActivityId(cid); if (!p) return {}
  if (p.raw_kind === "ticket" || (p.kind === "build" && p.head === null)) return { kind: "build", repo: p.repo, ticket: p.number, attempt_num: p.attempt }
  if (["gate", "fix", "review", "prereview", "prereview-fix", "vote", "check"].includes(p.raw_kind)) return { kind: p.kind, repo: p.repo, pr: p.number, head: p.raw_head ?? p.head, suffix: p.canonical ? `a${p.attempt}` : p.suffix, attempt_num: p.attempt }
  return {}
}
function failTargetKey(att: string): string {
  const p = ids.parseActivityId(att); if (!p || (!p.canonical && p.raw_kind !== "ticket")) return att
  return p.raw_kind === "ticket" || (p.kind === "build" && p.head === null) ? `ticket:${p.repo}#${p.number}` : `${p.kind}:${p.repo}#${p.number}:${p.head ?? "-"}`
}
function reviewModelKey(att: string): string {
  const p = ids.parseActivityId(att)
  return p && REVIEW_KINDS.has(p.kind) ? `${p.kind}:${p.repo}#${p.number}:${p.head ?? "-"}` : REVIEW_PREFIXES.some((pfx) => att.startsWith(pfx)) ? att.split(":").slice(0, 3).join(":") : att
}
function shapeError(raw: unknown): readonly [string | null, UnknownRecord, string | null] {
  if (!isRecord(raw)) return [null, {}, "not_a_mapping"]
  const ev = asNonEmptyString(raw.event), data = raw.data, it = raw.item
  if (ev === null) return [null, {}, "missing_event"]
  if (data != null && !isRecord(data)) return [ev, {}, "bad_data"]
  if (it != null && typeof it !== "string" && !(typeof it === "number" && Number.isInteger(it))) return [ev, {}, "bad_item"]
  const d: UnknownRecord = isRecord(data) ? data : {}
  if (!KNOWN_EVENTS.has(ev)) return [ev, d, DOMAIN_TOKENS.some((t) => ev.includes(t)) ? "unknown_launch_event" : null]
  if ((ev === "attempt_started" || ev === "activity_started") && !asNonEmptyString(raw.attempt)) return [ev, d, "bad_attempt_started"]
  if ((ev === "attempt_ended" || ev === "activity_ended") && !asNonEmptyString(raw.attempt) && asInt(raw.attempt) === null) return [ev, d, "bad_attempt_ended"]
  if (PROVIDER_EVENTS.has(ev) && !asNonEmptyString(d.provider) && !asNonEmptyString(raw.provider)) return [ev, d, "bad_provider_event"]
  if (ev === "route_observed" && (!asNonEmptyString(d.provider) || typeof d.success !== "boolean")) return [ev, d, "bad_route_observed"]
  if (ev === "placement" && d.where != null && d.where !== "local" && d.where !== "amp" && d.where !== "remote") return [ev, d, "bad_placement_payload"]
  if (ev === "slots" && (["live", "cap"] as const).some((k) => d[k] != null && !(typeof d[k] === "number" && Number.isInteger(d[k])))) return [ev, d, "bad_slots_payload"]
  return [ev, d, null]
}

interface OpenAttempt { attempt: string; item: unknown; thread: string | null; kind: string; repo: string | null; pr: number | null; head: string | null; model: string | null; provider: string | null; workspace: string; started: number }
interface FoldedState {
  cfg: UnknownRecord; rawEvents: Array<unknown>; models: Readonly<Record<string, unknown>>; repos: Readonly<Record<string, unknown>>
  localRepos: ReadonlySet<string>; liveLocal: unknown; openAttempts: Map<string, OpenAttempt>; earlyEnds: Map<string, Set<string>>
  receipts: Map<string, string>; failedTries: Map<string, number>; droppedKeys: Set<string>; failedModels: Map<string, Set<string>>
  orbCooled: boolean; capacity: Map<string, number>; activeCounts: Map<string, number>; prBuilders: Map<string, Set<string>>
  prBuilderSel: Map<string, ModelSelection>; headAuthors: Map<string, Set<string>>; reconciled: Array<UnknownRecord>; unknown: Array<UnknownRecord>; blocked: Set<string>
}

function foldState(state: unknown): FoldedState {
  const cfg: UnknownRecord = isRecord(state) ? state : {}, rawIn = isRecord(state) ? (hasOwn(state, "events") ? state.events : []) : state
  const unk: Array<UnknownRecord> = [], rawEvents = Array.isArray(rawIn) || isSeq(rawIn) ? Array.from(rawIn as Iterable<unknown>) : []
  if (!Array.isArray(rawIn) && !isSeq(rawIn)) unk.push({ index: -1, event: null, reason: isRecord(state) ? "bad_events" : "bad_state" })
  const overflow = asNonEmptyString(cfg.overflow_provider) ?? "amp"
  let maxTs = 0.0, orbResetAt = 0.0
  const openAtt = new Map<string, OpenAttempt>(), termSig = new Map<string, { outcome: string; thread: string | null; ts: number | null }>(), prBuilderSel = new Map<string, ModelSelection>()
  const itemAtt = new Map<unknown, string>(), thrAtt = new Map<string, string>(), receipts = new Map<string, string>(), blockedExp = new Map<string, number>()
  const capacity = new Map<string, number>(), droppedKeys = new Set<string>(), failedTries = new Map<string, number>(), failedAtts = new Set<string>()
  const failedModels = new Map<string, Set<string>>(), prBuilders = new Map<string, Set<string>>(), headAuthors = new Map<string, Set<string>>(), earlyEnds = new Map<string, Set<string>>()
  const addSet = <K, V>(m: Map<K, Set<V>>, k: K, v: V) => { const s = m.get(k) ?? new Set<V>(); s.add(v); m.set(k, s) }
  const noteAuthor = (er: string | null, ep: number | null, eh: string | null, ek: string | null, mod: string | null, prov: string | null = null) => {
    if (!er || ep === null || !mod) return
    if (ek === "build") { addSet(prBuilders, `${er}#${ep}`, mod); if (prov) prBuilderSel.set(`${er}#${ep}`, { instanceId: prov, model: mod }) }
    if (eh && (ek === "build" || ek === "fix" || ek === "continue")) addSet(headAuthors, `${er}#${ep}#${eh}`, mod)
  }

  for (let idx = 0; idx < rawEvents.length; idx += 1) {
    const raw = rawEvents[idx], [ev, d, err] = shapeError(raw)
    if (err !== null || ev === null) { unk.push({ index: idx, event: ev, reason: err }); continue }
    const rec = raw as UnknownRecord, ts = asFinite(rec.ts); if (ts !== null && ts > maxTs) maxTs = ts
    if (!STATE_EVENTS.has(ev)) continue
    const attS = asNonEmptyString(rec.attempt), item = rec.item, thr = asNonEmptyString(rec.thread), kind = asNonEmptyString(rec.kind), repo = asNonEmptyString(rec.repo), pr = asInt(rec.pr), head = asNonEmptyString(rec.head), model = asNonEmptyString(rec.model), req = asNonEmptyString(d.request)
    const eaReq = attS ?? req ?? (item != null ? itemAtt.get(item) ?? null : null)
    if ((ev === "attempt_started" || ev === "activity_started") && attS) {
      const p = parseReq(attS), er = repo ?? p.repo ?? null, ep = pr ?? p.pr ?? null, eh = head ?? p.head ?? null, ek = kind ?? p.kind ?? "build", prov = asNonEmptyString(d.provider)
      const ex = openAtt.get(attS)
      if (!ex) openAtt.set(attS, { attempt: attS, item: item ?? null, thread: thr, kind: ek, repo: er, pr: ep, head: eh, model, provider: prov, workspace: asNonEmptyString(d.workspace) ?? "local", started: asFinite(d.started) ?? ts ?? 0.0 })
      else if (thr && !ex.thread) ex.thread = thr
      if (item != null) itemAtt.set(item, attS); if (thr) thrAtt.set(thr, attS); noteAuthor(er, ep, eh, ek, model, prov)
    } else if (ev === "launched") {
      if (eaReq && thr) {
        receipts.set(eaReq, thr); thrAtt.set(thr, eaReq)
        const oa = openAtt.get(eaReq); if (oa) { oa.thread = thr; if (thr.startsWith("runner:") || thr.startsWith("T-")) oa.workspace = "amp" }
      }
      const p = eaReq && !(repo && pr !== null) ? parseReq(eaReq) : {}
      noteAuthor(repo ?? p.repo ?? null, pr ?? p.pr ?? null, head ?? p.head ?? null, kind, model)
    } else if (ev === "attempt_ended" || ev === "activity_ended") {
      const attN = asInt(rec.attempt), tNum = asInt(rec.ticket)
      const ea = attS ?? (attN !== null && repo && tNum !== null ? `ticket:${repo}#${tNum}:a${attN}` : null) ?? (item != null ? itemAtt.get(item) : undefined) ?? (thr ? thrAtt.get(thr) : undefined) ?? null
      if (ea) {
        openAtt.delete(ea); termSig.delete(ea)
        const outS = String(d.outcome ?? d.status ?? "").trim().toLowerCase()
        if (ev === "activity_ended" && ids.RETRYABLE_OUTCOMES.has(outS) && !failedAtts.has(ea)) { failedAtts.add(ea); const fk = failTargetKey(ea); failedTries.set(fk, (failedTries.get(fk) ?? 0) + 1) }
      }
    } else if (ev === "run_early_end" && thr) {
      addSet(earlyEnds, thr, asNonEmptyString(d.run) ?? asNonEmptyString(d.key) ?? `idx:${idx}`)
    } else if (ev === "run_reaped") {
      const ea = asNonEmptyString(d.run_id) ?? attS ?? (item != null ? itemAtt.get(item) : undefined) ?? (thr ? thrAtt.get(thr) : undefined) ?? null
      if (ea) { openAtt.delete(ea); termSig.delete(ea) }
    } else if (ev === "job_ended" || ev === "thread_ended" || ev === "dropped") {
      const ea = attS ?? asNonEmptyString(d.job_id) ?? eaReq ?? thrAtt.get(thr ?? "") ?? null
      if (ev === "dropped" && ea) droppedKeys.add(ea)
      if (ea && openAtt.has(ea)) {
        const oa = openAtt.get(ea)!, o = gs(d, "outcome", "status") ?? (ev === "dropped" ? "dropped" : "completed")
        termSig.set(ea, { outcome: o === "finished" || o === "done" ? "completed" : o, thread: thr ?? oa.thread, ts })
      }
    } else if (ev === "launch_failed" && eaReq) {
      const tkey = failTargetKey(eaReq); failedAtts.add(eaReq); failedTries.set(tkey, Math.max((failedTries.get(tkey) ?? 0) + 1, asInt(d.tries) ?? 1))
      if (model) { const rp = openAtt.get(eaReq)?.provider, lf = lastPart(model, "/"); addSet(failedModels, reviewModelKey(eaReq), rp ? `${rp}:${lf}` : model) }
      if (openAtt.has(eaReq) && !openAtt.get(eaReq)!.thread) termSig.set(eaReq, { outcome: "failed", thread: null, ts })
    } else if (PROVIDER_EVENTS.has(ev) || ev === "limit_learned") {
      const prov = asNonEmptyString(d.provider) ?? asNonEmptyString(rec.provider); if (!prov || isRetired(prov)) continue
      if (ev === "provider_unblocked") { blockedExp.delete(prov); continue }
      let exp = asFinite(d.reset_at) ?? asFinite(d.expires_at)
      if (exp === null) { const secs = asFinite(d.seconds); exp = ev === "provider_probe_failed" ? Infinity : ev === "provider_exhausted" ? (ts ?? 0.0) + 86400.0 : secs !== null && secs > 0 ? (ts ?? 0.0) + secs : Infinity }
      blockedExp.set(prov, Math.max(blockedExp.get(prov) ?? 0.0, exp))
      if (ev === "provider_exhausted" && prov === overflow) orbResetAt = Math.max(orbResetAt, exp)
    } else if (ev === "route_observed") {
      const prov = asNonEmptyString(d.provider), dem = asFinite(d.demand)
      if (prov && dem !== null && dem > 0) { const prev = capacity.get(prov) ?? dem; capacity.set(prov, d.success ? Math.max(prev, dem) : Math.max(1.0, Math.min(prev, dem - 1.0))) }
    }
  }

  const now = asFinite(cfg.now) ?? maxTs, reconciled: Array<UnknownRecord> = []
  for (const [ak, sig] of termSig.entries()) {
    const rec = openAtt.get(ak); if (!rec) continue; openAtt.delete(ak)
    reconciled.push({ event: "attempt_ended", actor: "launch", attempt: ak, item: rec.item, thread: sig.thread, repo: rec.repo, pr: rec.pr, head: rec.head, data: { outcome: sig.outcome, seconds: round3(typeof sig.ts === "number" && rec.started ? Math.max(0.0, sig.ts - rec.started) : 0.0) } })
  }
  const ac = new Map<string, number>()
  if (isRecord(cfg.active_counts)) for (const [k, v] of Object.entries(cfg.active_counts)) { const c = asInt(v); if (c !== null) ac.set(k, c) }
  for (const r of openAtt.values()) if (r.provider && r.model) { const k = `${r.provider}:${lastPart(r.model, "/")}`; ac.set(k, (ac.get(k) ?? 0) + 1) }
  const blocked = new Set<string>()
  for (const [p, exp] of blockedExp.entries()) if (exp > now) blocked.add(p)
  if (Array.isArray(cfg.blocked) || isSeq(cfg.blocked)) for (const x of cfg.blocked as Iterable<unknown>) if (typeof x === "string" && x && !isRetired(x)) blocked.add(x)
  const localRepos = Array.isArray(cfg.local_repos) || isSeq(cfg.local_repos) ? new Set(Array.from(cfg.local_repos as Iterable<unknown>, (x) => lastPart(String(x).toLowerCase().replace(/\/+$/, ""), "/"))) : LOCAL_REPOS
  let openLocalCount = 0; for (const r of openAtt.values()) if (r.workspace !== "amp") openLocalCount += 1
  return {
    cfg, rawEvents, models: isRecord(cfg.models) ? cfg.models : DEFAULT_MODELS, repos: isRecord(cfg.repos) ? cfg.repos : DEFAULT_REPOS, localRepos,
    liveLocal: hasOwn(cfg, "live_local") ? cfg.live_local : openLocalCount, openAttempts: openAtt, earlyEnds, receipts, failedTries, droppedKeys, failedModels,
    orbCooled: orbResetAt > now, capacity, activeCounts: ac, prBuilders, prBuilderSel, headAuthors, reconciled, unknown: unk, blocked
  }
}

function repoMeta(repo: string | null, pid: string | null, repos: Readonly<Record<string, unknown>>): readonly [string | null, UnknownRecord] {
  if (repo && isRecord(repos[repo])) return [repo, repos[repo] as UnknownRecord]
  const low = repo ? repo.toLowerCase() : ""
  for (const [n, r] of Object.entries(repos)) if (isRecord(r)) {
    const nl = n.toLowerCase(); if ((low && (low === nl || low === lastPart(nl, "/"))) || (pid && r.projectId === pid)) return [n, r]
  }
  return [repo, {}]
}
function placeWorkspace(repo: string | null, repoCfg: UnknownRecord, scratch: boolean, st: FoldedState): readonly [string | null, string] {
  const cfg = st.cfg
  if (scratch) return ["local", "scratch"]
  if (repoCfg.platform === "ios") return cfg.m1_available !== false ? ["amp", "iOS requires the M1 runner"] : [null, "ios_runner_unavailable"]
  const name = lastPart((repo ?? "").toLowerCase().replace(/\/+$/, ""), "/")
  if (name && st.localRepos.has(name)) return ["local", "local repository"]
  const slots = hasOwn(cfg, "local_slots") ? cfg.local_slots : DEFAULT_LOCAL_SLOTS, load = asFinite(cfg.load), live = st.liveLocal
  if (asInt(slots) === null || load === null || load < 0 || typeof live !== "number" || !Number.isInteger(live) || live < 0) {
    return ["local", asInt(slots) === null ? "slots unread" : load === null || load < 0 ? "load unread" : "live unread"]
  }
  const limit = 0.75 * (asInt(cfg.cpus) ?? DEFAULT_CPUS)
  if (live < (slots as number) && load < limit) return ["local", `${live}/${slots} slots, load ${load.toFixed(1)}`]
  if (st.orbCooled) return ["local", "learned provider pressure"]
  return ["amp", load >= limit ? `load ${load.toFixed(1)}` : `${live}/${slots} slots, load ${load.toFixed(1)}`]
}
const isBlk = (sel: UnknownRecord, blocked: ReadonlySet<string>, models: Readonly<Record<string, unknown>>): boolean =>
  [identity(sel), asNonEmptyString(sel.instanceId), vendorOf(sel, models)].some((k) => Boolean(k) && blocked.has(k!))

function pickFromEntries(entries: unknown, o: { taskType: string; pref: string | null; blocked: ReadonlySet<string>; requireAmp: boolean; cap: Map<string, number>; ac: Map<string, number>; exV?: ReadonlySet<string>; noOapi?: boolean }): ModelSelection | null {
  if (!Array.isArray(entries) && !isSeq(entries)) return null
  const exV = o.exV ?? new Set<string>()
  let bestKey: readonly [number, number, number] | null = null, bestSel: UnknownRecord | null = null, idx = -1
  for (const e of entries as Iterable<unknown>) {
    idx += 1; if (!isRecord(e) || !isRecord(e.selection)) continue
    const sel = e.selection, eid = asNonEmptyString(e.id), vendor = asNonEmptyString(e.vendor), prov = asNonEmptyString(sel.instanceId), only = e.only
    if ((o.noOapi && prov === "openai-api") || (eid !== o.pref && Array.isArray(only) && only.length > 0 && !only.includes(o.taskType)) || (vendor && exV.has(vendor)) || [identity(sel), prov, vendor].some((k) => Boolean(k) && o.blocked.has(k!)) || (o.requireAmp && !supportsAmp(sel))) continue
    const pstr = String(sel.instanceId), tier = eid === o.pref ? 0 : Array.isArray(e.leads) && e.leads.includes(o.taskType) ? 1 : 2, capV = o.cap.get(pstr)
    let activeSum = 0; for (const [k, c] of o.ac.entries()) if (partition1(k, ":")[0] === pstr) activeSum += c
    const key: readonly [number, number, number] = [tier, capV !== undefined && activeSum >= capV ? 1 : 0, idx]
    if (!bestKey || key[0] < bestKey[0] || (key[0] === bestKey[0] && (key[1] < bestKey[1] || (key[1] === bestKey[1] && key[2] < bestKey[2])))) { bestKey = key; bestSel = sel }
  }
  return bestSel ? copySel(bestSel) : null
}

function selectModel(w: UnknownRecord, kind: string, taskType: string, repo: string | null, pr: number | null, head: string | null, attempt: string, requireAmp: boolean, st: FoldedState): readonly [ModelSelection | null, string | null] {
  const models = st.models, listName = taskType === "review" || taskType === "fix" || taskType === "panel" ? taskType : "build", entries = models[listName] ?? [], afterRefusal = Boolean(w.afterRefusal || w.after_refusal)
  const blocked = new Set<string>(st.blocked)
  if (Array.isArray(w.refused) || isSeq(w.refused)) for (const x of (w.refused ?? []) as Iterable<unknown>) if (typeof x === "string" && x) blocked.add(x)
  if (kind && REVIEW_KINDS.has(kind)) for (const m of st.failedModels.get(reviewModelKey(attempt)) ?? []) blocked.add(m)
  const flatBm: Array<unknown> = []
  for (const k of ["builder_models", "builderModels"] as const) if (Array.isArray(w[k]) || isSeq(w[k])) for (const m of w[k] as Iterable<unknown>) flatBm.push(m)
  if (asNonEmptyString(w.builder_model)) flatBm.push(asNonEmptyString(w.builder_model))
  if (repo && pr !== null) { for (const m of st.prBuilders.get(`${repo}#${pr}`) ?? []) flatBm.push(m); if (head) for (const m of st.headAuthors.get(`${repo}#${pr}#${head}`) ?? []) flatBm.push(m) }
  const bVendors = new Set<string>(); for (const m of flatBm) { const v = vendorOf(m, models); if (v) bVendors.add(v) }
  const entryArr = Array.isArray(entries) || isSeq(entries) ? Array.from(entries as Iterable<unknown>) : []

  const expSel = hasOwn(w, "modelSelection") ? w.modelSelection : w.model_selection
  if (expSel != null && !(taskType !== "panel" && modelShapeOk(expSel) && isRetired(expSel))) {
    if (!modelShapeOk(expSel) || (taskType === "panel" && !entryArr.some((e) => isRecord(e) && identity(e.selection) === identity(expSel)))) return [null, "bad_model_selection"]
    const expRec = expSel as UnknownRecord; if (listName === "build" && expRec.instanceId === "openai-api") return [null, "openai_api_build_forbidden"]
    const expV = vendorOf(expRec, models); if (REVIEW_KINDS.has(kind) && expV && bVendors.has(expV)) return [null, "same_vendor_reviewer"]
    const blk = isBlk(expRec, blocked, models), unsup = requireAmp && !supportsAmp(expRec)
    if (!blk && !unsup) return [copySel(expRec), null]
    if (!afterRefusal) return [null, blk ? "model_blocked" : "model_unsupported_on_amp"]
  }
  if (taskType === "panel") return [null, "panel_requires_model"]
  let pref = gs(w, "preferred", "builder", "model")
  if (pref && !entryArr.some((e) => isRecord(e) && e.id === pref)) {
    const pl = lastPart(pref, "/"); pref = entryArr.filter((e): e is UnknownRecord => isRecord(e) && isRecord(e.selection)).find((e) => lastPart(String((e.selection as UnknownRecord).model ?? ""), "/") === pl)?.id?.toString() ?? null
  }
  let picked: ModelSelection | null = null
  if (REVIEW_KINDS.has(kind)) {
    const ex = new Set<string>(); if (Array.isArray(w.exclude_vendors) || isSeq(w.exclude_vendors)) for (const v of (w.exclude_vendors ?? []) as Iterable<unknown>) if (typeof v === "string" && v) ex.add(v)
    picked = pickFromEntries(entries, { taskType: "review", pref, blocked, requireAmp, cap: st.capacity, ac: st.activeCounts, exV: new Set([...bVendors, ...ex]) })
    if (!picked && ex.size > 0) picked = pickFromEntries(entries, { taskType: "review", pref, blocked, requireAmp, cap: st.capacity, ac: st.activeCounts, exV: bVendors })
  } else if (taskType === "fix" && !pref && !afterRefusal && repo && pr !== null) {
    const reused = st.prBuilderSel.get(`${repo}#${pr}`)
    picked = reused && modelShapeOk(reused) && !isRetired(reused) && !isBlk(reused as unknown as UnknownRecord, blocked, models) && (!requireAmp || supportsAmp(reused))
      ? copySel(reused as unknown as UnknownRecord)
      : pickFromEntries(entries, { taskType, pref, blocked, requireAmp, cap: st.capacity, ac: st.activeCounts, noOapi: false })
  } else picked = pickFromEntries(entries, { taskType, pref, blocked, requireAmp, cap: st.capacity, ac: st.activeCounts, noOapi: listName === "build" })
  return picked ? [picked, null] : [null, "all_models_blocked"]
}

const ALLOWED_GATE_WS_KEYS = new Set(["type", "baseRef", "startFromOrigin"])
function wsStrategy(w: UnknownRecord, kind: string, head: string | null, base: string, baseSha: string | null, scratch: boolean): readonly [UnknownRecord | null, string | null] {
  const rawWs = hasOwn(w, "workspaceStrategy") ? w.workspaceStrategy : w.workspace_strategy
  let ws: UnknownRecord | null = typeof rawWs === "string" ? { type: rawWs } : isRecord(rawWs) ? { ...rawWs } : null
  if (rawWs != null && !ws) return [null, "bad_workspace_strategy"]
  if (REVIEW_KINDS.has(kind)) {
    if (gs(w, "threadId", "thread_id")) return [null, "gate_requires_new_thread"]
    const tSha = baseSha && SHA_RE.test(baseSha) ? baseSha : null
    if (!BASE_REF_RE.test(base) || base.startsWith("refs/pull/") || (baseSha !== null && !tSha)) return [null, "gate_requires_worktree"]
    const allowed = new Set([`origin/${base}`]); if (tSha) allowed.add(tSha)
    if (head && (allowed.has(head) || baseSha === head)) return [null, "gate_workspace_on_head"]
    ws = ws ?? { type: "worktree", baseRef: tSha ?? `origin/${base}`, startFromOrigin: true }
    const ref = asNonEmptyString(ws.baseRef)
    if (ws.type !== "worktree" || ws.startFromOrigin !== true || !ref || !Object.keys(ws).every((k) => ALLOWED_GATE_WS_KEYS.has(k))) return [null, "gate_requires_worktree"]
    if ((head && ref === head) || ref.startsWith("refs/pull/")) return [null, "gate_workspace_on_head"]
    return allowed.has(ref) && (!tSha || ref === tSha) ? [ws, null] : [null, "gate_requires_worktree"]
  }
  if (scratch || !ws) return [scratch ? null : { type: "worktree", baseRef: base ? `origin/${base}` : DEFAULT_BASE_REF, startFromOrigin: true }, null]
  return ws.type === "worktree" && !asNonEmptyString(ws.baseRef) ? [{ ...ws, baseRef: DEFAULT_BASE_REF, startFromOrigin: ws.startFromOrigin ?? true }, null] : [ws, null]
}

const OK_OUTCOMES = new Set(["ok", "completed", "finished"])
function attemptId(rawEvents: ReadonlyArray<unknown>, w: UnknownRecord, kind: string, repo: string | null, ticket: number | null, pr: number | null, head: string | null, st: FoldedState, oi: number): string {
  const rawReq = gs(w, "clientRequestId", "request", "attempt"); if (rawReq) return rawReq
  const retry = Boolean(w.retry), explicit = asInt(w.attempt_num) ?? asInt(w.attempt)
  if (repo && pr !== null && head && (REVIEW_KINDS.has(kind) || kind === "fix" || kind === "check")) {
    const ek = ["prereview", "vote", "fix", "check"].includes(kind) ? kind : "gate"
    if (explicit !== null) return ids.formatActivityId(ek, repo, pr, head, explicit)
    const info = ids.inspectAttempts(rawEvents, ek, repo, pr, head)
    return !retry && info.latest_outcome && OK_OUTCOMES.has(info.latest_outcome) && info.latest_id && st.receipts.has(info.latest_id) ? String(info.latest_id) : ids.formatActivityId(ek, repo, pr, head, info.next_attempt)
  }
  if (repo && ticket !== null) {
    if (explicit !== null) return `ticket:${repo}#${ticket}:a${explicit}`
    const info = ids.inspectAttempts(rawEvents, "build", repo, ticket, null)
    return !retry && info.latest_outcome && OK_OUTCOMES.has(info.latest_outcome) && info.latest_id && st.receipts.has(info.latest_id) ? String(info.latest_id) : `ticket:${repo}#${ticket}:a${info.next_attempt}`
  }
  return `launch:${kind}:${w.item != null ? String(w.item) : String(oi)}`
}

export function plan(state: unknown, want: unknown): Plan {
  const st = foldState(state), cfg = st.cfg, attempts: Array<UnknownRecord> = [...st.reconciled], requests: Array<LaunchRequest> = [], skipped: Array<UnknownRecord> = []
  let items: Array<unknown>
  if (want == null) items = []
  else if (isRecord(want)) items = [want]
  else if (Array.isArray(want) || isSeq(want)) items = Array.from(want as Iterable<unknown>)
  else return { requests: [], attempts, skipped: [{ want_index: 0, attempt: null, reason: "bad_want" }], unknown: st.unknown }

  const stopped = Boolean(cfg.stopped || cfg.kill_switch), cap = asInt(cfg.cap) ?? DEFAULT_CAP, rr = asInt(cfg.review_reserve, 0) ?? 0
  const buildLim = Math.max(0, cap - rr), rm = asInt(cfg.review_max, 0), revLim = Math.min(rm ?? DEFAULT_REVIEW_MAX, cap), planned = new Set<string>()
  let liveTotal = st.openAttempts.size, liveReview = Array.from(st.openAttempts.values()).filter((r) => REVIEW_KINDS.has(r.kind) || REVIEW_PREFIXES.some((pfx) => r.attempt.startsWith(pfx))).length
  const skip = (oi: number, reason: string, att: string | null = null, extra: UnknownRecord = {}) => skipped.push({ want_index: oi, attempt: att, reason, ...extra })
  const indexed = items.map((w, oi) => ({ oi, w, prio: isRecord(w) && typeof w.priority === "number" && !Number.isNaN(w.priority) ? w.priority : 0.0 })).sort((a, b) => b.prio - a.prio || a.oi - b.oi)

  for (const { oi, w } of indexed) {
    if (stopped || !isRecord(w)) { skip(oi, stopped ? "dispatch_stopped" : "bad_want"); continue }
    const rawKind = asNonEmptyString(w.kind), rawReq = gs(w, "clientRequestId", "request", "attempt") ?? ""
    const tool = asNonEmptyString(w.tool) ?? (rawKind === "send" ? "t3_thread_send" : "t3_thread_launch")
    if (!DISPATCHABLE_TOOLS.has(tool)) { skip(oi, "undispatchable_tool"); continue }
    const p = rawReq ? parseReq(rawReq) : {}, pidIn = gs(w, "projectId", "project_id")
    const kind = rawKind === "prereview" && rawReq.startsWith("prereview:") ? "review" : rawKind ?? p.kind ?? (tool === "t3_thread_send" ? "send" : "build")
    const [repo, repoCfg] = repoMeta(asNonEmptyString(w.repo) ?? p.repo ?? null, pidIn, st.repos), projectId = pidIn ?? asNonEmptyString(repoCfg.projectId)
    const ticket = asInt(w.ticket) ?? asInt(w.issue) ?? p.ticket ?? null, pr = asInt(w.pr) ?? p.pr ?? null, head = asNonEmptyString(w.head) ?? p.head ?? null
    const base = asNonEmptyString(w.base) ?? "main", baseSha = gs(w, "base_sha", "baseSha"), retry = Boolean(w.retry), scratch = Boolean(w.scratch)
    const attempt = attemptId(st.rawEvents, w, kind, repo, ticket, pr, head, st, oi)
    const lclass = REVIEW_KINDS.has(kind) || REVIEW_PREFIXES.some((pfx) => attempt.startsWith(pfx)) ? "review" : "build"
    const failCnt = Math.max(st.failedTries.get(attempt) ?? 0, st.failedTries.get(failTargetKey(attempt)) ?? 0)
    const dupErr = planned.has(attempt) ? "duplicate_in_batch" : st.openAttempts.has(attempt) ? "already_active" : (st.droppedKeys.has(attempt) && !retry) || failCnt >= MAX_ATTEMPTS ? "max_attempts" : liveTotal >= cap ? "at_cap" : lclass === "review" && liveReview >= revLim ? "review_at_cap" : lclass === "build" && liveTotal - liveReview >= buildLim ? "build_at_cap" : null
    if (st.receipts.has(attempt) && !retry && (dupErr === null || dupErr === "max_attempts")) { skip(oi, "already_launched", attempt, { thread: st.receipts.get(attempt)! }); continue }
    if (dupErr) { skip(oi, dupErr, attempt); continue }
    const bKey = (["brief", "message", "prompt"] as const).find((k) => hasOwn(w, k)), brief = bKey && typeof w[bKey] === "string" ? (w[bKey] as string) : ""
    const title = asNonEmptyString(w.title) ?? attempt, rtMode = gs(w, "runtimeMode", "runtime_mode") ?? "full-access"
    if (!RUNTIME_MODES.has(rtMode)) { skip(oi, "bad_runtime_mode", attempt); continue }

    let tid: string | null = null, taskType: string | null = null, sel: ModelSelection | null = null, workspace = "local", wsReason = "", wsStrat: UnknownRecord | null = null, attData: UnknownRecord
    if (tool === "t3_thread_send") {
      tid = gs(w, "threadId", "thread_id")
      if (lclass === "review" || !tid) { skip(oi, lclass === "review" ? "gate_requires_new_thread" : "missing_thread_id", attempt); continue }
      if ((st.earlyEnds.get(tid)?.size ?? 0) >= EARLY_END_LOOP_CAP) { skip(oi, "early_end_loop", attempt, { thread: tid }); continue }
      wsReason = "existing thread"; attData = { provider: null, taskType: null, workspace: "local", tool }
    } else {
      taskType = gs(w, "taskType", "task_type") ?? (REVIEW_KINDS.has(kind) ? "review" : kind === "fix" || kind === "check" ? "fix" : kind === "panel" ? "panel" : "standard")
      if (!TASK_TYPES.has(taskType)) { skip(oi, "invalid_task_type", attempt); continue }
      const [wsS, wsErr] = wsStrategy(w, kind, head, base, baseSha, scratch), [wsLoc, wsRsn] = wsErr ? [null, wsErr] : placeWorkspace(repo, repoCfg, scratch, st)
      if (!wsLoc) { skip(oi, wsRsn, attempt); continue }
      wsStrat = wsS; workspace = wsLoc; wsReason = wsRsn
      const [pickedSel, modErr] = selectModel(w, kind, taskType, repo, pr, head, attempt, workspace === "amp", st)
      if (modErr || !pickedSel) { skip(oi, modErr ?? "all_models_blocked", attempt); continue }
      sel = pickedSel; attData = { provider: sel.instanceId, taskType, workspace, workspaceStrategy: wsStrat }
    }
    requests.push({ attempt, tool, kind, task_type: taskType, model_selection: sel, workspace, workspace_reason: wsReason, workspace_strategy: wsStrat, brief, title, project_id: projectId, repo, ticket, pr, head, thread_id: tid, runtime_mode: rtMode })
    attempts.push({ event: "attempt_started", actor: "launch", attempt, kind, repo, ticket, pr, head, model: sel ? sel.model : null, item: hasOwn(w, "item") ? (w.item ?? null) : null, thread: tid, data: attData })
    planned.add(attempt); liveTotal += 1; if (lclass === "review") liveReview += 1
    if (workspace === "local" && typeof st.liveLocal === "number" && Number.isInteger(st.liveLocal)) st.liveLocal += 1
    if (sel) { const ik = identity(sel); st.activeCounts.set(ik, (st.activeCounts.get(ik) ?? 0) + 1) }
  }
  return { requests, attempts, skipped, unknown: st.unknown }
}

export const planEffect = (state: unknown, want: unknown): Effect.Effect<Plan> => Effect.sync(() => plan(state, want))
