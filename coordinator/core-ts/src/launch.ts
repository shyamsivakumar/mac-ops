import { Effect } from "effect"
import { asNonEmptyString, isRecord, type UnknownRecord } from "./gate"
import * as ids from "./ids"
import { KNOWN_EVENTS } from "./journal_views"

export const DEFAULT_BASE_REF = "origin/main"
export const DEFAULT_CAP = 999
export const DEFAULT_REVIEW_MAX = 999
export const DEFAULT_LOCAL_SLOTS = 4
export const DEFAULT_CPUS = 14
export const MAX_ATTEMPTS = 3
export const EARLY_END_LOOP_CAP = 2

export const BUILD_TASK_TYPES: ReadonlySet<string> = new Set([
  "standard",
  "risky",
  "design",
  "large",
  "ui",
  "research",
  "rca",
  "chore",
  "worker",
  "quick",
  "hard"
])

export const TASK_TYPES: ReadonlySet<string> = new Set([
  ...BUILD_TASK_TYPES,
  "fix",
  "review",
  "panel"
])

export const REVIEW_KINDS: ReadonlySet<string> = new Set([
  "gate",
  "review",
  "prereview",
  "vote"
])

export const REVIEW_PREFIXES = ["gate:", "prereview:", "review:", "vote:"] as const

export const DISPATCHABLE_TOOLS: ReadonlySet<string> = new Set([
  "t3_thread_launch",
  "t3_thread_send"
])

export const RUNTIME_MODES: ReadonlySet<string> = new Set([
  "approval-required",
  "auto-accept-edits",
  "auto",
  "full-access"
])

export const LOCAL_REPOS: ReadonlySet<string> = new Set([
  "cinejar",
  "catalouge",
  "openscan",
  "recoup",
  "tunerise",
  "mac-ops"
])

export const AMP_UNSUPPORTED: ReadonlySet<string> = new Set([
  "openai/gpt-6.1-terra",
  "openai/gpt-6.2-terra",
  "google-vertex/gemini-4-carbon"
])

const AMP_PREFIXES: Readonly<Record<string, string>> = {
  gpt: "openai",
  claude: "anthropic",
  gemini: "google-vertex",
  grok: "xai"
}

const DOMAIN_TOKENS = [
  "launch",
  "attempt",
  "enqueue",
  "dispatch",
  "placement",
  "provider_",
  "slots"
] as const

const VENDORS: ReadonlyArray<readonly [string, string]> = [
  ["claude", "anthropic"],
  ["gpt", "openai"],
  ["o3", "openai"],
  ["o4", "openai"],
  ["kimi", "moonshot"],
  ["gemini", "google"],
  ["grok", "xai"],
  ["deepseek", "deepseek"],
  ["glm", "zai"],
  ["qwen", "qwen"],
  ["minimax", "minimax"],
  ["cursor", "cursor"]
]

const PROVIDER_EVENTS: ReadonlySet<string> = new Set([
  "provider_blocked",
  "provider_exhausted",
  "provider_rate_limited",
  "provider_probe_failed",
  "provider_unblocked"
])

const STATE_EVENTS: ReadonlySet<string> = new Set([
  ...PROVIDER_EVENTS,
  "attempt_started",
  "launched",
  "attempt_ended",
  "job_ended",
  "thread_ended",
  "dropped",
  "launch_failed",
  "limit_learned",
  "route_observed",
  "run_early_end",
  "run_reaped",
  "activity_scheduled",
  "activity_started",
  "activity_ended"
])

const SHA_RE = /^[0-9a-f]{40}$/
const BASE_REF_RE = /^[A-Za-z0-9._/-]+$/

const SOL_OPT: ReadonlyArray<UnknownRecord> = [{ id: "reasoningEffort", value: "max" }]
const LIGHT = ["quick", "chore", "standard", "ui", "research"] as const
const HARD = ["rca", "risky", "design", "hard"] as const

export interface ModelSelection {
  readonly instanceId: string
  readonly model: string
  readonly options?: ReadonlyArray<UnknownRecord>
}

export interface ModelEntry {
  readonly id: string
  readonly selection: ModelSelection
  readonly vendor: string
  readonly leads?: ReadonlyArray<string>
  readonly only?: ReadonlyArray<string>
}

function buildModels(rows: ReadonlyArray<string>): ReadonlyArray<ModelEntry> {
  return rows.map((row) => {
    const r = row.split(/\s+/)
    const flags = r.slice(4)
    const sel: ModelSelection = flags.includes("M")
      ? { instanceId: r[1]!, model: r[2]!, options: SOL_OPT.map((o) => ({ ...o })) }
      : { instanceId: r[1]!, model: r[2]! }
    return {
      id: r[0]!,
      selection: sel,
      vendor: r[3]!,
      ...(flags.includes("L") ? { leads: [...HARD] } : {}),
      ...(flags.includes("l")
        ? { only: [...LIGHT] }
        : flags.includes("H")
          ? { only: [...HARD] }
          : {})
    }
  })
}

export const DEFAULT_MODELS: Readonly<Record<string, ReadonlyArray<ModelEntry>>> = {
  build: buildModels([
    "neon antigravity gemini-4-neon google L",
    "cursor cursor default cursor",
    "terra codex gpt-6.1-terra openai l",
    "sonnet claudeAgent claude-sonnet-5-5 anthropic l",
    "carbon antigravity gemini-4-carbon google l",
    "sol codex gpt-6.2-sol openai M L H",
    "opus claudeAgent claude-opus-5-5 anthropic L H"
  ]),
  fix: buildModels([
    "neon antigravity gemini-4-neon google",
    "sol-max codex gpt-6.2-sol openai M",
    "cursor cursor default cursor",
    "sonnet claudeAgent claude-sonnet-5-5 anthropic",
    "carbon antigravity gemini-4-carbon google"
  ]),
  review: buildModels([
    "astra-api openai-api openai/gpt-6.2-astra openai",
    "astra-sub codex gpt-6.2-astra openai",
    "opus-api anthropic-api anthropic/claude-opus-5-5 anthropic",
    "opus-sub claudeAgent claude-opus-5-5 anthropic",
    "neon antigravity gemini-4-neon google",
    "sol codex gpt-6.2-sol openai"
  ]),
  panel: buildModels([
    "fable claudeAgent claude-fable-5-2 anthropic",
    "astra codex gpt-6.2-astra openai",
    "grok cursor grok-4.7 xai",
    "sonnet claudeAgent claude-sonnet-5-5 anthropic"
  ])
}

export interface RepoEntry {
  readonly key: string
  readonly projectId: string
  readonly platform?: string
}

export const DEFAULT_REPOS: Readonly<Record<string, RepoEntry>> = (() => {
  const rows = [
    "strategy-replay-workbench SRW a187512a-ba4d-430a-826c-e305adc8f72e",
    "mac-ops MO a55b7217-1c6b-462c-806f-81c1b9604f33",
    "scrapers SCR 6c792995-7da6-49cf-88ac-53188fb1cfbd",
    "sams-llm-wiki LMW 53d72301-944e-470c-aced-9ecbca84bd8e",
    "scripture-scroll STS a064ca62-3006-4afd-af51-1061d21ab29b ios",
    "CineJar JAR 44f6ef91-82c0-4022-8f8a-ccccdbde2b67 ios",
    "fantasy-football-toolkit FFBT 81c77e25-64b1-48ee-a4ef-1b9ca2b50407",
    "openscan OPN 443142ae-f2b3-4c2e-8d12-8774042fd47c ios",
    "recoup RCP 7a64fb00-f498-43c2-a560-e792deb71715 ios",
    "catalouge CTL 5aa90db1-b09a-4637-903f-7057b9a4fea1 ios",
    "tunerise TNR de991f1e-33dc-4570-86d9-5a0a8a47a8f5 ios",
    "digitized/Concerning NING fd6cecd8-8494-41bb-9d42-63dac0ae1a8d"
  ]
  const out: Record<string, RepoEntry> = {}
  for (const row of rows) {
    const r = row.split(" ")
    const name = r[0]!.includes("/") ? r[0]! : `shyamsivakumar/${r[0]!}`
    out[name] = {
      key: r[1]!,
      projectId: `mcp:${r[2]!}`,
      ...(r.length > 3 ? { platform: "ios" } : {})
    }
  }
  return out
})()

export interface LaunchRequest {
  readonly attempt: string
  readonly tool: string
  readonly kind: string
  readonly task_type: string | null
  readonly model_selection: ModelSelection | null
  readonly workspace: string
  readonly workspace_reason: string
  readonly workspace_strategy: UnknownRecord | null
  readonly brief: string
  readonly title: string
  readonly project_id: string | null
  readonly repo: string | null
  readonly ticket: number | null
  readonly pr: number | null
  readonly head: string | null
  readonly thread_id: string | null
  readonly runtime_mode: string
}

export interface Plan {
  readonly requests: ReadonlyArray<LaunchRequest>
  readonly attempts: ReadonlyArray<UnknownRecord>
  readonly skipped: ReadonlyArray<UnknownRecord>
  readonly unknown: ReadonlyArray<UnknownRecord>
}

const isSeq = (v: unknown): v is Iterable<unknown> =>
  typeof v === "object" &&
  v !== null &&
  Symbol.iterator in v &&
  !(v instanceof Uint8Array) &&
  !isRecord(v)

const asInt = (v: unknown, lo = 1): number | null =>
  typeof v === "number" && Number.isInteger(v) && v >= lo ? v : null

const asFinite = (v: unknown): number | null =>
  typeof v === "number" && Number.isFinite(v) ? v : null

const gs = (m: UnknownRecord, ...keys: ReadonlyArray<string>): string | null => {
  for (const k of keys) {
    const v = asNonEmptyString(m[k])
    if (v !== null) return v
  }
  return null
}

const lastPart = (s: string, sep: string): string => {
  const idx = s.lastIndexOf(sep)
  return idx === -1 ? s : s.slice(idx + sep.length)
}

const partition1 = (s: string, sep: string): readonly [string, string, string] => {
  const idx = s.indexOf(sep)
  return idx === -1 ? [s, "", ""] : [s.slice(0, idx), sep, s.slice(idx + sep.length)]
}

const round3 = (n: number): number => Math.round(n * 1000) / 1000

const copySel = (sel: UnknownRecord): ModelSelection => {
  const opts = sel.options
  if (Array.isArray(opts)) {
    return {
      instanceId: String(sel.instanceId),
      model: String(sel.model),
      options: opts.map((o) => (isRecord(o) ? { ...o } : (o as UnknownRecord)))
    }
  }
  return {
    instanceId: String(sel.instanceId),
    model: String(sel.model)
  }
}

export function identity(sel: unknown): string {
  if (!isRecord(sel)) return ""
  const inst = asNonEmptyString(sel.instanceId)
  const mod = asNonEmptyString(sel.model)
  if (!inst || !mod) return ""
  const leaf = lastPart(mod, "/")
  return `${inst}:${leaf}`
}

export function modelShapeOk(sel: unknown): boolean {
  if (!isRecord(sel)) return false
  const inst = asNonEmptyString(sel.instanceId)
  const m = asNonEmptyString(sel.model)
  if (!inst || !m) return false
  if (inst !== inst.trim() || m !== m.trim()) return false
  if (!m.split("/").every((p) => p.length > 0 && p === p.trim())) return false
  return inst === "router" || !m.startsWith("task/")
}

export function isRetired(sel: unknown): boolean {
  let inst = ""
  let m = ""
  if (isRecord(sel)) {
    inst = String(sel.instanceId ?? "").toLowerCase()
    m = String(sel.model ?? "").toLowerCase()
  } else if (typeof sel === "string") {
    const [a, , b] = partition1(sel.toLowerCase(), ":")
    inst = a
    m = b
  }
  if (inst === "morph" || m.startsWith("morph/") || m.startsWith("morph-")) {
    return true
  }
  if (isRecord(sel)) {
    if (m.includes("/morph-")) return true
    if (
      (inst === "router" || inst === "pi") &&
      m.startsWith("task/") &&
      TASK_TYPES.has(m.slice(5)) &&
      m.slice(5) !== "review" &&
      m.slice(5) !== "panel"
    ) {
      return true
    }
  }
  return false
}

export function vendorOf(
  model: unknown,
  models: Readonly<Record<string, unknown>> = DEFAULT_MODELS
): string | null {
  let wantId = ""
  let low = ""
  if (isRecord(model)) {
    wantId = identity(model)
    low = (asNonEmptyString(model.model) ?? "").trim().toLowerCase()
  } else {
    low = (asNonEmptyString(model) ?? "").trim().toLowerCase()
  }
  if (low.startsWith("cursor:") || low.startsWith("cursor/")) return "cursor"
  const lastSeg = lastPart(low, "/")
  const name = partition1(lastSeg, ":")[0]

  for (const grp of Object.values(models)) {
    if (!isSeq(grp) && !Array.isArray(grp)) continue
    for (const e of grp as Iterable<unknown>) {
      if (!isRecord(e) || !isRecord(e.selection)) continue
      const sel = e.selection
      const selModLeaf = lastPart(String(sel.model ?? ""), "/").toLowerCase()
      if ((wantId && identity(sel) === wantId) || (name && selModLeaf === name)) {
        return asNonEmptyString(e.vendor)
      }
    }
  }

  if (!name) return null
  for (const [prefix, vendor] of VENDORS) {
    if (name.startsWith(prefix)) return vendor
  }
  return null
}

export function supportsAmp(sel: unknown): boolean {
  if (!modelShapeOk(sel) || !isRecord(sel)) return false
  let m = String(sel.model)
  if (m.startsWith("antigravity-acp/")) {
    m = m.slice("antigravity-acp/".length)
  }
  if (!m.includes("/")) {
    const p = partition1(m, "-")[0]
    m = p in AMP_PREFIXES ? `${AMP_PREFIXES[p]}/${m}` : ""
  }
  return (
    (m.startsWith("openai/") ||
      m.startsWith("anthropic/") ||
      m.startsWith("google-vertex/") ||
      m.startsWith("xai/")) &&
    !AMP_UNSUPPORTED.has(m)
  )
}

interface ParsedReq {
  kind?: string
  repo?: string
  ticket?: number
  pr?: number
  head?: string | null
  suffix?: string | null
  attempt_num?: number
}

function parseReq(cid: string): ParsedReq {
  const p = ids.parseActivityId(cid)
  if (!p) return {}
  if (p.raw_kind === "ticket" || (p.kind === "build" && p.head === null)) {
    return { kind: "build", repo: p.repo, ticket: p.number, attempt_num: p.attempt }
  }
  if (
    p.raw_kind === "gate" ||
    p.raw_kind === "fix" ||
    p.raw_kind === "review" ||
    p.raw_kind === "prereview" ||
    p.raw_kind === "prereview-fix" ||
    p.raw_kind === "vote" ||
    p.raw_kind === "check"
  ) {
    return {
      kind: p.kind,
      repo: p.repo,
      pr: p.number,
      head: p.raw_head ?? p.head,
      suffix: p.canonical ? `a${p.attempt}` : p.suffix,
      attempt_num: p.attempt
    }
  }
  return {}
}

function failTargetKey(att: string): string {
  const p = ids.parseActivityId(att)
  if (!p || (!p.canonical && p.raw_kind !== "ticket")) return att
  if (p.raw_kind === "ticket" || (p.kind === "build" && p.head === null)) {
    return `ticket:${p.repo}#${p.number}`
  }
  return `${p.kind}:${p.repo}#${p.number}:${p.head ?? "-"}`
}

function reviewModelKey(att: string): string {
  const p = ids.parseActivityId(att)
  if (p && REVIEW_KINDS.has(p.kind)) {
    return `${p.kind}:${p.repo}#${p.number}:${p.head ?? "-"}`
  }
  return REVIEW_PREFIXES.some((pfx) => att.startsWith(pfx))
    ? att.split(":").slice(0, 3).join(":")
    : att
}

function shapeError(raw: unknown): readonly [string | null, UnknownRecord, string | null] {
  if (!isRecord(raw)) return [null, {}, "not_a_mapping"]
  const ev = asNonEmptyString(raw.event)
  const data = raw.data
  const it = raw.item
  if (ev === null) return [null, {}, "missing_event"]
  if (data !== undefined && data !== null && !isRecord(data)) return [ev, {}, "bad_data"]
  if (
    it !== undefined &&
    it !== null &&
    typeof it !== "string" &&
    !(typeof it === "number" && Number.isInteger(it))
  ) {
    return [ev, {}, "bad_item"]
  }
  const d: UnknownRecord = isRecord(data) ? data : {}
  if (!KNOWN_EVENTS.has(ev)) {
    return [
      ev,
      d,
      DOMAIN_TOKENS.some((t) => ev.includes(t)) ? "unknown_launch_event" : null
    ]
  }
  if (
    (ev === "attempt_started" || ev === "activity_started") &&
    !asNonEmptyString(raw.attempt)
  ) {
    return [ev, d, "bad_attempt_started"]
  }
  if (
    (ev === "attempt_ended" || ev === "activity_ended") &&
    !asNonEmptyString(raw.attempt) &&
    asInt(raw.attempt) === null
  ) {
    return [ev, d, "bad_attempt_ended"]
  }
  if (
    PROVIDER_EVENTS.has(ev) &&
    !asNonEmptyString(d.provider) &&
    !asNonEmptyString(raw.provider)
  ) {
    return [ev, d, "bad_provider_event"]
  }
  if (
    ev === "route_observed" &&
    (!asNonEmptyString(d.provider) || typeof d.success !== "boolean")
  ) {
    return [ev, d, "bad_route_observed"]
  }
  if (
    ev === "placement" &&
    d.where !== undefined &&
    d.where !== null &&
    d.where !== "local" &&
    d.where !== "amp" &&
    d.where !== "remote"
  ) {
    return [ev, d, "bad_placement_payload"]
  }
  if (ev === "slots") {
    for (const k of ["live", "cap"] as const) {
      const v = d[k]
      if (v !== undefined && v !== null && !(typeof v === "number" && Number.isInteger(v))) {
        return [ev, d, "bad_slots_payload"]
      }
    }
  }
  return [ev, d, null]
}

interface OpenAttempt {
  attempt: string
  item: unknown
  thread: string | null
  kind: string
  repo: string | null
  pr: number | null
  head: string | null
  model: string | null
  provider: string | null
  workspace: string
  started: number
}

interface TermSig {
  outcome: string
  thread: string | null
  ts: number | null
}

interface FoldedState {
  cfg: UnknownRecord
  rawEvents: Array<unknown>
  models: Readonly<Record<string, unknown>>
  repos: Readonly<Record<string, unknown>>
  localRepos: ReadonlySet<string>
  liveLocal: unknown
  openAttempts: Map<string, OpenAttempt>
  earlyEnds: Map<string, Set<string>>
  receipts: Map<string, string>
  failedTries: Map<string, number>
  droppedKeys: Set<string>
  failedModels: Map<string, Set<string>>
  orbCooled: boolean
  capacity: Map<string, number>
  activeCounts: Map<string, number>
  prBuilders: Map<string, Set<string>>
  prBuilderSel: Map<string, ModelSelection>
  headAuthors: Map<string, Set<string>>
  reconciled: Array<UnknownRecord>
  unknown: Array<UnknownRecord>
  blocked: Set<string>
}

const isPositiveInt = (v: unknown): v is number =>
  typeof v === "number" && Number.isInteger(v) && v > 0

function foldState(state: unknown): FoldedState {
  const cfg: UnknownRecord = isRecord(state) ? state : {}
  const rawIn = isRecord(state)
    ? Object.prototype.hasOwnProperty.call(state, "events")
      ? state.events
      : []
    : state

  const unk: Array<UnknownRecord> = []
  let rawEvents: Array<unknown> = []
  if (Array.isArray(rawIn) || isSeq(rawIn)) {
    rawEvents = Array.from(rawIn as Iterable<unknown>)
  } else {
    unk.push({
      index: -1,
      event: null,
      reason: isRecord(state) ? "bad_events" : "bad_state"
    })
  }

  const overflow = asNonEmptyString(cfg.overflow_provider) ?? "amp"
  let maxTs = 0.0
  let orbResetAt = 0.0

  const openAtt = new Map<string, OpenAttempt>()
  const termSig = new Map<string, TermSig>()
  const prBuilderSel = new Map<string, ModelSelection>()
  const itemAtt = new Map<unknown, string>()
  const thrAtt = new Map<string, string>()
  const receipts = new Map<string, string>()
  const blockedExp = new Map<string, number>()
  const capacity = new Map<string, number>()
  const droppedKeys = new Set<string>()
  const failedTries = new Map<string, number>()
  const failedAtts = new Set<string>()
  const failedModels = new Map<string, Set<string>>()
  const prBuilders = new Map<string, Set<string>>()
  const headAuthors = new Map<string, Set<string>>()
  const earlyEnds = new Map<string, Set<string>>()

  const noteAuthor = (
    er: string | null,
    ep: number | null,
    eh: string | null,
    ek: string | null,
    mod: string | null,
    prov: string | null = null
  ): void => {
    if (er && ep !== null && mod) {
      const prKey = `${er}#${ep}`
      if (ek === "build") {
        let s = prBuilders.get(prKey)
        if (!s) {
          s = new Set()
          prBuilders.set(prKey, s)
        }
        s.add(mod)
        if (prov) {
          prBuilderSel.set(prKey, { instanceId: prov, model: mod })
        }
      }
      if (eh && (ek === "build" || ek === "fix" || ek === "continue")) {
        const hk = `${er}#${ep}#${eh}`
        let s = headAuthors.get(hk)
        if (!s) {
          s = new Set()
          headAuthors.set(hk, s)
        }
        s.add(mod)
      }
    }
  }

  for (let idx = 0; idx < rawEvents.length; idx += 1) {
    const raw = rawEvents[idx]
    const [ev, d, err] = shapeError(raw)
    if (err !== null || ev === null) {
      unk.push({ index: idx, event: ev, reason: err })
      continue
    }
    const rec = raw as UnknownRecord
    const ts = asFinite(rec.ts)
    if (ts !== null && ts > maxTs) maxTs = ts
    if (!STATE_EVENTS.has(ev)) continue

    const attS = asNonEmptyString(rec.attempt)
    const item = rec.item
    const thr = asNonEmptyString(rec.thread)
    const kind = asNonEmptyString(rec.kind)
    const repo = asNonEmptyString(rec.repo)
    const pr = asInt(rec.pr)
    const head = asNonEmptyString(rec.head)
    const model = asNonEmptyString(rec.model)
    const req = asNonEmptyString(d.request)
    const eaReq = attS ?? req ?? (item !== undefined && item !== null ? itemAtt.get(item) ?? null : null)

    if ((ev === "attempt_started" || ev === "activity_started") && attS) {
      const p = parseReq(attS)
      const er = repo ?? p.repo ?? null
      const ep = pr ?? p.pr ?? null
      const eh = head ?? p.head ?? null
      const ek = kind ?? p.kind ?? "build"
      const prov = asNonEmptyString(d.provider)
      const existing = openAtt.get(attS)
      if (!existing) {
        openAtt.set(attS, {
          attempt: attS,
          item: item ?? null,
          thread: thr,
          kind: ek,
          repo: er,
          pr: ep,
          head: eh,
          model,
          provider: prov,
          workspace: asNonEmptyString(d.workspace) ?? "local",
          started: asFinite(d.started) ?? ts ?? 0.0
        })
      } else if (thr && !existing.thread) {
        existing.thread = thr
      }
      if (item !== undefined && item !== null) itemAtt.set(item, attS)
      if (thr) thrAtt.set(thr, attS)
      noteAuthor(er, ep, eh, ek, model, prov)
    } else if (ev === "launched") {
      if (eaReq && thr) {
        receipts.set(eaReq, thr)
        thrAtt.set(thr, eaReq)
        const oa = openAtt.get(eaReq)
        if (oa) {
          oa.thread = thr
          if (thr.startsWith("runner:") || thr.startsWith("T-")) {
            oa.workspace = "amp"
          }
        }
      }
      const p = eaReq && !(repo && pr !== null) ? parseReq(eaReq) : {}
      noteAuthor(repo ?? p.repo ?? null, pr ?? p.pr ?? null, head ?? p.head ?? null, kind, model)
    } else if (ev === "attempt_ended" || ev === "activity_ended") {
      const attN = asInt(rec.attempt)
      const tNum = asInt(rec.ticket)
      const eaRaw =
        attS ??
        (attN !== null && repo && tNum !== null ? `ticket:${repo}#${tNum}:a${attN}` : null) ??
        (item !== undefined && item !== null ? itemAtt.get(item) : undefined) ??
        (thr ? thrAtt.get(thr) : undefined)
      const ea = eaRaw ?? null
      if (ea) {
        openAtt.delete(ea)
        termSig.delete(ea)
        const outS = String(d.outcome ?? d.status ?? "").trim().toLowerCase()
        if (
          ev === "activity_ended" &&
          ids.RETRYABLE_OUTCOMES.has(outS) &&
          !failedAtts.has(ea)
        ) {
          failedAtts.add(ea)
          const fk = failTargetKey(ea)
          failedTries.set(fk, (failedTries.get(fk) ?? 0) + 1)
        }
      }
    } else if (ev === "run_early_end" && thr) {
      let s = earlyEnds.get(thr)
      if (!s) {
        s = new Set()
        earlyEnds.set(thr, s)
      }
      s.add(asNonEmptyString(d.run) ?? asNonEmptyString(d.key) ?? `idx:${idx}`)
    } else if (ev === "run_reaped") {
      const eaRaw =
        asNonEmptyString(d.run_id) ??
        attS ??
        (item !== undefined && item !== null ? itemAtt.get(item) : undefined) ??
        (thr ? thrAtt.get(thr) : undefined)
      const ea = eaRaw ?? null
      if (ea) {
        openAtt.delete(ea)
        termSig.delete(ea)
      }
    } else if (ev === "job_ended" || ev === "thread_ended" || ev === "dropped") {
      const ea = attS ?? asNonEmptyString(d.job_id) ?? eaReq ?? thrAtt.get(thr ?? "") ?? null
      if (ev === "dropped" && ea) droppedKeys.add(ea)
      if (ea && openAtt.has(ea)) {
        const oa = openAtt.get(ea)!
        const o = gs(d, "outcome", "status") ?? (ev === "dropped" ? "dropped" : "completed")
        const outcome = o === "finished" || o === "done" ? "completed" : o
        termSig.set(ea, { outcome, thread: thr ?? oa.thread, ts })
      }
    } else if (ev === "launch_failed" && eaReq) {
      const tkey = failTargetKey(eaReq)
      failedAtts.add(eaReq)
      failedTries.set(tkey, Math.max((failedTries.get(tkey) ?? 0) + 1, asInt(d.tries) ?? 1))
      if (model) {
        const rmk = reviewModelKey(eaReq)
        let s = failedModels.get(rmk)
        if (!s) {
          s = new Set()
          failedModels.set(rmk, s)
        }
        const rp = openAtt.get(eaReq)?.provider
        const leaf = lastPart(model, "/")
        s.add(rp ? `${rp}:${leaf}` : model)
      }
      if (openAtt.has(eaReq) && !openAtt.get(eaReq)!.thread) {
        termSig.set(eaReq, { outcome: "failed", thread: null, ts })
      }
    } else if (PROVIDER_EVENTS.has(ev) || ev === "limit_learned") {
      const prov = asNonEmptyString(d.provider) ?? asNonEmptyString(rec.provider)
      if (!prov || isRetired(prov)) continue
      if (ev === "provider_unblocked") {
        blockedExp.delete(prov)
        continue
      }
      let exp = asFinite(d.reset_at) ?? asFinite(d.expires_at)
      if (exp === null) {
        if (ev === "provider_probe_failed") {
          exp = Infinity
        } else if (ev === "provider_exhausted") {
          exp = (ts ?? 0.0) + 86400.0
        } else {
          const secs = asFinite(d.seconds)
          exp = secs !== null && secs > 0 ? (ts ?? 0.0) + secs : Infinity
        }
      }
      blockedExp.set(prov, Math.max(blockedExp.get(prov) ?? 0.0, exp))
      if (ev === "provider_exhausted" && prov === overflow) {
        orbResetAt = Math.max(orbResetAt, exp)
      }
    } else if (ev === "route_observed") {
      const prov = asNonEmptyString(d.provider)
      const dem = asFinite(d.demand)
      if (prov && dem !== null && dem > 0) {
        const prev = capacity.get(prov) ?? dem
        capacity.set(prov, d.success ? Math.max(prev, dem) : Math.max(1.0, Math.min(prev, dem - 1.0)))
      }
    }
  }

  const nv = asFinite(cfg.now)
  const now = nv !== null ? nv : maxTs

  const reconciled: Array<UnknownRecord> = []
  for (const [ak, sig] of termSig.entries()) {
    const rec = openAtt.get(ak)
    if (!rec) continue
    openAtt.delete(ak)
    const secs =
      typeof sig.ts === "number" && rec.started ? Math.max(0.0, sig.ts - rec.started) : 0.0
    reconciled.push({
      event: "attempt_ended",
      actor: "launch",
      attempt: ak,
      item: rec.item,
      thread: sig.thread,
      repo: rec.repo,
      pr: rec.pr,
      head: rec.head,
      data: {
        outcome: sig.outcome,
        seconds: round3(secs)
      }
    })
  }

  const ac = new Map<string, number>()
  if (isRecord(cfg.active_counts)) {
    for (const [k, v] of Object.entries(cfg.active_counts)) {
      const cnt = asInt(v)
      if (cnt !== null) ac.set(k, cnt)
    }
  }
  for (const r of openAtt.values()) {
    if (r.provider && r.model) {
      const leaf = lastPart(r.model, "/")
      const key = `${r.provider}:${leaf}`
      ac.set(key, (ac.get(key) ?? 0) + 1)
    }
  }

  const blocked = new Set<string>()
  for (const [p, exp] of blockedExp.entries()) {
    if (exp > now) blocked.add(p)
  }
  if (Array.isArray(cfg.blocked) || isSeq(cfg.blocked)) {
    for (const x of cfg.blocked as Iterable<unknown>) {
      if (typeof x === "string" && x.length > 0 && !isRetired(x)) {
        blocked.add(x)
      }
    }
  }

  const localRepos =
    Array.isArray(cfg.local_repos) || isSeq(cfg.local_repos)
      ? new Set(
          Array.from(cfg.local_repos as Iterable<unknown>, (x) =>
            lastPart(String(x).toLowerCase().replace(/\/+$/, ""), "/")
          )
        )
      : LOCAL_REPOS

  let openLocalCount = 0
  for (const r of openAtt.values()) {
    if (r.workspace !== "amp") openLocalCount += 1
  }
  const liveLocal = Object.prototype.hasOwnProperty.call(cfg, "live_local")
    ? cfg.live_local
    : openLocalCount

  return {
    cfg,
    rawEvents,
    models: isRecord(cfg.models) ? cfg.models : DEFAULT_MODELS,
    repos: isRecord(cfg.repos) ? cfg.repos : DEFAULT_REPOS,
    localRepos,
    liveLocal,
    openAttempts: openAtt,
    earlyEnds,
    receipts,
    failedTries,
    droppedKeys,
    failedModels,
    orbCooled: orbResetAt > now,
    capacity,
    activeCounts: ac,
    prBuilders,
    prBuilderSel,
    headAuthors,
    reconciled,
    unknown: unk,
    blocked
  }
}

function repoMeta(
  repo: string | null,
  pid: string | null,
  repos: Readonly<Record<string, unknown>>
): readonly [string | null, UnknownRecord] {
  if (repo && isRecord(repos[repo])) {
    return [repo, repos[repo] as UnknownRecord]
  }
  const low = repo ? repo.toLowerCase() : ""
  for (const [n, r] of Object.entries(repos)) {
    if (!isRecord(r)) continue
    const nLow = n.toLowerCase()
    const nLeaf = lastPart(nLow, "/")
    if ((low && (low === nLow || low === nLeaf)) || (pid && r.projectId === pid)) {
      return [n, r]
    }
  }
  return [repo, {}]
}

function placeWorkspace(
  repo: string | null,
  repoCfg: UnknownRecord,
  scratch: boolean,
  st: FoldedState
): readonly [string | null, string] {
  const cfg = st.cfg
  if (scratch) return ["local", "scratch"]
  if (repoCfg.platform === "ios") {
    return cfg.m1_available !== false
      ? ["amp", "iOS requires the M1 runner"]
      : [null, "ios_runner_unavailable"]
  }
  const name = lastPart((repo ?? "").toLowerCase().replace(/\/+$/, ""), "/")
  if (name && st.localRepos.has(name)) {
    return ["local", "local repository"]
  }
  const slots = Object.prototype.hasOwnProperty.call(cfg, "local_slots")
    ? cfg.local_slots
    : DEFAULT_LOCAL_SLOTS
  const load = asFinite(cfg.load)
  const live = st.liveLocal
  if (!isPositiveInt(slots) || load === null || load < 0 || !Number.isInteger(live) || (live as number) < 0) {
    return [
      "local",
      !isPositiveInt(slots)
        ? "slots unread"
        : load === null || load < 0
          ? "load unread"
          : "live unread"
    ]
  }
  const liveNum = live as number
  const limit = 0.75 * (asInt(cfg.cpus) ?? DEFAULT_CPUS)
  if (liveNum < slots && load < limit) {
    return ["local", `${liveNum}/${slots} slots, load ${load.toFixed(1)}`]
  }
  if (st.orbCooled) return ["local", "learned provider pressure"]
  return [
    "amp",
    load >= limit ? `load ${load.toFixed(1)}` : `${liveNum}/${slots} slots, load ${load.toFixed(1)}`
  ]
}

function isBlk(
  sel: UnknownRecord,
  blocked: ReadonlySet<string>,
  models: Readonly<Record<string, unknown>>
): boolean {
  const keys = [identity(sel), asNonEmptyString(sel.instanceId), vendorOf(sel, models)]
  return keys.some((k) => k !== null && k !== "" && blocked.has(k))
}

function pickFromEntries(
  entries: unknown,
  opts: {
    taskType: string
    pref: string | null
    blocked: ReadonlySet<string>
    requireAmp: boolean
    cap: Map<string, number>
    ac: Map<string, number>
    exV?: ReadonlySet<string>
    noOapi?: boolean
  }
): ModelSelection | null {
  if (!Array.isArray(entries) && !isSeq(entries)) return null
  const exV = opts.exV ?? new Set<string>()
  const noOapi = opts.noOapi ?? false
  let bestKey: readonly [number, number, number] | null = null
  let bestSel: UnknownRecord | null = null

  let idx = -1
  for (const e of entries as Iterable<unknown>) {
    idx += 1
    if (!isRecord(e) || !isRecord(e.selection)) continue
    const sel = e.selection
    const eid = asNonEmptyString(e.id)
    const vendor = asNonEmptyString(e.vendor)
    const prov = asNonEmptyString(sel.instanceId)
    const only = e.only
    const onlyBlocked =
      eid !== opts.pref &&
      Array.isArray(only) &&
      only.length > 0 &&
      !only.includes(opts.taskType)
    if (
      (noOapi && prov === "openai-api") ||
      onlyBlocked ||
      (vendor !== null && exV.has(vendor)) ||
      [identity(sel), prov, vendor].some((k) => k !== null && k !== "" && opts.blocked.has(k)) ||
      (opts.requireAmp && !supportsAmp(sel))
    ) {
      continue
    }
    const pstr = String(sel.instanceId)
    const leads = Array.isArray(e.leads) ? e.leads : []
    const tier = eid === opts.pref ? 0 : leads.includes(opts.taskType) ? 1 : 2
    const capV = opts.cap.get(pstr)
    let activeSum = 0
    for (const [k, c] of opts.ac.entries()) {
      if (partition1(k, ":")[0] === pstr) activeSum += c
    }
    const atCap = capV !== undefined && activeSum >= capV ? 1 : 0
    const key: readonly [number, number, number] = [tier, atCap, idx]
    if (
      bestKey === null ||
      key[0] < bestKey[0] ||
      (key[0] === bestKey[0] && (key[1] < bestKey[1] || (key[1] === bestKey[1] && key[2] < bestKey[2])))
    ) {
      bestKey = key
      bestSel = sel
    }
  }
  return bestSel ? copySel(bestSel) : null
}

function selectModel(
  w: UnknownRecord,
  kind: string,
  taskType: string,
  repo: string | null,
  pr: number | null,
  head: string | null,
  attempt: string,
  requireAmp: boolean,
  st: FoldedState
): readonly [ModelSelection | null, string | null] {
  const models = st.models
  const listName =
    taskType === "review" || taskType === "fix" || taskType === "panel" ? taskType : "build"
  const entries = models[listName] ?? []
  const afterRefusal = Boolean(w.afterRefusal || w.after_refusal)

  const blocked = new Set<string>(st.blocked)
  if (Array.isArray(w.refused) || isSeq(w.refused)) {
    for (const x of (w.refused ?? []) as Iterable<unknown>) {
      if (typeof x === "string" && x.length > 0) blocked.add(x)
    }
  }
  if (kind !== "" && REVIEW_KINDS.has(kind)) {
    const fm = st.failedModels.get(reviewModelKey(attempt))
    if (fm) {
      for (const m of fm) blocked.add(m)
    }
  }

  const flatBm: Array<unknown> = []
  for (const k of ["builder_models", "builderModels"] as const) {
    const raw = w[k]
    if (Array.isArray(raw) || isSeq(raw)) {
      for (const m of raw as Iterable<unknown>) flatBm.push(m)
    }
  }
  const bmSingle = asNonEmptyString(w.builder_model)
  if (bmSingle) flatBm.push(bmSingle)
  if (repo && pr !== null) {
    const prKey = `${repo}#${pr}`
    const pb = st.prBuilders.get(prKey)
    if (pb) {
      for (const m of pb) flatBm.push(m)
    }
    if (head) {
      const ha = st.headAuthors.get(`${repo}#${pr}#${head}`)
      if (ha) {
        for (const m of ha) flatBm.push(m)
      }
    }
  }

  const bVendors = new Set<string>()
  for (const m of flatBm) {
    const v = vendorOf(m, models)
    if (v) bVendors.add(v)
  }

  const expSel = Object.prototype.hasOwnProperty.call(w, "modelSelection")
    ? w.modelSelection
    : w.model_selection
  if (
    expSel !== undefined &&
    expSel !== null &&
    !(taskType !== "panel" && modelShapeOk(expSel) && isRetired(expSel))
  ) {
    const entryArr = Array.isArray(entries) || isSeq(entries) ? Array.from(entries as Iterable<unknown>) : []
    if (
      !modelShapeOk(expSel) ||
      (taskType === "panel" &&
        !entryArr.some(
          (e) => isRecord(e) && identity(e.selection) === identity(expSel)
        ))
    ) {
      return [null, "bad_model_selection"]
    }
    const expRec = expSel as UnknownRecord
    if (listName === "build" && expRec.instanceId === "openai-api") {
      return [null, "openai_api_build_forbidden"]
    }
    const expVendor = vendorOf(expRec, models)
    if (REVIEW_KINDS.has(kind) && expVendor !== null && bVendors.has(expVendor)) {
      return [null, "same_vendor_reviewer"]
    }
    const blk = isBlk(expRec, blocked, models)
    const unsup = requireAmp && !supportsAmp(expRec)
    if (!blk && !unsup) return [copySel(expRec), null]
    if (!afterRefusal) return [null, blk ? "model_blocked" : "model_unsupported_on_amp"]
  }

  if (taskType === "panel") return [null, "panel_requires_model"]

  let pref = gs(w, "preferred", "builder", "model")
  const entryList = Array.isArray(entries) || isSeq(entries) ? Array.from(entries as Iterable<unknown>) : []
  if (pref && !entryList.some((e) => isRecord(e) && e.id === pref)) {
    const prefLeaf = lastPart(pref, "/")
    pref =
      entryList
        .filter((e): e is UnknownRecord => isRecord(e) && isRecord(e.selection))
        .find((e) => {
          const selMod = String((e.selection as UnknownRecord).model ?? "")
          return lastPart(selMod, "/") === prefLeaf
        })?.id?.toString() ?? null
  }

  let picked: ModelSelection | null = null
  if (REVIEW_KINDS.has(kind)) {
    const ex = new Set<string>()
    if (Array.isArray(w.exclude_vendors) || isSeq(w.exclude_vendors)) {
      for (const v of (w.exclude_vendors ?? []) as Iterable<unknown>) {
        if (typeof v === "string" && v.length > 0) ex.add(v)
      }
    }
    const combinedEx = new Set<string>([...bVendors, ...ex])
    picked = pickFromEntries(entries, {
      taskType: "review",
      pref,
      blocked,
      requireAmp,
      cap: st.capacity,
      ac: st.activeCounts,
      exV: combinedEx
    })
    if (!picked && ex.size > 0) {
      picked = pickFromEntries(entries, {
        taskType: "review",
        pref,
        blocked,
        requireAmp,
        cap: st.capacity,
        ac: st.activeCounts,
        exV: bVendors
      })
    }
  } else if (
    taskType === "fix" &&
    !pref &&
    !afterRefusal &&
    repo &&
    pr !== null
  ) {
    const reused = st.prBuilderSel.get(`${repo}#${pr}`)
    if (
      reused &&
      modelShapeOk(reused) &&
      !isRetired(reused) &&
      !isBlk(reused as unknown as UnknownRecord, blocked, models) &&
      (!requireAmp || supportsAmp(reused))
    ) {
      picked = copySel(reused as unknown as UnknownRecord)
    } else {
      picked = pickFromEntries(entries, {
        taskType,
        pref,
        blocked,
        requireAmp,
        cap: st.capacity,
        ac: st.activeCounts,
        noOapi: false
      })
    }
  } else {
    picked = pickFromEntries(entries, {
      taskType,
      pref,
      blocked,
      requireAmp,
      cap: st.capacity,
      ac: st.activeCounts,
      noOapi: listName === "build"
    })
  }

  return picked ? [picked, null] : [null, "all_models_blocked"]
}

const ALLOWED_GATE_WS_KEYS = new Set(["type", "baseRef", "startFromOrigin"])

function wsStrategy(
  w: UnknownRecord,
  kind: string,
  head: string | null,
  base: string,
  baseSha: string | null,
  scratch: boolean
): readonly [UnknownRecord | null, string | null] {
  const rawWs = Object.prototype.hasOwnProperty.call(w, "workspaceStrategy")
    ? w.workspaceStrategy
    : w.workspace_strategy
  let ws: UnknownRecord | null =
    typeof rawWs === "string"
      ? { type: rawWs }
      : isRecord(rawWs)
        ? { ...rawWs }
        : null
  if (rawWs !== undefined && rawWs !== null && ws === null) {
    return [null, "bad_workspace_strategy"]
  }
  if (REVIEW_KINDS.has(kind)) {
    if (gs(w, "threadId", "thread_id")) return [null, "gate_requires_new_thread"]
    const tSha = baseSha && SHA_RE.test(baseSha) ? baseSha : null
    if (
      !BASE_REF_RE.test(base) ||
      base.startsWith("refs/pull/") ||
      (baseSha !== null && !tSha)
    ) {
      return [null, "gate_requires_worktree"]
    }
    const allowed = new Set<string>([`origin/${base}`])
    if (tSha) allowed.add(tSha)
    if (head && (allowed.has(head) || baseSha === head)) {
      return [null, "gate_workspace_on_head"]
    }
    ws = ws ?? { type: "worktree", baseRef: tSha ?? `origin/${base}`, startFromOrigin: true }
    const ref = asNonEmptyString(ws.baseRef)
    const keysOk = Object.keys(ws).every((k) => ALLOWED_GATE_WS_KEYS.has(k))
    if (ws.type !== "worktree" || ws.startFromOrigin !== true || !ref || !keysOk) {
      return [null, "gate_requires_worktree"]
    }
    if ((head && ref === head) || ref.startsWith("refs/pull/")) {
      return [null, "gate_workspace_on_head"]
    }
    return allowed.has(ref) && (!tSha || ref === tSha)
      ? [ws, null]
      : [null, "gate_requires_worktree"]
  }
  if (scratch || ws === null) {
    return [
      scratch
        ? null
        : {
            type: "worktree",
            baseRef: base ? `origin/${base}` : DEFAULT_BASE_REF,
            startFromOrigin: true
          },
      null
    ]
  }
  if (ws.type === "worktree" && !asNonEmptyString(ws.baseRef)) {
    return [
      { ...ws, baseRef: DEFAULT_BASE_REF, startFromOrigin: ws.startFromOrigin ?? true },
      null
    ]
  }
  return [ws, null]
}

const OK_OUTCOMES = new Set(["ok", "completed", "finished"])

function attemptId(
  rawEvents: ReadonlyArray<unknown>,
  w: UnknownRecord,
  kind: string,
  repo: string | null,
  ticket: number | null,
  pr: number | null,
  head: string | null,
  st: FoldedState,
  oi: number
): string {
  const rawReq = gs(w, "clientRequestId", "request", "attempt")
  if (rawReq) return rawReq
  const retry = Boolean(w.retry)
  const explicit = asInt(w.attempt_num) ?? asInt(w.attempt)
  if (repo && pr !== null && head && (REVIEW_KINDS.has(kind) || kind === "fix" || kind === "check")) {
    const effKind =
      kind === "prereview" || kind === "vote" || kind === "fix" || kind === "check"
        ? kind
        : "gate"
    if (explicit !== null) {
      return ids.formatActivityId(effKind, repo, pr, head, explicit)
    }
    const info = ids.inspectAttempts(rawEvents, effKind, repo, pr, head)
    if (
      !retry &&
      info.latest_outcome !== null &&
      OK_OUTCOMES.has(info.latest_outcome) &&
      info.latest_id !== null &&
      st.receipts.has(info.latest_id)
    ) {
      return String(info.latest_id)
    }
    return ids.formatActivityId(effKind, repo, pr, head, info.next_attempt)
  }
  if (repo && ticket !== null) {
    if (explicit !== null) return `ticket:${repo}#${ticket}:a${explicit}`
    const info = ids.inspectAttempts(rawEvents, "build", repo, ticket, null)
    if (
      !retry &&
      info.latest_outcome !== null &&
      OK_OUTCOMES.has(info.latest_outcome) &&
      info.latest_id !== null &&
      st.receipts.has(info.latest_id)
    ) {
      return String(info.latest_id)
    }
    return `ticket:${repo}#${ticket}:a${info.next_attempt}`
  }
  const itemPart = w.item !== undefined && w.item !== null ? String(w.item) : String(oi)
  return `launch:${kind}:${itemPart}`
}

export function plan(state: unknown, want: unknown): Plan {
  const st = foldState(state)
  const cfg = st.cfg
  const attempts: Array<UnknownRecord> = [...st.reconciled]
  const requests: Array<LaunchRequest> = []
  const skipped: Array<UnknownRecord> = []

  let items: Array<unknown>
  if (want === null || want === undefined) {
    items = []
  } else if (isRecord(want)) {
    items = [want]
  } else if (Array.isArray(want) || isSeq(want)) {
    items = Array.from(want as Iterable<unknown>)
  } else {
    return {
      requests: [],
      attempts,
      skipped: [{ want_index: 0, attempt: null, reason: "bad_want" }],
      unknown: st.unknown
    }
  }

  const stopped = Boolean(cfg.stopped || cfg.kill_switch)
  const cap = asInt(cfg.cap) ?? DEFAULT_CAP
  const rr = asInt(cfg.review_reserve, 0)
  const buildLim = Math.max(0, cap - (rr === null ? 0 : rr))
  const rm = asInt(cfg.review_max, 0)
  const revLim = Math.min(rm === null ? DEFAULT_REVIEW_MAX : rm, cap)

  const planned = new Set<string>()
  let liveTotal = st.openAttempts.size
  let liveReview = 0
  for (const r of st.openAttempts.values()) {
    if (
      REVIEW_KINDS.has(r.kind) ||
      REVIEW_PREFIXES.some((pfx) => r.attempt.startsWith(pfx))
    ) {
      liveReview += 1
    }
  }

  const skip = (
    oi: number,
    reason: string,
    att: string | null = null,
    extra: UnknownRecord = {}
  ): void => {
    skipped.push({ want_index: oi, attempt: att, reason, ...extra })
  }

  const indexed = items.map((w, oi) => {
    let prio = 0.0
    if (isRecord(w)) {
      const v = w.priority ?? 0
      if (typeof v === "number" && !Number.isNaN(v)) prio = v
    }
    return { oi, w, prio }
  })
  indexed.sort((a, b) => b.prio - a.prio || a.oi - b.oi)

  for (const { oi, w } of indexed) {
    if (stopped || !isRecord(w)) {
      skip(oi, stopped ? "dispatch_stopped" : "bad_want")
      continue
    }
    const rawKind = asNonEmptyString(w.kind)
    const rawReq = gs(w, "clientRequestId", "request", "attempt") ?? ""
    const tool =
      asNonEmptyString(w.tool) ??
      (rawKind === "send" ? "t3_thread_send" : "t3_thread_launch")
    if (!DISPATCHABLE_TOOLS.has(tool)) {
      skip(oi, "undispatchable_tool")
      continue
    }
    const p = rawReq ? parseReq(rawReq) : {}
    const pidIn = gs(w, "projectId", "project_id")
    const kind =
      rawKind === "prereview" && rawReq.startsWith("prereview:")
        ? "review"
        : rawKind ?? p.kind ?? (tool === "t3_thread_send" ? "send" : "build")
    const [repo, repoCfg] = repoMeta(asNonEmptyString(w.repo) ?? p.repo ?? null, pidIn, st.repos)
    const projectId = pidIn ?? asNonEmptyString(repoCfg.projectId)
    const ticket = asInt(w.ticket) ?? asInt(w.issue) ?? p.ticket ?? null
    const pr = asInt(w.pr) ?? p.pr ?? null
    const head = asNonEmptyString(w.head) ?? p.head ?? null
    const base = asNonEmptyString(w.base) ?? "main"
    const baseSha = gs(w, "base_sha", "baseSha")
    const retry = Boolean(w.retry)
    const scratch = Boolean(w.scratch)

    const attempt = attemptId(st.rawEvents, w, kind, repo, ticket, pr, head, st, oi)
    const lclass =
      REVIEW_KINDS.has(kind) || REVIEW_PREFIXES.some((pfx) => attempt.startsWith(pfx))
        ? "review"
        : "build"
    const failCnt = Math.max(
      st.failedTries.get(attempt) ?? 0,
      st.failedTries.get(failTargetKey(attempt)) ?? 0
    )

    const dupErr = planned.has(attempt)
      ? "duplicate_in_batch"
      : st.openAttempts.has(attempt)
        ? "already_active"
        : (st.droppedKeys.has(attempt) && !retry) || failCnt >= MAX_ATTEMPTS
          ? "max_attempts"
          : liveTotal >= cap
            ? "at_cap"
            : lclass === "review" && liveReview >= revLim
              ? "review_at_cap"
              : lclass === "build" && liveTotal - liveReview >= buildLim
                ? "build_at_cap"
                : null

    if (
      st.receipts.has(attempt) &&
      !retry &&
      (dupErr === null || dupErr === "max_attempts")
    ) {
      skip(oi, "already_launched", attempt, { thread: st.receipts.get(attempt)! })
      continue
    }
    if (dupErr) {
      skip(oi, dupErr, attempt)
      continue
    }

    let briefRaw: unknown = ""
    for (const k of ["brief", "message", "prompt"] as const) {
      if (Object.prototype.hasOwnProperty.call(w, k)) {
        briefRaw = w[k]
        break
      }
    }
    const brief = typeof briefRaw === "string" ? briefRaw : ""
    const title = asNonEmptyString(w.title) ?? attempt
    const rtMode = gs(w, "runtimeMode", "runtime_mode") ?? "full-access"
    if (!RUNTIME_MODES.has(rtMode)) {
      skip(oi, "bad_runtime_mode", attempt)
      continue
    }

    let tid: string | null = null
    let taskType: string | null = null
    let sel: ModelSelection | null = null
    let workspace = "local"
    let wsReason = ""
    let wsStrat: UnknownRecord | null = null
    let attData: UnknownRecord

    if (tool === "t3_thread_send") {
      tid = gs(w, "threadId", "thread_id")
      if (lclass === "review" || !tid) {
        skip(oi, lclass === "review" ? "gate_requires_new_thread" : "missing_thread_id", attempt)
        continue
      }
      if ((st.earlyEnds.get(tid)?.size ?? 0) >= EARLY_END_LOOP_CAP) {
        skip(oi, "early_end_loop", attempt, { thread: tid })
        continue
      }
      wsReason = "existing thread"
      attData = { provider: null, taskType: null, workspace: "local", tool }
    } else {
      taskType =
        gs(w, "taskType", "task_type") ??
        (REVIEW_KINDS.has(kind)
          ? "review"
          : kind === "fix" || kind === "check"
            ? "fix"
            : kind === "panel"
              ? "panel"
              : "standard")
      if (!TASK_TYPES.has(taskType)) {
        skip(oi, "invalid_task_type", attempt)
        continue
      }
      const [wsS, wsErr] = wsStrategy(w, kind, head, base, baseSha, scratch)
      const [wsLoc, wsRsn] = wsErr ? [null, wsErr] : placeWorkspace(repo, repoCfg, scratch, st)
      if (wsLoc === null) {
        skip(oi, wsRsn, attempt)
        continue
      }
      wsStrat = wsS
      workspace = wsLoc
      wsReason = wsRsn
      const [pickedSel, modErr] = selectModel(
        w,
        kind,
        taskType,
        repo,
        pr,
        head,
        attempt,
        workspace === "amp",
        st
      )
      if (modErr || !pickedSel) {
        skip(oi, modErr ?? "all_models_blocked", attempt)
        continue
      }
      sel = pickedSel
      attData = {
        provider: sel.instanceId,
        taskType,
        workspace,
        workspaceStrategy: wsStrat
      }
    }

    requests.push({
      attempt,
      tool,
      kind,
      task_type: taskType,
      model_selection: sel,
      workspace,
      workspace_reason: wsReason,
      workspace_strategy: wsStrat,
      brief,
      title,
      project_id: projectId,
      repo,
      ticket,
      pr,
      head,
      thread_id: tid,
      runtime_mode: rtMode
    })
    attempts.push({
      event: "attempt_started",
      actor: "launch",
      attempt,
      kind,
      repo,
      ticket,
      pr,
      head,
      model: sel ? sel.model : null,
      item: Object.prototype.hasOwnProperty.call(w, "item") ? (w.item ?? null) : null,
      thread: tid,
      data: attData
    })
    planned.add(attempt)
    liveTotal += 1
    if (lclass === "review") liveReview += 1
    if (workspace === "local" && typeof st.liveLocal === "number" && Number.isInteger(st.liveLocal)) {
      st.liveLocal += 1
    }
    if (sel) {
      const idKey = identity(sel)
      st.activeCounts.set(idKey, (st.activeCounts.get(idKey) ?? 0) + 1)
    }
  }

  return {
    requests,
    attempts,
    skipped,
    unknown: st.unknown
  }
}

export const planEffect = (state: unknown, want: unknown): Effect.Effect<Plan> =>
  Effect.sync(() => plan(state, want))
