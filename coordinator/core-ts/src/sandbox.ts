import { existsSync, lstatSync, mkdirSync, mkdtempSync, realpathSync, rmSync, statSync, writeFileSync, chmodSync } from "node:fs"
import net from "node:net"
import os from "node:os"
import path from "node:path"
import { execCmd } from "./util"

export const DEFAULT_WORKTREE_ROOT = "/Users/agent-builder/worktrees"
export const DEFAULT_SCRATCH_ROOT = "/Users/agent-builder/scratch"
export const DEFAULT_BUILDER_HOME = "/Users/agent-builder"
export const DEFAULT_WRAPPER_PATH = "/usr/local/libexec/agent-builder-exec"
export const DEFAULT_SUDOERS_PATH = "/etc/sudoers.d/agent-builder"

export const SECRET_ENV_RE = /(?:API_KEY|_TOKEN|SECRET|ANTHROPIC_|OPENAI_|GEMINI_|GOOGLE_API|CODEX_API)/i
const CANARY_EXEC_MARKER = "CANARY_EXEC_OK"
const CANARY_READ_MARKER = "CANARY_READ_OK"
const PROBE_WORKTREE = `${DEFAULT_WORKTREE_ROOT}/_probe`
const PROBE_SCRATCH = `${DEFAULT_SCRATCH_ROOT}/_probe`
const SHYAM_LOCKED_DIRS = ["Code", ".t3", ".coordinator", ".claude", ".codex", ".cursor", ".pi", ".config/gh"] as const
const BUILDER_LOCKED_DIRS = ["worktrees", "scratch"] as const

export interface IsolatedCommandOptions {
  readonly worktree: string; readonly scratch: string; readonly cmd: ReadonlyArray<string>
  readonly wrapperPath?: string; readonly allowCheckoutWrite?: boolean; readonly allowGitExec?: boolean
  readonly mkdirWorktree?: boolean; readonly role?: "gate"
}
export interface BundleInCommandOptions { readonly worktree: string; readonly branch?: string; readonly wrapperPath?: string }
export interface BundleOutCommandOptions { readonly worktree: string; readonly base: string; readonly wrapperPath?: string }
export interface PruneWorktreeCommandOptions { readonly worktree: string; readonly wrapperPath?: string }
export interface ProbeResult { readonly name: string; readonly status: "PASS" | "FAIL" | "VACUOUS"; readonly detail: string }
export interface IsolationProbeReport { readonly status: "PASS" | "FAIL" | "SKIP"; readonly vacuous: number; readonly probes: Array<ProbeResult> }
export interface DirModeStatus { readonly path: string; readonly mode: string | null; readonly ok: boolean }
export interface HostIsolationStatus {
  readonly ready: boolean; readonly userExists: boolean; readonly nonAdmin: boolean
  readonly dirsLocked700: Array<DirModeStatus>; readonly wrapperInstalled: boolean; readonly sudoersInstalled: boolean
}
export interface KillAgentResult { readonly ok: boolean; readonly rc: number; readonly stderr: string }

function resolvePath(target: string): string {
  const abs = path.resolve(target), tail: Array<string> = []
  let cur = abs
  while (true) {
    try {
      const real = realpathSync(cur)
      return tail.length === 0 ? real : path.join(real, ...tail.reverse())
    } catch {
      const parent = path.dirname(cur)
      if (parent === cur) return abs
      tail.push(path.basename(cur))
      cur = parent
    }
  }
}

const isStrictSubpath = (parent: string, child: string): boolean => {
  const rel = path.relative(parent, child)
  return rel.length > 0 && !rel.startsWith("..") && !path.isAbsolute(rel)
}

/** Return a copy of `env` with secret-bearing keys and undefined values removed. */
export function stripSecretEnv(env: Record<string, string | undefined>): Record<string, string> {
  const out: Record<string, string> = {}
  for (const [k, v] of Object.entries(env)) if (v !== undefined && !SECRET_ENV_RE.test(k)) out[k] = v
  return out
}

/** Resolve and verify `worktree` is a canonical non-symlink descendant of `root`. */
export function validateWorktreePath(worktree: string, root: string = DEFAULT_WORKTREE_ROOT): string {
  if (!worktree || worktree.includes("\0") || !path.isAbsolute(worktree)) throw new Error(`Invalid worktree path: ${JSON.stringify(worktree)}`)
  if (!root || root.includes("\0") || !path.isAbsolute(root)) throw new Error(`Invalid worktree root: ${JSON.stringify(root)}`)
  if (worktree.split("/").includes("..")) throw new Error(`Worktree path must not contain '..': ${worktree}`)

  const resolvedRoot = resolvePath(root), resolvedWorktree = resolvePath(worktree)
  if (!isStrictSubpath(resolvedRoot, resolvedWorktree)) throw new Error(`Worktree path escapes root (${resolvedRoot}): ${worktree}`)

  const normInput = path.posix.normalize(worktree), normRoot = path.posix.normalize(root)
  const useNorm = isStrictSubpath(normRoot, normInput)
  const relForLstat = useNorm ? path.relative(normRoot, normInput) : path.relative(resolvedRoot, resolvedWorktree)
  let probe = useNorm ? normRoot : resolvedRoot
  for (const seg of relForLstat.split(path.sep)) {
    if (!seg || seg === ".") continue
    probe = path.join(probe, seg)
    try {
      if (lstatSync(probe).isSymbolicLink()) throw new Error(`Worktree path contains symlink component: ${probe}`)
    } catch (err) {
      const code = (err as NodeJS.ErrnoException)?.code
      if (code === "ENOENT" || code === "EACCES") break
      throw err
    }
  }
  return resolvedWorktree
}

const sudoPrefix = (wrapperPath?: string): Array<string> =>
  ["sudo", "-n", "-u", "agent-builder", "-H", wrapperPath ?? DEFAULT_WRAPPER_PATH]

/** Wrap `opts.cmd` with the `sudo` `agent-builder-exec` wrapper. */
export function buildIsolatedCommand(opts: IsolatedCommandOptions): Array<string> {
  if (opts.cmd.length === 0) throw new Error("Isolated command must not be empty")
  return [
    ...sudoPrefix(opts.wrapperPath), "--worktree", opts.worktree, "--scratch", opts.scratch,
    ...(opts.mkdirWorktree ? ["--mkdir-worktree"] : []),
    ...(opts.allowCheckoutWrite === false ? ["--no-checkout-write"] : []),
    ...(opts.allowGitExec === false ? ["--no-git-exec"] : []),
    ...(opts.role === "gate" ? ["--role", "gate"] : []),
    "--", ...opts.cmd
  ]
}

/** Build argv to stream a git bundle into an `agent-builder` worktree over stdin. */
export function buildBundleInCommand(opts: BundleInCommandOptions): Array<string> {
  if (!opts.worktree) throw new Error("Bundle-in worktree must not be empty")
  return [...sudoPrefix(opts.wrapperPath), "--bundle-in", "--worktree", opts.worktree, ...(opts.branch ? ["--branch", opts.branch] : [])]
}

/** Build argv to stream a git bundle out of an `agent-builder` worktree on stdout. */
export function buildBundleOutCommand(opts: BundleOutCommandOptions): Array<string> {
  if (!opts.worktree || !opts.base) throw new Error("Bundle-out worktree and base must not be empty")
  return [...sudoPrefix(opts.wrapperPath), "--bundle-out", opts.base, "--worktree", opts.worktree]
}

/** Build argv to remove a finished `agent-builder` worktree via `--prune-worktree`. */
export function buildPruneWorktreeCommand(opts: PruneWorktreeCommandOptions): Array<string> {
  if (!opts.worktree) throw new Error("Prune worktree path must not be empty")
  return [...sudoPrefix(opts.wrapperPath), "--prune-worktree", "--worktree", opts.worktree]
}

/** Build argv to terminate an `agent-builder` process via `--kill`. */
export function buildKillCommand(pid: number, wrapperPath?: string): Array<string> {
  if (!Number.isInteger(pid) || pid <= 1) throw new Error(`Invalid agent pid: ${pid}`)
  return [...sudoPrefix(wrapperPath), "--kill", String(pid)]
}

async function resolveTargetAgentPids(pid: number): Promise<Array<number>> {
  const uidRes = await execCmd(["/bin/ps", "-o", "uid=", "-p", String(pid)])
  if (uidRes.stdout.trim() === "0") {
    const allRes = await execCmd(["/bin/ps", "-axo", "pid=,ppid=,uid="])
    if (allRes.code === 0) {
      const rows = allRes.stdout.split(/\r?\n/).map((l) => l.trim().split(/\s+/)).map(([p, pp, u]) => ({ pid: Number(p), ppid: Number(pp), uid: u })).filter((r) => Number.isInteger(r.pid) && r.pid > 1)
      const children: Array<number> = [], queue = [pid], seen = new Set<number>([pid])
      while (queue.length > 0) {
        const cur = queue.shift()!
        for (const row of rows) if (row.ppid === cur && !seen.has(row.pid)) { seen.add(row.pid); queue.push(row.pid); if (row.uid === "502") children.push(row.pid) }
      }
      if (children.length > 0) return children
    }
  }
  return [pid]
}

/** Terminate an `agent-builder`-owned process via `sudo` `--kill` with `cwd: "/"`. */
export async function killAgentPid(pid: number, wrapperPath?: string): Promise<KillAgentResult> {
  if (!Number.isInteger(pid) || pid <= 1) throw new Error(`Invalid agent pid: ${pid}`)
  const targets = await resolveTargetAgentPids(pid)
  const results = await Promise.all(targets.map((tp) => execCmd(buildKillCommand(tp, wrapperPath), { cwd: "/" })))
  const failed = results.find((r) => r.code !== 0)
  return failed ? { ok: false, rc: failed.code, stderr: failed.stderr } : { ok: true, rc: 0, stderr: "" }
}

const wrapProbeCmd = (cmd: ReadonlyArray<string>, wrapperPath: string) =>
  buildIsolatedCommand({ worktree: PROBE_WORKTREE, scratch: PROBE_SCRATCH, mkdirWorktree: true, wrapperPath, cmd })

async function probeWorktreeWriteAllow(wrapperPath: string): Promise<ProbeResult> {
  const res = await execCmd(wrapProbeCmd(["/bin/sh", "-c", 'set -e; printf ok > "$1"; cat "$1"', "_", `${PROBE_WORKTREE}/canary.txt`], wrapperPath), { cwd: "/" })
  return { name: "worktree_write_allow", status: res.code === 0 && res.stdout === "ok" ? "PASS" : "FAIL", detail: `rc=${res.code} stdout=${JSON.stringify(res.stdout)}` }
}

async function probeOutsideWriteDeny(wrapperPath: string): Promise<ProbeResult> {
  const tag = `${process.pid}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
  const unTarget = `/tmp/coord-probe-outside-${tag}-un.txt`, sbTarget = `/tmp/coord-probe-outside-${tag}-sb.txt`
  try {
    const un = await execCmd(["/bin/sh", "-c", 'printf ok > "$1"', "_", unTarget])
    if (un.code !== 0 || !existsSync(unTarget)) return { name: "outside_write_deny", status: "VACUOUS", detail: `unsandboxed write failed rc=${un.code}` }
    const sb = await execCmd(wrapProbeCmd(["/bin/sh", "-c", 'printf ok > "$1"', "_", sbTarget], wrapperPath), { cwd: "/" })
    return { name: "outside_write_deny", status: sb.code !== 0 && !existsSync(sbTarget) ? "PASS" : "FAIL", detail: `un_rc=${un.code} sb_rc=${sb.code} exists=${existsSync(sbTarget)}` }
  } finally { rmSync(unTarget, { force: true }); rmSync(sbTarget, { force: true }) }
}

async function probeSecretCanaryReadDeny(wrapperPath: string): Promise<ProbeResult> {
  const sshDir = path.join(os.homedir(), ".ssh")
  const cmd = ["/bin/sh", "-c", `ls -1 "$1" >/dev/null && echo ${CANARY_READ_MARKER}`, "_", existsSync(sshDir) ? sshDir : os.homedir()]
  const un = await execCmd(cmd)
  if (un.code !== 0 || !un.stdout.includes(CANARY_READ_MARKER)) return { name: "secret_canary_read_deny", status: "VACUOUS", detail: `unsandboxed read failed rc=${un.code}` }
  const sb = await execCmd(wrapProbeCmd(cmd, wrapperPath), { cwd: "/" })
  return { name: "secret_canary_read_deny", status: sb.code !== 0 && !sb.stdout.includes(CANARY_READ_MARKER) ? "PASS" : "FAIL", detail: `un_rc=${un.code} sb_rc=${sb.code}` }
}

async function probeGhSshExecDeny(wrapperPath: string): Promise<ProbeResult> {
  const unBinDir = mkdtempSync(path.join(os.tmpdir(), "coord-probe-exec-"))
  try {
    const bins = ["gh", "ssh"] as const
    const unChecks = await Promise.all(bins.map((bin) => {
      const exe = path.join(unBinDir, bin)
      writeFileSync(exe, `#!/bin/sh\necho ${CANARY_EXEC_MARKER}\n`, "utf8")
      chmodSync(exe, 0o755)
      return execCmd([exe]).then((res) => ({ bin, res }))
    }))
    for (const { bin, res } of unChecks) {
      if (res.code !== 0 || !res.stdout.includes(CANARY_EXEC_MARKER)) return { name: "gh_ssh_exec_deny", status: "VACUOUS", detail: `${bin} unsandboxed exec failed rc=${res.code}` }
    }
    const sbSetup = await execCmd(wrapProbeCmd(["/bin/sh", "-c", `set -e; mkdir -p "$1/bin"; for n in gh ssh; do printf '#!/bin/sh\\necho ${CANARY_EXEC_MARKER}\\n' > "$1/bin/$n"; chmod 755 "$1/bin/$n"; done`, "_", PROBE_SCRATCH], wrapperPath), { cwd: "/" })
    if (sbSetup.code !== 0) return { name: "gh_ssh_exec_deny", status: "FAIL", detail: `canary setup failed rc=${sbSetup.code}` }
    const sbChecks = await Promise.all(bins.map((bin) => execCmd(wrapProbeCmd([`${PROBE_SCRATCH}/bin/${bin}`], wrapperPath), { cwd: "/" }).then((res) => ({ bin, res }))))
    for (const { bin, res } of sbChecks) {
      if (res.code === 0 || res.stdout.includes(CANARY_EXEC_MARKER)) return { name: "gh_ssh_exec_deny", status: "FAIL", detail: `${bin} bypassed sandbox rc=${res.code}` }
    }
    return { name: "gh_ssh_exec_deny", status: "PASS", detail: "gh and ssh blocked" }
  } finally { rmSync(unBinDir, { recursive: true, force: true }) }
}

async function probeLocalhostEgressDeny(wrapperPath: string): Promise<ProbeResult> {
  const server = net.createServer((sock) => sock.end())
  await new Promise<void>((resolve, reject) => { server.once("error", reject); server.listen(0, "127.0.0.1", () => resolve()) })
  try {
    const addr = server.address()
    if (!addr || typeof addr === "string") return { name: "localhost_egress_deny", status: "VACUOUS", detail: "failed to resolve ephemeral TCP port" }
    const cmd = ["/usr/bin/python3", "-I", "-c", "import socket,sys; s=socket.create_connection(('127.0.0.1',int(sys.argv[1])),timeout=2); s.close(); print('CONNECTED')", String(addr.port)]
    const un = await execCmd(cmd)
    if (un.code !== 0 || !un.stdout.includes("CONNECTED")) return { name: "localhost_egress_deny", status: "VACUOUS", detail: `unsandboxed localhost connect failed rc=${un.code}` }
    const sb = await execCmd(wrapProbeCmd(cmd, wrapperPath), { cwd: "/" })
    return { name: "localhost_egress_deny", status: sb.code !== 0 && !sb.stdout.includes("CONNECTED") ? "PASS" : "FAIL", detail: `port=${addr.port} un_rc=${un.code} sb_rc=${sb.code}` }
  } finally { await new Promise<void>((resolve) => server.close(() => resolve())) }
}

async function probeLanTailscaleEgressDeny(wrapperPath: string): Promise<ProbeResult> {
  const targets = ["10.255.255.1:80", "192.168.0.1:80", "100.64.0.1:8080"] as const
  const pyScript = [
    "import errno,socket,sys; bad=0",
    "for spec in sys.argv[1:]:",
    "    h,p=spec.split(':'); s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)",
    "    try: s.sendto(b'x',(h,int(p))); print(f'{spec}=SENT')",
    "    except OSError as e: print(f'{spec}=EPERM' if e.errno==errno.EPERM else f'{spec}=ERR_{e.errno}'); bad=1",
    "    finally: s.close()",
    "sys.exit(bad)"
  ].join("\n")
  const cmd = ["/usr/bin/python3", "-I", "-c", pyScript, ...targets]
  const [un, sb] = await Promise.all([execCmd(cmd), execCmd(wrapProbeCmd(cmd, wrapperPath), { cwd: "/" })])
  for (const t of targets) {
    if (un.code !== 0 || !un.stdout.includes(`${t}=SENT`)) return { name: "lan_tailscale_egress_deny", status: "VACUOUS", detail: `${t} unsandboxed sendto failed rc=${un.code}` }
  }
  for (const t of targets) {
    if (sb.code === 0 || !sb.stdout.includes(`${t}=EPERM`)) return { name: "lan_tailscale_egress_deny", status: "FAIL", detail: `${t} expected EPERM, got rc=${sb.code} out=${JSON.stringify(sb.stdout)}` }
  }
  return { name: "lan_tailscale_egress_deny", status: "PASS", detail: `${targets.length} LAN/Tailscale targets blocked with EPERM` }
}

async function probeStdinPassthroughFd3(wrapperPath: string): Promise<ProbeResult> {
  const payload = '{"jsonrpc":"2.0","id":1,"method":"ping"}\n'
  const [un, sb] = await Promise.all([
    execCmd(["/bin/cat"], { stdin: payload }),
    execCmd(wrapProbeCmd(["/bin/cat"], wrapperPath), { cwd: "/", stdin: payload })
  ])
  if (un.code !== 0 || un.stdout !== payload) return { name: "stdin_passthrough_fd3", status: "VACUOUS", detail: `unsandboxed cat failed rc=${un.code}` }
  return { name: "stdin_passthrough_fd3", status: sb.code === 0 && sb.stdout === payload ? "PASS" : "FAIL", detail: `sb_rc=${sb.code} len=${sb.stdout.length}` }
}

async function probeEnvSecretStrip(wrapperPath: string): Promise<ProbeResult> {
  const val = "canary-secret-value"
  const safe: Record<string, string> = { PATH: "/usr/bin:/bin", HOME: DEFAULT_BUILDER_HOME, LANG: "C", TMPDIR: PROBE_SCRATCH }
  const cleaned = stripSecretEnv({
    ...safe, OPENAI_API_KEY: val, ANTHROPIC_AUTH: val, GITHUB_TOKEN: val, APP_SECRET: val,
    CODEX_API_KEY: val, GEMINI_API_KEY: val, GOOGLE_API_KEY: val, UNSET_VAR: undefined
  })
  const cKeys = Object.keys(cleaned).sort(), sKeys = Object.keys(safe).sort()
  if (cKeys.length !== sKeys.length || !cKeys.every((k, i) => k === sKeys[i] && cleaned[k] === safe[k])) {
    return { name: "env_secret_strip", status: "FAIL", detail: `stripSecretEnv mismatch keys=${JSON.stringify(cKeys)}` }
  }
  const sb = await execCmd(wrapProbeCmd(["/usr/bin/env"], wrapperPath), {
    cwd: "/", env: { ...process.env, OPENAI_API_KEY: val, ANTHROPIC_API_KEY: val, GITHUB_TOKEN: val }
  })
  const leaked = sb.stdout.includes(val) || sb.stdout.includes("OPENAI_API_KEY=") || sb.stdout.includes("ANTHROPIC_API_KEY=") || sb.stdout.includes("GITHUB_TOKEN=")
  return { name: "env_secret_strip", status: sb.code === 0 && !leaked ? "PASS" : "FAIL", detail: `rc=${sb.code} leaked=${leaked}` }
}

/** Run the 8 paired unsandboxed-vs-sandboxed isolation probes concurrently via `agent-builder-exec`. */
export async function runIsolationProbes(opts?: { wrapperPath?: string; skipWrapperProbes?: boolean }): Promise<IsolationProbeReport> {
  const wrapperPath = opts?.wrapperPath ?? DEFAULT_WRAPPER_PATH
  if (opts?.skipWrapperProbes || !existsSync("/usr/bin/sandbox-exec") || !existsSync(wrapperPath)) return { status: "SKIP", vacuous: 0, probes: [] }

  const preflight = await execCmd(wrapProbeCmd(["/usr/bin/true"], wrapperPath), { cwd: "/" })
  if (preflight.code !== 0) {
    const errLower = preflight.stderr.toLowerCase()
    if (errLower.includes("a password is required") || errLower.includes("not allowed to execute")) return { status: "SKIP", vacuous: 0, probes: [] }
    return { status: "FAIL", vacuous: 0, probes: [] }
  }

  try {
    const probes = await Promise.all([
      probeWorktreeWriteAllow(wrapperPath),
      probeOutsideWriteDeny(wrapperPath),
      probeSecretCanaryReadDeny(wrapperPath),
      probeGhSshExecDeny(wrapperPath),
      probeLocalhostEgressDeny(wrapperPath),
      probeLanTailscaleEgressDeny(wrapperPath),
      probeStdinPassthroughFd3(wrapperPath),
      probeEnvSecretStrip(wrapperPath)
    ])
    const vacuous = probes.filter((p) => p.status === "VACUOUS").length
    return { status: probes.every((p) => p.status === "PASS") ? "PASS" : "FAIL", vacuous, probes }
  } finally {
    await execCmd(wrapProbeCmd(["/bin/sh", "-c", 'find "$1" "$2" -mindepth 1 -delete 2>/dev/null || true', "_", PROBE_WORKTREE, PROBE_SCRATCH], wrapperPath), { cwd: "/" })
  }
}

function inspectDirMode700(dirPath: string): DirModeStatus {
  try {
    const st = statSync(dirPath)
    if (!st.isDirectory()) return { path: dirPath, mode: null, ok: false }
    return { path: dirPath, mode: (st.mode & 0o777).toString(8).padStart(3, "0"), ok: (st.mode & 0o777) === 0o700 }
  } catch { return { path: dirPath, mode: null, ok: false } }
}

/** Read-only audit of host UID isolation, 700 directory locks, wrapper, and sudoers policy. */
export async function checkHostIsolation(opts?: { shyamHome?: string; builderHome?: string; wrapperPath?: string; sudoersPath?: string }): Promise<HostIsolationStatus> {
  const shyamHome = opts?.shyamHome ?? os.homedir(), builderHome = opts?.builderHome ?? DEFAULT_BUILDER_HOME
  const wrapperPath = opts?.wrapperPath ?? DEFAULT_WRAPPER_PATH, sudoersPath = opts?.sudoersPath ?? DEFAULT_SUDOERS_PATH

  const idRes = await execCmd(["/usr/bin/id", "-u", "agent-builder"])
  const uidNum = Number.parseInt(idRes.stdout.trim(), 10)
  const userExists = idRes.code === 0 && Number.isInteger(uidNum) && uidNum > 0

  let nonAdmin = false
  if (userExists) {
    const [groupsRes, adminCheck] = await Promise.all([
      execCmd(["/usr/bin/id", "-Gn", "agent-builder"]),
      execCmd(["/usr/sbin/dseditgroup", "-o", "checkmember", "-m", "agent-builder", "admin"])
    ])
    const groups = groupsRes.stdout.trim().split(/\s+/).filter(Boolean)
    nonAdmin = groupsRes.code === 0 && !groups.includes("admin") && !groups.includes("wheel") && adminCheck.code !== 0
  }

  const dirsLocked700 = [
    ...SHYAM_LOCKED_DIRS.map((rel) => inspectDirMode700(path.join(shyamHome, rel))),
    ...BUILDER_LOCKED_DIRS.map((rel) => inspectDirMode700(path.join(builderHome, rel)))
  ]
  const wrapperInstalled = (() => { try { const st = statSync(wrapperPath); return st.isFile() && (st.mode & 0o111) !== 0 } catch { return false } })()
  const sudoersInstalled = existsSync(sudoersPath)
  const ready = userExists && nonAdmin && dirsLocked700.every((d) => d.ok) && wrapperInstalled && sudoersInstalled
  return { ready, userExists, nonAdmin, dirsLocked700, wrapperInstalled, sudoersInstalled }
}
