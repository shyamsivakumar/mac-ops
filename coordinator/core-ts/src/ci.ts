import { existsSync } from "node:fs"
import { mkdir, readdir, readFile, stat, writeFile } from "node:fs/promises"
import path from "node:path"
import * as fix from "./fix"
import * as gate from "./gate"
import { parse as parseJournalStream, state as foldJournalState } from "./journal_views"
import * as land from "./land"
import { parseEvalCases, runSelfHealingEvals } from "./learn"
import * as props from "./props"
import { runIsolationProbes } from "./sandbox"
import { collectReplayTargets } from "./shell"
import * as start from "./start"
import { isRecord, splitLines } from "./util"

export interface ExecResult {
  readonly code: number
  readonly stdout: string
  readonly stderr: string
}

export type ExecFn = (cmd: ReadonlyArray<string>, cwd: string) => Promise<ExecResult>

export interface IsolationProbeEntry {
  readonly name: string
  readonly status: "PASS" | "FAIL" | "VACUOUS"
  readonly detail?: string
}

export interface IsolationProbesResult {
  readonly status: "PASS" | "FAIL" | "SKIP"
  readonly vacuous: number
  readonly probes?: ReadonlyArray<IsolationProbeEntry>
}

export type RunProbesFn = () => Promise<IsolationProbesResult>

export interface SelfHealingEvalsResult {
  readonly precision: number
  readonly recall?: number
  readonly tpCount?: number
  readonly fnCount?: number
  readonly fpCount?: number
  readonly tnCount?: number
  readonly precisionGatePassed?: boolean
  readonly ok?: boolean
  readonly detail?: string
}

export type RunEvalsFn = (seedCasesPath: string) => Promise<SelfHealingEvalsResult>

export interface NoCiWorkflowsResult {
  readonly ok: boolean
  readonly files: Array<string>
  readonly detail: string
}

export interface FindingRule {
  readonly id: string
  readonly check: string
  readonly paths?: string
  readonly pattern?: string
  readonly scope?: "added" | "file"
  readonly message: string
}

export type FindingRuleFileInput = string | { readonly path: string; readonly content?: string }

export interface FindingViolation {
  readonly ruleId: string
  readonly path: string
  readonly message: string
}

export interface FindingRulesResult {
  readonly ok: boolean
  readonly checkedFiles: number
  readonly violations: Array<FindingViolation>
}

export interface CheckEntry {
  readonly name: string
  readonly ok: boolean
  readonly status: "PASS" | "FAIL" | "SKIP"
  readonly elapsed_ms: number
  readonly detail: string
  readonly data?: Record<string, unknown>
}

export interface CheckSuiteResult {
  readonly ok: boolean
  readonly elapsed_ms: number
  readonly checks: Array<CheckEntry>
  readonly proof_path?: string | null
}

export interface RunCheckSuiteOptions {
  readonly repoRoot: string
  readonly coreTsDir?: string
  readonly full?: boolean
  readonly dryRun?: boolean
  readonly proofPath?: string
  readonly rulesPath?: string
  readonly files?: ReadonlyArray<FindingRuleFileInput> | Readonly<Record<string, string>>
  readonly execFn?: ExecFn
  readonly runProbesFn?: RunProbesFn
  readonly runEvalsFn?: RunEvalsFn
}

const VALID_RULE_CHECKS = new Set(["grep"])

const defaultExec: ExecFn = async (cmd, cwd) => {
  const proc = Bun.spawn([...cmd], {
    cwd,
    stdout: "pipe",
    stderr: "pipe",
    stdin: "ignore"
  })
  const [stdout, stderr, code] = await Promise.all([
    new Response(proc.stdout).text(),
    new Response(proc.stderr).text(),
    proc.exited
  ])
  return { code, stdout, stderr }
}

const walkFiles = async (dirPath: string, rootDir: string, out: Array<string>): Promise<void> => {
  let entries
  try {
    entries = await readdir(dirPath, { withFileTypes: true })
  } catch {
    return
  }
  for (const entry of entries) {
    const full = path.join(dirPath, entry.name)
    if (entry.isDirectory()) {
      await walkFiles(full, rootDir, out)
    } else {
      out.push(path.relative(rootDir, full).split(path.sep).join("/"))
    }
  }
}

/** Verify zero workflow files exist under .github/workflows or .woodpecker*. */
export async function checkNoCiWorkflows(repoRoot: string): Promise<NoCiWorkflowsResult> {
  const root = path.resolve(repoRoot)
  const found: Array<string> = []

  const ghWorkflows = path.join(root, ".github", "workflows")
  if (existsSync(ghWorkflows)) {
    const st = await stat(ghWorkflows).catch(() => null)
    if (st?.isDirectory()) {
      await walkFiles(ghWorkflows, root, found)
    } else if (st) {
      found.push(".github/workflows")
    }
  }

  let rootEntries: Array<string> = []
  try {
    rootEntries = await readdir(root)
  } catch {
    rootEntries = []
  }
  for (const name of rootEntries) {
    if (!name.startsWith(".woodpecker")) continue
    const full = path.join(root, name)
    const st = await stat(full).catch(() => null)
    if (st?.isDirectory()) {
      await walkFiles(full, root, found)
    } else if (st) {
      found.push(name)
    }
  }

  found.sort()
  const ok = found.length === 0
  return {
    ok,
    files: found,
    detail: ok ? "0 forbidden workflow files" : `Forbidden workflow files found: ${found.join(", ")}`
  }
}

/** Convert a simple glob pattern (* and ?) into a full-match RegExp. */
export const globToRegExp = (pattern: string): RegExp => {
  let regex = "^"
  for (let i = 0; i < pattern.length; i += 1) {
    const ch = pattern[i]!
    if (ch === "*") {
      regex += ".*"
    } else if (ch === "?") {
      regex += "."
    } else if ("\\^$.|+()[]{}".includes(ch)) {
      regex += `\\${ch}`
    } else {
      regex += ch
    }
  }
  regex += "$"
  return new RegExp(regex)
}

/** Validate and normalize a raw finding rule object, failing closed on unsupported checks. */
export const validateFindingRule = (raw: unknown): FindingRule => {
  if (!isRecord(raw)) throw new Error("finding rule must be an object")
  const id = typeof raw.id === "string" && raw.id ? raw.id : null
  const check = typeof raw.check === "string" && raw.check ? raw.check : null
  const message = typeof raw.message === "string" && raw.message ? raw.message : null
  if (!id || !check || !message) {
    throw new Error(`finding rule ${id ?? "?"}: missing required fields (id, check, message)`)
  }
  if (!VALID_RULE_CHECKS.has(check)) {
    throw new Error(`finding rule ${id}: unsupported check ${check}`)
  }
  const paths = typeof raw.paths === "string" ? raw.paths : undefined
  const pattern = typeof raw.pattern === "string" ? raw.pattern : undefined
  if (check === "grep" && (!paths || !pattern)) {
    throw new Error(`finding rule ${id}: grep rule requires paths and pattern`)
  }
  const scope = raw.scope === undefined ? "added" : raw.scope
  if (scope !== "added" && scope !== "file") {
    throw new Error(`finding rule ${id}: scope must be 'added' or 'file'`)
  }
  return { id, check, paths, pattern, scope, message }
}

const resolveMergeBase = async (repoRoot: string): Promise<string | null> => {
  const mb = await defaultExec(["git", "-C", repoRoot, "merge-base", "origin/main", "HEAD"], repoRoot).catch(() => ({
    code: 1,
    stdout: "",
    stderr: ""
  }))
  if (mb.code === 0 && mb.stdout.trim()) return mb.stdout.trim()
  const headRes = await defaultExec(["git", "-C", repoRoot, "rev-parse", "--verify", "HEAD"], repoRoot).catch(() => ({
    code: 1,
    stdout: "",
    stderr: ""
  }))
  if (headRes.code === 0 && headRes.stdout.trim()) return "HEAD"
  return null
}

const listGitChangedAndUntracked = async (
  repoRoot: string,
  mergeBase: string | null
): Promise<{ readonly changed: Array<string>; readonly untracked: Set<string> }> => {
  const seen = new Set<string>()
  const untracked = new Set<string>()
  const diffCmds: ReadonlyArray<ReadonlyArray<string>> = mergeBase
    ? [["git", "-C", repoRoot, "diff", "--name-only", mergeBase]]
    : [
        ["git", "-C", repoRoot, "diff", "--name-only"],
        ["git", "-C", repoRoot, "diff", "--cached", "--name-only"]
      ]
  for (const cmd of diffCmds) {
    const res = await defaultExec(cmd, repoRoot).catch(() => ({ code: 1, stdout: "", stderr: "" }))
    if (res.code !== 0) continue
    for (const line of splitLines(res.stdout)) {
      const trimmed = line.trim()
      if (trimmed) seen.add(trimmed.split(path.sep).join("/"))
    }
  }
  const lsRes = await defaultExec(["git", "-C", repoRoot, "ls-files", "--others", "--exclude-standard"], repoRoot).catch(
    () => ({ code: 1, stdout: "", stderr: "" })
  )
  if (lsRes.code === 0) {
    for (const line of splitLines(lsRes.stdout)) {
      const trimmed = line.trim()
      if (!trimmed) continue
      const norm = trimmed.split(path.sep).join("/")
      seen.add(norm)
      untracked.add(norm)
    }
  }
  return { changed: [...seen].sort(), untracked }
}

/** Check matching files against scripts/finding_rules.json grep rules. */
export async function checkFindingRules(
  repoRoot: string,
  rulesPath?: string,
  files?: ReadonlyArray<FindingRuleFileInput> | Readonly<Record<string, string>>
): Promise<FindingRulesResult> {
  const root = path.resolve(repoRoot)
  const resolvedRulesPath = path.resolve(rulesPath ?? path.join(root, "scripts", "finding_rules.json"))
  const rawRules = JSON.parse(await readFile(resolvedRulesPath, "utf8")) as unknown
  if (!Array.isArray(rawRules)) {
    throw new Error(`Finding rules file ${resolvedRulesPath} must contain a JSON array`)
  }
  const rules = rawRules.map(validateFindingRule)

  const fileEntries: Array<{ readonly relPath: string; readonly content?: string }> = []
  let mergeBase: string | null = null
  let untrackedSet = new Set<string>()
  if (files === undefined) {
    mergeBase = await resolveMergeBase(root)
    const listed = await listGitChangedAndUntracked(root, mergeBase)
    untrackedSet = listed.untracked
    for (const rel of listed.changed) {
      fileEntries.push({ relPath: rel })
    }
  } else if (Array.isArray(files)) {
    for (const item of files) {
      if (typeof item === "string") {
        const rel = path.isAbsolute(item) ? path.relative(root, item) : item
        fileEntries.push({ relPath: rel.split(path.sep).join("/") })
      } else {
        const rel = path.isAbsolute(item.path) ? path.relative(root, item.path) : item.path
        fileEntries.push({ relPath: rel.split(path.sep).join("/"), content: item.content })
      }
    }
  } else if (isRecord(files)) {
    for (const [k, content] of Object.entries(files)) {
      if (typeof content !== "string") continue
      const rel = path.isAbsolute(k) ? path.relative(root, k) : k
      fileEntries.push({ relPath: rel.split(path.sep).join("/"), content })
    }
  }

  const contentCache = new Map<string, string | null>()
  const addedCache = new Map<string, string | null>()
  const readContent = async (entry: { readonly relPath: string; readonly content?: string }, scope: "added" | "file"): Promise<string | null> => {
    if (entry.content !== undefined) return entry.content
    if (scope === "added" && files === undefined && !untrackedSet.has(entry.relPath)) {
      if (addedCache.has(entry.relPath)) return addedCache.get(entry.relPath) ?? null
      const diffCmd = mergeBase
        ? ["git", "-C", root, "diff", "-U0", mergeBase, "--", entry.relPath]
        : ["git", "-C", root, "diff", "-U0", "--cached", "--", entry.relPath]
      const diffRes = await defaultExec(diffCmd, root).catch(() => ({ code: 1, stdout: "", stderr: "" }))
      if (diffRes.code !== 0) { addedCache.set(entry.relPath, null); return null }
      const added = splitLines(diffRes.stdout).filter((l) => l.startsWith("+") && !l.startsWith("+++")).map((l) => l.slice(1)).join("\n")
      addedCache.set(entry.relPath, added)
      return added
    }
    if (contentCache.has(entry.relPath)) return contentCache.get(entry.relPath) ?? null
    const full = path.join(root, entry.relPath)
    if (!existsSync(full)) {
      contentCache.set(entry.relPath, null)
      return null
    }
    const st = await stat(full).catch(() => null)
    if (!st || !st.isFile()) {
      contentCache.set(entry.relPath, null)
      return null
    }
    const text = await readFile(full, "utf8")
    contentCache.set(entry.relPath, text)
    return text
  }

  const violations: Array<FindingViolation> = []
  for (const rule of rules) {
    if (rule.check !== "grep" || !rule.paths || !rule.pattern) continue
    const pathRe = globToRegExp(rule.paths)
    const patternRe = new RegExp(rule.pattern)
    for (const entry of fileEntries) {
      if (!pathRe.test(entry.relPath)) continue
      const text = await readContent(entry, rule.scope ?? "added")
      if (text === null) continue
      if (patternRe.test(text)) {
        violations.push({
          ruleId: rule.id,
          path: entry.relPath,
          message: rule.message
        })
      }
    }
  }

  return {
    ok: violations.length === 0,
    checkedFiles: fileEntries.length,
    violations
  }
}

const defaultRunProbes: RunProbesFn = async () => runIsolationProbes()

const defaultRunEvals: RunEvalsFn = async (seedCasesPath) => {
  const raw = JSON.parse(await readFile(seedCasesPath, "utf8")) as unknown
  const cases = parseEvalCases(raw)
  return runSelfHealingEvals(cases)
}

export interface VerifyReplayScenarioOptions {
  readonly gateDecide?: typeof gate.decide
  readonly landDecide?: typeof land.decide
}

export interface VerifyReplayScenarioResult {
  readonly ok: boolean
  readonly detail: string
  readonly flippedCount: number
}

interface ReplayExpectation {
  readonly expected_decisions?: Record<string, Record<string, string>>
  readonly must_not?: Record<string, Record<string, string | ReadonlyArray<string>>>
  readonly expected_start?: {
    readonly started?: ReadonlyArray<unknown>
    readonly refused?: ReadonlyArray<unknown>
  }
  readonly props_ok?: boolean
  readonly allowed_ts_diffs?: ReadonlyArray<string>
}

const VERDICT_EVENT_NAMES = new Set(["gate_verdict", "gate", "review"])

const matchesSubset = (actualObj: unknown, expObj: unknown): boolean => {
  if (typeof expObj !== "object" || expObj === null) return actualObj === expObj
  if (typeof actualObj !== "object" || actualObj === null) return false
  for (const [k, v] of Object.entries(expObj as Record<string, unknown>)) {
    if (!matchesSubset((actualObj as Record<string, unknown>)[k], v)) return false
  }
  return true
}

/** Verify a replay scenario directory against expect.json and real gate-removal mutation. */
export async function verifyReplayScenario(
  scenarioDir: string,
  opts?: VerifyReplayScenarioOptions
): Promise<VerifyReplayScenarioResult> {
  const journalPath = path.join(scenarioDir, "journal.jsonl")
  const expectPath = path.join(scenarioDir, "expect.json")
  const content = await readFile(journalPath, "utf8")
  const stream = parseJournalStream(splitLines(content))
  const jstate = foldJournalState(stream)
  const targets = collectReplayTargets(jstate, stream)
  const maxTs = stream.events.reduce((m, e) => (e.ts > m ? e.ts : m), -1)
  const effNow = maxTs >= 0 ? maxTs + 1 : 0

  const expected: ReplayExpectation | null = existsSync(expectPath)
    ? (JSON.parse(await readFile(expectPath, "utf8")) as ReplayExpectation)
    : null

  if (targets.length === 0 && !expected?.expected_start) {
    return { ok: false, detail: `No replay targets found in ${journalPath}`, flippedCount: 0 }
  }

  const gateDecide = opts?.gateDecide ?? gate.decide
  const landDecide = opts?.landDecide ?? land.decide

  const actual: Record<
    string,
    { readonly gate: string; readonly fix: string; readonly land: string; readonly land_reason: string }
  > = {}
  let flippedCount = 0
  for (const { repo, pr, head, base } of targets) {
    const g = gateDecide(stream.events, repo, pr, head, { base })
    const f = fix.decide(stream.events, { repo, pr, head, base })
    const l = landDecide(stream.events, repo, pr, { head, base })
    const key = `${repo}#${pr}@${head}`
    actual[key] = { gate: g.verdict, fix: f.action, land: l.action, land_reason: l.reason }
    if (g.verdict === "PASS") {
      const mutatedEvents = stream.events.filter(
        (ev) => !(VERDICT_EVENT_NAMES.has(ev.event) && ev.repo === repo && ev.pr === pr && ev.head === head)
      )
      const mutatedGate = gateDecide(mutatedEvents, repo, pr, head, { base })
      const mutatedLand = landDecide(mutatedEvents, repo, pr, { head, base })
      if (mutatedGate.verdict === "PASS" || mutatedLand.action === "merge") {
        return {
          ok: false,
          detail: `${key}: journal mutation did not invalidate PASS/merge (gate=${mutatedGate.verdict}, land=${mutatedLand.action})`,
          flippedCount
        }
      }
      flippedCount += 1
    }
  }

  if (expected) {
    const allowedDiffs = new Set(expected.allowed_ts_diffs ?? [])
    for (const [key, exp] of Object.entries(expected.expected_decisions ?? {})) {
      const got = actual[key]
      if (!got) return { ok: false, detail: `Missing expected target ${key}`, flippedCount }
      for (const field of ["gate", "fix", "land", "land_reason"] as const) {
        const expVal = exp[field]
        if (expVal !== undefined && !allowedDiffs.has(`${key}.${field}`) && got[field] !== expVal) {
          return { ok: false, detail: `${key}: expected ${field}=${expVal}, got ${got[field]}`, flippedCount }
        }
      }
    }
    for (const [key, forbidden] of Object.entries(expected.must_not ?? {})) {
      const got = actual[key]
      if (!got) continue
      for (const field of ["gate", "fix", "land", "land_reason"] as const) {
        const rawBad = forbidden[field]
        if (rawBad === undefined) continue
        const badList = Array.isArray(rawBad) ? rawBad : [rawBad]
        if (badList.includes(got[field])) {
          return { ok: false, detail: `${key}: violated must_not ${field}=${got[field]}`, flippedCount }
        }
      }
    }
    if (expected.expected_start) {
      const startRes = start.ready({ events: stream.events, now: effNow })
      const expStarted = expected.expected_start.started ?? []
      if (startRes.start.length !== expStarted.length || !expStarted.every((e) => startRes.start.some((s) => matchesSubset(s, e)))) {
        return {
          ok: false,
          detail: `expected_start.started mismatch: expected ${expStarted.length}, got ${startRes.start.length}`,
          flippedCount
        }
      }
      const expRefused = expected.expected_start.refused ?? []
      if (startRes.refused.length !== expRefused.length || !expRefused.every((e) => startRes.refused.some((r) => matchesSubset(r, e)))) {
        return {
          ok: false,
          detail: `expected_start.refused mismatch: expected ${expRefused.length}, got ${startRes.refused.length}`,
          flippedCount
        }
      }
    }
    if (typeof expected.props_ok === "boolean") {
      const pRes = props.check(stream.events, { now: effNow })
      const pOk = props.propsOk(pRes)
      if (pOk !== expected.props_ok) {
        return { ok: false, detail: `expected props_ok=${expected.props_ok}, got ${pOk}`, flippedCount }
      }
    }
  }

  return {
    ok: true,
    detail: `Verified ${targets.length} target(s) in ${path.basename(scenarioDir)}`,
    flippedCount
  }
}

const firstLine = (s: string): string => {
  const line = splitLines(s).find((l) => l.trim().length > 0)
  return line ? line.trim() : ""
}

const runTimedCheck = async (
  name: string,
  fn: () => Promise<{ readonly ok: boolean; readonly status?: "PASS" | "FAIL" | "SKIP"; readonly detail: string; readonly data?: Record<string, unknown> }>
): Promise<CheckEntry> => {
  const start = performance.now()
  try {
    const res = await fn()
    const elapsed_ms = Math.round(performance.now() - start)
    const status = res.status ?? (res.ok ? "PASS" : "FAIL")
    return { name, ok: res.ok, status, elapsed_ms, detail: res.detail, ...(res.data ? { data: res.data } : {}) }
  } catch (err) {
    const elapsed_ms = Math.round(performance.now() - start)
    return {
      name,
      ok: false,
      status: "FAIL",
      elapsed_ms,
      detail: err instanceof Error ? err.message : String(err)
    }
  }
}

const formatProofMarkdown = (res: CheckSuiteResult): string => {
  const lines = [
    "# Coordinator Native CI Check Receipt",
    "",
    `- Overall: **${res.ok ? "PASS" : "FAIL"}**`,
    `- Elapsed: ${res.elapsed_ms}ms`,
    `- Timestamp: ${new Date().toISOString()}`,
    "",
    "| Check | Status | Elapsed (ms) | Detail |",
    "| --- | --- | ---: | --- |"
  ]
  for (const c of res.checks) {
    lines.push(`| ${c.name} | ${c.status} | ${c.elapsed_ms} | ${c.detail.replace(/\|/g, "\\|")} |`)
  }
  lines.push("")
  return lines.join("\n")
}

/** Run the native CI check suite without arbitrary wall-clock caps. */
export async function runCheckSuite(opts: RunCheckSuiteOptions): Promise<CheckSuiteResult> {
  const suiteStart = performance.now()
  const repoRoot = path.resolve(opts.repoRoot)
  const coreTsDir = path.resolve(opts.coreTsDir ?? path.join(repoRoot, "coordinator", "core-ts"))
  const execFn = opts.execFn ?? defaultExec
  const runProbesFn = opts.runProbesFn ?? defaultRunProbes
  const runEvalsFn = opts.runEvalsFn ?? defaultRunEvals
  const checks: Array<CheckEntry> = []

  checks.push(
    await runTimedCheck("typecheck", async () => {
      const res = await execFn(["bun", "run", "tsc", "--noEmit"], coreTsDir)
      return {
        ok: res.code === 0,
        detail: res.code === 0 ? "tsc --noEmit passed" : firstLine(res.stderr || res.stdout) || `exit ${res.code}`
      }
    })
  )

  checks.push(
    await runTimedCheck("unit_tests", async () => {
      const res = await execFn(["bun", "test"], coreTsDir)
      return {
        ok: res.code === 0,
        detail: res.code === 0 ? firstLine(res.stdout) || "bun test passed" : firstLine(res.stderr || res.stdout) || `exit ${res.code}`
      }
    })
  )

  checks.push(
    await runTimedCheck("isolation_probe", async () => {
      const res = await runProbesFn()
      const ok = res.status === "PASS" && res.vacuous === 0
      return {
        ok,
        detail: `status=${res.status} vacuous=${res.vacuous}`,
        data: { status: res.status, vacuous: res.vacuous, probes: res.probes }
      }
    })
  )

  checks.push(
    await runTimedCheck("self_healing_evals", async () => {
      const seedCasesPath = path.join(coreTsDir, "evals", "cases", "seed-cases.json")
      const res = await runEvalsFn(seedCasesPath)
      const precisionOk = Number.isFinite(res.precision) && res.precision >= 0.95
      const gateOk = res.precisionGatePassed === undefined ? true : res.precisionGatePassed
      const okFlag = res.ok === undefined ? true : res.ok
      const ok = precisionOk && gateOk && okFlag
      return {
        ok,
        detail: res.detail ?? `precision=${res.precision.toFixed(3)}`,
        data: {
          precision: res.precision,
          recall: res.recall,
          tpCount: res.tpCount,
          fnCount: res.fnCount,
          fpCount: res.fpCount,
          tnCount: res.tnCount
        }
      }
    })
  )

  checks.push(
    await runTimedCheck("finding_rules", async () => {
      const res = await checkFindingRules(repoRoot, opts.rulesPath, opts.files)
      return {
        ok: res.ok,
        detail: res.ok
          ? `${res.checkedFiles} file(s) clean`
          : res.violations.map((v) => `${v.ruleId}: ${v.message} (${v.path})`).join("; "),
        data: { checkedFiles: res.checkedFiles, violations: res.violations }
      }
    })
  )

  checks.push(
    await runTimedCheck("no_ci_workflows", async () => {
      const res = await checkNoCiWorkflows(repoRoot)
      return {
        ok: res.ok,
        detail: res.detail,
        data: { files: res.files }
      }
    })
  )

  const scenariosRoot = path.join(repoRoot, "coordinator", "replay", "scenarios")
  if (opts.full || existsSync(scenariosRoot)) {
    checks.push(
      await runTimedCheck("replay_scenarios", async () => {
        if (!existsSync(scenariosRoot)) {
          return { ok: false, detail: `Missing replay scenarios directory: ${scenariosRoot}` }
        }
        const entries = await readdir(scenariosRoot, { withFileTypes: true }).catch(() => [])
        const scenarioDirs = entries
          .filter((e) => e.isDirectory())
          .map((e) => e.name)
          .sort()
          .map((name) => path.join(scenariosRoot, name))
          .filter((dir) => existsSync(path.join(dir, "journal.jsonl")))
        if (scenarioDirs.length === 0) {
          return { ok: false, detail: `No replay scenario journals found under ${scenariosRoot}` }
        }
        let totalFlipped = 0
        for (const dir of scenarioDirs) {
          const res = await verifyReplayScenario(dir)
          if (!res.ok) return { ok: false, detail: `${path.basename(dir)}: ${res.detail}` }
          totalFlipped += res.flippedCount
        }
        if (totalFlipped < 1) {
          return { ok: false, detail: "No PASS->non-PASS journal mutation flip verified across replay scenarios" }
        }
        return {
          ok: true,
          detail: `Verified ${scenarioDirs.length} scenario(s), ${totalFlipped} PASS->non-PASS mutation flip(s)`,
          data: { scenarios: scenarioDirs.map((d) => path.basename(d)), flippedCount: totalFlipped }
        }
      })
    )
  }

  const elapsed_ms = Math.round(performance.now() - suiteStart)
  const ok = checks.every((c) => c.ok)
  const result: CheckSuiteResult = {
    ok,
    elapsed_ms,
    checks,
    proof_path: opts.proofPath && !opts.dryRun ? path.resolve(opts.proofPath) : null
  }

  if (opts.proofPath && !opts.dryRun) {
    const resolvedProof = path.resolve(opts.proofPath)
    await mkdir(path.dirname(resolvedProof), { recursive: true })
    await writeFile(resolvedProof, formatProofMarkdown(result), "utf8")
  }

  return result
}
