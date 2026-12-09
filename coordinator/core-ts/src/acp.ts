import {
  appendFileSync,
  closeSync,
  existsSync,
  fsyncSync,
  mkdirSync,
  openSync,
  readFileSync,
  renameSync,
  statSync,
  unlinkSync,
  writeFileSync
} from "node:fs"
import os from "node:os"
import path from "node:path"
import { Effect, Schema } from "effect"
import { JOURNAL_SCHEMA_VERSION, type JournalEvent } from "./events.generated"
import { journalTargetFile, validSessionId } from "./shell"
import { asPosInt, isRecord, normRow, sOpt, type UnknownRecord } from "./util"

export class AcpError extends Schema.TaggedError<AcpError>()("AcpError", {
  code: Schema.String,
  message: Schema.String
}) {}

export interface AcpRunnerSpec {
  readonly command: string | ReadonlyArray<string>
  readonly args?: ReadonlyArray<string>
  readonly env?: Readonly<Record<string, string>>
  readonly mode?: string
  readonly default_model?: string
  readonly auth?: string
  readonly enabled?: boolean
  readonly note?: string
  readonly manifest?: UnknownRecord
}

export interface AcpJob {
  readonly attempt: string
  readonly kind: string
  readonly title: string
  readonly brief: string
  readonly runner?: string
  readonly repo?: string | null
  readonly ticket?: number | null
  readonly pr?: number | null
  readonly head?: string | null
  readonly projectId?: string | null
  readonly project_id?: string | null
  readonly modelSelection?: UnknownRecord | null
  readonly model_selection?: UnknownRecord | null
  readonly workspace?: string
  readonly taskType?: string | null
  readonly task_type?: string | null
  readonly cwd?: string | null
  readonly extra?: UnknownRecord
}

export interface AcpSessionStatus {
  readonly sessionId: string
  readonly status: string
  readonly active: boolean
  readonly settled: boolean
  readonly title: string
  readonly projectId: string | null
  readonly updatedAt: number
  readonly runner: string
  readonly outcome: string | null
  readonly head: string | null
  readonly final: string | null
  readonly isLive: boolean
}

export interface BuildAcpLaunchOptions {
  readonly sshBin?: string
  readonly isolateCommand?: (argv: Array<string>, cwd: string) => Array<string>
  readonly baseEnv?: Record<string, string | undefined>
  readonly defaultCwd?: string
}

export interface AcpLaunchCommand {
  readonly argv: Array<string>
  readonly cwd: string | undefined
  readonly env: Record<string, string>
  readonly remote: boolean
}

export interface AcpRunnerOptions {
  readonly name?: string
  readonly registry?: Readonly<Record<string, AcpRunnerSpec>>
  readonly configPath?: string
  readonly logDir?: string
  readonly sshBin?: string
  readonly timeoutMs?: number
  readonly isolateCommand?: (argv: Array<string>, cwd: string) => Array<string>
  readonly baseEnv?: Record<string, string | undefined>
}

export interface AcpSupervisorOptions extends AcpRunnerOptions {
  readonly statePath?: string
  readonly stateDir?: string
  readonly journalPath?: string
  readonly journalDir?: string
}

export interface AcpSupervisorServeOptions extends AcpSupervisorOptions {
  readonly pollIntervalMs?: number
  readonly signal?: AbortSignal
  readonly onPoll?: (events: Array<JournalEvent>) => void
}

export interface AcpReconcileResult {
  readonly reattached: Array<string>
  readonly failed: Array<string>
  readonly events: Array<JournalEvent>
}

interface SessionRecord {
  readonly session_id: string
  readonly runner: string
  readonly pid: number
  readonly cwd: string | null
  readonly attempt: string | null
  readonly kind: string | null
  readonly repo: string | null
  readonly ticket: number | null
  readonly pr: number | null
  readonly head: string | null
  readonly model: string | null
  readonly title: string | null
  readonly started_at: number
  readonly prompt?: string
}

export const DEFAULT_ACP_CONFIG_PATH = path.resolve(import.meta.dir, "../../config/acp_runners.json")
export const DEFAULT_LOG_DIR = path.join(os.homedir(), "Library", "Logs", "coordinator", "sessions")
export const DEFAULT_STATE_DIR = path.join(os.homedir(), ".local", "state", "coordinator")
export const DEFAULT_JOURNAL_DIR = process.env.COORD_JOURNAL_DIR ?? path.join(DEFAULT_STATE_DIR, "journal")

const SENSITIVE_ENV_RE = /(?:API_KEY|TOKEN|SECRET|^ANTHROPIC_|^OPENAI_|^GEMINI_|^GOOGLE_API|^CODEX_API)/i
const SAFE_HOST_RE = /^[A-Za-z0-9._-]+$/
const SAFE_ARG_RE = /^[A-Za-z0-9_./:@%+=,-]+$/
const REVIEW_KINDS = new Set(["gate", "review", "prereview", "vote"])
const OUTCOMES = new Set(["finished", "failed", "stopped", "refused", "max_tokens"])
const STOP_OUTCOMES: Readonly<Record<string, string>> = {
  end_turn: "finished",
  cancelled: "stopped",
  canceled: "stopped",
  max_tokens: "max_tokens",
  refused: "refused"
}

export const DEFAULT_ACP_REGISTRY: Readonly<Record<string, AcpRunnerSpec>> = {
  antigravity: {
    command: ["~/.local/opt/agy-acp/current/agy_acp_server.par"],
    env: { ANTIGRAVITY_HARNESS_PATH: "~/.local/opt/agy-acp/current/localharness_external" },
    mode: "yolo",
    default_model: "gemini-4-neon-high"
  },
  claude: {
    command: ["claude-agent-acp"],
    mode: "bypassPermissions",
    default_model: "opus"
  },
  cursor: {
    command: ["cursor-agent", "--force", "acp"],
    default_model: "gemini-4-neon"
  },
  codex: {
    command: ["codex-acp"],
    mode: "agent-full-access",
    default_model: "gpt-6.2-sol[high]",
    enabled: false
  }
}

export const expandHome = (value: string): string => {
  if (value === "~") return os.homedir()
  if (value.startsWith("~/")) return path.join(os.homedir(), value.slice(2))
  return value
}

const isGateJob = (job?: AcpJob | null): boolean => {
  if (!job) return false
  const kind = (sOpt(job.kind) ?? "").toLowerCase()
  const taskType = (sOpt(job.taskType ?? job.task_type) ?? "").toLowerCase()
  return REVIEW_KINDS.has(kind) || taskType === "review"
}

const isIosJob = (job?: AcpJob | null): boolean => {
  if (!job) return false
  const taskType = (sOpt(job.taskType ?? job.task_type) ?? "").toLowerCase()
  return taskType === "ios" || job.extra?.host === "m1" || job.workspace === "m1"
}

const jobModel = (job?: AcpJob | null): string | null => {
  const sel = job?.modelSelection ?? job?.model_selection
  return isRecord(sel) ? sOpt(sel.model) : null
}

const jobModelInstance = (job?: AcpJob | null): string | null => {
  const sel = job?.modelSelection ?? job?.model_selection
  return isRecord(sel) ? sOpt(sel.instanceId) : null
}

const jobProjectId = (job?: AcpJob | null): string | null => sOpt(job?.projectId ?? job?.project_id)

const jobCwd = (job?: AcpJob | null): string | null =>
  sOpt(job?.cwd) ?? (isRecord(job?.extra) ? sOpt(job.extra.cwd) ?? sOpt(job.extra.workdir) : null)

const isDir = (dirPath: string): boolean => {
  try {
    return statSync(dirPath).isDirectory()
  } catch {
    return false
  }
}

export const isPidAlive = (pid: unknown): pid is number => {
  if (typeof pid !== "number" || !Number.isInteger(pid) || pid <= 1) return false
  try {
    process.kill(pid, 0)
    return true
  } catch (err) {
    return (err as NodeJS.ErrnoException)?.code === "EPERM"
  }
}

const sleepMs = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms))

async function killProcessOrGroup(pid: unknown, exitedPromise?: Promise<number>): Promise<void> {
  if (!isPidAlive(pid) || pid === process.pid) return
  for (const [sig, waitMs] of [
    ["SIGTERM", 500],
    ["SIGKILL", 1000]
  ] as const) {
    if (!isPidAlive(pid)) return
    let sentGroup = false
    try {
      process.kill(-pid, sig)
      sentGroup = true
    } catch {
      // Child may not be a process-group leader (e.g. external pid); fall back to single pid.
    }
    if (!sentGroup) {
      try {
        process.kill(pid, sig)
      } catch {
        return
      }
    }
    const deadline = Date.now() + waitMs
    while (Date.now() < deadline) {
      if (!isPidAlive(pid)) return
      if (exitedPromise) {
        const done = await Promise.race([exitedPromise.then(() => true), sleepMs(20).then(() => false)])
        if (done) return
      } else {
        await sleepMs(20)
      }
    }
  }
}

export function loadAcpRegistry(
  registryOverride?: Readonly<Record<string, AcpRunnerSpec>>,
  configPath?: string
): Record<string, AcpRunnerSpec> {
  const merged: Record<string, AcpRunnerSpec> = { ...DEFAULT_ACP_REGISTRY }
  const cfgPath = configPath !== undefined ? expandHome(configPath) : DEFAULT_ACP_CONFIG_PATH
  if (configPath !== undefined || existsSync(cfgPath)) {
    let parsed: unknown
    try {
      parsed = JSON.parse(readFileSync(cfgPath, "utf8"))
    } catch (err) {
      throw new AcpError({
        code: "config_error",
        message: `failed loading ACP runner config: ${err instanceof Error ? err.message : String(err)}`
      })
    }
    const rawEntries = isRecord(parsed) && isRecord(parsed.runners) ? parsed.runners : parsed
    if (!isRecord(rawEntries)) {
      throw new AcpError({ code: "config_error", message: "invalid ACP runner config shape" })
    }
    for (const [key, val] of Object.entries(rawEntries)) {
      if (isRecord(val)) merged[key] = val as unknown as AcpRunnerSpec
    }
  }
  if (registryOverride) {
    for (const [key, val] of Object.entries(registryOverride)) {
      merged[key] = { ...val }
    }
  }
  return merged
}

export function cleanAcpEnv(
  spec: AcpRunnerSpec,
  job?: AcpJob | null,
  baseEnv: Record<string, string | undefined> = process.env
): Record<string, string> {
  const env: Record<string, string> = {}
  for (const [k, v] of Object.entries(baseEnv)) {
    if (v === undefined || k === "COORDINATOR_ROLE" || SENSITIVE_ENV_RE.test(k)) continue
    env[k] = v
  }
  if (isRecord(spec.env)) {
    for (const [k, v] of Object.entries(spec.env)) {
      if (typeof v !== "string" && typeof v !== "number") continue
      if (k === "COORDINATOR_ROLE" || SENSITIVE_ENV_RE.test(k)) continue
      env[k] = expandHome(String(v))
    }
  }
  if (isGateJob(job)) {
    env.COORDINATOR_ROLE = "gate"
  }
  return env
}

export function buildAcpLaunchCommand(
  spec: AcpRunnerSpec,
  job?: AcpJob | null,
  opts?: BuildAcpLaunchOptions
): AcpLaunchCommand {
  const rawCmd = spec.command
  const cmdParts: Array<string> = Array.isArray(rawCmd)
    ? rawCmd.map((x) => expandHome(String(x)))
    : typeof rawCmd === "string" && rawCmd.trim()
      ? [expandHome(rawCmd.trim())]
      : []
  const argParts = Array.isArray(spec.args) ? spec.args.map((x) => expandHome(String(x))) : []
  const baseArgv = [...cmdParts, ...argParts]
  if (baseArgv.length === 0) {
    throw new AcpError({ code: "launch_failed", message: "missing ACP runner command" })
  }

  const env = cleanAcpEnv(spec, job, opts?.baseEnv)

  if (isIosJob(job)) {
    const rawHost = job?.extra?.host
    const host = typeof rawHost === "string" && rawHost.trim() ? rawHost.trim() : "m1"
    if (host.startsWith("-") || !SAFE_HOST_RE.test(host)) {
      throw new AcpError({ code: "invalid_args", message: "invalid ssh host" })
    }
    const renvPairs: Array<readonly [string, string]> = []
    if (isRecord(spec.env)) {
      for (const [k, v] of Object.entries(spec.env)) {
        if ((typeof v !== "string" && typeof v !== "number") || SENSITIVE_ENV_RE.test(k) || k === "COORDINATOR_ROLE") continue
        renvPairs.push([k, expandHome(String(v))])
      }
    }
    if (isGateJob(job)) {
      renvPairs.push(["COORDINATOR_ROLE", "gate"])
    }
    for (const part of baseArgv) {
      if (!SAFE_ARG_RE.test(part)) {
        throw new AcpError({ code: "invalid_args", message: "unsafe remote argument" })
      }
    }
    for (const [k, v] of renvPairs) {
      if (!SAFE_ARG_RE.test(k) || !SAFE_ARG_RE.test(v)) {
        throw new AcpError({ code: "invalid_args", message: "unsafe remote argument" })
      }
    }
    const renv = renvPairs.map(([k, v]) => `${k}=${v}`)
    const sshBin = opts?.sshBin ?? "ssh"
    return {
      argv: [sshBin, host, ...(renv.length > 0 ? ["env", ...renv] : []), ...baseArgv],
      cwd: undefined,
      env,
      remote: true
    }
  }

  const candidateCwd = jobCwd(job) ?? sOpt(opts?.defaultCwd)
  const localCwd = candidateCwd && isDir(candidateCwd) ? candidateCwd : undefined
  const hookCwd = localCwd ?? sOpt(opts?.defaultCwd) ?? process.cwd()
  const finalArgv = opts?.isolateCommand ? opts.isolateCommand(baseArgv, hookCwd) : baseArgv
  if (finalArgv.length === 0) {
    throw new AcpError({ code: "launch_failed", message: "isolated ACP command is empty" })
  }
  return { argv: finalArgv, cwd: localCwd, env, remote: false }
}

export function buildJobEndedEvent(input: {
  readonly session: string | null
  readonly outcome: string
  readonly head?: string | null
  readonly final?: string | null
  readonly reason?: string | null
  readonly runner?: string
  readonly attempt?: string | null
  readonly kind?: string | null
  readonly repo?: string | null
  readonly ticket?: number | null
  readonly pr?: number | null
  readonly model?: string | null
  readonly ts?: number
  readonly actor?: string
}): JournalEvent {
  const effOutcome = OUTCOMES.has(input.outcome) ? input.outcome : "failed"
  const runnerName = sOpt(input.runner) ?? "acp"
  const data: UnknownRecord = {
    session: input.session,
    outcome: effOutcome,
    head: input.head ?? null,
    final: input.final ?? null,
    runner: runnerName
  }
  if (input.reason) data.reason = input.reason
  const row = normRow(
    {
      v: JOURNAL_SCHEMA_VERSION,
      event: "job_ended",
      actor: sOpt(input.actor) ?? "acp",
      repo: input.repo ?? null,
      ticket: input.ticket ?? null,
      pr: input.pr ?? null,
      head: input.head ?? null,
      thread: validSessionId(input.session),
      attempt: input.attempt ?? null,
      kind: input.kind ?? null,
      model: input.model ?? null,
      data
    },
    input.ts ?? Date.now() / 1000,
    sOpt(input.actor) ?? "acp"
  )
  return row as unknown as JournalEvent
}

interface PendingRpc {
  readonly resolve: (msg: UnknownRecord) => void
  readonly reject: (err: AcpError) => void
}

type AcpSubprocess = Bun.Subprocess<"pipe", "pipe", "ignore">

class AcpSession {
  sid: string
  logPath: string | null = null
  readonly runner: string
  readonly proc: AcpSubprocess
  readonly job: AcpJob | null
  readonly cwd: string | null
  status = "running"
  active = true
  settled = false
  outcome: string | null = null
  updatedAt = Date.now() / 1000
  ended = false
  stopRequested = false

  private readonly chunks: Array<string> = []
  private readonly pendingLogLines: Array<string> = []
  private readonly pending = new Map<number, PendingRpc>()
  private readonly endedOut: Array<JournalEvent>
  private readonly logDir: string
  private seq = 0
  private promptId: number | null = null
  private resolveDone!: () => void
  readonly donePromise: Promise<void>
  readonly readerDone: Promise<void>

  constructor(
    sid: string,
    runnerName: string,
    proc: AcpSubprocess,
    logDir: string,
    job: AcpJob | null,
    cwd: string | null,
    endedOut: Array<JournalEvent>
  ) {
    this.sid = sid
    this.runner = runnerName
    this.proc = proc
    this.logDir = logDir
    this.job = job
    this.cwd = cwd
    this.endedOut = endedOut
    if (sid !== "pending") {
      this.logPath = path.join(logDir, `${sid}.log`)
    }
    this.donePromise = new Promise((resolve) => {
      this.resolveDone = resolve
    })
    this.readerDone = this.readStdoutLoop()
  }

  bindSessionId(sid: string): void {
    this.sid = sid
    this.logPath = path.join(this.logDir, `${sid}.log`)
    if (this.pendingLogLines.length > 0) {
      mkdirSync(this.logDir, { recursive: true })
      appendFileSync(this.logPath, this.pendingLogLines.join(""), "utf8")
      this.pendingLogLines.length = 0
    }
  }

  writeJson(payload: UnknownRecord): void {
    if (this.proc.exitCode !== null) {
      throw new AcpError({ code: "send_failed", message: "ACP process stdin unavailable" })
    }
    try {
      this.proc.stdin.write(`${JSON.stringify(payload)}\n`)
      this.proc.stdin.flush()
    } catch (err) {
      throw new AcpError({
        code: "send_failed",
        message: `ACP stdin write failed: ${err instanceof Error ? err.message : String(err)}`
      })
    }
  }

  async rpc(method: string, params: UnknownRecord, timeoutMs = 30_000): Promise<UnknownRecord> {
    this.seq += 1
    const id = this.seq
    const msg = await new Promise<UnknownRecord>((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id)
        reject(new AcpError({ code: "rpc_failed", message: `ACP ${method} timed out after ${timeoutMs}ms` }))
      }, timeoutMs)
      this.pending.set(id, {
        resolve: (m) => {
          clearTimeout(timer)
          resolve(m)
        },
        reject: (e) => {
          clearTimeout(timer)
          reject(e)
        }
      })
      try {
        this.writeJson({ jsonrpc: "2.0", id, method, params })
      } catch (err) {
        clearTimeout(timer)
        this.pending.delete(id)
        reject(err instanceof AcpError ? err : new AcpError({ code: "rpc_failed", message: String(err) }))
      }
    })
    if ("error" in msg) {
      throw new AcpError({ code: "rpc_error", message: `ACP ${method} error: ${JSON.stringify(msg.error)}` })
    }
    return isRecord(msg.result) ? msg.result : {}
  }

  sendPrompt(text: string): number {
    this.seq += 1
    const rid = this.seq
    this.promptId = rid
    this.chunks.length = 0
    this.status = "running"
    this.active = true
    this.settled = false
    this.outcome = null
    this.ended = false
    this.writeJson({
      jsonrpc: "2.0",
      id: rid,
      method: "session/prompt",
      params: { sessionId: this.sid, prompt: [{ type: "text", text }] }
    })
    return rid
  }

  finish(outcome: string, reason: string | null = null): void {
    if (this.ended) return
    this.ended = true
    this.settled = true
    this.active = false
    this.status = outcome
    this.outcome = outcome
    this.updatedAt = Date.now() / 1000
    const finalText = this.chunks.join("").trim() || null
    this.endedOut.push(
      buildJobEndedEvent({
        session: this.sid === "pending" ? null : this.sid,
        outcome,
        head: this.job?.head ?? null,
        final: finalText,
        reason,
        runner: this.runner,
        attempt: this.job?.attempt ?? null,
        kind: this.job?.kind ?? null,
        repo: this.job?.repo ?? null,
        ticket: this.job?.ticket ?? null,
        pr: this.job?.pr ?? null,
        model: jobModel(this.job)
      })
    )
    this.resolveDone()
  }

  toStatus(): AcpSessionStatus {
    return {
      sessionId: this.sid,
      status: this.status,
      active: this.active,
      settled: this.settled,
      title: this.job?.title ?? "",
      projectId: jobProjectId(this.job),
      updatedAt: this.updatedAt,
      runner: this.runner,
      outcome: this.outcome,
      head: this.job?.head ?? null,
      final: this.chunks.join("").trim() || null,
      isLive: this.active && !this.settled
    }
  }

  private appendUpdateLog(params: UnknownRecord): void {
    const line = `${JSON.stringify(params)}\n`
    if (this.logPath) {
      mkdirSync(this.logDir, { recursive: true })
      appendFileSync(this.logPath, line, "utf8")
    } else {
      this.pendingLogLines.push(line)
    }
  }

  private handleMessage(msg: UnknownRecord): void {
    const method = msg.method
    const mid = msg.id
    const params = isRecord(msg.params) ? msg.params : {}

    if (method === "session/update" && isRecord(msg.params)) {
      this.appendUpdateLog(msg.params)
      const upd = isRecord(params.update) ? params.update : {}
      if (upd.sessionUpdate === "agent_message_chunk" && isRecord(upd.content) && typeof upd.content.text === "string") {
        this.chunks.push(upd.content.text)
      }
      this.updatedAt = Date.now() / 1000
      return
    }

    if (typeof method === "string" && mid !== undefined && mid !== null) {
      if (method.includes("permission")) {
        const opts = Array.isArray(params.options) ? params.options : []
        const allowPick =
          opts.find((o) => isRecord(o) && String(o.kind ?? "").toLowerCase().startsWith("allow")) ?? opts[0]
        const optionId = isRecord(allowPick) && typeof allowPick.optionId === "string" ? allowPick.optionId : "allow"
        this.writeJson({
          jsonrpc: "2.0",
          id: mid,
          result: { outcome: { outcome: "selected", optionId } }
        })
      } else {
        // Reject fs/*, terminal/*, or any other client capability request.
        this.writeJson({
          jsonrpc: "2.0",
          id: mid,
          error: { code: -32601, message: "not supported" }
        })
      }
      return
    }

    if (typeof mid !== "number") return
    const waiter = this.pending.get(mid)
    if (waiter) {
      this.pending.delete(mid)
      waiter.resolve(msg)
      return
    }
    if (mid === this.promptId) {
      if ("error" in msg) {
        this.finish("failed", JSON.stringify(msg.error))
      } else {
        const res = isRecord(msg.result) ? msg.result : {}
        const sr = typeof res.stopReason === "string" ? res.stopReason : ""
        const mapped = STOP_OUTCOMES[sr]
        this.finish(mapped ?? "failed", mapped ? null : `unexpected stopReason: ${sr}`)
      }
    }
  }

  private async readStdoutLoop(): Promise<void> {
    const reader = this.proc.stdout.getReader()
    const decoder = new TextDecoder()
    let buf = ""
    try {
      while (true) {
        const { value, done } = await reader.read()
        if (done) break
        buf += decoder.decode(value, { stream: true })
        let nl = buf.indexOf("\n")
        while (nl !== -1) {
          const rawLine = buf.slice(0, nl).trim()
          buf = buf.slice(nl + 1)
          nl = buf.indexOf("\n")
          if (!rawLine) continue
          try {
            const parsed = JSON.parse(rawLine)
            if (isRecord(parsed)) this.handleMessage(parsed)
          } catch {
            // Skip malformed stdout line from child agent.
          }
        }
      }
      const tail = (buf + decoder.decode()).trim()
      if (tail) {
        try {
          const parsed = JSON.parse(tail)
          if (isRecord(parsed)) this.handleMessage(parsed)
        } catch {
          // Skip malformed trailing fragment.
        }
      }
    } catch {
      // Stream closed or terminated.
    } finally {
      try {
        reader.releaseLock()
      } catch {
        // Ignore.
      }
    }

    const rc = await Promise.race([this.proc.exited, sleepMs(2000).then(() => this.proc.exitCode)])
    try {
      this.proc.stdin.end()
    } catch {
      // Ignore.
    }
    const exitErr = new AcpError({ code: "rpc_failed", message: `agent exited (${String(rc)})` })
    for (const waiter of this.pending.values()) waiter.reject(exitErr)
    this.pending.clear()
    if (!this.ended) {
      this.finish(this.stopRequested ? "stopped" : "failed", this.stopRequested ? "cancelled" : `agent exited (${String(rc)})`)
    }
  }
}

export class ACPRunner {
  readonly name: string
  readonly logDir: string
  private readonly registry: Record<string, AcpRunnerSpec>
  private readonly sshBin: string
  private readonly timeoutMs: number
  private readonly isolateCommand?: (argv: Array<string>, cwd: string) => Array<string>
  private readonly baseEnv?: Record<string, string | undefined>
  private readonly sessions = new Map<string, AcpSession>()
  private readonly ended: Array<JournalEvent> = []

  constructor(opts?: AcpRunnerOptions) {
    this.name = opts?.name ?? "acp"
    this.registry = loadAcpRegistry(opts?.registry, opts?.configPath)
    this.logDir = opts?.logDir ? expandHome(opts.logDir) : DEFAULT_LOG_DIR
    this.sshBin = opts?.sshBin ?? "ssh"
    this.timeoutMs = Math.max(100, opts?.timeoutMs ?? 30_000)
    this.isolateCommand = opts?.isolateCommand
    this.baseEnv = opts?.baseEnv
  }

  getSessionPid(sessionId: string): number | null {
    return this.sessions.get(sessionId)?.proc.pid ?? null
  }

  getSessionMeta(sessionId: string): { readonly runner: string; readonly pid: number; readonly cwd: string | null } | null {
    const sess = this.sessions.get(sessionId)
    return sess ? { runner: sess.runner, pid: sess.proc.pid, cwd: sess.cwd } : null
  }

  listAllPids(): Array<number> {
    return Array.from(this.sessions.values()).map((s) => s.proc.pid)
  }

  hasLiveSession(sessionId: string): boolean {
    const sess = this.sessions.get(sessionId)
    return Boolean(sess && !sess.settled)
  }

  private resolveRunner(job: AcpJob | null, runnerName?: string | null): readonly [string, AcpRunnerSpec] {
    const candidates = [
      runnerName,
      job?.runner,
      isRecord(job?.extra) ? sOpt(job.extra.acp_runner) : null,
      jobModelInstance(job),
      this.name
    ]
    for (const c of candidates) {
      if (typeof c === "string" && c in this.registry) {
        return [c, this.registry[c]!]
      }
    }
    if (job?.runner && job.runner !== "t3" && job.runner !== "acp") {
      throw new AcpError({ code: "unknown_runner", message: `unknown ACP runner: ${job.runner}` })
    }
    const fallbackKey = "antigravity" in this.registry ? "antigravity" : Object.keys(this.registry)[0]
    if (!fallbackKey) {
      throw new AcpError({ code: "unknown_runner", message: "no ACP runners configured" })
    }
    return [fallbackKey, this.registry[fallbackKey]!]
  }

  private requireSession(sessionId: string, code = "unknown_session"): AcpSession {
    const sid = validSessionId(sessionId)
    if (!sid) throw new AcpError({ code: "invalid_session_id", message: "invalid session id" })
    const sess = this.sessions.get(sid)
    if (!sess) throw new AcpError({ code, message: `unknown session: ${sid}` })
    return sess
  }

  private async openSession(
    job: AcpJob | null,
    opts?: { readonly runnerName?: string | null; readonly loadSid?: string | null; readonly cwd?: string | null }
  ): Promise<AcpSession> {
    const [runnerName, spec] = this.resolveRunner(job, opts?.runnerName)
    const launch = buildAcpLaunchCommand(spec, job, {
      sshBin: this.sshBin,
      isolateCommand: this.isolateCommand,
      baseEnv: this.baseEnv
    })
    const work = sOpt(opts?.cwd) ?? jobCwd(job) ?? launch.cwd ?? process.cwd()
    mkdirSync(this.logDir, { recursive: true })

    let proc: AcpSubprocess
    try {
      proc = Bun.spawn(launch.argv, {
        cwd: launch.cwd,
        env: launch.env,
        stdin: "pipe",
        stdout: "pipe",
        stderr: "ignore",
        detached: true
      } as Bun.SpawnOptions.OptionsObject<"pipe", "pipe", "ignore"> & { detached?: boolean }) as AcpSubprocess
    } catch (err) {
      throw new AcpError({
        code: "launch_failed",
        message: `failed spawning ACP runner ${runnerName}: ${err instanceof Error ? err.message : String(err)}`
      })
    }

    const loadSid = opts?.loadSid ?? null
    const sess = new AcpSession(loadSid ?? "pending", runnerName, proc, this.logDir, job, work, this.ended)

    try {
      const init = await sess.rpc(
        "initialize",
        {
          protocolVersion: 1,
          clientCapabilities: { fs: { readTextFile: false, writeTextFile: false }, terminal: false }
        },
        this.timeoutMs
      )
      if (loadSid !== null && !(isRecord(init.agentCapabilities) && init.agentCapabilities.loadSession)) {
        throw new AcpError({ code: "load_unsupported", message: "agent does not support session/load" })
      }
      const res = await sess.rpc(
        loadSid ? "session/load" : "session/new",
        { cwd: work, mcpServers: [], ...(loadSid ? { sessionId: loadSid } : {}) },
        this.timeoutMs
      )
      const sid = validSessionId(res.sessionId ?? loadSid)
      if (!sid) {
        throw new AcpError({ code: "missing_thread_id_in_launch_response", message: "missing valid sessionId from ACP agent" })
      }
      sess.bindSessionId(sid)
      const wantMode = sOpt(spec.mode)
      const modes = isRecord(res.modes) ? res.modes : {}
      if (wantMode && modes.currentModeId !== wantMode) {
        try {
          await sess.rpc("session/set_mode", { sessionId: sid, modeId: wantMode }, this.timeoutMs)
        } catch (err) {
          if (!(err instanceof AcpError && err.message.includes("-32601"))) throw err
        }
      }
    } catch (err) {
      sess.ended = true
      await killProcessOrGroup(proc.pid, proc.exited)
      await Promise.race([sess.readerDone, sleepMs(500)])
      throw err
    }

    this.sessions.set(sess.sid, sess)
    return sess
  }

  async start(job: AcpJob): Promise<string> {
    const loadSid = isRecord(job.extra) ? validSessionId(job.extra.session_id) : null
    const sess = await this.openSession(job, { loadSid })
    sess.sendPrompt(job.brief)
    return sess.sid
  }

  startEffect(job: AcpJob): Effect.Effect<string, AcpError> {
    return Effect.tryPromise({
      try: () => this.start(job),
      catch: (e) => (e instanceof AcpError ? e : new AcpError({ code: "launch_failed", message: String(e) }))
    })
  }

  async reattach(
    sessionId: string,
    opts?: { readonly runnerName?: string | null; readonly cwd?: string | null; readonly prompt?: string | null; readonly job?: AcpJob | null }
  ): Promise<string> {
    const sid = validSessionId(sessionId)
    if (!sid) throw new AcpError({ code: "invalid_session_id", message: "invalid session id" })
    const sess = await this.openSession(opts?.job ?? null, {
      runnerName: opts?.runnerName,
      loadSid: sid,
      cwd: opts?.cwd
    })
    if (opts?.prompt !== undefined && opts.prompt !== null) {
      sess.sendPrompt(opts.prompt)
    }
    return sess.sid
  }

  send(sessionId: string, text: string, requestId?: string | null): string {
    const sess = this.requireSession(sessionId)
    const rid = sess.sendPrompt(text)
    return requestId ?? String(rid)
  }

  status(sessionId: string): AcpSessionStatus {
    return this.requireSession(sessionId, "status_failed").toStatus()
  }

  list(): Record<string, AcpSessionStatus> {
    const out: Record<string, AcpSessionStatus> = {}
    for (const [sid, sess] of this.sessions.entries()) {
      if (!sess.settled) out[sid] = sess.toStatus()
    }
    return out
  }

  drainEnded(): Array<JournalEvent> {
    const out = [...this.ended]
    this.ended.length = 0
    return out
  }

  async stop(sessionId: string): Promise<string> {
    const sess = this.requireSession(sessionId)
    sess.stopRequested = true
    if (sess.proc.exitCode === null) {
      try {
        sess.writeJson({ jsonrpc: "2.0", method: "session/cancel", params: { sessionId: sess.sid } })
      } catch {
        // Ignore write failures if process is already exiting.
      }
      await Promise.race([sess.donePromise, sleepMs(500)])
      await killProcessOrGroup(sess.proc.pid, sess.proc.exited)
      await Promise.race([sess.readerDone, sleepMs(500)])
    } else {
      await Promise.race([sess.readerDone, sleepMs(500)])
    }
    if (!sess.ended) sess.finish("stopped", "cancelled")
    return "stopped"
  }

  async close(): Promise<void> {
    const entries = Array.from(this.sessions.entries())
    for (const [sid, sess] of entries) {
      if (sess.proc.exitCode === null) {
        await this.stop(sid)
      } else {
        await Promise.race([sess.readerDone, sleepMs(500)])
      }
    }
  }
}

function atomicWriteJsonSync(targetPath: string, payload: UnknownRecord): void {
  const dir = path.dirname(targetPath)
  mkdirSync(dir, { recursive: true })
  const tmpPath = path.join(dir, `.${path.basename(targetPath)}.${process.pid}.${Date.now()}.tmp`)
  let fd: number | null = null
  try {
    fd = openSync(tmpPath, "w", 0o644)
    writeFileSync(fd, JSON.stringify(payload), "utf8")
    fsyncSync(fd)
    closeSync(fd)
    fd = null
    renameSync(tmpPath, targetPath)
  } catch (err) {
    if (fd !== null) {
      try {
        closeSync(fd)
      } catch {
        // Ignore.
      }
    }
    try {
      unlinkSync(tmpPath)
    } catch {
      // Ignore.
    }
    throw err
  }
}

function appendJournalSync(basePath: string, rows: ReadonlyArray<JournalEvent>): Array<JournalEvent> {
  const byTarget = new Map<string, Array<string>>()
  const nowSec = Date.now() / 1000
  const normalized: Array<JournalEvent> = []
  for (const raw of rows) {
    const row = normRow(raw as unknown as UnknownRecord, nowSec, "acp-supervisor") as unknown as JournalEvent
    normalized.push(row)
    const ts = typeof row.ts === "number" && Number.isFinite(row.ts) ? row.ts : nowSec
    const target = journalTargetFile(basePath, ts)
    const list = byTarget.get(target) ?? []
    list.push(`${JSON.stringify(row)}\n`)
    byTarget.set(target, list)
  }
  for (const [target, lines] of byTarget.entries()) {
    mkdirSync(path.dirname(target), { recursive: true })
    appendFileSync(target, lines.join(""), "utf8")
  }
  return normalized
}

const jobFromMeta = (sid: string, meta: UnknownRecord): AcpJob => {
  const runnerName = sOpt(meta.runner) ?? "antigravity"
  const model = sOpt(meta.model)
  const cwd = sOpt(meta.cwd)
  return {
    attempt: sOpt(meta.attempt) ?? `reattach:${sid}`,
    kind: sOpt(meta.kind) ?? "build",
    title: sOpt(meta.title) ?? sid,
    brief: "",
    runner: runnerName,
    repo: sOpt(meta.repo),
    ticket: asPosInt(meta.ticket),
    pr: asPosInt(meta.pr),
    head: sOpt(meta.head),
    modelSelection: model ? { instanceId: runnerName, model } : null,
    extra: cwd ? { cwd } : {}
  }
}

const supervisorFailEvent = (sid: string, meta: UnknownRecord, reason: string): JournalEvent =>
  buildJobEndedEvent({
    session: sid,
    outcome: "failed",
    head: sOpt(meta.head),
    reason,
    runner: sOpt(meta.runner) ?? "antigravity",
    attempt: sOpt(meta.attempt),
    kind: sOpt(meta.kind),
    repo: sOpt(meta.repo),
    ticket: asPosInt(meta.ticket),
    pr: asPosInt(meta.pr),
    model: sOpt(meta.model),
    actor: "acp-supervisor"
  })

export class ACPSupervisor {
  readonly name = "acp-supervisor"
  readonly statePath: string
  readonly logDir: string
  readonly journalPath: string
  readonly runner: ACPRunner
  private readonly records = new Map<string, SessionRecord>()

  constructor(opts?: AcpSupervisorOptions) {
    const stateDir = opts?.stateDir ? expandHome(opts.stateDir) : DEFAULT_STATE_DIR
    this.statePath = opts?.statePath ? expandHome(opts.statePath) : path.join(stateDir, "acp-supervisor.json")
    this.logDir = opts?.logDir ? expandHome(opts.logDir) : DEFAULT_LOG_DIR
    const rawJournal = opts?.journalPath ?? opts?.journalDir ?? DEFAULT_JOURNAL_DIR
    this.journalPath = expandHome(rawJournal)
    this.runner = new ACPRunner({
      name: "acp",
      registry: opts?.registry,
      configPath: opts?.configPath,
      logDir: this.logDir,
      sshBin: opts?.sshBin,
      timeoutMs: opts?.timeoutMs,
      isolateCommand: opts?.isolateCommand,
      baseEnv: opts?.baseEnv
    })
  }

  loadState(): Record<string, UnknownRecord> {
    if (!existsSync(this.statePath)) return {}
    try {
      const parsed = JSON.parse(readFileSync(this.statePath, "utf8"))
      if (!isRecord(parsed) || !isRecord(parsed.sessions)) return {}
      const out: Record<string, UnknownRecord> = {}
      for (const [k, v] of Object.entries(parsed.sessions)) {
        if (isRecord(v)) out[k] = { ...v }
      }
      return out
    } catch {
      return {}
    }
  }

  private saveState(): void {
    const sessions: Record<string, SessionRecord> = {}
    for (const [k, v] of this.records.entries()) sessions[k] = v
    atomicWriteJsonSync(this.statePath, {
      version: 1,
      supervisor_pid: process.pid,
      updated_at: Date.now() / 1000,
      sessions
    })
  }

  private recordSession(sid: string, job: AcpJob | null, meta?: UnknownRecord): void {
    const live = this.runner.getSessionMeta(sid)
    const m = meta ?? {}
    const cwd = (job ? jobCwd(job) : null) ?? live?.cwd ?? sOpt(m.cwd)
    const model = (job ? jobModel(job) : null) ?? sOpt(m.model)
    const pid = live?.pid ?? asPosInt(m.pid) ?? 0
    this.records.set(sid, {
      session_id: sid,
      runner: live?.runner ?? job?.runner ?? sOpt(m.runner) ?? "antigravity",
      pid,
      cwd,
      attempt: job?.attempt ?? sOpt(m.attempt),
      kind: job?.kind ?? sOpt(m.kind),
      repo: job?.repo ?? sOpt(m.repo),
      ticket: job?.ticket ?? asPosInt(m.ticket),
      pr: job?.pr ?? asPosInt(m.pr),
      head: job?.head ?? sOpt(m.head),
      model,
      title: job?.title ?? sOpt(m.title),
      started_at: typeof m.started_at === "number" ? m.started_at : Date.now() / 1000
    })
  }

  async start(job: AcpJob): Promise<string> {
    const sid = await this.runner.start(job)
    this.recordSession(sid, job)
    this.saveState()
    return sid
  }

  send(sessionId: string, text: string, requestId?: string | null): string {
    return this.runner.send(sessionId, text, requestId)
  }

  status(sessionId: string): AcpSessionStatus {
    return this.runner.status(sessionId)
  }

  list(): Record<string, AcpSessionStatus> {
    return this.runner.list()
  }

  poll(): Array<JournalEvent> {
    const ended = this.runner.drainEnded()
    if (ended.length === 0) return []
    const rows = appendJournalSync(this.journalPath, ended)
    for (const row of rows) {
      const data = isRecord(row.data) ? row.data : {}
      const sid = sOpt(data.session) ?? sOpt(row.thread)
      if (sid) this.records.delete(sid)
    }
    this.saveState()
    return rows
  }

  async reconcile(): Promise<AcpReconcileResult> {
    const saved = this.loadState()
    const reattached: Array<string> = []
    const failed: Array<string> = []
    const failRows: Array<JournalEvent> = []

    for (const [sid, meta] of Object.entries(saved)) {
      if (this.runner.hasLiveSession(sid)) continue
      const pid = meta.pid
      if (!validSessionId(sid) || !isPidAlive(pid)) {
        failRows.push(supervisorFailEvent(sid, meta, `dead_session (pid ${String(pid)})`))
        failed.push(sid)
        continue
      }
      try {
        await this.runner.reattach(sid, {
          runnerName: sOpt(meta.runner),
          cwd: sOpt(meta.cwd),
          prompt: sOpt(meta.prompt),
          job: jobFromMeta(sid, meta)
        })
      } catch (err) {
        await killProcessOrGroup(pid)
        failRows.push(supervisorFailEvent(sid, meta, err instanceof Error ? err.message : String(err)))
        failed.push(sid)
        continue
      }
      const newMeta = this.runner.getSessionMeta(sid)
      if (newMeta && newMeta.pid !== pid) {
        await killProcessOrGroup(pid)
      }
      this.recordSession(sid, null, meta)
      reattached.push(sid)
    }

    const appended = failRows.length > 0 ? appendJournalSync(this.journalPath, failRows) : []
    if (Object.keys(saved).length > 0 || existsSync(this.statePath)) {
      this.saveState()
    }
    return { reattached, failed, events: appended }
  }

  async stop(sessionId?: string): Promise<string> {
    if (sessionId !== undefined) {
      const res = await this.runner.stop(sessionId)
      this.poll()
      return res
    }
    const pids = new Set<number>([
      ...Array.from(this.records.values()).map((r) => r.pid),
      ...this.runner.listAllPids()
    ])
    await this.runner.close()
    for (const pid of pids) {
      await killProcessOrGroup(pid)
    }
    this.poll()
    if (this.records.size > 0) {
      this.records.clear()
      this.saveState()
    }
    return "stopped"
  }
}

export async function serveAcpSupervisor(opts?: AcpSupervisorServeOptions): Promise<AcpReconcileResult> {
  const supervisor = new ACPSupervisor(opts)
  const reconciled = await supervisor.reconcile()
  const intervalMs = Math.max(50, opts?.pollIntervalMs ?? 500)
  let stopping = Boolean(opts?.signal?.aborted)

  const onStop = () => {
    stopping = true
  }
  process.on("SIGINT", onStop)
  process.on("SIGTERM", onStop)
  opts?.signal?.addEventListener("abort", onStop, { once: true })

  try {
    while (!stopping) {
      const polled = supervisor.poll()
      if (polled.length > 0) opts?.onPoll?.(polled)
      await new Promise<void>((resolve) => {
        if (stopping) return resolve()
        const timer = setTimeout(() => {
          opts?.signal?.removeEventListener("abort", wake)
          resolve()
        }, intervalMs)
        const wake = () => {
          clearTimeout(timer)
          resolve()
        }
        opts?.signal?.addEventListener("abort", wake, { once: true })
      })
    }
  } finally {
    process.off("SIGINT", onStop)
    process.off("SIGTERM", onStop)
    await supervisor.stop()
  }
  return reconciled
}

export const serveAcpSupervisorEffect = (opts?: AcpSupervisorServeOptions): Effect.Effect<AcpReconcileResult, AcpError> =>
  Effect.tryPromise({
    try: () => serveAcpSupervisor(opts),
    catch: (e) => (e instanceof AcpError ? e : new AcpError({ code: "supervisor_error", message: String(e) }))
  })
