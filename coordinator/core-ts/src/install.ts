import crypto from "node:crypto"
import { existsSync } from "node:fs"
import { chmod, lstat, mkdir, readFile, readlink, rename, rm, stat, symlink, unlink, writeFile } from "node:fs/promises"
import os from "node:os"
import path from "node:path"
import { execCmd, sha256Hex, sleepMs } from "./util"

export const V2_TICK_LABEL = "dev.coordinator.v2.tick"
export const ACP_SUPERVISOR_LABEL = "dev.coordinator.acp-supervisor"
export const M1_HEALTH_LABEL = "dev.coordinator.m1-health"
export type LaunchdLabel = typeof V2_TICK_LABEL | typeof ACP_SUPERVISOR_LABEL
export const DEFAULT_V2_TICK_INTERVAL = 60
export const RECEIPT_FILENAME = "coordinator-installation.json"

export interface ExecOutput { readonly code: number; readonly stdout: string; readonly stderr: string }
export type RunCmdFn = (argv: ReadonlyArray<string>) => Promise<ExecOutput>
export interface RenderLaunchdPlistOptions { readonly label: LaunchdLabel; readonly home: string; readonly intervalSeconds?: number }
export interface InstallCoordinatorOptions {
  readonly checkout: string; readonly home: string; readonly dryRun?: boolean; readonly verifyOnly?: boolean
  readonly intervalSeconds?: number; readonly now?: number; readonly reloadLaunchd?: boolean; readonly runCmd?: RunCmdFn
}
export interface PlistTarget { readonly label: LaunchdLabel; readonly path: string; readonly content: string }
export interface InstallCoordinatorResult {
  readonly ok: boolean; readonly dryRun: boolean; readonly verifyOnly: boolean; readonly verified?: boolean
  readonly issues?: ReadonlyArray<string>; readonly releaseTag: string; readonly sourceBinary: string
  readonly releaseDir: string; readonly stagedBinary: string; readonly currentLink: string; readonly binLink: string
  readonly m1HealthLink?: string; readonly receiptPath: string; readonly plists: ReadonlyArray<string>
  readonly launchctlReloaded: boolean; readonly reloadedLabels: ReadonlyArray<string>
  readonly wouldWrite?: ReadonlyArray<string>; readonly error?: string
}

const escapeXml = (s: string): string => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&apos;")
const HEX64_RE = /^[0-9a-f]{64}$/
const defaultRunCmd: RunCmdFn = (argv) => execCmd(argv)

/** Render a launchd XML plist for `dev.coordinator.v2.tick` or `dev.coordinator.acp-supervisor`. */
export function renderLaunchdPlist(opts: RenderLaunchdPlistOptions): string {
  const home = path.resolve(opts.home), isTick = opts.label === V2_TICK_LABEL
  const interval = opts.intervalSeconds ?? DEFAULT_V2_TICK_INTERVAL
  if (isTick && (!Number.isInteger(interval) || interval < 10)) throw new Error(`Invalid tick intervalSeconds: ${interval}`)
  const logName = isTick ? "v2-tick.log" : "acp-supervisor.log"
  const logPath = escapeXml(path.join(home, "Library", "Logs", "coordinator", logName))
  const pathEnv = escapeXml(`${path.join(home, ".local", "bin")}:${path.join(home, ".bun", "bin")}:/opt/homebrew/bin:/usr/bin:/bin`)
  return [
    '<?xml version="1.0" encoding="UTF-8"?>',
    '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">',
    '<plist version="1.0">', "<dict>",
    `  <key>Label</key>`, `  <string>${opts.label}</string>`,
    "  <key>ProgramArguments</key>", "  <array>",
    `    <string>${escapeXml(path.join(home, ".local", "bin", "coord"))}</string>`,
    `    <string>${isTick ? "tick" : "acp-serve"}</string>`, "  </array>",
    isTick ? `  <key>StartInterval</key>\n  <integer>${interval}</integer>` : "  <key>KeepAlive</key>\n  <true/>",
    "  <key>RunAtLoad</key>", "  <true/>",
    "  <key>EnvironmentVariables</key>", "  <dict>",
    `    <key>HOME</key>\n    <string>${escapeXml(home)}</string>`,
    `    <key>PATH</key>\n    <string>${pathEnv}</string>`, "  </dict>",
    `  <key>StandardOutPath</key>\n  <string>${logPath}</string>`,
    `  <key>StandardErrorPath</key>\n  <string>${logPath}</string>`,
    "</dict>", "</plist>", ""
  ].join("\n")
}

export function shouldReloadLaunchd(home: string, dryRun: boolean, verifyOnly: boolean): boolean {
  if (dryRun || verifyOnly) return false
  const resolved = path.resolve(home)
  return resolved === path.resolve(os.homedir()) && !resolved.startsWith("/tmp/") && resolved !== "/tmp" && !resolved.startsWith("/private/tmp/")
}

const formatTimestamp = (epochSec: number): string => {
  const d = new Date(epochSec * 1000), pad = (n: number) => String(n).padStart(2, "0")
  return `${d.getUTCFullYear()}${pad(d.getUTCMonth() + 1)}${pad(d.getUTCDate())}-${pad(d.getUTCHours())}${pad(d.getUTCMinutes())}${pad(d.getUTCSeconds())}`
}

const resolveCheckoutSha = (checkout: string, binaryBytes: Buffer): string => {
  try {
    const res = Bun.spawnSync(["git", "-C", checkout, "rev-parse", "--short=12", "HEAD"], { stdout: "pipe", stderr: "pipe" })
    const sha = res.exitCode === 0 ? new TextDecoder().decode(res.stdout).trim() : ""
    if (/^[0-9a-fA-F]{7,40}$/.test(sha)) return sha.toLowerCase()
  } catch {}
  return sha256Hex(binaryBytes).slice(0, 12)
}

const atomicWriteFile = async (target: string, data: string | Uint8Array, mode: number): Promise<void> => {
  const dir = path.dirname(target), tmp = path.join(dir, `.coord-tmp-${crypto.randomUUID().slice(0, 12)}`)
  await mkdir(dir, { recursive: true })
  try { await writeFile(tmp, data); await chmod(tmp, mode); await rename(tmp, target) }
  catch (err) { await unlink(tmp).catch(() => undefined); throw err }
}

const atomicSymlink = async (target: string, dest: string): Promise<void> => {
  const dir = path.dirname(target), tmp = path.join(dir, `.coord-link-${crypto.randomUUID().slice(0, 12)}`)
  await mkdir(dir, { recursive: true })
  try { await symlink(dest, tmp); await rename(tmp, target) }
  catch (err) { await unlink(tmp).catch(() => undefined); throw err }
}

const verifyInstallation = async (
  expectedPlists: ReadonlyArray<PlistTarget>, currentLink: string, binLink: string, receiptPath: string,
  opts?: { readonly checkLaunchd?: boolean; readonly runCmd?: RunCmdFn; readonly m1HealthSource?: string | null; readonly m1HealthLink?: string; readonly m1HealthPlistPath?: string }
): Promise<{ readonly verified: boolean; readonly issues: Array<string> }> => {
  const issues: Array<string> = []
  let actualBinarySha256: string | null = null

  const curStat = await lstat(currentLink).catch(() => null)
  if (!curStat?.isSymbolicLink()) issues.push(`missing current symlink: ${currentLink}`)
  else {
    const resolvedCur = path.resolve(path.dirname(currentLink), await readlink(currentLink).catch(() => ""))
    const coordPath = path.join(resolvedCur, "coord")
    if (!existsSync(coordPath)) issues.push(`current release missing coord binary: ${resolvedCur}`)
    else {
      const bytes = await readFile(coordPath).catch(() => null)
      if (bytes === null) issues.push(`unreadable coord binary: ${coordPath}`)
      else actualBinarySha256 = sha256Hex(bytes)
    }
  }

  const binStat = await lstat(binLink).catch(() => null)
  if (!binStat?.isSymbolicLink()) issues.push(`missing bin symlink: ${binLink}`)
  else {
    const raw = await readlink(binLink).catch(() => "")
    if (raw !== "../lib/coordinator/current/coord") issues.push(`unexpected bin symlink target ${raw}`)
    else if (!existsSync(binLink)) issues.push(`dangling bin symlink: ${binLink}`)
  }

  const m1Link = opts?.m1HealthLink, m1Src = opts?.m1HealthSource ?? null, m1PlistExists = Boolean(opts?.m1HealthPlistPath && existsSync(opts.m1HealthPlistPath))
  if (m1Link) {
    const m1Stat = await lstat(m1Link).catch(() => null)
    if (m1Src !== null) {
      if (!m1Stat?.isSymbolicLink()) issues.push(`missing emit-m1-health symlink: ${m1Link}`)
      else {
        const raw = await readlink(m1Link).catch(() => "")
        if (path.resolve(path.dirname(m1Link), raw) !== path.resolve(m1Src)) issues.push(`unexpected emit-m1-health symlink target ${raw}`)
        else if (!existsSync(m1Link)) issues.push(`dangling emit-m1-health symlink: ${m1Link}`)
      }
    } else if (m1Stat?.isSymbolicLink() && !existsSync(m1Link)) issues.push(`dangling emit-m1-health symlink: ${m1Link}`)
    else if (m1PlistExists && !existsSync(m1Link)) issues.push(`missing emit-m1-health target for ${M1_HEALTH_LABEL}: ${m1Link}`)
  }

  for (const pl of expectedPlists) {
    const actual = await readFile(pl.path, "utf8").catch(() => null)
    if (actual === null) issues.push(`missing plist: ${pl.path}`)
    else if (actual !== pl.content) issues.push(`plist drift: ${pl.path}`)
  }

  const receiptRaw = await readFile(receiptPath, "utf8").catch(() => null)
  if (receiptRaw === null) issues.push(`missing receipt: ${receiptPath}`)
  else {
    try {
      const parsed = JSON.parse(receiptRaw) as Record<string, unknown>
      if (parsed.harness !== "v2" || parsed.native !== true) issues.push(`invalid receipt metadata in ${receiptPath}`)
      const rSha = parsed.binary_sha256
      if (typeof rSha !== "string" || !HEX64_RE.test(rSha)) issues.push(`missing or invalid binary_sha256 in ${receiptPath}`)
      else if (actualBinarySha256 !== null && rSha !== actualBinarySha256) issues.push(`binary_sha256 mismatch: receipt=${rSha} actual=${actualBinarySha256}`)
    } catch { issues.push(`malformed JSON receipt: ${receiptPath}`) }
  }

  if (opts?.checkLaunchd) {
    const runCmd = opts.runCmd ?? defaultRunCmd, uid = typeof process.getuid === "function" ? process.getuid() : 501
    const labels = [...expectedPlists.map((p) => p.label), ...(m1PlistExists ? [M1_HEALTH_LABEL] : [])]
    for (const lbl of labels) {
      const target = `gui/${uid}/${lbl}`, res = await runCmd(["launchctl", "print", target])
      if (res.code !== 0) issues.push(`launchd job not loaded: ${target} (exit ${res.code})`)
    }
  }
  return { verified: issues.length === 0, issues }
}

export async function waitForLaunchdRelease(target: string, runCmd: RunCmdFn, opts?: { readonly timeoutMs?: number; readonly pollMs?: number }): Promise<boolean> {
  const deadline = Date.now() + (opts?.timeoutMs ?? 15_000), pollMs = Math.max(1, opts?.pollMs ?? 200)
  while (true) {
    if ((await runCmd(["launchctl", "print", target])).code !== 0) return true
    if (Date.now() >= deadline) return false
    await sleepMs(pollMs)
  }
}

export async function reloadLaunchdJob(label: string, plistPath: string, uid: number, runCmd: RunCmdFn, opts?: { readonly timeoutMs?: number; readonly pollMs?: number; readonly retryDelayMs?: number }): Promise<void> {
  const target = `gui/${uid}/${label}`, domain = `gui/${uid}`
  await runCmd(["launchctl", "bootout", target])
  if (!(await waitForLaunchdRelease(target, runCmd, opts))) throw new Error(`launchctl bootout ${label} did not release within timeout`)
  let res = await runCmd(["launchctl", "bootstrap", domain, plistPath])
  if (res.code !== 0 && (res.code === 5 || (res.stderr || res.stdout).toLowerCase().includes("already in progress"))) {
    await sleepMs(opts?.retryDelayMs ?? 500)
    if (!(await waitForLaunchdRelease(target, runCmd, { timeoutMs: 2_000, pollMs: opts?.pollMs ?? 200 }))) throw new Error(`launchctl bootout ${label} did not release within timeout`)
    res = await runCmd(["launchctl", "bootstrap", domain, plistPath])
  }
  if (res.code !== 0) throw new Error(`launchctl bootstrap ${label} failed (${res.code}): ${(res.stderr || res.stdout).trim()}`)
}

/** Atomically stage compiled `coord`, update symlinks, render launchd plists, and write receipt. */
export async function installCoordinator(opts: InstallCoordinatorOptions): Promise<InstallCoordinatorResult> {
  const checkout = path.resolve(opts.checkout), home = path.resolve(opts.home), dryRun = Boolean(opts.dryRun), verifyOnly = Boolean(opts.verifyOnly)
  const nowSec = opts.now ?? Math.floor(Date.now() / 1000), sourceBinary = path.join(checkout, "coordinator", "core-ts", "dist", "coord")
  const libDir = path.join(home, ".local", "lib", "coordinator"), releasesDir = path.join(libDir, "releases")
  const currentLink = path.join(libDir, "current"), binLink = path.join(home, ".local", "bin", "coord")
  const m1HealthSource = path.join(checkout, "scripts", "emit_m1_health.py"), m1HealthLink = path.join(home, ".local", "bin", "emit-m1-health")
  const hasM1 = (await stat(m1HealthSource).catch(() => null))?.isFile() ?? false
  const launchAgentsDir = path.join(home, "Library", "LaunchAgents"), m1Plist = path.join(launchAgentsDir, `${M1_HEALTH_LABEL}.plist`)
  const receiptPath = path.join(home, ".local", "state", "mac-ops", RECEIPT_FILENAME)

  const plists: ReadonlyArray<PlistTarget> = [
    { label: V2_TICK_LABEL, path: path.join(launchAgentsDir, `${V2_TICK_LABEL}.plist`), content: renderLaunchdPlist({ label: V2_TICK_LABEL, home, intervalSeconds: opts.intervalSeconds }) },
    { label: ACP_SUPERVISOR_LABEL, path: path.join(launchAgentsDir, `${ACP_SUPERVISOR_LABEL}.plist`), content: renderLaunchdPlist({ label: ACP_SUPERVISOR_LABEL, home }) }
  ]
  const baseRes = { dryRun, verifyOnly, sourceBinary, currentLink, binLink, ...(hasM1 ? { m1HealthLink } : {}), receiptPath, plists: plists.map((p) => p.path), launchctlReloaded: false, reloadedLabels: [] as Array<string> }

  if (verifyOnly) {
    const checkLaunchd = shouldReloadLaunchd(home, false, false) || Boolean(opts.runCmd)
    const v = await verifyInstallation(plists, currentLink, binLink, receiptPath, { checkLaunchd, runCmd: opts.runCmd, m1HealthSource: hasM1 ? m1HealthSource : null, m1HealthLink, m1HealthPlistPath: m1Plist })
    return { ...baseRes, ok: v.verified, dryRun: false, verified: v.verified, issues: v.issues, releaseTag: "", releaseDir: "", stagedBinary: "" }
  }

  const srcStat = await stat(sourceBinary).catch(() => null)
  if (!srcStat?.isFile()) return { ...baseRes, ok: false, releaseTag: "", releaseDir: "", stagedBinary: "", error: `Missing compiled coordinator binary: ${sourceBinary}` }

  const binaryBytes = await readFile(sourceBinary), sha = resolveCheckoutSha(checkout, binaryBytes), binarySha256 = sha256Hex(binaryBytes)
  const releaseTag = `${formatTimestamp(nowSec)}-${sha}`, releaseDir = path.join(releasesDir, releaseTag), stagedBinary = path.join(releaseDir, "coord")
  if (dryRun) {
    return { ...baseRes, ok: true, releaseTag, releaseDir, stagedBinary, wouldWrite: [stagedBinary, currentLink, binLink, ...(hasM1 ? [m1HealthLink] : []), ...plists.map((p) => p.path), receiptPath] }
  }

  await mkdir(releasesDir, { recursive: true })
  await mkdir(path.join(home, "Library", "Logs", "coordinator"), { recursive: true })
  const prevCur = (await lstat(currentLink).catch(() => null))?.isSymbolicLink() ? await readlink(currentLink).catch(() => null) : null
  const prevM1Stat = await lstat(m1HealthLink).catch(() => null), prevM1 = prevM1Stat?.isSymbolicLink() ? await readlink(m1HealthLink).catch(() => null) : null
  const prevRec = (await lstat(receiptPath).catch(() => null))?.isFile() ? await readFile(receiptPath).catch(() => null) : null

  const stageDir = path.join(releasesDir, `.stage-${crypto.randomUUID().slice(0, 12)}`)
  await mkdir(stageDir, { recursive: true })
  try {
    await atomicWriteFile(path.join(stageDir, "coord"), binaryBytes, 0o755)
    const finalDir = existsSync(releaseDir) ? path.join(releasesDir, `${releaseTag}-${crypto.randomUUID().slice(0, 6)}`) : releaseDir
    await rename(stageDir, finalDir)
    await atomicSymlink(currentLink, `releases/${path.basename(finalDir)}`)
  } catch (err) {
    await rm(stageDir, { recursive: true, force: true }).catch(() => undefined); throw err
  }

  await atomicSymlink(binLink, "../lib/coordinator/current/coord")
  if (hasM1) await atomicSymlink(m1HealthLink, m1HealthSource)
  for (const pl of plists) await atomicWriteFile(pl.path, pl.content, 0o644)

  const actualReleaseDir = path.resolve(path.dirname(currentLink), await readlink(currentLink)), actualReleaseTag = path.basename(actualReleaseDir)
  const receipt = {
    harness: "v2", native: true, v2_job: V2_TICK_LABEL, acp_job: ACP_SUPERVISOR_LABEL, jobs: plists.map((p) => p.label),
    release: actualReleaseTag, release_dir: actualReleaseDir, staged_binary: path.join(actualReleaseDir, "coord"), bin_link: binLink,
    ...(hasM1 ? { m1_health_link: m1HealthLink } : {}), checkout, source_sha: sha, binary_sha256: binarySha256, installed_at: nowSec, plists: plists.map((p) => p.path)
  }
  await atomicWriteFile(receiptPath, `${JSON.stringify(receipt, null, 2)}\n`, 0o600)

  const reloadedLabels: Array<string> = []
  let launchctlReloaded = false
  if (opts.reloadLaunchd ?? shouldReloadLaunchd(home, dryRun, verifyOnly)) {
    const runCmd = opts.runCmd ?? defaultRunCmd, uid = typeof process.getuid === "function" ? process.getuid() : 501
    try {
      for (const pl of plists) { await reloadLaunchdJob(pl.label, pl.path, uid, runCmd); reloadedLabels.push(pl.label) }
      if (existsSync(m1Plist)) { await reloadLaunchdJob(M1_HEALTH_LABEL, m1Plist, uid, runCmd); reloadedLabels.push(M1_HEALTH_LABEL) }
      launchctlReloaded = true
    } catch (err) {
      await (prevCur !== null ? atomicSymlink(currentLink, prevCur) : unlink(currentLink)).catch(() => undefined)
      if (hasM1) {
        if (prevM1 !== null) await atomicSymlink(m1HealthLink, prevM1).catch(() => undefined)
        else if (!prevM1Stat) await unlink(m1HealthLink).catch(() => undefined)
      }
      await (prevRec !== null ? atomicWriteFile(receiptPath, prevRec, 0o600) : unlink(receiptPath)).catch(() => undefined)
      throw err
    }
  }
  return { ...baseRes, ok: true, releaseTag: actualReleaseTag, releaseDir: actualReleaseDir, stagedBinary: path.join(actualReleaseDir, "coord"), launchctlReloaded, reloadedLabels }
}
