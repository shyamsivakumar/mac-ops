import { appendFileSync, existsSync, mkdirSync, readdirSync, readFileSync, renameSync, statSync, unlinkSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import { Effect, Schema } from "effect"
import type { AcpDeliveryMeta, AcpDeliveryResult, PreparedAcpWorktree } from "./acp_delivery"
import { JOURNAL_SCHEMA_VERSION, type JournalEvent } from "./events.generated"
import { appendEvent } from "./journal"
import { DEFAULT_BUILDER_HOME, stripSecretEnv } from "./sandbox"
import { journalTargetFile, validSessionId, type T3Adapter, type T3SessionStatus } from "./shell"
import {
  asPosInt, atomicWriteJsonSync, errMsg, expandHome, isGateKind, isPidAlive, isRecord,
  normalizeRunnerAlias, normRow, sha256Hex, sleepMs, sOpt, type UnknownRecord
} from "./util"

export { expandHome, isPidAlive }
export class AcpError extends Schema.TaggedError<AcpError>()("AcpError", { code: Schema.String, message: Schema.String }) {}

export interface AcpRunnerSpec {
  readonly command: string | ReadonlyArray<string>; readonly args?: ReadonlyArray<string>
  readonly env?: Readonly<Record<string, string>>; readonly mode?: string; readonly default_model?: string
  readonly auth?: string; readonly enabled?: boolean; readonly note?: string; readonly manifest?: UnknownRecord
}
export interface AcpJob {
  readonly attempt: string; readonly kind: string; readonly title: string; readonly brief: string
  readonly runner?: string; readonly repo?: string | null; readonly ticket?: number | null; readonly pr?: number | null
  readonly head?: string | null; readonly projectId?: string | null; readonly project_id?: string | null
  readonly modelSelection?: UnknownRecord | null; readonly model_selection?: UnknownRecord | null
  readonly workspace?: string; readonly taskType?: string | null; readonly task_type?: string | null
  readonly cwd?: string | null; readonly base?: string | null; readonly branch?: string | null; readonly checkout?: string | null
  readonly allowedPaths?: ReadonlyArray<string> | null; readonly uiVisual?: boolean
  readonly checkpointBundlePath?: string | null; readonly resumeFromCheckpointId?: string | null
  readonly serviceEnv?: Readonly<Record<string, string>> | null; readonly extra?: UnknownRecord
}
export interface AcpSessionStatus {
  readonly sessionId: string; readonly status: string; readonly active: boolean; readonly settled: boolean
  readonly title: string; readonly projectId: string | null; readonly updatedAt: number; readonly runner: string
  readonly outcome: string | null; readonly head: string | null; readonly final: string | null; readonly isLive: boolean
}
export interface BuildAcpLaunchOptions {
  readonly isolateCommand?: (argv: Array<string>, cwd: string, job?: AcpJob | null) => Array<string>
  readonly runnerHome?: string; readonly baseEnv?: Record<string, string | undefined>; readonly defaultCwd?: string
}
export interface AcpLaunchCommand { readonly argv: Array<string>; readonly cwd: string | undefined; readonly env: Record<string, string> }
export interface AcpRunnerOptions {
  readonly name?: string; readonly registry?: Readonly<Record<string, AcpRunnerSpec>>; readonly configPath?: string
  readonly logDir?: string; readonly timeoutMs?: number
  readonly isolateCommand?: (argv: Array<string>, cwd: string, job?: AcpJob | null) => Array<string>
  readonly runnerHome?: string; readonly killPid?: (pid: number) => Promise<void>; readonly baseEnv?: Record<string, string | undefined>
}
export interface AcpWorkspaceHooks {
  readonly prepare?: (job: AcpJob) => Promise<PreparedAcpWorktree>
  readonly deliver?: (meta: AcpDeliveryMeta, endedEvent: JournalEvent) => Promise<AcpDeliveryResult>
  readonly cleanup?: (worktree: string) => Promise<void | boolean>
}
export interface AcpSupervisorOptions extends AcpRunnerOptions {
  readonly statePath?: string; readonly stateDir?: string; readonly inboxDir?: string
  readonly journalPath?: string; readonly journalDir?: string; readonly workspaceHooks?: AcpWorkspaceHooks
}
export interface AcpSupervisorServeOptions extends AcpSupervisorOptions {
  readonly pollIntervalMs?: number; readonly signal?: AbortSignal; readonly onPoll?: (events: Array<JournalEvent>) => void
}
export interface AcpStaleCleanupResult { readonly failed: Array<string>; readonly events: Array<JournalEvent> }

interface SessionRecord {
  readonly session_id: string; readonly runner: string; readonly pid: number; readonly cwd: string | null
  readonly attempt: string | null; readonly kind: string | null; readonly repo: string | null
  readonly ticket: number | null; readonly pr: number | null; readonly head: string | null
  readonly model: string | null; readonly title: string | null; readonly started_at: number
  readonly base_sha?: string | null; readonly base_branch?: string | null; readonly target_branch?: string | null
  readonly checkout?: string | null; readonly allowed_paths?: ReadonlyArray<string> | null
  readonly ui_visual?: boolean; readonly is_gate?: boolean
}

export const DEFAULT_ACP_CONFIG_PATH = path.resolve(import.meta.dir, "../../config/acp_runners.json")
export const DEFAULT_LOG_DIR = path.join(os.homedir(), "Library", "Logs", "coordinator", "sessions")
export const DEFAULT_STATE_DIR = path.join(os.homedir(), ".local", "state", "coordinator")
export const DEFAULT_INBOX_DIR = path.join(DEFAULT_STATE_DIR, "acp-inbox")
export const DEFAULT_JOURNAL_DIR = process.env.COORD_JOURNAL_DIR ?? path.join(DEFAULT_STATE_DIR, "journal")

const OUTCOMES = new Set(["finished", "failed", "stopped", "refused", "max_tokens"])
const STOP_OUTCOMES: Readonly<Record<string, string>> = { end_turn: "finished", cancelled: "stopped", canceled: "stopped", max_tokens: "max_tokens", refused: "refused" }

export const DEFAULT_ACP_REGISTRY: Readonly<Record<string, AcpRunnerSpec>> = {
  antigravity: { command: ["~/.local/opt/agy-acp/current/agy_acp_server.par"], env: { ANTIGRAVITY_HARNESS_PATH: "~/.local/opt/agy-acp/current/localharness_external" }, mode: "yolo", default_model: "gemini-4-neon-high", enabled: false },
  claude: { command: ["claude-agent-acp"], mode: "bypassPermissions", default_model: "opus", enabled: true },
  cursor: { command: ["cursor-agent", "--force", "acp"], default_model: "gemini-4-neon", enabled: true },
  codex: { command: ["codex-acp"], mode: "agent-full-access", default_model: "gpt-6.2-sol[high]", enabled: true }
}

const acpConfigIn = (root: string): string => path.join(root, "coordinator", "config", "acp_runners.json")

export function resolveAcpConfigPath(): string {
  const envRoot = sOpt(process.env.MAC_OPS_ROOT)
  if (envRoot && existsSync(acpConfigIn(expandHome(envRoot)))) return acpConfigIn(expandHome(envRoot))
  for (let cur = path.resolve(process.cwd()); ; cur = path.dirname(cur)) {
    if (existsSync(acpConfigIn(cur))) return acpConfigIn(cur)
    if (path.dirname(cur) === cur) break
  }
  const codeCandidate = acpConfigIn(path.join(os.homedir(), "Code", "mac-ops"))
  return existsSync(codeCandidate) ? codeCandidate : DEFAULT_ACP_CONFIG_PATH
}

const isGateJob = (job?: AcpJob | null): boolean => Boolean(job && isGateKind(job.kind, job.taskType ?? job.task_type))
const jobSel = (job?: AcpJob | null): UnknownRecord | null => { const s = job?.modelSelection ?? job?.model_selection; return isRecord(s) ? s : null }
const jobModel = (job?: AcpJob | null): string | null => sOpt(jobSel(job)?.model)
const jobModelInstance = (job?: AcpJob | null): string | null => sOpt(jobSel(job)?.instanceId)
const jobCwd = (job?: AcpJob | null): string | null => sOpt(job?.cwd) ?? (isRecord(job?.extra) ? sOpt(job.extra.cwd) ?? sOpt(job.extra.workdir) : null)
const safeEndStdin = (proc: AcpSubprocess): void => { try { proc.stdin.end() } catch {} }

async function waitForPidExit(pid: number, waitMs: number, exitedPromise?: Promise<number>): Promise<boolean> {
  const deadline = Date.now() + waitMs
  while (Date.now() < deadline) {
    if (!isPidAlive(pid)) return true
    if (exitedPromise) {
      if (await Promise.race([exitedPromise.then(() => true), sleepMs(20).then(() => false)])) return true
    } else await sleepMs(20)
  }
  return !isPidAlive(pid)
}

async function killProcessOrGroup(pid: unknown, exitedPromise?: Promise<number>, killPid?: (pid: number) => Promise<void>, forceCallKillPid = false): Promise<void> {
  if (typeof pid !== "number" || !Number.isInteger(pid) || pid <= 1 || pid === process.pid) return
  if (!isPidAlive(pid) && !(killPid && forceCallKillPid)) return
  if (killPid) {
    try { await killPid(pid) } catch {}
    if (await waitForPidExit(pid, 250, exitedPromise)) return
  }
  for (const [sig, waitMs] of [["SIGTERM", 500], ["SIGKILL", 1000]] as const) {
    if (!isPidAlive(pid)) return
    let sentGroup = false
    try { process.kill(-pid, sig); sentGroup = true } catch {}
    if (!sentGroup) { try { process.kill(pid, sig) } catch { return } }
    if (await waitForPidExit(pid, waitMs, exitedPromise)) return
  }
}

export function loadAcpRegistry(registryOverride?: Readonly<Record<string, AcpRunnerSpec>>, configPath?: string): Record<string, AcpRunnerSpec> {
  const merged: Record<string, AcpRunnerSpec> = { ...DEFAULT_ACP_REGISTRY }
  const cfgPath = configPath !== undefined ? expandHome(configPath) : resolveAcpConfigPath()
  if (configPath !== undefined || existsSync(cfgPath)) {
    let parsed: unknown
    try { parsed = JSON.parse(readFileSync(cfgPath, "utf8")) }
    catch (err) { throw new AcpError({ code: "config_error", message: `failed loading ACP runner config: ${errMsg(err)}` }) }
    const rawEntries = isRecord(parsed) && isRecord(parsed.runners) ? parsed.runners : parsed
    if (!isRecord(rawEntries)) throw new AcpError({ code: "config_error", message: "invalid ACP runner config shape" })
    for (const [key, val] of Object.entries(rawEntries)) if (isRecord(val)) merged[key] = val as unknown as AcpRunnerSpec
  }
  if (registryOverride) for (const [key, val] of Object.entries(registryOverride)) merged[key] = { ...val }
  return merged
}

export function cleanAcpEnv(spec: AcpRunnerSpec, job?: AcpJob | null, baseEnv: Record<string, string | undefined> = process.env, runnerHome?: string): Record<string, string> {
  const env = stripSecretEnv(baseEnv)
  delete env.COORDINATOR_ROLE
  const mergeMap = (src: unknown, expand: boolean) => {
    if (!isRecord(src)) return
    const raw: Record<string, string | undefined> = {}
    for (const [k, v] of Object.entries(src)) {
      if ((typeof v === "string" || typeof v === "number") && k !== "COORDINATOR_ROLE") raw[k] = expand ? expandHome(String(v), runnerHome) : String(v)
    }
    Object.assign(env, stripSecretEnv(raw))
  }
  mergeMap(spec.env, true)
  mergeMap(job?.serviceEnv, false)
  if (isGateJob(job)) env.COORDINATOR_ROLE = "gate"
  return env
}

export function buildAcpLaunchCommand(spec: AcpRunnerSpec, job?: AcpJob | null, opts?: BuildAcpLaunchOptions): AcpLaunchCommand {
  const home = opts?.runnerHome ?? (opts?.isolateCommand ? DEFAULT_BUILDER_HOME : undefined)
  const rawCmd = spec.command
  const cmdParts = Array.isArray(rawCmd) ? rawCmd.map((x) => expandHome(String(x), home)) : typeof rawCmd === "string" && rawCmd.trim() ? [expandHome(rawCmd.trim(), home)] : []
  const argParts = Array.isArray(spec.args) ? spec.args.map((x) => expandHome(String(x), home)) : []
  const baseArgv = [...cmdParts, ...argParts]
  if (baseArgv.length === 0) throw new AcpError({ code: "launch_failed", message: "missing ACP runner command" })

  const env = cleanAcpEnv(spec, job, opts?.baseEnv, home)
  const candidateCwd = jobCwd(job) ?? sOpt(opts?.defaultCwd)
  if (opts?.isolateCommand) {
    const finalArgv = opts.isolateCommand(baseArgv, candidateCwd ?? process.cwd(), job)
    if (finalArgv.length === 0) throw new AcpError({ code: "launch_failed", message: "isolated ACP command is empty" })
    // sudo/agent-builder-exec fails getcwd inside 0700 host directories; spawn from "/".
    return { argv: finalArgv, cwd: "/", env }
  }
  let localCwd: string | undefined
  if (candidateCwd) { try { if (statSync(candidateCwd).isDirectory()) localCwd = candidateCwd } catch {} }
  return { argv: baseArgv, cwd: localCwd, env }
}

export function buildJobEndedEvent(input: {
  readonly session: string | null; readonly outcome: string; readonly head?: string | null; readonly final?: string | null
  readonly reason?: string | null; readonly runner?: string; readonly attempt?: string | null; readonly kind?: string | null
  readonly repo?: string | null; readonly ticket?: number | null; readonly pr?: number | null; readonly model?: string | null
  readonly ts?: number; readonly actor?: string
}): JournalEvent {
  const actor = sOpt(input.actor) ?? "acp"
  const data: UnknownRecord = {
    session: input.session, outcome: OUTCOMES.has(input.outcome) ? input.outcome : "failed",
    head: input.head ?? null, final: input.final ?? null, runner: sOpt(input.runner) ?? "acp",
    ...(input.reason ? { reason: input.reason } : {})
  }
  return normRow({
    v: JOURNAL_SCHEMA_VERSION, event: "job_ended", actor, repo: input.repo ?? null, ticket: input.ticket ?? null,
    pr: input.pr ?? null, head: input.head ?? null, thread: validSessionId(input.session),
    attempt: input.attempt ?? null, kind: input.kind ?? null, model: input.model ?? null, data
  }, input.ts ?? Date.now() / 1000, actor) as unknown as JournalEvent
}

interface PendingRpc { readonly resolve: (msg: UnknownRecord) => void; readonly reject: (err: AcpError) => void }
type AcpSubprocess = Bun.Subprocess<"pipe", "pipe", "ignore">

export class AcpSession {
  sid: string; agentSid: string; logPath: string | null = null
  readonly runner: string; readonly proc: AcpSubprocess; readonly job: AcpJob | null; readonly cwd: string | null
  status = "running"; active = true; settled = false; outcome: string | null = null; updatedAt = Date.now() / 1000
  ended = false; stopRequested = false; killCalled = false
  private readonly chunks: Array<string> = []; private readonly pendingLogLines: Array<string> = []
  private readonly pending = new Map<number, PendingRpc>(); private readonly endedOut: Array<JournalEvent>
  private readonly logDir: string; private readonly killPid?: (pid: number) => Promise<void>
  private seq = 0; private promptId: number | null = null; private finishPromise: Promise<void> | null = null
  private resolveDone!: () => void
  readonly donePromise: Promise<void>; readonly readerDone: Promise<void>

  constructor(sid: string, runnerName: string, proc: AcpSubprocess, logDir: string, job: AcpJob | null, cwd: string | null, endedOut: Array<JournalEvent>, killPid?: (pid: number) => Promise<void>) {
    this.sid = sid; this.agentSid = sid; this.runner = runnerName; this.proc = proc; this.logDir = logDir
    this.job = job; this.cwd = cwd; this.endedOut = endedOut; this.killPid = killPid
    if (sid !== "pending") this.logPath = path.join(logDir, `${sid}.log`)
    this.donePromise = new Promise((r) => { this.resolveDone = r })
    this.readerDone = this.readStdoutLoop()
  }

  bindSessionId(sid: string, agentSid: string = sid): void {
    this.sid = sid; this.agentSid = agentSid; this.logPath = path.join(this.logDir, `${sid}.log`)
    if (this.pendingLogLines.length > 0) {
      mkdirSync(this.logDir, { recursive: true })
      appendFileSync(this.logPath, this.pendingLogLines.join(""), "utf8")
      this.pendingLogLines.length = 0
    }
  }

  writeJson(payload: UnknownRecord): void {
    if (this.proc.exitCode !== null) throw new AcpError({ code: "send_failed", message: "ACP process stdin unavailable" })
    try { this.proc.stdin.write(`${JSON.stringify(payload)}\n`); this.proc.stdin.flush() }
    catch (err) { throw new AcpError({ code: "send_failed", message: `ACP stdin write failed: ${errMsg(err)}` }) }
  }

  async rpc(method: string, params: UnknownRecord, timeoutMs = 30_000): Promise<UnknownRecord> {
    const id = (this.seq += 1)
    const msg = await new Promise<UnknownRecord>((resolve, reject) => {
      const timer = setTimeout(() => { this.pending.delete(id); reject(new AcpError({ code: "rpc_failed", message: `ACP ${method} timed out after ${timeoutMs}ms` })) }, timeoutMs)
      this.pending.set(id, { resolve: (m) => { clearTimeout(timer); resolve(m) }, reject: (e) => { clearTimeout(timer); reject(e) } })
      try { this.writeJson({ jsonrpc: "2.0", id, method, params }) }
      catch (err) { clearTimeout(timer); this.pending.delete(id); reject(err instanceof AcpError ? err : new AcpError({ code: "rpc_failed", message: String(err) })) }
    })
    if ("error" in msg) throw new AcpError({ code: "rpc_error", message: `ACP ${method} error: ${JSON.stringify(msg.error)}` })
    return isRecord(msg.result) ? msg.result : {}
  }

  sendPrompt(text: string): number {
    const rid = (this.seq += 1)
    this.promptId = rid; this.chunks.length = 0; this.status = "running"; this.active = true; this.settled = false; this.outcome = null; this.ended = false
    this.writeJson({ jsonrpc: "2.0", id: rid, method: "session/prompt", params: { sessionId: this.agentSid, prompt: [{ type: "text", text }] } })
    return rid
  }

  finish(outcome: string, reason: string | null = null): Promise<void> {
    return (this.finishPromise ??= this.doFinish(outcome, reason))
  }

  private async doFinish(outcome: string, reason: string | null): Promise<void> {
    if (this.ended) return
    this.ended = true; this.settled = true; this.active = false; this.status = outcome; this.outcome = outcome; this.updatedAt = Date.now() / 1000
    const finalText = this.chunks.join("").trim() || null, wasRunning = this.proc.exitCode === null
    safeEndStdin(this.proc)
    if ((wasRunning || isPidAlive(this.proc.pid)) && !this.killCalled) {
      this.killCalled = true
      await killProcessOrGroup(this.proc.pid, this.proc.exited, this.killPid, Boolean(this.killPid && wasRunning))
    }
    this.endedOut.push(buildJobEndedEvent({
      session: this.sid === "pending" ? null : this.sid, outcome, head: this.job?.head ?? null, final: finalText, reason,
      runner: this.runner, attempt: this.job?.attempt ?? null, kind: this.job?.kind ?? null, repo: this.job?.repo ?? null,
      ticket: this.job?.ticket ?? null, pr: this.job?.pr ?? null, model: jobModel(this.job)
    }))
    this.resolveDone()
  }

  toStatus(): AcpSessionStatus {
    return {
      sessionId: this.sid, status: this.status, active: this.active, settled: this.settled, title: this.job?.title ?? "",
      projectId: sOpt(this.job?.projectId ?? this.job?.project_id), updatedAt: this.updatedAt, runner: this.runner,
      outcome: this.outcome, head: this.job?.head ?? null, final: this.chunks.join("").trim() || null, isLive: this.active && !this.settled
    }
  }

  private appendUpdateLog(params: UnknownRecord): void {
    const line = `${JSON.stringify(params)}\n`
    if (this.logPath) { mkdirSync(this.logDir, { recursive: true }); appendFileSync(this.logPath, line, "utf8") }
    else this.pendingLogLines.push(line)
  }

  private handleMessage(msg: UnknownRecord): void {
    const method = msg.method, mid = msg.id, params = isRecord(msg.params) ? msg.params : {}
    if (method === "session/update" && isRecord(msg.params)) {
      this.appendUpdateLog(msg.params)
      const upd = isRecord(params.update) ? params.update : {}
      if (upd.sessionUpdate === "agent_message_chunk" && isRecord(upd.content) && typeof upd.content.text === "string") this.chunks.push(upd.content.text)
      this.updatedAt = Date.now() / 1000
      return
    }
    if (typeof method === "string" && mid !== undefined && mid !== null) {
      if (method.includes("permission")) {
        const opts = Array.isArray(params.options) ? params.options : []
        const allowPick = opts.find((o) => isRecord(o) && String(o.kind ?? "").toLowerCase().startsWith("allow")) ?? opts[0]
        const optionId = isRecord(allowPick) && typeof allowPick.optionId === "string" ? allowPick.optionId : "allow"
        this.writeJson({ jsonrpc: "2.0", id: mid, result: { outcome: { outcome: "selected", optionId } } })
      } else this.writeJson({ jsonrpc: "2.0", id: mid, error: { code: -32601, message: "not supported" } })
      return
    }
    if (typeof mid !== "number") return
    const waiter = this.pending.get(mid)
    if (waiter) { this.pending.delete(mid); waiter.resolve(msg); return }
    if (mid === this.promptId) {
      if ("error" in msg) void this.finish("failed", JSON.stringify(msg.error))
      else {
        const sr = typeof (isRecord(msg.result) ? msg.result.stopReason : "") === "string" ? String((msg.result as UnknownRecord).stopReason) : ""
        const mapped = STOP_OUTCOMES[sr]
        void this.finish(mapped ?? "failed", mapped ? null : `unexpected stopReason: ${sr}`)
      }
    }
  }

  private async readStdoutLoop(): Promise<void> {
    const reader = this.proc.stdout.getReader(), decoder = new TextDecoder()
    const parseAndHandle = (line: string) => {
      if (!line) return
      try { const p = JSON.parse(line); if (isRecord(p)) this.handleMessage(p) } catch {}
    }
    let buf = ""
    try {
      while (true) {
        const { value, done } = await reader.read()
        if (done) break
        buf += decoder.decode(value, { stream: true })
        for (let nl = buf.indexOf("\n"); nl !== -1; nl = buf.indexOf("\n")) { parseAndHandle(buf.slice(0, nl).trim()); buf = buf.slice(nl + 1) }
      }
      parseAndHandle((buf + decoder.decode()).trim())
    } catch {} finally { try { reader.releaseLock() } catch {} }

    const rc = await Promise.race([this.proc.exited, sleepMs(2000).then(() => this.proc.exitCode)])
    safeEndStdin(this.proc)
    const exitErr = new AcpError({ code: "rpc_failed", message: `agent exited (${String(rc)})` })
    for (const waiter of this.pending.values()) waiter.reject(exitErr)
    this.pending.clear()
    if (this.finishPromise) await this.finishPromise
    else if (!this.ended) await this.finish(this.stopRequested ? "stopped" : "failed", this.stopRequested ? "cancelled" : `agent exited (${String(rc)})`)
  }
}

export class ACPRunner {
  readonly name: string; readonly logDir: string
  private readonly registry: Record<string, AcpRunnerSpec>; private readonly timeoutMs: number
  private readonly isolateCommand?: (argv: Array<string>, cwd: string, job?: AcpJob | null) => Array<string>
  private readonly runnerHome?: string; private readonly killPid?: (pid: number) => Promise<void>
  private readonly baseEnv?: Record<string, string | undefined>; private readonly sessions = new Map<string, AcpSession>()
  private readonly ended: Array<JournalEvent> = []

  constructor(opts?: AcpRunnerOptions) {
    this.name = opts?.name ?? "acp"; this.registry = loadAcpRegistry(opts?.registry, opts?.configPath)
    this.logDir = opts?.logDir ? expandHome(opts.logDir) : DEFAULT_LOG_DIR; this.timeoutMs = Math.max(100, opts?.timeoutMs ?? 30_000)
    this.isolateCommand = opts?.isolateCommand; this.runnerHome = opts?.runnerHome; this.killPid = opts?.killPid; this.baseEnv = opts?.baseEnv
  }

  getSessionPid = (sid: string): number | null => this.sessions.get(sid)?.proc.pid ?? null
  getSessionMeta = (sid: string) => { const s = this.sessions.get(sid); return s ? { runner: s.runner, pid: s.proc.pid, cwd: s.cwd } : null }
  listAllPids = (): Array<number> => Array.from(this.sessions.values()).map((s) => s.proc.pid)
  hasLiveSession = (sid: string): boolean => { const s = this.sessions.get(sid); return Boolean(s && !s.settled) }

  private resolveRunner(job: AcpJob | null, runnerName?: string | null): readonly [string, AcpRunnerSpec] {
    const rawInst = jobModelInstance(job), mappedInst = normalizeRunnerAlias(rawInst)
    for (const c of [runnerName, job?.runner, isRecord(job?.extra) ? sOpt(job.extra.acp_runner) : null]) {
      if (typeof c === "string" && c in this.registry) {
        const spec = this.registry[c]!
        if (spec.enabled === false) throw new AcpError({ code: "runner_disabled", message: `ACP runner is disabled: ${c}` })
        return [c, spec]
      }
    }
    const explicit = sOpt(runnerName) ?? sOpt(job?.runner)
    if (explicit && explicit !== "t3" && explicit !== "acp") throw new AcpError({ code: "unknown_runner", message: `unknown ACP runner: ${explicit}` })
    for (const c of [mappedInst, rawInst, this.name]) {
      if (typeof c === "string" && c in this.registry && this.registry[c]!.enabled !== false) return [c, this.registry[c]!]
    }
    const isEnabled = (k: string) => Boolean(this.registry[k] && this.registry[k]!.enabled !== false)
    const fallback = (isGateJob(job) && isEnabled("codex")) ? "codex" : isEnabled("claude") ? "claude" : Object.keys(this.registry).find(isEnabled)
    if (!fallback) throw new AcpError({ code: "unknown_runner", message: "no enabled ACP runners configured" })
    return [fallback, this.registry[fallback]!]
  }

  private requireSession(sessionId: string, code = "unknown_session"): AcpSession {
    const sid = validSessionId(sessionId)
    if (!sid) throw new AcpError({ code: "invalid_session_id", message: "invalid session id" })
    const sess = this.sessions.get(sid)
    if (!sess) throw new AcpError({ code, message: `unknown session: ${sid}` })
    return sess
  }

  private async openSession(job: AcpJob | null, opts?: { readonly runnerName?: string | null; readonly externalSessionId?: string | null; readonly cwd?: string | null }): Promise<AcpSession> {
    const [runnerName, spec] = this.resolveRunner(job, opts?.runnerName)
    const explicitCwd = sOpt(opts?.cwd) ?? jobCwd(job)
    const launch = buildAcpLaunchCommand(spec, job, { isolateCommand: this.isolateCommand, runnerHome: this.runnerHome, baseEnv: this.baseEnv, defaultCwd: explicitCwd ?? process.cwd() })
    const work = explicitCwd ?? (this.isolateCommand ? process.cwd() : launch.cwd) ?? process.cwd()
    mkdirSync(this.logDir, { recursive: true })

    let proc: AcpSubprocess
    try {
      proc = Bun.spawn(launch.argv, { cwd: launch.cwd, env: launch.env, stdin: "pipe", stdout: "pipe", stderr: "ignore", detached: true } as Bun.SpawnOptions.OptionsObject<"pipe", "pipe", "ignore"> & { detached?: boolean }) as AcpSubprocess
    } catch (err) {
      throw new AcpError({ code: "launch_failed", message: `failed spawning ACP runner ${runnerName}: ${errMsg(err)}` })
    }

    const sess = new AcpSession("pending", runnerName, proc, this.logDir, job, work, this.ended, this.killPid)
    try {
      await sess.rpc("initialize", { protocolVersion: 1, clientCapabilities: { fs: { readTextFile: false, writeTextFile: false }, terminal: false } }, this.timeoutMs)
      const res = await sess.rpc("session/new", { cwd: work, mcpServers: [] }, this.timeoutMs)
      const agentSid = validSessionId(res.sessionId)
      if (!agentSid) throw new AcpError({ code: "missing_thread_id_in_launch_response", message: "missing valid sessionId from ACP agent" })
      sess.bindSessionId((opts?.externalSessionId ? validSessionId(opts.externalSessionId) : null) ?? agentSid, agentSid)
      const wantMode = sOpt(spec.mode), modes = isRecord(res.modes) ? res.modes : {}
      if (wantMode && modes.currentModeId !== wantMode) {
        try { await sess.rpc("session/set_mode", { sessionId: agentSid, modeId: wantMode }, this.timeoutMs) }
        catch (err) { if (!(err instanceof AcpError && err.message.includes("-32601"))) throw err }
      }
    } catch (err) {
      sess.ended = true; safeEndStdin(proc)
      await killProcessOrGroup(proc.pid, proc.exited, this.killPid, Boolean(this.killPid))
      await Promise.race([sess.readerDone, sleepMs(500)])
      throw err
    }
    this.sessions.set(sess.sid, sess)
    return sess
  }

  async start(job: AcpJob, opts?: { readonly externalSessionId?: string | null }): Promise<string> {
    const sess = await this.openSession(job, { externalSessionId: opts?.externalSessionId })
    sess.sendPrompt(job.brief)
    return sess.sid
  }
  send = (sid: string, text: string, reqId?: string | null): string => reqId ?? String(this.requireSession(sid).sendPrompt(text))
  status = (sid: string): AcpSessionStatus => this.requireSession(sid, "status_failed").toStatus()
  list = (): Record<string, AcpSessionStatus> => Object.fromEntries(Array.from(this.sessions.entries()).filter(([, s]) => !s.settled).map(([k, s]) => [k, s.toStatus()]))
  drainEnded = (): Array<JournalEvent> => this.ended.splice(0)

  async stop(sessionId: string): Promise<string> {
    const sess = this.requireSession(sessionId)
    sess.stopRequested = true
    const running = sess.proc.exitCode === null
    if (running) {
      try { sess.writeJson({ jsonrpc: "2.0", method: "session/cancel", params: { sessionId: sess.agentSid } }) } catch {}
      await Promise.race([sess.donePromise, sleepMs(500)])
    }
    safeEndStdin(sess.proc)
    if (!sess.killCalled && (running || this.killPid)) {
      sess.killCalled = true
      await killProcessOrGroup(sess.proc.pid, sess.proc.exited, this.killPid, Boolean(this.killPid))
    }
    await Promise.race([sess.readerDone, sleepMs(500)])
    await sess.finish("stopped", "cancelled")
    return "stopped"
  }

  async close(): Promise<void> {
    for (const [sid, sess] of this.sessions.entries()) {
      if (sess.proc.exitCode === null) await this.stop(sid)
      else { safeEndStdin(sess.proc); await Promise.race([sess.readerDone, sleepMs(500)]) }
    }
  }
}

let inboxSeq = 0
const nextInboxTs = (): string => `${Date.now()}-${String((inboxSeq = (inboxSeq + 1) % 10_000)).padStart(4, "0")}`

const readSupervisorSessions = (statePath: string): Record<string, UnknownRecord> => {
  if (!existsSync(statePath)) return {}
  try {
    const parsed = JSON.parse(readFileSync(statePath, "utf8"))
    if (!isRecord(parsed) || !isRecord(parsed.sessions)) return {}
    return Object.fromEntries(Object.entries(parsed.sessions).filter(([, v]) => isRecord(v)).map(([k, v]) => [k, { ...(v as UnknownRecord) }]))
  } catch { return {} }
}

export function makeAcpAdapter(opts?: { readonly stateDir?: string; readonly inboxDir?: string; readonly statePath?: string; readonly runnerName?: string }): T3Adapter {
  const stateDir = opts?.stateDir ? expandHome(opts.stateDir) : DEFAULT_STATE_DIR
  const inboxDir = opts?.inboxDir ? expandHome(opts.inboxDir) : path.join(stateDir, "acp-inbox")
  const statePath = opts?.statePath ? expandHome(opts.statePath) : path.join(stateDir, "acp-supervisor.json")
  const defaultRunner = sOpt(opts?.runnerName) ?? undefined

  const readStatusMap = (): Record<string, T3SessionStatus> => {
    const out: Record<string, T3SessionStatus> = {}
    for (const [rawSid, rec] of Object.entries(readSupervisorSessions(statePath))) {
      const sid = validSessionId(rawSid); if (!sid) continue
      const pid = typeof rec.pid === "number" ? rec.pid : 0, alive = pid > 1 ? isPidAlive(pid) : true
      out[sid] = { sessionId: sid, status: alive ? "running" : "dead", active: alive, settled: false, title: sOpt(rec.title) ?? "", projectId: null, updatedAt: typeof rec.started_at === "number" ? rec.started_at : null, runner: sOpt(rec.runner) ?? defaultRunner ?? "acp", isLive: alive }
    }
    if (existsSync(inboxDir)) {
      for (const file of readdirSync(inboxDir).filter((f) => f.startsWith("job-") && f.endsWith(".json")).sort()) {
        try {
          const env = JSON.parse(readFileSync(path.join(inboxDir, file), "utf8"))
          if (!isRecord(env) || env.type !== "start") continue
          const sid = validSessionId(env.sessionId); if (!sid || sid in out) continue
          out[sid] = { sessionId: sid, status: "queued", active: true, settled: false, title: sOpt(env.title) ?? "", projectId: null, updatedAt: typeof env.enqueuedAt === "number" ? env.enqueuedAt : null, runner: sOpt(env.runner) ?? defaultRunner ?? "acp", isLive: true }
        } catch {}
      }
    }
    return out
  }

  return {
    name: "acp",
    async start(req) {
      const sessionId = `acp-${sha256Hex(req.attempt).slice(0, 16)}`
      const safeAttempt = req.attempt.replace(/[^A-Za-z0-9._-]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 80) || "job"
      const reqExtra = req as UnknownRecord
      atomicWriteJsonSync(path.join(inboxDir, `job-${safeAttempt}-${nextInboxTs()}.json`), {
        type: "start", sessionId, attempt: req.attempt, kind: req.kind ?? "build", title: req.title, brief: req.brief,
        ...(defaultRunner ? { runner: defaultRunner } : {}), repo: req.repo ?? null, ticket: req.ticket ?? null, pr: req.pr ?? null,
        head: req.head ?? null, cwd: req.cwd ?? null, base: req.base ?? null, branch: req.branch ?? null, checkout: req.checkout ?? null,
        allowedPaths: req.allowedPaths ? [...req.allowedPaths] : null, uiVisual: Boolean(req.uiVisual),
        ...(sOpt(reqExtra.checkpointBundlePath) ? { checkpointBundlePath: sOpt(reqExtra.checkpointBundlePath) } : {}),
        ...(sOpt(reqExtra.resumeFromCheckpointId) ? { resumeFromCheckpointId: sOpt(reqExtra.resumeFromCheckpointId) } : {}),
        ...(isRecord(reqExtra.serviceEnv) ? { serviceEnv: reqExtra.serviceEnv } : {}),
        modelSelection: req.modelSelection ?? null, workspaceStrategy: req.workspaceStrategy ?? null, enqueuedAt: Date.now() / 1000
      })
      return sessionId
    },
    async list() { return readStatusMap() },
    async status(sessionId) {
      const sid = validSessionId(sessionId); if (!sid) throw new Error("invalid session id")
      const hit = readStatusMap()[sid]; if (!hit) throw new Error(`unknown ACP session: ${sid}`); return hit
    },
    async send(sessionId, text, requestId) {
      const sid = validSessionId(sessionId); if (!sid) throw new Error("invalid session id")
      atomicWriteJsonSync(path.join(inboxDir, `send-${sid}-${nextInboxTs()}.json`), { type: "send", sessionId: sid, text, requestId: requestId ?? null, enqueuedAt: Date.now() / 1000 })
      return requestId ?? "queued"
    },
    async stop(sessionId) {
      const sid = validSessionId(sessionId); if (!sid) throw new Error("invalid session id")
      atomicWriteJsonSync(path.join(inboxDir, `stop-${sid}-${nextInboxTs()}.json`), { type: "stop", sessionId: sid, enqueuedAt: Date.now() / 1000 })
      return "stopping"
    }
  }
}

const supervisorFailEvent = (sid: string | null, meta: UnknownRecord, reason: string): JournalEvent =>
  buildJobEndedEvent({
    session: sid, outcome: "failed", head: sOpt(meta.head), reason, runner: sOpt(meta.runner) ?? "claude",
    attempt: sOpt(meta.attempt), kind: sOpt(meta.kind), repo: sOpt(meta.repo), ticket: asPosInt(meta.ticket),
    pr: asPosInt(meta.pr), model: sOpt(meta.model), actor: "acp-supervisor"
  })

export class ACPSupervisor {
  readonly name = "acp-supervisor"; readonly statePath: string; readonly inboxDir: string
  readonly logDir: string; readonly journalPath: string; readonly runner: ACPRunner
  private readonly killPid?: (pid: number) => Promise<void>; private readonly workspaceHooks?: AcpWorkspaceHooks
  private readonly records = new Map<string, SessionRecord>()

  constructor(opts?: AcpSupervisorOptions) {
    const stateDir = opts?.stateDir ? expandHome(opts.stateDir) : DEFAULT_STATE_DIR
    this.statePath = opts?.statePath ? expandHome(opts.statePath) : path.join(stateDir, "acp-supervisor.json")
    this.inboxDir = opts?.inboxDir ? expandHome(opts.inboxDir) : path.join(stateDir, "acp-inbox")
    this.logDir = opts?.logDir ? expandHome(opts.logDir) : DEFAULT_LOG_DIR
    this.journalPath = expandHome(opts?.journalPath ?? opts?.journalDir ?? DEFAULT_JOURNAL_DIR)
    this.killPid = opts?.killPid; this.workspaceHooks = opts?.workspaceHooks
    this.runner = new ACPRunner({ name: "acp", registry: opts?.registry, configPath: opts?.configPath, logDir: this.logDir, timeoutMs: opts?.timeoutMs, isolateCommand: opts?.isolateCommand, runnerHome: opts?.runnerHome, killPid: opts?.killPid, baseEnv: opts?.baseEnv })
  }

  loadState = (): Record<string, UnknownRecord> => readSupervisorSessions(this.statePath)
  private saveState(): void {
    atomicWriteJsonSync(this.statePath, { version: 1, supervisor_pid: process.pid, updated_at: Date.now() / 1000, sessions: Object.fromEntries(this.records.entries()) })
  }

  private recordSession(sid: string, job: AcpJob | null, prep?: PreparedAcpWorktree): void {
    const live = this.runner.getSessionMeta(sid)
    this.records.set(sid, {
      session_id: sid, runner: live?.runner ?? job?.runner ?? "claude", pid: live?.pid ?? 0,
      cwd: (job ? jobCwd(job) : null) ?? live?.cwd ?? null, attempt: job?.attempt ?? null, kind: job?.kind ?? null,
      repo: job?.repo ?? null, ticket: job?.ticket ?? null, pr: job?.pr ?? null, head: job?.head ?? null,
      model: job ? jobModel(job) : null, title: job?.title ?? null, started_at: Date.now() / 1000,
      ...(prep ? { base_sha: prep.baseSha, base_branch: prep.baseBranch, target_branch: prep.targetBranch, checkout: prep.checkout, allowed_paths: job?.allowedPaths ?? null, ui_visual: Boolean(job?.uiVisual), is_gate: prep.isGate } : {})
    })
  }

  private appendValidatedEvent(ev: JournalEvent): Promise<JournalEvent> {
    const ts = typeof ev.ts === "number" && Number.isFinite(ev.ts) ? ev.ts : Date.now() / 1000
    return Effect.runPromise(appendEvent(journalTargetFile(this.journalPath, ts), ev))
  }

  async start(job: AcpJob, opts?: { readonly externalSessionId?: string | null }): Promise<string> {
    let effectiveJob = job, prep: PreparedAcpWorktree | undefined
    if (this.workspaceHooks?.prepare && sOpt(job.repo)) {
      prep = await this.workspaceHooks.prepare(job)
      effectiveJob = { ...job, cwd: prep.worktree, brief: `${job.brief}${prep.promptSuffix}` }
    }
    const sid = await this.runner.start(effectiveJob, opts)
    this.recordSession(sid, effectiveJob, prep)
    this.saveState()
    return sid
  }

  send = (sid: string, text: string, requestId?: string | null): string => this.runner.send(sid, text, requestId)
  status = (sid: string): AcpSessionStatus => this.runner.status(sid)
  list = (): Record<string, AcpSessionStatus> => this.runner.list()

  async poll(): Promise<Array<JournalEvent>> {
    const ended = this.runner.drainEnded()
    if (ended.length === 0) return []
    const rows: Array<JournalEvent> = []
    for (const ev of ended) {
      const data = isRecord(ev.data) ? ev.data : {}, sid = sOpt(data.session) ?? sOpt(ev.thread), rec = sid ? this.records.get(sid) : undefined
      try {
        if (this.workspaceHooks?.deliver && rec?.base_sha && rec.checkout && rec.cwd) {
          const meta: AcpDeliveryMeta = {
            sessionId: rec.session_id, runner: rec.runner, attempt: rec.attempt, kind: rec.kind, repo: rec.repo,
            ticket: rec.ticket, pr: rec.pr, head: rec.head, model: rec.model, title: rec.title, worktree: rec.cwd,
            checkout: rec.checkout, baseSha: rec.base_sha, baseBranch: rec.base_branch ?? "main",
            targetBranch: rec.target_branch ?? `acp/${rec.session_id}`, allowedPaths: rec.allowed_paths ?? null,
            uiVisual: Boolean(rec.ui_visual), isGate: Boolean(rec.is_gate)
          }
          try {
            const delivered = await this.workspaceHooks.deliver(meta, ev)
            rows.push(await this.appendValidatedEvent(delivered.event))
            for (const extraEv of delivered.extraEvents) rows.push(await this.appendValidatedEvent(extraEv))
          } catch (err) {
            rows.push(await this.appendValidatedEvent(supervisorFailEvent(rec.session_id, rec as unknown as UnknownRecord, `delivery_error:${errMsg(err)}`)))
          }
        } else rows.push(await this.appendValidatedEvent(ev))
      } finally {
        if (this.workspaceHooks?.cleanup && rec?.cwd) await this.workspaceHooks.cleanup(rec.cwd).catch(() => {})
      }
      if (sid) this.records.delete(sid)
    }
    this.saveState()
    return rows
  }

  async failStaleSessions(): Promise<AcpStaleCleanupResult> {
    const failed: Array<string> = [], appended: Array<JournalEvent> = []
    for (const [sid, meta] of Object.entries(this.loadState())) {
      if (this.runner.hasLiveSession(sid)) continue
      if (isPidAlive(meta.pid)) await killProcessOrGroup(meta.pid, undefined, this.killPid, Boolean(this.killPid))
      const staleCwd = sOpt(meta.cwd)
      if (this.workspaceHooks?.cleanup && staleCwd) await this.workspaceHooks.cleanup(staleCwd).catch(() => {})
      appended.push(await this.appendValidatedEvent(supervisorFailEvent(sid, meta, "supervisor_restarted")))
      failed.push(sid)
    }
    this.records.clear(); this.saveState()
    return { failed, events: appended }
  }

  async drainInbox(): Promise<Array<JournalEvent>> {
    if (!existsSync(this.inboxDir)) return []
    const files = readdirSync(this.inboxDir).filter((n) => n.endsWith(".json") && !n.startsWith(".")).sort()
    const emitted: Array<JournalEvent> = []
    for (const name of files) {
      const srcPath = path.join(this.inboxDir, name), procPath = path.join(this.inboxDir, `.${name}.processing`)
      try { renameSync(srcPath, procPath) } catch { continue }
      let envelope: UnknownRecord | null = null
      try { const p = JSON.parse(readFileSync(procPath, "utf8")); if (isRecord(p)) envelope = p } catch {}
      finally { try { unlinkSync(procPath) } catch {} }
      if (!envelope) continue

      const kind = sOpt(envelope.type), sid = validSessionId(envelope.sessionId)
      if (kind === "start") {
        const job: AcpJob = {
          attempt: sOpt(envelope.attempt) ?? sid ?? `acp:${Date.now()}`, kind: sOpt(envelope.kind) ?? "build",
          title: sOpt(envelope.title) ?? sOpt(envelope.attempt) ?? "acp job", brief: typeof envelope.brief === "string" ? envelope.brief : "",
          runner: sOpt(envelope.runner) ?? undefined, repo: sOpt(envelope.repo), ticket: asPosInt(envelope.ticket), pr: asPosInt(envelope.pr),
          head: sOpt(envelope.head), cwd: sOpt(envelope.cwd), base: sOpt(envelope.base), branch: sOpt(envelope.branch), checkout: sOpt(envelope.checkout),
          allowedPaths: Array.isArray(envelope.allowedPaths) ? envelope.allowedPaths.filter((x): x is string => typeof x === "string") : null,
          uiVisual: Boolean(envelope.uiVisual), checkpointBundlePath: sOpt(envelope.checkpointBundlePath), resumeFromCheckpointId: sOpt(envelope.resumeFromCheckpointId),
          serviceEnv: isRecord(envelope.serviceEnv) ? (envelope.serviceEnv as Readonly<Record<string, string>>) : null,
          modelSelection: isRecord(envelope.modelSelection) ? envelope.modelSelection : null
        }
        try { await this.start(job, { externalSessionId: sid }) }
        catch (err) { emitted.push(await this.appendValidatedEvent(supervisorFailEvent(sid, { ...job, runner: job.runner ?? "acp", model: jobModel(job) }, errMsg(err)))) }
      } else if (kind === "send" && sid && typeof envelope.text === "string" && envelope.text) {
        try { this.send(sid, envelope.text, sOpt(envelope.requestId)) } catch {}
      } else if (kind === "stop" && sid) {
        try { await this.runner.stop(sid) } catch {}
      }
    }
    return emitted
  }

  async stop(sessionId?: string): Promise<string> {
    if (sessionId !== undefined) { const res = await this.runner.stop(sessionId); await this.poll(); return res }
    const pids = new Set<number>([...Array.from(this.records.values()).map((r) => r.pid), ...this.runner.listAllPids()])
    await this.runner.close()
    for (const pid of pids) await killProcessOrGroup(pid, undefined, this.killPid)
    await this.poll()
    if (this.records.size > 0) { this.records.clear(); this.saveState() }
    return "stopped"
  }
}

export async function serveAcpSupervisor(opts?: AcpSupervisorServeOptions): Promise<AcpStaleCleanupResult> {
  const supervisor = new ACPSupervisor(opts), stale = await supervisor.failStaleSessions(), intervalMs = Math.max(50, opts?.pollIntervalMs ?? 500)
  let stopping = Boolean(opts?.signal?.aborted)
  const onStop = () => { stopping = true }
  process.on("SIGINT", onStop); process.on("SIGTERM", onStop); opts?.signal?.addEventListener("abort", onStop, { once: true })
  try {
    while (!stopping) {
      const batch = [...(await supervisor.drainInbox()), ...(await supervisor.poll())]
      if (batch.length > 0) opts?.onPoll?.(batch)
      await new Promise<void>((resolve) => {
        if (stopping) return resolve()
        const wake = () => { clearTimeout(timer); resolve() }
        const timer = setTimeout(() => { opts?.signal?.removeEventListener("abort", wake); resolve() }, intervalMs)
        opts?.signal?.addEventListener("abort", wake, { once: true })
      })
    }
  } finally {
    process.off("SIGINT", onStop); process.off("SIGTERM", onStop)
    await supervisor.stop()
  }
  return stale
}
