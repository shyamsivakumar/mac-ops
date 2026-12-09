import { existsSync } from "node:fs"
import { mkdir, readdir, readFile, unlink, writeFile } from "node:fs/promises"
import os from "node:os"
import path from "node:path"
import crypto from "node:crypto"
import { asFinite, asPosInt, isRecord, round3 } from "./util"

export const DEFAULT_MAX_SLOTS = 4
export const DEFAULT_MAX_LOAD_PER_CORE = 2.0
export const HEAVY_JOBS_DIR = "heavy-jobs"
export const LAPTOP_IOS_SWITCH = "laptop-ios-ok"

export interface VmStatSummary {
  readonly pageSize: number
  readonly freePages: number
  readonly inactivePages: number
  readonly speculativePages: number
  readonly availableBytes: number
}

export interface HostTelemetry {
  readonly load1: number
  readonly load5: number
  readonly load15: number
  readonly cpuCount: number
  readonly loadPerCore: number
  readonly totalMemBytes: number
  readonly freeMemBytes: number
  readonly usedMemPct: number
  readonly vmStat: VmStatSummary | null
}

export interface HostTelemetryOptions {
  readonly includeVmStat?: boolean
  readonly vmStatOutput?: string | null
  readonly loadavgFn?: () => ReadonlyArray<number>
  readonly cpusFn?: () => ReadonlyArray<unknown>
  readonly totalmemFn?: () => number
  readonly freememFn?: () => number
}

export interface IosGuardOptions {
  readonly chip?: string
  readonly stateDir?: string
}

export interface IosGuardResult {
  readonly allowed: boolean
  readonly isIos: boolean
  readonly overrideActive: boolean
  readonly chip: string
  readonly switchPath: string
  readonly reason: string
}

export interface AdmitHeavySlotOptions {
  readonly stateDir?: string
  readonly taskId: string
  readonly pid?: number
  readonly maxSlots?: number
  readonly maxLoadPerCore?: number
  readonly telemetry?: HostTelemetry
  readonly isPidAliveFn?: (pid: number) => boolean
}

export interface AdmitHeavySlotResult {
  readonly admitted: boolean
  readonly reason: string
  readonly slotPath?: string
  readonly cleanedStale: number
  readonly activeSlots: number
  readonly maxSlots: number
  readonly loadPerCore: number
}

export interface HeavySlotRecord {
  readonly taskId: string
  readonly pid: number
  readonly startedAt: number
  readonly file: string
}

export interface HeavyStatusResult {
  readonly stateDir: string
  readonly telemetry: HostTelemetry
  readonly activeSlots: number
  readonly maxSlots: number
  readonly maxLoadPerCore: number
  readonly cleanedStale: number
  readonly slots: ReadonlyArray<HeavySlotRecord>
  readonly iosOverrideActive: boolean
}

export type SpawnChildFn = (
  argv: ReadonlyArray<string>,
  opts: { readonly cwd?: string; readonly env?: Record<string, string | undefined> }
) => Promise<number>

export interface RunHeavyCommandOptions {
  readonly stateDir?: string
  readonly taskId?: string
  readonly maxSlots?: number
  readonly maxLoadPerCore?: number
  readonly chip?: string
  readonly telemetry?: HostTelemetry
  readonly cwd?: string
  readonly env?: Record<string, string | undefined>
  readonly isPidAliveFn?: (pid: number) => boolean
  readonly spawnFn?: SpawnChildFn
}

export interface RunHeavyCommandResult {
  readonly exitCode: number
  readonly admitted: boolean
  readonly reason: string
  readonly slotPath?: string
  readonly guard: IosGuardResult
}

export const defaultStateDir = (home = os.homedir()): string =>
  path.join(home, ".local", "state", "mac-ops")

/** Parse macOS `vm_stat` stdout into page size and available (free + inactive + speculative) bytes. */
export function parseVmStat(output: string): VmStatSummary | null {
  const pageMatch = /page size of\s+(\d+)\s+bytes/.exec(output)
  if (!pageMatch?.[1]) return null
  const pageSize = Number.parseInt(pageMatch[1], 10)
  if (!Number.isFinite(pageSize) || pageSize <= 0) return null
  const readPages = (name: string): number | null => {
    const m = new RegExp(`^Pages ${name}:\\s*([0-9,]+)\\.?\\s*$`, "m").exec(output)
    if (!m?.[1]) return null
    const val = Number.parseInt(m[1].replace(/,/g, ""), 10)
    return Number.isFinite(val) && val >= 0 ? val : null
  }
  const freePages = readPages("free")
  const inactivePages = readPages("inactive")
  const speculativePages = readPages("speculative")
  if (freePages === null || inactivePages === null || speculativePages === null) return null
  return {
    pageSize,
    freePages,
    inactivePages,
    speculativePages,
    availableBytes: (freePages + inactivePages + speculativePages) * pageSize
  }
}

/** Collect host CPU load, core count, memory usage, and optional vm_stat metrics. */
export function getHostTelemetry(opts?: HostTelemetryOptions): HostTelemetry {
  const loads = (opts?.loadavgFn ?? os.loadavg)()
  const load1 = asFinite(loads[0]) ?? 0
  const load5 = asFinite(loads[1]) ?? 0
  const load15 = asFinite(loads[2]) ?? 0
  const cpuCount = Math.max(1, (opts?.cpusFn ?? os.cpus)().length || 1)
  const totalMemBytes = Math.max(1, (opts?.totalmemFn ?? os.totalmem)() || 1)
  const freeMemBytes = Math.max(0, (opts?.freememFn ?? os.freemem)() || 0)
  const usedMemPct = round3(((totalMemBytes - freeMemBytes) / totalMemBytes) * 100)

  let vmStat: VmStatSummary | null = null
  if (opts?.vmStatOutput !== undefined) {
    vmStat = opts.vmStatOutput ? parseVmStat(opts.vmStatOutput) : null
  } else if (opts?.includeVmStat) {
    try {
      const res = Bun.spawnSync(["/usr/bin/vm_stat"], { stdout: "pipe", stderr: "pipe" })
      if (res.exitCode === 0) {
        vmStat = parseVmStat(new TextDecoder().decode(res.stdout))
      }
    } catch {
      vmStat = null
    }
  }

  return {
    load1: round3(load1),
    load5: round3(load5),
    load15: round3(load15),
    cpuCount,
    loadPerCore: round3(load1 / cpuCount),
    totalMemBytes,
    freeMemBytes,
    usedMemPct,
    vmStat
  }
}

/** Strip launcher wrappers (`env`, `timeout`, `nice`, `caffeinate`, `VAR=...`) to inspect the inner command. */
export function unwrapCommand(argv: ReadonlyArray<string>): Array<string> {
  let rest = [...argv]
  while (rest.length > 0) {
    const first = rest[0]!
    const head = path.basename(first)
    if (head === "env") {
      rest = rest.slice(1)
      while (rest.length > 0 && (rest[0]!.startsWith("-") || (rest[0]!.includes("=") && !rest[0]!.startsWith("=")))) {
        rest = (rest[0] === "-u" || rest[0] === "-C" || rest[0] === "-S") && rest.length > 1 ? rest.slice(2) : rest.slice(1)
      }
    } else if (/^[A-Za-z_][A-Za-z0-9_]*=.*/.test(first)) {
      rest = rest.slice(1)
    } else if (head === "timeout" || head === "gtimeout") {
      rest = rest.slice(1)
      while (rest.length > 0 && rest[0]!.startsWith("-")) {
        rest = (rest[0] === "-s" || rest[0] === "-k" || rest[0] === "--signal" || rest[0] === "--kill-after") && rest.length > 1
          ? rest.slice(2)
          : rest.slice(1)
      }
      rest = rest.slice(1)
    } else if (head === "nice" || head === "caffeinate" || head === "command" || head === "exec" || head === "time" || head === "nohup" || head === "stdbuf") {
      rest = rest.slice(1)
      while (rest.length > 0 && rest[0]!.startsWith("-")) {
        rest = (rest[0] === "-n" || rest[0] === "-w" || rest[0] === "-t") && rest.length > 1 ? rest.slice(2) : rest.slice(1)
      }
    } else {
      break
    }
  }
  return rest
}

const detectChip = (): string => {
  try {
    const res = Bun.spawnSync(["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"], {
      stdout: "pipe",
      stderr: "pipe"
    })
    if (res.exitCode === 0) {
      const out = new TextDecoder().decode(res.stdout).trim()
      if (out) return out
    }
  } catch {
    /* ignore and fall back */
  }
  return os.cpus()[0]?.model?.trim() ?? ""
}

const isIosBuildCommand = (argv: ReadonlyArray<string>): boolean => {
  let inner = unwrapCommand(argv)
  if (inner.length === 0) return false

  if (path.basename(inner[0]!) === "xcrun") {
    inner = inner.slice(1)
    const twoArgFlags = new Set(["--sdk", "--toolchain"])
    const oneArgFlags = new Set(["-v", "--verbose", "-l", "--log", "-r", "--run", "-n", "--no-cache", "-k", "--kill-cache"])
    while (inner.length > 0) {
      const cur = inner[0]!
      if (twoArgFlags.has(cur) && inner.length > 1) inner = inner.slice(2)
      else if (oneArgFlags.has(cur)) inner = inner.slice(1)
      else break
    }
  }
  if (inner.length === 0) return false

  const tool = path.basename(inner[0]!)
  const joined = [tool, ...inner.slice(1)].join(" ")

  if (tool === "simctl") return true
  if (tool === "xcodebuild") {
    if (/-sdk\s+macosx\b/i.test(joined) && !/simulator/i.test(joined)) return false
    return true
  }
  if (tool === "detox" || tool === "maestro") return true
  if (/(?:^|\s)expo\s+run:ios\b/.test(joined)) return true
  if (/(?:^|\s)(?:npx|bunx|pnpm|yarn)\s+(?:exec\s+)?(?:detox|maestro)\b/.test(joined)) return true
  return false
}

/** Reject iOS simulator/xcodebuild commands on non-M1 hosts unless `<stateDir>/laptop-ios-ok` exists. */
export function checkIosLaptopGuard(
  argv: ReadonlyArray<string>,
  stateDir?: string,
  opts?: Omit<IosGuardOptions, "stateDir">
): IosGuardResult {
  const resolvedStateDir = path.resolve(stateDir ?? defaultStateDir())
  const switchPath = path.join(resolvedStateDir, LAPTOP_IOS_SWITCH)
  const chip = (opts?.chip ?? detectChip()).trim()
  const isIos = isIosBuildCommand(argv)

  if (!isIos) {
    return {
      allowed: true,
      isIos: false,
      overrideActive: false,
      chip,
      switchPath,
      reason: "not_ios_command"
    }
  }

  if (/^Apple M1(?: (?:Pro|Max|Ultra))?$/.test(chip)) {
    return {
      allowed: true,
      isIos: true,
      overrideActive: false,
      chip,
      switchPath,
      reason: "m1_host"
    }
  }

  const overrideActive = existsSync(switchPath)
  if (overrideActive) {
    return {
      allowed: true,
      isIos: true,
      overrideActive: true,
      chip,
      switchPath,
      reason: "laptop_ios_ok"
    }
  }

  return {
    allowed: false,
    isIos: true,
    overrideActive: false,
    chip,
    switchPath,
    reason: `iOS builds run on the M1 (create ${switchPath} to override on ${chip || "laptop"})`
  }
}

export const isPidAlive = (pid: number): boolean => {
  if (!Number.isInteger(pid) || pid <= 0) return false
  try {
    process.kill(pid, 0)
    return true
  } catch (err) {
    const code = (err as NodeJS.ErrnoException).code
    return code === "EPERM"
  }
}

const sanitizeTaskId = (taskId: string): string => {
  const cleaned = taskId.replace(/[^A-Za-z0-9._-]+/g, "_").replace(/^_+|_+$/g, "")
  return (cleaned || "task").slice(0, 64)
}

const scanAndCleanSlots = async (
  jobsDir: string,
  aliveCheck: (pid: number) => boolean
): Promise<{ readonly live: Array<HeavySlotRecord>; readonly cleanedStale: number }> => {
  await mkdir(jobsDir, { recursive: true })
  const entries = await readdir(jobsDir).catch(() => [] as Array<string>)
  const live: Array<HeavySlotRecord> = []
  let cleanedStale = 0

  for (const name of entries) {
    if (!name.endsWith(".json")) continue
    const full = path.join(jobsDir, name)
    let raw: unknown
    try {
      raw = JSON.parse(await readFile(full, "utf8"))
    } catch {
      await unlink(full).catch(() => undefined)
      cleanedStale += 1
      continue
    }
    const pid = isRecord(raw) ? asPosInt(raw.pid) : null
    const taskId = isRecord(raw) && typeof raw.taskId === "string" && raw.taskId ? raw.taskId : "unknown"
    const startedAt = isRecord(raw) ? (asFinite(raw.startedAt) ?? 0) : 0
    if (pid === null || !aliveCheck(pid)) {
      await unlink(full).catch(() => undefined)
      cleanedStale += 1
      continue
    }
    live.push({ taskId, pid, startedAt, file: full })
  }

  return { live, cleanedStale }
}

/** Admit a bounded heavy execution slot after cleaning dead-PID locks and checking host load. */
export async function admitHeavySlot(opts: AdmitHeavySlotOptions): Promise<AdmitHeavySlotResult> {
  const stateDir = path.resolve(opts.stateDir ?? defaultStateDir())
  const jobsDir = path.join(stateDir, HEAVY_JOBS_DIR)
  const maxSlots = Math.max(1, opts.maxSlots ?? DEFAULT_MAX_SLOTS)
  const maxLoadPerCore = opts.maxLoadPerCore ?? DEFAULT_MAX_LOAD_PER_CORE
  const aliveCheck = opts.isPidAliveFn ?? isPidAlive
  const pid = opts.pid ?? process.pid

  const { live, cleanedStale } = await scanAndCleanSlots(jobsDir, aliveCheck)
  const telemetry = opts.telemetry ?? getHostTelemetry()

  if (live.length >= maxSlots) {
    return {
      admitted: false,
      reason: `max_slots_reached (${live.length}/${maxSlots})`,
      cleanedStale,
      activeSlots: live.length,
      maxSlots,
      loadPerCore: telemetry.loadPerCore
    }
  }

  if (telemetry.loadPerCore > maxLoadPerCore) {
    return {
      admitted: false,
      reason: `load_above_limit (${telemetry.loadPerCore} > ${maxLoadPerCore})`,
      cleanedStale,
      activeSlots: live.length,
      maxSlots,
      loadPerCore: telemetry.loadPerCore
    }
  }

  const slotName = `slot-${sanitizeTaskId(opts.taskId)}-${pid}-${crypto.randomUUID().slice(0, 8)}.json`
  const slotPath = path.join(jobsDir, slotName)
  const payload = {
    taskId: opts.taskId,
    pid,
    startedAt: Date.now()
  }
  await writeFile(slotPath, `${JSON.stringify(payload, null, 2)}\n`, { encoding: "utf8", flag: "wx" })

  return {
    admitted: true,
    reason: "admitted",
    slotPath,
    cleanedStale,
    activeSlots: live.length + 1,
    maxSlots,
    loadPerCore: telemetry.loadPerCore
  }
}

export async function releaseHeavySlot(slotPath: string | undefined): Promise<void> {
  if (!slotPath) return
  await unlink(slotPath).catch(() => undefined)
}

/** Inspect host telemetry and active heavy slots (cleaning stale dead-PID records). */
export async function getHeavyStatus(opts?: {
  readonly stateDir?: string
  readonly maxSlots?: number
  readonly maxLoadPerCore?: number
  readonly telemetry?: HostTelemetry
  readonly isPidAliveFn?: (pid: number) => boolean
}): Promise<HeavyStatusResult> {
  const stateDir = path.resolve(opts?.stateDir ?? defaultStateDir())
  const jobsDir = path.join(stateDir, HEAVY_JOBS_DIR)
  const { live, cleanedStale } = await scanAndCleanSlots(jobsDir, opts?.isPidAliveFn ?? isPidAlive)
  const telemetry = opts?.telemetry ?? getHostTelemetry({ includeVmStat: true })
  return {
    stateDir,
    telemetry,
    activeSlots: live.length,
    maxSlots: Math.max(1, opts?.maxSlots ?? DEFAULT_MAX_SLOTS),
    maxLoadPerCore: opts?.maxLoadPerCore ?? DEFAULT_MAX_LOAD_PER_CORE,
    cleanedStale,
    slots: live,
    iosOverrideActive: existsSync(path.join(stateDir, LAPTOP_IOS_SWITCH))
  }
}

const defaultSpawnChild: SpawnChildFn = async (argv, opts) => {
  const proc = Bun.spawn([...argv], {
    cwd: opts.cwd,
    env: opts.env,
    stdin: "inherit",
    stdout: "inherit",
    stderr: "inherit"
  })
  return proc.exited
}

/** Enforce iOS guard + heavy slot admission, execute command, and release slot in finally. */
export async function runHeavyCommand(
  argv: ReadonlyArray<string>,
  opts?: RunHeavyCommandOptions
): Promise<RunHeavyCommandResult> {
  const stateDir = path.resolve(opts?.stateDir ?? defaultStateDir())
  const guard = checkIosLaptopGuard(argv, stateDir, { chip: opts?.chip })
  if (!guard.allowed) {
    return {
      exitCode: 1,
      admitted: false,
      reason: guard.reason,
      guard
    }
  }

  if (argv.length === 0) {
    return {
      exitCode: 1,
      admitted: false,
      reason: "no command provided",
      guard
    }
  }

  const taskId = opts?.taskId ?? path.basename(argv[0]!)
  const admission = await admitHeavySlot({
    stateDir,
    taskId,
    maxSlots: opts?.maxSlots,
    maxLoadPerCore: opts?.maxLoadPerCore,
    telemetry: opts?.telemetry,
    isPidAliveFn: opts?.isPidAliveFn
  })

  if (!admission.admitted) {
    return {
      exitCode: 76,
      admitted: false,
      reason: admission.reason,
      guard
    }
  }

  const spawnFn = opts?.spawnFn ?? defaultSpawnChild
  try {
    const exitCode = await spawnFn(argv, { cwd: opts?.cwd, env: opts?.env })
    return {
      exitCode,
      admitted: true,
      reason: "completed",
      slotPath: admission.slotPath,
      guard
    }
  } finally {
    await releaseHeavySlot(admission.slotPath)
  }
}
