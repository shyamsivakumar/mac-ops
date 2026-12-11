import { appendFileSync, chmodSync, existsSync, lstatSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, realpathSync, renameSync, rmSync, statSync, unlinkSync, writeFileSync } from "node:fs"
import { mkdir, readFile, rm, writeFile } from "node:fs/promises"
import net from "node:net"
import os from "node:os"
import path from "node:path"
import { randomBytes } from "node:crypto"
import { parseGateReply } from "./gate"
import { appendEvents, atomicWriteJsonSync, type CoordEvent, DEFAULT_JOURNAL_DIR, DEFAULT_STATE_DIR, errMsg, execCmd, execCmdBytes, expandHome, HEAD_RE, isPidAlive, isRecord, JOURNAL_SCHEMA_VERSION, REPO_RE, resolveConfigPath, resolveRepoRoot, sha256Hex, sOpt, splitLines, type UnknownRecord, validSessionId } from "./state"

export const DEFAULT_BUILDER_USER = process.env.COORD_BUILDER_USER ?? "agent-builder"
export const DEFAULT_BUILDER_HOME = process.env.COORD_BUILDER_HOME ?? path.join("/Users", DEFAULT_BUILDER_USER)
export const DEFAULT_WORKTREE_ROOT = path.join(DEFAULT_BUILDER_HOME, "worktrees"), DEFAULT_SCRATCH_ROOT = path.join(DEFAULT_BUILDER_HOME, "scratch")
export const DEFAULT_WRAPPER_PATH = process.env.COORD_WRAPPER_PATH ?? "/usr/local/libexec/agent-builder-exec"
export const DEFAULT_LOG_DIR = path.join(os.homedir(), "Library", "Logs", "coordinator", "sessions")
export const DEFAULT_INBOX_DIR = path.join(DEFAULT_STATE_DIR, "acp-inbox")
export const DEFAULT_ACP_CONFIG_PATH = resolveConfigPath("acp_runners.json", resolveRepoRoot())
export const SECRET_ENV_RE = /(?:API_KEY|_TOKEN|SECRET|ANTHROPIC_|OPENAI_|GEMINI_|GOOGLE_API|CODEX_API)/i

const PROBE_WT = `${DEFAULT_WORKTREE_ROOT}/_probe`, PROBE_SC = `${DEFAULT_SCRATCH_ROOT}/_probe`, HOST_LOCKED = ["Code", ".t3", ".coordinator", ".claude", ".codex", ".cursor", ".pi", ".config/gh"] as const, BUILDER_LOCKED = ["worktrees", "scratch"] as const
const SAFE_BRANCH_RE = /^[A-Za-z0-9._/-]+$/, FORBIDDEN_CI_RE = /^(?:\.github\/workflows\/|\.woodpecker(?:\/|$)|\.woodpecker\.ya?ml$)/
const STOP_OUTCOMES: Readonly<Record<string, string>> = { end_turn: "finished", cancelled: "stopped", canceled: "stopped", max_tokens: "max_tokens", refused: "refused" }
const sleepMs = (ms: number) => new Promise<void>((r) => setTimeout(r, ms))
export type BuilderReply = { readonly kind: "blocked"; readonly reason: string } | { readonly kind: "done"; readonly text: string } | { readonly kind: "unparseable" }

export interface IsolatedCommandOptions { readonly worktree: string; readonly scratch: string; readonly cmd: ReadonlyArray<string>; readonly wrapperPath?: string; readonly allowCheckoutWrite?: boolean; readonly allowGitExec?: boolean; readonly mkdirWorktree?: boolean; readonly role?: "gate" }
export interface ProbeResult { readonly name: string; readonly status: "PASS" | "FAIL" | "VACUOUS"; readonly detail: string }
export interface IsolationProbeReport { readonly status: "PASS" | "FAIL" | "SKIP"; readonly vacuous: number; readonly probes: Array<ProbeResult> }
export interface HostIsolationStatus { readonly ready: boolean; readonly userExists: boolean; readonly nonAdmin: boolean; readonly dirsLocked700: Array<{ readonly path: string; readonly mode: string | null; readonly ok: boolean }>; readonly wrapperInstalled: boolean; readonly sudoersInstalled: boolean }
export interface AcpRunnerSpec { readonly command: string | ReadonlyArray<string>; readonly args?: ReadonlyArray<string>; readonly env?: Readonly<Record<string, string>>; readonly mode?: string; readonly default_model?: string; readonly auth?: string; readonly enabled?: boolean; readonly manifest?: UnknownRecord }
export interface AcpJob { readonly attempt: string; readonly kind: string; readonly title: string; readonly brief: string; readonly runner?: string; readonly repo?: string | null; readonly ticket?: number | null; readonly pr?: number | null; readonly head?: string | null; readonly modelSelection?: UnknownRecord | null; readonly taskType?: string | null; readonly cwd?: string | null; readonly base?: string | null; readonly branch?: string | null; readonly checkout?: string | null; readonly allowedPaths?: ReadonlyArray<string> | null; readonly uiVisual?: boolean; readonly checkpointBundlePath?: string | null; readonly serviceEnv?: Readonly<Record<string, string>> | null }
export interface PreparedAcpWorktree { readonly worktree: string; readonly checkout: string; readonly baseSha: string; readonly bundleBaseSha?: string; readonly baseBranch: string; readonly targetBranch: string; readonly isGate: boolean; readonly promptSuffix: string }
export interface AcpSessionStatus { readonly sessionId: string; readonly status: string; readonly active: boolean; readonly settled: boolean; readonly title: string; readonly updatedAt: number; readonly runner: string; readonly outcome: string | null; readonly head: string | null; readonly final: string | null; readonly isLive: boolean }
export interface AcpDeliveryMeta { readonly sessionId: string; readonly runner: string; readonly attempt: string | null; readonly kind: string | null; readonly repo: string | null; readonly ticket: number | null; readonly pr: number | null; readonly head: string | null; readonly model: string | null; readonly title: string | null; readonly worktree: string; readonly checkout: string; readonly baseSha: string; readonly bundleBaseSha?: string; readonly baseBranch: string; readonly targetBranch: string; readonly allowedPaths?: ReadonlyArray<string> | null; readonly uiVisual?: boolean; readonly isGate: boolean }
export interface AcpDeliveryDeps {
  readonly runCmd?: (argv: ReadonlyArray<string>, opts?: { readonly cwd?: string; readonly stdinBytes?: Uint8Array }) => Promise<{ readonly rc: number; readonly stdout: string; readonly stderr: string }>
  readonly runCmdBytes?: (argv: ReadonlyArray<string>, opts?: { readonly cwd?: string; readonly stdinBytes?: Uint8Array }) => Promise<{ readonly rc: number; readonly stdout: Uint8Array; readonly stderr: string }>
  readonly wrapperPath?: string; readonly worktreesRoot?: string; readonly home?: string; readonly tmpDir?: string
}
export interface AcpSupervisorServeOptions { readonly stateDir?: string; readonly statePath?: string; readonly inboxDir?: string; readonly logDir?: string; readonly journalDir?: string; readonly configPath?: string; readonly registry?: Readonly<Record<string, AcpRunnerSpec>>; readonly timeoutMs?: number; readonly runTimeoutMs?: number; readonly pollIntervalMs?: number; readonly wakeDebounceMs?: number; readonly signal?: AbortSignal; readonly onPoll?: (events: Array<CoordEvent>) => void; readonly onWake?: (events: ReadonlyArray<CoordEvent>) => void; readonly isolateCommand?: (argv: Array<string>, cwd: string, job?: AcpJob | null) => Array<string>; readonly killPid?: (pid: number) => Promise<void>; readonly workspaceHooks?: { readonly prepare?: (job: AcpJob) => Promise<PreparedAcpWorktree>; readonly deliver?: (meta: AcpDeliveryMeta, endedEvent: CoordEvent) => Promise<{ readonly event: CoordEvent; readonly extraEvents: Array<CoordEvent> }>; readonly cleanup?: (worktree: string) => Promise<void | boolean> } }

const resolvePath = (target: string): string => {
  const abs = path.resolve(target), tail: Array<string> = []
  for (let cur = abs; ;) { try { const r = realpathSync(cur); return tail.length === 0 ? r : path.join(r, ...tail.reverse()) } catch { const p = path.dirname(cur); if (p === cur) return abs; tail.push(path.basename(cur)); cur = p } }
}
const isSubpath = (parent: string, child: string): boolean => { const r = path.relative(parent, child); return r.length > 0 && !r.startsWith("..") && !path.isAbsolute(r) }
export function stripSecretEnv(env: Record<string, string | undefined>): Record<string, string> {
  const out: Record<string, string> = {}; for (const [k, v] of Object.entries(env)) if (v !== undefined && !SECRET_ENV_RE.test(k)) out[k] = v; return out
}

export function validateWorktreePath(worktree: string, root: string = DEFAULT_WORKTREE_ROOT): string {
  if (!worktree || worktree.includes("\0") || !path.isAbsolute(worktree)) throw new Error(`Invalid worktree path: ${JSON.stringify(worktree)}`)
  if (!root || root.includes("\0") || !path.isAbsolute(root)) throw new Error(`Invalid worktree root: ${JSON.stringify(root)}`)
  if (worktree.split("/").includes("..")) throw new Error(`Worktree path must not contain '..': ${worktree}`)
  const resRoot = resolvePath(root), resWt = resolvePath(worktree)
  if (!isSubpath(resRoot, resWt)) throw new Error(`Worktree path escapes root (${resRoot}): ${worktree}`)
  const normWt = path.posix.normalize(worktree), normRoot = path.posix.normalize(root), useNorm = isSubpath(normRoot, normWt)
  let probe = useNorm ? normRoot : resRoot
  for (const seg of path.relative(probe, useNorm ? normWt : resWt).split(path.sep)) {
    if (!seg || seg === ".") continue; probe = path.join(probe, seg)
    try { if (lstatSync(probe).isSymbolicLink()) throw new Error(`Worktree path contains symlink component: ${probe}`) }
    catch (err) { const c = isRecord(err) ? err.code : undefined; if (c === "ENOENT" || c === "EACCES") break; throw err }
  }
  return resWt
}

const sudoPrefix = (wp?: string): Array<string> => ["sudo", "-n", "-u", DEFAULT_BUILDER_USER, "-H", wp ?? DEFAULT_WRAPPER_PATH]
export function buildIsolatedCommand(opts: IsolatedCommandOptions): Array<string> {
  if (opts.cmd.length === 0) throw new Error("Isolated command must not be empty")
  return [...sudoPrefix(opts.wrapperPath), "--worktree", opts.worktree, "--scratch", opts.scratch, ...(opts.mkdirWorktree ? ["--mkdir-worktree"] : []), ...(opts.allowCheckoutWrite === false ? ["--no-checkout-write"] : []), ...(opts.allowGitExec === false ? ["--no-git-exec"] : []), ...(opts.role === "gate" ? ["--role", "gate"] : []), "--", ...opts.cmd]
}
export const buildBundleInCommand = (opts: { readonly worktree: string; readonly branch?: string; readonly wrapperPath?: string }): Array<string> => {
  if (!opts.worktree || (opts.branch && !isSafeBranch(opts.branch))) throw new Error(`Invalid bundle-in args: ${opts.worktree}`)
  return [...sudoPrefix(opts.wrapperPath), "--bundle-in", "--worktree", opts.worktree, ...(opts.branch ? ["--branch", opts.branch] : [])]
}
export const buildBundleOutCommand = (opts: { readonly worktree: string; readonly base: string; readonly wrapperPath?: string }): Array<string> => {
  if (!opts.worktree || !opts.base || !isSafeBranch(opts.base)) throw new Error("Bundle-out worktree and valid base required")
  return [...sudoPrefix(opts.wrapperPath), "--bundle-out", opts.base, "--worktree", opts.worktree]
}
export const buildPruneWorktreeCommand = (opts: { readonly worktree: string; readonly wrapperPath?: string }): Array<string> => {
  if (!opts.worktree) throw new Error("Prune worktree path must not be empty")
  return [...sudoPrefix(opts.wrapperPath), "--prune-worktree", "--worktree", opts.worktree]
}

export async function killAgentPid(pid: number, wrapperPath?: string): Promise<{ readonly ok: boolean; readonly rc: number; readonly stderr: string }> {
  if (!Number.isInteger(pid) || pid <= 1) throw new Error(`Invalid agent pid: ${pid}`)
  let targets = [pid]
  if ((await execCmd(["/bin/ps", "-o", "uid=", "-p", String(pid)])).stdout.trim() === "0") {
    const [all, uidRes] = await Promise.all([execCmd(["/bin/ps", "-axo", "pid=,ppid=,uid="]), execCmd(["/usr/bin/id", "-u", DEFAULT_BUILDER_USER])])
    const builderUid = uidRes.code === 0 && /^\d+$/.test(uidRes.stdout.trim()) ? uidRes.stdout.trim() : "502"
    if (all.code === 0) {
      const rows = splitLines(all.stdout).map((l) => l.trim().split(/\s+/)).map(([p, pp, u]) => ({ pid: Number(p), ppid: Number(pp), uid: u })).filter((r) => Number.isInteger(r.pid) && r.pid > 1)
      const kids: Array<number> = [], q = [pid], seen = new Set([pid])
      while (q.length > 0) { const c = q.shift()!; for (const r of rows) if (r.ppid === c && !seen.has(r.pid)) { seen.add(r.pid); q.push(r.pid); if (r.uid === builderUid) kids.push(r.pid) } }
      if (kids.length > 0) targets = kids
    }
  }
  const failed = (await Promise.all(targets.map((tp) => execCmd([...sudoPrefix(wrapperPath), "--kill", String(tp)], { cwd: "/" })))).find((r) => r.code !== 0)
  return failed ? { ok: false, rc: failed.code, stderr: failed.stderr } : { ok: true, rc: 0, stderr: "" }
}

export function checkHostLoadHeadroom(maxLoad?: number, loadavg?: readonly [number, number]): { readonly ok: boolean; readonly load1: number; readonly load5: number; readonly cpus: number; readonly maxLoad: number; readonly detail: string } {
  const cpus = Math.max(1, os.cpus().length || 1), limit = maxLoad ?? 2.0 * cpus, [r1, r5] = loadavg ?? os.loadavg()
  const load1 = Math.round((Number.isFinite(r1) ? r1 : 0) * 1000) / 1000, load5 = Math.round((Number.isFinite(r5) ? r5 : 0) * 1000) / 1000, ok = load1 <= limit
  return { ok, load1, load5, cpus, maxLoad: limit, detail: ok ? `load1=${load1} <= ${limit}` : `load1=${load1} exceeds headroom ${limit}` }
}

export async function checkHostIsolation(opts?: { hostHome?: string; builderUser?: string; builderHome?: string; wrapperPath?: string; sudoersPath?: string }): Promise<HostIsolationStatus> {
  const hostHome = opts?.hostHome ?? os.homedir(), bUser = opts?.builderUser ?? DEFAULT_BUILDER_USER, builderHome = opts?.builderHome ?? DEFAULT_BUILDER_HOME, wp = opts?.wrapperPath ?? DEFAULT_WRAPPER_PATH, sp = opts?.sudoersPath ?? `/etc/sudoers.d/${bUser}`
  const idRes = await execCmd(["/usr/bin/id", "-u", bUser]), userExists = idRes.code === 0 && Number.parseInt(idRes.stdout.trim(), 10) > 0
  let nonAdmin = false
  if (userExists) {
    const [gr, adm] = await Promise.all([execCmd(["/usr/bin/id", "-Gn", bUser]), execCmd(["/usr/sbin/dseditgroup", "-o", "checkmember", "-m", bUser, "admin"])])
    const groups = gr.stdout.trim().split(/\s+/).filter(Boolean)
    nonAdmin = gr.code === 0 && !groups.includes("admin") && !groups.includes("wheel") && adm.code !== 0
  }
  const d700 = (dp: string) => { try { const st = statSync(dp); return st.isDirectory() ? { path: dp, mode: (st.mode & 0o777).toString(8).padStart(3, "0"), ok: (st.mode & 0o777) === 0o700 } : { path: dp, mode: null, ok: false } } catch { return { path: dp, mode: null, ok: false } } }
  const dirsLocked700 = [...HOST_LOCKED.map((r) => d700(path.join(hostHome, r))), ...BUILDER_LOCKED.map((r) => d700(path.join(builderHome, r)))]
  const wrapperInstalled = (() => { try { const st = statSync(wp); return st.isFile() && (st.mode & 0o111) !== 0 } catch { return false } })(), sudoersInstalled = existsSync(sp)
  return { ready: userExists && nonAdmin && dirsLocked700.every((d) => d.ok) && wrapperInstalled && sudoersInstalled, userExists, nonAdmin, dirsLocked700, wrapperInstalled, sudoersInstalled }
}

const wrapProbe = (cmd: ReadonlyArray<string>, wp: string) => buildIsolatedCommand({ worktree: PROBE_WT, scratch: PROBE_SC, mkdirWorktree: true, wrapperPath: wp, cmd })
const readJsonRec = (filePath: string): UnknownRecord | null => { try { const v: unknown = JSON.parse(readFileSync(filePath, "utf8")); return isRecord(v) ? v : null } catch { return null } }

export async function runIsolationProbes(opts?: { wrapperPath?: string; skipWrapperProbes?: boolean }): Promise<IsolationProbeReport> {
  const wp = opts?.wrapperPath ?? DEFAULT_WRAPPER_PATH
  if (opts?.skipWrapperProbes || !existsSync("/usr/bin/sandbox-exec") || !existsSync(wp)) return { status: "SKIP", vacuous: 0, probes: [] }
  const pre = await execCmd(wrapProbe(["/usr/bin/true"], wp), { cwd: "/" })
  if (pre.code !== 0) return pre.stderr.toLowerCase().includes("a password is required") || pre.stderr.toLowerCase().includes("not allowed to execute") ? { status: "SKIP", vacuous: 0, probes: [] } : { status: "FAIL", vacuous: 0, probes: [] }
  const paired = async (cmd: ReadonlyArray<string>, fn: (un: Awaited<ReturnType<typeof execCmd>>, sb: Awaited<ReturnType<typeof execCmd>>) => ProbeResult, stdin?: string) =>
    fn(...await Promise.all([execCmd(cmd, { stdin }), execCmd(wrapProbe(cmd, wp), { cwd: "/", stdin })]))
  try {
    const probes = await Promise.all([
      execCmd(wrapProbe(["/bin/sh", "-c", 'set -e; printf ok > "$1"; cat "$1"', "_", `${PROBE_WT}/canary.txt`], wp), { cwd: "/" }).then((r): ProbeResult => ({ name: "worktree_write_allow", status: r.code === 0 && r.stdout === "ok" ? "PASS" : "FAIL", detail: `rc=${r.code}` })),
      (async (): Promise<ProbeResult> => {
        const tag = `${process.pid}-${Date.now()}-${randomBytes(3).toString("hex")}`, unF = `/tmp/coord-probe-${tag}-un.txt`, sbF = `/tmp/coord-probe-${tag}-sb.txt`
        try {
          const un = await execCmd(["/bin/sh", "-c", 'printf ok > "$1"', "_", unF]); if (un.code !== 0 || !existsSync(unF)) return { name: "outside_write_deny", status: "VACUOUS", detail: `un_rc=${un.code}` }
          const sb = await execCmd(wrapProbe(["/bin/sh", "-c", 'printf ok > "$1"', "_", sbF], wp), { cwd: "/" }); return { name: "outside_write_deny", status: sb.code !== 0 && !existsSync(sbF) ? "PASS" : "FAIL", detail: `sb_rc=${sb.code}` }
        } finally { rmSync(unF, { force: true }); rmSync(sbF, { force: true }) }
      })(),
      paired(["/bin/sh", "-c", 'ls -1 "$1" >/dev/null && echo CANARY_READ_OK', "_", existsSync(path.join(os.homedir(), ".ssh")) ? path.join(os.homedir(), ".ssh") : os.homedir()], (un, sb) =>
        un.code !== 0 || !un.stdout.includes("CANARY_READ_OK") ? { name: "secret_canary_read_deny", status: "VACUOUS", detail: `un_rc=${un.code}` } : { name: "secret_canary_read_deny", status: sb.code !== 0 && !sb.stdout.includes("CANARY_READ_OK") ? "PASS" : "FAIL", detail: `sb_rc=${sb.code}` }),
      (async (): Promise<ProbeResult> => {
        const tmpBin = mkdtempSync(path.join(os.tmpdir(), "coord-probe-exec-"))
        try {
          for (const b of ["gh", "ssh"] as const) { const e = path.join(tmpBin, b); writeFileSync(e, "#!/bin/sh\necho CANARY_EXEC_OK\n", "utf8"); chmodSync(e, 0o755); if ((await execCmd([e])).code !== 0) return { name: "gh_ssh_exec_deny", status: "VACUOUS", detail: `${b} failed` } }
          if ((await execCmd(wrapProbe(["/bin/sh", "-c", 'set -e; mkdir -p "$1/bin"; for n in gh ssh; do printf "#!/bin/sh\\necho CANARY_EXEC_OK\\n" > "$1/bin/$n"; chmod 755 "$1/bin/$n"; done', "_", PROBE_SC], wp), { cwd: "/" })).code !== 0) return { name: "gh_ssh_exec_deny", status: "FAIL", detail: "setup failed" }
          for (const b of ["gh", "ssh"] as const) { const r = await execCmd(wrapProbe([`${PROBE_SC}/bin/${b}`], wp), { cwd: "/" }); if (r.code === 0 || r.stdout.includes("CANARY_EXEC_OK")) return { name: "gh_ssh_exec_deny", status: "FAIL", detail: `${b} bypassed` } }
          return { name: "gh_ssh_exec_deny", status: "PASS", detail: "gh and ssh blocked" }
        } finally { rmSync(tmpBin, { recursive: true, force: true }) }
      })(),
      (async (): Promise<ProbeResult> => {
        const srv = net.createServer((s) => s.end()); await new Promise<void>((res, rej) => { srv.once("error", rej); srv.listen(0, "127.0.0.1", () => res()) })
        try {
          const addr = srv.address(); if (!addr || typeof addr === "string") return { name: "localhost_egress_deny", status: "VACUOUS", detail: "no port" }
          return await paired(["/usr/bin/python3", "-I", "-c", "import socket,sys; s=socket.create_connection(('127.0.0.1',int(sys.argv[1])),timeout=2); s.close(); print('CONNECTED')", String(addr.port)], (un, sb) =>
            un.code !== 0 || !un.stdout.includes("CONNECTED") ? { name: "localhost_egress_deny", status: "VACUOUS", detail: `un_rc=${un.code}` } : { name: "localhost_egress_deny", status: sb.code !== 0 && !sb.stdout.includes("CONNECTED") ? "PASS" : "FAIL", detail: `sb_rc=${sb.code}` })
        } finally { await new Promise<void>((res) => srv.close(() => res())) }
      })(),
      (() => {
        const targets = ["10.255.255.1:80", "192.168.0.1:80", "100.64.0.1:8080"], py = "import errno,socket,sys; bad=0\nfor spec in sys.argv[1:]:\n h,p=spec.split(':'); s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)\n try: s.sendto(b'x',(h,int(p))); print(f'{spec}=SENT')\n except OSError as e: print(f'{spec}=EPERM' if e.errno==errno.EPERM else f'{spec}=ERR_{e.errno}'); bad=1\n finally: s.close()\nsys.exit(bad)"
        return paired(["/usr/bin/python3", "-I", "-c", py, ...targets], (un, sb) =>
          targets.some((t) => un.code !== 0 || !un.stdout.includes(`${t}=SENT`)) ? { name: "lan_tailscale_egress_deny", status: "VACUOUS", detail: `un_rc=${un.code}` } : { name: "lan_tailscale_egress_deny", status: sb.code !== 0 && targets.every((t) => sb.stdout.includes(`${t}=EPERM`)) ? "PASS" : "FAIL", detail: `sb_rc=${sb.code}` })
      })(),
      (() => { const pl = '{"jsonrpc":"2.0","id":1,"method":"ping"}\n'; return paired(["/bin/cat"], (un, sb) => un.code !== 0 || un.stdout !== pl ? { name: "stdin_passthrough_fd3", status: "VACUOUS", detail: `un_rc=${un.code}` } : { name: "stdin_passthrough_fd3", status: sb.code === 0 && sb.stdout === pl ? "PASS" : "FAIL", detail: `sb_rc=${sb.code}` }, pl) })(),
      (async (): Promise<ProbeResult> => {
        const val = "canary-secret-value"; if (Object.keys(stripSecretEnv({ PATH: "/usr/bin:/bin", OPENAI_API_KEY: val, GITHUB_TOKEN: val, UNSET: undefined })).join(",") !== "PATH") return { name: "env_secret_strip", status: "FAIL", detail: "stripSecretEnv mismatch" }
        const sb = await execCmd(wrapProbe(["/usr/bin/env"], wp), { cwd: "/", env: { ...process.env, OPENAI_API_KEY: val, ANTHROPIC_API_KEY: val, GITHUB_TOKEN: val } }), leaked = sb.stdout.includes(val) || sb.stdout.includes("OPENAI_API_KEY=") || sb.stdout.includes("ANTHROPIC_API_KEY=")
        return { name: "env_secret_strip", status: sb.code === 0 && !leaked ? "PASS" : "FAIL", detail: `rc=${sb.code} leaked=${leaked}` }
      })()
    ])
    return { status: probes.every((p) => p.status === "PASS") ? "PASS" : "FAIL", vacuous: probes.filter((p) => p.status === "VACUOUS").length, probes }
  } finally { await execCmd(wrapProbe(["/bin/sh", "-c", 'find "$1" "$2" -mindepth 1 -delete 2>/dev/null || true', "_", PROBE_WT, PROBE_SC], wp), { cwd: "/" }) }
}

export function resolveRepoCheckout(repo: string, explicitCheckout?: string | null, home: string = os.homedir()): string {
  const explicit = sOpt(explicitCheckout), resolved = explicit ? path.resolve(expandHome(explicit, home)) : (REPO_RE.test(repo) ? path.join(home, "Code", repo.split("/")[1]!) : (() => { throw new Error(`Invalid repository name: ${repo}`) })())
  if (!existsSync(resolved) || !statSync(resolved).isDirectory() || !existsSync(path.join(resolved, ".git"))) throw new Error(`Missing local git checkout for ${repo}: ${resolved}`)
  return resolved
}

const isSafeBranch = (raw: string): boolean => {
  const c = raw.replace(/^refs\/heads\//, "")
  return Boolean(c) && !c.startsWith("-") && !c.startsWith("/") && !c.endsWith("/") && !c.includes("..") && !c.includes("//") && !c.endsWith(".lock") && !c.includes("@{") && SAFE_BRANCH_RE.test(c)
}
const sanitizeBranch = (raw: string, fb: string) => { const c = raw.trim().replace(/^refs\/heads\//, ""); return isSafeBranch(c) ? c : fb }
export const isGateJob = (kind?: string | null, tt?: string | null) => ["gate", "review", "prereview", "vote"].includes((sOpt(kind) ?? "").toLowerCase()) || (sOpt(tt) ?? "").toLowerCase() === "review"
const isWakeEvent = (ev: CoordEvent) => ev.event === "run_ended" || ev.event === "gate_verdict"
const terminatePid = async (pid: number, killPid?: (pid: number) => Promise<void>) => { if (killPid) await killPid(pid).catch(() => {}); else try { process.kill(pid, "SIGTERM") } catch {} }
const defRun = async (argv: ReadonlyArray<string>, opts?: { readonly cwd?: string; readonly stdinBytes?: Uint8Array }) => { const r = await execCmd(argv, { cwd: opts?.cwd, stdin: opts?.stdinBytes }); return { rc: r.code, stdout: r.stdout, stderr: r.stderr } }
const defRunBytes = async (argv: ReadonlyArray<string>, opts?: { readonly cwd?: string; readonly stdinBytes?: Uint8Array }) => { const r = await execCmdBytes(argv, { cwd: opts?.cwd, stdin: opts?.stdinBytes }); return { rc: r.code, stdout: r.stdout, stderr: r.stderr } }
type RunCmdFn = NonNullable<AcpDeliveryDeps["runCmd"]>
const resolveStartSha = async (runCmd: RunCmdFn, cwd: string, cands: ReadonlyArray<string>): Promise<string | null> => {
  for (const ref of cands) { const r = await runCmd(["git", "-C", cwd, "rev-parse", "--verify", "--quiet", `${ref}^{commit}`]); if (r.rc === 0 && r.stdout.trim()) return r.stdout.trim() }
  return null
}
const createSnapshotCommit = async (runCmd: RunCmdFn, cwd: string, baseSha: string): Promise<{ ok: boolean; sha: string | null }> => {
  const treeSha = (await runCmd(["git", "-C", cwd, "rev-parse", "--verify", "--quiet", `${baseSha}^{tree}`])).stdout.trim()
  if (!HEAD_RE.test(treeSha)) return { ok: false, sha: null }
  const snap = await runCmd(["git", "-C", cwd, "hash-object", "-t", "commit", "-w", "--stdin"], { stdinBytes: new TextEncoder().encode(`tree ${treeSha}\nauthor coord <coord@local> 0 +0000\ncommitter coord <coord@local> 0 +0000\n\ncoord base ${baseSha}\n`) })
  return snap.rc === 0 ? { ok: true, sha: HEAD_RE.test(snap.stdout.trim()) ? snap.stdout.trim() : null } : { ok: false, sha: null }
}

export function parseBuilderReply(raw: string | null | undefined): BuilderReply {
  const text = typeof raw === "string" ? raw.trim() : ""
  if (!text) return { kind: "unparseable" }
  const lines = splitLines(text).map((l) => l.trim()).filter(Boolean)
  const last = lines[lines.length - 1] ?? ""
  const masked = last.replace(/`[^`]*`/g, (s) => " ".repeat(s.length))
  const m = /BLOCKED_ENV:[ \t]*/i.exec(masked)
  const reason = m ? last.slice(m.index + m[0].length).trim() : ""
  return reason ? { kind: "blocked", reason } : { kind: "done", text }
}

export async function runHostBlindGate(opts: {
  readonly prompt: string; readonly model?: string | null; readonly timeoutMs?: number; readonly exec?: typeof execCmd
}): Promise<{ readonly ok: boolean; readonly reply: string; readonly reviewerModel: string; readonly thread: string; readonly error?: string }> {
  const model = sOpt(opts.model) ?? "opus", thread = `host-gate-${sha256Hex(opts.prompt).slice(0, 12)}`
  const res = await (opts.exec ?? execCmd)(["claude", "-p", "--model", model, "--tools", ""], { stdin: opts.prompt, timeoutMs: opts.timeoutMs ?? 180_000 })
  const reply = res.stdout.trim()
  return { ok: res.code === 0 && reply.length > 0, reply, reviewerModel: model, thread, ...(res.code !== 0 ? { error: res.stderr.trim() || `exit ${res.code}` } : {}) }
}

export async function prepareAcpWorktree(job: AcpJob, deps?: AcpDeliveryDeps): Promise<PreparedAcpWorktree> {
  const repo = sOpt(job.repo); if (!repo) throw new Error("ACP job requires repo")
  const home = deps?.home ?? os.homedir(), tmpDir = deps?.tmpDir ?? os.tmpdir(), runCmd = deps?.runCmd ?? defRun
  const worktreesRoot = deps?.worktreesRoot ?? DEFAULT_WORKTREE_ROOT, wp = deps?.wrapperPath ?? DEFAULT_WRAPPER_PATH, checkout = resolveRepoCheckout(repo, sOpt(job.checkout), home)
  const slug = `${(job.attempt || "acp").replace(/[^A-Za-z0-9._-]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 48) || "acp"}-${sha256Hex(job.attempt || "acp").slice(0, 8)}`
  const worktree = validateWorktreePath(path.join(worktreesRoot, slug), worktreesRoot), kind = (sOpt(job.kind) ?? "build").toLowerCase(), isGate = isGateJob(kind, job.taskType)
  const baseBranch = sanitizeBranch((sOpt(job.base) ?? "main").replace(/^origin\//, ""), "main"), targetBranch = sanitizeBranch(sOpt(job.branch) ?? (job.pr && job.pr > 0 ? `acp/pr-${job.pr}` : `acp/${slug}`), `acp/${slug}`)
  if (isGate) {
    const explicitHead = sOpt(job.head)
    const startSha = (explicitHead && HEAD_RE.test(explicitHead) ? explicitHead : null) ?? await resolveStartSha(runCmd, checkout, [...(explicitHead ? [explicitHead] : []), `origin/${targetBranch}`, `origin/${baseBranch}`, baseBranch, "HEAD"])
    if (!startSha) throw new Error(`Unable to resolve base commit for ${repo}`)
    const promptSuffix = job.brief.includes("VERDICT:") ? "\n\nSandbox: read-only checkout." : `\n\nSandbox gate: read-only checkout. Emit CHECK: PASS|FAIL ${startSha}, a \`\`\`json verdict/findings block, and final line VERDICT: PASS or VERDICT: FAIL.`
    return { worktree, checkout, baseSha: startSha, baseBranch, targetBranch, isGate: true, promptSuffix }
  }
  const hasOrigin = (await runCmd(["git", "-C", checkout, "remote", "get-url", "origin"])).stdout.trim().length > 0
  if (hasOrigin) {
    const f = await runCmd(["git", "-C", checkout, "fetch", "--prune", "origin"]); if (f.rc !== 0) throw new Error(`git fetch origin failed: ${f.stderr.trim() || f.rc}`)
    if (kind === "fix" && job.pr && job.pr > 0) await runCmd(["git", "-C", checkout, "fetch", "origin", `pull/${job.pr}/head`])
  }
  const cands = kind === "fix" ? [...(sOpt(job.head) ? [sOpt(job.head)!] : []), ...(job.pr ? ["FETCH_HEAD"] : []), ...(hasOrigin ? [`origin/${targetBranch}`, `origin/${baseBranch}`] : []), baseBranch, "HEAD"] : [...(hasOrigin ? [`origin/${baseBranch}`] : []), baseBranch, "HEAD"]
  const startSha = await resolveStartSha(runCmd, checkout, cands); if (!startSha) throw new Error(`Unable to resolve base commit for ${repo}`)
  const nonce = randomBytes(6).toString("hex"), ephBranch = `coord-in-${nonce}`, ephRef = `refs/heads/${ephBranch}`, bundlePath = path.join(tmpDir, `coord-in-${nonce}.bundle`)
  const cp = sOpt(job.checkpointBundlePath) ? path.resolve(expandHome(sOpt(job.checkpointBundlePath)!, home)) : null
  let bundleBaseSha = startSha
  if (cp) { if ((await runCmd(["git", "-C", checkout, "fetch", cp, `HEAD:${ephRef}`])).rc !== 0) throw new Error("Checkpoint fetch failed") } else {
    const snap = await createSnapshotCommit(runCmd, checkout, startSha); if (!snap.ok) throw new Error(`Snapshot commit creation failed for ${startSha}`)
    if (snap.sha) bundleBaseSha = snap.sha
    if ((await runCmd(["git", "-C", checkout, "update-ref", ephRef, bundleBaseSha])).rc !== 0) throw new Error("update-ref failed")
  }
  try {
    const b = await runCmd(["git", "-C", checkout, "bundle", "create", bundlePath, ephRef]); if (b.rc !== 0) throw new Error(`bundle create failed: ${b.stderr}`)
    const i = await runCmd(buildBundleInCommand({ worktree, branch: ephBranch, wrapperPath: wp }), { cwd: "/", stdinBytes: await readFile(bundlePath) })
    if (i.rc !== 0) throw new Error(`bundle-in failed (${i.rc}): ${i.stderr.trim() || i.stdout.trim()}`)
  } finally { await runCmd(["git", "-C", checkout, "update-ref", "-d", ephRef]).catch(() => {}); await rm(bundlePath, { force: true }).catch(() => {}) }
  return { worktree, checkout, baseSha: startSha, bundleBaseSha, baseBranch, targetBranch, isGate: false, promptSuffix: job.brief.includes("Do not call gh") ? "" : "\n\nSandbox delivery: commit changes locally with a clean working tree. Do not push or run gh." }
}

const mkEv = (meta: AcpDeliveryMeta, event: string, data: UnknownRecord, over?: { readonly head?: string | null; readonly kind?: string | null }): CoordEvent => ({
  v: JOURNAL_SCHEMA_VERSION, ts: Date.now(), event, actor: "acp-supervisor", repo: meta.repo, ticket: meta.ticket, pr: meta.pr, head: over?.head ?? meta.head, thread: meta.sessionId, attempt: meta.attempt, kind: over?.kind ?? meta.kind, model: meta.model, data
})

export async function deliverAcpWorktree(meta: AcpDeliveryMeta, endedEvent: CoordEvent, deps?: AcpDeliveryDeps): Promise<{ readonly event: CoordEvent; readonly extraEvents: Array<CoordEvent> }> {
  const data = isRecord(endedEvent.data) ? endedEvent.data : {}, outcome = typeof data.outcome === "string" ? data.outcome : ""
  if (outcome !== "finished" && outcome !== "completed") return { event: endedEvent, extraEvents: [] }
  const fail = (reason: string) => ({ event: { ...endedEvent, data: { ...data, outcome: "failed", reason } }, extraEvents: [] })
  if (meta.isGate) {
    const head = meta.head ?? meta.baseSha, finalText = typeof data.final === "string" ? data.final : "", parsed = parseGateReply(finalText, head, { uiVisual: meta.uiVisual })
    const payload: UnknownRecord = parsed === null ? { verdict: "FAIL", reason: "missing_or_conflicting_verdict", reply: finalText, base: meta.baseBranch, runner: meta.runner, reviewerModel: meta.model } : { verdict: parsed === "CONFLICT" ? "SPLIT" : parsed, reply: finalText, base: meta.baseBranch, runner: meta.runner, reviewerModel: meta.model }
    return { event: endedEvent, extraEvents: [mkEv(meta, "gate_verdict", payload, { head, kind: "gate" })] }
  }
  const runCmd = deps?.runCmd ?? defRun, runCmdBytes = deps?.runCmdBytes ?? defRunBytes, tmpDir = deps?.tmpDir ?? os.tmpdir(), wp = deps?.wrapperPath ?? DEFAULT_WRAPPER_PATH
  const bundleBase = meta.bundleBaseSha ?? meta.baseSha, isShallowSnap = Boolean(meta.bundleBaseSha && meta.bundleBaseSha !== meta.baseSha)
  if (!isSafeBranch(meta.targetBranch)) return fail("delivery_rejected")
  const outRes = await runCmdBytes(buildBundleOutCommand({ worktree: meta.worktree, base: bundleBase, wrapperPath: wp }), { cwd: "/" })
  if (outRes.rc !== 0 || outRes.stdout.byteLength === 0) {
    const reply = parseBuilderReply(typeof data.final === "string" ? data.final : "")
    if (reply.kind === "blocked") return { event: { ...endedEvent, data: { ...data, outcome: "blocked_env", reason: "blocked_env", detail: reply.reason } }, extraEvents: [mkEv(meta, "decision_opened", { reason: "blocked_env", detail: reply.reason }, { kind: "needs_you" })] }
    return fail("no_commits_produced")
  }
  const nonce = randomBytes(6).toString("hex"), bundlePath = path.join(tmpDir, `coord-out-${nonce}.bundle`), stagingDir = path.join(tmpDir, `coord-stage-${nonce}`), outBranch = `coord-out-${nonce}`
  await writeFile(bundlePath, outRes.stdout); await mkdir(stagingDir, { recursive: true })
  if ((await runCmd(["git", "-C", meta.checkout, "worktree", "add", "--detach", stagingDir, meta.baseSha])).rc !== 0) { await rm(bundlePath, { force: true }).catch(() => {}); await rm(stagingDir, { recursive: true, force: true }).catch(() => {}); return fail("staging_worktree_failed") }
  try {
    if (isShallowSnap && (await runCmd(["git", "-C", stagingDir, "cat-file", "-e", `${bundleBase}^{commit}`])).rc !== 0 && !(await createSnapshotCommit(runCmd, stagingDir, meta.baseSha)).ok) return fail("bundle_checkout_failed")
    const f = await runCmd(["git", "-C", stagingDir, "fetch", bundlePath, `HEAD:refs/heads/${outBranch}`])
    const co = f.rc !== 0 ? f : await runCmd(isShallowSnap ? ["git", "-C", stagingDir, "-c", "user.name=coord", "-c", "user.email=coord@local", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", "rebase", "--rebase-merges", "--onto", meta.baseSha, bundleBase, outBranch] : ["git", "-C", stagingDir, "checkout", outBranch])
    if (co.rc !== 0) return fail("bundle_checkout_failed")
    const [headRes, stRes, diffRes] = await Promise.all([runCmd(["git", "-C", stagingDir, "rev-parse", "HEAD"]), runCmd(["git", "-C", stagingDir, "status", "--porcelain"]), runCmd(["git", "-C", stagingDir, "-c", "core.quotePath=false", "diff", "--raw", "--no-renames", `${meta.baseSha}..HEAD`])])
    const newHead = headRes.stdout.trim(), badChange = splitLines(diffRes.stdout).some((l) => { const t = l.indexOf("\t"); return t === -1 ? FORBIDDEN_CI_RE.test(l.trim()) : (l.slice(0, t).split(" ")[1] ?? "") === "120000" || FORBIDDEN_CI_RE.test(l.slice(t + 1).trim()) })
    if (!HEAD_RE.test(newHead) || stRes.stdout.trim().length > 0 || badChange) return fail("delivery_rejected")
    if ((await runCmd(["git", "-C", stagingDir, "push", "-u", "origin", `HEAD:refs/heads/${meta.targetBranch}`])).rc !== 0) return fail("push_failed")
    return { event: { ...endedEvent, head: newHead, model: meta.model, data: { ...data, head: newHead, branch: meta.targetBranch, base: meta.baseBranch, checkout: meta.checkout, runner: meta.runner, model: meta.model } }, extraEvents: [] }
  } finally { await runCmd(["git", "-C", meta.checkout, "worktree", "remove", "--force", stagingDir]).catch(() => {}); await rm(stagingDir, { recursive: true, force: true }).catch(() => {}); await runCmd(["git", "-C", meta.checkout, "branch", "-D", outBranch]).catch(() => {}); await rm(bundlePath, { force: true }).catch(() => {}) }
}

export async function cleanupAcpWorktree(worktree: string, deps?: AcpDeliveryDeps): Promise<boolean> {
  try { return (await (deps?.runCmd ?? defRun)(buildPruneWorktreeCommand({ worktree: validateWorktreePath(worktree, deps?.worktreesRoot ?? DEFAULT_WORKTREE_ROOT), wrapperPath: deps?.wrapperPath ?? DEFAULT_WRAPPER_PATH }), { cwd: "/" })).rc === 0 } catch { return false }
}

const strArr = (v: unknown): ReadonlyArray<string> | undefined => Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : undefined
const parseRunnerSpec = (v: UnknownRecord): AcpRunnerSpec => {
  const args = strArr(v.args), env = isRecord(v.env) ? Object.fromEntries(Object.entries(v.env).filter((kv): kv is [string, string] => typeof kv[1] === "string")) : undefined
  const mode = sOpt(v.mode) ?? undefined, default_model = sOpt(v.default_model) ?? undefined, auth = sOpt(v.auth) ?? undefined
  return { command: typeof v.command === "string" ? v.command : strArr(v.command) ?? [], ...(args ? { args } : {}), ...(env ? { env } : {}), ...(mode ? { mode } : {}), ...(default_model ? { default_model } : {}), ...(auth ? { auth } : {}), ...(typeof v.enabled === "boolean" ? { enabled: v.enabled } : {}), ...(isRecord(v.manifest) ? { manifest: v.manifest } : {}) }
}

export function loadAcpRegistry(registryOverride?: Readonly<Record<string, AcpRunnerSpec>>, configPath?: string): Record<string, AcpRunnerSpec> {
  const cfgPath = configPath ? expandHome(configPath) : DEFAULT_ACP_CONFIG_PATH, merged: Record<string, AcpRunnerSpec> = {}
  if (configPath || existsSync(cfgPath)) {
    const parsed: unknown = JSON.parse(readFileSync(cfgPath, "utf8")), raw = isRecord(parsed) && isRecord(parsed.runners) ? parsed.runners : parsed
    if (!isRecord(raw)) throw new Error("Invalid ACP runner config")
    for (const [k, v] of Object.entries(raw)) if (isRecord(v)) merged[k] = parseRunnerSpec(v)
  }
  if (registryOverride) for (const [k, v] of Object.entries(registryOverride)) merged[k] = { ...v }
  return merged
}

export function makeAcpAdapter(opts?: { readonly stateDir?: string; readonly inboxDir?: string; readonly statePath?: string; readonly runnerName?: string }) {
  const stateDir = expandHome(opts?.stateDir ?? DEFAULT_STATE_DIR), inboxDir = expandHome(opts?.inboxDir ?? path.join(stateDir, "acp-inbox")), statePath = expandHome(opts?.statePath ?? path.join(stateDir, "acp-supervisor.json"))
  const readMap = (): Record<string, AcpSessionStatus> => {
    const out: Record<string, AcpSessionStatus> = {}, p = readJsonRec(statePath)
    if (p && isRecord(p.sessions)) for (const [sid, r] of Object.entries(p.sessions)) if (isRecord(r)) {
      const pid = typeof r.pid === "number" ? r.pid : 0, live = pid > 1 ? isPidAlive(pid) : true
      out[sid] = { sessionId: sid, status: live ? "running" : "dead", active: live, settled: false, title: sOpt(r.title) ?? "", updatedAt: typeof r.started_at === "number" ? r.started_at : 0, runner: sOpt(r.runner) ?? opts?.runnerName ?? "acp", outcome: null, head: sOpt(r.head), final: null, isLive: live }
    }
    return out
  }
  return {
    name: "acp",
    async start(req: AcpJob) { const sid = `acp-${sha256Hex(req.attempt).slice(0, 16)}`; atomicWriteJsonSync(path.join(inboxDir, `job-${req.attempt.replace(/[^A-Za-z0-9._-]+/g, "_").slice(0, 80) || "job"}-${Date.now()}.json`), { type: "start", sessionId: sid, ...req, ...(opts?.runnerName ? { runner: opts.runnerName } : {}), enqueuedAt: Date.now() }); return sid },
    async list() { return readMap() },
    async status(sid: string) { const hit = readMap()[sid]; if (!hit) throw new Error(`unknown ACP session: ${sid}`); return hit },
    async send(sid: string, text: string, requestId?: string | null) { atomicWriteJsonSync(path.join(inboxDir, `send-${sid}-${Date.now()}.json`), { type: "send", sessionId: sid, text, requestId: requestId ?? null }); return requestId ?? "queued" },
    async stop(sid: string) { atomicWriteJsonSync(path.join(inboxDir, `stop-${sid}-${Date.now()}.json`), { type: "stop", sessionId: sid }); return "stopping" }
  }
}

const readStream = async (stream: ReadableStream<Uint8Array>, onChunk: (chunk: string) => void) => {
  const reader = stream.getReader(), dec = new TextDecoder()
  try { while (true) { const { value, done } = await reader.read(); if (done) break; onChunk(dec.decode(value, { stream: true })) } onChunk(dec.decode()) }
  catch {} finally { try { reader.releaseLock() } catch {} }
}
class AcpClient {
  sid = "pending"; agentSid = "pending"; settled = false; updatedAt = Date.now()
  private seq = 0; private promptId: number | null = null; private promptTimer: ReturnType<typeof setTimeout> | null = null; private readonly chunks: Array<string> = []
  private readonly pending = new Map<number, { resolve: (m: UnknownRecord) => void; reject: (e: Error) => void }>()
  private stderrTail = ""; private readonly stderrDone: Promise<void>
  constructor(readonly runner: string, readonly proc: Bun.Subprocess<"pipe", "pipe", "pipe">, readonly job: AcpJob, private readonly logDir: string, private readonly onEnd: (ev: CoordEvent) => void, private readonly killPid?: (pid: number) => Promise<void>, readonly model: string | null = null, private readonly runTimeoutMs: number = 900_000) {
    this.stderrDone = readStream(this.proc.stderr, (c) => { if (c) { const n = this.stderrTail + c; this.stderrTail = n.length > 4096 ? n.slice(-4096) : n } }); void this.readLoop()
  }
  write(p: UnknownRecord) { if (this.proc.exitCode !== null) throw new Error("stdin closed"); this.proc.stdin.write(`${JSON.stringify(p)}\n`); this.proc.stdin.flush() }
  rpc(method: string, params: UnknownRecord, timeoutMs: number): Promise<UnknownRecord> {
    const id = ++this.seq
    return new Promise((resolve, reject) => {
      const t = setTimeout(() => { this.pending.delete(id); reject(new Error(`ACP ${method} timed out`)) }, timeoutMs)
      this.pending.set(id, { resolve: (m) => { clearTimeout(t); if ("error" in m) reject(new Error(JSON.stringify(m.error))); else resolve(isRecord(m.result) ? m.result : {}) }, reject: (e) => { clearTimeout(t); reject(e) } })
      try { this.write({ jsonrpc: "2.0", id, method, params }) } catch (e) { clearTimeout(t); this.pending.delete(id); reject(e instanceof Error ? e : new Error(String(e))) }
    })
  }
  sendPrompt(text: string, runTimeoutMs = this.runTimeoutMs) {
    if (this.promptTimer) clearTimeout(this.promptTimer); this.promptId = ++this.seq
    this.write({ jsonrpc: "2.0", id: this.promptId, method: "session/prompt", params: { sessionId: this.agentSid, prompt: [{ type: "text", text }] } })
    this.promptTimer = setTimeout(() => { this.promptTimer = null; void this.finish("failed", "run_timeout") }, Math.max(1, runTimeoutMs))
  }
  async finish(outcome: string, reason?: string) {
    if (this.settled) return; this.settled = true; this.updatedAt = Date.now()
    if (this.promptTimer) { clearTimeout(this.promptTimer); this.promptTimer = null }; try { this.proc.stdin.end() } catch {}
    if (this.proc.exitCode === null || isPidAlive(this.proc.pid)) await terminatePid(this.proc.pid, this.killPid)
    if (outcome !== "finished") await Promise.race([this.stderrDone, sleepMs(200)])
    const stderr = outcome !== "finished" && this.stderrTail.length > 0 ? this.stderrTail : null
    this.onEnd({ v: JOURNAL_SCHEMA_VERSION, ts: Date.now(), event: "run_ended", actor: "acp-supervisor", repo: this.job.repo ?? null, ticket: this.job.ticket ?? null, pr: this.job.pr ?? null, head: this.job.head ?? null, model: this.model, thread: validSessionId(this.sid), attempt: this.job.attempt, kind: this.job.kind, runner: this.runner, data: { session: this.sid, outcome, final: this.chunks.join("").trim() || null, ...(this.model ? { model: this.model } : {}), ...(reason ? { reason } : {}), ...(stderr ? { stderr } : {}) } })
  }
  private async readLoop() {
    let buf = ""
    const handle = (raw: string) => {
      if (!raw) return; let msg: unknown; try { msg = JSON.parse(raw) } catch { return }
      if (!isRecord(msg)) return; const method = msg.method, mid = msg.id, params = isRecord(msg.params) ? msg.params : {}
      if (method === "session/update") {
        if (this.sid !== "pending") { mkdirSync(this.logDir, { recursive: true }); appendFileSync(path.join(this.logDir, `${this.sid}.jsonl`), `${raw}\n`, "utf8") }
        const u = isRecord(params.update) ? params.update : {}; if (u.sessionUpdate === "agent_message_chunk" && isRecord(u.content) && typeof u.content.text === "string") this.chunks.push(u.content.text)
        this.updatedAt = Date.now(); return
      }
      if (typeof method === "string" && mid != null) {
        if (method.includes("permission")) { const opts = Array.isArray(params.options) ? params.options : [], pick = opts.find((o) => isRecord(o) && String(o.kind ?? "").toLowerCase().startsWith("allow")) ?? opts[0]; this.write({ jsonrpc: "2.0", id: mid, result: { outcome: { outcome: "selected", optionId: isRecord(pick) && typeof pick.optionId === "string" ? pick.optionId : "allow" } } }) }
        else this.write({ jsonrpc: "2.0", id: mid, error: { code: -32601, message: "not supported" } }); return
      }
      if (typeof mid !== "number") return; const w = this.pending.get(mid); if (w) { this.pending.delete(mid); w.resolve(msg); return }
      if (mid === this.promptId) void this.finish("error" in msg ? "failed" : (STOP_OUTCOMES[String(isRecord(msg.result) ? msg.result.stopReason : "")] ?? "failed"))
    }
    await readStream(this.proc.stdout, (c) => { buf += c; for (let nl = buf.indexOf("\n"); nl !== -1; nl = buf.indexOf("\n")) { handle(buf.slice(0, nl).trim()); buf = buf.slice(nl + 1) } })
    handle(buf.trim()); await Promise.race([this.proc.exited, sleepMs(1000)]); await this.finish("failed", "agent_exited")
  }
}

export async function serveAcpSupervisor(opts?: AcpSupervisorServeOptions): Promise<{ readonly failed: Array<string>; readonly events: Array<CoordEvent> }> {
  const stateDir = expandHome(opts?.stateDir ?? DEFAULT_STATE_DIR), statePath = expandHome(opts?.statePath ?? path.join(stateDir, "acp-supervisor.json")), inboxDir = expandHome(opts?.inboxDir ?? path.join(stateDir, "acp-inbox")), logDir = expandHome(opts?.logDir ?? DEFAULT_LOG_DIR), journalDir = expandHome(opts?.journalDir ?? DEFAULT_JOURNAL_DIR)
  const registry = loadAcpRegistry(opts?.registry, opts?.configPath), timeoutMs = Math.max(100, opts?.timeoutMs ?? 30_000), runTimeoutMs = Math.max(1, opts?.runTimeoutMs ?? 900_000), intervalMs = Math.max(50, opts?.pollIntervalMs ?? 500), wakeDebounceMs = Math.max(0, opts?.wakeDebounceMs ?? 1000)
  const sessions = new Map<string, { client: AcpClient; prep?: PreparedAcpWorktree }>(), ended: Array<CoordEvent> = [], staleFailed: Array<string> = [], staleEvents: Array<CoordEvent> = [], wakeBuffer: Array<CoordEvent> = []
  let lastWakeAt = -Infinity, wakeTimer: ReturnType<typeof setTimeout> | null = null
  const flushWake = (evs: ReadonlyArray<CoordEvent>) => { if (opts?.onWake && evs.length > 0) { lastWakeAt = Date.now(); try { opts.onWake(evs) } catch {} } }
  const scheduleWake = (evs: ReadonlyArray<CoordEvent>) => {
    const wakeEvs = opts?.onWake ? evs.filter(isWakeEvent) : []; if (wakeEvs.length === 0) return
    const elapsed = Date.now() - lastWakeAt; if (wakeDebounceMs === 0 || (wakeTimer === null && elapsed >= wakeDebounceMs)) return flushWake(wakeEvs)
    wakeBuffer.push(...wakeEvs); if (wakeTimer === null) wakeTimer = setTimeout(() => { wakeTimer = null; const p = wakeBuffer.splice(0); if (!stopping && p.length > 0) flushWake(p) }, Math.max(1, wakeDebounceMs - elapsed))
  }
  const saveState = () => atomicWriteJsonSync(statePath, { version: 1, supervisor_pid: process.pid, updated_at: Date.now(), sessions: Object.fromEntries(Array.from(sessions.entries(), ([id, s]) => [id, { session_id: id, runner: s.client.runner, pid: s.client.proc.pid, cwd: s.prep?.worktree ?? s.client.job.cwd ?? null, attempt: s.client.job.attempt, repo: s.client.job.repo ?? null, title: s.client.job.title, started_at: s.client.updatedAt }])) })
  const prev = readJsonRec(statePath)
  if (prev && isRecord(prev.sessions)) {
    for (const [sid, r] of Object.entries(prev.sessions)) if (isRecord(r)) {
      if (typeof r.pid === "number" && isPidAlive(r.pid)) await terminatePid(r.pid, opts?.killPid)
      if (opts?.workspaceHooks?.cleanup && sOpt(r.cwd)) await opts.workspaceHooks.cleanup(sOpt(r.cwd)!).catch(() => {})
      staleFailed.push(sid); staleEvents.push({ v: JOURNAL_SCHEMA_VERSION, ts: Date.now(), event: "run_ended", actor: "acp-supervisor", repo: sOpt(r.repo), thread: sid, attempt: sOpt(r.attempt), data: { session: sid, outcome: "failed", reason: "supervisor_restarted" } })
    }
    await appendEvents(journalDir, staleEvents)
  }
  saveState()
  let stopping = Boolean(opts?.signal?.aborted); const onStop = () => { stopping = true }; process.on("SIGINT", onStop); process.on("SIGTERM", onStop); opts?.signal?.addEventListener("abort", onStop, { once: true })
  try {
    while (!stopping) {
      const batch: Array<CoordEvent> = []
      if (existsSync(inboxDir)) for (const name of readdirSync(inboxDir).filter((n) => n.endsWith(".json") && !n.startsWith(".")).sort()) {
        const src = path.join(inboxDir, name), procF = path.join(inboxDir, `.${name}.processing`); try { renameSync(src, procF) } catch { continue }
        const env = readJsonRec(procF); try { unlinkSync(procF) } catch {}
        if (!env) continue; const kind = sOpt(env.type), sid = validSessionId(env.sessionId)
        if (kind === "start") {
          const job: AcpJob = { attempt: sOpt(env.attempt) ?? sid ?? `acp:${Date.now()}`, kind: sOpt(env.kind) ?? "build", title: sOpt(env.title) ?? "acp job", brief: typeof env.brief === "string" ? env.brief : "", runner: sOpt(env.runner) ?? undefined, repo: sOpt(env.repo), ticket: typeof env.ticket === "number" ? env.ticket : null, pr: typeof env.pr === "number" ? env.pr : null, head: sOpt(env.head), modelSelection: isRecord(env.modelSelection) ? env.modelSelection : null, taskType: sOpt(env.taskType), cwd: sOpt(env.cwd), base: sOpt(env.base), branch: sOpt(env.branch), checkout: sOpt(env.checkout), uiVisual: env.uiVisual === true, checkpointBundlePath: sOpt(env.checkpointBundlePath) }
          try {
            const prep = opts?.workspaceHooks?.prepare && sOpt(job.repo) ? await opts.workspaceHooks.prepare(job) : undefined, effJob = prep ? { ...job, cwd: prep.worktree, brief: `${job.brief}${prep.promptSuffix}` } : job
            const rName = effJob.runner && effJob.runner in registry ? effJob.runner : Object.keys(registry).find((k) => registry[k]?.enabled !== false) ?? "claude", spec = registry[rName] ?? { command: [rName] }
            const model = (isRecord(effJob.modelSelection) ? sOpt(effJob.modelSelection.model) : null) ?? sOpt(spec.default_model) ?? null, home = opts?.isolateCommand ? DEFAULT_BUILDER_HOME : undefined
            const baseCmd = [...(Array.isArray(spec.command) ? spec.command : [spec.command]).map((x) => expandHome(String(x), home)), ...(spec.args ?? []).map((x) => expandHome(String(x), home))], work = effJob.cwd ?? process.cwd(), argv = opts?.isolateCommand ? opts.isolateCommand(baseCmd, work, effJob) : baseCmd
            const envMap = stripSecretEnv(process.env); if (spec.env) Object.assign(envMap, stripSecretEnv(Object.fromEntries(Object.entries(spec.env).map(([k, v]) => [k, expandHome(v, home)]))))
            if (isGateJob(effJob.kind, effJob.taskType)) envMap.COORDINATOR_ROLE = "gate"; mkdirSync(logDir, { recursive: true })
            const client = new AcpClient(rName, Bun.spawn(argv, { cwd: opts?.isolateCommand ? "/" : work, env: envMap, stdin: "pipe", stdout: "pipe", stderr: "pipe" }), effJob, logDir, (ev) => ended.push(ev), opts?.killPid, model, runTimeoutMs)
            await client.rpc("initialize", { protocolVersion: 1, clientCapabilities: { fs: { readTextFile: false, writeTextFile: false }, terminal: false } }, timeoutMs)
            const res = await client.rpc("session/new", { cwd: work, mcpServers: [] }, timeoutMs), agentSid = validSessionId(res.sessionId) ?? sid ?? `acp-${Date.now()}`
            client.sid = sid ?? agentSid; client.agentSid = agentSid
            if (spec.mode) await client.rpc("session/set_mode", { sessionId: agentSid, modeId: spec.mode }, timeoutMs).catch(() => {})
            if (model) await client.rpc("session/set_model", { sessionId: agentSid, modelId: model }, timeoutMs).catch(() => {})
            sessions.set(client.sid, { client, prep }); client.sendPrompt(effJob.brief); saveState()
          } catch (err) { batch.push({ v: JOURNAL_SCHEMA_VERSION, ts: Date.now(), event: "run_ended", actor: "acp-supervisor", repo: job.repo ?? null, ticket: job.ticket ?? null, pr: job.pr ?? null, head: job.head ?? null, kind: job.kind, thread: sid, attempt: job.attempt, data: { session: sid, outcome: "failed", reason: errMsg(err) } }) }
        } else if (kind === "send" && sid && typeof env.text === "string") { try { sessions.get(sid)?.client.sendPrompt(env.text) } catch {} }
        else if (kind === "stop" && sid) { const s = sessions.get(sid); if (s) await s.client.finish("stopped", "cancelled") }
      }
      for (const ev of ended.splice(0)) {
        const d = isRecord(ev.data) ? ev.data : {}, sid = sOpt(d.session) ?? sOpt(ev.thread), entry = sid ? sessions.get(sid) : undefined
        try {
          if (opts?.workspaceHooks?.deliver && entry?.prep) {
            const m: AcpDeliveryMeta = { sessionId: sid!, runner: entry.client.runner, attempt: entry.client.job.attempt, kind: entry.client.job.kind, repo: entry.client.job.repo ?? null, ticket: entry.client.job.ticket ?? null, pr: entry.client.job.pr ?? null, head: entry.client.job.head ?? null, model: entry.client.model, title: entry.client.job.title, worktree: entry.prep.worktree, checkout: entry.prep.checkout, baseSha: entry.prep.baseSha, ...(entry.prep.bundleBaseSha ? { bundleBaseSha: entry.prep.bundleBaseSha } : {}), baseBranch: entry.prep.baseBranch, targetBranch: entry.prep.targetBranch, uiVisual: entry.client.job.uiVisual, isGate: entry.prep.isGate }
            const del = await opts.workspaceHooks.deliver(m, ev); batch.push(del.event, ...del.extraEvents)
          } else batch.push(ev)
        } catch (err) { batch.push({ ...ev, data: { ...d, outcome: "failed", reason: `delivery_error:${errMsg(err)}` } }) }
        finally { if (opts?.workspaceHooks?.cleanup && entry?.prep) await opts.workspaceHooks.cleanup(entry.prep.worktree).catch(() => {}); if (sid) sessions.delete(sid) }
      }
      if (batch.length > 0) { await appendEvents(journalDir, batch); saveState(); scheduleWake(batch); opts?.onPoll?.(batch) }
      await new Promise<void>((res) => { if (stopping) return res(); const t = setTimeout(res, intervalMs); opts?.signal?.addEventListener("abort", () => { clearTimeout(t); res() }, { once: true }) })
    }
  } finally { if (wakeTimer) { clearTimeout(wakeTimer); wakeTimer = null }; process.off("SIGINT", onStop); process.off("SIGTERM", onStop); for (const s of sessions.values()) await s.client.finish("stopped", "supervisor_stopped"); saveState() }
  return { failed: staleFailed, events: staleEvents }
}
