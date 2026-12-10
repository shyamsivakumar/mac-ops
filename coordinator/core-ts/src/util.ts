import { createHash, randomBytes } from "node:crypto"
import { closeSync, existsSync, fsyncSync, mkdirSync, openSync, readdirSync, readFileSync, renameSync, unlinkSync, writeFileSync } from "node:fs"
import { readdir } from "node:fs/promises"
import os from "node:os"
import path from "node:path"
import { EVENT_KINDS, JOURNAL_SCHEMA_VERSION } from "./events.generated"

export type UnknownRecord = Record<string, unknown>
export const KNOWN_EVENTS: ReadonlySet<string> = new Set(EVENT_KINDS)
export const REPO_RE = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/
export const HEAD_RE = /^[0-9a-fA-F]{7,40}$/
export const SHA_RE = /^[0-9a-f]{40}$/
export const HEX_SHA_RE = /^[0-9a-f]{7,40}$/
export const REVIEW_KINDS: ReadonlySet<string> = new Set(["gate", "review", "prereview", "vote"])
export const RUNNER_ALIASES: Readonly<Record<string, string>> = {
  claudeagent: "claude",
  "anthropic-api": "claude",
  anthropic: "claude",
  claude: "claude",
  codex: "codex",
  "openai-api": "codex",
  openai: "codex",
  cursor: "cursor",
  antigravity: "antigravity",
  google: "antigravity"
}

const VENDORS: ReadonlyArray<readonly [string, string]> = [
  ["claude", "anthropic"], ["gpt", "openai"], ["o3", "openai"], ["o4", "openai"],
  ["kimi", "moonshot"], ["gemini", "google"], ["grok", "xai"], ["deepseek", "deepseek"],
  ["glm", "zai"], ["qwen", "qwen"], ["minimax", "minimax"], ["cursor", "cursor"]
]

export const isRecord = (v: unknown): v is UnknownRecord => typeof v === "object" && v !== null && !Array.isArray(v)
export const asNonEmptyString = (v: unknown): string | null => (typeof v === "string" && v.length > 0 ? v : null)
export const sOpt = (v: unknown): string | null => (typeof v === "string" && v.trim() ? v.trim() : null)
export const asPosInt = (v: unknown): number | null => (typeof v === "number" && Number.isInteger(v) && v > 0 ? v : null)
export const asInt = (v: unknown, lo = 1): number | null => (typeof v === "number" && Number.isInteger(v) && v >= lo ? v : null)
export const asFinite = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null)
export const cmpStr = (a: string, b: string): number => (a < b ? -1 : a > b ? 1 : 0)
export const round1 = (n: number): number => Math.round(n * 10) / 10
export const round3 = (n: number): number => Math.round(n * 1000) / 1000
export const errMsg = (err: unknown): string => (err instanceof Error ? err.message : String(err))
export const sha256Hex = (data: string | Uint8Array): string => createHash("sha256").update(data).digest("hex")
export const sleepMs = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms))
export const isSeq = (v: unknown): v is Iterable<unknown> =>
  typeof v === "object" && v !== null && Symbol.iterator in v && !(v instanceof Uint8Array) && !isRecord(v)

export const isGateKind = (kind?: string | null, taskType?: string | null): boolean =>
  REVIEW_KINDS.has((sOpt(kind) ?? "").toLowerCase()) || (sOpt(taskType) ?? "").toLowerCase() === "review"

export const normalizeRunnerAlias = (name: string | null | undefined): string | null => {
  const s = sOpt(name)
  return s ? (RUNNER_ALIASES[s.toLowerCase()] ?? s) : null
}

export const expandHome = (value: string, homeDir: string = os.homedir()): string =>
  value === "~" ? homeDir : value.startsWith("~/") ? path.join(homeDir, value.slice(2)) : value

export const isPidAlive = (pid: unknown, minPid = 2): pid is number => {
  if (typeof pid !== "number" || !Number.isInteger(pid) || pid < minPid) return false
  try {
    process.kill(pid, 0)
    return true
  } catch (err) {
    return (err as NodeJS.ErrnoException)?.code === "EPERM"
  }
}

export function pushAll<T>(target: Array<T>, items: ReadonlyArray<T>): void {
  for (let i = 0; i < items.length; i += 1) target.push(items[i]!)
}

export const splitLines = (s: string): Array<string> => {
  if (!s) return []
  const t = s.endsWith("\r\n") ? s.slice(0, -2) : s.endsWith("\n") || s.endsWith("\r") ? s.slice(0, -1) : s
  return t.split(/\r\n|\n|\r/)
}

export function vendorOf(model: unknown): string | null {
  const s = asNonEmptyString(model)
  if (!s) return null
  const low = s.trim().toLowerCase()
  if (!low) return null
  if (low.startsWith("cursor:") || low.startsWith("cursor/")) return "cursor"
  const name = (low.split("/").pop() ?? "").split(":")[0] ?? ""
  for (const [prefix, vendor] of VENDORS) if (name.startsWith(prefix)) return vendor
  return null
}

export const partition1 = (s: string, sep: string): readonly [string, string, string] => {
  const i = s.indexOf(sep)
  return i === -1 ? [s, "", ""] : [s.slice(0, i), sep, s.slice(i + sep.length)]
}

export const rsplit1 = (s: string, sep: string): readonly [string, string] | readonly [string] => {
  const i = s.lastIndexOf(sep)
  return i === -1 ? [s] : [s.slice(0, i), s.slice(i + sep.length)]
}

export const lastPart = (s: string, sep: string): string => {
  const i = s.lastIndexOf(sep)
  return i === -1 ? s : s.slice(i + sep.length)
}

export function posixNormpath(p: string): string {
  if (!p) return "."
  const init = p.startsWith("/") ? (p.startsWith("//") && !p.startsWith("///") ? 2 : 1) : 0
  const out: Array<string> = []
  for (const c of p.split("/")) {
    if (!c || c === ".") continue
    if (c !== ".." || (init === 0 && out.length === 0) || (out.length > 0 && out[out.length - 1] === "..")) out.push(c)
    else if (out.length > 0) out.pop()
  }
  return ((init > 0 ? "/".repeat(init) : "") + out.join("/")) || "."
}

export const parseIsoTs = (val: unknown): number | null => {
  if (typeof val === "number" && Number.isFinite(val)) return val
  if (typeof val !== "string") return null
  const s = val.trim()
  if (!s) return null
  const withT = s.includes(" ") && !s.includes("T") ? s.replace(" ", "T") : s
  const norm = withT.includes("T") && !/(?:[zZ]|[+-]\d{2}(?::?\d{2})?)$/.test(withT) ? `${withT}Z` : withT
  const ms = Date.parse(norm)
  return Number.isFinite(ms) ? ms / 1000 : null
}

export const hasOwn = (o: object, k: string): boolean => Object.prototype.hasOwnProperty.call(o, k)
export const firstStr = (objs: ReadonlyArray<UnknownRecord | null | undefined>, keys: ReadonlyArray<string>): string | null => {
  for (const o of objs) {
    if (!o) continue
    for (const k of keys) { const s = sOpt(o[k]); if (s !== null) return s }
  }
  return null
}
export const firstFinite = (objs: ReadonlyArray<UnknownRecord | null | undefined>, keys: ReadonlyArray<string>): number | null => {
  for (const o of objs) {
    if (!o) continue
    for (const k of keys) { const n = asFinite(o[k]); if (n !== null) return n }
  }
  return null
}
export const firstInt = (objs: ReadonlyArray<UnknownRecord | null | undefined>, keys: ReadonlyArray<string>, lo = 0): number | null => {
  for (const o of objs) {
    if (!o) continue
    for (const k of keys) { const n = asInt(o[k], lo); if (n !== null) return n }
  }
  return null
}
export const iterEvents = (stream: unknown): Iterable<unknown> =>
  isRecord(stream) ? (isSeq(stream.events) ? stream.events : isSeq(stream.rows) ? stream.rows : []) : isSeq(stream) ? stream : []

export const normRow = (row: UnknownRecord, now: number, actor = "tick"): UnknownRecord => {
  const out: UnknownRecord = { ...row }
  if (out.v === undefined) out.v = JOURNAL_SCHEMA_VERSION
  if (asFinite(out.ts) === null) out.ts = now
  if (typeof out.actor !== "string" || !out.actor) out.actor = actor
  for (const f of ["repo", "ticket", "pr", "head", "thread", "item", "attempt", "kind", "model", "arm", "job"]) {
    if (!(f in out)) out[f] = null
  }
  out.data = isRecord(out.data) ? { ...out.data } : {}
  return out
}

export function readJsonRecordSync(filePath: string): UnknownRecord | null {
  try {
    const parsed = JSON.parse(readFileSync(filePath, "utf8"))
    return isRecord(parsed) ? parsed : null
  } catch {
    return null
  }
}

export function atomicWriteSync(targetPath: string, data: string | Uint8Array, mode = 0o644): void {
  const dir = path.dirname(targetPath)
  mkdirSync(dir, { recursive: true })
  const tmpPath = path.join(dir, `.${path.basename(targetPath)}.${process.pid}.${randomBytes(4).toString("hex")}.tmp`)
  let fd: number | null = null
  try {
    fd = openSync(tmpPath, "w", mode)
    if (typeof data === "string") writeFileSync(fd, data, "utf8")
    else writeFileSync(fd, data)
    fsyncSync(fd)
    closeSync(fd)
    fd = null
    renameSync(tmpPath, targetPath)
  } catch (err) {
    if (fd !== null) try { closeSync(fd) } catch {}
    try { unlinkSync(tmpPath) } catch {}
    throw err
  }
}

export function atomicWriteJsonSync(
  targetPath: string,
  payload: unknown,
  opts?: { readonly mode?: number; readonly indent?: number; readonly trailingNewline?: boolean }
): void {
  const raw = opts?.indent !== undefined ? JSON.stringify(payload, null, opts.indent) : JSON.stringify(payload)
  atomicWriteSync(targetPath, opts?.trailingNewline ? `${raw}\n` : raw, opts?.mode ?? 0o644)
}

export interface ExecCmdOptions {
  readonly cwd?: string
  readonly stdin?: string | Uint8Array
  readonly env?: Record<string, string | undefined>
  readonly timeoutMs?: number
  readonly signal?: AbortSignal
}

export interface ExecCmdBytesResult {
  readonly code: number
  readonly stdout: Uint8Array
  readonly stderr: string
}

export interface ExecCmdResult {
  readonly code: number
  readonly stdout: string
  readonly stderr: string
}

export async function execCmdBytes(argv: ReadonlyArray<string>, opts?: ExecCmdOptions): Promise<ExecCmdBytesResult> {
  const controller = opts?.timeoutMs !== undefined || opts?.signal ? new AbortController() : null
  const onParentAbort = () => controller?.abort()
  if (controller && opts?.signal) {
    if (opts.signal.aborted) controller.abort()
    else opts.signal.addEventListener("abort", onParentAbort, { once: true })
  }
  const timer = controller && opts?.timeoutMs !== undefined ? setTimeout(() => controller.abort(), opts.timeoutMs) : null
  try {
    const stdin = opts?.stdin === undefined ? "ignore" : typeof opts.stdin === "string" ? new TextEncoder().encode(opts.stdin) : opts.stdin
    const proc = Bun.spawn([...argv], {
      cwd: opts?.cwd,
      stdin,
      stdout: "pipe",
      stderr: "pipe",
      env: opts?.env,
      signal: controller?.signal
    })
    const [code, stdoutBuf, stderr] = await Promise.all([
      proc.exited,
      new Response(proc.stdout).arrayBuffer(),
      new Response(proc.stderr).text()
    ])
    return { code, stdout: new Uint8Array(stdoutBuf), stderr }
  } catch (err) {
    const aborted = controller?.signal.aborted
    return {
      code: 1,
      stdout: new Uint8Array(),
      stderr: aborted && opts?.timeoutMs !== undefined
        ? `${argv[0] ?? "cmd"} aborted or timed out after ${opts.timeoutMs}ms`
        : errMsg(err)
    }
  } finally {
    if (timer !== null) clearTimeout(timer)
    if (controller && opts?.signal) opts.signal.removeEventListener("abort", onParentAbort)
  }
}

export async function execCmd(argv: ReadonlyArray<string>, opts?: ExecCmdOptions): Promise<ExecCmdResult> {
  const res = await execCmdBytes(argv, opts)
  return { code: res.code, stdout: new TextDecoder().decode(res.stdout), stderr: res.stderr }
}

export const listJournalFilesSync = (dir: string): Array<string> =>
  readdirSync(dir).filter((n) => n.startsWith("events-") && n.endsWith(".jsonl")).sort().map((n) => path.join(dir, n))

export const listJournalFiles = async (dir: string): Promise<Array<string>> =>
  (await readdir(dir)).filter((n) => n.startsWith("events-") && n.endsWith(".jsonl")).sort().map((n) => path.join(dir, n))

const hasTicketsConfig = (root: string): boolean =>
  existsSync(path.join(root, "coordinator", "config", "tickets.json"))

/** Locate the mac-ops repository root, safe inside compiled Bun binaries (`/$bunfs`). */
export function resolveRepoRoot(): string {
  const envRoot = sOpt(process.env.MAC_OPS_ROOT)
  if (envRoot) {
    const resolvedEnv = expandHome(envRoot)
    const finalEnv = path.isAbsolute(resolvedEnv) ? resolvedEnv : path.resolve(resolvedEnv)
    if (hasTicketsConfig(finalEnv)) return finalEnv
  }
  let cur = path.resolve(process.cwd())
  while (true) {
    if (hasTicketsConfig(cur)) return cur
    const parent = path.dirname(cur)
    if (parent === cur) break
    cur = parent
  }
  const metaDir = typeof import.meta.dir === "string" ? import.meta.dir : ""
  if (metaDir && !metaDir.startsWith("/$bunfs")) {
    const candidate = path.resolve(metaDir, "..", "..", "..")
    if (hasTicketsConfig(candidate)) return candidate
  }
  const fallback = path.join(os.homedir(), "Code", "mac-ops")
  if (existsSync(fallback)) return fallback
  return process.cwd()
}
