import crypto from "node:crypto"
import { existsSync, readdirSync, readFileSync, realpathSync } from "node:fs"
import { chmod, lstat, mkdir, readFile, readlink, rename, rm, stat, symlink, unlink, writeFile } from "node:fs/promises"
import os from "node:os"
import path from "node:path"
import { buildBlindGatePrompt, decideGate, runCheckSuite } from "./gate"
import {
  DEFAULT_ACP_CONFIG_PATH, checkHostLoadHeadroom, cleanupAcpWorktree,
  deliverAcpWorktree, loadAcpRegistry, makeAcpAdapter, prepareAcpWorktree, resolveRepoCheckout
} from "./sandbox"
import {
  type CoordEvent, DEFAULT_DECISIONS_PATH, DEFAULT_JOURNAL_DIR, DEFAULT_STATE_DIR, JOURNAL_SCHEMA_VERSION,
  acquireLease, appendEvents, execCmd, expireLeases, foldState, isRecord, readJournal, releaseLease,
  resolveRepoRoot, sOpt, sha256Hex, splitLines, vendorOf
} from "./state"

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
export type GhFn = (args: ReadonlyArray<string>) => Promise<{ readonly code: number; readonly stdout: string; readonly stderr: string }>
export interface TickOptions {
  readonly dryRun?: boolean; readonly journalDir?: string; readonly nowMs?: number; readonly repoRoot?: string
  readonly repo?: string; readonly maxConcurrent?: number; readonly leaseTtlMs?: number; readonly maxLoad?: number
  readonly stateDir?: string; readonly decisionsPath?: string; readonly issues?: ReadonlyArray<TicketIssue>
  readonly completedRuns?: ReadonlyArray<CompletedRun>; readonly gh?: GhFn
  readonly launchRunner?: (req: { readonly repo: string; readonly ticket: number; readonly runner: string; readonly prompt: string; readonly attempt: string; readonly kind: "build" | "fix" }) => Promise<{ readonly ok: boolean; readonly runId?: string; readonly error?: string }>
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
  const skills = discoverRepoSkills(input.repoRoot).text
  return [
    `Ticket: ${input.repo}#${input.ticket}`, `Title: ${input.title.trim()}`, `Body:\n${input.body.trim()}`,
    ...(rules ? [`Rules (AGENT-RULES.md):\n${rules}`] : []), ...(skills ? [`Repo Skills:\n${skills}`] : []),
    ...(input.repairFindings ? [`Gate Findings (fix ONLY these):\n${input.repairFindings.trim()}`] : []),
    "Instructions: Edit inside your assigned worktree only, run local repo checks, and commit your changes. Do not call gh, write PR essays, or run self-review/self-gate."
  ].join("\n\n")
}

async function defaultLaunchBuilder(req: { readonly repo: string; readonly ticket: number; readonly runner: string; readonly prompt: string; readonly attempt: string; readonly kind: "build" | "fix" }): Promise<{ readonly ok: boolean; readonly runId?: string; readonly error?: string }> {
  const prep = await prepareAcpWorktree({ attempt: req.attempt, kind: req.kind, title: `${req.repo}#${req.ticket}`, brief: req.prompt, repo: req.repo, ticket: req.ticket, runner: req.runner })
  const reg = loadAcpRegistry(undefined, DEFAULT_ACP_CONFIG_PATH), adapter = makeAcpAdapter({ stateDir: DEFAULT_STATE_DIR, runnerName: req.runner })
  const model = reg[req.runner]?.default_model ?? null
  const runId = await adapter.start({ attempt: req.attempt, kind: req.kind, title: `${req.repo}#${req.ticket}`, brief: req.prompt, repo: req.repo, ticket: req.ticket, runner: req.runner, cwd: prep.worktree, base: prep.baseBranch, branch: prep.targetBranch, checkout: prep.checkout, ...(model ? { modelSelection: { model } } : {}) })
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

async function defaultHostCheck(worktree: string, repoRoot: string) {
  const checkSh = path.join(worktree, "scripts", "check.sh")
  if (existsSync(checkSh)) {
    const r = await execCmd(["bash", checkSh], { cwd: worktree })
    return { command: "bash scripts/check.sh", exitCode: r.code, output: `${r.stdout}\n${r.stderr}`.trim() }
  }
  const suite = await runCheckSuite({ repoRoot: existsSync(worktree) ? worktree : repoRoot, coreTsDir: path.join(repoRoot, "coordinator", "core-ts") })
  return { command: "coord check", exitCode: suite.ok ? 0 : 1, output: suite.checks.map((c) => `[${c.status}] ${c.name}: ${c.detail}`).join("\n") }
}

async function defaultMergeBundle(run: CompletedRun, repoRoot: string, bundlePath?: string): Promise<{ readonly ok: boolean; readonly detail?: string }> {
  if (!bundlePath) return { ok: true, detail: "no_bundle" }
  const fetchRes = await execCmd(["git", "-C", repoRoot, "fetch", bundlePath, run.head])
  if (fetchRes.code !== 0) return { ok: false, detail: fetchRes.stderr || fetchRes.stdout }
  const mergeRes = await execCmd(["git", "-C", repoRoot, "merge", "--ff-only", "FETCH_HEAD"])
  return mergeRes.code === 0 ? { ok: true } : { ok: false, detail: mergeRes.stderr || mergeRes.stdout }
}

async function recordDecisionCard(decisionsPath: string, card: Record<string, unknown>) {
  let existing: Array<unknown> = []
  try { const parsed = JSON.parse(await readFile(decisionsPath, "utf8")); if (Array.isArray(parsed)) existing = parsed } catch {}
  await mkdir(path.dirname(decisionsPath), { recursive: true })
  await writeFile(decisionsPath, `${JSON.stringify([...existing, card], null, 2)}\n`, "utf8")
}

/** 3-stage coordinator tick: (1) state + lease expiry + headroom, (2) admit todo -> sandbox builder, (3) bundle + check + blind gate -> merge/fix/needs-you. */
export async function runTick(opts: TickOptions = {}): Promise<TickResult> {
  const nowMs = opts.nowMs ?? Date.now(), nowSec = Math.floor(nowMs / 1000), dryRun = Boolean(opts.dryRun)
  const journalDir = opts.journalDir ?? DEFAULT_JOURNAL_DIR, repoRoot = opts.repoRoot ?? resolveRepoRoot()
  const maxConcurrent = opts.maxConcurrent ?? 2, leaseTtlMs = opts.leaseTtlMs ?? 900_000, gh = opts.gh ?? defaultGh
  const emitted: Array<CoordEvent> = [], notes: Array<string> = [], admitted: Array<string> = [], completed: Array<string> = [], decisionsOpened: Array<string> = []
  const jr = await readJournal(journalDir).catch(() => ({ events: [] as Array<CoordEvent>, unknown: [], unreadable: 0 }))
  const state = foldState(jr.events, nowMs)
  const expiredEvents = expireLeases(state, nowMs); emitted.push(...expiredEvents)
  const headroom = checkHostLoadHeadroom(opts.maxLoad)

  if (headroom.ok) {
    let issues: ReadonlyArray<TicketIssue> = opts.issues ?? []
    if (!opts.issues) {
      const res = await gh(["issue", "list", ...(opts.repo ? ["-R", opts.repo] : []), "--label", "stage:todo", "--state", "open", "--json", "number,title,body,labels,url", "--limit", "50"])
      if (res.code === 0) {
        const raw = JSON.parse(res.stdout) as unknown
        if (Array.isArray(raw)) issues = raw.filter(isRecord).map((r) => ({ repo: opts.repo ?? "local/repo", number: Number(r.number), title: String(r.title ?? ""), body: String(r.body ?? ""), labels: Array.isArray(r.labels) ? r.labels.map((l) => (isRecord(l) ? String(l.name ?? "") : String(l))) : [], url: sOpt(r.url) }))
      } else notes.push(`gh issue list failed (${res.code})`)
    }
    const runners = ["claude", "codex"]
    let activeCount = state.activeLeases(nowMs).length, idx = 0
    for (const iss of issues) {
      if (activeCount >= maxConcurrent) break
      const target = `${iss.repo}#${iss.number}`
      if (state.merged.has(target) || state.decisions.has(target)) continue
      const acq = acquireLease(state, target, "tick", leaseTtlMs, nowMs, { repo: iss.repo, ticket: iss.number })
      if (!acq.ok) continue
      const runner = runners[idx++ % runners.length]!, attempt = `build:${target}:${nowSec}`, prompt = buildPureBuilderPrompt({ repo: iss.repo, ticket: iss.number, title: iss.title, body: iss.body, repoRoot })
      if (!dryRun) {
        const launchRes = await (opts.launchRunner ?? defaultLaunchBuilder)({ repo: iss.repo, ticket: iss.number, runner, prompt, attempt, kind: "build" })
        if (!launchRes.ok) { notes.push(`launch failed ${target}: ${launchRes.error ?? "unknown"}`); emitted.push(releaseLease(target, "tick", "launch_failed", nowMs)); continue }
      }
      activeCount += 1; admitted.push(target); emitted.push(acq.event)
      emitted.push({ v: JOURNAL_SCHEMA_VERSION, ts: nowMs, event: "run_started", actor: "tick", repo: iss.repo, ticket: iss.number, runner, attempt, kind: "build" })
    }
  } else notes.push("headroom_exceeded: skipped stage 2 admissions")

  for (const run of opts.completedRuns ?? []) {
    const target = `${run.repo}#${run.ticket}`, attempt = `gate:${target}:${run.head.slice(0, 7)}`
    const { diff, bundlePath } = await (opts.extractDiff ?? defaultExtractDiff)(run)
    const chk = await (opts.runHostCheck ?? defaultHostCheck)(run.worktree, repoRoot)
    emitted.push({ v: JOURNAL_SCHEMA_VERSION, ts: nowMs, event: "check_ran", actor: "tick", repo: run.repo, ticket: run.ticket, pr: run.pr ?? null, head: run.head, data: { command: chk.command, exit_code: chk.exitCode } })
    const gatePrompt = buildBlindGatePrompt({ repo: run.repo, ticket: run.ticket, pr: run.pr ?? null, head: run.head, acceptanceCriteria: run.acceptanceCriteria ?? "", diff, checkCommand: chk.command, checkExitCode: chk.exitCode, checkOutput: chk.output })
    const builderVendor = vendorOf(run.model) ?? (run.runner === "claude" ? "anthropic" : run.runner === "codex" ? "openai" : null)
    const gateRunner = builderVendor === "anthropic" ? "codex" : "claude"
    const rev = opts.runGateReviewer
      ? await opts.runGateReviewer({ prompt: gatePrompt, runner: gateRunner, repo: run.repo, ticket: run.ticket, head: run.head })
      : { reply: "", reviewerModel: gateRunner === "claude" ? "claude-opus" : "gpt-6.2-sol", thread: `gate-${nowSec}` }
    const decision = decideGate([{ reply: rev.reply, reviewerModel: rev.reviewerModel ?? null, thread: rev.thread ?? null }], { head: run.head, builderVendor, builderThread: run.thread ?? null })
    emitted.push({ v: JOURNAL_SCHEMA_VERSION, ts: nowMs, event: "gate_verdict", actor: "tick", repo: run.repo, ticket: run.ticket, pr: run.pr ?? null, head: run.head, model: rev.reviewerModel ?? null, runner: gateRunner, thread: rev.thread ?? null, data: { verdict: decision.verdict, rejected: decision.rejected } })
    if (decision.verdict === "PASS") {
      const mRes = dryRun ? { ok: true } : await (opts.applyBundleAndMerge ? opts.applyBundleAndMerge(run) : defaultMergeBundle(run, repoRoot, bundlePath))
      if (!mRes.ok) { notes.push(`merge failed ${target}: ${mRes.detail ?? "unknown"}`); continue }
      if (!dryRun) { await gh(["issue", "close", String(run.ticket), "-R", run.repo, "--comment", `Merged ${run.head}`]); await cleanupAcpWorktree(run.worktree).catch(() => false) }
      emitted.push({ v: JOURNAL_SCHEMA_VERSION, ts: nowMs, event: "pr_merged", actor: "tick", repo: run.repo, ticket: run.ticket, pr: run.pr ?? null, head: run.head, runner: run.runner })
      emitted.push(releaseLease(target, "tick", "merged", nowMs)); completed.push(target)
    } else if ((state.fixRounds.get(target) ?? (run.pr != null ? state.fixRounds.get(`${run.repo}#${run.pr}`) : undefined) ?? 0) < 1) {
      const fixPrompt = buildPureBuilderPrompt({ repo: run.repo, ticket: run.ticket, title: `Fix gate findings for #${run.ticket}`, body: run.acceptanceCriteria ?? "", repoRoot, repairFindings: rev.reply || chk.output })
      if (!dryRun) await (opts.launchRunner ?? defaultLaunchBuilder)({ repo: run.repo, ticket: run.ticket, runner: run.runner, prompt: fixPrompt, attempt: `fix:${target}:${nowSec}`, kind: "fix" })
      emitted.push({ v: JOURNAL_SCHEMA_VERSION, ts: nowMs, event: "run_started", actor: "tick", repo: run.repo, ticket: run.ticket, pr: run.pr ?? null, head: run.head, runner: run.runner, attempt, kind: "fix" })
    } else {
      if (!dryRun) await recordDecisionCard(opts.decisionsPath ?? DEFAULT_DECISIONS_PATH, { target, repo: run.repo, ticket: run.ticket, head: run.head, verdict: decision.verdict, ts: nowMs })
      emitted.push({ v: JOURNAL_SCHEMA_VERSION, ts: nowMs, event: "decision_opened", actor: "tick", repo: run.repo, ticket: run.ticket, pr: run.pr ?? null, head: run.head, kind: "needs_you", data: { reason: "gate_failed_after_fix" } })
      emitted.push(releaseLease(target, "tick", "needs_you", nowMs)); decisionsOpened.push(target)
    }
  }
  if (!dryRun && emitted.length > 0) {
    emitted.push({ v: JOURNAL_SCHEMA_VERSION, ts: nowMs, event: "tick_ended", actor: "tick", data: { admitted: admitted.length, completed: completed.length, decisions: decisionsOpened.length } })
    await appendEvents(journalDir, emitted, nowMs)
  }
  return { ok: true, dryRun, nowMs, headroomOk: headroom.ok, expired: expiredEvents.length, admitted, completed, emitted, decisionsOpened, notes }
}

const escapeXml = (s: string) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&apos;")

/** Render a launchd XML plist for `dev.coordinator.v2.tick` or `dev.coordinator.acp-supervisor`. */
export function renderLaunchdPlist(label: typeof V2_TICK_LABEL | typeof ACP_SUPERVISOR_LABEL, home: string, intervalSeconds = 60): string {
  const resolved = path.resolve(home), isTick = label === V2_TICK_LABEL
  const logPath = escapeXml(path.join(resolved, "Library", "Logs", "coordinator", isTick ? "v2-tick.log" : "acp-supervisor.log"))
  const pathEnv = escapeXml(`${path.join(resolved, ".local", "bin")}:${path.join(resolved, ".bun", "bin")}:/opt/homebrew/bin:/usr/bin:/bin`)
  return [
    '<?xml version="1.0" encoding="UTF-8"?>', '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">',
    '<plist version="1.0">', "<dict>", `  <key>Label</key>`, `  <string>${label}</string>`, "  <key>ProgramArguments</key>", "  <array>",
    `    <string>${escapeXml(path.join(resolved, ".local", "bin", "coord"))}</string>`, `    <string>${isTick ? "tick" : "acp-serve"}</string>`, "  </array>",
    isTick ? `  <key>StartInterval</key>\n  <integer>${intervalSeconds}</integer>` : "  <key>KeepAlive</key>\n  <true/>",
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
      const res = await runCmd(["launchctl", "bootstrap", `gui/${uid}`, path.join(launchDir, `${lbl}.plist`)])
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
  if (!sub || sub === "--help" || sub === "-h") return { code: 0, stdout: "Usage:\n  coord ticket list [--repo owner/repo] [--label lbl] [--json]\n  coord ticket open --repo owner/repo --title t (--body b | --body-file p) [--labels lbls] [--dry-run] [--json]\n  coord ticket close <num> --repo owner/repo [--comment c] [--dry-run] [--json]" }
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
