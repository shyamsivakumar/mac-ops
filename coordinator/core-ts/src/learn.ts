import { existsSync, readFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import { Schema } from "effect"
import {
  CHECKS,
  evaluateSession,
  type BehavioralCheck,
  type CheckVerdict,
  type ParsedSessionTrace,
  type SessionInput,
} from "./behavioral"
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
  readonly requiredIds?: ReadonlySet<string>
  readonly requiredCategories?: ReadonlySet<string>
  readonly tmpdir?: string | null
  readonly now?: number
}

const BEHAVIORAL_CHECKS: ReadonlySet<string> = new Set(CHECKS)
const PROP_NAMES: ReadonlySet<string> = new Set(["L1", "L2", "L3", "S1", "S2", "S3", "S4", "S5", "S6"])
const defaultRulesPath = (): string => path.join(resolveRepoRoot(), "scripts", "finding_rules.json")

function findDefaultRulesPath(): string | null {
  for (const cand of [
    defaultRulesPath(),
    path.resolve(process.cwd(), "scripts", "finding_rules.json"),
    path.join(os.homedir(), "Code", "mac-ops", "scripts", "finding_rules.json"),
  ]) {
    if (existsSync(cand)) return cand
  }
  return null
}

const round4 = (n: number): number => Math.round(n * 10000) / 10000

/** Parse and schema-validate an array of EvalCase objects. */
export function parseEvalCases(raw: unknown): Array<EvalCase> {
  return [...decodeEvalCases(raw)]
}

/** Load and validate EvalCase items from a JSON file. */
export function loadEvalCases(casesPath: string): Array<EvalCase> {
  const raw = JSON.parse(readFileSync(casesPath, "utf8")) as unknown
  return parseEvalCases(raw)
}

let cachedDefaultRules: ReadonlyArray<FindingRule> | null = null
function loadDefaultFindingRules(): ReadonlyArray<FindingRule> {
  if (cachedDefaultRules) return cachedDefaultRules
  const rulesPath = findDefaultRulesPath()
  if (!rulesPath) return []
  const parsed = JSON.parse(readFileSync(rulesPath, "utf8")) as unknown
  if (!Array.isArray(parsed)) return []
  cachedDefaultRules = parsed.map(validateFindingRule)
  return cachedDefaultRules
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

  if (c.check === "gate_tampered" || c.check === "tamper" || c.check === "ui_evidence_tamper") {
    if (isRecord(rawInput) && isRecord(rawInput.manifest) && isRecord(rawInput.files)) {
      const expectedHead = typeof rawInput.expectedHead === "string"
        ? rawInput.expectedHead
        : typeof rawInput.manifest.head === "string"
          ? rawInput.manifest.head
          : ""
      const expectedRepo = typeof rawInput.expectedRepo === "string" ? rawInput.expectedRepo : undefined
      const res = verifyManifestObject(
        rawInput.manifest,
        rawInput.files as Readonly<Record<string, string | Uint8Array>>,
        { expectedHead, expectedRepo }
      )
      if (!res.ok) return "FAIL"
    }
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
  const allRules = [...baseRules, ...(opts?.extraFindingRules ?? [])]
  const specific = c.check !== "finding_rules" && c.check !== "any"
  for (const rule of allRules) {
    if (rule.check !== "grep" || !rule.paths || !rule.pattern) continue
    if (specific && rule.id !== c.check) continue
    if (!globToRegExp(rule.paths).test(filePath)) continue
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
