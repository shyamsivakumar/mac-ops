import { Effect, Schema } from "effect"
import { asFinite, asNonEmptyString, asPosInt, isRecord, KNOWN_EVENTS, SHA_RE, splitLines, vendorOf, type UnknownRecord } from "./util"
export { asNonEmptyString, asPosInt, isRecord, KNOWN_EVENTS, splitLines, vendorOf, type UnknownRecord }

export const UnknownShapeErrorSchema = Schema.Struct({ index: Schema.Int, event: Schema.NullOr(Schema.String), reason: Schema.NullOr(Schema.String) })
export type UnknownShapeError = typeof UnknownShapeErrorSchema.Type
export const GateVerdictSchema = Schema.Literals(["PASS", "FAIL", "SPLIT", "running", "none"])
export type GateVerdict = typeof GateVerdictSchema.Type
export const GateDecisionSchema = Schema.Struct({ verdict: GateVerdictSchema, unknown: Schema.Array(UnknownShapeErrorSchema), threads: Schema.Array(Schema.String), rejected: Schema.Array(Schema.String) })
export type GateDecision = typeof GateDecisionSchema.Type
export interface ParseReplyOptions { readonly provides?: boolean; readonly uiVisual?: boolean }
export interface GateDecideOptions { readonly base?: string | null; readonly builderThread?: string | null; readonly builderModels?: Iterable<string>; readonly uiVisual?: boolean }
export interface GateVerdictOptions extends GateDecideOptions { readonly unknown?: Array<UnknownShapeError> }

const FENCE_RE = /```.*?```/gs
const JSON_BLOCK_RE = /```json\s*(\{.*?\})\s*```/gs
const EVIDENCE_RE = /^[ \t]*(CHECK|PROVIDES|UI_VISUAL):[ \t]+(PASS|FAIL)\b(?:[ \t]+([0-9a-f]{40})\b)?/gm
const VERDICT_LINE_RE = /^VERDICT:\s*(PASS|FAIL)\b/
const VERDICT_EVS: ReadonlySet<string> = new Set(["gate", "gate_verdict", "review"])
const VERDICTS: ReadonlySet<string> = new Set(["PASS", "FAIL", "SPLIT"])
const SEVS: ReadonlySet<unknown> = new Set(["critical", "major", "minor", null])
const GATE_EVENT_WORDS = ["gate", "review", "verdict"] as const

const isValidFinding = (e: unknown): e is UnknownRecord & { severity: string; path: string; text: string } =>
  isRecord(e) && typeof e.severity === "string" && typeof e.path === "string" && typeof e.text === "string" &&
  Object.prototype.hasOwnProperty.call(e, "line") && (e.line === null || (typeof e.line === "number" && Number.isInteger(e.line)))

export function parseReply(reply: string, head: string, opts?: ParseReplyOptions): "PASS" | "FAIL" | "CONFLICT" | null {
  const provides = opts?.provides ?? true, uiVisual = opts?.uiVisual ?? false
  if (typeof reply !== "string" || !head) return null
  const nonempty = splitLines(reply).filter((ln) => ln.trim().length > 0)
  const lastLine = nonempty[nonempty.length - 1]
  const m = lastLine !== undefined ? VERDICT_LINE_RE.exec(lastLine.replace(/[*`_]/g, "")) : null
  const terminal = m?.[1] ?? null

  const jsonMatches = Array.from(reply.matchAll(JSON_BLOCK_RE), (match) => match[1] ?? "")
  type VerdictBlock = UnknownRecord & { verdict: string; findings: Array<UnknownRecord & { severity: string }> }
  let block: VerdictBlock | null = null
  for (let i = jsonMatches.length - 1; i >= 0; i -= 1) {
    const raw = jsonMatches[i]
    if (raw === undefined) continue
    try {
      const p = JSON.parse(raw)
      if (isRecord(p) && (p.verdict === "PASS" || p.verdict === "FAIL") && Array.isArray(p.findings) && p.findings.every(isValidFinding)) {
        block = p as VerdictBlock; break
      }
    } catch { /* ignore invalid json */ }
  }

  const lines = splitLines(reply.replace(FENCE_RE, "\n")).map((ln) => ln.trimEnd())
  const plain = lines.map((ln) => ln.replace(/[*`]|(?<!\w)_|_(?!\w)/g, ""))
  const statuses: Array<readonly [string, string]> = [], statusKeys = new Set<string>()
  for (const match of plain.join("\n").matchAll(EVIDENCE_RE)) {
    const [, tag, status, sha] = match
    if (tag && status && (!sha || sha === head)) {
      const key = `${tag}:${status}`
      if (!statusKeys.has(key)) { statusKeys.add(key); statuses.push([tag, status]) }
    }
  }
  const findings = block !== null ? [...block.findings] : []
  const outcome = block !== null ? (terminal === null || terminal === String(block.verdict) ? String(block.verdict) : "CONFLICT") : terminal
  if (outcome === "CONFLICT" || ((outcome === "PASS" || outcome === "FAIL") && statuses.some(([t, s]) => s === "FAIL" && (outcome === "PASS" || statusKeys.has(`${t}:PASS`))))) return "CONFLICT"

  const chk = `CHECK: PASS ${head}`, prv = `PROVIDES: PASS ${head}`, uiv = `UI_VISUAL: PASS ${head}`
  const onlyMinor = terminal === "FAIL" && block !== null && findings.length > 0 && findings.every((f) => f.severity === "minor") &&
    plain.includes(chk) && (!provides || plain.includes(prv)) && (!uiVisual || plain.includes(uiv)) && !statuses.some(([, s]) => s === "FAIL")
  if (onlyMinor || (terminal === "PASS" && lines.includes(chk) && (!provides || lines.includes(prv)) && (!uiVisual || lines.includes(uiv)))) return "PASS"
  return terminal === "FAIL" ? "FAIL" : null
}

const baseOk = (want: string | null | undefined, out: string, d: UnknownRecord, tb: readonly [string | null, string | null]): boolean => {
  if (!want) return true
  if (SHA_RE.test(want)) return (d.base_sha || tb[1] || d.base || tb[0] || null) === want
  const evBase = d.base || tb[0] || null
  return out === "PASS" ? evBase === want : evBase === null || evBase === want
}

const trackHealth = (raw: UnknownRecord, d: UnknownRecord, overloaded: Map<string, boolean>): void => {
  const rn = asNonEmptyString(d.runner) ?? asNonEmptyString(raw.runner) ?? asNonEmptyString(raw.actor) ?? ""
  let ov = d.overloaded === true || d.over_admission === true
  const ld = Object.prototype.hasOwnProperty.call(d, "load") ? asFinite(d.load) : asFinite(d.load1)
  let adm = (["admission_load", "admission_line", "admission_threshold", "max_load"] as const).map((k) => asFinite(d[k])).find((v) => v !== null) ?? null
  if (adm === null) { const cpus = asFinite(d.cpus); if (cpus !== null && cpus > 0) adm = 2.0 * cpus }
  if (ld !== null && adm !== null && ld > adm) ov = true
  overloaded.set(rn, ov)
}

const isLoadTimeout = (raw: UnknownRecord, d: UnknownRecord, overloaded: ReadonlyMap<string, boolean>): boolean => {
  const vals = [raw.outcome, d.outcome, d.status, d.verdict, d.reason].filter((v): v is string => typeof v === "string").map((v) => v.trim().toLowerCase())
  if (vals.includes("load_timeout")) return true
  if (!vals.some((v) => v === "timed_out" || v === "timeout")) return false
  const rn = asNonEmptyString(d.runner) ?? asNonEmptyString(raw.runner)
  return Boolean(d.overload === true || d.overloaded === true || raw.overload === true || raw.overloaded === true || (rn ? overloaded.get(rn) === true : Array.from(overloaded.values()).some(Boolean)))
}

export function shapeError(raw: unknown): readonly [string | null, UnknownRecord, string | null] {
  if (!isRecord(raw)) return [null, {}, "not_a_mapping"]
  const ev = asNonEmptyString(raw.event)
  if (ev === null) return [null, {}, "missing_event"]
  if (raw.data !== undefined && raw.data !== null && !isRecord(raw.data)) return [ev, {}, "bad_data"]
  const d: UnknownRecord = isRecord(raw.data) ? raw.data : {}
  const sev = d.severity === undefined ? null : d.severity
  const err = GATE_EVENT_WORDS.some((w) => ev.includes(w)) && !KNOWN_EVENTS.has(ev) ? "unknown_gate_event"
    : ev === "gate_finding" && !SEVS.has(sev) ? "bad_finding_severity"
    : ev === "prereview_findings" && Object.prototype.hasOwnProperty.call(d, "findings") && typeof d.findings !== "string" && !Array.isArray(d.findings) ? "bad_prereview_findings"
    : null
  return [ev, d, err]
}

const encodeKey = (tag: "i" | "a" | "t" | "u", val: unknown): string =>
  typeof val === "string" ? `${tag}:s:${val}` : typeof val === "number" ? `${tag}:n:${val}` : typeof val === "boolean" ? `${tag}:b:${val}` : `${tag}:j:${JSON.stringify(val)}`

export function decide(events: Iterable<unknown>, repo: string, pr: number, head: string, opts?: GateDecideOptions): GateDecision {
  if (!asNonEmptyString(repo) || asPosInt(pr) === null || !asNonEmptyString(head)) return { verdict: "none", unknown: [], threads: [], rejected: [] }
  const base = opts?.base ?? null, uiVisual = opts?.uiVisual ?? false, attPre = `gate:${repo}#${pr}:${head}`
  const unk: Array<UnknownShapeError> = [], rej: Array<string> = [], outs: Array<string> = [], thrs: Array<string> = []
  const bt = new Set<string>(asNonEmptyString(opts?.builderThread) ? [opts!.builderThread!] : [])
  const bm = new Set<string>(opts?.builderModels ? Array.from(opts.builderModels).map(asNonEmptyString).filter((x): x is string => x !== null) : [])
  const tm = new Map<string, string>(), tb = new Map<string, readonly [string | null, string | null]>(), itemAtt = new Map<unknown, string>()
  const active = new Set<string>(), idxMap = new Map<string, Set<string>>(), overloaded = new Map<string, boolean>()

  const track = (key: string | null, item: unknown, att: string | null, thr: string | null): void => {
    for (const [tag, val] of [["i", item], ["a", att], ["t", thr]] as const) {
      if (val !== null && val !== undefined && val !== "") {
        const tagKey = encodeKey(tag, val)
        if (key === null) { for (const k of idxMap.get(tagKey) ?? []) active.delete(k) }
        else { let set = idxMap.get(tagKey); if (!set) { set = new Set(); idxMap.set(tagKey, set) }; set.add(key) }
      }
    }
    if (key !== null) active.add(key)
  }

  let idx = -1
  for (const raw of events) {
    idx += 1
    const [ev, d, err] = shapeError(raw)
    if (err !== null || ev === null) { unk.push({ index: idx, event: ev, reason: err }); continue }
    const row = raw as UnknownRecord, rRepo = row.repo, rPr = row.pr, rHead = row.head
    const thr = asNonEmptyString(row.thread), item = row.item === undefined ? null : row.item, att = asNonEmptyString(row.attempt), kind = row.kind
    const samePr = rRepo === repo && asPosInt(rPr) === pr, same = samePr && rHead === head
    const effAtt = att ?? (item !== null ? (itemAtt.get(item) ?? null) : null)
    if (item !== null && att) itemAtt.set(item, att)
    if (ev === "runner_health") { trackHealth(row, d, overloaded); continue }
    if (isLoadTimeout(row, d, overloaded)) { track(null, item, effAtt, thr); continue }
    if (ev === "launched" || ev === "attempt_started") {
      const rawModel = asNonEmptyString(row.model)
      if (thr && rawModel) tm.set(thr, rawModel)
      if (thr && (d.base || d.base_sha)) tb.set(thr, [asNonEmptyString(d.base), asNonEmptyString(d.base_sha)])
      if (samePr && (kind === "build" || kind === "fix" || kind === "continue")) { if (thr) bt.add(thr); if (same && rawModel) bm.add(rawModel) }
    }
    const rowBaseOk = !base || !d.base || d.base === base, attOk = att !== null && (att === attPre || att.startsWith(`${attPre}:`))
    if (((ev === "gate_queued" && same) || ((ev === "attempt_started" || ev === "activity_started") && ((same && kind === "gate") || attOk))) && rowBaseOk) {
      track(item !== null ? encodeKey("i", item) : att ? encodeKey("a", att) : encodeKey("u", idx), item, effAtt, thr)
    } else if (ev === "launched" && same && kind === "gate") {
      track(null, item, effAtt, null)
      if (rowBaseOk) track(thr ? encodeKey("t", thr) : item !== null ? encodeKey("i", item) : encodeKey("u", idx), item, effAtt, thr)
    } else if (ev === "attempt_ended" || ev === "job_ended" || ev === "activity_ended") {
      track(null, item, effAtt, thr)
    } else if ((VERDICT_EVS.has(ev) || ev === "gate_finding") && kind !== "prereview") {
      if (!asNonEmptyString(rRepo) || asPosInt(rPr) === null || !asNonEmptyString(rHead)) { unk.push({ index: idx, event: ev, reason: "bad_verdict_target" }); continue }
      if (!same) continue
      let out: string | null = null
      if (ev === "gate_finding") {
        const sev = d.severity, txt = d.text
        const parsed = (sev === undefined || sev === null) && typeof txt === "string" ? parseReply(txt, head, { uiVisual }) : null
        out = sev === "critical" || sev === "major" ? "FAIL" : parsed === "CONFLICT" ? "SPLIT" : parsed === "FAIL" ? "FAIL" : null
      } else {
        const reply = (["reply", "text", "lines"] as const).map((f) => d[f]).find((v) => v !== undefined && v !== null)
        const decl = d.verdict
        if ((reply !== undefined && typeof reply !== "string") || (decl !== undefined && decl !== null && (typeof decl !== "string" || !VERDICTS.has(decl))) || (reply === undefined && (decl === undefined || decl === null))) {
          unk.push({ index: idx, event: ev, reason: "bad_verdict_payload" }); continue
        }
        const parsed = typeof reply === "string" ? parseReply(reply, head, { uiVisual }) : null
        out = parsed === "CONFLICT" ? "SPLIT" : parsed
      }
      if (out === null) continue
      if (!baseOk(base, out, d, thr ? (tb.get(thr) ?? [null, null]) : [null, null])) { rej.push("base_mismatch"); continue }
      const evBt = new Set(bt); const dBt = asNonEmptyString(d.builder_thread); if (dBt) evBt.add(dBt)
      const evBm = new Set(bm); const dBm = asNonEmptyString(d.builder_model); if (dBm) evBm.add(dBm)
      if (Array.isArray(d.builder_models)) for (const m of d.builder_models) { const sm = asNonEmptyString(m); if (sm) evBm.add(sm) }
      const rvs = new Set([d.reviewer_model, row.model, thr ? tm.get(thr) : null].map(asNonEmptyString).map((s) => (s ? vendorOf(s) : null)).filter((v): v is string => v !== null))
      const bvs = new Set(Array.from(evBm).map(vendorOf).filter((v): v is string => v !== null))
      if (thr && evBt.has(thr)) rej.push("same_thread")
      else if (Array.from(rvs).some((v) => bvs.has(v))) rej.push("same_vendor")
      else if (out === "PASS" && bvs.size > 0 && rvs.size === 0) rej.push("unknown_reviewer_vendor")
      else { track(null, item, effAtt, thr); outs.push(out); if (thr && !thrs.includes(thr)) thrs.push(thr) }
    }
  }
  const hasPass = outs.includes("PASS"), hasFail = outs.includes("FAIL"), hasSplit = outs.includes("SPLIT")
  const finalVerdict: GateVerdict = hasSplit || (hasPass && hasFail) ? "SPLIT" : hasFail ? "FAIL" : hasPass ? (active.size > 0 ? "running" : "PASS") : active.size > 0 ? "running" : "none"
  return { verdict: finalVerdict, unknown: unk, threads: thrs, rejected: rej }
}

export function verdict(events: Iterable<unknown>, repo: string, pr: number, head: string, opts?: GateVerdictOptions): GateVerdict {
  const res = decide(events, repo, pr, head, opts); if (opts?.unknown) opts.unknown.push(...res.unknown); return res.verdict
}
export const decideEffect = (...args: Parameters<typeof decide>): Effect.Effect<GateDecision> => Effect.sync(() => decide(...args))
