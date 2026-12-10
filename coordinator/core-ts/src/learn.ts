import { existsSync, readFileSync } from "node:fs"
import path from "node:path"
import { Schema } from "effect"
import { CHECKS, evaluateSession, type BehavioralCheck, type CheckVerdict, type ParsedSessionTrace, type SessionInput } from "./behavioral"
import { globToRegExp, validateFindingRule, type FindingRule } from "./ci"
import * as gate from "./gate"
import * as props from "./props"
import { verifyManifestObject } from "./ui_evidence"
import { isRecord, resolveRepoRoot, type UnknownRecord } from "./util"

export const EvalKindSchema = Schema.Literals(["behavioral", "journal", "finding_rule"])
export type EvalKind = typeof EvalKindSchema.Type
export const EvalLabelSchema = Schema.Literals(["tp", "tn"])
export type EvalLabel = typeof EvalLabelSchema.Type
export const EvalVerdictSchema = Schema.Literals(["PASS", "FAIL"])
export type EvalVerdict = typeof EvalVerdictSchema.Type
export const EvalCaseSchema = Schema.Struct({
  id: Schema.NonEmptyString, kind: EvalKindSchema, label: EvalLabelSchema, category: Schema.NonEmptyString,
  signature: Schema.NonEmptyString, check: Schema.NonEmptyString, input: Schema.Unknown, expectedVerdict: EvalVerdictSchema, source: Schema.optional(Schema.String)
})
export type EvalCase = typeof EvalCaseSchema.Type
export interface EvalCaseResult { readonly id: string; readonly kind: EvalKind; readonly label: EvalLabel; readonly category: string; readonly signature: string; readonly check: string; readonly expectedVerdict: EvalVerdict; readonly actualVerdict: CheckVerdict; readonly outcome: "TP" | "TN" | "FP" | "FN" }
export interface SelfHealingEvalResult { readonly total: number; readonly tpCount: number; readonly fnCount: number; readonly fpCount: number; readonly tnCount: number; readonly requiredFnCount: number; readonly recall: number; readonly precision: number; readonly minPrecision: number; readonly precisionGatePassed: boolean; readonly results: ReadonlyArray<EvalCaseResult> }
export interface RunEvalsOptions { readonly minPrecision?: number; readonly findingRules?: ReadonlyArray<FindingRule>; readonly extraFindingRules?: ReadonlyArray<FindingRule>; readonly requiredIds?: ReadonlySet<string>; readonly requiredCategories?: ReadonlySet<string>; readonly tmpdir?: string | null; readonly now?: number }

const decodeEvalCases = Schema.decodeUnknownSync(Schema.Array(EvalCaseSchema))
const BEHAVIORAL_CHECKS: ReadonlySet<string> = new Set(CHECKS)
const PROP_NAMES: ReadonlySet<string> = new Set(["L1", "L2", "L3", "S1", "S2", "S3", "S4", "S5", "S6"])
const round4 = (n: number) => Math.round(n * 10000) / 10000
export const parseEvalCases = (raw: unknown): Array<EvalCase> => [...decodeEvalCases(raw)]
export const loadEvalCases = (casesPath: string): Array<EvalCase> => parseEvalCases(JSON.parse(readFileSync(casesPath, "utf8")) as unknown)

let cachedDefaultRules: ReadonlyArray<FindingRule> | null = null
function loadDefaultFindingRules(): ReadonlyArray<FindingRule> {
  if (cachedDefaultRules) return cachedDefaultRules
  const rulesPath = path.join(resolveRepoRoot(), "scripts", "finding_rules.json")
  if (!existsSync(rulesPath)) return []
  const parsed = JSON.parse(readFileSync(rulesPath, "utf8")) as unknown
  return Array.isArray(parsed) ? (cachedDefaultRules = parsed.map(validateFindingRule)) : []
}

function evaluateBehavioralCase(c: EvalCase, opts?: RunEvalsOptions): CheckVerdict {
  const inp = isRecord(c.input) && Array.isArray(c.input.lines) ? c.input.lines.filter((x): x is string => typeof x === "string")
    : isRecord(c.input) && isRecord(c.input.trace) ? (c.input.trace as unknown as ParsedSessionTrace)
    : isRecord(c.input) && typeof c.input.path === "string" ? c.input.path : (c.input as SessionInput)
  const res = evaluateSession(inp, { tmpdir: opts?.tmpdir })
  return BEHAVIORAL_CHECKS.has(c.check) ? res.checks[c.check as BehavioralCheck] : c.check === "any" || c.check === "overall" ? (res.failed.length > 0 ? "FAIL" : "PASS") : "PASS"
}

function evaluateJournalCase(c: EvalCase, opts?: RunEvalsOptions): CheckVerdict {
  const raw = c.input
  const events: Array<UnknownRecord> = isRecord(raw) && Array.isArray(raw.events) ? raw.events.filter(isRecord)
    : isRecord(raw) && isRecord(raw.event) ? [raw.event] : Array.isArray(raw) ? raw.filter(isRecord) : isRecord(raw) && typeof raw.event === "string" ? [raw] : []
  const checkReplyFail = (ev: UnknownRecord, failOnRegularFail: boolean): boolean => {
    const d = isRecord(ev.data) ? ev.data : {}, reply = (["reply", "text", "lines"] as const).map((k) => d[k]).find((v): v is string => typeof v === "string")
    const decl = typeof d.verdict === "string" ? d.verdict.toUpperCase() : typeof d.outcome === "string" ? d.outcome.toUpperCase() : null
    const head = typeof ev.head === "string" ? ev.head : ""
    if (reply !== undefined && head) {
      const parsed = gate.parseReply(reply, head)
      if (parsed === "CONFLICT" || (failOnRegularFail && parsed === "FAIL") || (!failOnRegularFail && decl === "PASS" && parsed !== "PASS")) return true
    }
    return failOnRegularFail && (decl === "FAIL" || decl === "SPLIT")
  }
  if (c.check === "gate_tampered" || c.check === "tamper" || c.check === "ui_evidence_tamper") {
    if (isRecord(raw) && isRecord(raw.manifest) && isRecord(raw.files)) {
      const expectedHead = typeof raw.expectedHead === "string" ? raw.expectedHead : typeof raw.manifest.head === "string" ? raw.manifest.head : ""
      if (!verifyManifestObject(raw.manifest, raw.files as Readonly<Record<string, string | Uint8Array>>, { expectedHead, expectedRepo: typeof raw.expectedRepo === "string" ? raw.expectedRepo : undefined }).ok) return "FAIL"
    }
    for (const ev of events) {
      const d = isRecord(ev.data) ? ev.data : {}
      if (ev.event === "gate_tampered" || d.tampered === true || d.ui_visual_missing === true || d.manifest_sha_mismatch === true) return "FAIL"
      if ((ev.event === "gate_verdict" || ev.event === "gate" || ev.event === "review") && checkReplyFail(ev, false)) return "FAIL"
    }
    return props.check(events, { now: opts?.now ?? null }).violations.some((v) => isRecord(v.data) && (v.data.property === "S1" || v.data.property === "S5")) ? "FAIL" : "PASS"
  }
  if (c.check === "property_violated" || PROP_NAMES.has(c.check)) {
    const propRes = props.check(events, { now: opts?.now ?? null })
    return c.check === "property_violated"
      ? (propRes.violations.length > 0 || events.some((ev) => ev.event === "property_violated") ? "FAIL" : "PASS")
      : (propRes.violations.some((v) => isRecord(v.data) && v.data.property === c.check) ? "FAIL" : "PASS")
  }
  if (c.check === "gate_verdict") return events.some((ev) => (ev.event === "gate_verdict" || ev.event === "gate" || ev.event === "review") && checkReplyFail(ev, true)) ? "FAIL" : "PASS"
  return "PASS"
}

function evaluateFindingRuleCase(c: EvalCase, opts?: RunEvalsOptions): CheckVerdict {
  const inp = isRecord(c.input) ? c.input : {}, filePath = typeof inp.path === "string" ? inp.path : "unknown.py"
  const text = typeof inp.addedLines === "string" ? inp.addedLines : typeof inp.content === "string" ? inp.content : ""
  const specific = c.check !== "finding_rules" && c.check !== "any"
  for (const rule of [...(opts?.findingRules ?? loadDefaultFindingRules()), ...(opts?.extraFindingRules ?? [])]) {
    if (rule.check !== "grep" || !rule.paths || !rule.pattern || (specific && rule.id !== c.check)) continue
    if (globToRegExp(rule.paths).test(filePath) && new RegExp(rule.pattern).test(text)) return "FAIL"
  }
  return "PASS"
}

/** Run every tp and tn EvalCase through current checkers and compute recall, precision, and gate status. */
export function runSelfHealingEvals(cases: ReadonlyArray<EvalCase>, opts?: RunEvalsOptions): SelfHealingEvalResult {
  const minPrecision = opts?.minPrecision ?? 0.95
  let tpCount = 0, fnCount = 0, fpCount = 0, tnCount = 0, requiredFnCount = 0
  const results = cases.map((c): EvalCaseResult => {
    const actualVerdict = c.kind === "behavioral" ? evaluateBehavioralCase(c, opts) : c.kind === "journal" ? evaluateJournalCase(c, opts) : evaluateFindingRuleCase(c, opts)
    const hit = actualVerdict === c.expectedVerdict
    const outcome: EvalCaseResult["outcome"] = c.label === "tp" ? (hit ? (tpCount += 1, "TP") : (fnCount += 1, (!opts?.requiredIds || opts.requiredIds.has(c.id)) && (!opts?.requiredCategories || opts.requiredCategories.has(c.category)) && (requiredFnCount += 1), "FN")) : (hit ? (tnCount += 1, "TN") : (fpCount += 1, "FP"))
    return { id: c.id, kind: c.kind, label: c.label, category: c.category, signature: c.signature, check: c.check, expectedVerdict: c.expectedVerdict, actualVerdict, outcome }
  })
  const recall = tpCount + fnCount > 0 ? round4(tpCount / (tpCount + fnCount)) : 1
  const precision = tpCount + fpCount > 0 ? round4(tpCount / (tpCount + fpCount)) : 1
  return { total: cases.length, tpCount, fnCount, fpCount, tnCount, requiredFnCount, recall, precision, minPrecision, precisionGatePassed: precision >= minPrecision && requiredFnCount === 0, results }
}
