import { createHash, randomBytes } from "node:crypto"
import { closeSync, existsSync, fsyncSync, mkdirSync, openSync, renameSync, unlinkSync, writeFileSync } from "node:fs"
import { appendFile, mkdir, readdir, readFile, stat } from "node:fs/promises"
import os from "node:os"
import path from "node:path"
import { Result, Schema } from "effect"

export const JOURNAL_SCHEMA_VERSION = 2
export const DEFAULT_STATE_DIR = path.join(os.homedir(), ".local", "state", "coordinator")
export const DEFAULT_JOURNAL_DIR = process.env.COORD_JOURNAL_DIR ?? path.join(DEFAULT_STATE_DIR, "journal")
export const DEFAULT_DECISIONS_PATH = process.env.COORDINATOR_DECISIONS ?? path.join(os.homedir(), "Code", "coordinator", "decisions.json")
export const SHA_RE = /^[0-9a-f]{40}$/
export const HEAD_RE = /^[0-9a-fA-F]{7,40}$/
export const REPO_RE = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/
const SESSION_ID_RE = /^[A-Za-z0-9_.:%-]{1,256}$/

export type UnknownRecord = Record<string, unknown>

export const EventKindSchema = Schema.Literals([
  "lease_acquired", "lease_released", "lease_expired", "run_started", "run_ended", "check_ran",
  "gate_verdict", "pr_merged", "pr_reverted", "friction_recorded", "decision_opened", "decision_answered", "tick_ended"
])

export const EventSchema = Schema.Struct({
  v: Schema.optional(Schema.Number), ts: Schema.Number, event: Schema.String, actor: Schema.optional(Schema.NullOr(Schema.String)),
  repo: Schema.optional(Schema.NullOr(Schema.String)), ticket: Schema.optional(Schema.NullOr(Schema.Number)),
  pr: Schema.optional(Schema.NullOr(Schema.Number)), head: Schema.optional(Schema.NullOr(Schema.String)),
  model: Schema.optional(Schema.NullOr(Schema.String)), runner: Schema.optional(Schema.NullOr(Schema.String)),
  thread: Schema.optional(Schema.NullOr(Schema.String)), attempt: Schema.optional(Schema.NullOr(Schema.String)),
  kind: Schema.optional(Schema.NullOr(Schema.String)), data: Schema.optional(Schema.Record(Schema.String, Schema.Unknown))
})
export type CoordEvent = typeof EventSchema.Type

export interface Lease {
  readonly target: string; readonly owner: string; readonly acquiredAt: number; readonly expiresAt: number
  readonly repo: string | null; readonly ticket: number | null; readonly pr: number | null; readonly reason?: string
}

export interface FoldedState {
  readonly leases: Map<string, Lease>; activeLeases: (nowMs?: number) => Lease[]
  readonly runs: Map<string, CoordEvent>; readonly verdicts: Map<string, CoordEvent>
  readonly merged: Set<string>; readonly decisions: Map<string, CoordEvent>; readonly fixRounds: Map<string, number>
  readonly completedBuilders: Map<string, CoordEvent>; readonly inFlightGates: Set<string>; readonly unhandledVerdicts: Map<string, CoordEvent>
}

export const isRecord = (v: unknown): v is UnknownRecord => typeof v === "object" && v !== null && !Array.isArray(v)
export const sOpt = (v: unknown): string | null => (typeof v === "string" && v.trim() ? v.trim() : null)
export const errMsg = (err: unknown): string => (err instanceof Error ? err.message : String(err))
export const sha256Hex = (data: string | Uint8Array): string => createHash("sha256").update(data).digest("hex")
export const validSessionId = (v: unknown): string | null => (typeof v === "string" && !v.startsWith("-") && SESSION_ID_RE.test(v) ? v : null)
export const expandHome = (p: string, home: string = os.homedir()): string => p === "~" ? home : p.startsWith("~/") ? path.join(home, p.slice(2)) : p
export const splitLines = (s: string): Array<string> => !s ? [] : (s.endsWith("\r\n") ? s.slice(0, -2) : s.endsWith("\n") || s.endsWith("\r") ? s.slice(0, -1) : s).split(/\r\n|\n|\r/)

export function isPidAlive(pid: number): boolean {
  if (!Number.isInteger(pid) || pid < 2) return false
  try { process.kill(pid, 0); return true } catch (err) { return (err as NodeJS.ErrnoException)?.code === "EPERM" }
}

const VENDORS: ReadonlyArray<readonly [string, string]> = [
  ["claude", "anthropic"], ["opus", "anthropic"], ["sonnet", "anthropic"], ["haiku", "anthropic"],
  ["gpt", "openai"], ["codex", "openai"], ["o1", "openai"], ["o3", "openai"], ["o4", "openai"],
  ["gemini", "google"], ["grok", "xai"], ["kimi", "moonshot"], ["deepseek", "deepseek"],
  ["glm", "zai"], ["qwen", "qwen"], ["minimax", "minimax"], ["cursor", "cursor"]
]

export function vendorOf(model: string | null | undefined): string | null {
  const s = sOpt(model); if (!s) return null
  const low = s.toLowerCase()
  if (low.startsWith("cursor:") || low.startsWith("cursor/")) return "cursor"
  const name = (low.split("/").pop() ?? "").split(":")[0] ?? ""
  for (const [prefix, vendor] of VENDORS) if (name.startsWith(prefix)) return vendor
  return null
}

const numOpt = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null)
export const toMs = (ts: number): number => (ts > 1e11 ? ts : ts * 1000)

const clearMatching = (map: Map<string, CoordEvent>, ev: CoordEvent) => {
  if (!ev.repo) return
  for (const [k, v] of map) if ((ev.ticket != null && k.startsWith(`${ev.repo}#${ev.ticket}@`)) || (ev.head && k.startsWith(`${ev.repo}#`) && k.endsWith(`@${ev.head}`)) || (ev.pr != null && v.repo === ev.repo && v.pr === ev.pr)) map.delete(k)
}

export function foldState(events: ReadonlyArray<CoordEvent>, nowMs?: number): FoldedState {
  const leases = new Map<string, Lease>(), runs = new Map<string, CoordEvent>(), verdicts = new Map<string, CoordEvent>()
  const merged = new Set<string>(), decisions = new Map<string, CoordEvent>(), fixRounds = new Map<string, number>()
  const completedBuilders = new Map<string, CoordEvent>(), inFlightGates = new Set<string>(), unhandledVerdicts = new Map<string, CoordEvent>()
  for (const ev of events) {
    const d = isRecord(ev.data) ? ev.data : {}, repoKey = `${ev.repo ?? ""}#${ev.pr ?? ev.ticket ?? ""}`
    const headKey = ev.repo && ev.ticket != null && ev.head ? `${ev.repo}#${ev.ticket}@${ev.head}` : null
    if (ev.event === "lease_acquired") {
      const target = sOpt(d.target); if (!target) continue
      const rawAcq = numOpt(d.acquiredAt), rawExp = numOpt(d.expiresAt)
      const acquiredAt = rawAcq !== null ? toMs(rawAcq) : toMs(ev.ts), expiresAt = rawExp !== null ? toMs(rawExp) : (acquiredAt + (numOpt(d.ttlMs) ?? 0))
      leases.set(target, { target, owner: sOpt(d.owner) ?? sOpt(ev.actor) ?? "unknown", acquiredAt, expiresAt, repo: ev.repo ?? sOpt(d.repo) ?? null, ticket: ev.ticket ?? numOpt(d.ticket) ?? null, pr: ev.pr ?? numOpt(d.pr) ?? null, ...(sOpt(d.reason) ? { reason: sOpt(d.reason)! } : {}) })
    } else if (ev.event === "lease_released" || ev.event === "lease_expired") {
      const target = sOpt(d.target); if (!target) continue
      const cur = leases.get(target), dOwner = sOpt(d.owner)
      if (cur && (!dOwner || cur.owner === dOwner)) leases.delete(target)
    } else if (ev.event === "run_started" || ev.event === "run_ended") {
      runs.set(sOpt(ev.attempt) ?? sOpt(ev.thread) ?? `${repoKey}:${ev.ts}`, ev)
      if (ev.event === "run_started") {
        if (ev.kind === "fix") { fixRounds.set(repoKey, (fixRounds.get(repoKey) ?? 0) + 1); if (ev.repo && ev.ticket != null) clearMatching(unhandledVerdicts, { ...ev, head: null, pr: null }) }
        if (ev.kind === "gate" && headKey) { completedBuilders.delete(headKey); inFlightGates.add(headKey) }
      } else {
        if ((ev.kind === "build" || ev.kind === "fix") && (d.outcome === "finished" || d.outcome === "completed") && headKey) completedBuilders.set(headKey, ev)
        if (ev.kind === "gate" && headKey) inFlightGates.delete(headKey)
      }
    } else if (ev.event === "gate_verdict") {
      verdicts.set(`${repoKey}@${ev.head ?? ""}`, ev)
      if (headKey) { inFlightGates.delete(headKey); completedBuilders.delete(headKey); unhandledVerdicts.set(headKey, ev) }
    } else if (ev.event === "pr_merged" || ev.event === "merged" || ev.event === "merged_outside_lane") {
      if (ev.repo && ev.pr != null) merged.add(`${ev.repo}#${ev.pr}`)
      if (ev.repo && ev.ticket != null) merged.add(`${ev.repo}#${ev.ticket}`)
      clearMatching(completedBuilders, ev); clearMatching(unhandledVerdicts, ev)
    } else if (ev.event === "pr_reverted") {
      if (ev.repo && ev.pr != null) merged.delete(`${ev.repo}#${ev.pr}`)
    } else if (ev.event === "decision_opened") {
      decisions.set(sOpt(d.id) ?? sOpt(d.decisionId) ?? repoKey, ev); clearMatching(completedBuilders, ev); clearMatching(unhandledVerdicts, ev)
    } else if (ev.event === "decision_answered") decisions.delete(sOpt(d.id) ?? sOpt(d.decisionId) ?? repoKey)
  }
  return { leases, activeLeases: (now = nowMs ?? Date.now()) => Array.from(leases.values()).filter((l) => l.expiresAt > now), runs, verdicts, merged, decisions, fixRounds, completedBuilders, inFlightGates, unhandledVerdicts }
}

export function acquireLease(
  state: FoldedState, target: string, owner: string, ttlMs: number, nowMs?: number,
  meta?: { repo?: string | null; ticket?: number | null; pr?: number | null }
): { readonly ok: true; readonly lease: Lease; readonly event: CoordEvent } | { readonly ok: false; readonly heldBy: Lease } {
  const now = nowMs ?? Date.now(), existing = state.leases.get(target)
  if (existing && existing.expiresAt > now) return { ok: false, heldBy: existing }
  const lease: Lease = { target, owner, acquiredAt: now, expiresAt: now + ttlMs, repo: meta?.repo ?? null, ticket: meta?.ticket ?? null, pr: meta?.pr ?? null }
  state.leases.set(target, lease)
  return { ok: true, lease, event: { v: JOURNAL_SCHEMA_VERSION, ts: now, event: "lease_acquired", actor: owner, repo: lease.repo, ticket: lease.ticket, pr: lease.pr, data: { target, owner, acquiredAt: now, expiresAt: lease.expiresAt, ttlMs } } }
}

export function renewLease(
  state: FoldedState, target: string, owner: string, ttlMs: number, nowMs?: number
): { readonly ok: true; readonly lease: Lease; readonly event: CoordEvent } | { readonly ok: false; readonly reason: string } {
  const now = nowMs ?? Date.now(), existing = state.leases.get(target)
  if (!existing) return { ok: false, reason: "not_held" }
  if (existing.expiresAt <= now) return { ok: false, reason: "expired" }
  if (existing.owner !== owner) return { ok: false, reason: `held_by_${existing.owner}` }
  const lease: Lease = { ...existing, expiresAt: now + ttlMs }
  state.leases.set(target, lease)
  return { ok: true, lease, event: { v: JOURNAL_SCHEMA_VERSION, ts: now, event: "lease_acquired", actor: owner, repo: lease.repo, ticket: lease.ticket, pr: lease.pr, data: { target, owner, acquiredAt: lease.acquiredAt, expiresAt: lease.expiresAt, ttlMs, renewed: true } } }
}

export function expireLeases(state: FoldedState, nowMs?: number): Array<CoordEvent> {
  const now = nowMs ?? Date.now(), out: Array<CoordEvent> = []
  for (const [target, lease] of [...state.leases.entries()]) {
    if (lease.expiresAt > now) continue
    state.leases.delete(target)
    out.push({ v: JOURNAL_SCHEMA_VERSION, ts: now, event: "lease_expired", actor: "coordinator", repo: lease.repo, ticket: lease.ticket, pr: lease.pr, data: { target, owner: lease.owner, acquiredAt: lease.acquiredAt, expiresAt: lease.expiresAt } })
  }
  return out
}

export function releaseLease(target: string, owner: string, reason: string, nowMs?: number): CoordEvent {
  return { v: JOURNAL_SCHEMA_VERSION, ts: nowMs ?? Date.now(), event: "lease_released", actor: owner, data: { target, owner, reason } }
}

const decodeEvent = Schema.decodeUnknownResult(EventSchema)

export function parseJournalLines(lines: ReadonlyArray<string>): {
  readonly events: Array<CoordEvent>; readonly unknown: Array<{ readonly line: number; readonly reason: string }>
} {
  const events: Array<CoordEvent> = [], unknown: Array<{ readonly line: number; readonly reason: string }> = []
  for (let i = 0; i < lines.length; i += 1) {
    const raw = lines[i]?.trim(); if (!raw) continue
    let parsed: unknown; try { parsed = JSON.parse(raw) } catch { unknown.push({ line: i + 1, reason: "invalid_json" }); continue }
    const norm = isRecord(parsed) && parsed.data === null ? (({ data: _d, ...rest }) => rest)(parsed) : parsed
    const res = decodeEvent(norm)
    if (Result.isSuccess(res) && res.success.event.trim().length > 0) events.push(res.success)
    else unknown.push({ line: i + 1, reason: "schema_mismatch" })
  }
  return { events, unknown }
}

export async function readJournal(dirOrFile: string): Promise<{
  readonly events: Array<CoordEvent>; readonly unknown: Array<{ readonly line: number; readonly reason: string }>; readonly unreadable: number
}> {
  const resolved = path.resolve(expandHome(dirOrFile))
  const st = await stat(resolved).catch((err: NodeJS.ErrnoException) => (err.code === "ENOENT" ? null : "unreadable" as const))
  if (st === null) return { events: [], unknown: [], unreadable: 0 }
  if (st === "unreadable") return { events: [], unknown: [], unreadable: 1 }
  let files: Array<string> = []
  if (st.isDirectory()) {
    try { files = (await readdir(resolved)).filter((n) => !n.startsWith(".") && n.endsWith(".jsonl")).sort().map((n) => path.join(resolved, n)) }
    catch { return { events: [], unknown: [], unreadable: 1 } }
  } else files = [resolved]
  const events: Array<CoordEvent> = [], unknown: Array<{ readonly line: number; readonly reason: string }> = []
  let unreadable = 0
  for (const fp of files) {
    let text: string; try { text = await readFile(fp, "utf8") } catch { unreadable += 1; continue }
    const parsed = parseJournalLines(splitLines(text)); events.push(...parsed.events); unknown.push(...parsed.unknown)
  }
  return { events, unknown, unreadable }
}

export const journalTargetFile = (basePath: string, tsVal: number): string => {
  if (basePath.endsWith(".jsonl")) return basePath
  const d = new Date(toMs(tsVal))
  return path.join(basePath, `events-${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, "0")}.jsonl`)
}

export async function appendEvents(journalDir: string, events: ReadonlyArray<CoordEvent>, nowMs?: number): Promise<void> {
  if (events.length === 0) return
  const byFile = new Map<string, Array<string>>(), fallbackTs = nowMs ?? Date.now()
  for (const ev of events) {
    const row: CoordEvent = { ...ev, v: ev.v ?? JOURNAL_SCHEMA_VERSION }
    const target = journalTargetFile(expandHome(journalDir), Number.isFinite(row.ts) ? row.ts : fallbackTs)
    const bucket = byFile.get(target) ?? []; bucket.push(`${JSON.stringify(row)}\n`); byFile.set(target, bucket)
  }
  await Promise.all(Array.from(byFile.entries(), async ([fp, lines]) => { await mkdir(path.dirname(fp), { recursive: true }); await appendFile(fp, lines.join(""), "utf8") }))
}

export function atomicWriteJsonSync(targetPath: string, payload: unknown): void {
  const dir = path.dirname(targetPath); mkdirSync(dir, { recursive: true })
  const tmp = path.join(dir, `.${path.basename(targetPath)}.${process.pid}.${randomBytes(4).toString("hex")}.tmp`)
  let fd: number | null = null
  try {
    fd = openSync(tmp, "w", 0o644); writeFileSync(fd, JSON.stringify(payload), "utf8"); fsyncSync(fd); closeSync(fd); fd = null; renameSync(tmp, targetPath)
  } catch (err) { if (fd !== null) try { closeSync(fd) } catch {} try { unlinkSync(tmp) } catch {} throw err }
}

export async function execCmdBytes(
  argv: ReadonlyArray<string>, opts?: { readonly cwd?: string; readonly stdin?: string | Uint8Array; readonly env?: Record<string, string | undefined>; readonly timeoutMs?: number }
): Promise<{ readonly code: number; readonly stdout: Uint8Array; readonly stderr: string }> {
  const controller = opts?.timeoutMs !== undefined ? new AbortController() : null
  const timer = controller && opts?.timeoutMs !== undefined ? setTimeout(() => controller.abort(), opts.timeoutMs) : null
  try {
    const stdin = opts?.stdin === undefined ? "ignore" : typeof opts.stdin === "string" ? new TextEncoder().encode(opts.stdin) : opts.stdin
    const proc = Bun.spawn([...argv], { cwd: opts?.cwd, stdin, stdout: "pipe", stderr: "pipe", env: opts?.env, signal: controller?.signal })
    const [code, stdoutBuf, stderr] = await Promise.all([proc.exited, new Response(proc.stdout).arrayBuffer(), new Response(proc.stderr).text()])
    return { code, stdout: new Uint8Array(stdoutBuf), stderr }
  } catch (err) {
    const timedOut = Boolean(controller?.signal.aborted && opts?.timeoutMs !== undefined)
    return { code: 1, stdout: new Uint8Array(), stderr: timedOut ? `${argv[0] ?? "cmd"} timed out after ${opts?.timeoutMs}ms` : errMsg(err) }
  } finally { if (timer !== null) clearTimeout(timer) }
}

export async function execCmd(
  argv: ReadonlyArray<string>, opts?: { readonly cwd?: string; readonly stdin?: string | Uint8Array; readonly env?: Record<string, string | undefined>; readonly timeoutMs?: number }
): Promise<{ readonly code: number; readonly stdout: string; readonly stderr: string }> {
  const res = await execCmdBytes(argv, opts)
  return { code: res.code, stdout: new TextDecoder().decode(res.stdout), stderr: res.stderr }
}

const hasCoordConfig = (root: string): boolean => existsSync(path.join(root, "coordinator", "config", "tickets.json"))

export function resolveRepoRoot(startDir?: string): string {
  const envRoot = sOpt(process.env.MAC_OPS_ROOT)
  if (envRoot) { const r = path.resolve(expandHome(envRoot)); if (hasCoordConfig(r)) return r }
  for (let cur = path.resolve(startDir ?? process.cwd()); ; cur = path.dirname(cur)) {
    if (hasCoordConfig(cur)) return cur; if (path.dirname(cur) === cur) break
  }
  const metaDir = typeof import.meta.dir === "string" ? import.meta.dir : ""
  if (metaDir && !metaDir.startsWith("/$bunfs")) { const c = path.resolve(metaDir, "..", "..", ".."); if (hasCoordConfig(c)) return c }
  const fallback = path.join(os.homedir(), "Code", "mac-ops")
  return existsSync(fallback) ? fallback : path.resolve(startDir ?? process.cwd())
}
