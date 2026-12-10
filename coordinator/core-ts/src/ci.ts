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
import { errMsg, execCmd, isRecord, splitLines } from "./util"

export interface ExecResult { readonly code: number; readonly stdout: string; readonly stderr: string }
export type ExecFn = (cmd: ReadonlyArray<string>, cwd: string) => Promise<ExecResult>
export interface IsolationProbeEntry { readonly name: string; readonly status: "PASS" | "FAIL" | "VACUOUS"; readonly detail?: string }
export interface IsolationProbesResult { readonly status: "PASS" | "FAIL" | "SKIP"; readonly vacuous: number; readonly probes?: ReadonlyArray<IsolationProbeEntry> }
export type RunProbesFn = () => Promise<IsolationProbesResult>
export interface SelfHealingEvalsResult {
  readonly precision: number; readonly recall?: number; readonly tpCount?: number; readonly fnCount?: number
  readonly fpCount?: number; readonly tnCount?: number; readonly precisionGatePassed?: boolean; readonly ok?: boolean; readonly detail?: string
}
export type RunEvalsFn = (seedCasesPath: string) => Promise<SelfHealingEvalsResult>
export interface NoCiWorkflowsResult { readonly ok: boolean; readonly files: Array<string>; readonly detail: string }
export interface FindingRule { readonly id: string; readonly check: string; readonly paths?: string; readonly pattern?: string; readonly scope?: "added" | "file"; readonly message: string }
export type FindingRuleFileInput = string | { readonly path: string; readonly content?: string }
export interface FindingViolation { readonly ruleId: string; readonly path: string; readonly message: string }
export interface FindingRulesResult { readonly ok: boolean; readonly checkedFiles: number; readonly violations: Array<FindingViolation> }
export interface CheckEntry { readonly name: string; readonly ok: boolean; readonly status: "PASS" | "FAIL" | "SKIP"; readonly elapsed_ms: number; readonly detail: string; readonly data?: Record<string, unknown> }
export interface CheckSuiteResult { readonly ok: boolean; readonly elapsed_ms: number; readonly checks: Array<CheckEntry>; readonly proof_path?: string | null }
export interface RunCheckSuiteOptions {
  readonly repoRoot: string; readonly coreTsDir?: string; readonly full?: boolean; readonly dryRun?: boolean; readonly proofPath?: string
  readonly rulesPath?: string; readonly files?: ReadonlyArray<FindingRuleFileInput> | Readonly<Record<string, string>>
  readonly execFn?: ExecFn; readonly runProbesFn?: RunProbesFn; readonly runEvalsFn?: RunEvalsFn
}

const VALID_RULE_CHECKS = new Set(["grep"])
const VERDICT_EVENT_NAMES = new Set(["gate_verdict", "gate", "review"])
const defaultExec: ExecFn = (cmd, cwd) => execCmd(cmd, { cwd })

const walkFiles = async (dirPath: string, rootDir: string, out: Array<string>): Promise<void> => {
  const entries = await readdir(dirPath, { withFileTypes: true }).catch(() => [])
  for (const entry of entries) {
    const full = path.join(dirPath, entry.name)
    if (entry.isDirectory()) await walkFiles(full, rootDir, out)
    else out.push(path.relative(rootDir, full).split(path.sep).join("/"))
  }
}

/** Verify zero workflow files exist under .github/workflows or .woodpecker*. */
export async function checkNoCiWorkflows(repoRoot: string): Promise<NoCiWorkflowsResult> {
  const root = path.resolve(repoRoot), found: Array<string> = []
  const ghWorkflows = path.join(root, ".github", "workflows")
  const st = existsSync(ghWorkflows) ? await stat(ghWorkflows).catch(() => null) : null
  if (st?.isDirectory()) await walkFiles(ghWorkflows, root, found)
  else if (st) found.push(".github/workflows")

  for (const name of await readdir(root).catch(() => [] as Array<string>)) {
    if (!name.startsWith(".woodpecker")) continue
    const full = path.join(root, name), wst = await stat(full).catch(() => null)
    if (wst?.isDirectory()) await walkFiles(full, root, found)
    else if (wst) found.push(name)
  }
  found.sort()
  const ok = found.length === 0
  return { ok, files: found, detail: ok ? "0 forbidden workflow files" : `Forbidden workflow files found: ${found.join(", ")}` }
}

/** Convert a simple glob pattern (* and ?) into a full-match RegExp. */
export const globToRegExp = (pattern: string): RegExp => {
  let regex = "^"
  for (const ch of pattern) {
    regex += ch === "*" ? ".*" : ch === "?" ? "." : "\\^$.|+()[]{}".includes(ch) ? `\\${ch}` : ch
  }
  return new RegExp(`${regex}$`)
}

/** Validate and normalize a raw finding rule object, failing closed on unsupported checks. */
export const validateFindingRule = (raw: unknown): FindingRule => {
  if (!isRecord(raw)) throw new Error("finding rule must be an object")
  const id = typeof raw.id === "string" && raw.id ? raw.id : null
  const check = typeof raw.check === "string" && raw.check ? raw.check : null
  const message = typeof raw.message === "string" && raw.message ? raw.message : null
  if (!id || !check || !message) throw new Error(`finding rule ${id ?? "?"}: missing required fields (id, check, message)`)
  if (!VALID_RULE_CHECKS.has(check)) throw new Error(`finding rule ${id}: unsupported check ${check}`)
  const paths = typeof raw.paths === "string" ? raw.paths : undefined
  const pattern = typeof raw.pattern === "string" ? raw.pattern : undefined
  if (check === "grep" && (!paths || !pattern)) throw new Error(`finding rule ${id}: grep rule requires paths and pattern`)
  const scope = raw.scope === undefined ? "added" : raw.scope
  if (scope !== "added" && scope !== "file") throw new Error(`finding rule ${id}: scope must be 'added' or 'file'`)
  return { id, check, paths, pattern, scope, message }
}

const gitRun = (repoRoot: string, args: ReadonlyArray<string>) =>
  defaultExec(["git", "-C", repoRoot, ...args], repoRoot).catch(() => ({ code: 1, stdout: "", stderr: "" }))

const unquoteGitPath = (raw: string): string => {
  const s = raw.trim()
  if (s.startsWith('"') && s.endsWith('"')) return s.slice(1, -1).replace(/\\(["\\])/g, "$1")
  return s
}

function parseCombinedAddedDiff(stdout: string): Map<string, string> {
  const map = new Map<string, Array<string>>()
  let currentFile: string | null = null
  for (const line of splitLines(stdout)) {
    if (line.startsWith("diff --git ")) { currentFile = null; continue }
    if (line.startsWith("+++ ")) {
      const target = line.slice(4).trim()
      currentFile = target === "/dev/null" ? null : unquoteGitPath(target.startsWith("b/") ? target.slice(2) : target).split(path.sep).join("/")
      if (currentFile && !map.has(currentFile)) map.set(currentFile, [])
      continue
    }
    if (currentFile && line.startsWith("+")) (map.get(currentFile)!).push(line.slice(1))
  }
  const out = new Map<string, string>()
  for (const [k, lines] of map.entries()) out.set(k, lines.join("\n"))
  return out
}

/** Check matching files against scripts/finding_rules.json grep rules. */
export async function checkFindingRules(
  repoRoot: string,
  rulesPath?: string,
  files?: ReadonlyArray<FindingRuleFileInput> | Readonly<Record<string, string>>
): Promise<FindingRulesResult> {
  const root = path.resolve(repoRoot), resolvedRulesPath = path.resolve(rulesPath ?? path.join(root, "scripts", "finding_rules.json"))
  const rawRules = JSON.parse(await readFile(resolvedRulesPath, "utf8")) as unknown
  if (!Array.isArray(rawRules)) throw new Error(`Finding rules file ${resolvedRulesPath} must contain a JSON array`)
  const rules = rawRules.map(validateFindingRule)

  const fileEntries: Array<{ readonly relPath: string; readonly content?: string }> = []
  let mergeBase: string | null = null
  const untrackedSet = new Set<string>()
  const normRel = (p: string) => (path.isAbsolute(p) ? path.relative(root, p) : p).split(path.sep).join("/")

  if (files === undefined) {
    const [mb, headRes, lsRes] = await Promise.all([
      gitRun(root, ["merge-base", "origin/main", "HEAD"]),
      gitRun(root, ["rev-parse", "--verify", "HEAD"]),
      gitRun(root, ["ls-files", "--others", "--exclude-standard"])
    ])
    mergeBase = mb.code === 0 && mb.stdout.trim() ? mb.stdout.trim() : headRes.code === 0 && headRes.stdout.trim() ? "HEAD" : null
    const diffCmds: ReadonlyArray<ReadonlyArray<string>> = mergeBase ? [["diff", "--name-only", mergeBase]] : [["diff", "--name-only"], ["diff", "--cached", "--name-only"]]
    const seen = new Set<string>()
    for (const r of await Promise.all(diffCmds.map((c) => gitRun(root, c)))) {
      if (r.code === 0) for (const line of splitLines(r.stdout)) if (line.trim()) seen.add(line.trim().split(path.sep).join("/"))
    }
    if (lsRes.code === 0) {
      for (const line of splitLines(lsRes.stdout)) {
        const t = line.trim(); if (!t) continue
        const n = t.split(path.sep).join("/")
        seen.add(n); untrackedSet.add(n)
      }
    }
    for (const rel of [...seen].sort()) fileEntries.push({ relPath: rel })
  } else if (Array.isArray(files)) {
    for (const item of files) fileEntries.push(typeof item === "string" ? { relPath: normRel(item) } : { relPath: normRel(item.path), content: item.content })
  } else if (isRecord(files)) {
    for (const [k, content] of Object.entries(files)) if (typeof content === "string") fileEntries.push({ relPath: normRel(k), content })
  }

  let addedByFile: Map<string, string> | null = null
  const contentCache = new Map<string, string | null>()
  const readContent = async (entry: { readonly relPath: string; readonly content?: string }, scope: "added" | "file"): Promise<string | null> => {
    if (entry.content !== undefined) return entry.content
    if (scope === "added" && files === undefined && !untrackedSet.has(entry.relPath)) {
      if (addedByFile === null) {
        const diffRes = await gitRun(root, mergeBase ? ["diff", "-U0", mergeBase] : ["diff", "-U0", "--cached"])
        addedByFile = diffRes.code === 0 ? parseCombinedAddedDiff(diffRes.stdout) : new Map()
      }
      return addedByFile.get(entry.relPath) ?? null
    }
    if (contentCache.has(entry.relPath)) return contentCache.get(entry.relPath) ?? null
    const full = path.join(root, entry.relPath), st = existsSync(full) ? await stat(full).catch(() => null) : null
    const text = st?.isFile() ? await readFile(full, "utf8") : null
    contentCache.set(entry.relPath, text)
    return text
  }

  const violations: Array<FindingViolation> = []
  for (const rule of rules) {
    if (rule.check !== "grep" || !rule.paths || !rule.pattern) continue
    const pathRe = globToRegExp(rule.paths), patternRe = new RegExp(rule.pattern)
    for (const entry of fileEntries) {
      if (!pathRe.test(entry.relPath)) continue
      const text = await readContent(entry, rule.scope ?? "added")
      if (text !== null && patternRe.test(text)) violations.push({ ruleId: rule.id, path: entry.relPath, message: rule.message })
    }
  }
  return { ok: violations.length === 0, checkedFiles: fileEntries.length, violations }
}

const defaultRunEvals: RunEvalsFn = async (seedCasesPath) => runSelfHealingEvals(parseEvalCases(JSON.parse(await readFile(seedCasesPath, "utf8")) as unknown))

export interface VerifyReplayScenarioOptions { readonly gateDecide?: typeof gate.decide; readonly landDecide?: typeof land.decide }
export interface VerifyReplayScenarioResult { readonly ok: boolean; readonly detail: string; readonly flippedCount: number }
interface ReplayExpectation {
  readonly expected_decisions?: Record<string, Record<string, string>>
  readonly must_not?: Record<string, Record<string, string | ReadonlyArray<string>>>
  readonly expected_start?: { readonly started?: ReadonlyArray<unknown>; readonly refused?: ReadonlyArray<unknown> }
  readonly props_ok?: boolean; readonly allowed_ts_diffs?: ReadonlyArray<string>
}

const matchesSubset = (actualObj: unknown, expObj: unknown): boolean => {
  if (typeof expObj !== "object" || expObj === null) return actualObj === expObj
  if (typeof actualObj !== "object" || actualObj === null) return false
  return Object.entries(expObj as Record<string, unknown>).every(([k, v]) => matchesSubset((actualObj as Record<string, unknown>)[k], v))
}

/** Verify a replay scenario directory against expect.json and real gate-removal mutation. */
export async function verifyReplayScenario(scenarioDir: string, opts?: VerifyReplayScenarioOptions): Promise<VerifyReplayScenarioResult> {
  const journalPath = path.join(scenarioDir, "journal.jsonl"), expectPath = path.join(scenarioDir, "expect.json")
  const stream = parseJournalStream(splitLines(await readFile(journalPath, "utf8"))), jstate = foldJournalState(stream)
  const targets = collectReplayTargets(jstate, stream)
  const effNow = Math.max(0, stream.events.reduce((m, e) => (e.ts > m ? e.ts : m), -1) + 1)
  const expected: ReplayExpectation | null = existsSync(expectPath) ? (JSON.parse(await readFile(expectPath, "utf8")) as ReplayExpectation) : null
  if (targets.length === 0 && !expected?.expected_start) return { ok: false, detail: `No replay targets found in ${journalPath}`, flippedCount: 0 }

  const gateDecide = opts?.gateDecide ?? gate.decide, landDecide = opts?.landDecide ?? land.decide
  const actual: Record<string, { readonly gate: string; readonly fix: string; readonly land: string; readonly land_reason: string }> = {}
  let flippedCount = 0
  for (const { repo, pr, head, base } of targets) {
    const g = gateDecide(stream.events, repo, pr, head, { base }), f = fix.decide(stream.events, { repo, pr, head, base }), l = landDecide(stream.events, repo, pr, { head, base })
    const key = `${repo}#${pr}@${head}`
    actual[key] = { gate: g.verdict, fix: f.action, land: l.action, land_reason: l.reason }
    if (g.verdict === "PASS") {
      const mutated = stream.events.filter((ev) => !(VERDICT_EVENT_NAMES.has(ev.event) && ev.repo === repo && ev.pr === pr && ev.head === head))
      const mg = gateDecide(mutated, repo, pr, head, { base }), ml = landDecide(mutated, repo, pr, { head, base })
      if (mg.verdict === "PASS" || ml.action === "merge") {
        return { ok: false, detail: `${key}: journal mutation did not invalidate PASS/merge (gate=${mg.verdict}, land=${ml.action})`, flippedCount }
      }
      flippedCount += 1
    }
  }

  if (expected) {
    const allowedDiffs = new Set(expected.allowed_ts_diffs ?? [])
    for (const [key, exp] of Object.entries(expected.expected_decisions ?? {})) {
      const got = actual[key]
      if (!got) return { ok: false, detail: `Missing expected target ${key}`, flippedCount }
      for (const f of ["gate", "fix", "land", "land_reason"] as const) {
        if (exp[f] !== undefined && !allowedDiffs.has(`${key}.${f}`) && got[f] !== exp[f]) return { ok: false, detail: `${key}: expected ${f}=${exp[f]}, got ${got[f]}`, flippedCount }
      }
    }
    for (const [key, forbidden] of Object.entries(expected.must_not ?? {})) {
      const got = actual[key]; if (!got) continue
      for (const f of ["gate", "fix", "land", "land_reason"] as const) {
        const rawBad = forbidden[f]; if (rawBad === undefined) continue
        if ((Array.isArray(rawBad) ? rawBad : [rawBad]).includes(got[f])) return { ok: false, detail: `${key}: violated must_not ${f}=${got[f]}`, flippedCount }
      }
    }
    if (expected.expected_start) {
      const sr = start.ready({ events: stream.events, now: effNow })
      for (const [field, gotArr, expArr] of [["started", sr.start, expected.expected_start.started ?? []], ["refused", sr.refused, expected.expected_start.refused ?? []]] as const) {
        if (gotArr.length !== expArr.length || !expArr.every((e) => gotArr.some((g) => matchesSubset(g, e)))) {
          return { ok: false, detail: `expected_start.${field} mismatch: expected ${expArr.length}, got ${gotArr.length}`, flippedCount }
        }
      }
    }
    if (typeof expected.props_ok === "boolean") {
      const pOk = props.propsOk(props.check(stream.events, { now: effNow }))
      if (pOk !== expected.props_ok) return { ok: false, detail: `expected props_ok=${expected.props_ok}, got ${pOk}`, flippedCount }
    }
  }
  return { ok: true, detail: `Verified ${targets.length} target(s) in ${path.basename(scenarioDir)}`, flippedCount }
}

const firstLine = (s: string): string => splitLines(s).find((l) => l.trim().length > 0)?.trim() ?? ""

const runTimedCheck = async (
  name: string,
  fn: () => Promise<{ readonly ok: boolean; readonly status?: "PASS" | "FAIL" | "SKIP"; readonly detail: string; readonly data?: Record<string, unknown> }>
): Promise<CheckEntry> => {
  const t0 = performance.now()
  try {
    const res = await fn()
    return { name, ok: res.ok, status: res.status ?? (res.ok ? "PASS" : "FAIL"), elapsed_ms: Math.round(performance.now() - t0), detail: res.detail, ...(res.data ? { data: res.data } : {}) }
  } catch (err) {
    return { name, ok: false, status: "FAIL", elapsed_ms: Math.round(performance.now() - t0), detail: errMsg(err) }
  }
}

const formatProofMarkdown = (res: CheckSuiteResult): string => [
  "# Coordinator Native CI Check Receipt", "",
  `- Overall: **${res.ok ? "PASS" : "FAIL"}**`, `- Elapsed: ${res.elapsed_ms}ms`, `- Timestamp: ${new Date().toISOString()}`, "",
  "| Check | Status | Elapsed (ms) | Detail |", "| --- | --- | ---: | --- |",
  ...res.checks.map((c) => `| ${c.name} | ${c.status} | ${c.elapsed_ms} | ${c.detail.replace(/\|/g, "\\|")} |`), ""
].join("\n")

/** Run the native CI check suite concurrently without arbitrary wall-clock caps. */
export async function runCheckSuite(opts: RunCheckSuiteOptions): Promise<CheckSuiteResult> {
  const suiteStart = performance.now(), repoRoot = path.resolve(opts.repoRoot)
  const coreTsDir = path.resolve(opts.coreTsDir ?? path.join(repoRoot, "coordinator", "core-ts"))
  const execFn = opts.execFn ?? defaultExec, runProbesFn = opts.runProbesFn ?? (() => runIsolationProbes()), runEvalsFn = opts.runEvalsFn ?? defaultRunEvals
  const scenariosRoot = path.join(repoRoot, "coordinator", "replay", "scenarios")

  const tasks: Array<Promise<CheckEntry>> = [
    runTimedCheck("typecheck", async () => {
      const res = await execFn(["bun", "run", "tsc", "--noEmit"], coreTsDir)
      return { ok: res.code === 0, detail: res.code === 0 ? "tsc --noEmit passed" : firstLine(res.stderr || res.stdout) || `exit ${res.code}` }
    }),
    runTimedCheck("unit_tests", async () => {
      const res = await execFn(["bun", "test"], coreTsDir)
      return { ok: res.code === 0, detail: res.code === 0 ? firstLine(res.stdout) || "bun test passed" : firstLine(res.stderr || res.stdout) || `exit ${res.code}` }
    }),
    runTimedCheck("isolation_probe", async () => {
      const res = await runProbesFn()
      return { ok: res.status === "PASS" && res.vacuous === 0, detail: `status=${res.status} vacuous=${res.vacuous}`, data: { status: res.status, vacuous: res.vacuous, probes: res.probes } }
    }),
    runTimedCheck("self_healing_evals", async () => {
      const res = await runEvalsFn(path.join(coreTsDir, "evals", "cases", "seed-cases.json"))
      const ok = Number.isFinite(res.precision) && res.precision >= 0.95 && (res.precisionGatePassed ?? true) && (res.ok ?? true)
      return { ok, detail: res.detail ?? `precision=${res.precision.toFixed(3)}`, data: { precision: res.precision, recall: res.recall, tpCount: res.tpCount, fnCount: res.fnCount, fpCount: res.fpCount, tnCount: res.tnCount } }
    }),
    runTimedCheck("finding_rules", async () => {
      const res = await checkFindingRules(repoRoot, opts.rulesPath, opts.files)
      return { ok: res.ok, detail: res.ok ? `${res.checkedFiles} file(s) clean` : res.violations.map((v) => `${v.ruleId}: ${v.message} (${v.path})`).join("; "), data: { checkedFiles: res.checkedFiles, violations: res.violations } }
    }),
    runTimedCheck("no_ci_workflows", async () => {
      const res = await checkNoCiWorkflows(repoRoot)
      return { ok: res.ok, detail: res.detail, data: { files: res.files } }
    })
  ]

  if (opts.full || existsSync(scenariosRoot)) {
    tasks.push(runTimedCheck("replay_scenarios", async () => {
      if (!existsSync(scenariosRoot)) return { ok: false, detail: `Missing replay scenarios directory: ${scenariosRoot}` }
      const entries = await readdir(scenariosRoot, { withFileTypes: true }).catch(() => [])
      const dirs = entries.filter((e) => e.isDirectory()).map((e) => e.name).sort().map((n) => path.join(scenariosRoot, n)).filter((d) => existsSync(path.join(d, "journal.jsonl")))
      if (dirs.length === 0) return { ok: false, detail: `No replay scenario journals found under ${scenariosRoot}` }
      const results = await Promise.all(dirs.map((d) => verifyReplayScenario(d).then((r) => ({ dir: d, r }))))
      let totalFlipped = 0
      for (const { dir, r } of results) {
        if (!r.ok) return { ok: false, detail: `${path.basename(dir)}: ${r.detail}` }
        totalFlipped += r.flippedCount
      }
      if (totalFlipped < 1) return { ok: false, detail: "No PASS->non-PASS journal mutation flip verified across replay scenarios" }
      return { ok: true, detail: `Verified ${dirs.length} scenario(s), ${totalFlipped} PASS->non-PASS mutation flip(s)`, data: { scenarios: dirs.map((d) => path.basename(d)), flippedCount: totalFlipped } }
    }))
  }

  const checks = await Promise.all(tasks)
  const result: CheckSuiteResult = {
    ok: checks.every((c) => c.ok), elapsed_ms: Math.round(performance.now() - suiteStart),
    checks, proof_path: opts.proofPath && !opts.dryRun ? path.resolve(opts.proofPath) : null
  }
  if (opts.proofPath && !opts.dryRun) {
    const resolvedProof = path.resolve(opts.proofPath)
    await mkdir(path.dirname(resolvedProof), { recursive: true })
    await writeFile(resolvedProof, formatProofMarkdown(result), "utf8")
  }
  return result
}
