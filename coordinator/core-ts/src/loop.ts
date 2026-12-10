import crypto from "node:crypto"
import { existsSync, readdirSync, readFileSync, realpathSync } from "node:fs"
import { chmod, copyFile, lstat, mkdir, readFile, readlink, rename, rm, stat, symlink, unlink, writeFile } from "node:fs/promises"
import os from "node:os"
import path from "node:path"
import {
  type CheckCacheKeyOptions, type CheckReceipt, DEFAULT_CHECK_RECEIPTS_DIR,
  buildBlindGatePrompt, computeCheckCacheKey, decideGate, readCheckReceipt, runCheckSuite, writeCheckReceipt
} from "./gate"
import { DEFAULT_ACP_CONFIG_PATH, checkHostLoadHeadroom, cleanupAcpWorktree, deliverAcpWorktree, loadAcpRegistry, makeAcpAdapter, resolveRepoCheckout } from "./sandbox"
import { type CoordEvent, DEFAULT_DECISIONS_PATH, DEFAULT_JOURNAL_DIR, DEFAULT_STATE_DIR, type FoldedState, JOURNAL_SCHEMA_VERSION, acquireLease, appendEvents, execCmd, expandHome, expireLeases, foldState, isPidAlive, isRecord, readJournal, releaseLease, resolveRepoRoot, sOpt, sha256Hex, splitLines, vendorOf } from "./state"

export { type CheckCacheKeyOptions, type CheckReceipt, DEFAULT_CHECK_RECEIPTS_DIR, computeCheckCacheKey, readCheckReceipt, writeCheckReceipt }
export const DEFAULT_CHECK_WORKTREES_DIR = path.join(DEFAULT_STATE_DIR, "check-worktrees")
export const DEFAULT_NODE_MODULES_CACHE_DIR = path.join(os.homedir(), ".cache", "coord-deps", "node_modules")

export const V2_TICK_LABEL = "dev.coordinator.v2.tick"
export const ACP_SUPERVISOR_LABEL = "dev.coordinator.acp-supervisor"
export const M1_HEALTH_LABEL = "dev.coordinator.m1-health"
export const RECEIPT_FILENAME = "coordinator-installation.json"
const HEX64_RE = /^[0-9a-f]{64}$/
const REPO_RE = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/

export interface RepoSkill { readonly name: string; readonly description: string; readonly path: string }
export interface RepoSkillsResult { readonly skills: ReadonlyArray<RepoSkill>; readonly text: string; readonly totalBytes: number; readonly omittedCount: number }
export interface TicketIssue { readonly repo: string; readonly number: number; readonly title: string; readonly body: string; readonly labels: ReadonlyArray<string>; readonly url?: string | null }
export interface CompletedRun {
  readonly repo: string; readonly ticket: number; readonly pr?: number | null; readonly head: string; readonly base?: string
  readonly worktree: string; readonly runner: string; readonly model?: string | null; readonly thread?: string | null
  readonly sessionId?: string; readonly attempt?: string; readonly acceptanceCriteria?: string; readonly bundlePath?: string
}
export interface TicketRepoConfig { readonly repo: string; readonly checkout?: string; readonly maxBuilders?: number; readonly uiVisualGate?: boolean }
export interface TicketConfigResult { readonly maxLiveThreads: number; readonly repos: ReadonlyArray<TicketRepoConfig> }
export interface LaunchRequest {
  readonly repo: string; readonly ticket: number; readonly runner: string; readonly prompt: string; readonly attempt: string; readonly kind: "build" | "fix"
  readonly pr?: number | null; readonly head?: string | null; readonly branch?: string | null; readonly checkout?: string | null; readonly stateDir?: string; readonly repoRoot?: string
}
export type GhFn = (args: ReadonlyArray<string>) => Promise<{ readonly code: number; readonly stdout: string; readonly stderr: string }>
export interface TickOptions {
  readonly dryRun?: boolean; readonly journalDir?: string; readonly nowMs?: number; readonly repoRoot?: string
  readonly repo?: string; readonly maxConcurrent?: number; readonly leaseTtlMs?: number; readonly maxLoad?: number
  readonly stateDir?: string; readonly decisionsPath?: string; readonly issues?: ReadonlyArray<TicketIssue>
  readonly checkReceiptsDir?: string; readonly checkWorktreesDir?: string; readonly nodeModulesCacheDir?: string
  readonly completedRuns?: ReadonlyArray<CompletedRun>; readonly gh?: GhFn
  readonly launchRunner?: (req: LaunchRequest) => Promise<{ readonly ok: boolean; readonly runId?: string; readonly error?: string }>
  readonly extractDiff?: (run: CompletedRun) => Promise<{ readonly diff: string; readonly bundlePath?: string }>
  readonly runHostCheck?: (worktree: string, repoRoot: string) => Promise<{ readonly command: string; readonly exitCode: number; readonly output: string }>
  readonly runGateReviewer?: (req: { readonly prompt: string; readonly runner: string; readonly repo: string; readonly ticket: number; readonly head: string }) => Promise<{ readonly reply: string; readonly reviewerModel?: string | null; readonly thread?: string | null }>
  readonly applyBundleAndMerge?: (run: CompletedRun) => Promise<{ readonly ok: boolean; readonly detail?: string }>
}
export interface TickResult {
  readonly ok: boolean; readonly dryRun: boolean; readonly nowMs: number; readonly headroomOk: boolean
  readonly expired: number; readonly admitted: ReadonlyArray<string>; readonly completed: ReadonlyArray<string>
  readonly emitted: ReadonlyArray<CoordEvent>; readonly decisionsOpened: ReadonlyArray<string>; readonly notes: ReadonlyArray<string>
}
export interface InstallOptions {
  readonly checkout: string; readonly home: string; readonly dryRun?: boolean; readonly verifyOnly?: boolean
  readonly intervalSeconds?: number; readonly now?: number; readonly reloadLaunchd?: boolean
  readonly runCmd?: (argv: ReadonlyArray<string>) => Promise<{ readonly code: number; readonly stdout: string; readonly stderr: string }>
}
export interface InstallResult {
  readonly ok: boolean; readonly dryRun: boolean; readonly verifyOnly: boolean; readonly verified?: boolean
  readonly issues?: ReadonlyArray<string>; readonly releaseTag: string; readonly sourceBinary: string
  readonly releaseDir: string; readonly stagedBinary: string; readonly currentLink: string; readonly binLink: string
  readonly m1HealthLink?: string; readonly receiptPath: string; readonly plists: ReadonlyArray<string>
  readonly launchctlReloaded: boolean; readonly reloadedLabels: ReadonlyArray<string>; readonly wouldWrite?: ReadonlyArray<string>; readonly error?: string
}

const defaultGh: GhFn = (args) => execCmd(["gh", ...args])
const insideDir = (dir: string, target: string) => { const r = path.relative(dir, target); return r.length > 0 && !r.startsWith("..") && !path.isAbsolute(r) }
const unquote = (s: string) => s.trim().replace(/^(['"])([\s\S]*)\1$/, "$2").trim()

/** Discover ONLY repo-local `.agents/skills/<name>/SKILL.md` entries bounded to `maxBytes` (default 2048). */
export function discoverRepoSkills(repoRoot: string, maxBytes = 2048): RepoSkillsResult {
  const skillsDir = path.join(path.resolve(repoRoot), ".agents", "skills")
  let realSkillsDir: string; try { realSkillsDir = realpathSync(skillsDir) } catch { return { skills: [], text: "", totalBytes: 0, omittedCount: 0 } }
  let entries: Array<import("node:fs").Dirent>
  try { entries = readdirSync(skillsDir, { withFileTypes: true }).sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0)) }
  catch { return { skills: [], text: "", totalBytes: 0, omittedCount: 0 } }
  const found: Array<RepoSkill> = []
  for (const ent of entries) {
    if (!ent.isDirectory() && !ent.isSymbolicLink()) continue
    let realSkill: string; try { realSkill = realpathSync(path.join(skillsDir, ent.name, "SKILL.md")) } catch { continue }
    if (!insideDir(realSkillsDir, realSkill)) continue
    let raw: string; try { raw = readFileSync(realSkill, "utf8") } catch { continue }
    const fm = /^(?:[ \t]*\r?\n)*---[ \t]*\r?\n([\s\S]*?)\r?\n---/.exec(raw.replace(/^\uFEFF/, ""))
    if (!fm) continue
    let name = "", description = ""
    for (const line of splitLines(fm[1] ?? "")) {
      const kv = /^([A-Za-z0-9_-]+)[ \t]*:[ \t]*(.*)$/.exec(line)
      if (kv?.[1] === "name") name = unquote(kv[2] ?? ""); else if (kv?.[1] === "description") description = unquote(kv[2] ?? "")
    }
    if (name && description) found.push({ name, description, path: `.agents/skills/${ent.name}/SKILL.md` })
  }
  const lines: Array<string> = [], included: Array<RepoSkill> = []
  for (const sk of found) {
    const line = `- ${sk.name}: ${sk.description} (${sk.path})`
    if (Buffer.byteLength([...lines, line].join("\n"), "utf8") <= maxBytes) { lines.push(line); included.push(sk) } else break
  }
  const text = lines.join("\n")
  return { skills: included, text, totalBytes: Buffer.byteLength(text, "utf8"), omittedCount: found.length - included.length }
}

/** Build a pure builder prompt with ONLY ticket title/body, AGENT-RULES.md, repo-local skills, and optional raw findings. */
export function buildPureBuilderPrompt(input: {
  readonly repo: string; readonly ticket: number; readonly title: string; readonly body: string; readonly repoRoot: string; readonly repairFindings?: string | null
}): string {
  let rules = ""; try { rules = readFileSync(path.join(path.resolve(input.repoRoot), "coordinator", "config", "AGENT-RULES.md"), "utf8").trim() } catch {}
  const skillsRes = discoverRepoSkills(input.repoRoot)
  const skillsNotice = skillsRes.omittedCount > 0 ? `(${skillsRes.omittedCount} additional repo skill(s) omitted due to byte budget; inspect .agents/skills/ if needed)` : ""
  const skills = [skillsRes.text, skillsNotice].filter(Boolean).join("\n")
  return [
    `Ticket: ${input.repo}#${input.ticket}`, `Title: ${input.title.trim()}`, `Body:\n${input.body.trim()}`,
    ...(rules ? [`Rules (AGENT-RULES.md):\n${rules}`] : []), ...(skills ? [`Repo Skills:\n${skills}`] : []),
    ...(input.repairFindings ? [`Gate Findings (fix only these):\n${input.repairFindings.trim()}`] : []),
    "Instructions: Edit inside your assigned worktree only, run local repo checks, and commit your changes. Do not call gh, write PR essays, or run self-review/self-gate. Time budget: 15m. If the sandbox, toolchain, or environment is broken and blocks progress, stop without committing and emit a line 'BLOCKED_ENV: <concrete reason>'."
  ].join("\n\n")
}

/** Load `coordinator/config/tickets.json`, filtering by `filterRepo` or skipping `maxBuilders === 0`. */
export function loadTicketRepos(repoRoot: string, filterRepo?: string): TicketConfigResult {
  let maxLiveThreads = 2, rawRepos: Record<string, unknown> = {}
  try {
    const p = JSON.parse(readFileSync(path.join(path.resolve(repoRoot), "coordinator", "config", "tickets.json"), "utf8")) as unknown
    if (isRecord(p)) { if (typeof p.maxLiveThreads === "number" && Number.isFinite(p.maxLiveThreads)) maxLiveThreads = p.maxLiveThreads; if (isRecord(p.repos)) rawRepos = p.repos }
  } catch {}
  const toCfg = (repo: string, v: unknown): TicketRepoConfig => { const r = isRecord(v) ? v : {}, co = sOpt(r.checkout); return { repo, ...(co ? { checkout: expandHome(co) } : {}), ...(typeof r.maxBuilders === "number" ? { maxBuilders: r.maxBuilders } : {}), ...(typeof r.uiVisualGate === "boolean" ? { uiVisualGate: r.uiVisualGate } : {}) } }
  return filterRepo ? { maxLiveThreads, repos: [toCfg(filterRepo, rawRepos[filterRepo])] } : { maxLiveThreads, repos: Object.entries(rawRepos).filter(([, v]) => !isRecord(v) || v.maxBuilders !== 0).map(([r, v]) => toCfg(r, v)) }
}

function pickRunnerModel(repoRoot: string, runner: string): string | null {
  const local = path.join(path.resolve(repoRoot), "coordinator", "config", "acp_runners.json"), cfg = existsSync(local) ? local : existsSync(DEFAULT_ACP_CONFIG_PATH) ? DEFAULT_ACP_CONFIG_PATH : undefined
  return cfg ? loadAcpRegistry(undefined, cfg)[runner]?.default_model ?? null : null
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
  const diffRes = await execCmd(["git", "-C", run.worktree, "diff", `${run.base ?? "origin/main"}..${run.head}`])
  return { diff: diffRes.stdout, bundlePath }
}

export interface HostCheckResult {
  readonly command: string
  readonly exitCode: number
  readonly output: string
  readonly cached?: boolean
  readonly cacheKey?: string | null
}

async function defaultHostCheck(worktree: string, repoRoot: string): Promise<HostCheckResult> {
  const checkSh = path.join(worktree, "scripts", "check.sh")
  if (existsSync(checkSh)) { const r = await execCmd(["bash", checkSh], { cwd: worktree }); return { command: "bash scripts/check.sh", exitCode: r.code, output: `${r.stdout}\n${r.stderr}`.trim() } }
  const wtCore = path.join(worktree, "coordinator", "core-ts")
  const coreTsDir = existsSync(path.join(wtCore, "node_modules")) ? wtCore : path.join(repoRoot, "coordinator", "core-ts")
  const suite = await runCheckSuite({ repoRoot: existsSync(worktree) ? worktree : repoRoot, coreTsDir })
  return { command: "coord check", exitCode: suite.ok ? 0 : 1, output: suite.checks.map((c) => `[${c.status}] ${c.name}: ${c.detail}`).join("\n") }
}

export interface EnsureNodeModulesOptions {
  readonly packageDir: string
  readonly cacheRoot?: string
  readonly nodeVersion?: string
  readonly arch?: string
  readonly readOnly?: boolean
  readonly exec?: typeof execCmd
}

export interface EnsureNodeModulesResult {
  readonly ok: boolean
  readonly hit: boolean
  readonly key: string | null
  readonly cachePath?: string
  readonly fallback?: boolean
  readonly error?: string
}

/** Lockfile-keyed node_modules cache built strictly via `npm ci --prefer-offline --no-audit --no-fund` and symlinked read-only. */
export async function ensureCachedNodeModules(opts: EnsureNodeModulesOptions): Promise<EnsureNodeModulesResult> {
  const pkgDir = path.resolve(opts.packageDir), lockPath = path.join(pkgDir, "package-lock.json")
  const lockBytes = await readFile(lockPath).catch(() => null)
  if (!lockBytes) return { ok: true, hit: false, key: null }
  const lockfileSha256 = sha256Hex(lockBytes)
  const nodeVersion = opts.nodeVersion ?? process.versions.node ?? ""
  const arch = opts.arch ?? process.arch
  const key = sha256Hex(JSON.stringify({ v: 1, lockfileSha256, nodeVersion, arch }))
  const cacheRoot = path.resolve(opts.cacheRoot ?? sOpt(process.env.COORD_NODE_MODULES_CACHE_DIR) ?? DEFAULT_NODE_MODULES_CACHE_DIR)
  const entryDir = path.join(cacheRoot, key), cacheDir = path.join(entryDir, "node_modules"), readyPath = path.join(entryDir, ".ready")
  const targetNm = path.join(pkgDir, "node_modules"), exec = opts.exec ?? execCmd
  const linkCached = async () => {
    const lst = await lstat(targetNm).catch(() => null)
    if (lst?.isSymbolicLink() && (await readlink(targetNm).catch(() => "")) === cacheDir) return
    if (lst) await rm(targetNm, { recursive: true, force: true })
    await symlink(cacheDir, targetNm, "dir")
  }
  if (existsSync(readyPath) && existsSync(cacheDir)) {
    await linkCached()
    return { ok: true, hit: true, key, cachePath: cacheDir }
  }
  await mkdir(cacheRoot, { recursive: true })
  const stageDir = path.join(cacheRoot, `.stage-${key.slice(0, 12)}-${crypto.randomUUID().slice(0, 8)}`)
  await mkdir(stageDir, { recursive: true })
  try {
    const pkgJson = path.join(pkgDir, "package.json")
    if (existsSync(pkgJson)) await copyFile(pkgJson, path.join(stageDir, "package.json"))
    await copyFile(lockPath, path.join(stageDir, "package-lock.json"))
    const npmrc = path.join(pkgDir, ".npmrc")
    if (existsSync(npmrc)) await copyFile(npmrc, path.join(stageDir, ".npmrc"))
    const ci = await exec(["npm", "ci", "--prefer-offline", "--no-audit", "--no-fund"], { cwd: stageDir })
    const stagedNm = path.join(stageDir, "node_modules")
    if (ci.code === 0 && existsSync(stagedNm)) {
      await mkdir(entryDir, { recursive: true })
      if (!existsSync(readyPath)) {
        try { await rename(stagedNm, cacheDir) } catch { if (!existsSync(cacheDir)) throw new Error("failed to move cached node_modules") }
        if (opts.readOnly !== false) await chmod(cacheDir, 0o555).catch(() => undefined)
        await atomicWrite(readyPath, `${JSON.stringify({ v: 1, key, lockfileSha256, nodeVersion, arch, createdAt: Date.now() })}\n`, 0o644)
      }
      await linkCached()
      return { ok: true, hit: false, key, cachePath: cacheDir }
    }
  } catch {
    // Fall through to direct npm ci fallback in packageDir
  } finally {
    await rm(stageDir, { recursive: true, force: true }).catch(() => undefined)
  }
  const lst = await lstat(targetNm).catch(() => null)
  if (lst?.isSymbolicLink()) await unlink(targetNm).catch(() => undefined)
  const fb = await exec(["npm", "ci", "--prefer-offline", "--no-audit", "--no-fund"], { cwd: pkgDir })
  return { ok: fb.code === 0, hit: false, key, fallback: true, ...(fb.code !== 0 ? { error: fb.stderr || fb.stdout } : {}) }
}

export interface CachedHostCheckOptions {
  readonly receiptsDir?: string
  readonly stateDir?: string
  readonly nodeModulesCacheDir?: string
  readonly skipNodeModulesCache?: boolean
  readonly cacheKeyOpts?: CheckCacheKeyOptions
  readonly runCheck?: (worktree: string, repoRoot: string) => Promise<{ readonly command: string; readonly exitCode: number; readonly output: string }>
}

/** Run host check backed by the deterministic tree-keyed receipt store (~0ms on identical tree). */
export async function runCachedHostCheck(worktree: string, repoRoot: string, opts?: CachedHostCheckOptions): Promise<HostCheckResult> {
  const receiptsDir = opts?.receiptsDir ?? sOpt(process.env.COORD_CHECK_RECEIPTS_DIR) ?? path.join(opts?.stateDir ?? DEFAULT_STATE_DIR, "check-receipts")
  const cacheKey = await computeCheckCacheKey(worktree, repoRoot, opts?.cacheKeyOpts)
  if (cacheKey) {
    const rec = await readCheckReceipt(cacheKey, receiptsDir)
    if (rec) return { command: rec.command, exitCode: rec.exitCode, output: rec.output, cached: true, cacheKey }
  }
  if (!opts?.skipNodeModulesCache) {
    for (const sub of ["", "bot1"]) {
      const dir = sub ? path.join(worktree, sub) : worktree
      if (existsSync(path.join(dir, "package-lock.json"))) {
        await ensureCachedNodeModules({ packageDir: dir, cacheRoot: opts?.nodeModulesCacheDir }).catch(() => undefined)
      }
    }
  }
  const t0 = performance.now()
  const res = await (opts?.runCheck ?? defaultHostCheck)(worktree, repoRoot)
  const elapsedMs = Math.round(performance.now() - t0)
  if (cacheKey) {
    await writeCheckReceipt({ v: 1, key: cacheKey, command: res.command, exitCode: res.exitCode, output: res.output, elapsedMs, recordedAt: Date.now() }, receiptsDir).catch(() => undefined)
  }
  return { ...res, cached: false, cacheKey }
}

const slugifyRepo = (repo: string) => repo.replace(/[^A-Za-z0-9._-]+/g, "__").replace(/^\.+|\.+$/g, "") || "repo"

export interface WarmWorktreeOptions {
  readonly repo: string
  readonly checkout: string
  readonly head: string
  readonly checkWorktreesDir?: string
  readonly stateDir?: string
  readonly exec?: typeof execCmd
}

/** Acquire a warm persistent per-repo check worktree (reset + clean preserving node_modules); fail-closed to fresh detached worktree if dirty/corrupt/locked. */
export async function withWarmCheckWorktree<T>(
  opts: WarmWorktreeOptions,
  fn: (worktree: string, info: { readonly fallback: boolean; readonly reason?: string }) => Promise<T>
): Promise<{ readonly ok: true; readonly value: T; readonly fallback: boolean; readonly reason?: string } | { readonly ok: false; readonly fallback: boolean; readonly error: string }> {
  const exec = opts.exec ?? execCmd, checkout = path.resolve(opts.checkout)
  const resolvedHead = await exec(["git", "-C", checkout, "rev-parse", "--verify", `${opts.head}^{commit}`])
  if (resolvedHead.code !== 0 || !resolvedHead.stdout.trim()) {
    return { ok: false, fallback: false, error: resolvedHead.stderr || resolvedHead.stdout || `unknown commit ${opts.head}` }
  }
  const expectedCommit = resolvedHead.stdout.trim()
  const baseDir = path.resolve(opts.checkWorktreesDir ?? sOpt(process.env.COORD_CHECK_WORKTREES_DIR) ?? path.join(opts.stateDir ?? DEFAULT_STATE_DIR, "check-worktrees"))
  const warmWt = path.join(baseDir, slugifyRepo(opts.repo))
  if (!insideDir(baseDir, warmWt)) return { ok: false, fallback: false, error: `invalid repo slug for ${opts.repo}` }
  await mkdir(baseDir, { recursive: true })

  const lockDir = `${warmWt}.lock`
  let lockHeld = false, fallbackReason: string | undefined
  const tryLock = async (): Promise<boolean> => {
    try { await mkdir(lockDir); await writeFile(path.join(lockDir, "pid"), `${process.pid}\n`, "utf8"); return true } catch { return false }
  }
  lockHeld = await tryLock()
  if (!lockHeld) {
    const pidRaw = await readFile(path.join(lockDir, "pid"), "utf8").catch(() => "")
    const pid = Number.parseInt(pidRaw.trim(), 10)
    if (!Number.isInteger(pid) || !isPidAlive(pid)) {
      await rm(lockDir, { recursive: true, force: true }).catch(() => undefined)
      lockHeld = await tryLock()
    }
  }

  if (lockHeld) {
    try {
      let prepared = false
      const checkoutCommon = await exec(["git", "-C", checkout, "rev-parse", "--git-common-dir"])
      const expectedCommon = checkoutCommon.code === 0 ? realpathSync(path.resolve(checkout, checkoutCommon.stdout.trim())) : null
      if (existsSync(warmWt)) {
        const inside = await exec(["git", "-C", warmWt, "rev-parse", "--is-inside-work-tree"])
        const wtCommonRes = inside.code === 0 && inside.stdout.trim() === "true" ? await exec(["git", "-C", warmWt, "rev-parse", "--git-common-dir"]) : { code: 1, stdout: "", stderr: "" }
        let wtCommon: string | null = null
        if (wtCommonRes.code === 0 && wtCommonRes.stdout.trim()) {
          try { wtCommon = realpathSync(path.resolve(warmWt, wtCommonRes.stdout.trim())) } catch { wtCommon = null }
        }
        if (expectedCommon && wtCommon === expectedCommon) {
          const reset = await exec(["git", "-C", warmWt, "reset", "--hard"])
          const co = reset.code === 0 ? await exec(["git", "-C", warmWt, "checkout", "--detach", "--force", expectedCommit]) : reset
          const cln = co.code === 0 ? await exec(["git", "-C", warmWt, "clean", "-fdx", "-e", "node_modules", "-e", "bot1/node_modules"]) : co
          if (cln.code === 0) prepared = true
          else fallbackReason = "warm_reset_failed"
        } else {
          fallbackReason = "warm_corrupt_worktree"
        }
      } else {
        await exec(["git", "-C", checkout, "worktree", "prune"])
        const add = await exec(["git", "-C", checkout, "worktree", "add", "--detach", warmWt, expectedCommit])
        if (add.code === 0) prepared = true
        else fallbackReason = "warm_add_failed"
      }
      if (prepared) {
        const [headCheck, statusCheck] = await Promise.all([
          exec(["git", "-C", warmWt, "rev-parse", "HEAD"]),
          exec(["git", "-C", warmWt, "status", "--porcelain"]),
        ])
        if (headCheck.code === 0 && headCheck.stdout.trim() === expectedCommit && statusCheck.code === 0 && statusCheck.stdout.trim() === "") {
          const value = await fn(warmWt, { fallback: false })
          return { ok: true, value, fallback: false }
        }
        fallbackReason = statusCheck.code !== 0 ? "warm_status_failed" : statusCheck.stdout.trim() !== "" ? "warm_dirty_worktree" : "warm_head_mismatch"
      }
    } finally {
      await rm(lockDir, { recursive: true, force: true }).catch(() => undefined)
    }
  } else {
    fallbackReason = "warm_worktree_locked"
  }

  const tmpWt = path.join(os.tmpdir(), `coord-gate-wt-${crypto.randomUUID().slice(0, 8)}`)
  const add = await exec(["git", "-C", checkout, "worktree", "add", "--detach", tmpWt, expectedCommit])
  if (add.code !== 0) return { ok: false, fallback: true, error: add.stderr || add.stdout }
  try {
    const value = await fn(tmpWt, { fallback: true, reason: fallbackReason })
    return { ok: true, value, fallback: true, ...(fallbackReason ? { reason: fallbackReason } : {}) }
  } finally {
    await exec(["git", "-C", checkout, "worktree", "remove", "--force", tmpWt])
    await rm(tmpWt, { recursive: true, force: true }).catch(() => undefined)
  }
}

export interface PrewarmHostCheckOptions {
  readonly repo: string
  readonly head: string
  readonly checkout?: string
  readonly repoRoot?: string
  readonly stateDir?: string
  readonly checkReceiptsDir?: string
  readonly checkWorktreesDir?: string
  readonly nodeModulesCacheDir?: string
  readonly skipNodeModulesCache?: boolean
  readonly runHostCheck?: (worktree: string, repoRoot: string) => Promise<{ readonly command: string; readonly exitCode: number; readonly output: string }>
}

export interface PrewarmHostCheckResult {
  readonly ok: boolean
  readonly cacheKey: string | null
  readonly cacheHit: boolean
  readonly fallbackWorktree: boolean
  readonly check: HostCheckResult
}

/** Prewarm the persistent check worktree + tree-keyed check receipt on `run_ended` so the subsequent tick hits in ~0ms. */
export async function prewarmHostCheck(opts: PrewarmHostCheckOptions): Promise<PrewarmHostCheckResult> {
  const checkout = path.resolve(opts.checkout ?? resolveRepoCheckout(opts.repo))
  const repoRoot = path.resolve(opts.repoRoot ?? resolveRepoRoot())
  const stateDir = opts.stateDir ?? DEFAULT_STATE_DIR
  if ((await execCmd(["git", "-C", checkout, "cat-file", "-e", `${opts.head}^{commit}`])).code !== 0) {
    await execCmd(["git", "-C", checkout, "fetch", "--prune", "origin"])
  }
  const run = await withWarmCheckWorktree(
    { repo: opts.repo, checkout, head: opts.head, checkWorktreesDir: opts.checkWorktreesDir, stateDir },
    (wt) => runCachedHostCheck(wt, repoRoot, {
      receiptsDir: opts.checkReceiptsDir,
      stateDir,
      nodeModulesCacheDir: opts.nodeModulesCacheDir,
      skipNodeModulesCache: opts.skipNodeModulesCache,
      runCheck: opts.runHostCheck,
    })
  )
  if (!run.ok) {
    return { ok: false, cacheKey: null, cacheHit: false, fallbackWorktree: run.fallback, check: { command: "git worktree add", exitCode: 1, output: run.error } }
  }
  return {
    ok: run.value.exitCode === 0,
    cacheKey: run.value.cacheKey ?? null,
    cacheHit: Boolean(run.value.cached),
    fallbackWorktree: run.fallback,
    check: run.value,
  }
}

async function defaultMergeBundle(run: CompletedRun, repoRoot: string, bundlePath?: string): Promise<{ readonly ok: boolean; readonly detail?: string }> {
  if (!bundlePath) return { ok: true, detail: "no_bundle" }
  const f = await execCmd(["git", "-C", repoRoot, "fetch", bundlePath, run.head]); if (f.code !== 0) return { ok: false, detail: f.stderr || f.stdout }
  const m = await execCmd(["git", "-C", repoRoot, "merge", "--ff-only", "FETCH_HEAD"]); return m.code === 0 ? { ok: true } : { ok: false, detail: m.stderr || m.stdout }
}

async function recordDecisionCard(decisionsPath: string, card: Record<string, unknown>) {
  let existing: Array<unknown> = []; try { const parsed = JSON.parse(await readFile(decisionsPath, "utf8")); if (Array.isArray(parsed)) existing = parsed } catch {}
  await mkdir(path.dirname(decisionsPath), { recursive: true }); await writeFile(decisionsPath, `${JSON.stringify([...existing, card], null, 2)}\n`, "utf8")
}

async function extractLiveDiffAndCheck(opts: TickOptions, run: { repo: string; ticket: number; pr: number | null; head: string; base: string; checkout: string; runner: string; model: string | null }, repoRoot: string, stateDir: string) {
  const cr: CompletedRun = { repo: run.repo, ticket: run.ticket, pr: run.pr, head: run.head, base: run.base, worktree: run.checkout, runner: run.runner, model: run.model }
  if (opts.extractDiff && opts.runHostCheck) { const [d, chk] = await Promise.all([opts.extractDiff(cr), opts.runHostCheck(run.checkout, repoRoot)]); return { diff: d.diff, chk } }
  if ((await execCmd(["git", "-C", run.checkout, "cat-file", "-e", `${run.head}^{commit}`])).code !== 0) await execCmd(["git", "-C", run.checkout, "fetch", "--prune", "origin"])
  const diffPromise = opts.extractDiff
    ? opts.extractDiff(cr).then((d) => d.diff)
    : (async () => { let d = await execCmd(["git", "-C", run.checkout, "diff", `${run.base}..${run.head}`]); if (d.code !== 0) d = await execCmd(["git", "-C", run.checkout, "diff", `origin/${run.base}..${run.head}`]); return d.stdout })()
  if (opts.runHostCheck) {
    const [diff, chk] = await Promise.all([diffPromise, opts.runHostCheck(run.checkout, repoRoot)])
    return { diff, chk }
  }
  const checkPromise = withWarmCheckWorktree(
    { repo: run.repo, checkout: run.checkout, head: run.head, checkWorktreesDir: opts.checkWorktreesDir, stateDir },
    (wt) => runCachedHostCheck(wt, repoRoot, { receiptsDir: opts.checkReceiptsDir, stateDir, nodeModulesCacheDir: opts.nodeModulesCacheDir })
  )
  const [diff, wtRes] = await Promise.all([diffPromise, checkPromise])
  if (!wtRes.ok) return { diff, chk: { command: "git worktree add", exitCode: 1, output: wtRes.error } }
  return { diff, chk: wtRes.value }
}

async function ensureOpenPr(gh: GhFn, repo: string, ticket: number, base: string, branch: string, existingPr: number | null, dryRun: boolean): Promise<number | null> {
  if (existingPr != null) return existingPr
  const ls = await gh(["pr", "list", "-R", repo, "--head", branch, "--state", "open", "--json", "number"])
  if (ls.code === 0) try { const arr = JSON.parse(ls.stdout) as unknown; if (Array.isArray(arr) && isRecord(arr[0]) && typeof arr[0].number === "number") return arr[0].number } catch {}
  if (dryRun) return null
  const cr = await gh(["pr", "create", "-R", repo, "--base", base, "--head", branch, "--title", `Refs #${ticket}`, "--body", `Refs #${ticket}`]), m = cr.code === 0 ? /\/pull\/(\d+)/.exec(cr.stdout) : null
  return m?.[1] ? Number(m[1]) : null
}

async function resolveGateDecision(p: {
  opts: TickOptions; state: FoldedState; gh: GhFn; repoRoot: string; stateDir: string; nowMs: number; nowSec: number; repo: string; ticket: number
  pr: number | null; head: string; branch: string; checkout: string; builderRunner: string; acceptanceCriteria: string; decisionVerdict: string
  repairFindings: string; bundlePath?: string; worktreeForCleanup?: string; emitted: Array<CoordEvent>; completed: Array<string>; decisionsOpened: Array<string>; notes: Array<string>
}) {
  const target = `${p.repo}#${p.ticket}`, dryRun = Boolean(p.opts.dryRun)
  if (p.decisionVerdict === "PASS") {
    if (!dryRun) {
      let mRes: { readonly ok: boolean; readonly detail?: string }
      if (p.opts.applyBundleAndMerge) mRes = await p.opts.applyBundleAndMerge({ repo: p.repo, ticket: p.ticket, pr: p.pr, head: p.head, worktree: p.worktreeForCleanup ?? p.checkout, runner: p.builderRunner })
      else if (p.bundlePath) mRes = await defaultMergeBundle({ repo: p.repo, ticket: p.ticket, pr: p.pr, head: p.head, worktree: p.worktreeForCleanup ?? p.checkout, runner: p.builderRunner }, p.repoRoot, p.bundlePath)
      else {
        const mergePr = p.pr ?? await (async () => { const ls = await p.gh(["pr", "list", "-R", p.repo, "--head", p.branch, "--state", "open", "--json", "number"]); if (ls.code === 0) try { const a = JSON.parse(ls.stdout) as unknown; if (Array.isArray(a) && isRecord(a[0]) && typeof a[0].number === "number") return a[0].number } catch {} return null })()
        mRes = mergePr == null ? { ok: false, detail: "missing_pr" } : await p.gh(["pr", "merge", String(mergePr), "-R", p.repo, "--squash", "--match-head-commit", p.head]).then((r) => (r.code === 0 ? { ok: true } : { ok: false, detail: r.stderr || r.stdout }))
      }
      if (!mRes.ok) { p.notes.push(`merge failed ${target}: ${mRes.detail ?? "unknown"}`); return }
      await p.gh(["issue", "close", String(p.ticket), "-R", p.repo, "--comment", `Merged ${p.head}`])
      if (p.worktreeForCleanup) await cleanupAcpWorktree(p.worktreeForCleanup).catch(() => false)
    }
    p.emitted.push({ v: JOURNAL_SCHEMA_VERSION, ts: p.nowMs, event: "pr_merged", actor: "tick", repo: p.repo, ticket: p.ticket, pr: p.pr, head: p.head, runner: p.builderRunner }, releaseLease(target, "tick", "merged", p.nowMs)); p.completed.push(target); return
  }
  const rounds = Math.max(p.state.fixRounds.get(target) ?? 0, p.pr != null ? (p.state.fixRounds.get(`${p.repo}#${p.pr}`) ?? 0) : 0)
  if (rounds < 1) {
    const fixAttempt = `fix:${target}:${p.nowSec}`, fixPrompt = buildPureBuilderPrompt({ repo: p.repo, ticket: p.ticket, title: `Fix gate findings for #${p.ticket}`, body: p.acceptanceCriteria, repoRoot: p.repoRoot, repairFindings: p.repairFindings })
    if (!dryRun) { const lr = await (p.opts.launchRunner ?? defaultLaunchBuilder)({ repo: p.repo, ticket: p.ticket, runner: p.builderRunner, prompt: fixPrompt, attempt: fixAttempt, kind: "fix", pr: p.pr, head: p.head, branch: p.branch, checkout: p.checkout, stateDir: p.stateDir, repoRoot: p.repoRoot }); if (!lr.ok) { p.notes.push(`fix launch failed ${target}: ${lr.error ?? "unknown"}`); return } }
    p.emitted.push({ v: JOURNAL_SCHEMA_VERSION, ts: p.nowMs, event: "run_started", actor: "tick", repo: p.repo, ticket: p.ticket, pr: p.pr, head: p.head, runner: p.builderRunner, attempt: fixAttempt, kind: "fix" })
  } else {
    if (!dryRun) await recordDecisionCard(p.opts.decisionsPath ?? DEFAULT_DECISIONS_PATH, { target, repo: p.repo, ticket: p.ticket, pr: p.pr, head: p.head, verdict: p.decisionVerdict, ts: p.nowMs })
    p.emitted.push({ v: JOURNAL_SCHEMA_VERSION, ts: p.nowMs, event: "decision_opened", actor: "tick", repo: p.repo, ticket: p.ticket, pr: p.pr, head: p.head, kind: "needs_you", data: { reason: "gate_failed_after_fix" } }, releaseLease(target, "tick", "needs_you", p.nowMs)); p.decisionsOpened.push(target)
  }
}

/** 3-stage coordinator tick: (1) state + lease expiry + headroom, (2) admit todo -> sandbox builder, (3) bundle + check + blind gate -> merge/fix/needs-you. */
export async function runTick(opts: TickOptions = {}): Promise<TickResult> {
  const nowMs = opts.nowMs ?? Date.now(), nowSec = Math.floor(nowMs / 1000), dryRun = Boolean(opts.dryRun)
  const journalDir = opts.journalDir ?? DEFAULT_JOURNAL_DIR, stateDir = opts.stateDir ?? DEFAULT_STATE_DIR, repoRoot = opts.repoRoot ?? resolveRepoRoot()
  const cfg = loadTicketRepos(repoRoot, opts.repo), repoCfgMap = new Map(cfg.repos.map((r) => [r.repo, r])), gh = opts.gh ?? defaultGh
  const maxConcurrent = opts.maxConcurrent ?? Math.min(4, cfg.maxLiveThreads ?? 2), leaseTtlMs = opts.leaseTtlMs ?? 900_000
  const emitted: Array<CoordEvent> = [], notes: Array<string> = [], admitted: Array<string> = [], completed: Array<string> = [], decisionsOpened: Array<string> = []
  const jr = await readJournal(journalDir).catch(() => ({ events: [] as Array<CoordEvent>, unknown: [], unreadable: 0 }))
  const state = foldState(jr.events, nowMs), expiredEvents = expireLeases(state, nowMs); emitted.push(...expiredEvents)
  if (expiredEvents.length > 0 && !dryRun) {
    const expiredTargets = new Set<string>()
    for (const ev of expiredEvents) {
      const dt = isRecord(ev.data) ? sOpt(ev.data.target) : null
      if (dt) expiredTargets.add(dt); else if (ev.repo && ev.ticket != null) expiredTargets.add(`${ev.repo}#${ev.ticket}`)
    }
    if (expiredTargets.size > 0) {
      await (async () => {
        const adapter = makeAcpAdapter({ stateDir }), sessions = await adapter.list()
        let supSessions: Record<string, unknown> = {}
        try { const raw = JSON.parse(await readFile(path.join(stateDir, "acp-supervisor.json"), "utf8")) as unknown; if (isRecord(raw) && isRecord(raw.sessions)) supSessions = raw.sessions } catch {}
        const matchesTarget = (txt: string | null | undefined) => {
          if (!txt) return false
          for (const tgt of expiredTargets) {
            const idx = txt.indexOf(tgt); if (idx === -1) continue
            const before = idx === 0 ? "" : txt[idx - 1]!, after = idx + tgt.length >= txt.length ? "" : txt[idx + tgt.length]!
            if ((!before || !/[A-Za-z0-9_#/-]/.test(before)) && (!after || !/[0-9]/.test(after))) return true
          }
          return false
        }
        for (const [sid, st] of Object.entries(sessions)) {
          if (!st.active) continue
          const supRow = isRecord(supSessions[sid]) ? supSessions[sid] : null
          if (matchesTarget(st.title) || matchesTarget(supRow ? sOpt(supRow.title) : null) || matchesTarget(supRow ? sOpt(supRow.attempt) : null)) await adapter.stop(sid)
        }
      })().catch(() => {})
    }
  }
  const headroom = checkHostLoadHeadroom(opts.maxLoad), issueMap = new Map<string, TicketIssue>()
  if (opts.issues) for (const iss of opts.issues) issueMap.set(`${iss.repo}#${iss.number}`, iss)

  if (headroom.ok) {
    const issues: Array<TicketIssue> = opts.issues ? [...opts.issues] : []
    if (!opts.issues) {
      const repoResults = await Promise.all(cfg.repos.map(async (repoCfg) => {
        const res = await gh(["issue", "list", "-R", repoCfg.repo, "--label", "stage:todo", "--state", "open", "--json", "number,title,body,labels,url", "--limit", "50"])
        if (res.code !== 0) return { issues: [] as Array<TicketIssue>, note: `gh issue list failed (${repoCfg.repo}: ${res.code})` }
        const parsed: Array<TicketIssue> = []
        try {
          const raw = JSON.parse(res.stdout) as unknown
          if (Array.isArray(raw)) for (const r of raw) if (isRecord(r)) parsed.push({ repo: repoCfg.repo, number: Number(r.number), title: String(r.title ?? ""), body: String(r.body ?? ""), labels: Array.isArray(r.labels) ? r.labels.map((l) => (isRecord(l) ? String(l.name ?? "") : String(l))) : [], url: sOpt(r.url) })
        } catch {}
        return { issues: parsed, note: null as string | null }
      }))
      for (const rr of repoResults) { issues.push(...rr.issues); if (rr.note) notes.push(rr.note) }
    }
    for (const iss of issues) issueMap.set(`${iss.repo}#${iss.number}`, iss)
    const runners = ["claude", "codex"], hasPrefix = (it: Iterable<string>, pref: string) => { for (const k of it) if (k.startsWith(pref)) return true; return false }
    let activeCount = state.activeLeases(nowMs).length, idx = 0
    for (const iss of issues) {
      if (activeCount >= maxConcurrent) break
      if (iss.labels.some((l) => l === "stage:started" || l === "stage:backlog")) continue
      const target = `${iss.repo}#${iss.number}`
      if (state.merged.has(target) || state.decisions.has(target) || hasPrefix(state.completedBuilders.keys(), `${target}@`) || hasPrefix(state.inFlightGates, `${target}@`) || hasPrefix(state.unhandledVerdicts.keys(), `${target}@`)) continue
      const acq = acquireLease(state, target, "tick", leaseTtlMs, nowMs, { repo: iss.repo, ticket: iss.number }); if (!acq.ok) continue
      const runner = runners[idx++ % runners.length]!, attempt = `build:${target}:${nowSec}`, prompt = buildPureBuilderPrompt({ repo: iss.repo, ticket: iss.number, title: iss.title, body: iss.body, repoRoot })
      if (!dryRun) { const lr = await (opts.launchRunner ?? defaultLaunchBuilder)({ repo: iss.repo, ticket: iss.number, runner, prompt, attempt, kind: "build", checkout: repoCfgMap.get(iss.repo)?.checkout, stateDir, repoRoot }); if (!lr.ok) { notes.push(`launch failed ${target}: ${lr.error ?? "unknown"}`); emitted.push(releaseLease(target, "tick", "launch_failed", nowMs)); continue } }
      activeCount += 1; admitted.push(target); emitted.push(acq.event, { v: JOURNAL_SCHEMA_VERSION, ts: nowMs, event: "run_started", actor: "tick", repo: iss.repo, ticket: iss.number, runner, attempt, kind: "build" })
    }
  } else notes.push("headroom_exceeded: skipped stage 2 admissions")

  const dispatchGate = async (g: { repo: string; ticket: number; pr: number | null; head: string; base: string; branch: string; checkout: string; builderRunner: string; builderModel: string | null; builderThread: string | null; acceptanceCriteria: string; diff: string; chk: { command: string; exitCode: number; output: string }; bundlePath?: string; worktreeForCleanup?: string; inline: boolean }) => {
    const target = `${g.repo}#${g.ticket}`, gateAttempt = `gate:${target}:${g.head.slice(0, 7)}`
    emitted.push({ v: JOURNAL_SCHEMA_VERSION, ts: nowMs, event: "check_ran", actor: "tick", repo: g.repo, ticket: g.ticket, pr: g.pr, head: g.head, data: { command: g.chk.command, exit_code: g.chk.exitCode } })
    if (g.chk.exitCode !== 0) {
      await resolveGateDecision({ opts, state, gh, repoRoot, stateDir, nowMs, nowSec, repo: g.repo, ticket: g.ticket, pr: g.pr, head: g.head, branch: g.branch, checkout: g.checkout, builderRunner: g.builderRunner, acceptanceCriteria: g.acceptanceCriteria, decisionVerdict: "FAIL", repairFindings: g.chk.output, bundlePath: g.bundlePath, worktreeForCleanup: g.worktreeForCleanup, emitted, completed, decisionsOpened, notes })
      return
    }
    const uiVisual = Boolean(repoCfgMap.get(g.repo)?.uiVisualGate && issueMap.get(target)?.labels.includes("type:ui"))
    const gatePrompt = buildBlindGatePrompt({ repo: g.repo, ticket: g.ticket, pr: g.pr, head: g.head, acceptanceCriteria: g.acceptanceCriteria, diff: g.diff, checkCommand: g.chk.command, checkExitCode: g.chk.exitCode, checkOutput: g.chk.output, uiVisual })
    const builderVendor = vendorOf(g.builderModel) ?? (g.builderRunner === "claude" ? "anthropic" : g.builderRunner === "codex" ? "openai" : null), gateRunner = builderVendor === "anthropic" ? "codex" : "claude"
    if (g.inline) {
      const rev = opts.runGateReviewer ? await opts.runGateReviewer({ prompt: gatePrompt, runner: gateRunner, repo: g.repo, ticket: g.ticket, head: g.head }) : { reply: "", reviewerModel: gateRunner === "claude" ? "claude-opus" : "gpt-6.2-sol", thread: `gate-${nowSec}` }
      const decision = decideGate([{ reply: rev.reply, reviewerModel: rev.reviewerModel ?? null, thread: rev.thread ?? null }], { head: g.head, builderVendor, builderThread: g.builderThread, uiVisual, prompt: gatePrompt })
      emitted.push({ v: JOURNAL_SCHEMA_VERSION, ts: nowMs, event: "gate_verdict", actor: "tick", repo: g.repo, ticket: g.ticket, pr: g.pr, head: g.head, model: rev.reviewerModel ?? null, runner: gateRunner, thread: rev.thread ?? null, data: { verdict: decision.verdict, rejected: decision.rejected } })
      await resolveGateDecision({ opts, state, gh, repoRoot, stateDir, nowMs, nowSec, repo: g.repo, ticket: g.ticket, pr: g.pr, head: g.head, branch: g.branch, checkout: g.checkout, builderRunner: g.builderRunner, acceptanceCriteria: g.acceptanceCriteria, decisionVerdict: decision.verdict, repairFindings: rev.reply || g.chk.output, bundlePath: g.bundlePath, worktreeForCleanup: g.worktreeForCleanup, emitted, completed, decisionsOpened, notes })
    } else {
      const gateModel = pickRunnerModel(repoRoot, gateRunner) ?? (gateRunner === "claude" ? "claude-opus" : "gpt-6.2-sol")
      if (!dryRun) await makeAcpAdapter({ stateDir, runnerName: gateRunner }).start({ attempt: gateAttempt, kind: "gate", title: `Gate ${target}`, brief: gatePrompt, repo: g.repo, ticket: g.ticket, pr: g.pr, head: g.head, runner: gateRunner, base: g.base, branch: g.branch, checkout: g.checkout, uiVisual, ...(gateModel ? { modelSelection: { model: gateModel } } : {}) })
      emitted.push({ v: JOURNAL_SCHEMA_VERSION, ts: nowMs, event: "run_started", actor: "tick", repo: g.repo, ticket: g.ticket, pr: g.pr, head: g.head, runner: gateRunner, model: gateModel, attempt: gateAttempt, kind: "gate" })
    }
  }
  for (const run of opts.completedRuns ?? []) {
    const { diff, bundlePath } = await (opts.extractDiff ?? defaultExtractDiff)(run), chk = await (opts.runHostCheck ?? defaultHostCheck)(run.worktree, repoRoot)
    await dispatchGate({ repo: run.repo, ticket: run.ticket, pr: run.pr ?? null, head: run.head, base: run.base ?? "main", branch: `coord/t-${run.ticket}`, checkout: repoCfgMap.get(run.repo)?.checkout ?? run.worktree, builderRunner: run.runner, builderModel: run.model ?? null, builderThread: run.thread ?? null, acceptanceCriteria: run.acceptanceCriteria ?? "", diff, chk, bundlePath, worktreeForCleanup: run.worktree, inline: true })
  }
  for (const [key, bEv] of state.completedBuilders.entries()) {
    const repo = bEv.repo, ticket = bEv.ticket, head = bEv.head; if (!repo || ticket == null || !head) continue
    const target = `${repo}#${ticket}`; if (state.inFlightGates.has(key) || state.merged.has(target) || state.decisions.has(target) || state.unhandledVerdicts.has(key)) continue
    const bd = isRecord(bEv.data) ? bEv.data : {}, branch = sOpt(bd.branch) ?? `coord/t-${ticket}`, base = sOpt(bd.base) ?? "main"
    const checkout = sOpt(bd.checkout) ?? repoCfgMap.get(repo)?.checkout ?? (opts.extractDiff && opts.runHostCheck ? "" : resolveRepoCheckout(repo))
    const builderRunner = sOpt(bEv.runner) ?? sOpt(bd.runner) ?? "claude", builderModel = sOpt(bEv.model) ?? sOpt(bd.model)
    const [{ diff, chk }, pr] = await Promise.all([
      extractLiveDiffAndCheck(opts, { repo, ticket, pr: bEv.pr ?? null, head, base, checkout, runner: builderRunner, model: builderModel }, repoRoot, stateDir),
      ensureOpenPr(gh, repo, ticket, base, branch, bEv.pr ?? null, dryRun),
    ])
    await dispatchGate({ repo, ticket, pr, head, base, branch, checkout, builderRunner, builderModel, builderThread: bEv.thread ?? null, acceptanceCriteria: issueMap.get(target)?.body ?? "", diff, chk, inline: Boolean(opts.runGateReviewer) })
  }
  for (const [, vEv] of state.unhandledVerdicts.entries()) {
    const repo = vEv.repo, ticket = vEv.ticket, head = vEv.head; if (!repo || ticket == null || !head) continue
    const target = `${repo}#${ticket}`; if (state.merged.has(target) || state.decisions.has(target)) continue
    const vd = isRecord(vEv.data) ? vEv.data : {}; let bRun: CoordEvent | undefined
    for (const r of state.runs.values()) if (r.repo === repo && r.ticket === ticket && (r.kind === "build" || r.kind === "fix") && (!bRun || r.head === head || (!bRun.head && r.ts >= bRun.ts))) bRun = r
    const bd = isRecord(bRun?.data) ? bRun.data : {}, builderRunner = sOpt(bRun?.runner) ?? sOpt(bd.runner) ?? "claude"
    const builderVendor = sOpt(vd.builderVendor) ?? vendorOf(bRun?.model ?? sOpt(bd.model)) ?? (builderRunner === "claude" ? "anthropic" : builderRunner === "codex" ? "openai" : null)
    const reviewerModel = sOpt(vEv.model) ?? sOpt(vd.reviewerModel), reply = typeof vd.reply === "string" ? vd.reply : undefined
    const uiVisual = Boolean(repoCfgMap.get(repo)?.uiVisualGate && issueMap.get(target)?.labels.includes("type:ui"))
    const decision = decideGate([{ ...(reply !== undefined ? { reply } : {}), ...(sOpt(vd.verdict) ? { verdict: sOpt(vd.verdict)! } : {}), reviewerModel, thread: vEv.thread ?? null }], { head, builderVendor, builderThread: bRun?.thread ?? null, uiVisual })
    const branch = sOpt(vd.branch) ?? sOpt(bd.branch) ?? `coord/t-${ticket}`, checkout = sOpt(vd.checkout) ?? sOpt(bd.checkout) ?? repoCfgMap.get(repo)?.checkout ?? ""
    await resolveGateDecision({ opts, state, gh, repoRoot, stateDir, nowMs, nowSec, repo, ticket, pr: vEv.pr ?? bRun?.pr ?? null, head, branch, checkout, builderRunner, acceptanceCriteria: issueMap.get(target)?.body ?? "", decisionVerdict: decision.verdict, repairFindings: reply ?? sOpt(vd.reason) ?? decision.verdict, emitted, completed, decisionsOpened, notes })
  }
  if (!dryRun && emitted.length > 0) { emitted.push({ v: JOURNAL_SCHEMA_VERSION, ts: nowMs, event: "tick_ended", actor: "tick", data: { admitted: admitted.length, completed: completed.length, decisions: decisionsOpened.length } }); await appendEvents(journalDir, emitted, nowMs) }
  return { ok: true, dryRun, nowMs, headroomOk: headroom.ok, expired: expiredEvents.length, admitted, completed, emitted, decisionsOpened, notes }
}

const escapeXml = (s: string) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&apos;")

/** Render a launchd XML plist for `dev.coordinator.v2.tick` or `dev.coordinator.acp-supervisor`. */
export function renderLaunchdPlist(label: typeof V2_TICK_LABEL | typeof ACP_SUPERVISOR_LABEL, home: string, intervalSeconds = 60): string {
  const resolved = path.resolve(home), isTick = label === V2_TICK_LABEL
  const logPath = escapeXml(path.join(resolved, "Library", "Logs", "coordinator", isTick ? "v2-tick.log" : "acp-supervisor.log"))
  const journalDir = escapeXml(path.join(resolved, ".local", "state", "coordinator", "journal"))
  const pathEnv = escapeXml(`${path.join(resolved, ".local", "bin")}:${path.join(resolved, ".bun", "bin")}:/opt/homebrew/bin:/usr/bin:/bin`)
  return [
    '<?xml version="1.0" encoding="UTF-8"?>', '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">',
    '<plist version="1.0">', "<dict>", `  <key>Label</key>`, `  <string>${label}</string>`, "  <key>ProgramArguments</key>", "  <array>",
    `    <string>${escapeXml(path.join(resolved, ".local", "bin", "coord"))}</string>`, `    <string>${isTick ? "tick" : "acp-serve"}</string>`, "  </array>",
    ...(isTick
      ? [`  <key>StartInterval</key>\n  <integer>${intervalSeconds}</integer>`, "  <key>WatchPaths</key>", "  <array>", `    <string>${journalDir}</string>`, "  </array>"]
      : ["  <key>KeepAlive</key>\n  <true/>"]),
    "  <key>RunAtLoad</key>", "  <true/>", "  <key>EnvironmentVariables</key>", "  <dict>",
    `    <key>HOME</key>\n    <string>${escapeXml(resolved)}</string>`, `    <key>PATH</key>\n    <string>${pathEnv}</string>`, "  </dict>",
    `  <key>StandardOutPath</key>\n  <string>${logPath}</string>`, `  <key>StandardErrorPath</key>\n  <string>${logPath}</string>`, "</dict>", "</plist>", ""
  ].join("\n")
}

const atomicWrite = async (target: string, data: string | Uint8Array, mode: number) => {
  const dir = path.dirname(target), tmp = path.join(dir, `.coord-tmp-${crypto.randomUUID().slice(0, 10)}`)
  await mkdir(dir, { recursive: true }); try { await writeFile(tmp, data); await chmod(tmp, mode); await rename(tmp, target) } catch (e) { await unlink(tmp).catch(() => undefined); throw e }
}
const atomicLink = async (target: string, dest: string) => {
  const dir = path.dirname(target), tmp = path.join(dir, `.coord-link-${crypto.randomUUID().slice(0, 10)}`)
  await mkdir(dir, { recursive: true }); try { await symlink(dest, tmp); await rename(tmp, target) } catch (e) { await unlink(tmp).catch(() => undefined); throw e }
}

/** Atomically stage compiled `coord`, update symlinks, render launchd plists, verify `emit-m1-health` and receipt SHA-256. */
export async function installCoordinator(opts: InstallOptions): Promise<InstallResult> {
  const checkout = path.resolve(opts.checkout), home = path.resolve(opts.home), dryRun = Boolean(opts.dryRun), verifyOnly = Boolean(opts.verifyOnly)
  const nowSec = opts.now ?? Math.floor(Date.now() / 1000), sourceBinary = path.join(checkout, "coordinator", "core-ts", "dist", "coord")
  const libDir = path.join(home, ".local", "lib", "coordinator"), releasesDir = path.join(libDir, "releases")
  const currentLink = path.join(libDir, "current"), binLink = path.join(home, ".local", "bin", "coord")
  const m1Src = path.join(checkout, "scripts", "emit_m1_health.py"), m1Link = path.join(home, ".local", "bin", "emit-m1-health")
  const hasM1 = (await stat(m1Src).catch(() => null))?.isFile() ?? false
  const launchDir = path.join(home, "Library", "LaunchAgents"), m1Plist = path.join(launchDir, `${M1_HEALTH_LABEL}.plist`)
  const receiptPath = path.join(home, ".local", "state", "mac-ops", RECEIPT_FILENAME)
  const plists = [
    { label: V2_TICK_LABEL, path: path.join(launchDir, `${V2_TICK_LABEL}.plist`), content: renderLaunchdPlist(V2_TICK_LABEL, home, opts.intervalSeconds) },
    { label: ACP_SUPERVISOR_LABEL, path: path.join(launchDir, `${ACP_SUPERVISOR_LABEL}.plist`), content: renderLaunchdPlist(ACP_SUPERVISOR_LABEL, home) }
  ] as const
  const base = { dryRun, verifyOnly, sourceBinary, currentLink, binLink, ...(hasM1 ? { m1HealthLink: m1Link } : {}), receiptPath, plists: plists.map((p) => p.path), launchctlReloaded: false, reloadedLabels: [] as Array<string> }

  if (verifyOnly) {
    const issues: Array<string> = []; let binSha: string | null = null
    if (!(await lstat(currentLink).catch(() => null))?.isSymbolicLink()) issues.push(`missing current symlink: ${currentLink}`)
    else {
      const coordPath = path.join(path.resolve(path.dirname(currentLink), await readlink(currentLink).catch(() => "")), "coord")
      const bytes = await readFile(coordPath).catch(() => null)
      if (!bytes) issues.push(`missing or unreadable coord binary: ${coordPath}`); else binSha = sha256Hex(bytes)
    }
    const binStat = await lstat(binLink).catch(() => null)
    if (!binStat?.isSymbolicLink() || (await readlink(binLink).catch(() => "")) !== "../lib/coordinator/current/coord" || !existsSync(binLink)) issues.push(`invalid bin symlink: ${binLink}`)
    if (hasM1) {
      const m1Stat = await lstat(m1Link).catch(() => null), raw = await readlink(m1Link).catch(() => "")
      if (!m1Stat?.isSymbolicLink() || path.resolve(path.dirname(m1Link), raw) !== path.resolve(m1Src) || !existsSync(m1Link)) issues.push(`invalid emit-m1-health symlink: ${m1Link}`)
    }
    for (const pl of plists) {
      const actual = await readFile(pl.path, "utf8").catch(() => null)
      if (actual === null) issues.push(`missing plist: ${pl.path}`); else if (actual !== pl.content) issues.push(`plist drift: ${pl.path}`)
    }
    const recRaw = await readFile(receiptPath, "utf8").catch(() => null)
    if (!recRaw) issues.push(`missing receipt: ${receiptPath}`)
    else try {
      const rec = JSON.parse(recRaw) as Record<string, unknown>
      if (rec.harness !== "v2" || rec.native !== true || typeof rec.binary_sha256 !== "string" || !HEX64_RE.test(rec.binary_sha256)) issues.push(`invalid receipt: ${receiptPath}`)
      else if (binSha && rec.binary_sha256 !== binSha) issues.push(`binary_sha256 mismatch: receipt=${rec.binary_sha256} actual=${binSha}`)
    } catch { issues.push(`malformed JSON receipt: ${receiptPath}`) }
    return { ...base, ok: issues.length === 0, dryRun: false, verified: issues.length === 0, issues, releaseTag: "", releaseDir: "", stagedBinary: "" }
  }

  if (!(await stat(sourceBinary).catch(() => null))?.isFile()) return { ...base, ok: false, releaseTag: "", releaseDir: "", stagedBinary: "", error: `Missing compiled coordinator binary: ${sourceBinary}` }
  const bytes = await readFile(sourceBinary), binSha = sha256Hex(bytes), gitRes = await execCmd(["git", "-C", checkout, "rev-parse", "--short=12", "HEAD"])
  const sha = gitRes.code === 0 && /^[0-9a-f]{7,40}$/i.test(gitRes.stdout.trim()) ? gitRes.stdout.trim().toLowerCase() : binSha.slice(0, 12)
  const dt = new Date(nowSec * 1000), pad = (n: number) => String(n).padStart(2, "0")
  const tag = `${dt.getUTCFullYear()}${pad(dt.getUTCMonth() + 1)}${pad(dt.getUTCDate())}-${pad(dt.getUTCHours())}${pad(dt.getUTCMinutes())}${pad(dt.getUTCSeconds())}-${sha}`
  const releaseDir = path.join(releasesDir, tag), stagedBinary = path.join(releaseDir, "coord")
  if (dryRun) return { ...base, ok: true, releaseTag: tag, releaseDir, stagedBinary, wouldWrite: [stagedBinary, currentLink, binLink, ...(hasM1 ? [m1Link] : []), ...plists.map((p) => p.path), receiptPath] }

  await mkdir(releasesDir, { recursive: true }); await mkdir(path.join(home, "Library", "Logs", "coordinator"), { recursive: true })
  const stageDir = path.join(releasesDir, `.stage-${crypto.randomUUID().slice(0, 10)}`)
  await mkdir(stageDir, { recursive: true })
  try {
    await atomicWrite(path.join(stageDir, "coord"), bytes, 0o755)
    const finalDir = existsSync(releaseDir) ? path.join(releasesDir, `${tag}-${crypto.randomUUID().slice(0, 6)}`) : releaseDir
    await rename(stageDir, finalDir); await atomicLink(currentLink, `releases/${path.basename(finalDir)}`)
  } catch (err) { await rm(stageDir, { recursive: true, force: true }).catch(() => undefined); throw err }
  await atomicLink(binLink, "../lib/coordinator/current/coord")
  if (hasM1) await atomicLink(m1Link, m1Src)
  for (const pl of plists) await atomicWrite(pl.path, pl.content, 0o644)
  const actualDir = path.resolve(path.dirname(currentLink), await readlink(currentLink)), actualTag = path.basename(actualDir)
  const receipt = { harness: "v2", native: true, v2_job: V2_TICK_LABEL, acp_job: ACP_SUPERVISOR_LABEL, jobs: plists.map((p) => p.label), release: actualTag, release_dir: actualDir, staged_binary: path.join(actualDir, "coord"), bin_link: binLink, ...(hasM1 ? { m1_health_link: m1Link } : {}), checkout, source_sha: sha, binary_sha256: binSha, installed_at: nowSec, plists: plists.map((p) => p.path) }
  await atomicWrite(receiptPath, `${JSON.stringify(receipt, null, 2)}\n`, 0o600)

  const reloadedLabels: Array<string> = [], runCmd = opts.runCmd ?? execCmd
  const shouldReload = opts.reloadLaunchd ?? (home === path.resolve(os.homedir()) && !home.startsWith("/tmp/") && !home.startsWith("/private/tmp/"))
  let launchctlReloaded = false
  if (shouldReload) {
    const uid = typeof process.getuid === "function" ? process.getuid() : 501
    for (const lbl of [...plists.map((p) => p.label), ...(existsSync(m1Plist) ? [M1_HEALTH_LABEL] : [])]) {
      await runCmd(["launchctl", "bootout", `gui/${uid}/${lbl}`])
      const plistPath = path.join(launchDir, `${lbl}.plist`)
      let res = await runCmd(["launchctl", "bootstrap", `gui/${uid}`, plistPath])
      for (let attempt = 1; res.code !== 0 && attempt < 5; attempt += 1) {
        await new Promise((r) => setTimeout(r, 250))
        res = await runCmd(["launchctl", "bootstrap", `gui/${uid}`, plistPath])
      }
      if (res.code !== 0) throw new Error(`launchctl bootstrap ${lbl} failed: ${res.stderr || res.stdout}`)
      reloadedLabels.push(lbl)
    }
    launchctlReloaded = true
  }
  return { ...base, ok: true, releaseTag: actualTag, releaseDir: actualDir, stagedBinary: path.join(actualDir, "coord"), launchctlReloaded, reloadedLabels }
}

/** Minimal `coord ticket <list|open|close>` wrapper over `gh`. */
export async function runTicketCli(argv: ReadonlyArray<string>, opts?: { readonly gh?: GhFn }): Promise<{ readonly code: number; readonly stdout?: string; readonly stderr?: string }> {
  const [sub, ...rest] = argv, gh = opts?.gh ?? defaultGh
  if (!sub || sub === "--help" || sub === "-h") return { code: 0, stdout: "Usage:\n  coord ticket list [--repo owner/repo] [--label|--labels lbl] [--json]\n  coord ticket open --repo owner/repo --title t (--body b | --body-file|--file p) [--labels|--label lbls] [--dry-run] [--json]\n  coord ticket close <num> --repo owner/repo [--comment c] [--dry-run] [--json]" }
  const vals: Record<string, string> = {}, bools = new Set<string>(), pos: Array<string> = []
  for (let i = 0; i < rest.length; i += 1) {
    const a = rest[i]!
    if (a === "--json" || a === "--dry-run") bools.add(a)
    else if (a.startsWith("--") && a.includes("=")) { const eq = a.indexOf("="); vals[a.slice(0, eq)] = a.slice(eq + 1) }
    else if (a.startsWith("--") && i + 1 < rest.length) vals[a] = rest[++i]!
    else if (a.startsWith("-")) return { code: 1, stderr: `coord ticket ${sub}: unknown flag ${a}` }
    else pos.push(a)
  }
  const repo = vals["--repo"]?.trim(), json = bools.has("--json"), dryRun = bools.has("--dry-run")
  if (repo && !REPO_RE.test(repo)) return { code: 1, stderr: `coord ticket ${sub}: invalid --repo ${repo}` }
  if (sub === "list") {
    const lbl = vals["--label"] ?? vals["--labels"]
    const res = await gh(["issue", "list", ...(repo ? ["-R", repo] : []), ...(lbl ? ["--label", lbl] : []), "--state", "open", "--json", "number,title,state,labels,url", "--limit", "100"])
    if (res.code !== 0) return { code: 1, stderr: res.stderr || res.stdout }
    const issues = JSON.parse(res.stdout) as Array<Record<string, unknown>>
    return { code: 0, stdout: json ? JSON.stringify({ ok: true, count: issues.length, issues }) : issues.map((x) => `#${String(x.number)} ${String(x.title)}`).join("\n") || "0 open issues" }
  }
  if (sub === "open") {
    const title = vals["--title"]?.trim(), body = vals["--body"] ?? (vals["--body-file"] || vals["--file"] ? await readFile(path.resolve(vals["--body-file"] ?? vals["--file"]!), "utf8") : undefined)
    const lbls = vals["--labels"] ?? vals["--label"]
    if (!repo || !title || body === undefined) return { code: 1, stderr: "coord ticket open requires --repo, --title, and --body or --body-file" }
    const args = ["issue", "create", "-R", repo, "--title", title, "--body", body, ...(lbls ? ["--label", lbls] : [])]
    if (dryRun) return { code: 0, stdout: json ? JSON.stringify({ ok: true, dryRun: true, command: ["gh", ...args] }) : `DRY-RUN open ${repo}: ${title}` }
    const res = await gh(args); return res.code === 0 ? { code: 0, stdout: json ? JSON.stringify({ ok: true, url: res.stdout.trim() }) : res.stdout.trim() } : { code: 1, stderr: res.stderr || res.stdout }
  }
  if (sub === "close") {
    const num = pos[0]?.trim()
    if (!repo || !num || !/^[1-9][0-9]*$/.test(num)) return { code: 1, stderr: "coord ticket close requires <num> and --repo <owner/repo>" }
    const args = ["issue", "close", num, "-R", repo, ...(vals["--comment"] ? ["--comment", vals["--comment"]] : [])]
    if (dryRun) return { code: 0, stdout: json ? JSON.stringify({ ok: true, dryRun: true, command: ["gh", ...args] }) : `DRY-RUN close ${repo}#${num}` }
    const res = await gh(args); return res.code === 0 ? { code: 0, stdout: json ? JSON.stringify({ ok: true, repo, number: Number(num) }) : `closed ${repo}#${num}` } : { code: 1, stderr: res.stderr || res.stdout }
  }
  return { code: 1, stderr: `coord ticket: unknown subcommand ${sub}` }
}
