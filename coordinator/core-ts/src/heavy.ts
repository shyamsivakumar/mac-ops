import crypto from "node:crypto"
import { existsSync } from "node:fs"
import { mkdir, readdir, readFile, unlink, writeFile } from "node:fs/promises"
import os from "node:os"
import path from "node:path"
import { asFinite, asPosInt, isPidAlive as utilPidAlive, isRecord, round3 } from "./util"

export const DEFAULT_MAX_SLOTS = 4
export const DEFAULT_MAX_LOAD_PER_CORE = 2.0
export const HEAVY_JOBS_DIR = "heavy-jobs"
export const LAPTOP_IOS_SWITCH = "laptop-ios-ok"

export interface VmStatSummary { readonly pageSize: number; readonly freePages: number; readonly inactivePages: number; readonly speculativePages: number; readonly availableBytes: number }
export interface HostTelemetry { readonly load1: number; readonly load5: number; readonly load15: number; readonly cpuCount: number; readonly loadPerCore: number; readonly totalMemBytes: number; readonly freeMemBytes: number; readonly usedMemPct: number; readonly vmStat: VmStatSummary | null }
export interface HostTelemetryOptions { readonly includeVmStat?: boolean; readonly vmStatOutput?: string | null; readonly loadavgFn?: () => ReadonlyArray<number>; readonly cpusFn?: () => ReadonlyArray<unknown>; readonly totalmemFn?: () => number; readonly freememFn?: () => number }
export interface IosGuardOptions { readonly chip?: string; readonly stateDir?: string }
export interface IosGuardResult { readonly allowed: boolean; readonly isIos: boolean; readonly overrideActive: boolean; readonly chip: string; readonly switchPath: string; readonly reason: string }
export interface AdmitHeavySlotOptions { readonly stateDir?: string; readonly taskId: string; readonly pid?: number; readonly maxSlots?: number; readonly maxLoadPerCore?: number; readonly telemetry?: HostTelemetry; readonly isPidAliveFn?: (pid: number) => boolean }
export interface AdmitHeavySlotResult { readonly admitted: boolean; readonly reason: string; readonly slotPath?: string; readonly cleanedStale: number; readonly activeSlots: number; readonly maxSlots: number; readonly loadPerCore: number }
export interface HeavySlotRecord { readonly taskId: string; readonly pid: number; readonly startedAt: number; readonly file: string }
export interface HeavyStatusResult { readonly stateDir: string; readonly telemetry: HostTelemetry; readonly activeSlots: number; readonly maxSlots: number; readonly maxLoadPerCore: number; readonly cleanedStale: number; readonly slots: ReadonlyArray<HeavySlotRecord>; readonly iosOverrideActive: boolean }
export type SpawnChildFn = (argv: ReadonlyArray<string>, opts: { readonly cwd?: string; readonly env?: Record<string, string | undefined> }) => Promise<number>
export interface RunHeavyCommandOptions { readonly stateDir?: string; readonly taskId?: string; readonly maxSlots?: number; readonly maxLoadPerCore?: number; readonly chip?: string; readonly telemetry?: HostTelemetry; readonly cwd?: string; readonly env?: Record<string, string | undefined>; readonly isPidAliveFn?: (pid: number) => boolean; readonly spawnFn?: SpawnChildFn }
export interface RunHeavyCommandResult { readonly exitCode: number; readonly admitted: boolean; readonly reason: string; readonly slotPath?: string; readonly guard: IosGuardResult }

export const defaultStateDir = (home = os.homedir()): string => path.join(home, ".local", "state", "mac-ops")
export const isPidAlive = (pid: number): boolean => utilPidAlive(pid, 1)

/** Parse macOS `vm_stat` stdout into page size and available bytes. */
export function parseVmStat(output: string): VmStatSummary | null {
  const pageMatch = /page size of\s+(\d+)\s+bytes/.exec(output)
  if (!pageMatch?.[1]) return null
  const pageSize = Number.parseInt(pageMatch[1], 10); if (!Number.isFinite(pageSize) || pageSize <= 0) return null
  const readPages = (name: string) => { const m = new RegExp(`^Pages ${name}:\\s*([0-9,]+)\\.?\\s*$`, "m").exec(output); const val = m?.[1] ? Number.parseInt(m[1].replace(/,/g, ""), 10) : NaN; return Number.isFinite(val) && val >= 0 ? val : null }
  const freePages = readPages("free"), inactivePages = readPages("inactive"), speculativePages = readPages("speculative")
  if (freePages === null || inactivePages === null || speculativePages === null) return null
  return { pageSize, freePages, inactivePages, speculativePages, availableBytes: (freePages + inactivePages + speculativePages) * pageSize }
}

/** Collect host CPU load, core count, memory usage, and optional vm_stat metrics. */
export function getHostTelemetry(opts?: HostTelemetryOptions): HostTelemetry {
  const loads = (opts?.loadavgFn ?? os.loadavg)(), load1 = asFinite(loads[0]) ?? 0, load5 = asFinite(loads[1]) ?? 0, load15 = asFinite(loads[2]) ?? 0
  const cpuCount = Math.max(1, (opts?.cpusFn ?? os.cpus)().length || 1), totalMemBytes = Math.max(1, (opts?.totalmemFn ?? os.totalmem)() || 1), freeMemBytes = Math.max(0, (opts?.freememFn ?? os.freemem)() || 0)
  let vmStat: VmStatSummary | null = null
  if (opts?.vmStatOutput !== undefined) vmStat = opts.vmStatOutput ? parseVmStat(opts.vmStatOutput) : null
  else if (opts?.includeVmStat) try { const r = Bun.spawnSync(["/usr/bin/vm_stat"], { stdout: "pipe", stderr: "pipe" }); if (r.exitCode === 0) vmStat = parseVmStat(new TextDecoder().decode(r.stdout)) } catch {}
  return { load1: round3(load1), load5: round3(load5), load15: round3(load15), cpuCount, loadPerCore: round3(load1 / cpuCount), totalMemBytes, freeMemBytes, usedMemPct: round3(((totalMemBytes - freeMemBytes) / totalMemBytes) * 100), vmStat }
}

/** Strip launcher wrappers (`env`, `timeout`, `nice`, `caffeinate`, `VAR=...`) to inspect the inner command. */
export function unwrapCommand(argv: ReadonlyArray<string>): Array<string> {
  let rest = [...argv]
  const eatFlags = (twoArg: ReadonlyArray<string>) => { while (rest.length > 0 && rest[0]!.startsWith("-")) rest = twoArg.includes(rest[0]!) && rest.length > 1 ? rest.slice(2) : rest.slice(1) }
  while (rest.length > 0) {
    const first = rest[0]!, head = path.basename(first)
    if (head === "env") { rest = rest.slice(1); while (rest.length > 0 && (rest[0]!.startsWith("-") || (rest[0]!.includes("=") && !rest[0]!.startsWith("=")))) rest = ["-u", "-C", "-S"].includes(rest[0]!) && rest.length > 1 ? rest.slice(2) : rest.slice(1) }
    else if (/^[A-Za-z_][A-Za-z0-9_]*=.*/.test(first)) rest = rest.slice(1)
    else if (head === "timeout" || head === "gtimeout") { rest = rest.slice(1); eatFlags(["-s", "-k", "--signal", "--kill-after"]); rest = rest.slice(1) }
    else if (["nice", "caffeinate", "command", "exec", "time", "nohup", "stdbuf"].includes(head)) { rest = rest.slice(1); eatFlags(["-n", "-w", "-t"]) }
    else break
  }
  return rest
}

const detectChip = (): string => {
  try { const r = Bun.spawnSync(["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"], { stdout: "pipe", stderr: "pipe" }); if (r.exitCode === 0) { const o = new TextDecoder().decode(r.stdout).trim(); if (o) return o } } catch {}
  return os.cpus()[0]?.model?.trim() ?? ""
}

const isIosBuildCommand = (argv: ReadonlyArray<string>): boolean => {
  let inner = unwrapCommand(argv); if (inner.length === 0) return false
  if (path.basename(inner[0]!) === "xcrun") {
    inner = inner.slice(1)
    const one = new Set(["-v", "--verbose", "-l", "--log", "-r", "--run", "-n", "--no-cache", "-k", "--kill-cache"])
    while (inner.length > 0) { const c = inner[0]!; if ((c === "--sdk" || c === "--toolchain") && inner.length > 1) inner = inner.slice(2); else if (one.has(c)) inner = inner.slice(1); else break }
  }
  if (inner.length === 0) return false
  const tool = path.basename(inner[0]!), joined = [tool, ...inner.slice(1)].join(" ")
  if (tool === "simctl" || tool === "detox" || tool === "maestro") return true
  if (tool === "xcodebuild") return !(/-sdk\s+macosx\b/i.test(joined) && !/simulator/i.test(joined))
  return /(?:^|\s)expo\s+run:ios\b/.test(joined) || /(?:^|\s)(?:npx|bunx|pnpm|yarn)\s+(?:exec\s+)?(?:detox|maestro)\b/.test(joined)
}

/** Reject iOS simulator/xcodebuild commands on non-M1 hosts unless `<stateDir>/laptop-ios-ok` exists. */
export function checkIosLaptopGuard(argv: ReadonlyArray<string>, stateDir?: string, opts?: Omit<IosGuardOptions, "stateDir">): IosGuardResult {
  const switchPath = path.join(path.resolve(stateDir ?? defaultStateDir()), LAPTOP_IOS_SWITCH), chip = (opts?.chip ?? detectChip()).trim(), isIos = isIosBuildCommand(argv)
  if (!isIos) return { allowed: true, isIos: false, overrideActive: false, chip, switchPath, reason: "not_ios_command" }
  if (/^Apple M1(?: (?:Pro|Max|Ultra))?$/.test(chip)) return { allowed: true, isIos: true, overrideActive: false, chip, switchPath, reason: "m1_host" }
  if (existsSync(switchPath)) return { allowed: true, isIos: true, overrideActive: true, chip, switchPath, reason: "laptop_ios_ok" }
  return { allowed: false, isIos: true, overrideActive: false, chip, switchPath, reason: `iOS builds run on the M1 (create ${switchPath} to override on ${chip || "laptop"})` }
}

const scanAndCleanSlots = async (jobsDir: string, aliveCheck: (pid: number) => boolean) => {
  await mkdir(jobsDir, { recursive: true })
  const live: Array<HeavySlotRecord> = []
  let cleanedStale = 0
  for (const name of await readdir(jobsDir).catch(() => [] as Array<string>)) {
    if (!name.endsWith(".json")) continue
    const full = path.join(jobsDir, name)
    let raw: unknown; try { raw = JSON.parse(await readFile(full, "utf8")) } catch { await unlink(full).catch(() => undefined); cleanedStale += 1; continue }
    const pid = isRecord(raw) ? asPosInt(raw.pid) : null
    if (pid === null || !aliveCheck(pid)) { await unlink(full).catch(() => undefined); cleanedStale += 1; continue }
    live.push({ taskId: isRecord(raw) && typeof raw.taskId === "string" && raw.taskId ? raw.taskId : "unknown", pid, startedAt: isRecord(raw) ? (asFinite(raw.startedAt) ?? 0) : 0, file: full })
  }
  return { live, cleanedStale }
}

/** Admit a bounded heavy execution slot after cleaning dead-PID locks and checking host load. */
export async function admitHeavySlot(opts: AdmitHeavySlotOptions): Promise<AdmitHeavySlotResult> {
  const stateDir = path.resolve(opts.stateDir ?? defaultStateDir()), jobsDir = path.join(stateDir, HEAVY_JOBS_DIR)
  const maxSlots = Math.max(1, opts.maxSlots ?? DEFAULT_MAX_SLOTS), maxLoadPerCore = opts.maxLoadPerCore ?? DEFAULT_MAX_LOAD_PER_CORE, pid = opts.pid ?? process.pid
  const { live, cleanedStale } = await scanAndCleanSlots(jobsDir, opts.isPidAliveFn ?? isPidAlive), telemetry = opts.telemetry ?? getHostTelemetry()
  if (live.length >= maxSlots) return { admitted: false, reason: `max_slots_reached (${live.length}/${maxSlots})`, cleanedStale, activeSlots: live.length, maxSlots, loadPerCore: telemetry.loadPerCore }
  if (telemetry.loadPerCore > maxLoadPerCore) return { admitted: false, reason: `load_above_limit (${telemetry.loadPerCore} > ${maxLoadPerCore})`, cleanedStale, activeSlots: live.length, maxSlots, loadPerCore: telemetry.loadPerCore }
  const cleanId = opts.taskId.replace(/[^A-Za-z0-9._-]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 64) || "task"
  const slotPath = path.join(jobsDir, `slot-${cleanId}-${pid}-${crypto.randomUUID().slice(0, 8)}.json`)
  await writeFile(slotPath, `${JSON.stringify({ taskId: opts.taskId, pid, startedAt: Date.now() }, null, 2)}\n`, { encoding: "utf8", flag: "wx" })
  return { admitted: true, reason: "admitted", slotPath, cleanedStale, activeSlots: live.length + 1, maxSlots, loadPerCore: telemetry.loadPerCore }
}

export const releaseHeavySlot = async (slotPath: string | undefined): Promise<void> => { if (slotPath) await unlink(slotPath).catch(() => undefined) }

/** Inspect host telemetry and active heavy slots (cleaning stale dead-PID records). */
export async function getHeavyStatus(opts?: { readonly stateDir?: string; readonly maxSlots?: number; readonly maxLoadPerCore?: number; readonly telemetry?: HostTelemetry; readonly isPidAliveFn?: (pid: number) => boolean }): Promise<HeavyStatusResult> {
  const stateDir = path.resolve(opts?.stateDir ?? defaultStateDir()), { live, cleanedStale } = await scanAndCleanSlots(path.join(stateDir, HEAVY_JOBS_DIR), opts?.isPidAliveFn ?? isPidAlive)
  return { stateDir, telemetry: opts?.telemetry ?? getHostTelemetry({ includeVmStat: true }), activeSlots: live.length, maxSlots: Math.max(1, opts?.maxSlots ?? DEFAULT_MAX_SLOTS), maxLoadPerCore: opts?.maxLoadPerCore ?? DEFAULT_MAX_LOAD_PER_CORE, cleanedStale, slots: live, iosOverrideActive: existsSync(path.join(stateDir, LAPTOP_IOS_SWITCH)) }
}

const defaultSpawnChild: SpawnChildFn = (argv, opts) => Bun.spawn([...argv], { cwd: opts.cwd, env: opts.env, stdin: "inherit", stdout: "inherit", stderr: "inherit" }).exited

/** Enforce iOS guard + heavy slot admission, execute command, and release slot in finally. */
export async function runHeavyCommand(argv: ReadonlyArray<string>, opts?: RunHeavyCommandOptions): Promise<RunHeavyCommandResult> {
  const stateDir = path.resolve(opts?.stateDir ?? defaultStateDir()), guard = checkIosLaptopGuard(argv, stateDir, { chip: opts?.chip })
  if (!guard.allowed) return { exitCode: 1, admitted: false, reason: guard.reason, guard }
  if (argv.length === 0) return { exitCode: 1, admitted: false, reason: "no command provided", guard }
  const admission = await admitHeavySlot({ stateDir, taskId: opts?.taskId ?? path.basename(argv[0]!), maxSlots: opts?.maxSlots, maxLoadPerCore: opts?.maxLoadPerCore, telemetry: opts?.telemetry, isPidAliveFn: opts?.isPidAliveFn })
  if (!admission.admitted) return { exitCode: 76, admitted: false, reason: admission.reason, guard }
  try {
    const exitCode = await (opts?.spawnFn ?? defaultSpawnChild)(argv, { cwd: opts?.cwd, env: opts?.env })
    return { exitCode, admitted: true, reason: "completed", slotPath: admission.slotPath, guard }
  } finally { await releaseHeavySlot(admission.slotPath) }
}
