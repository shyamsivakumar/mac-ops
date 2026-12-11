import crypto from "node:crypto"
import { existsSync, readdirSync, readFileSync, realpathSync } from "node:fs"
import { chmod, copyFile, lstat, mkdir, readFile, readlink, rename, rm, stat, symlink, unlink, writeFile } from "node:fs/promises"
import os from "node:os"
import path from "node:path"
import { type CheckCacheKeyOptions, type CheckReceipt, DEFAULT_CHECK_RECEIPTS_DIR, type GateVerdictInput, buildBlindGatePrompt, computeCheckCacheKey, decideGate, readCheckReceipt, runCheckSuite, verifyGateQuoteGrounding, writeCheckReceipt } from "./gate"
import { diffTickDecisions, type TickActionSnapshot } from "./improve"
import { DEFAULT_ACP_CONFIG_PATH, checkHostLoadHeadroom, cleanupAcpWorktree, deliverAcpWorktree, loadAcpRegistry, makeAcpAdapter, resolveRepoCheckout, runHostBlindGate } from "./sandbox"
import { type CoordEvent, DEFAULT_CONFIG_DIR, DEFAULT_DECISIONS_PATH, DEFAULT_JOURNAL_DIR, DEFAULT_STATE_DIR, type FoldedState, JOURNAL_SCHEMA_VERSION, acquireLease, appendEvents, checkInvariants, execCmd, expandHome, expireLeases, foldFrom, foldState, isPidAlive, isRecord, readJournal, releaseLease, resolveConfigPath, resolveRepoRoot, resolveSelfRepo, sOpt, sha256Hex, splitLines, toMs, vendorOf } from "./state"

export { type CheckCacheKeyOptions, type CheckReceipt, DEFAULT_CHECK_RECEIPTS_DIR, computeCheckCacheKey, readCheckReceipt, writeCheckReceipt }
export const DEFAULT_CHECK_WORKTREES_DIR = path.join(DEFAULT_STATE_DIR, "check-worktrees"), DEFAULT_NODE_MODULES_CACHE_DIR = path.join(os.homedir(), ".cache", "coord-deps", "node_modules")
export const V2_TICK_LABEL = "dev.coordinator.v2.tick", ACP_SUPERVISOR_LABEL = "dev.coordinator.acp-supervisor", M1_HEALTH_LABEL = "dev.coordinator.m1-health", WATCHDOG_LABEL = "dev.coordinator.watchdog"
export const RECEIPT_FILENAME = "coordinator-installation.json"
const HEX64_RE = /^[0-9a-f]{64}$/, REPO_RE = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/, BACKOFF_MS = [900_000, 3_600_000, 14_400_000] as const, VENDOR_BREAKER_MS = 1_800_000
const KERNEL_FILE_PATHS = new Set(["coordinator/core-ts/src/state.ts", "scripts/finding_rules.json"]), KERNEL_FUNC_FILES = new Set(["coordinator/core-ts/src/loop.ts", "coordinator/core-ts/src/gate.ts"]), KERNEL_FUNC_RE = /\b(?:installCoordinator|runWatchdog|runCheckSuite)\b/

export interface RepoSkill { readonly name: string; readonly description: string; readonly path: string }
export interface RepoSkillsResult { readonly skills: ReadonlyArray<RepoSkill>; readonly text: string; readonly totalBytes: number; readonly omittedCount: number }
export interface TicketIssue { readonly repo: string; readonly number: number; readonly title: string; readonly body: string; readonly labels: ReadonlyArray<string>; readonly url?: string | null; readonly self?: boolean }
export interface CompletedRun { readonly repo: string; readonly ticket: number; readonly pr?: number | null; readonly head: string; readonly base?: string; readonly worktree: string; readonly runner: string; readonly model?: string | null; readonly thread?: string | null; readonly sessionId?: string; readonly attempt?: string; readonly acceptanceCriteria?: string; readonly bundlePath?: string }
export interface TicketRepoConfig { readonly repo: string; readonly checkout?: string; readonly maxBuilders?: number; readonly uiVisualGate?: boolean }
export interface TicketConfigResult { readonly maxLiveThreads: number; readonly repos: ReadonlyArray<TicketRepoConfig> }
export interface LaunchRequest { readonly repo: string; readonly ticket: number; readonly runner: string; readonly prompt: string; readonly attempt: string; readonly kind: "build" | "fix"; readonly pr?: number | null; readonly head?: string | null; readonly branch?: string | null; readonly checkout?: string | null; readonly stateDir?: string; readonly repoRoot?: string }
export type GhFn = (args: ReadonlyArray<string>) => Promise<{ readonly code: number; readonly stdout: string; readonly stderr: string }>
export interface TickOptions {
  readonly dryRun?: boolean; readonly journalDir?: string; readonly nowMs?: number; readonly repoRoot?: string; readonly repo?: string; readonly selfRepo?: string | null; readonly maxConcurrent?: number; readonly leaseTtlMs?: number; readonly maxLoad?: number
  readonly stateDir?: string; readonly decisionsPath?: string; readonly issues?: ReadonlyArray<TicketIssue>; readonly checkReceiptsDir?: string; readonly checkWorktreesDir?: string; readonly nodeModulesCacheDir?: string
  readonly completedRuns?: ReadonlyArray<CompletedRun>; readonly gh?: GhFn; readonly maxAttempts?: number; readonly runners?: ReadonlyArray<string>; readonly runningBinarySha?: string | null; readonly receiptBinarySha?: string | null; readonly prevPrefixHash?: string | null
  readonly launchRunner?: (req: LaunchRequest) => Promise<{ readonly ok: boolean; readonly runId?: string; readonly error?: string }>
  readonly extractDiff?: (run: CompletedRun) => Promise<{ readonly diff: string; readonly bundlePath?: string }>
  readonly runHostCheck?: (worktree: string, repoRoot: string) => Promise<{ readonly command: string; readonly exitCode: number; readonly output: string }>
  readonly runGateReviewer?: (req: { readonly prompt: string; readonly runner: string; readonly repo: string; readonly ticket: number; readonly head: string }) => Promise<{ readonly reply: string; readonly reviewerModel?: string | null; readonly thread?: string | null }>
  readonly applyBundleAndMerge?: (run: CompletedRun) => Promise<{ readonly ok: boolean; readonly detail?: string }>
}
export interface TickResult { readonly ok: boolean; readonly dryRun: boolean; readonly nowMs: number; readonly headroomOk: boolean; readonly expired: number; readonly admitted: ReadonlyArray<string>; readonly completed: ReadonlyArray<string>; readonly emitted: ReadonlyArray<CoordEvent>; readonly decisionsOpened: ReadonlyArray<string>; readonly notes: ReadonlyArray<string> }
export interface TickObservation { readonly nowMs: number; readonly headroomOk: boolean; readonly issues: ReadonlyArray<TicketIssue>; readonly runningBinarySha?: string | null; readonly receiptBinarySha?: string | null; readonly prevPrefixHash?: string | null }
export interface TickAction { readonly kind: "expire_lease" | "halt_invariant" | "open_decision" | "admit_build" | "run_gate" | "merge_pr" | "emit_observed"; readonly target: string; readonly detail?: string; readonly repo?: string; readonly ticket?: number; readonly runner?: string; readonly self?: boolean; readonly owner?: string }
export interface DecideTickConfig { readonly maxConcurrent?: number; readonly maxAttempts?: number; readonly runners?: ReadonlyArray<string> }
export interface InstallOptions { readonly checkout: string; readonly home: string; readonly dryRun?: boolean; readonly verifyOnly?: boolean; readonly intervalSeconds?: number; readonly now?: number; readonly reloadLaunchd?: boolean; readonly runCmd?: (argv: ReadonlyArray<string>) => Promise<{ readonly code: number; readonly stdout: string; readonly stderr: string }> }
export interface InstallResult { readonly ok: boolean; readonly dryRun: boolean; readonly verifyOnly: boolean; readonly verified?: boolean; readonly issues?: ReadonlyArray<string>; readonly releaseTag: string; readonly sourceBinary: string; readonly releaseDir: string; readonly stagedBinary: string; readonly currentLink: string; readonly binLink: string; readonly m1HealthLink?: string; readonly receiptPath: string; readonly plists: ReadonlyArray<string>; readonly launchctlReloaded: boolean; readonly reloadedLabels: ReadonlyArray<string>; readonly wouldWrite?: ReadonlyArray<string>; readonly error?: string }
export interface HostCheckResult { readonly command: string; readonly exitCode: number; readonly output: string; readonly cached?: boolean; readonly cacheKey?: string | null }
export interface EnsureNodeModulesOptions { readonly packageDir: string; readonly cacheRoot?: string; readonly nodeVersion?: string; readonly arch?: string; readonly readOnly?: boolean; readonly exec?: typeof execCmd }
export interface EnsureNodeModulesResult { readonly ok: boolean; readonly hit: boolean; readonly key: string | null; readonly cachePath?: string; readonly fallback?: boolean; readonly error?: string }
export interface CachedHostCheckOptions { readonly receiptsDir?: string; readonly stateDir?: string; readonly nodeModulesCacheDir?: string; readonly skipNodeModulesCache?: boolean; readonly cacheKeyOpts?: CheckCacheKeyOptions; readonly runCheck?: (worktree: string, repoRoot: string) => Promise<{ readonly command: string; readonly exitCode: number; readonly output: string }> }
export interface WarmWorktreeOptions { readonly repo: string; readonly checkout: string; readonly head: string; readonly checkWorktreesDir?: string; readonly stateDir?: string; readonly exec?: typeof execCmd }
export interface PrewarmHostCheckOptions { readonly repo: string; readonly head: string; readonly checkout?: string; readonly repoRoot?: string; readonly stateDir?: string; readonly checkReceiptsDir?: string; readonly checkWorktreesDir?: string; readonly nodeModulesCacheDir?: string; readonly skipNodeModulesCache?: boolean; readonly runHostCheck?: (worktree: string, repoRoot: string) => Promise<{ readonly command: string; readonly exitCode: number; readonly output: string }> }
export interface PrewarmHostCheckResult { readonly ok: boolean; readonly cacheKey: string | null; readonly cacheHit: boolean; readonly fallbackWorktree: boolean; readonly check: HostCheckResult }
export interface WatchdogOptions { readonly home?: string; readonly journalDir?: string; readonly nowMs?: number; readonly maxStaleMs?: number; readonly dryRun?: boolean; readonly reloadLaunchd?: boolean; readonly runCmd?: InstallOptions["runCmd"] }
export interface WatchdogResult { readonly ok: boolean; readonly action: "no_receipt" | "grace_period" | "healthy" | "rolled_back" | "no_previous"; readonly detail?: string; readonly rolledBackFrom?: string; readonly rolledBackTo?: string }

const defaultGh: GhFn = (args) => execCmd(["gh", ...args])
const insideDir = (dir: string, target: string) => { const r = path.relative(dir, target); return r.length > 0 && !r.startsWith("..") && !path.isAbsolute(r) }
const unquote = (s: string) => s.trim().replace(/^(['"])([\s\S]*)\1$/, "$2").trim()
const runnerVendor = (r: string | null | undefined, model?: string | null) => vendorOf(model) ?? (r === "claude" ? "anthropic" : r === "codex" ? "openai" : vendorOf(r))
const isSelfOriginated = (i: { readonly title?: string; readonly labels: ReadonlyArray<string>; readonly self?: boolean }) => Boolean(i.self || i.title?.startsWith("[self-heal]") || i.labels.includes("self-originated"))
const hasPrefix = (it: Iterable<string>, pref: string) => { for (const k of it) if (k.startsWith(pref)) return true; return false }
const gatePromptPath = (stateDir: string, repo: string, ticket: number, head: string) => path.join(stateDir, "gate-prompts", `${sha256Hex(`${repo}#${ticket}@${head}`).slice(0, 16)}.txt`)
const atomicWrite = async (target: string, data: string | Uint8Array, mode: number) => {
  const dir = path.dirname(target), tmp = path.join(dir, `.coord-tmp-${crypto.randomUUID().slice(0, 10)}`)
  await mkdir(dir, { recursive: true }); try { await writeFile(tmp, data); await chmod(tmp, mode); await rename(tmp, target) } catch (e) { await unlink(tmp).catch(() => undefined); throw e }
}
const atomicLink = async (target: string, dest: string) => {
  const dir = path.dirname(target), tmp = path.join(dir, `.coord-link-${crypto.randomUUID().slice(0, 10)}`)
  await mkdir(dir, { recursive: true }); try { await symlink(dest, tmp); await rename(tmp, target) } catch (e) { await unlink(tmp).catch(() => undefined); throw e }
}

/** Discover ONLY repo-local `.agents/skills/<name>/SKILL.md` entries bounded to `maxBytes` (default 2048). */
export function discoverRepoSkills(repoRoot: string, maxBytes = 2048): RepoSkillsResult {
  const skillsDir = path.join(path.resolve(repoRoot), ".agents", "skills")
  let realSkillsDir: string, entries: Array<import("node:fs").Dirent>
  try { realSkillsDir = realpathSync(skillsDir); entries = readdirSync(skillsDir, { withFileTypes: true }).sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0)) } catch { return { skills: [], text: "", totalBytes: 0, omittedCount: 0 } }
  const found: Array<RepoSkill> = []
  for (const ent of entries) {
    if (!ent.isDirectory() && !ent.isSymbolicLink()) continue
    let realSkill: string, raw: string; try { realSkill = realpathSync(path.join(skillsDir, ent.name, "SKILL.md")); if (!insideDir(realSkillsDir, realSkill)) continue; raw = readFileSync(realSkill, "utf8") } catch { continue }
    const fm = /^(?:[ \t]*\r?\n)*---[ \t]*\r?\n([\s\S]*?)\r?\n---/.exec(raw.replace(/^\uFEFF/, "")); if (!fm) continue
    let name = "", description = ""
    for (const line of splitLines(fm[1] ?? "")) { const kv = /^([A-Za-z0-9_-]+)[ \t]*:[ \t]*(.*)$/.exec(line); if (kv?.[1] === "name") name = unquote(kv[2] ?? ""); else if (kv?.[1] === "description") description = unquote(kv[2] ?? "") }
    if (name && description) found.push({ name, description, path: `.agents/skills/${ent.name}/SKILL.md` })
  }
  const lines: Array<string> = [], included: Array<RepoSkill> = []
  for (const sk of found) { const line = `- ${sk.name}: ${sk.description} (${sk.path})`; if (Buffer.byteLength([...lines, line].join("\n"), "utf8") <= maxBytes) { lines.push(line); included.push(sk) } else break }
  const text = lines.join("\n"); return { skills: included, text, totalBytes: Buffer.byteLength(text, "utf8"), omittedCount: found.length - included.length }
}

/** Build a pure builder prompt with ONLY ticket title/body, AGENT-RULES.md, repo-local skills, and optional raw findings. */
export function buildPureBuilderPrompt(input: { readonly repo: string; readonly ticket: number; readonly title: string; readonly body: string; readonly repoRoot: string; readonly repairFindings?: string | null }): string {
  let rules = ""; try { rules = readFileSync(resolveConfigPath("AGENT-RULES.md", input.repoRoot), "utf8").trim() } catch {}
  const skillsRes = discoverRepoSkills(input.repoRoot), notice = skillsRes.omittedCount > 0 ? `(${skillsRes.omittedCount} additional repo skill(s) omitted due to byte budget; inspect .agents/skills/ if needed)` : ""
  const skills = [skillsRes.text, notice].filter(Boolean).join("\n")
  return [
    `Ticket: ${input.repo}#${input.ticket}`, `Title: ${input.title.trim()}`, `Body:\n${input.body.trim()}`,
    ...(rules ? [`Rules (AGENT-RULES.md):\n${rules}`] : []), ...(skills ? [`Repo Skills:\n${skills}`] : []),
    ...(input.repairFindings ? [`Gate Findings (fix only these):\n${input.repairFindings.trim()}`] : []),
    "Instructions: Edit inside your assigned worktree only, run local repo checks, and commit your changes. Do not call gh, write PR essays, or run self-review/self-gate. Time budget: 15m. If the sandbox, toolchain, or environment is broken and blocks progress, stop without committing and emit a line 'BLOCKED_ENV: <concrete reason>'."
  ].join("\n\n")
}

/** Load `tickets.json`, filtering by `filterRepo` or skipping `maxBuilders === 0`. */
export function loadTicketRepos(repoRoot: string, filterRepo?: string): TicketConfigResult {
  let maxLiveThreads = 2, rawRepos: Record<string, unknown> = {}
  try { const p: unknown = JSON.parse(readFileSync(resolveConfigPath("tickets.json", repoRoot), "utf8")); if (isRecord(p)) { if (typeof p.maxLiveThreads === "number" && Number.isFinite(p.maxLiveThreads)) maxLiveThreads = p.maxLiveThreads; if (isRecord(p.repos)) rawRepos = p.repos } } catch {}
  const toCfg = (repo: string, v: unknown): TicketRepoConfig => { const r = isRecord(v) ? v : {}, co = sOpt(r.checkout); return { repo, ...(co ? { checkout: expandHome(co) } : {}), ...(typeof r.maxBuilders === "number" ? { maxBuilders: r.maxBuilders } : {}), ...(typeof r.uiVisualGate === "boolean" ? { uiVisualGate: r.uiVisualGate } : {}) } }
  return filterRepo ? { maxLiveThreads, repos: [toCfg(filterRepo, rawRepos[filterRepo])] } : { maxLiveThreads, repos: Object.entries(rawRepos).filter(([, v]) => !isRecord(v) || v.maxBuilders !== 0).map(([r, v]) => toCfg(r, v)) }
}

function pickRunnerModel(repoRoot: string, runner: string): string | null {
  const cfg = resolveConfigPath("acp_runners.json", repoRoot)
  return existsSync(cfg) ? loadAcpRegistry(undefined, cfg)[runner]?.default_model ?? null : null
}

/** Enqueue a builder/fixer ACP job directly to inbox without pre-creating the sandbox worktree. */
export async function defaultLaunchBuilder(req: LaunchRequest): Promise<{ readonly ok: boolean; readonly runId?: string; readonly error?: string }> {
  const checkout = req.checkout ?? resolveRepoCheckout(req.repo), model = pickRunnerModel(req.repoRoot ?? resolveRepoRoot(), req.runner)
  const runId = await makeAcpAdapter({ stateDir: req.stateDir ?? DEFAULT_STATE_DIR, runnerName: req.runner }).start({ attempt: req.attempt, kind: req.kind, title: `${req.repo}#${req.ticket}`, brief: req.prompt, repo: req.repo, ticket: req.ticket, pr: req.pr ?? null, head: req.head ?? null, runner: req.runner, base: "main", branch: req.branch ?? `coord/t-${req.ticket}`, checkout, ...(model ? { modelSelection: { model } } : {}) })
  return { ok: true, runId }
}

async function defaultExtractDiff(run: CompletedRun): Promise<{ readonly diff: string; readonly bundlePath?: string }> {
  let bundlePath = run.bundlePath
  if (!bundlePath) {
    const del = await deliverAcpWorktree({ sessionId: run.sessionId ?? `acp-${run.ticket}`, runner: run.runner, attempt: run.attempt ?? `build:${run.repo}#${run.ticket}`, kind: "build", repo: run.repo, ticket: run.ticket, pr: run.pr ?? null, head: run.head, model: run.model ?? null, title: null, worktree: run.worktree, checkout: resolveRepoCheckout(run.repo), baseSha: run.base ?? "origin/main", baseBranch: "main", targetBranch: `coord/${run.ticket}`, isGate: false }, { v: JOURNAL_SCHEMA_VERSION, ts: Date.now(), event: "run_ended", head: run.head })
    bundlePath = sOpt(del.event.data?.bundlePath) ?? undefined
  }
  const diffRes = await execCmd(["git", "-C", run.worktree, "diff", `${run.base ?? "origin/main"}..${run.head}`]); return { diff: diffRes.stdout, bundlePath }
}

async function defaultHostCheck(worktree: string, repoRoot: string, repo?: string, selfRepo?: string | null): Promise<HostCheckResult> {
  const checkSh = path.join(worktree, "scripts", "check.sh"), targetRoot = existsSync(worktree) ? worktree : repoRoot
  if (existsSync(checkSh)) { const r = await execCmd(["bash", checkSh], { cwd: worktree }); return { command: "bash scripts/check.sh", exitCode: r.code, output: `${r.stdout}\n${r.stderr}`.trim() } }
  const nMinus1 = path.join(os.homedir(), ".local", "bin", "coord"), resolvedSelf = selfRepo !== undefined ? selfRepo : resolveSelfRepo(repoRoot)
  if (resolvedSelf && repo === resolvedSelf && existsSync(nMinus1)) {
    const r = await execCmd([nMinus1, "check", "--repo", targetRoot]); return { command: `${nMinus1} check`, exitCode: r.code, output: `${r.stdout}\n${r.stderr}`.trim() }
  }
  const wtCore = path.join(worktree, "coordinator", "core-ts"), coreTsDir = existsSync(path.join(wtCore, "node_modules")) ? wtCore : path.join(repoRoot, "coordinator", "core-ts")
  const suite = await runCheckSuite({ repoRoot: targetRoot, coreTsDir })
  return { command: "coord check", exitCode: suite.ok ? 0 : 1, output: suite.checks.map((c) => `[${c.status}] ${c.name}: ${c.detail}`).join("\n") }
}

/** Lockfile-keyed node_modules cache built strictly via `npm ci` or `bun install --frozen-lockfile` and symlinked read-only. */
export async function ensureCachedNodeModules(opts: EnsureNodeModulesOptions): Promise<EnsureNodeModulesResult> {
  const pkgDir = path.resolve(opts.packageDir), npmLock = await readFile(path.join(pkgDir, "package-lock.json")).catch(() => null), bunLock = npmLock ? null : await readFile(path.join(pkgDir, "bun.lock")).catch(() => null)
  const lockBytes = npmLock ?? bunLock; if (!lockBytes) return { ok: true, hit: false, key: null }
  const isBun = !npmLock, lockName = isBun ? "bun.lock" : "package-lock.json", lockfileSha256 = sha256Hex(lockBytes), arch = opts.arch ?? process.arch
  const key = sha256Hex(JSON.stringify(isBun ? { v: 1, lockName, lockfileSha256, bunVersion: process.versions.bun ?? "", arch } : { v: 1, lockfileSha256, nodeVersion: opts.nodeVersion ?? process.versions.node ?? "", arch }))
  const cacheRoot = path.resolve(opts.cacheRoot ?? sOpt(process.env.COORD_NODE_MODULES_CACHE_DIR) ?? DEFAULT_NODE_MODULES_CACHE_DIR), entryDir = path.join(cacheRoot, key), cacheDir = path.join(entryDir, "node_modules"), readyPath = path.join(entryDir, ".ready"), targetNm = path.join(pkgDir, "node_modules"), exec = opts.exec ?? execCmd
  const linkCached = async () => { const lst = await lstat(targetNm).catch(() => null); if (lst?.isSymbolicLink() && (await readlink(targetNm).catch(() => "")) === cacheDir) return; if (lst) await rm(targetNm, { recursive: true, force: true }); await symlink(cacheDir, targetNm, "dir") }
  if (existsSync(readyPath) && existsSync(cacheDir)) { await linkCached(); return { ok: true, hit: true, key, cachePath: cacheDir } }
  const installCmd = isBun ? ["bun", "install", "--frozen-lockfile"] : ["npm", "ci", "--prefer-offline", "--no-audit", "--no-fund"]
  await mkdir(cacheRoot, { recursive: true }); const stageDir = path.join(cacheRoot, `.stage-${key.slice(0, 12)}-${crypto.randomUUID().slice(0, 8)}`); await mkdir(stageDir, { recursive: true })
  try {
    for (const f of ["package.json", isBun ? "bunfig.toml" : ".npmrc"]) if (existsSync(path.join(pkgDir, f))) await copyFile(path.join(pkgDir, f), path.join(stageDir, f))
    await copyFile(path.join(pkgDir, lockName), path.join(stageDir, lockName))
    const ci = await exec(installCmd, { cwd: stageDir }), stagedNm = path.join(stageDir, "node_modules")
    if (ci.code === 0 && existsSync(stagedNm)) {
      await mkdir(entryDir, { recursive: true })
      if (!existsSync(readyPath)) {
        try { await rename(stagedNm, cacheDir) } catch { if (!existsSync(cacheDir)) throw new Error("failed to move cached node_modules") }
        if (opts.readOnly !== false) await chmod(cacheDir, 0o555).catch(() => undefined)
        await atomicWrite(readyPath, `${JSON.stringify({ v: 1, key, lockName, lockfileSha256, arch, createdAt: Date.now() })}\n`, 0o644)
      }
      await linkCached(); return { ok: true, hit: false, key, cachePath: cacheDir }
    }
  } catch {} finally { await rm(stageDir, { recursive: true, force: true }).catch(() => undefined) }
  const lst = await lstat(targetNm).catch(() => null); if (lst?.isSymbolicLink()) await unlink(targetNm).catch(() => undefined)
  const fb = await exec(installCmd, { cwd: pkgDir })
  return { ok: fb.code === 0, hit: false, key, fallback: true, ...(fb.code !== 0 ? { error: fb.stderr || fb.stdout } : {}) }
}

/** Run host check backed by the deterministic tree-keyed receipt store (~0ms on identical tree). */
export async function runCachedHostCheck(worktree: string, repoRoot: string, opts?: CachedHostCheckOptions): Promise<HostCheckResult> {
  const receiptsDir = opts?.receiptsDir ?? sOpt(process.env.COORD_CHECK_RECEIPTS_DIR) ?? path.join(opts?.stateDir ?? DEFAULT_STATE_DIR, "check-receipts")
  const cacheKey = await computeCheckCacheKey(worktree, repoRoot, opts?.cacheKeyOpts)
  if (cacheKey) { const rec = await readCheckReceipt(cacheKey, receiptsDir); if (rec) return { command: rec.command, exitCode: rec.exitCode, output: rec.output, cached: true, cacheKey } }
  if (!opts?.skipNodeModulesCache) for (const sub of ["", "bot1", "coordinator/core-ts"]) { const dir = sub ? path.join(worktree, sub) : worktree; if (existsSync(path.join(dir, "package-lock.json")) || existsSync(path.join(dir, "bun.lock"))) await ensureCachedNodeModules({ packageDir: dir, cacheRoot: opts?.nodeModulesCacheDir }).catch(() => undefined) }
  const t0 = performance.now(), res = await (opts?.runCheck ?? defaultHostCheck)(worktree, repoRoot), elapsedMs = Math.round(performance.now() - t0)
  if (cacheKey) await writeCheckReceipt({ v: 1, key: cacheKey, command: res.command, exitCode: res.exitCode, output: res.output, elapsedMs, recordedAt: Date.now() }, receiptsDir).catch(() => undefined)
  return { ...res, cached: false, cacheKey }
}

const slugifyRepo = (repo: string) => repo.replace(/[^A-Za-z0-9._-]+/g, "__").replace(/^\.+|\.+$/g, "") || "repo"

/** Acquire a warm persistent per-repo check worktree (reset + clean preserving node_modules); fail-closed to fresh detached worktree if dirty/corrupt/locked. */
export async function withWarmCheckWorktree<T>(opts: WarmWorktreeOptions, fn: (worktree: string, info: { readonly fallback: boolean; readonly reason?: string }) => Promise<T>): Promise<{ readonly ok: true; readonly value: T; readonly fallback: boolean; readonly reason?: string } | { readonly ok: false; readonly fallback: boolean; readonly error: string }> {
  const exec = opts.exec ?? execCmd, checkout = path.resolve(opts.checkout), resolvedHead = await exec(["git", "-C", checkout, "rev-parse", "--verify", `${opts.head}^{commit}`])
  if (resolvedHead.code !== 0 || !resolvedHead.stdout.trim()) return { ok: false, fallback: false, error: resolvedHead.stderr || resolvedHead.stdout || `unknown commit ${opts.head}` }
  const expectedCommit = resolvedHead.stdout.trim(), baseDir = path.resolve(opts.checkWorktreesDir ?? sOpt(process.env.COORD_CHECK_WORKTREES_DIR) ?? path.join(opts.stateDir ?? DEFAULT_STATE_DIR, "check-worktrees")), warmWt = path.join(baseDir, slugifyRepo(opts.repo))
  if (!insideDir(baseDir, warmWt)) return { ok: false, fallback: false, error: `invalid repo slug for ${opts.repo}` }
  await mkdir(baseDir, { recursive: true })
  const lockDir = `${warmWt}.lock`, tryLock = async () => { try { await mkdir(lockDir); await writeFile(path.join(lockDir, "pid"), `${process.pid}\n`, "utf8"); return true } catch { return false } }
  let lockHeld = await tryLock(), fallbackReason: string | undefined
  if (!lockHeld) { const pid = Number.parseInt((await readFile(path.join(lockDir, "pid"), "utf8").catch(() => "")).trim(), 10); if (!Number.isInteger(pid) || !isPidAlive(pid)) { await rm(lockDir, { recursive: true, force: true }).catch(() => undefined); lockHeld = await tryLock() } }
  if (lockHeld) {
    try {
      let prepared = false; const cc = await exec(["git", "-C", checkout, "rev-parse", "--git-common-dir"]), expectedCommon = cc.code === 0 ? realpathSync(path.resolve(checkout, cc.stdout.trim())) : null
      if (existsSync(warmWt)) {
        const inside = await exec(["git", "-C", warmWt, "rev-parse", "--is-inside-work-tree"]), wc = inside.code === 0 && inside.stdout.trim() === "true" ? await exec(["git", "-C", warmWt, "rev-parse", "--git-common-dir"]) : { code: 1, stdout: "", stderr: "" }
        let wtCommon: string | null = null; if (wc.code === 0 && wc.stdout.trim()) try { wtCommon = realpathSync(path.resolve(warmWt, wc.stdout.trim())) } catch { wtCommon = null }
        if (expectedCommon && wtCommon === expectedCommon) {
          const r = await exec(["git", "-C", warmWt, "reset", "--hard"]), c = r.code === 0 ? await exec(["git", "-C", warmWt, "checkout", "--detach", "--force", expectedCommit]) : r, cln = c.code === 0 ? await exec(["git", "-C", warmWt, "clean", "-fdx", "-e", "node_modules", "-e", "bot1/node_modules", "-e", "coordinator/core-ts/node_modules"]) : c
          if (cln.code === 0) prepared = true; else fallbackReason = "warm_reset_failed"
        } else fallbackReason = "warm_corrupt_worktree"
      } else { await exec(["git", "-C", checkout, "worktree", "prune"]); const add = await exec(["git", "-C", checkout, "worktree", "add", "--detach", warmWt, expectedCommit]); if (add.code === 0) prepared = true; else fallbackReason = "warm_add_failed" }
      if (prepared) {
        const [hc, sc] = await Promise.all([exec(["git", "-C", warmWt, "rev-parse", "HEAD"]), exec(["git", "-C", warmWt, "status", "--porcelain"])])
        if (hc.code === 0 && hc.stdout.trim() === expectedCommit && sc.code === 0 && sc.stdout.trim() === "") return { ok: true, value: await fn(warmWt, { fallback: false }), fallback: false }
        fallbackReason = sc.code !== 0 ? "warm_status_failed" : sc.stdout.trim() !== "" ? "warm_dirty_worktree" : "warm_head_mismatch"
      }
    } finally { await rm(lockDir, { recursive: true, force: true }).catch(() => undefined) }
  } else fallbackReason = "warm_worktree_locked"
  const tmpWt = path.join(os.tmpdir(), `coord-gate-wt-${crypto.randomUUID().slice(0, 8)}`), add = await exec(["git", "-C", checkout, "worktree", "add", "--detach", tmpWt, expectedCommit])
  if (add.code !== 0) return { ok: false, fallback: true, error: add.stderr || add.stdout }
  try { return { ok: true, value: await fn(tmpWt, { fallback: true, reason: fallbackReason }), fallback: true, ...(fallbackReason ? { reason: fallbackReason } : {}) } }
  finally { await exec(["git", "-C", checkout, "worktree", "remove", "--force", tmpWt]); await rm(tmpWt, { recursive: true, force: true }).catch(() => undefined) }
}

/** Prewarm the persistent check worktree + tree-keyed check receipt on `run_ended` so the subsequent tick hits in ~0ms. */
export async function prewarmHostCheck(opts: PrewarmHostCheckOptions): Promise<PrewarmHostCheckResult> {
  const checkout = path.resolve(opts.checkout ?? resolveRepoCheckout(opts.repo)), repoRoot = path.resolve(opts.repoRoot ?? resolveRepoRoot()), stateDir = opts.stateDir ?? DEFAULT_STATE_DIR
  if ((await execCmd(["git", "-C", checkout, "cat-file", "-e", `${opts.head}^{commit}`])).code !== 0) await execCmd(["git", "-C", checkout, "fetch", "--prune", "origin"])
  const run = await withWarmCheckWorktree({ repo: opts.repo, checkout, head: opts.head, checkWorktreesDir: opts.checkWorktreesDir, stateDir }, (wt) =>
    runCachedHostCheck(wt, repoRoot, { receiptsDir: opts.checkReceiptsDir, stateDir, nodeModulesCacheDir: opts.nodeModulesCacheDir, skipNodeModulesCache: opts.skipNodeModulesCache, runCheck: opts.runHostCheck ?? ((w, r) => defaultHostCheck(w, r, opts.repo)) }))
  if (!run.ok) return { ok: false, cacheKey: null, cacheHit: false, fallbackWorktree: run.fallback, check: { command: "git worktree add", exitCode: 1, output: run.error } }
  return { ok: run.value.exitCode === 0, cacheKey: run.value.cacheKey ?? null, cacheHit: Boolean(run.value.cached), fallbackWorktree: run.fallback, check: run.value }
}

export function touchesKernelPath(diff: string): string | null {
  let curFile: string | null = null, inKernelHunk = false
  for (const line of splitLines(diff)) {
    if (line.startsWith("diff --git ")) { curFile = /^diff --git a\/(\S+) b\/(\S+)$/.exec(line)?.[2] ?? null; inKernelHunk = false; if (curFile && KERNEL_FILE_PATHS.has(curFile)) return curFile }
    else if (line.startsWith("+++ ")) { const t = line.slice(4).trim(), rel = t === "/dev/null" ? null : (t.startsWith("b/") ? t.slice(2) : t); if (rel) { curFile = rel; if (KERNEL_FILE_PATHS.has(rel)) return rel } }
    else if (curFile && KERNEL_FUNC_FILES.has(curFile)) {
      if (line.startsWith("@@ ")) { inKernelHunk = KERNEL_FUNC_RE.test(line); if (inKernelHunk) return curFile }
      else if ((line.startsWith("+") && !line.startsWith("+++")) || (line.startsWith("-") && !line.startsWith("---"))) if (inKernelHunk || KERNEL_FUNC_RE.test(line)) return curFile
    }
  }
  return null
}

async function recordDecisionCard(decisionsPath: string, card: Record<string, unknown>) {
  let existing: Array<unknown> = []; try { const p = JSON.parse(await readFile(decisionsPath, "utf8")); if (Array.isArray(p)) existing = p } catch {}
  await mkdir(path.dirname(decisionsPath), { recursive: true }); await writeFile(decisionsPath, `${JSON.stringify([...existing, card], null, 2)}\n`, "utf8")
}

async function extractLiveDiffAndCheck(opts: TickOptions, run: { repo: string; ticket: number; pr: number | null; head: string; base: string; checkout: string; runner: string; model: string | null }, repoRoot: string, stateDir: string) {
  const cr: CompletedRun = { repo: run.repo, ticket: run.ticket, pr: run.pr, head: run.head, base: run.base, worktree: run.checkout, runner: run.runner, model: run.model }
  if (opts.extractDiff && opts.runHostCheck) { const [d, chk] = await Promise.all([opts.extractDiff(cr), opts.runHostCheck(run.checkout, repoRoot)]); return { diff: d.diff, chk } }
  if (run.checkout && (await execCmd(["git", "-C", run.checkout, "cat-file", "-e", `${run.head}^{commit}`])).code !== 0) await execCmd(["git", "-C", run.checkout, "fetch", "--prune", "origin"])
  const diffPromise = opts.extractDiff ? opts.extractDiff(cr).then((d) => d.diff) : (async () => { let d = await execCmd(["git", "-C", run.checkout, "diff", `${run.base}..${run.head}`]); if (d.code !== 0) d = await execCmd(["git", "-C", run.checkout, "diff", `origin/${run.base}..${run.head}`]); return d.stdout })()
  if (opts.runHostCheck) { const [diff, chk] = await Promise.all([diffPromise, opts.runHostCheck(run.checkout, repoRoot)]); return { diff, chk } }
  const [diff, wtRes] = await Promise.all([diffPromise, withWarmCheckWorktree({ repo: run.repo, checkout: run.checkout, head: run.head, checkWorktreesDir: opts.checkWorktreesDir, stateDir }, (wt) => runCachedHostCheck(wt, repoRoot, { receiptsDir: opts.checkReceiptsDir, stateDir, nodeModulesCacheDir: opts.nodeModulesCacheDir, runCheck: (w, r) => defaultHostCheck(w, r, run.repo, opts.selfRepo) }))])
  return wtRes.ok ? { diff, chk: wtRes.value } : { diff, chk: { command: "git worktree add", exitCode: 1, output: wtRes.error } }
}

async function ensureOpenPr(gh: GhFn, repo: string, ticket: number, base: string, branch: string, existingPr: number | null, dryRun: boolean): Promise<number | null> {
  if (existingPr != null) return existingPr
  const ls = await gh(["pr", "list", "-R", repo, "--head", branch, "--state", "open", "--json", "number"])
  if (ls.code === 0) try { const arr: unknown = JSON.parse(ls.stdout); if (Array.isArray(arr) && isRecord(arr[0]) && typeof arr[0].number === "number") return arr[0].number } catch {}
  if (dryRun) return null
  const cr = await gh(["pr", "create", "-R", repo, "--base", base, "--head", branch, "--title", `Refs #${ticket}`, "--body", `Refs #${ticket}`]), m = cr.code === 0 ? /\/pull\/(\d+)/.exec(cr.stdout) : null
  return m?.[1] ? Number(m[1]) : null
}

function evaluateGateReply(p: { reply: string; prompt: string; head: string; builderVendor: string | null; builderThread: string | null; reviewerModel: string | null; thread: string | null; uiVisual: boolean; ok?: boolean; error?: string }) {
  if (p.ok === false && !p.reply.trim()) return { verdict: "FAIL" as const, rejected: ["error"], reason: p.error ?? "host_gate_error", repairFindings: p.error ?? "host_gate_error" }
  const g = verifyGateQuoteGrounding(p.reply, p.prompt), vInput: GateVerdictInput = g.ok ? { grounded: g.grounded, reviewerModel: p.reviewerModel, thread: p.thread } : { verdict: "FAIL", reviewerModel: p.reviewerModel, thread: p.thread }
  const d = decideGate([vInput], { head: p.head, builderVendor: p.builderVendor, builderThread: p.builderThread, uiVisual: p.uiVisual, ...(g.ok ? { prompt: p.prompt } : {}) })
  if (!g.ok) return { verdict: d.verdict === "SPLIT" ? "SPLIT" as const : "FAIL" as const, rejected: [...d.rejected, g.reason], reason: g.reason, repairFindings: `grounding_failed: ${g.reason}${g.ungroundedQuotes.length ? ` (${g.ungroundedQuotes.join(", ")})` : ""}` }
  return { verdict: d.verdict, rejected: d.rejected, reason: d.rejected[0], repairFindings: p.reply }
}

/** Pure tick decision function: enforces invariants, lease expiry, retries/backoff, self-heal slot fairness, and vendor circuit breaker. */
export function decideTick(state: FoldedState, obs: TickObservation, cfg?: DecideTickConfig): Array<TickAction> {
  const inv = checkInvariants(state, { nowMs: obs.nowMs, maxAttempts: cfg?.maxAttempts, ...(obs.receiptBinarySha !== undefined ? { expectedBinarySha: obs.receiptBinarySha } : {}), ...(obs.runningBinarySha !== undefined ? { actualBinarySha: obs.runningBinarySha } : {}), ...(obs.prevPrefixHash !== undefined ? { prevPrefixHash: obs.prevPrefixHash } : {}) })
  const actions: Array<TickAction> = [], opened = new Set<string>()
  const pushDecision = (target: string, detail: string, repo?: string, ticket?: number) => { if (!state.decisions.has(target) && !opened.has(target)) { opened.add(target); actions.push({ kind: "open_decision", target, detail, ...(repo ? { repo } : {}), ...(ticket != null ? { ticket } : {}) }) } }
  if (!inv.ok) { actions.push({ kind: "halt_invariant", target: "coordinator", detail: inv.violations.map((v) => v.key).join(",") }); for (const v of inv.violations) pushDecision(v.key, `invariant_violation:${v.detail}`); return actions }
  const expiredTargets = new Set<string>()
  for (const l of state.leases.values()) if (l.expiresAt <= obs.nowMs) { const tk = l.repo && l.ticket != null ? `${l.repo}#${l.ticket}` : l.target; expiredTargets.add(tk); actions.push({ kind: "expire_lease", target: l.target, owner: l.owner, detail: tk, ...(l.repo ? { repo: l.repo } : {}), ...(l.ticket != null ? { ticket: l.ticket } : {}) }) }
  const maxConcurrent = cfg?.maxConcurrent ?? 2, maxAttempts = cfg?.maxAttempts ?? 3, runners = cfg?.runners ?? ["codex"]
  const issueByTarget = new Map<string, TicketIssue>(); for (const i of obs.issues) issueByTarget.set(`${i.repo}#${i.number}`, i)
  let activeCount = 0, activeSelf = 0
  for (const l of state.leases.values()) {
    if (l.expiresAt <= obs.nowMs) continue; activeCount += 1
    const tk = l.repo && l.ticket != null ? `${l.repo}#${l.ticket}` : l.target, iss = issueByTarget.get(tk), ts = state.tickets.get(tk)
    if (l.reason === "self-originated" || (iss && isSelfOriginated(iss)) || (ts?.kind === "running" && state.runs.get(ts.attempt)?.data?.self === true)) activeSelf += 1
  }
  if (obs.headroomOk && runners.length > 0) {
    const canAdmit = (iss: TicketIssue) => {
      if (iss.labels.some((l) => l === "stage:started" || l === "stage:backlog")) return { ok: false, max: false }
      const target = `${iss.repo}#${iss.number}`
      if (expiredTargets.has(target) || state.merged.has(target) || state.decisions.has(target) || opened.has(target) || hasPrefix(state.completedBuilders.keys(), `${target}@`) || hasPrefix(state.inFlightGates, `${target}@`) || hasPrefix(state.unhandledVerdicts.keys(), `${target}@`)) return { ok: false, max: false }
      const t = state.tickets.get(target); if (t && t.kind !== "idle") return { ok: false, max: false }
      const attempts = t?.attempts ?? 0; if (attempts >= maxAttempts) return { ok: false, max: true }
      if (t?.lastFailedAt != null && obs.nowMs - t.lastFailedAt < BACKOFF_MS[Math.min(Math.max(0, attempts - 1), BACKOFF_MS.length - 1)]!) return { ok: false, max: false }
      return { ok: true, max: false }
    }
    const eligible = obs.issues.map((iss) => ({ iss, chk: canAdmit(iss) })); let rIdx = 0
    const pickRunner = () => { for (let off = 0; off < runners.length; off += 1) { const r = runners[(rIdx + off) % runners.length]!, v = runnerVendor(r), vf = v ? state.vendorFailures.get(v) : undefined; if (!vf || vf.consecutive < 3 || obs.nowMs - vf.lastAt > VENDOR_BREAKER_MS) { rIdx = (rIdx + off + 1) % runners.length; return r } } return null }
    for (let i = 0; i < eligible.length; i += 1) {
      const { iss, chk } = eligible[i]!, target = `${iss.repo}#${iss.number}`
      if (chk.max) { pushDecision(target, "max_attempts_reached", iss.repo, iss.number); continue }
      if (!chk.ok || activeCount >= maxConcurrent) continue
      const self = isSelfOriginated(iss)
      if (self && activeSelf >= 1 && eligible.slice(i + 1).some((x) => x.chk.ok && !isSelfOriginated(x.iss))) continue
      const runner = pickRunner(); if (!runner) { pushDecision("vendor_circuit_open", "vendor_circuit_open"); break }
      actions.push({ kind: "admit_build", target, detail: runner, repo: iss.repo, ticket: iss.number, runner, self }); activeCount += 1; if (self) activeSelf += 1
    }
  }
  for (const [key, bEv] of state.completedBuilders.entries()) if (bEv.repo && bEv.ticket != null && bEv.head && !state.inFlightGates.has(key) && !state.merged.has(`${bEv.repo}#${bEv.ticket}`) && !state.decisions.has(`${bEv.repo}#${bEv.ticket}`) && !state.unhandledVerdicts.has(key)) actions.push({ kind: "run_gate", target: `${bEv.repo}#${bEv.ticket}`, detail: bEv.head, repo: bEv.repo, ticket: bEv.ticket })
  for (const [, vEv] of state.unhandledVerdicts.entries()) if (vEv.repo && vEv.ticket != null && vEv.head && !state.merged.has(`${vEv.repo}#${vEv.ticket}`) && !state.decisions.has(`${vEv.repo}#${vEv.ticket}`)) actions.push({ kind: "merge_pr", target: `${vEv.repo}#${vEv.ticket}`, detail: vEv.head, repo: vEv.repo, ticket: vEv.ticket })
  return actions
}

async function resolveGateDecision(p: {
  opts: TickOptions; state: FoldedState; gh: GhFn; repoRoot: string; stateDir: string; nowMs: number; nowSec: number; repo: string; ticket: number
  pr: number | null; head: string; base: string; branch: string; checkout: string; builderRunner: string; builderVendor: string | null; gateVendor: string | null
  acceptanceCriteria: string; decisionVerdict: string; repairFindings: string; diff?: string; worktreeForCleanup?: string; journalEvents: ReadonlyArray<CoordEvent>
  emitted: Array<CoordEvent>; completed: Array<string>; decisionsOpened: Array<string>; notes: Array<string>
}) {
  const target = `${p.repo}#${p.ticket}`, dryRun = Boolean(p.opts.dryRun)
  const openNeed = async (reason: string, extra?: Record<string, unknown>) => {
    if (!dryRun) await recordDecisionCard(p.opts.decisionsPath ?? DEFAULT_DECISIONS_PATH, { target, repo: p.repo, ticket: p.ticket, pr: p.pr, head: p.head, verdict: p.decisionVerdict, reason, ...(extra ?? {}), ts: p.nowMs })
    p.emitted.push({ v: JOURNAL_SCHEMA_VERSION, ts: p.nowMs, event: "decision_opened", actor: "tick", repo: p.repo, ticket: p.ticket, pr: p.pr, head: p.head, kind: "needs_you", data: { id: target, reason, ...(extra ?? {}) } }, releaseLease(target, "tick", "needs_you", p.nowMs)); p.decisionsOpened.push(target)
  }
  if (p.decisionVerdict === "PASS") {
    if (p.builderVendor && (!p.gateVendor || p.builderVendor === p.gateVendor)) { await openNeed("same_vendor_merge", { builderVendor: p.builderVendor, gateVendor: p.gateVendor }); return }
    const selfRepo = p.opts.selfRepo !== undefined ? p.opts.selfRepo : resolveSelfRepo(p.repoRoot)
    if (selfRepo && p.repo === selfRepo) {
      let diffText = p.diff
      if (diffText === undefined && p.opts.extractDiff) diffText = (await p.opts.extractDiff({ repo: p.repo, ticket: p.ticket, pr: p.pr, head: p.head, base: p.base, worktree: p.checkout, runner: p.builderRunner })).diff
      else if (diffText === undefined && p.checkout) { const d = await execCmd(["git", "-C", p.checkout, "diff", `${p.base}..${p.head}`]); if (d.code === 0) diffText = d.stdout }
      const kernelHit = diffText ? touchesKernelPath(diffText) : null; if (kernelHit) { await openNeed("kernel_path_touch", { path: kernelHit }); return }
      let installedAtMs = 0
      try { const rec: unknown = JSON.parse(readFileSync(path.join(p.stateDir, RECEIPT_FILENAME), "utf8")); if (isRecord(rec) && typeof rec.installed_at === "number" && Number.isFinite(rec.installed_at)) installedAtMs = toMs(rec.installed_at) } catch {}
      const replay = replayJournalWindow(p.journalEvents, { nowMs: p.nowMs, ...(installedAtMs > 0 ? { sinceMs: Math.max(p.nowMs - 7 * 86_400_000, installedAtMs) } : {}), maxConcurrent: p.opts.maxConcurrent }); if (!replay.ok) { await openNeed("replay_decision_diff", { diffCount: replay.diffCount }); return }
    }
    if (!dryRun) {
      let mRes: { readonly ok: boolean; readonly detail?: string }
      if (p.opts.applyBundleAndMerge) mRes = await p.opts.applyBundleAndMerge({ repo: p.repo, ticket: p.ticket, pr: p.pr, head: p.head, worktree: p.worktreeForCleanup ?? p.checkout, runner: p.builderRunner })
      else {
        const mergePr = p.pr ?? await (async () => { const ls = await p.gh(["pr", "list", "-R", p.repo, "--head", p.branch, "--state", "open", "--json", "number"]); if (ls.code === 0) try { const a: unknown = JSON.parse(ls.stdout); if (Array.isArray(a) && isRecord(a[0]) && typeof a[0].number === "number") return a[0].number } catch {} return null })()
        mRes = mergePr == null ? { ok: false, detail: "missing_pr" } : await p.gh(["pr", "merge", String(mergePr), "-R", p.repo, "--squash", "--match-head-commit", p.head]).then((r) => (r.code === 0 ? { ok: true } : { ok: false, detail: r.stderr || r.stdout }))
      }
      if (!mRes.ok) { p.notes.push(`merge failed ${target}: ${mRes.detail ?? "unknown"}`); return }
      await p.gh(["issue", "close", String(p.ticket), "-R", p.repo, "--comment", `Merged ${p.head}`])
      if (p.worktreeForCleanup) await cleanupAcpWorktree(p.worktreeForCleanup).catch(() => false)
    }
    p.emitted.push({ v: JOURNAL_SCHEMA_VERSION, ts: p.nowMs, event: "pr_merged", actor: "tick", repo: p.repo, ticket: p.ticket, pr: p.pr, head: p.head, runner: p.builderRunner, data: { ...(p.builderVendor ? { builderVendor: p.builderVendor } : {}), ...(p.gateVendor ? { gateVendor: p.gateVendor } : {}), verdict: p.decisionVerdict } }, releaseLease(target, "tick", "merged", p.nowMs)); p.completed.push(target); return
  }
  const rounds = Math.max(p.state.fixRounds.get(target) ?? 0, p.pr != null ? (p.state.fixRounds.get(`${p.repo}#${p.pr}`) ?? 0) : 0)
  if (rounds < 1) {
    const fixAttempt = `fix:${target}:${p.nowSec}`, fixPrompt = buildPureBuilderPrompt({ repo: p.repo, ticket: p.ticket, title: `Fix gate findings for #${p.ticket}`, body: p.acceptanceCriteria, repoRoot: p.repoRoot, repairFindings: p.repairFindings })
    if (!dryRun) { const lr = await (p.opts.launchRunner ?? defaultLaunchBuilder)({ repo: p.repo, ticket: p.ticket, runner: p.builderRunner, prompt: fixPrompt, attempt: fixAttempt, kind: "fix", pr: p.pr, head: p.head, branch: p.branch, checkout: p.checkout, stateDir: p.stateDir, repoRoot: p.repoRoot }); if (!lr.ok) { p.notes.push(`fix launch failed ${target}: ${lr.error ?? "unknown"}`); return } }
    p.emitted.push({ v: JOURNAL_SCHEMA_VERSION, ts: p.nowMs, event: "run_started", actor: "tick", repo: p.repo, ticket: p.ticket, pr: p.pr, head: p.head, runner: p.builderRunner, attempt: fixAttempt, kind: "fix" })
  } else await openNeed("gate_failed_after_fix")
}

async function stopExpiredAcpSessions(stateDir: string, expiredTargets: Set<string>) {
  if (expiredTargets.size === 0) return
  const adapter = makeAcpAdapter({ stateDir }), sessions = await adapter.list(); let supSessions: Record<string, unknown> = {}
  try { const raw: unknown = JSON.parse(await readFile(path.join(stateDir, "acp-supervisor.json"), "utf8")); if (isRecord(raw) && isRecord(raw.sessions)) supSessions = raw.sessions } catch {}
  const match = (txt: string | null | undefined) => { if (!txt) return false; for (const tgt of expiredTargets) { const i = txt.indexOf(tgt); if (i !== -1 && (!txt[i - 1] || !/[A-Za-z0-9_#/-]/.test(txt[i - 1]!)) && (!txt[i + tgt.length] || !/[0-9]/.test(txt[i + tgt.length]!))) return true } return false }
  for (const [sid, st] of Object.entries(sessions)) if (st.active) { const r = isRecord(supSessions[sid]) ? supSessions[sid] : null; if (match(st.title) || match(r ? sOpt(r.title) : null) || match(r ? sOpt(r.attempt) : null)) await adapter.stop(sid) }
}

export async function executeTick(
  state: FoldedState, actions: ReadonlyArray<TickAction>, obs: TickObservation,
  ctx: { opts: TickOptions; gh: GhFn; repoRoot: string; stateDir: string; repoCfgMap: Map<string, TicketRepoConfig>; issueMap: Map<string, TicketIssue>; leaseTtlMs: number; journalEvents: ReadonlyArray<CoordEvent>; maxConcurrent?: number }
) {
  const { opts, gh, repoRoot, stateDir, repoCfgMap, issueMap, leaseTtlMs, journalEvents } = ctx, nowMs = obs.nowMs, nowSec = Math.floor(nowMs / 1000), dryRun = Boolean(opts.dryRun)
  const emitted: Array<CoordEvent> = [], notes: Array<string> = [], admitted: Array<string> = [], completed: Array<string> = [], decisionsOpened: Array<string> = []
  if (actions.length > 0) emitted.push({ v: JOURNAL_SCHEMA_VERSION, ts: nowMs, event: "tick_observed", actor: "tick", data: { headroomOk: obs.headroomOk, ...(ctx.maxConcurrent !== undefined ? { maxConcurrent: ctx.maxConcurrent } : {}), issues: obs.issues.map((i) => ({ repo: i.repo, number: i.number, labels: i.labels, self: isSelfOriginated(i) })), actions: actions.map((a) => ({ kind: a.kind, target: a.target, ...(a.detail ? { detail: a.detail } : {}) })) } })
  const expActions = actions.filter((a) => a.kind === "expire_lease"), expEvents = expActions.length > 0 ? expireLeases(state, nowMs) : []
  if (expEvents.length > 0) { emitted.push(...expEvents); if (!dryRun) await stopExpiredAcpSessions(stateDir, new Set(expActions.map((a) => a.detail ?? a.target))).catch(() => {}) }
  const halted = actions.find((a) => a.kind === "halt_invariant")
  for (const a of actions) {
    if (a.kind === "open_decision") {
      if (!dryRun) await recordDecisionCard(opts.decisionsPath ?? DEFAULT_DECISIONS_PATH, { target: a.target, repo: a.repo ?? null, ticket: a.ticket ?? null, reason: a.detail ?? "decision_opened", ts: nowMs })
      emitted.push({ v: JOURNAL_SCHEMA_VERSION, ts: nowMs, event: "decision_opened", actor: "tick", repo: a.repo ?? null, ticket: a.ticket ?? null, kind: "needs_you", data: { id: a.target, reason: a.detail ?? "decision_opened" } }); decisionsOpened.push(a.target)
    } else if (a.kind === "admit_build" && a.repo && a.ticket != null) {
      const iss = issueMap.get(a.target); if (!iss) continue
      const runner = a.runner ?? a.detail ?? "claude", acq = acquireLease(state, a.target, "tick", leaseTtlMs, nowMs, { repo: a.repo, ticket: a.ticket }); if (!acq.ok) continue
      const attempt = `build:${a.target}:${nowSec}`, prompt = buildPureBuilderPrompt({ repo: a.repo, ticket: a.ticket, title: iss.title, body: iss.body, repoRoot })
      if (!dryRun) { const lr = await (opts.launchRunner ?? defaultLaunchBuilder)({ repo: a.repo, ticket: a.ticket, runner, prompt, attempt, kind: "build", checkout: repoCfgMap.get(a.repo)?.checkout, stateDir, repoRoot }); if (!lr.ok) { notes.push(`launch failed ${a.target}: ${lr.error ?? "unknown"}`); emitted.push(releaseLease(a.target, "tick", "launch_failed", nowMs)); continue } }
      admitted.push(a.target); emitted.push(acq.event, { v: JOURNAL_SCHEMA_VERSION, ts: nowMs, event: "run_started", actor: "tick", repo: a.repo, ticket: a.ticket, runner, attempt, kind: "build", ...(a.self ? { data: { self: true } } : {}) })
    }
  }
  if (halted) { notes.push(`halt_invariant: ${halted.detail ?? "violation"}`); return { ok: false, expired: expEvents.length, admitted, completed, emitted, decisionsOpened, notes } }
  const dispatchGate = async (g: { repo: string; ticket: number; pr: number | null; head: string; base: string; branch: string; checkout: string; builderRunner: string; builderModel: string | null; builderThread: string | null; acceptanceCriteria: string; diff: string; chk: { command: string; exitCode: number; output: string }; worktreeForCleanup?: string }) => {
    const target = `${g.repo}#${g.ticket}`, gateAttempt = `gate:${target}:${g.head.slice(0, 7)}`, builderVendor = runnerVendor(g.builderRunner, g.builderModel)
    emitted.push({ v: JOURNAL_SCHEMA_VERSION, ts: nowMs, event: "check_ran", actor: "tick", repo: g.repo, ticket: g.ticket, pr: g.pr, head: g.head, data: { command: g.chk.command, exit_code: g.chk.exitCode } })
    if (g.chk.exitCode !== 0) { await resolveGateDecision({ opts, state, gh, repoRoot, stateDir, nowMs, nowSec, repo: g.repo, ticket: g.ticket, pr: g.pr, head: g.head, base: g.base, branch: g.branch, checkout: g.checkout, builderRunner: g.builderRunner, builderVendor, gateVendor: null, acceptanceCriteria: g.acceptanceCriteria, decisionVerdict: "FAIL", repairFindings: g.chk.output, diff: g.diff, worktreeForCleanup: g.worktreeForCleanup, journalEvents, emitted, completed, decisionsOpened, notes }); return }
    const uiVisual = Boolean(repoCfgMap.get(g.repo)?.uiVisualGate && issueMap.get(target)?.labels.includes("type:ui"))
    const gatePrompt = buildBlindGatePrompt({ repo: g.repo, ticket: g.ticket, pr: g.pr, head: g.head, acceptanceCriteria: g.acceptanceCriteria, diff: g.diff, checkCommand: g.chk.command, checkExitCode: g.chk.exitCode, checkOutput: g.chk.output, uiVisual })
    if (!dryRun) await atomicWrite(gatePromptPath(stateDir, g.repo, g.ticket, g.head), gatePrompt, 0o644)
    const gateRunner = builderVendor === "anthropic" ? "codex" : "claude", gateModel = pickRunnerModel(repoRoot, gateRunner) ?? (gateRunner === "claude" ? "opus" : "gpt-6.2-sol")
    if (opts.runGateReviewer || (gateRunner === "claude" && !dryRun)) {
      const rev = opts.runGateReviewer ? await opts.runGateReviewer({ prompt: gatePrompt, runner: gateRunner, repo: g.repo, ticket: g.ticket, head: g.head }) : await runHostBlindGate({ prompt: gatePrompt, model: gateModel })
      const revModel = rev.reviewerModel ?? gateModel, ev = evaluateGateReply({ reply: rev.reply, prompt: gatePrompt, head: g.head, builderVendor, builderThread: g.builderThread, reviewerModel: revModel, thread: rev.thread ?? null, uiVisual, ok: "ok" in rev && typeof rev.ok === "boolean" ? rev.ok : true, error: "error" in rev && typeof rev.error === "string" ? rev.error : undefined })
      emitted.push({ v: JOURNAL_SCHEMA_VERSION, ts: nowMs, event: "gate_verdict", actor: "tick", repo: g.repo, ticket: g.ticket, pr: g.pr, head: g.head, model: revModel, runner: gateRunner, thread: rev.thread ?? null, data: { verdict: ev.verdict, rejected: ev.rejected, ...(ev.reason ? { reason: ev.reason } : {}) } })
      await resolveGateDecision({ opts, state, gh, repoRoot, stateDir, nowMs, nowSec, repo: g.repo, ticket: g.ticket, pr: g.pr, head: g.head, base: g.base, branch: g.branch, checkout: g.checkout, builderRunner: g.builderRunner, builderVendor, gateVendor: runnerVendor(gateRunner, revModel), acceptanceCriteria: g.acceptanceCriteria, decisionVerdict: ev.verdict, repairFindings: ev.repairFindings || g.chk.output, diff: g.diff, worktreeForCleanup: g.worktreeForCleanup, journalEvents, emitted, completed, decisionsOpened, notes })
    } else {
      if (!dryRun) await makeAcpAdapter({ stateDir, runnerName: gateRunner }).start({ attempt: gateAttempt, kind: "gate", title: `Gate ${target}`, brief: gatePrompt, repo: g.repo, ticket: g.ticket, pr: g.pr, head: g.head, runner: gateRunner, base: g.base, branch: g.branch, checkout: g.checkout, uiVisual, ...(gateModel ? { modelSelection: { model: gateModel } } : {}) })
      emitted.push({ v: JOURNAL_SCHEMA_VERSION, ts: nowMs, event: "run_started", actor: "tick", repo: g.repo, ticket: g.ticket, pr: g.pr, head: g.head, runner: gateRunner, model: gateModel, attempt: gateAttempt, kind: "gate" })
    }
  }
  for (const run of opts.completedRuns ?? []) {
    const { diff } = await (opts.extractDiff ?? defaultExtractDiff)(run), chk = await (opts.runHostCheck ?? ((w, r) => defaultHostCheck(w, r, run.repo, opts.selfRepo)))(run.worktree, repoRoot)
    await dispatchGate({ repo: run.repo, ticket: run.ticket, pr: run.pr ?? null, head: run.head, base: run.base ?? "main", branch: `coord/t-${run.ticket}`, checkout: repoCfgMap.get(run.repo)?.checkout ?? run.worktree, builderRunner: run.runner, builderModel: run.model ?? null, builderThread: run.thread ?? null, acceptanceCriteria: run.acceptanceCriteria ?? "", diff, chk, worktreeForCleanup: run.worktree })
  }
  const ensureIssue = async (repo: string, ticket: number) => {
    const k = `${repo}#${ticket}`; if (issueMap.has(k) || dryRun) return issueMap.get(k)
    const r = await gh(["issue", "view", String(ticket), "-R", repo, "--json", "number,title,body,labels,url"])
    if (r.code === 0) try { const raw: unknown = JSON.parse(r.stdout); if (isRecord(raw)) { const iss: TicketIssue = { repo, number: Number(raw.number ?? ticket), title: String(raw.title ?? ""), body: String(raw.body ?? ""), labels: Array.isArray(raw.labels) ? raw.labels.map((l) => (isRecord(l) ? String(l.name ?? "") : String(l))) : [], url: sOpt(raw.url) }; issueMap.set(k, iss); return iss } } catch {}
    return undefined
  }
  for (const a of actions) {
    if (a.kind === "run_gate" && a.repo && a.ticket != null && a.detail) {
      const bEv = state.completedBuilders.get(`${a.repo}#${a.ticket}@${a.detail}`); if (!bEv) continue
      const bd = isRecord(bEv.data) ? bEv.data : {}, branch = sOpt(bd.branch) ?? `coord/t-${a.ticket}`, base = sOpt(bd.base) ?? "main", checkout = sOpt(bd.checkout) ?? repoCfgMap.get(a.repo)?.checkout ?? (opts.extractDiff && opts.runHostCheck ? "" : resolveRepoCheckout(a.repo))
      const builderRunner = sOpt(bEv.runner) ?? sOpt(bd.runner) ?? "claude", builderModel = sOpt(bEv.model) ?? sOpt(bd.model)
      const [{ diff, chk }, pr, iss] = await Promise.all([extractLiveDiffAndCheck(opts, { repo: a.repo, ticket: a.ticket, pr: bEv.pr ?? null, head: a.detail, base, checkout, runner: builderRunner, model: builderModel }, repoRoot, stateDir), ensureOpenPr(gh, a.repo, a.ticket, base, branch, bEv.pr ?? null, dryRun), ensureIssue(a.repo, a.ticket)])
      await dispatchGate({ repo: a.repo, ticket: a.ticket, pr, head: a.detail, base, branch, checkout, builderRunner, builderModel, builderThread: bEv.thread ?? null, acceptanceCriteria: iss?.body ?? "", diff, chk })
    } else if (a.kind === "merge_pr" && a.repo && a.ticket != null && a.detail) {
      const vEv = state.unhandledVerdicts.get(`${a.repo}#${a.ticket}@${a.detail}`); if (!vEv) continue
      const vd = isRecord(vEv.data) ? vEv.data : {}; let bRun: CoordEvent | undefined
      for (const r of state.runs.values()) if (r.repo === a.repo && r.ticket === a.ticket && (r.kind === "build" || r.kind === "fix") && (!bRun || r.head === a.detail || (!bRun.head && r.ts >= bRun.ts))) bRun = r
      const bd = isRecord(bRun?.data) ? bRun.data : {}, builderRunner = sOpt(bRun?.runner) ?? sOpt(bd.runner) ?? "claude", builderVendor = sOpt(vd.builderVendor) ?? runnerVendor(builderRunner, bRun?.model ?? sOpt(bd.model))
      const reviewerModel = sOpt(vEv.model) ?? sOpt(vd.reviewerModel), reply = typeof vd.reply === "string" ? vd.reply : "", [prompt, iss] = await Promise.all([readFile(gatePromptPath(stateDir, a.repo, a.ticket, a.detail), "utf8").catch(() => ""), ensureIssue(a.repo, a.ticket)])
      const ev = evaluateGateReply({ reply, prompt, head: a.detail, builderVendor, builderThread: bRun?.thread ?? null, reviewerModel, thread: vEv.thread ?? null, uiVisual: Boolean(repoCfgMap.get(a.repo)?.uiVisualGate && iss?.labels.includes("type:ui")) })
      await resolveGateDecision({ opts, state, gh, repoRoot, stateDir, nowMs, nowSec, repo: a.repo, ticket: a.ticket, pr: vEv.pr ?? bRun?.pr ?? null, head: a.detail, base: sOpt(vd.base) ?? sOpt(bd.base) ?? "main", branch: sOpt(vd.branch) ?? sOpt(bd.branch) ?? `coord/t-${a.ticket}`, checkout: sOpt(vd.checkout) ?? sOpt(bd.checkout) ?? repoCfgMap.get(a.repo)?.checkout ?? "", builderRunner, builderVendor, gateVendor: runnerVendor(vEv.runner, reviewerModel), acceptanceCriteria: iss?.body ?? "", decisionVerdict: ev.verdict, repairFindings: reply || sOpt(vd.reason) || ev.repairFindings, journalEvents, emitted, completed, decisionsOpened, notes })
    }
  }
  return { ok: true, expired: expEvents.length, admitted, completed, emitted, decisionsOpened, notes }
}

/** 3-stage coordinator tick: (1) state + invariants + lease expiry + headroom, (2) admit todo -> sandbox builder, (3) check + blind gate -> merge/fix/needs-you. */
export async function runTick(opts: TickOptions = {}): Promise<TickResult> {
  const nowMs = opts.nowMs ?? Date.now(), dryRun = Boolean(opts.dryRun), journalDir = opts.journalDir ?? DEFAULT_JOURNAL_DIR, stateDir = opts.stateDir ?? DEFAULT_STATE_DIR, repoRoot = opts.repoRoot ?? resolveRepoRoot()
  const lockDir = path.join(stateDir, ".tick.lock"), tryLock = async () => { try { await mkdir(lockDir); await writeFile(path.join(lockDir, "pid"), `${process.pid}\n`, "utf8"); return true } catch { return false } }
  let locked = false
  if (!dryRun) {
    await mkdir(stateDir, { recursive: true }); locked = await tryLock()
    if (!locked) { const pid = Number.parseInt((await readFile(path.join(lockDir, "pid"), "utf8").catch(() => "")).trim(), 10), st = await stat(lockDir).catch(() => null); if (Number.isInteger(pid) ? !isPidAlive(pid) : Boolean(st && Date.now() - st.mtimeMs > 2000)) { await rm(lockDir, { recursive: true, force: true }).catch(() => undefined); locked = await tryLock() } }
    if (!locked) return { ok: true, dryRun, nowMs, headroomOk: true, expired: 0, admitted: [], completed: [], emitted: [], decisionsOpened: [], notes: ["tick_locked"] }
  }
  try {
    const cfg = loadTicketRepos(repoRoot, opts.repo), repoCfgMap = new Map(cfg.repos.map((r) => [r.repo, r])), gh = opts.gh ?? defaultGh, maxConcurrent = opts.maxConcurrent ?? Math.min(4, cfg.maxLiveThreads ?? 2), leaseTtlMs = opts.leaseTtlMs ?? 900_000
    const jr = await readJournal(journalDir).catch(() => ({ events: [] as Array<CoordEvent>, unknown: [], unreadable: 0 })), state = foldState(jr.events, nowMs), headroom = checkHostLoadHeadroom(opts.maxLoad), issueMap = new Map<string, TicketIssue>()
    const issues: Array<TicketIssue> = opts.issues ? [...opts.issues] : [], notes: Array<string> = []
    if (headroom.ok && !opts.issues) {
      const repoResults = await Promise.all(cfg.repos.map(async (rc) => {
        const res = await gh(["issue", "list", "-R", rc.repo, "--label", "stage:todo", "--state", "open", "--json", "number,title,body,labels,url", "--limit", "50"])
        if (res.code !== 0) return { issues: [] as Array<TicketIssue>, note: `gh issue list failed (${rc.repo}: ${res.code})` }
        const parsed: Array<TicketIssue> = []; try { const raw: unknown = JSON.parse(res.stdout); if (Array.isArray(raw)) for (const r of raw) if (isRecord(r)) parsed.push({ repo: rc.repo, number: Number(r.number), title: String(r.title ?? ""), body: String(r.body ?? ""), labels: Array.isArray(r.labels) ? r.labels.map((l) => (isRecord(l) ? String(l.name ?? "") : String(l))) : [], url: sOpt(r.url) }) } catch {}
        return { issues: parsed, note: null as string | null }
      }))
      for (const rr of repoResults) { issues.push(...rr.issues); if (rr.note) notes.push(rr.note) }
    } else if (!headroom.ok) notes.push("headroom_exceeded: skipped stage 2 admissions")
    for (const iss of issues) issueMap.set(`${iss.repo}#${iss.number}`, iss)
    const obs: TickObservation = { nowMs, headroomOk: headroom.ok, issues, ...(opts.runningBinarySha !== undefined ? { runningBinarySha: opts.runningBinarySha } : {}), ...(opts.receiptBinarySha !== undefined ? { receiptBinarySha: opts.receiptBinarySha } : {}), ...(opts.prevPrefixHash !== undefined ? { prevPrefixHash: opts.prevPrefixHash } : {}) }
    const actions = decideTick(state, obs, { maxConcurrent, maxAttempts: opts.maxAttempts, runners: opts.runners })
    const res = await executeTick(state, actions, obs, { opts, gh, repoRoot, stateDir, repoCfgMap, issueMap, leaseTtlMs, journalEvents: jr.events, maxConcurrent })
    res.notes.unshift(...notes)
    const lastTickEnd = jr.events.reduce((mx, e) => (e.event === "tick_ended" ? Math.max(mx, toMs(e.ts)) : mx), -Infinity)
    if (!dryRun && (res.emitted.length > 0 || nowMs - lastTickEnd >= 300_000)) {
      res.emitted.push({ v: JOURNAL_SCHEMA_VERSION, ts: nowMs, event: "tick_ended", actor: "tick", data: { admitted: res.admitted.length, completed: res.completed.length, decisions: res.decisionsOpened.length } })
      await appendEvents(journalDir, res.emitted, nowMs)
    }
    return { ok: res.ok, dryRun, nowMs, headroomOk: headroom.ok, expired: res.expired, admitted: res.admitted, completed: res.completed, emitted: res.emitted, decisionsOpened: res.decisionsOpened, notes: res.notes }
  } finally { if (locked) await rm(lockDir, { recursive: true, force: true }).catch(() => undefined) }
}

const escapeXml = (s: string) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&apos;")

/** Render a launchd XML plist for `dev.coordinator.v2.tick`, `dev.coordinator.acp-supervisor`, or `dev.coordinator.watchdog`. */
export function renderLaunchdPlist(label: typeof V2_TICK_LABEL | typeof ACP_SUPERVISOR_LABEL | typeof WATCHDOG_LABEL, home: string, intervalSeconds?: number, checkout?: string): string {
  const resolved = path.resolve(home), isTick = label === V2_TICK_LABEL, isWd = label === WATCHDOG_LABEL
  const logPath = escapeXml(path.join(resolved, "Library", "Logs", "coordinator", isTick ? "v2-tick.log" : isWd ? "watchdog.log" : "acp-supervisor.log"))
  const pathEnv = escapeXml(`${path.join(resolved, ".local", "bin")}:${path.join(resolved, ".bun", "bin")}:/opt/homebrew/bin:/usr/bin:/bin`)
  const bin = isWd ? path.join(resolved, ".local", "lib", "coordinator", "previous", "coord") : path.join(resolved, ".local", "bin", "coord")
  const sched = isTick ? [`  <key>StartInterval</key>\n  <integer>${intervalSeconds ?? 60}</integer>`, "  <key>WatchPaths</key>", "  <array>", `    <string>${escapeXml(path.join(resolved, ".local", "state", "coordinator", "journal"))}</string>`, "  </array>"] : isWd ? [`  <key>StartInterval</key>\n  <integer>${intervalSeconds ?? 300}</integer>`] : ["  <key>KeepAlive</key>\n  <true/>"]
  return [
    '<?xml version="1.0" encoding="UTF-8"?>', '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">',
    '<plist version="1.0">', "<dict>", `  <key>Label</key>`, `  <string>${label}</string>`, "  <key>ProgramArguments</key>", "  <array>",
    `    <string>${escapeXml(bin)}</string>`, `    <string>${isTick ? "tick" : isWd ? "watchdog" : "acp-serve"}</string>`, "  </array>", ...sched,
    "  <key>RunAtLoad</key>", "  <true/>", "  <key>EnvironmentVariables</key>", "  <dict>", `    <key>HOME</key>\n    <string>${escapeXml(resolved)}</string>`, `    <key>PATH</key>\n    <string>${pathEnv}</string>`,
    ...(checkout ? [`    <key>COORD_ROOT</key>\n    <string>${escapeXml(path.resolve(checkout))}</string>`] : []), "  </dict>",
    `  <key>StandardOutPath</key>\n  <string>${logPath}</string>`, `  <key>StandardErrorPath</key>\n  <string>${logPath}</string>`, "</dict>", "</plist>", ""
  ].join("\n")
}

async function reloadLaunchdLabels(home: string, labels: ReadonlyArray<string>, runCmd: InstallOptions["runCmd"] = execCmd): Promise<Array<string>> {
  if (typeof process.getuid !== "function") throw new Error("process.getuid is required for launchctl reload")
  const launchDir = path.join(home, "Library", "LaunchAgents"), uid = process.getuid(), reloaded: Array<string> = []
  for (const lbl of labels) {
    await runCmd(["launchctl", "bootout", `gui/${uid}/${lbl}`]); const plistPath = path.join(launchDir, `${lbl}.plist`)
    let res = await runCmd(["launchctl", "bootstrap", `gui/${uid}`, plistPath])
    for (let attempt = 1; res.code !== 0 && attempt < 5; attempt += 1) { await new Promise((r) => setTimeout(r, 250)); res = await runCmd(["launchctl", "bootstrap", `gui/${uid}`, plistPath]) }
    if (res.code !== 0) throw new Error(`launchctl bootstrap ${lbl} failed: ${res.stderr || res.stdout}`)
    reloaded.push(lbl)
  }
  return reloaded
}

const isRealHome = (home: string) => home === path.resolve(os.homedir()) && !home.startsWith("/tmp/") && !home.startsWith("/private/tmp/")

/** Atomically stage compiled `coord`, update `previous`/`current` symlinks, render launchd plists, verify `emit-m1-health` and receipt SHA-256. */
export async function installCoordinator(opts: InstallOptions): Promise<InstallResult> {
  const checkout = path.resolve(opts.checkout), home = path.resolve(opts.home), dryRun = Boolean(opts.dryRun), verifyOnly = Boolean(opts.verifyOnly), nowSec = opts.now ?? Math.floor(Date.now() / 1000), sourceBinary = path.join(checkout, "coordinator", "core-ts", "dist", "coord")
  const libDir = path.join(home, ".local", "lib", "coordinator"), releasesDir = path.join(libDir, "releases"), currentLink = path.join(libDir, "current"), previousLink = path.join(libDir, "previous"), binLink = path.join(home, ".local", "bin", "coord")
  const m1Src = path.join(checkout, "scripts", "emit_m1_health.py"), m1Link = path.join(home, ".local", "bin", "emit-m1-health"), hasM1 = (await stat(m1Src).catch(() => null))?.isFile() ?? false
  const launchDir = path.join(home, "Library", "LaunchAgents"), m1Plist = path.join(launchDir, `${M1_HEALTH_LABEL}.plist`), receiptPath = path.join(home, ".local", "state", "coordinator", RECEIPT_FILENAME)
  const plists = [
    { label: V2_TICK_LABEL, path: path.join(launchDir, `${V2_TICK_LABEL}.plist`), content: renderLaunchdPlist(V2_TICK_LABEL, home, opts.intervalSeconds, checkout) },
    { label: ACP_SUPERVISOR_LABEL, path: path.join(launchDir, `${ACP_SUPERVISOR_LABEL}.plist`), content: renderLaunchdPlist(ACP_SUPERVISOR_LABEL, home, undefined, checkout) },
    { label: WATCHDOG_LABEL, path: path.join(launchDir, `${WATCHDOG_LABEL}.plist`), content: renderLaunchdPlist(WATCHDOG_LABEL, home, undefined, checkout) }
  ] as const
  const base = { dryRun, verifyOnly, sourceBinary, currentLink, binLink, ...(hasM1 ? { m1HealthLink: m1Link } : {}), receiptPath, plists: plists.map((p) => p.path), launchctlReloaded: false, reloadedLabels: [] as Array<string> }
  if (verifyOnly) {
    const issues: Array<string> = []; let binSha: string | null = null
    if (!(await lstat(currentLink).catch(() => null))?.isSymbolicLink()) issues.push(`missing current symlink: ${currentLink}`)
    else { const bytes = await readFile(path.join(path.resolve(libDir, await readlink(currentLink).catch(() => "")), "coord")).catch(() => null); if (!bytes) issues.push("missing or unreadable coord binary"); else binSha = sha256Hex(bytes) }
    const binStat = await lstat(binLink).catch(() => null); if (!binStat?.isSymbolicLink() || (await readlink(binLink).catch(() => "")) !== "../lib/coordinator/current/coord" || !existsSync(binLink)) issues.push(`invalid bin symlink: ${binLink}`)
    if (hasM1) { const m1Stat = await lstat(m1Link).catch(() => null), raw = await readlink(m1Link).catch(() => ""); if (!m1Stat?.isSymbolicLink() || path.resolve(path.dirname(m1Link), raw) !== path.resolve(m1Src) || !existsSync(m1Link)) issues.push(`invalid emit-m1-health symlink: ${m1Link}`) }
    for (const pl of plists) { const actual = await readFile(pl.path, "utf8").catch(() => null); if (actual === null) issues.push(`missing plist: ${pl.path}`); else if (actual !== pl.content) issues.push(`plist drift: ${pl.path}`) }
    const recRaw = await readFile(receiptPath, "utf8").catch(() => null)
    if (!recRaw) issues.push(`missing receipt: ${receiptPath}`)
    else try { const rec = JSON.parse(recRaw) as Record<string, unknown>; if (rec.harness !== "v2" || rec.native !== true || typeof rec.binary_sha256 !== "string" || !HEX64_RE.test(rec.binary_sha256)) issues.push(`invalid receipt: ${receiptPath}`); else if (binSha && rec.binary_sha256 !== binSha) issues.push(`binary_sha256 mismatch: receipt=${rec.binary_sha256} actual=${binSha}`) } catch { issues.push(`malformed JSON receipt: ${receiptPath}`) }
    return { ...base, ok: issues.length === 0, dryRun: false, verified: issues.length === 0, issues, releaseTag: "", releaseDir: "", stagedBinary: "" }
  }
  if (!(await stat(sourceBinary).catch(() => null))?.isFile()) return { ...base, ok: false, releaseTag: "", releaseDir: "", stagedBinary: "", error: `Missing compiled coordinator binary: ${sourceBinary}` }
  const bytes = await readFile(sourceBinary), binSha = sha256Hex(bytes), gitRes = await execCmd(["git", "-C", checkout, "rev-parse", "--short=12", "HEAD"])
  const sha = gitRes.code === 0 && /^[0-9a-f]{7,40}$/i.test(gitRes.stdout.trim()) ? gitRes.stdout.trim().toLowerCase() : binSha.slice(0, 12), dt = new Date(nowSec * 1000), pad = (n: number) => String(n).padStart(2, "0")
  const tag = `${dt.getUTCFullYear()}${pad(dt.getUTCMonth() + 1)}${pad(dt.getUTCDate())}-${pad(dt.getUTCHours())}${pad(dt.getUTCMinutes())}${pad(dt.getUTCSeconds())}-${sha}`, releaseDir = path.join(releasesDir, tag), stagedBinary = path.join(releaseDir, "coord")
  if (dryRun) return { ...base, ok: true, releaseTag: tag, releaseDir, stagedBinary, wouldWrite: [stagedBinary, currentLink, binLink, ...(hasM1 ? [m1Link] : []), ...plists.map((p) => p.path), receiptPath] }
  await mkdir(releasesDir, { recursive: true }); await mkdir(path.join(home, "Library", "Logs", "coordinator"), { recursive: true })
  const stageDir = path.join(releasesDir, `.stage-${crypto.randomUUID().slice(0, 10)}`); await mkdir(stageDir, { recursive: true })
  try {
    await atomicWrite(path.join(stageDir, "coord"), bytes, 0o755)
    const finalDir = existsSync(releaseDir) ? path.join(releasesDir, `${tag}-${crypto.randomUUID().slice(0, 6)}`) : releaseDir
    await rename(stageDir, finalDir)
    const prevTarget = await readlink(currentLink).catch(() => null), newTarget = `releases/${path.basename(finalDir)}`
    if (prevTarget && prevTarget !== newTarget && existsSync(path.resolve(libDir, prevTarget))) await atomicLink(previousLink, prevTarget)
    await atomicLink(currentLink, newTarget)
  } catch (err) { await rm(stageDir, { recursive: true, force: true }).catch(() => undefined); throw err }
  await atomicLink(binLink, "../lib/coordinator/current/coord"); if (hasM1) await atomicLink(m1Link, m1Src)
  for (const pl of plists) await atomicWrite(pl.path, pl.content, 0o644)
  const actualDir = path.resolve(libDir, await readlink(currentLink)), actualTag = path.basename(actualDir)
  await atomicWrite(receiptPath, `${JSON.stringify({ harness: "v2", native: true, v2_job: V2_TICK_LABEL, acp_job: ACP_SUPERVISOR_LABEL, jobs: plists.map((p) => p.label), release: actualTag, release_dir: actualDir, staged_binary: path.join(actualDir, "coord"), bin_link: binLink, ...(hasM1 ? { m1_health_link: m1Link } : {}), checkout, source_sha: sha, binary_sha256: binSha, installed_at: nowSec, plists: plists.map((p) => p.path) }, null, 2)}\n`, 0o600)
  const shouldReload = opts.reloadLaunchd ?? isRealHome(home), reloadedLabels = shouldReload ? await reloadLaunchdLabels(home, [...plists.map((p) => p.label), ...(existsSync(m1Plist) ? [M1_HEALTH_LABEL] : [])], opts.runCmd) : []
  return { ...base, ok: true, releaseTag: actualTag, releaseDir: actualDir, stagedBinary: path.join(actualDir, "coord"), launchctlReloaded: shouldReload, reloadedLabels }
}

/** Auto-rollback `current` -> `previous` if a newly installed coordinator produces no `tick_ended` past grace period. */
export async function runWatchdog(opts: WatchdogOptions = {}): Promise<WatchdogResult> {
  const home = path.resolve(opts.home ?? os.homedir()), nowMs = opts.nowMs ?? Date.now(), maxStaleMs = opts.maxStaleMs ?? 600_000
  const receiptPath = path.join(home, ".local", "state", "coordinator", RECEIPT_FILENAME), journalDir = opts.journalDir ?? path.join(home, ".local", "state", "coordinator", "journal")
  let rec: Record<string, unknown>, installedAt = 0; try { const parsed: unknown = JSON.parse(await readFile(receiptPath, "utf8")); if (!isRecord(parsed) || typeof parsed.installed_at !== "number") return { ok: true, action: "no_receipt" }; rec = parsed; installedAt = parsed.installed_at } catch { return { ok: true, action: "no_receipt" } }
  const installedAtMs = toMs(installedAt); if (nowMs - installedAtMs < maxStaleMs) return { ok: true, action: "grace_period", detail: `${nowMs - installedAtMs}ms < ${maxStaleMs}ms` }
  const jr = await readJournal(journalDir).catch(() => ({ events: [] as Array<CoordEvent>, unknown: [], unreadable: 0 }))
  if (jr.events.some((ev) => ev.event === "tick_ended" && toMs(ev.ts) >= installedAtMs)) return { ok: true, action: "healthy" }
  const libDir = path.join(home, ".local", "lib", "coordinator"), currentLink = path.join(libDir, "current"), prevTarget = await readlink(path.join(libDir, "previous")).catch(() => null)
  if (!prevTarget) return { ok: false, action: "no_previous", detail: "missing previous symlink" }
  const prevDir = path.resolve(libDir, prevTarget), prevBin = path.join(prevDir, "coord"); if (!((await stat(prevBin).catch(() => null))?.isFile())) return { ok: false, action: "no_previous", detail: `missing previous binary: ${prevBin}` }
  const rolledBackFrom = typeof rec.release === "string" ? rec.release : (await readlink(currentLink).catch(() => null)) ?? "unknown", rolledBackTo = path.basename(prevDir)
  if (!opts.dryRun) {
    await atomicLink(currentLink, prevTarget)
    await atomicWrite(receiptPath, `${JSON.stringify({ ...rec, release: rolledBackTo, release_dir: prevDir, staged_binary: prevBin, binary_sha256: sha256Hex(await readFile(prevBin)), rolled_back_from: rolledBackFrom, rolled_back_at: Math.floor(nowMs / 1000) }, null, 2)}\n`, 0o600)
    if (opts.reloadLaunchd ?? isRealHome(home)) await reloadLaunchdLabels(home, [V2_TICK_LABEL, ACP_SUPERVISOR_LABEL], opts.runCmd)
    await appendEvents(journalDir, [{ v: JOURNAL_SCHEMA_VERSION, ts: nowMs, event: "watchdog_rollback", actor: "watchdog", data: { rolled_back_from: rolledBackFrom, rolled_back_to: rolledBackTo, reason: "no_tick_ended_after_install" } }], nowMs)
  }
  return { ok: true, action: "rolled_back", rolledBackFrom, rolledBackTo }
}

/** Replay recorded `tick_observed` events over the last `days` (default 7) through `decideTick` + `foldFrom` and diff decisions. */
export function replayJournalWindow(events: ReadonlyArray<CoordEvent>, opts?: { readonly days?: number; readonly nowMs?: number; readonly sinceMs?: number; readonly maxConcurrent?: number; readonly maxAttempts?: number; readonly runners?: ReadonlyArray<string> }) {
  const days = opts?.days ?? 7, nowMs = opts?.nowMs ?? Date.now(), sinceMs = opts?.sinceMs ?? (nowMs - days * 86_400_000)
  const ordered = events.map((ev, i) => ({ ev, tsMs: toMs(ev.ts), i })).sort((a, b) => a.tsMs - b.tsMs || a.i - b.i)
  let state = foldState(ordered.filter((x) => x.tsMs < sinceMs).map((x) => x.ev), sinceMs)
  const inWin = ordered.filter((x) => x.tsMs >= sinceMs && x.tsMs <= nowMs), expectedTicks: Array<{ ts: number; actions: ReadonlyArray<TickActionSnapshot> }> = [], actualTicks: Array<{ ts: number; actions: ReadonlyArray<TickActionSnapshot> }> = []
  for (let idx = 0; idx < inWin.length; idx += 1) {
    const { ev, tsMs } = inWin[idx]!
    if (ev.event === "tick_observed") {
      const d = isRecord(ev.data) ? ev.data : {}, headroomOk = typeof d.headroomOk === "boolean" ? d.headroomOk : true, mc = opts?.maxConcurrent ?? (typeof d.maxConcurrent === "number" ? d.maxConcurrent : undefined)
      const issues: Array<TicketIssue> = Array.isArray(d.issues) ? d.issues.filter(isRecord).map((x) => ({ repo: String(x.repo ?? ""), number: Number(x.number ?? 0), title: String(x.title ?? ""), body: String(x.body ?? ""), labels: Array.isArray(x.labels) ? x.labels.map(String) : [], ...(typeof x.self === "boolean" ? { self: x.self } : {}) })) : []
      const actual = decideTick(state, { nowMs: tsMs, headroomOk, issues }, { maxConcurrent: mc, maxAttempts: opts?.maxAttempts, runners: opts?.runners })
      let expected: Array<TickActionSnapshot>
      if (Array.isArray(d.actions)) expected = d.actions.filter(isRecord).map((a) => ({ kind: String(a.kind ?? ""), target: String(a.target ?? ""), ...(typeof a.detail === "string" ? { detail: a.detail } : {}) }))
      else {
        expected = []
        for (let j = idx + 1; j < inWin.length && inWin[j]!.tsMs === tsMs && inWin[j]!.ev.event !== "tick_observed"; j += 1) {
          const ne = inWin[j]!.ev, nd = isRecord(ne.data) ? ne.data : {}
          if (ne.event === "lease_expired") expected.push({ kind: "expire_lease", target: sOpt(nd.target) ?? `${ne.repo ?? ""}#${ne.ticket ?? ""}` })
          else if (ne.event === "run_started" && ne.kind === "build" && ne.repo && ne.ticket != null) expected.push({ kind: "admit_build", target: `${ne.repo}#${ne.ticket}`, ...(ne.runner ? { detail: ne.runner } : {}) })
          else if (ne.event === "decision_opened") expected.push({ kind: "open_decision", target: sOpt(nd.id) ?? `${ne.repo ?? ""}#${ne.ticket ?? ""}`, ...(sOpt(nd.reason) ? { detail: sOpt(nd.reason)! } : {}) })
          else if (ne.event === "tick_ended") break
        }
      }
      expectedTicks.push({ ts: tsMs, actions: expected }); actualTicks.push({ ts: tsMs, actions: actual.map((a) => ({ kind: a.kind, target: a.target, ...(a.detail ? { detail: a.detail } : {}) })) })
    }
    state = foldFrom(state, [ev], tsMs)
  }
  const diff = diffTickDecisions(expectedTicks, actualTicks); return { ok: diff.diffCount === 0, days, sinceMs, nowMs, ...diff }
}

/** Scaffold portable user config (`tickets.json`, `acp_runners.json`, `AGENT-RULES.md`) in `DEFAULT_CONFIG_DIR`. */
export async function initCoordConfig(opts?: { readonly dir?: string; readonly repo?: string; readonly force?: boolean; readonly nowMs?: number }): Promise<{ readonly ok: boolean; readonly dir: string; readonly created: Array<string>; readonly skipped: Array<string> }> {
  const dir = path.resolve(expandHome(opts?.dir ?? DEFAULT_CONFIG_DIR)), force = Boolean(opts?.force), created: Array<string> = [], skipped: Array<string> = []
  const exp = new Date((opts?.nowMs ?? Date.now()) + 30 * 86_400_000).toISOString().slice(0, 10), selfRepo = sOpt(opts?.repo) ?? resolveSelfRepo()
  const files: ReadonlyArray<readonly [string, string]> = [
    ["tickets.json", `${JSON.stringify({ maxLiveThreads: 4, runner: "acp", ...(selfRepo ? { selfRepo } : {}), repos: selfRepo ? { [selfRepo]: {} } : {} }, null, 2)}\n`],
    ["acp_runners.json", `${JSON.stringify({ runners: { codex: { command: "codex-acp", args: [], mode: "agent-full-access", default_model: "gpt-6.2-sol[high]", enabled: true }, claude: { command: "claude-agent-acp", args: [], mode: "bypassPermissions", default_model: "opus", enabled: true } } }, null, 2)}\n`],
    ["AGENT-RULES.md", `# Agent Rules\n\n1. Stay strictly inside the ticket scope and assigned worktree. [expires: ${exp}]\n2. Run local checks before finishing; report concrete blockers instead of looping. [expires: ${exp}]\n`],
  ]
  await mkdir(dir, { recursive: true })
  for (const [name, content] of files) { const t = path.join(dir, name); if (!force && existsSync(t)) { skipped.push(t); continue }; await atomicWrite(t, content, 0o644); created.push(t) }
  return { ok: true, dir, created, skipped }
}

/** Minimal `coord ticket <list|open|close>` wrapper over `gh`. */
export async function runTicketCli(argv: ReadonlyArray<string>, opts?: { readonly gh?: GhFn }): Promise<{ readonly code: number; readonly stdout?: string; readonly stderr?: string }> {
  const [sub, ...rest] = argv, gh = opts?.gh ?? defaultGh
  if (!sub || sub === "--help" || sub === "-h") return { code: 0, stdout: "Usage:\n  coord ticket list [--repo owner/repo] [--label|--labels lbl] [--json]\n  coord ticket open --repo owner/repo --title t (--body b | --body-file|--file p) [--labels|--label lbls] [--dry-run] [--json]\n  coord ticket close <num> --repo owner/repo [--comment c] [--dry-run] [--json]" }
  const vals: Record<string, string> = {}, bools = new Set<string>(), pos: Array<string> = []
  for (let i = 0; i < rest.length; i += 1) {
    const a = rest[i]!; if (a === "--json" || a === "--dry-run") bools.add(a)
    else if (a.startsWith("--") && a.includes("=")) { const eq = a.indexOf("="); vals[a.slice(0, eq)] = a.slice(eq + 1) }
    else if (a.startsWith("--") && i + 1 < rest.length) vals[a] = rest[++i]!
    else if (a.startsWith("-")) return { code: 1, stderr: `coord ticket ${sub}: unknown flag ${a}` }
    else pos.push(a)
  }
  const repo = vals["--repo"]?.trim(), json = bools.has("--json"), dryRun = bools.has("--dry-run")
  if (repo && !REPO_RE.test(repo)) return { code: 1, stderr: `coord ticket ${sub}: invalid --repo ${repo}` }
  if (sub === "list") {
    const lbl = vals["--label"] ?? vals["--labels"], res = await gh(["issue", "list", ...(repo ? ["-R", repo] : []), ...(lbl ? ["--label", lbl] : []), "--state", "open", "--json", "number,title,state,labels,url", "--limit", "100"])
    if (res.code !== 0) return { code: 1, stderr: res.stderr || res.stdout }
    const issues = JSON.parse(res.stdout) as Array<Record<string, unknown>>
    return { code: 0, stdout: json ? JSON.stringify({ ok: true, count: issues.length, issues }) : issues.map((x) => `#${String(x.number)} ${String(x.title)}`).join("\n") || "0 open issues" }
  }
  if (sub === "open") {
    const title = vals["--title"]?.trim(), body = vals["--body"] ?? (vals["--body-file"] || vals["--file"] ? await readFile(path.resolve(vals["--body-file"] ?? vals["--file"]!), "utf8") : undefined), lbls = vals["--labels"] ?? vals["--label"]
    if (!repo || !title || body === undefined) return { code: 1, stderr: "coord ticket open requires --repo, --title, and --body or --body-file" }
    const args = ["issue", "create", "-R", repo, "--title", title, "--body", body, ...(lbls ? ["--label", lbls] : [])]
    if (dryRun) return { code: 0, stdout: json ? JSON.stringify({ ok: true, dryRun: true, command: ["gh", ...args] }) : `DRY-RUN open ${repo}: ${title}` }
    const res = await gh(args); return res.code === 0 ? { code: 0, stdout: json ? JSON.stringify({ ok: true, url: res.stdout.trim() }) : res.stdout.trim() } : { code: 1, stderr: res.stderr || res.stdout }
  }
  if (sub === "close") {
    const num = pos[0]?.trim(); if (!repo || !num || !/^[1-9][0-9]*$/.test(num)) return { code: 1, stderr: "coord ticket close requires <num> and --repo <owner/repo>" }
    const args = ["issue", "close", num, "-R", repo, ...(vals["--comment"] ? ["--comment", vals["--comment"]] : [])]
    if (dryRun) return { code: 0, stdout: json ? JSON.stringify({ ok: true, dryRun: true, command: ["gh", ...args] }) : `DRY-RUN close ${repo}#${num}` }
    const res = await gh(args); return res.code === 0 ? { code: 0, stdout: json ? JSON.stringify({ ok: true, repo, number: Number(num) }) : `closed ${repo}#${num}` } : { code: 1, stderr: res.stderr || res.stdout }
  }
  return { code: 1, stderr: `coord ticket: unknown subcommand ${sub}` }
}
