import crypto from "node:crypto"
import { existsSync } from "node:fs"
import { chmod, lstat, mkdir, readFile, readlink, rename, rm, stat, symlink, unlink, writeFile } from "node:fs/promises"
import os from "node:os"
import path from "node:path"

export const V2_TICK_LABEL = "dev.coordinator.v2.tick"
export const ACP_SUPERVISOR_LABEL = "dev.coordinator.acp-supervisor"
export const M1_HEALTH_LABEL = "dev.coordinator.m1-health"
export type LaunchdLabel = typeof V2_TICK_LABEL | typeof ACP_SUPERVISOR_LABEL

export const DEFAULT_V2_TICK_INTERVAL = 60
export const RECEIPT_FILENAME = "coordinator-installation.json"

export interface ExecOutput {
  readonly code: number
  readonly stdout: string
  readonly stderr: string
}

export type RunCmdFn = (argv: ReadonlyArray<string>) => Promise<ExecOutput>

export interface RenderLaunchdPlistOptions {
  readonly label: LaunchdLabel
  readonly home: string
  readonly intervalSeconds?: number
}

export interface InstallCoordinatorOptions {
  readonly checkout: string
  readonly home: string
  readonly dryRun?: boolean
  readonly verifyOnly?: boolean
  readonly intervalSeconds?: number
  readonly now?: number
  readonly reloadLaunchd?: boolean
  readonly runCmd?: RunCmdFn
}

export interface PlistTarget {
  readonly label: LaunchdLabel
  readonly path: string
  readonly content: string
}

export interface InstallCoordinatorResult {
  readonly ok: boolean
  readonly dryRun: boolean
  readonly verifyOnly: boolean
  readonly verified?: boolean
  readonly issues?: ReadonlyArray<string>
  readonly releaseTag: string
  readonly sourceBinary: string
  readonly releaseDir: string
  readonly stagedBinary: string
  readonly currentLink: string
  readonly binLink: string
  readonly m1HealthLink?: string
  readonly receiptPath: string
  readonly plists: ReadonlyArray<string>
  readonly launchctlReloaded: boolean
  readonly reloadedLabels: ReadonlyArray<string>
  readonly wouldWrite?: ReadonlyArray<string>
  readonly error?: string
}

const escapeXml = (s: string): string =>
  s
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&apos;")

const defaultRunCmd: RunCmdFn = async (argv) => {
  const proc = Bun.spawn([...argv], { stdout: "pipe", stderr: "pipe", stdin: "ignore" })
  const [stdout, stderr, code] = await Promise.all([
    new Response(proc.stdout).text(),
    new Response(proc.stderr).text(),
    proc.exited
  ])
  return { code, stdout, stderr }
}

/** Render a launchd XML plist for `dev.coordinator.v2.tick` or `dev.coordinator.acp-supervisor`. */
export function renderLaunchdPlist(opts: RenderLaunchdPlistOptions): string {
  const home = path.resolve(opts.home)
  const coordBin = escapeXml(path.join(home, ".local", "bin", "coord"))
  const homeEsc = escapeXml(home)
  const pathEnv = escapeXml(`${path.join(home, ".local", "bin")}:${path.join(home, ".bun", "bin")}:/opt/homebrew/bin:/usr/bin:/bin`)

  if (opts.label === V2_TICK_LABEL) {
    const interval = opts.intervalSeconds ?? DEFAULT_V2_TICK_INTERVAL
    if (!Number.isInteger(interval) || interval < 10) {
      throw new Error(`Invalid tick intervalSeconds: ${interval}`)
    }
    const logPath = escapeXml(path.join(home, "Library", "Logs", "coordinator", "v2-tick.log"))
    return [
      '<?xml version="1.0" encoding="UTF-8"?>',
      '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">',
      '<plist version="1.0">',
      "<dict>",
      "  <key>Label</key>",
      `  <string>${V2_TICK_LABEL}</string>`,
      "  <key>ProgramArguments</key>",
      "  <array>",
      `    <string>${coordBin}</string>`,
      "    <string>tick</string>",
      "  </array>",
      "  <key>StartInterval</key>",
      `  <integer>${interval}</integer>`,
      "  <key>RunAtLoad</key>",
      "  <true/>",
      "  <key>EnvironmentVariables</key>",
      "  <dict>",
      "    <key>HOME</key>",
      `    <string>${homeEsc}</string>`,
      "    <key>PATH</key>",
      `    <string>${pathEnv}</string>`,
      "  </dict>",
      "  <key>StandardOutPath</key>",
      `  <string>${logPath}</string>`,
      "  <key>StandardErrorPath</key>",
      `  <string>${logPath}</string>`,
      "</dict>",
      "</plist>",
      ""
    ].join("\n")
  }

  const logPath = escapeXml(path.join(home, "Library", "Logs", "coordinator", "acp-supervisor.log"))
  return [
    '<?xml version="1.0" encoding="UTF-8"?>',
    '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">',
    '<plist version="1.0">',
    "<dict>",
    "  <key>Label</key>",
    `  <string>${ACP_SUPERVISOR_LABEL}</string>`,
    "  <key>ProgramArguments</key>",
    "  <array>",
    `    <string>${coordBin}</string>`,
    "    <string>acp-serve</string>",
    "  </array>",
    "  <key>KeepAlive</key>",
    "  <true/>",
    "  <key>RunAtLoad</key>",
    "  <true/>",
    "  <key>EnvironmentVariables</key>",
    "  <dict>",
    "    <key>HOME</key>",
    `    <string>${homeEsc}</string>`,
    "    <key>PATH</key>",
    `    <string>${pathEnv}</string>`,
    "  </dict>",
    "  <key>StandardOutPath</key>",
    `  <string>${logPath}</string>`,
    "  <key>StandardErrorPath</key>",
    `  <string>${logPath}</string>`,
    "</dict>",
    "</plist>",
    ""
  ].join("\n")
}

export function shouldReloadLaunchd(home: string, dryRun: boolean, verifyOnly: boolean): boolean {
  if (dryRun || verifyOnly) return false
  const resolvedHome = path.resolve(home)
  const realHome = path.resolve(os.homedir())
  if (resolvedHome !== realHome) return false
  if (resolvedHome.startsWith("/tmp/") || resolvedHome === "/tmp" || resolvedHome.startsWith("/private/tmp/")) {
    return false
  }
  return true
}

const formatTimestamp = (epochSeconds: number): string => {
  const d = new Date(epochSeconds * 1000)
  const pad = (n: number): string => String(n).padStart(2, "0")
  return (
    `${d.getUTCFullYear()}${pad(d.getUTCMonth() + 1)}${pad(d.getUTCDate())}-` +
    `${pad(d.getUTCHours())}${pad(d.getUTCMinutes())}${pad(d.getUTCSeconds())}`
  )
}

const resolveCheckoutSha = (checkout: string, binaryBytes: Buffer): string => {
  try {
    const res = Bun.spawnSync(["git", "-C", checkout, "rev-parse", "--short=12", "HEAD"], {
      stdout: "pipe",
      stderr: "pipe"
    })
    if (res.exitCode === 0) {
      const sha = new TextDecoder().decode(res.stdout).trim()
      if (/^[0-9a-fA-F]{7,40}$/.test(sha)) return sha.toLowerCase()
    }
  } catch {
    /* fallback to binary digest */
  }
  return crypto.createHash("sha256").update(binaryBytes).digest("hex").slice(0, 12)
}

const atomicWriteFile = async (target: string, data: string | Uint8Array, mode: number): Promise<void> => {
  const dir = path.dirname(target)
  await mkdir(dir, { recursive: true })
  const tmp = path.join(dir, `.coord-tmp-${crypto.randomUUID().slice(0, 12)}`)
  try {
    await writeFile(tmp, data)
    await chmod(tmp, mode)
    await rename(tmp, target)
  } catch (err) {
    await unlink(tmp).catch(() => undefined)
    throw err
  }
}

const atomicSymlink = async (target: string, dest: string): Promise<void> => {
  const dir = path.dirname(target)
  await mkdir(dir, { recursive: true })
  const tmp = path.join(dir, `.coord-link-${crypto.randomUUID().slice(0, 12)}`)
  try {
    await symlink(dest, tmp)
    await rename(tmp, target)
  } catch (err) {
    await unlink(tmp).catch(() => undefined)
    throw err
  }
}

const HEX64_RE = /^[0-9a-f]{64}$/

const verifyInstallation = async (
  _home: string,
  expectedPlists: ReadonlyArray<PlistTarget>,
  currentLink: string,
  binLink: string,
  receiptPath: string,
  opts?: {
    readonly checkLaunchd?: boolean
    readonly runCmd?: RunCmdFn
    readonly m1HealthSource?: string | null
    readonly m1HealthLink?: string
    readonly m1HealthPlistPath?: string
  }
): Promise<{ readonly verified: boolean; readonly issues: Array<string> }> => {
  const issues: Array<string> = []

  let actualBinarySha256: string | null = null
  const curStat = await lstat(currentLink).catch(() => null)
  if (!curStat?.isSymbolicLink()) {
    issues.push(`missing current symlink: ${currentLink}`)
  } else {
    const raw = await readlink(currentLink).catch(() => "")
    const resolvedCurrent = path.resolve(path.dirname(currentLink), raw)
    const coordPath = path.join(resolvedCurrent, "coord")
    if (!existsSync(coordPath)) {
      issues.push(`current release missing coord binary: ${resolvedCurrent}`)
    } else {
      const bytes = await readFile(coordPath).catch(() => null)
      if (bytes === null) {
        issues.push(`unreadable coord binary: ${coordPath}`)
      } else {
        actualBinarySha256 = crypto.createHash("sha256").update(bytes).digest("hex")
      }
    }
  }

  const binStat = await lstat(binLink).catch(() => null)
  if (!binStat?.isSymbolicLink()) {
    issues.push(`missing bin symlink: ${binLink}`)
  } else {
    const raw = await readlink(binLink).catch(() => "")
    if (raw !== "../lib/coordinator/current/coord") {
      issues.push(`unexpected bin symlink target ${raw}`)
    } else if (!existsSync(binLink)) {
      issues.push(`dangling bin symlink: ${binLink}`)
    }
  }

  const m1HealthLink = opts?.m1HealthLink
  const m1HealthSource = opts?.m1HealthSource ?? null
  const m1HealthPlistExists = Boolean(opts?.m1HealthPlistPath && existsSync(opts.m1HealthPlistPath))
  if (m1HealthLink) {
    const m1Stat = await lstat(m1HealthLink).catch(() => null)
    if (m1HealthSource !== null) {
      if (!m1Stat?.isSymbolicLink()) {
        issues.push(`missing emit-m1-health symlink: ${m1HealthLink}`)
      } else {
        const raw = await readlink(m1HealthLink).catch(() => "")
        const resolved = path.resolve(path.dirname(m1HealthLink), raw)
        if (resolved !== path.resolve(m1HealthSource)) {
          issues.push(`unexpected emit-m1-health symlink target ${raw}`)
        } else if (!existsSync(m1HealthLink)) {
          issues.push(`dangling emit-m1-health symlink: ${m1HealthLink}`)
        }
      }
    } else if (m1Stat?.isSymbolicLink() && !existsSync(m1HealthLink)) {
      issues.push(`dangling emit-m1-health symlink: ${m1HealthLink}`)
    } else if (m1HealthPlistExists && !existsSync(m1HealthLink)) {
      issues.push(`missing emit-m1-health target for ${M1_HEALTH_LABEL}: ${m1HealthLink}`)
    }
  }

  for (const pl of expectedPlists) {
    const actual = await readFile(pl.path, "utf8").catch(() => null)
    if (actual === null) {
      issues.push(`missing plist: ${pl.path}`)
    } else if (actual !== pl.content) {
      issues.push(`plist drift: ${pl.path}`)
    }
  }

  const receiptRaw = await readFile(receiptPath, "utf8").catch(() => null)
  if (receiptRaw === null) {
    issues.push(`missing receipt: ${receiptPath}`)
  } else {
    try {
      const parsed = JSON.parse(receiptRaw) as Record<string, unknown>
      if (parsed.harness !== "v2" || parsed.native !== true) {
        issues.push(`invalid receipt metadata in ${receiptPath}`)
      }
      const receiptSha = parsed.binary_sha256
      if (typeof receiptSha !== "string" || !HEX64_RE.test(receiptSha)) {
        issues.push(`missing or invalid binary_sha256 in ${receiptPath}`)
      } else if (actualBinarySha256 !== null && receiptSha !== actualBinarySha256) {
        issues.push(`binary_sha256 mismatch: receipt=${receiptSha} actual=${actualBinarySha256}`)
      }
    } catch {
      issues.push(`malformed JSON receipt: ${receiptPath}`)
    }
  }

  if (opts?.checkLaunchd) {
    const runCmd = opts.runCmd ?? defaultRunCmd
    const uid = typeof process.getuid === "function" ? process.getuid() : 501
    for (const pl of expectedPlists) {
      const target = `gui/${uid}/${pl.label}`
      const res = await runCmd(["launchctl", "print", target])
      if (res.code !== 0) {
        issues.push(`launchd job not loaded: ${target} (exit ${res.code})`)
      }
    }
    if (m1HealthPlistExists) {
      const target = `gui/${uid}/${M1_HEALTH_LABEL}`
      const res = await runCmd(["launchctl", "print", target])
      if (res.code !== 0) {
        issues.push(`launchd job not loaded: ${target} (exit ${res.code})`)
      }
    }
  }

  return { verified: issues.length === 0, issues }
}

const sleepMs = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms))

export async function waitForLaunchdRelease(
  target: string,
  runCmd: RunCmdFn,
  opts?: { readonly timeoutMs?: number; readonly pollMs?: number }
): Promise<boolean> {
  const timeoutMs = opts?.timeoutMs ?? 15_000
  const pollMs = Math.max(1, opts?.pollMs ?? 200)
  const deadline = Date.now() + timeoutMs
  while (true) {
    const res = await runCmd(["launchctl", "print", target])
    if (res.code !== 0) return true
    if (Date.now() >= deadline) return false
    await sleepMs(pollMs)
  }
}

export async function reloadLaunchdJob(
  label: string,
  plistPath: string,
  uid: number,
  runCmd: RunCmdFn,
  opts?: { readonly timeoutMs?: number; readonly pollMs?: number; readonly retryDelayMs?: number }
): Promise<void> {
  const target = `gui/${uid}/${label}`
  const domain = `gui/${uid}`
  await runCmd(["launchctl", "bootout", target])
  const released = await waitForLaunchdRelease(target, runCmd, opts)
  if (!released) {
    throw new Error(`launchctl bootout ${label} did not release within timeout`)
  }
  let res = await runCmd(["launchctl", "bootstrap", domain, plistPath])
  const errText = (res.stderr || res.stdout).trim()
  if (res.code !== 0 && (res.code === 5 || errText.toLowerCase().includes("already in progress"))) {
    await sleepMs(opts?.retryDelayMs ?? 500)
    const retryReleased = await waitForLaunchdRelease(target, runCmd, { timeoutMs: 2_000, pollMs: opts?.pollMs ?? 200 })
    if (!retryReleased) {
      throw new Error(`launchctl bootout ${label} did not release within timeout`)
    }
    res = await runCmd(["launchctl", "bootstrap", domain, plistPath])
  }
  if (res.code !== 0) {
    throw new Error(`launchctl bootstrap ${label} failed (${res.code}): ${(res.stderr || res.stdout).trim()}`)
  }
}

/** Atomically stage compiled `coord`, update symlinks, render launchd plists, and write receipt. */
export async function installCoordinator(opts: InstallCoordinatorOptions): Promise<InstallCoordinatorResult> {
  const checkout = path.resolve(opts.checkout)
  const home = path.resolve(opts.home)
  const dryRun = Boolean(opts.dryRun)
  const verifyOnly = Boolean(opts.verifyOnly)
  const nowSec = opts.now ?? Math.floor(Date.now() / 1000)

  const sourceBinary = path.join(checkout, "coordinator", "core-ts", "dist", "coord")
  const libDir = path.join(home, ".local", "lib", "coordinator")
  const releasesDir = path.join(libDir, "releases")
  const currentLink = path.join(libDir, "current")
  const binLink = path.join(home, ".local", "bin", "coord")
  const m1HealthSource = path.join(checkout, "scripts", "emit_m1_health.py")
  const m1HealthLink = path.join(home, ".local", "bin", "emit-m1-health")
  const hasM1HealthScript = (await stat(m1HealthSource).catch(() => null))?.isFile() ?? false
  const launchAgentsDir = path.join(home, "Library", "LaunchAgents")
  const m1HealthPlistPath = path.join(launchAgentsDir, `${M1_HEALTH_LABEL}.plist`)
  const logsDir = path.join(home, "Library", "Logs", "coordinator")
  const receiptPath = path.join(home, ".local", "state", "mac-ops", RECEIPT_FILENAME)

  const plists: ReadonlyArray<PlistTarget> = [
    {
      label: V2_TICK_LABEL,
      path: path.join(launchAgentsDir, `${V2_TICK_LABEL}.plist`),
      content: renderLaunchdPlist({ label: V2_TICK_LABEL, home, intervalSeconds: opts.intervalSeconds })
    },
    {
      label: ACP_SUPERVISOR_LABEL,
      path: path.join(launchAgentsDir, `${ACP_SUPERVISOR_LABEL}.plist`),
      content: renderLaunchdPlist({ label: ACP_SUPERVISOR_LABEL, home })
    }
  ]

  if (verifyOnly) {
    const checkLaunchd = shouldReloadLaunchd(home, false, false) || Boolean(opts.runCmd)
    const v = await verifyInstallation(home, plists, currentLink, binLink, receiptPath, {
      checkLaunchd,
      runCmd: opts.runCmd,
      m1HealthSource: hasM1HealthScript ? m1HealthSource : null,
      m1HealthLink,
      m1HealthPlistPath
    })
    return {
      ok: v.verified,
      dryRun: false,
      verifyOnly: true,
      verified: v.verified,
      issues: v.issues,
      releaseTag: "",
      sourceBinary,
      releaseDir: "",
      stagedBinary: "",
      currentLink,
      binLink,
      ...(hasM1HealthScript ? { m1HealthLink } : {}),
      receiptPath,
      plists: plists.map((p) => p.path),
      launchctlReloaded: false,
      reloadedLabels: []
    }
  }

  const srcStat = await stat(sourceBinary).catch(() => null)
  if (!srcStat || !srcStat.isFile()) {
    return {
      ok: false,
      dryRun,
      verifyOnly: false,
      releaseTag: "",
      sourceBinary,
      releaseDir: "",
      stagedBinary: "",
      currentLink,
      binLink,
      receiptPath,
      plists: plists.map((p) => p.path),
      launchctlReloaded: false,
      reloadedLabels: [],
      error: `Missing compiled coordinator binary: ${sourceBinary}`
    }
  }

  const binaryBytes = await readFile(sourceBinary)
  const sha = resolveCheckoutSha(checkout, binaryBytes)
  const binarySha256 = crypto.createHash("sha256").update(binaryBytes).digest("hex")
  const releaseTag = `${formatTimestamp(nowSec)}-${sha}`
  const releaseDir = path.join(releasesDir, releaseTag)
  const stagedBinary = path.join(releaseDir, "coord")

  if (dryRun) {
    return {
      ok: true,
      dryRun: true,
      verifyOnly: false,
      releaseTag,
      sourceBinary,
      releaseDir,
      stagedBinary,
      currentLink,
      binLink,
      ...(hasM1HealthScript ? { m1HealthLink } : {}),
      receiptPath,
      plists: plists.map((p) => p.path),
      launchctlReloaded: false,
      reloadedLabels: [],
      wouldWrite: [
        stagedBinary,
        currentLink,
        binLink,
        ...(hasM1HealthScript ? [m1HealthLink] : []),
        ...plists.map((p) => p.path),
        receiptPath
      ]
    }
  }

  await mkdir(releasesDir, { recursive: true })
  await mkdir(logsDir, { recursive: true })

  const prevCurrentStat = await lstat(currentLink).catch(() => null)
  const prevCurrentTarget = prevCurrentStat?.isSymbolicLink()
    ? await readlink(currentLink).catch(() => null)
    : null
  const prevM1HealthStat = await lstat(m1HealthLink).catch(() => null)
  const prevM1HealthTarget = prevM1HealthStat?.isSymbolicLink()
    ? await readlink(m1HealthLink).catch(() => null)
    : null
  const prevReceiptStat = await lstat(receiptPath).catch(() => null)
  const prevReceiptRaw = prevReceiptStat?.isFile()
    ? await readFile(receiptPath).catch(() => null)
    : null

  const stageDir = path.join(releasesDir, `.stage-${crypto.randomUUID().slice(0, 12)}`)
  await mkdir(stageDir, { recursive: true })
  try {
    await atomicWriteFile(path.join(stageDir, "coord"), binaryBytes, 0o755)
    if (existsSync(releaseDir)) {
      const uniqueReleaseDir = path.join(releasesDir, `${releaseTag}-${crypto.randomUUID().slice(0, 6)}`)
      await rename(stageDir, uniqueReleaseDir)
      await atomicSymlink(currentLink, `releases/${path.basename(uniqueReleaseDir)}`)
    } else {
      await rename(stageDir, releaseDir)
      await atomicSymlink(currentLink, `releases/${releaseTag}`)
    }
  } catch (err) {
    await rm(stageDir, { recursive: true, force: true }).catch(() => undefined)
    throw err
  }

  await atomicSymlink(binLink, "../lib/coordinator/current/coord")
  if (hasM1HealthScript) {
    await atomicSymlink(m1HealthLink, m1HealthSource)
  }

  for (const pl of plists) {
    await atomicWriteFile(pl.path, pl.content, 0o644)
  }

  const actualReleaseDir = path.resolve(path.dirname(currentLink), await readlink(currentLink))
  const actualReleaseTag = path.basename(actualReleaseDir)
  const receipt = {
    harness: "v2",
    native: true,
    v2_job: V2_TICK_LABEL,
    acp_job: ACP_SUPERVISOR_LABEL,
    jobs: plists.map((p) => p.label),
    release: actualReleaseTag,
    release_dir: actualReleaseDir,
    staged_binary: path.join(actualReleaseDir, "coord"),
    bin_link: binLink,
    ...(hasM1HealthScript ? { m1_health_link: m1HealthLink } : {}),
    checkout,
    source_sha: sha,
    binary_sha256: binarySha256,
    installed_at: nowSec,
    plists: plists.map((p) => p.path)
  }
  await atomicWriteFile(receiptPath, `${JSON.stringify(receipt, null, 2)}\n`, 0o600)

  const reloadedLabels: Array<string> = []
  let launchctlReloaded = false
  const doReload = !dryRun && !verifyOnly && (opts.reloadLaunchd ?? shouldReloadLaunchd(home, dryRun, verifyOnly))
  if (doReload) {
    const runCmd = opts.runCmd ?? defaultRunCmd
    const uid = typeof process.getuid === "function" ? process.getuid() : 501
    try {
      for (const pl of plists) {
        await reloadLaunchdJob(pl.label, pl.path, uid, runCmd)
        reloadedLabels.push(pl.label)
      }
      if (existsSync(m1HealthPlistPath)) {
        await reloadLaunchdJob(M1_HEALTH_LABEL, m1HealthPlistPath, uid, runCmd)
        reloadedLabels.push(M1_HEALTH_LABEL)
      }
      launchctlReloaded = true
    } catch (err) {
      if (prevCurrentTarget !== null) {
        await atomicSymlink(currentLink, prevCurrentTarget).catch(() => undefined)
      } else {
        await unlink(currentLink).catch(() => undefined)
      }
      if (hasM1HealthScript) {
        if (prevM1HealthTarget !== null) {
          await atomicSymlink(m1HealthLink, prevM1HealthTarget).catch(() => undefined)
        } else if (!prevM1HealthStat) {
          await unlink(m1HealthLink).catch(() => undefined)
        }
      }
      if (prevReceiptRaw !== null) {
        await atomicWriteFile(receiptPath, prevReceiptRaw, 0o600).catch(() => undefined)
      } else {
        await unlink(receiptPath).catch(() => undefined)
      }
      throw err
    }
  }

  return {
    ok: true,
    dryRun: false,
    verifyOnly: false,
    releaseTag: actualReleaseTag,
    sourceBinary,
    releaseDir: actualReleaseDir,
    stagedBinary: path.join(actualReleaseDir, "coord"),
    currentLink,
    binLink,
    ...(hasM1HealthScript ? { m1HealthLink } : {}),
    receiptPath,
    plists: plists.map((p) => p.path),
    launchctlReloaded,
    reloadedLabels
  }
}
