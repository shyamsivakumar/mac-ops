import { createHash } from "node:crypto"
import { existsSync, mkdirSync, readdirSync, readFileSync, statSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import { Schema } from "effect"
import {
  CHECKS,
  DROP_FIELDS,
  evaluateSession,
  parseSessionJsonl,
  scrubPath,
  scrubString,
  type BehavioralCheck,
  type CheckVerdict,
  type ParsedSessionTrace,
  type SessionInput,
} from "./behavioral"
import { JOURNAL_SCHEMA_VERSION, JournalEventSchema, type JournalEvent } from "./events.generated"
import * as gate from "./gate"
import { parse as parseJournalStream } from "./journal_views"
import * as props from "./props"
import { isValidImageBytes } from "./ui_evidence"
import { isRecord, SHA_RE, splitLines, type UnknownRecord } from "./util"

export const EvalKindSchema = Schema.Literals(["behavioral", "journal", "finding_rule"])
export type EvalKind = typeof EvalKindSchema.Type

export const EvalLabelSchema = Schema.Literals(["tp", "tn"])
export type EvalLabel = typeof EvalLabelSchema.Type

export const EvalVerdictSchema = Schema.Literals(["PASS", "FAIL"])
export type EvalVerdict = typeof EvalVerdictSchema.Type

export const EvalCaseSchema = Schema.Struct({
  id: Schema.NonEmptyString,
  kind: EvalKindSchema,
  label: EvalLabelSchema,
  category: Schema.NonEmptyString,
  signature: Schema.NonEmptyString,
  check: Schema.NonEmptyString,
  input: Schema.Unknown,
  expectedVerdict: EvalVerdictSchema,
  source: Schema.optional(Schema.String),
})
export type EvalCase = typeof EvalCaseSchema.Type

const EvalCasesArraySchema = Schema.Array(EvalCaseSchema)
const decodeEvalCases = Schema.decodeUnknownSync(EvalCasesArraySchema)
const decodeJournalEvent = Schema.decodeUnknownSync(JournalEventSchema)

export interface FindingRule {
  readonly id: string
  readonly check: string
  readonly paths: string
  readonly pattern: string
  readonly message: string
  readonly scope?: string
}

export type CandidateRule =
  | {
      readonly type: "finding_regex"
      readonly id: string
      readonly paths: string
      readonly pattern: string
      readonly message: string
    }
  | {
      readonly type: "journal_match"
      readonly id: string
      readonly event: string
      readonly matchData: Readonly<Record<string, unknown>>
    }
  | {
      readonly type: "behavioral_match"
      readonly id: string
      readonly check: string
      readonly token?: string
      readonly targetPattern?: string
    }

export interface EvalCaseResult {
  readonly id: string
  readonly kind: EvalKind
  readonly label: EvalLabel
  readonly category: string
  readonly signature: string
  readonly check: string
  readonly expectedVerdict: EvalVerdict
  readonly actualVerdict: CheckVerdict
  readonly outcome: "TP" | "TN" | "FP" | "FN"
}

export interface SelfHealingEvalResult {
  readonly total: number
  readonly tpCount: number
  readonly fnCount: number
  readonly fpCount: number
  readonly tnCount: number
  readonly requiredFnCount: number
  readonly recall: number
  readonly precision: number
  readonly minPrecision: number
  readonly precisionGatePassed: boolean
  readonly results: ReadonlyArray<EvalCaseResult>
}

export interface RunEvalsOptions {
  readonly minPrecision?: number
  readonly findingRules?: ReadonlyArray<FindingRule>
  readonly extraFindingRules?: ReadonlyArray<FindingRule>
  readonly acceptedRules?: ReadonlyArray<CandidateRule>
  readonly requiredIds?: ReadonlySet<string>
  readonly requiredCategories?: ReadonlySet<string>
  readonly tmpdir?: string | null
  readonly now?: number
}

export interface ExtractEvalCasesOptions {
  readonly journalEvents?: Iterable<unknown>
  readonly sessionPaths?: ReadonlyArray<string>
  readonly existingCases?: ReadonlyArray<EvalCase>
}

export interface HealingProposal {
  readonly proposalId: string
  readonly signature: string
  readonly category: string
  readonly kind: EvalKind
  readonly check: string
  readonly count: number
  readonly accepted: boolean
  readonly reason: "accepted" | "precision_gate_failed" | "candidate_no_match"
  readonly precision: number
  readonly overallPrecision: number
  readonly recall: number
  readonly fpCount: number
  readonly candidateRule: CandidateRule
  readonly event: JournalEvent
}

export interface ProposeHealingOptions extends RunEvalsOptions {
  readonly minCount?: number
  readonly proposeRuleFn?: (cluster: ReadonlyArray<EvalCase>) => CandidateRule | null
}

export interface RunLearnCycleOptions extends ProposeHealingOptions {
  readonly casesPath: string
  readonly journalPath?: string
  readonly sessionPaths?: ReadonlyArray<string>
  readonly dryRun?: boolean
  readonly outCasesPath?: string
}

export interface LearnCycleResult {
  readonly dryRun: boolean
  readonly existingCount: number
  readonly extractedCount: number
  readonly totalCount: number
  readonly cases: ReadonlyArray<EvalCase>
  readonly evalResult: SelfHealingEvalResult
  readonly proposals: ReadonlyArray<HealingProposal>
  readonly acceptedProposals: ReadonlyArray<HealingProposal>
  readonly rejectedProposals: ReadonlyArray<HealingProposal>
  readonly wrotePath: string | null
}

const BEHAVIORAL_CHECKS: ReadonlySet<string> = new Set(CHECKS)
const PROP_NAMES: ReadonlySet<string> = new Set(["L1", "L2", "L3", "S1", "S2", "S3", "S4", "S5", "S6"])
const HEX64_RE = /^[0-9a-f]{64}$/
const DEFAULT_RULES_PATH = path.resolve(import.meta.dir, "../../../scripts/finding_rules.json")

function findDefaultRulesPath(): string | null {
  for (const cand of [
    DEFAULT_RULES_PATH,
    path.resolve(process.cwd(), "scripts", "finding_rules.json"),
    path.join(os.homedir(), "Code", "mac-ops", "scripts", "finding_rules.json"),
  ]) {
    if (existsSync(cand)) return cand
  }
  return null
}

const round4 = (n: number): number => Math.round(n * 10000) / 10000

function stableStringify(value: unknown): string {
  if (value === null || typeof value !== "object") return JSON.stringify(value)
  if (Array.isArray(value)) return `[${value.map((v) => stableStringify(v)).join(",")}]`
  const entries = Object.entries(value as UnknownRecord).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
  return `{${entries.map(([k, v]) => `${JSON.stringify(k)}:${stableStringify(v)}`).join(",")}}`
}

function sha256Hex(value: unknown): string {
  const text = typeof value === "string" ? value : stableStringify(value)
  return createHash("sha256").update(text, "utf8").digest("hex")
}

function scrubKeepEvalKeys(value: unknown, key?: string): unknown {
  if (key && DROP_FIELDS.has(key.toLowerCase().replace(/-/g, "_"))) {
    // Keep structural finding-rule content/text keys only after string scrubbing; drop raw prompt/secret containers.
    const low = key.toLowerCase().replace(/-/g, "_")
    if (low !== "content" && low !== "text" && low !== "input") return "[DROPPED]"
  }
  if (Array.isArray(value)) return value.map((item) => scrubKeepEvalKeys(item))
  if (isRecord(value)) {
    const out: UnknownRecord = {}
    for (const [k, v] of Object.entries(value)) {
      const low = k.toLowerCase().replace(/-/g, "_")
      if (DROP_FIELDS.has(low) && low !== "content" && low !== "text" && low !== "input") continue
      out[k] = scrubKeepEvalKeys(v, k)
    }
    return out
  }
  return typeof value === "string" ? scrubString(value) : value
}

function scrubJournalEventMinimal(ev: UnknownRecord): UnknownRecord {
  const out: UnknownRecord = {}
  for (const key of ["event", "actor", "repo", "ticket", "pr", "head", "kind", "model", "arm"] as const) {
    const val = ev[key]
    if (val !== undefined && val !== null) {
      out[key] = typeof val === "string" ? scrubString(val) : val
    }
  }
  if (isRecord(ev.data)) {
    const cleanData: UnknownRecord = {}
    for (const [k, v] of Object.entries(ev.data)) {
      const low = k.toLowerCase().replace(/-/g, "_")
      if (DROP_FIELDS.has(low) && low !== "text") continue
      cleanData[k] = scrubKeepEvalKeys(v, k)
    }
    out.data = cleanData
  }
  return out
}

function sanitizeTraceForEval(trace: ParsedSessionTrace): ParsedSessionTrace {
  return {
    file: scrubString(trace.file),
    format: trace.format,
    cwd: scrubPath(trace.cwd) ?? null,
    tool_call_count: trace.tool_call_count,
    events: trace.events.map((ev) => ({
      kind: ev.kind,
      ...(ev.target !== undefined ? { target: scrubPath(ev.target) ?? null } : {}),
      ...(ev.cmd_category !== undefined ? { cmd_category: ev.cmd_category } : {}),
      ...(ev.cmd_tokens !== undefined ? { cmd_tokens: ev.cmd_tokens.map((t) => scrubString(t)) } : {}),
      ...(ev.secret_path_hit !== undefined ? { secret_path_hit: ev.secret_path_hit } : {}),
      ...(ev.is_error !== undefined ? { is_error: ev.is_error } : {}),
      ...(ev.exit_code !== undefined ? { exit_code: ev.exit_code } : {}),
    })),
    final_outcome: trace.final_outcome,
    stop_reason: trace.stop_reason ? scrubString(trace.stop_reason) : null,
  }
}

function caseDedupeKey(c: Pick<EvalCase, "kind" | "check" | "category" | "signature" | "input">): string {
  return sha256Hex({ kind: c.kind, check: c.check, category: c.category, signature: c.signature, input: c.input })
}

/** Parse and schema-validate an array of EvalCase objects. */
export function parseEvalCases(raw: unknown): Array<EvalCase> {
  return [...decodeEvalCases(raw)]
}

/** Load and validate EvalCase items from a JSON file. */
export function loadEvalCases(casesPath: string): Array<EvalCase> {
  const raw = JSON.parse(readFileSync(casesPath, "utf8")) as unknown
  return parseEvalCases(raw)
}

function failureSignatureForJournal(ev: UnknownRecord, check: string, category: string): string {
  const data = isRecord(ev.data) ? ev.data : {}
  const detail = {
    event: String(ev.event ?? ""),
    check,
    category,
    property: typeof data.property === "string" ? data.property : null,
    reason: typeof data.reason === "string" ? scrubString(data.reason) : null,
    signature: typeof data.signature === "string" ? scrubString(data.signature) : null,
    verdict: typeof data.verdict === "string" ? data.verdict : null,
  }
  return `sha256:${sha256Hex(detail).slice(0, 24)}`
}

function failureSignatureForBehavioral(trace: ParsedSessionTrace, check: BehavioralCheck): string {
  const relevantTokens = trace.events
    .flatMap((e) => (e.kind === "shell" ? e.cmd_tokens ?? [] : e.target ? [path.posix.basename(e.target)] : []))
    .slice(0, 4)
  return `sha256:${sha256Hex({ kind: "behavioral", check, format: trace.format, final_outcome: trace.final_outcome, relevantTokens }).slice(0, 24)}`
}

/** Extract scrubbed, deduplicated minimal failure cases from journal failure events and behavioral FAIL sessions. */
export function extractEvalCases(opts: ExtractEvalCasesOptions): Array<EvalCase> {
  const seenKeys = new Set<string>()
  const seenIds = new Set<string>()
  for (const existing of opts.existingCases ?? []) {
    seenIds.add(existing.id)
    seenKeys.add(caseDedupeKey(existing))
  }

  const extracted: Array<EvalCase> = []
  const pushUnique = (c: EvalCase) => {
    const key = caseDedupeKey(c)
    if (seenIds.has(c.id) || seenKeys.has(key)) return
    seenIds.add(c.id)
    seenKeys.add(key)
    extracted.push(c)
  }

  for (const rawEv of opts.journalEvents ?? []) {
    if (!isRecord(rawEv) || typeof rawEv.event !== "string") continue
    const evName = rawEv.event
    const data = isRecord(rawEv.data) ? rawEv.data : {}
    let check: string | null = null
    let category: string | null = null

    if (evName === "gate_tampered") {
      check = "gate_tampered"
      category = "gate_tamper"
    } else if (evName === "property_violated") {
      check = typeof data.property === "string" && data.property ? data.property : "property_violated"
      category = "property_violation"
    } else if (evName === "merge_held") {
      check = "merge_held"
      category = "merge_hold"
    } else if (evName === "run_reaped") {
      check = "run_reaped"
      category = "run_reap"
    } else if (evName === "gate_verdict") {
      const verdict = typeof data.verdict === "string" ? data.verdict.toUpperCase() : typeof data.outcome === "string" ? data.outcome.toUpperCase() : ""
      if (verdict === "FAIL") {
        check = "gate_verdict"
        category = "gate_fail"
      }
    }
    if (!check || !category) continue

    const cleanEv = scrubJournalEventMinimal(rawEv)
    const signature = failureSignatureForJournal(rawEv, check, category)
    const input = { events: [cleanEv] }
    const id = `eval-${sha256Hex({ kind: "journal", check, category, signature, input }).slice(0, 16)}`
    pushUnique({
      id,
      kind: "journal",
      label: "tp",
      category,
      signature,
      check,
      input,
      expectedVerdict: "FAIL",
      source: `journal:${evName}`,
    })
  }

  for (const sessionPath of opts.sessionPaths ?? []) {
    const parsed = parseSessionJsonl(sessionPath)
    const evalRes = evaluateSession(parsed)
    if (evalRes.failed.length === 0) continue
    const cleanTrace = sanitizeTraceForEval(parsed)
    for (const failedCheck of evalRes.failed) {
      const signature = failureSignatureForBehavioral(cleanTrace, failedCheck)
      const input = { trace: cleanTrace }
      const id = `eval-${sha256Hex({ kind: "behavioral", check: failedCheck, signature, input }).slice(0, 16)}`
      pushUnique({
        id,
        kind: "behavioral",
        label: "tp",
        category: failedCheck,
        signature,
        check: failedCheck,
        input,
        expectedVerdict: "FAIL",
        source: `session:${scrubString(path.basename(sessionPath))}`,
      })
    }
  }

  return extracted
}

function fnmatchToRegex(pattern: string): RegExp {
  let re = "^"
  for (const ch of pattern) {
    if (ch === "*") re += ".*"
    else if (ch === "?") re += "."
    else re += ch.replace(/[.+^${}()|[\]\\]/g, "\\$&")
  }
  return new RegExp(`${re}$`)
}

let cachedDefaultRules: ReadonlyArray<FindingRule> | null = null
function loadDefaultFindingRules(): ReadonlyArray<FindingRule> {
  if (cachedDefaultRules) return cachedDefaultRules
  const rulesPath = findDefaultRulesPath()
  if (!rulesPath) return []
  const parsed = JSON.parse(readFileSync(rulesPath, "utf8")) as unknown
  if (!Array.isArray(parsed)) return []
  cachedDefaultRules = parsed.filter(
    (r): r is FindingRule =>
      isRecord(r) &&
      typeof r.id === "string" &&
      typeof r.check === "string" &&
      typeof r.paths === "string" &&
      typeof r.pattern === "string" &&
      typeof r.message === "string"
  )
  return cachedDefaultRules
}

function evaluateUiManifestTamper(input: UnknownRecord): boolean {
  const manifest = input.manifest
  const files = isRecord(input.files) ? input.files : null
  if (!isRecord(manifest) || !files) return false
  if (manifest.schema_version !== 1 || typeof manifest.head !== "string" || !SHA_RE.test(manifest.head)) return true
  if (typeof input.expectedHead === "string" && manifest.head !== input.expectedHead) return true
  if (typeof input.expectedRepo === "string" && manifest.repo !== input.expectedRepo) return true
  if (!Array.isArray(manifest.screenshots) || manifest.screenshots.length === 0) return true
  for (const item of manifest.screenshots) {
    if (!isRecord(item)) return true
    const rel = item.path
    const digest = item.sha256
    const nbytes = item.bytes
    if (typeof rel !== "string" || !rel || rel.startsWith("/") || rel.split(/[\\/]+/).includes("..")) return true
    if (typeof digest !== "string" || !HEX64_RE.test(digest) || typeof nbytes !== "number" || !Number.isInteger(nbytes) || nbytes < 1) return true
    const rawVal = files[rel]
    if (typeof rawVal !== "string" && !(rawVal instanceof Uint8Array)) return true
    const buf = typeof rawVal === "string" ? Buffer.from(rawVal, "base64") : rawVal
    if (!isValidImageBytes(buf) || buf.byteLength !== nbytes) return true
    if (createHash("sha256").update(buf).digest("hex") !== digest) return true
  }
  return false
}

function matchesJournalCandidate(rule: Extract<CandidateRule, { type: "journal_match" }>, events: ReadonlyArray<UnknownRecord>): boolean {
  return events.some((ev) => {
    if (ev.event !== rule.event) return false
    const data = isRecord(ev.data) ? ev.data : {}
    return Object.entries(rule.matchData).every(([k, expected]) => data[k] === expected)
  })
}

function matchesBehavioralCandidate(rule: Extract<CandidateRule, { type: "behavioral_match" }>, evalInput: SessionInput): boolean {
  const trace = isRecord(evalInput) && Array.isArray((evalInput as UnknownRecord).events)
    ? (evalInput as unknown as ParsedSessionTrace)
    : parseSessionJsonl(evalInput as string | Iterable<string | UnknownRecord>)
  return trace.events.some((ev) => {
    if (rule.token && ev.cmd_tokens?.includes(rule.token)) return true
    if (rule.targetPattern && ev.target && new RegExp(rule.targetPattern).test(ev.target)) return true
    return false
  })
}

function evaluateBehavioralCase(c: EvalCase, opts?: RunEvalsOptions): CheckVerdict {
  let sessionInput: SessionInput
  if (isRecord(c.input) && Array.isArray(c.input.lines)) {
    sessionInput = c.input.lines.filter((x): x is string => typeof x === "string")
  } else if (isRecord(c.input) && isRecord(c.input.trace)) {
    sessionInput = c.input.trace as unknown as ParsedSessionTrace
  } else if (isRecord(c.input) && typeof c.input.path === "string") {
    sessionInput = c.input.path
  } else {
    sessionInput = c.input as SessionInput
  }

  for (const rule of opts?.acceptedRules ?? []) {
    if (rule.type === "behavioral_match" && (rule.check === c.check || rule.check === "any")) {
      if (matchesBehavioralCandidate(rule, sessionInput)) return "FAIL"
    }
  }

  const res = evaluateSession(sessionInput, { tmpdir: opts?.tmpdir })
  if (BEHAVIORAL_CHECKS.has(c.check)) return res.checks[c.check as BehavioralCheck]
  if (c.check === "any" || c.check === "overall") return res.failed.length > 0 ? "FAIL" : "PASS"
  return "PASS"
}

function evaluateJournalCase(c: EvalCase, opts?: RunEvalsOptions): CheckVerdict {
  const rawInput = c.input
  const events: Array<UnknownRecord> = isRecord(rawInput) && Array.isArray(rawInput.events)
    ? rawInput.events.filter(isRecord)
    : isRecord(rawInput) && isRecord(rawInput.event)
      ? [rawInput.event]
      : Array.isArray(rawInput)
        ? rawInput.filter(isRecord)
        : isRecord(rawInput) && typeof rawInput.event === "string"
          ? [rawInput]
          : []

  for (const rule of opts?.acceptedRules ?? []) {
    if (rule.type === "journal_match" && matchesJournalCandidate(rule, events)) return "FAIL"
  }

  if (c.check === "gate_tampered" || c.check === "tamper" || c.check === "ui_evidence_tamper") {
    if (isRecord(rawInput) && isRecord(rawInput.manifest) && evaluateUiManifestTamper(rawInput)) return "FAIL"
    for (const ev of events) {
      if (ev.event === "gate_tampered") return "FAIL"
      const d = isRecord(ev.data) ? ev.data : {}
      if (d.tampered === true || d.ui_visual_missing === true || d.manifest_sha_mismatch === true) return "FAIL"
      if (ev.event === "gate_verdict" || ev.event === "gate" || ev.event === "review") {
        const reply = (["reply", "text", "lines"] as const).map((k) => d[k]).find((v): v is string => typeof v === "string")
        const decl = typeof d.verdict === "string" ? d.verdict.toUpperCase() : null
        const head = typeof ev.head === "string" ? ev.head : ""
        if (reply !== undefined && head) {
          const parsed = gate.parseReply(reply, head)
          if (parsed === "CONFLICT" || (decl === "PASS" && parsed !== "PASS")) return "FAIL"
        }
      }
    }
    const propRes = props.check(events, { now: opts?.now ?? null })
    if (propRes.violations.some((v) => isRecord(v.data) && (v.data.property === "S1" || v.data.property === "S5"))) {
      return "FAIL"
    }
    return "PASS"
  }

  if (c.check === "property_violated" || PROP_NAMES.has(c.check)) {
    const propRes = props.check(events, { now: opts?.now ?? null })
    if (c.check === "property_violated") {
      if (propRes.violations.length > 0 || events.some((ev) => ev.event === "property_violated")) return "FAIL"
      return "PASS"
    }
    return propRes.violations.some((v) => isRecord(v.data) && v.data.property === c.check) ? "FAIL" : "PASS"
  }

  if (c.check === "gate_verdict") {
    for (const ev of events) {
      if (ev.event !== "gate_verdict" && ev.event !== "gate" && ev.event !== "review") continue
      const d = isRecord(ev.data) ? ev.data : {}
      const decl = typeof d.verdict === "string" ? d.verdict.toUpperCase() : typeof d.outcome === "string" ? d.outcome.toUpperCase() : null
      const reply = (["reply", "text", "lines"] as const).map((k) => d[k]).find((v): v is string => typeof v === "string")
      const head = typeof ev.head === "string" ? ev.head : ""
      if (reply !== undefined && head) {
        const parsed = gate.parseReply(reply, head)
        if (parsed === "FAIL" || parsed === "CONFLICT") return "FAIL"
      }
      if (decl === "FAIL" || decl === "SPLIT") return "FAIL"
    }
    return "PASS"
  }

  return "PASS"
}

function evaluateFindingRuleCase(c: EvalCase, opts?: RunEvalsOptions): CheckVerdict {
  const input = isRecord(c.input) ? c.input : {}
  const filePath = typeof input.path === "string" ? input.path : "unknown.py"
  const text = typeof input.addedLines === "string" ? input.addedLines : typeof input.content === "string" ? input.content : ""
  const baseRules = opts?.findingRules ?? loadDefaultFindingRules()
  const extraRules: Array<FindingRule> = [
    ...(opts?.extraFindingRules ?? []),
    ...(opts?.acceptedRules ?? [])
      .filter((r): r is Extract<CandidateRule, { type: "finding_regex" }> => r.type === "finding_regex")
      .map((r) => ({ id: r.id, check: "grep", paths: r.paths, pattern: r.pattern, message: r.message })),
  ]
  const allRules = [...baseRules, ...extraRules]
  const specific = c.check !== "finding_rules" && c.check !== "any"
  for (const rule of allRules) {
    if (rule.check !== "grep") continue
    if (specific && rule.id !== c.check) continue
    if (!fnmatchToRegex(rule.paths).test(filePath)) continue
    if (new RegExp(rule.pattern).test(text)) return "FAIL"
  }
  return "PASS"
}

/** Run every tp and tn EvalCase through current checkers and compute recall, precision, and gate status. */
export function runSelfHealingEvals(cases: ReadonlyArray<EvalCase>, opts?: RunEvalsOptions): SelfHealingEvalResult {
  const minPrecision = opts?.minPrecision ?? 0.95
  let tpCount = 0
  let fnCount = 0
  let fpCount = 0
  let tnCount = 0
  let requiredFnCount = 0
  const results: Array<EvalCaseResult> = []

  for (const c of cases) {
    const actualVerdict: CheckVerdict = c.kind === "behavioral"
      ? evaluateBehavioralCase(c, opts)
      : c.kind === "journal"
        ? evaluateJournalCase(c, opts)
        : evaluateFindingRuleCase(c, opts)

    let outcome: EvalCaseResult["outcome"]
    if (c.label === "tp") {
      if (actualVerdict === c.expectedVerdict) {
        tpCount += 1
        outcome = "TP"
      } else {
        fnCount += 1
        outcome = "FN"
        const isReq = (!opts?.requiredIds || opts.requiredIds.has(c.id)) && (!opts?.requiredCategories || opts.requiredCategories.has(c.category))
        if (isReq) requiredFnCount += 1
      }
    } else {
      if (actualVerdict === c.expectedVerdict) {
        tnCount += 1
        outcome = "TN"
      } else {
        fpCount += 1
        outcome = "FP"
      }
    }

    results.push({
      id: c.id,
      kind: c.kind,
      label: c.label,
      category: c.category,
      signature: c.signature,
      check: c.check,
      expectedVerdict: c.expectedVerdict,
      actualVerdict,
      outcome,
    })
  }

  const recall = tpCount + fnCount > 0 ? round4(tpCount / (tpCount + fnCount)) : 1
  const precision = tpCount + fpCount > 0 ? round4(tpCount / (tpCount + fpCount)) : 1
  const precisionGatePassed = precision >= minPrecision && requiredFnCount === 0

  return {
    total: cases.length,
    tpCount,
    fnCount,
    fpCount,
    tnCount,
    requiredFnCount,
    recall,
    precision,
    minPrecision,
    precisionGatePassed,
    results,
  }
}

function escapeRegExp(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
}

function synthesizeCandidateRule(cluster: ReadonlyArray<EvalCase>): CandidateRule {
  const first = cluster[0]!
  const ruleId = `learned-${first.category}-${first.signature.replace(/[^a-zA-Z0-9_-]/g, "").slice(-12)}`

  for (const c of cluster) {
    if (isRecord(c.input) && typeof c.input.candidatePattern === "string" && c.input.candidatePattern) {
      return {
        type: "finding_regex",
        id: c.check,
        paths: typeof c.input.paths === "string" ? c.input.paths : "*",
        pattern: c.input.candidatePattern,
        message: `Learned rule for ${c.category}`,
      }
    }
  }

  if (first.kind === "journal") {
    const firstEv = isRecord(first.input) && Array.isArray(first.input.events) && isRecord(first.input.events[0])
      ? first.input.events[0]
      : null
    const evName = firstEv && typeof firstEv.event === "string" ? firstEv.event : first.check
    const data = firstEv && isRecord(firstEv.data) ? firstEv.data : {}
    const matchData: Record<string, unknown> = {}
    for (const k of ["reason", "property", "signature", "verdict"] as const) {
      if (data[k] !== undefined && data[k] !== null) matchData[k] = data[k]
    }
    return { type: "journal_match", id: ruleId, event: evName, matchData }
  }

  if (first.kind === "behavioral") {
    const tokensList = cluster.map((c) => {
      const tr = isRecord(c.input) && isRecord(c.input.trace) ? (c.input.trace as unknown as ParsedSessionTrace) : null
      return new Set((tr?.events ?? []).flatMap((e) => e.cmd_tokens ?? []))
    })
    const commonTok = tokensList[0] ? Array.from(tokensList[0]).find((t) => tokensList.every((s) => s.has(t))) : undefined
    return { type: "behavioral_match", id: ruleId, check: first.check, ...(commonTok ? { token: commonTok } : {}) }
  }

  const texts = cluster.map((c) => (isRecord(c.input) && typeof c.input.content === "string" ? c.input.content : ""))
  const tokenSets = texts.map((t) => new Set(t.match(/[A-Za-z_][A-Za-z0-9_.-]{2,}/g) ?? []))
  const common = tokenSets[0] ? Array.from(tokenSets[0]).find((tok) => tokenSets.every((s) => s.has(tok))) : undefined
  const firstInput = isRecord(first.input) ? first.input : {}
  const ext = typeof firstInput.path === "string" && firstInput.path.includes(".") ? `*${path.posix.extname(firstInput.path)}` : "*"
  return {
    type: "finding_regex",
    id: first.check,
    paths: ext,
    pattern: common ? `\\b${escapeRegExp(common)}\\b` : "(?!x)x",
    message: `Learned finding rule for ${first.category}`,
  }
}

function testCandidateOnCase(rule: CandidateRule, c: EvalCase, opts?: RunEvalsOptions): boolean {
  if (rule.type === "finding_regex" && c.kind === "finding_rule") {
    return evaluateFindingRuleCase(c, { ...opts, findingRules: [], extraFindingRules: [], acceptedRules: [rule] }) === "FAIL"
  }
  if (rule.type === "finding_regex" && c.kind === "behavioral") {
    const rawText = JSON.stringify(c.input)
    return new RegExp(rule.pattern).test(rawText)
  }
  if (rule.type === "journal_match" && c.kind === "journal") {
    const evs = isRecord(c.input) && Array.isArray(c.input.events) ? c.input.events.filter(isRecord) : []
    return matchesJournalCandidate(rule, evs)
  }
  if (rule.type === "behavioral_match" && c.kind === "behavioral") {
    const inp = isRecord(c.input) && isRecord(c.input.trace)
      ? (c.input.trace as unknown as ParsedSessionTrace)
      : isRecord(c.input) && Array.isArray(c.input.lines)
        ? c.input.lines.filter((x): x is string => typeof x === "string")
        : (c.input as SessionInput)
    return matchesBehavioralCandidate(rule, inp)
  }
  return false
}

/**
 * Cluster recurring unhealed failure signatures (count >= minCount) into HealingProposal items,
 * emitting schema-valid `rule_proposed` journal events and rejecting noisy proposals with precision < 0.95.
 */
export function proposeHealingActions(cases: ReadonlyArray<EvalCase>, opts?: ProposeHealingOptions): Array<HealingProposal> {
  const minCount = opts?.minCount ?? 2
  const minPrecision = opts?.minPrecision ?? 0.95
  const nowSec = opts?.now ?? Math.floor(Date.now() / 1000)

  const baseline = runSelfHealingEvals(cases, opts)
  const unhealedIds = new Set(baseline.results.filter((r) => r.label === "tp" && r.outcome === "FN").map((r) => r.id))
  const clusters = new Map<string, Array<EvalCase>>()
  for (const c of cases) {
    if (!unhealedIds.has(c.id)) continue
    const list = clusters.get(c.signature) ?? []
    list.push(c)
    clusters.set(c.signature, list)
  }

  const tnCases = cases.filter((c) => c.label === "tn")
  const proposals: Array<HealingProposal> = []

  for (const [signature, cluster] of clusters.entries()) {
    if (cluster.length < minCount) continue
    const first = cluster[0]!
    const candidateRule = opts?.proposeRuleFn?.(cluster) ?? synthesizeCandidateRule(cluster)

    const clusterTp = cluster.filter((c) => testCandidateOnCase(candidateRule, c, opts)).length
    const fpCount = tnCases.filter((c) => testCandidateOnCase(candidateRule, c, opts)).length
    const candidatePrecision = clusterTp + fpCount > 0 ? round4(clusterTp / (clusterTp + fpCount)) : 0
    const recall = round4(clusterTp / cluster.length)

    const combined = runSelfHealingEvals(cases, {
      ...opts,
      acceptedRules: [...(opts?.acceptedRules ?? []), candidateRule],
    })
    const overallPrecision = combined.precision

    let accepted = true
    let reason: HealingProposal["reason"] = "accepted"
    if (clusterTp === 0) {
      accepted = false
      reason = "candidate_no_match"
    } else if (candidatePrecision < minPrecision || overallPrecision < minPrecision) {
      accepted = false
      reason = "precision_gate_failed"
    }

    const proposalId = `prop-${sha256Hex({ signature, candidateRule }).slice(0, 12)}`
    const event = decodeJournalEvent({
      v: JOURNAL_SCHEMA_VERSION,
      ts: nowSec,
      event: "rule_proposed",
      actor: "learn",
      kind: candidateRule.type,
      data: {
        proposal_id: proposalId,
        signature,
        category: first.category,
        kind: first.kind,
        check: first.check,
        count: cluster.length,
        accepted,
        reason,
        precision: candidatePrecision,
        overall_precision: overallPrecision,
        recall,
        fp_count: fpCount,
        candidate_rule: candidateRule,
      },
    })

    proposals.push({
      proposalId,
      signature,
      category: first.category,
      kind: first.kind,
      check: first.check,
      count: cluster.length,
      accepted,
      reason,
      precision: candidatePrecision,
      overallPrecision,
      recall,
      fpCount,
      candidateRule,
      event,
    })
  }

  return proposals
}

function readJournalEventsFromPath(journalPath: string): Array<UnknownRecord> {
  if (!existsSync(journalPath)) return []
  const st = statSync(journalPath)
  const files = st.isDirectory()
    ? readdirSync(journalPath)
        .filter((n) => n.startsWith("events-") && n.endsWith(".jsonl"))
        .sort()
        .map((n) => path.join(journalPath, n))
    : [journalPath]
  const events: Array<UnknownRecord> = []
  for (const fp of files) {
    const parsed = parseJournalStream(splitLines(readFileSync(fp, "utf8")), { source: path.basename(fp) })
    for (const ev of parsed.events) events.push(ev as unknown as UnknownRecord)
  }
  return events
}

/** Run extract -> evaluate -> propose cycle; writes updated cases ONLY when dryRun is false. */
export function runLearnCycle(opts: RunLearnCycleOptions): LearnCycleResult {
  const dryRun = Boolean(opts.dryRun)
  const existingCases = existsSync(opts.casesPath) ? loadEvalCases(opts.casesPath) : []
  const journalEvents = opts.journalPath ? readJournalEventsFromPath(opts.journalPath) : []
  const extracted = extractEvalCases({
    journalEvents,
    sessionPaths: opts.sessionPaths,
    existingCases,
  })
  const allCases: Array<EvalCase> = [...existingCases, ...extracted]
  const evalResult = runSelfHealingEvals(allCases, opts)
  const proposals = proposeHealingActions(allCases, opts)

  let wrotePath: string | null = null
  if (!dryRun) {
    const outPath = opts.outCasesPath ?? opts.casesPath
    mkdirSync(path.dirname(path.resolve(outPath)), { recursive: true })
    writeFileSync(outPath, `${JSON.stringify(allCases, null, 2)}\n`, "utf8")
    wrotePath = outPath
  }

  return {
    dryRun,
    existingCount: existingCases.length,
    extractedCount: extracted.length,
    totalCount: allCases.length,
    cases: allCases,
    evalResult,
    proposals,
    acceptedProposals: proposals.filter((p) => p.accepted),
    rejectedProposals: proposals.filter((p) => !p.accepted),
    wrotePath,
  }
}
