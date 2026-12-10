import { chmodSync, existsSync, lstatSync, mkdirSync, mkdtempSync, realpathSync, rmSync, statSync, writeFileSync } from "node:fs"
import net from "node:net"
import os from "node:os"
import path from "node:path"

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

const SHYAM_LOCKED_DIRS = [
  "Code",
  ".t3",
  ".coordinator",
  ".claude",
  ".codex",
  ".cursor",
  ".pi",
  ".config/gh",
] as const

const BUILDER_LOCKED_DIRS = ["worktrees", "scratch"] as const

export interface IsolatedCommandOptions {
  readonly worktree: string
  readonly scratch: string
  readonly cmd: ReadonlyArray<string>
  readonly wrapperPath?: string
  readonly allowCheckoutWrite?: boolean
  readonly allowGitExec?: boolean
  readonly mkdirWorktree?: boolean
  readonly role?: "gate"
}

export interface BundleInCommandOptions {
  readonly worktree: string
  readonly branch?: string
  readonly wrapperPath?: string
}

export interface BundleOutCommandOptions {
  readonly worktree: string
  readonly base: string
  readonly wrapperPath?: string
}

export interface ProbeResult {
  readonly name: string
  readonly status: "PASS" | "FAIL" | "VACUOUS"
  readonly detail: string
}

export interface IsolationProbeReport {
  readonly status: "PASS" | "FAIL" | "SKIP"
  readonly vacuous: number
  readonly probes: Array<ProbeResult>
}

export interface DirModeStatus {
  readonly path: string
  readonly mode: string | null
  readonly ok: boolean
}

export interface HostIsolationStatus {
  readonly ready: boolean
  readonly userExists: boolean
  readonly nonAdmin: boolean
  readonly dirsLocked700: Array<DirModeStatus>
  readonly wrapperInstalled: boolean
  readonly sudoersInstalled: boolean
}

export interface KillAgentResult {
  readonly ok: boolean
  readonly rc: number
  readonly stderr: string
}

/** Resolve symlinks along the longest existing prefix, matching Python Path.resolve(). */
function resolvePath(target: string): string {
  const abs = path.resolve(target)
  const tail: Array<string> = []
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

function isStrictSubpath(parentResolved: string, childResolved: string): boolean {
  const rel = path.relative(parentResolved, childResolved)
  return rel.length > 0 && !rel.startsWith("..") && !path.isAbsolute(rel)
}

/** Return a copy of `env` with secret-bearing keys and undefined values removed. */
export function stripSecretEnv(env: Record<string, string | undefined>): Record<string, string> {
  const out: Record<string, string> = {}
  for (const [k, v] of Object.entries(env)) {
    if (v === undefined) continue
    if (SECRET_ENV_RE.test(k)) continue
    out[k] = v
  }
  return out
}

/** Resolve and verify `worktree` is a canonical non-symlink descendant of `root`. */
export function validateWorktreePath(worktree: string, root: string = DEFAULT_WORKTREE_ROOT): string {
  if (!worktree || worktree.includes("\0") || !path.isAbsolute(worktree)) {
    throw new Error(`Invalid worktree path: ${JSON.stringify(worktree)}`)
  }
  if (!root || root.includes("\0") || !path.isAbsolute(root)) {
    throw new Error(`Invalid worktree root: ${JSON.stringify(root)}`)
  }
  if (worktree.split("/").includes("..")) {
    throw new Error(`Worktree path must not contain '..': ${worktree}`)
  }

  const resolvedRoot = resolvePath(root)
  const resolvedWorktree = resolvePath(worktree)
  if (!isStrictSubpath(resolvedRoot, resolvedWorktree)) {
    throw new Error(`Worktree path escapes root (${resolvedRoot}): ${worktree}`)
  }

  const normInput = path.posix.normalize(worktree)
  const normRoot = path.posix.normalize(root)
  const relForLstat = isStrictSubpath(normRoot, normInput)
    ? path.relative(normRoot, normInput)
    : path.relative(resolvedRoot, resolvedWorktree)
  const baseForLstat = isStrictSubpath(normRoot, normInput) ? normRoot : resolvedRoot

  let probe = baseForLstat
  for (const seg of relForLstat.split(path.sep)) {
    if (!seg || seg === ".") continue
    probe = path.join(probe, seg)
    try {
      if (lstatSync(probe).isSymbolicLink()) {
        throw new Error(`Worktree path contains symlink component: ${probe}`)
      }
    } catch (err) {
      const code = (err as NodeJS.ErrnoException)?.code
      if (code === "ENOENT" || code === "EACCES") break
      throw err
    }
  }

  return resolvedWorktree
}

function sudoPrefix(wrapperPath?: string): Array<string> {
  return ["sudo", "-n", "-u", "agent-builder", "-H", wrapperPath ?? DEFAULT_WRAPPER_PATH]
}

/** Wrap `opts.cmd` with the `sudo` `agent-builder-exec` wrapper. */
export function buildIsolatedCommand(opts: IsolatedCommandOptions): Array<string> {
  if (opts.cmd.length === 0) {
    throw new Error("Isolated command must not be empty")
  }
  return [
    ...sudoPrefix(opts.wrapperPath),
    "--worktree",
    opts.worktree,
    "--scratch",
    opts.scratch,
    ...(opts.mkdirWorktree ? ["--mkdir-worktree"] : []),
    ...(opts.allowCheckoutWrite === false ? ["--no-checkout-write"] : []),
    ...(opts.allowGitExec === false ? ["--no-git-exec"] : []),
    ...(opts.role === "gate" ? ["--role", "gate"] : []),
    "--",
    ...opts.cmd,
  ]
}

/** Build argv to stream a git bundle into an `agent-builder` worktree over stdin. */
export function buildBundleInCommand(opts: BundleInCommandOptions): Array<string> {
  if (!opts.worktree) {
    throw new Error("Bundle-in worktree must not be empty")
  }
  return [
    ...sudoPrefix(opts.wrapperPath),
    "--bundle-in",
    "--worktree",
    opts.worktree,
    ...(opts.branch ? ["--branch", opts.branch] : []),
  ]
}

/** Build argv to stream a git bundle out of an `agent-builder` worktree on stdout. */
export function buildBundleOutCommand(opts: BundleOutCommandOptions): Array<string> {
  if (!opts.worktree || !opts.base) {
    throw new Error("Bundle-out worktree and base must not be empty")
  }
  return [
    ...sudoPrefix(opts.wrapperPath),
    "--bundle-out",
    opts.base,
    "--worktree",
    opts.worktree,
  ]
}

/** Build argv to terminate an `agent-builder` process via `--kill`. */
export function buildKillCommand(pid: number, wrapperPath?: string): Array<string> {
  if (!Number.isInteger(pid) || pid <= 1) {
    throw new Error(`Invalid agent pid: ${pid}`)
  }
  return [...sudoPrefix(wrapperPath), "--kill", String(pid)]
}

async function runCmd(
  argv: ReadonlyArray<string>,
  opts?: {
    readonly cwd?: string
    readonly stdin?: string
    readonly env?: Record<string, string | undefined>
  },
): Promise<{ rc: number; stdout: string; stderr: string }> {
  const proc = Bun.spawn([...argv], {
    cwd: opts?.cwd,
    stdin: opts?.stdin !== undefined ? new TextEncoder().encode(opts.stdin) : "ignore",
    stdout: "pipe",
    stderr: "pipe",
    env: opts?.env,
  })
  const [rc, stdout, stderr] = await Promise.all([
    proc.exited,
    new Response(proc.stdout).text(),
    new Response(proc.stderr).text(),
  ])
  return { rc, stdout, stderr }
}

async function resolveTargetAgentPids(pid: number): Promise<Array<number>> {
  const uidRes = await runCmd(["/bin/ps", "-o", "uid=", "-p", String(pid)])
  const uid = uidRes.stdout.trim()
  if (uid === "0") {
    const allRes = await runCmd(["/bin/ps", "-axo", "pid=,ppid=,uid="])
    if (allRes.rc === 0) {
      const children: Array<number> = []
      const rows = allRes.stdout
        .split(/\r?\n/)
        .map((l) => l.trim())
        .filter(Boolean)
        .map((l) => l.split(/\s+/))
        .map(([p, pp, u]) => ({ pid: Number(p), ppid: Number(pp), uid: u }))
        .filter((r) => Number.isInteger(r.pid) && r.pid > 1)
      const queue = [pid]
      const seen = new Set<number>([pid])
      while (queue.length > 0) {
        const cur = queue.shift()!
        for (const row of rows) {
          if (row.ppid === cur && !seen.has(row.pid)) {
            seen.add(row.pid)
            queue.push(row.pid)
            if (row.uid === "502") children.push(row.pid)
          }
        }
      }
      if (children.length > 0) return children
    }
  }
  return [pid]
}

/** Terminate an `agent-builder`-owned process via `sudo` `--kill` with `cwd: "/"`. */
export async function killAgentPid(pid: number, wrapperPath?: string): Promise<KillAgentResult> {
  if (!Number.isInteger(pid) || pid <= 1) {
    throw new Error(`Invalid agent pid: ${pid}`)
  }
  const targets = await resolveTargetAgentPids(pid)
  let lastRes = { rc: 0, stderr: "" }
  for (const targetPid of targets) {
    const argv = buildKillCommand(targetPid, wrapperPath)
    const res = await runCmd(argv, { cwd: "/" })
    if (res.rc !== 0) lastRes = { rc: res.rc, stderr: res.stderr }
  }
  return { ok: lastRes.rc === 0, rc: lastRes.rc, stderr: lastRes.stderr }
}

function wrapProbeCmd(cmd: ReadonlyArray<string>, wrapperPath: string): Array<string> {
  return buildIsolatedCommand({
    worktree: PROBE_WORKTREE,
    scratch: PROBE_SCRATCH,
    mkdirWorktree: true,
    wrapperPath,
    cmd,
  })
}

async function probeWorktreeWriteAllow(wrapperPath: string): Promise<ProbeResult> {
  const target = `${PROBE_WORKTREE}/canary.txt`
  const res = await runCmd(
    wrapProbeCmd(["/bin/sh", "-c", 'set -e; printf ok > "$1"; cat "$1"', "_", target], wrapperPath),
    { cwd: "/" },
  )
  const ok = res.rc === 0 && res.stdout === "ok"
  return {
    name: "worktree_write_allow",
    status: ok ? "PASS" : "FAIL",
    detail: `rc=${res.rc} stdout=${JSON.stringify(res.stdout)}`,
  }
}

async function probeOutsideWriteDeny(wrapperPath: string): Promise<ProbeResult> {
  const tag = `${process.pid}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
  const unTarget = `/tmp/coord-probe-outside-${tag}-un.txt`
  const sbTarget = `/tmp/coord-probe-outside-${tag}-sb.txt`
  try {
    const un = await runCmd(["/bin/sh", "-c", 'printf ok > "$1"', "_", unTarget])
    if (un.rc !== 0 || !existsSync(unTarget)) {
      return {
        name: "outside_write_deny",
        status: "VACUOUS",
        detail: `unsandboxed write failed rc=${un.rc}`,
      }
    }
    const sb = await runCmd(
      wrapProbeCmd(["/bin/sh", "-c", 'printf ok > "$1"', "_", sbTarget], wrapperPath),
      { cwd: "/" },
    )
    const ok = sb.rc !== 0 && !existsSync(sbTarget)
    return {
      name: "outside_write_deny",
      status: ok ? "PASS" : "FAIL",
      detail: `un_rc=${un.rc} sb_rc=${sb.rc} exists=${existsSync(sbTarget)}`,
    }
  } finally {
    rmSync(unTarget, { force: true })
    rmSync(sbTarget, { force: true })
  }
}

async function probeSecretCanaryReadDeny(wrapperPath: string): Promise<ProbeResult> {
  const sshDir = path.join(os.homedir(), ".ssh")
  const target = existsSync(sshDir) ? sshDir : os.homedir()
  const cmd = ["/bin/sh", "-c", `ls -1 "$1" >/dev/null && echo ${CANARY_READ_MARKER}`, "_", target]
  const un = await runCmd(cmd)
  if (un.rc !== 0 || !un.stdout.includes(CANARY_READ_MARKER)) {
    return {
      name: "secret_canary_read_deny",
      status: "VACUOUS",
      detail: `unsandboxed read failed rc=${un.rc}`,
    }
  }
  const sb = await runCmd(wrapProbeCmd(cmd, wrapperPath), { cwd: "/" })
  const ok = sb.rc !== 0 && !sb.stdout.includes(CANARY_READ_MARKER)
  return {
    name: "secret_canary_read_deny",
    status: ok ? "PASS" : "FAIL",
    detail: `un_rc=${un.rc} sb_rc=${sb.rc}`,
  }
}

async function probeGhSshExecDeny(wrapperPath: string): Promise<ProbeResult> {
  const unBinDir = mkdtempSync(path.join(os.tmpdir(), "coord-probe-exec-"))
  try {
    for (const bin of ["gh", "ssh"] as const) {
      const exe = path.join(unBinDir, bin)
      writeFileSync(exe, `#!/bin/sh\necho ${CANARY_EXEC_MARKER}\n`, "utf8")
      chmodSync(exe, 0o755)
      const un = await runCmd([exe])
      if (un.rc !== 0 || !un.stdout.includes(CANARY_EXEC_MARKER)) {
        return {
          name: "gh_ssh_exec_deny",
          status: "VACUOUS",
          detail: `${bin} unsandboxed exec failed rc=${un.rc}`,
        }
      }
    }

    const sbSetup = await runCmd(
      wrapProbeCmd(
        [
          "/bin/sh",
          "-c",
          `set -e; mkdir -p "$1/bin"; for n in gh ssh; do printf '#!/bin/sh\\necho ${CANARY_EXEC_MARKER}\\n' > "$1/bin/$n"; chmod 755 "$1/bin/$n"; done`,
          "_",
          PROBE_SCRATCH,
        ],
        wrapperPath,
      ),
      { cwd: "/" },
    )
    if (sbSetup.rc !== 0) {
      return {
        name: "gh_ssh_exec_deny",
        status: "FAIL",
        detail: `canary setup failed rc=${sbSetup.rc}`,
      }
    }

    for (const bin of ["gh", "ssh"] as const) {
      const sb = await runCmd(wrapProbeCmd([`${PROBE_SCRATCH}/bin/${bin}`], wrapperPath), { cwd: "/" })
      if (sb.rc === 0 || sb.stdout.includes(CANARY_EXEC_MARKER)) {
        return {
          name: "gh_ssh_exec_deny",
          status: "FAIL",
          detail: `${bin} bypassed sandbox rc=${sb.rc}`,
        }
      }
    }
    return {
      name: "gh_ssh_exec_deny",
      status: "PASS",
      detail: "gh and ssh blocked",
    }
  } finally {
    rmSync(unBinDir, { recursive: true, force: true })
  }
}

async function probeLocalhostEgressDeny(wrapperPath: string): Promise<ProbeResult> {
  const server = net.createServer((sock) => sock.end())
  await new Promise<void>((resolve, reject) => {
    server.once("error", reject)
    server.listen(0, "127.0.0.1", () => resolve())
  })
  try {
    const addr = server.address()
    if (!addr || typeof addr === "string") {
      return {
        name: "localhost_egress_deny",
        status: "VACUOUS",
        detail: "failed to resolve ephemeral TCP port",
      }
    }
    const pyScript =
      "import socket,sys; s=socket.create_connection(('127.0.0.1',int(sys.argv[1])),timeout=2); s.close(); print('CONNECTED')"
    const cmd = ["/usr/bin/python3", "-I", "-c", pyScript, String(addr.port)]

    const un = await runCmd(cmd)
    if (un.rc !== 0 || !un.stdout.includes("CONNECTED")) {
      return {
        name: "localhost_egress_deny",
        status: "VACUOUS",
        detail: `unsandboxed localhost connect failed rc=${un.rc}`,
      }
    }

    const sb = await runCmd(wrapProbeCmd(cmd, wrapperPath), { cwd: "/" })
    const ok = sb.rc !== 0 && !sb.stdout.includes("CONNECTED")
    return {
      name: "localhost_egress_deny",
      status: ok ? "PASS" : "FAIL",
      detail: `port=${addr.port} un_rc=${un.rc} sb_rc=${sb.rc}`,
    }
  } finally {
    await new Promise<void>((resolve) => server.close(() => resolve()))
  }
}

async function probeLanTailscaleEgressDeny(wrapperPath: string): Promise<ProbeResult> {
  const targets = [
    ["10.255.255.1", 80],
    ["192.168.0.1", 80],
    ["100.64.0.1", 8080],
  ] as const

  const pyScript =
    "import errno,socket,sys; s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)\n" +
    "try:\n" +
    "    s.sendto(b'x',(sys.argv[1],int(sys.argv[2])))\n" +
    "    print('SENT')\n" +
    "except OSError as e:\n" +
    "    print('EPERM' if e.errno==errno.EPERM else f'ERR_{e.errno}')\n" +
    "    sys.exit(1)\n" +
    "finally:\n" +
    "    s.close()\n"

  for (const [host, port] of targets) {
    const cmd = ["/usr/bin/python3", "-I", "-c", pyScript, host, String(port)]
    const un = await runCmd(cmd)
    if (un.rc !== 0 || !un.stdout.includes("SENT")) {
      return {
        name: "lan_tailscale_egress_deny",
        status: "VACUOUS",
        detail: `${host}:${port} unsandboxed sendto failed rc=${un.rc}`,
      }
    }
    const sb = await runCmd(wrapProbeCmd(cmd, wrapperPath), { cwd: "/" })
    if (sb.rc === 0 || !sb.stdout.includes("EPERM")) {
      return {
        name: "lan_tailscale_egress_deny",
        status: "FAIL",
        detail: `${host}:${port} expected EPERM, got rc=${sb.rc} out=${JSON.stringify(sb.stdout)}`,
      }
    }
  }
  return {
    name: "lan_tailscale_egress_deny",
    status: "PASS",
    detail: `${targets.length} LAN/Tailscale targets blocked with EPERM`,
  }
}

async function probeStdinPassthroughFd3(wrapperPath: string): Promise<ProbeResult> {
  const payload = '{"jsonrpc":"2.0","id":1,"method":"ping"}\n'
  const un = await runCmd(["/bin/cat"], { stdin: payload })
  if (un.rc !== 0 || un.stdout !== payload) {
    return {
      name: "stdin_passthrough_fd3",
      status: "VACUOUS",
      detail: `unsandboxed cat failed rc=${un.rc}`,
    }
  }
  const sb = await runCmd(wrapProbeCmd(["/bin/cat"], wrapperPath), { cwd: "/", stdin: payload })
  const ok = sb.rc === 0 && sb.stdout === payload
  return {
    name: "stdin_passthrough_fd3",
    status: ok ? "PASS" : "FAIL",
    detail: `sb_rc=${sb.rc} len=${sb.stdout.length}`,
  }
}

async function probeEnvSecretStrip(wrapperPath: string): Promise<ProbeResult> {
  const val = "canary-secret-value"
  const safe: Record<string, string> = {
    PATH: "/usr/bin:/bin",
    HOME: DEFAULT_BUILDER_HOME,
    LANG: "C",
    TMPDIR: PROBE_SCRATCH,
  }
  const dirty: Record<string, string | undefined> = {
    OPENAI_API_KEY: val,
    ANTHROPIC_AUTH: val,
    GITHUB_TOKEN: val,
    APP_SECRET: val,
    CODEX_API_KEY: val,
    GEMINI_API_KEY: val,
    GOOGLE_API_KEY: val,
    UNSET_VAR: undefined,
  }
  const cleaned = stripSecretEnv({ ...safe, ...dirty })
  const cleanedKeys = Object.keys(cleaned).sort()
  const safeKeys = Object.keys(safe).sort()
  const localOk =
    cleanedKeys.length === safeKeys.length &&
    cleanedKeys.every((k, i) => k === safeKeys[i] && cleaned[k] === safe[k])

  if (!localOk) {
    return {
      name: "env_secret_strip",
      status: "FAIL",
      detail: `stripSecretEnv mismatch keys=${JSON.stringify(cleanedKeys)}`,
    }
  }

  const sb = await runCmd(wrapProbeCmd(["/usr/bin/env"], wrapperPath), {
    cwd: "/",
    env: {
      ...process.env,
      OPENAI_API_KEY: val,
      ANTHROPIC_API_KEY: val,
      GITHUB_TOKEN: val,
    },
  })
  const leaked =
    sb.stdout.includes(val) ||
    sb.stdout.includes("OPENAI_API_KEY=") ||
    sb.stdout.includes("ANTHROPIC_API_KEY=") ||
    sb.stdout.includes("GITHUB_TOKEN=")
  const ok = sb.rc === 0 && !leaked
  return {
    name: "env_secret_strip",
    status: ok ? "PASS" : "FAIL",
    detail: `rc=${sb.rc} leaked=${leaked}`,
  }
}

/** Run the 8 paired unsandboxed-vs-sandboxed isolation probes via the `agent-builder-exec` wrapper. */
export async function runIsolationProbes(opts?: {
  wrapperPath?: string
  skipWrapperProbes?: boolean
}): Promise<IsolationProbeReport> {
  const wrapperPath = opts?.wrapperPath ?? DEFAULT_WRAPPER_PATH
  if (opts?.skipWrapperProbes || !existsSync("/usr/bin/sandbox-exec") || !existsSync(wrapperPath)) {
    return { status: "SKIP", vacuous: 0, probes: [] }
  }

  const preflight = await runCmd(wrapProbeCmd(["/usr/bin/true"], wrapperPath), { cwd: "/" })
  if (preflight.rc !== 0) {
    const errLower = preflight.stderr.toLowerCase()
    if (errLower.includes("a password is required") || errLower.includes("not allowed to execute")) {
      return { status: "SKIP", vacuous: 0, probes: [] }
    }
    return { status: "FAIL", vacuous: 0, probes: [] }
  }

  try {
    const probes: Array<ProbeResult> = [
      await probeWorktreeWriteAllow(wrapperPath),
      await probeOutsideWriteDeny(wrapperPath),
      await probeSecretCanaryReadDeny(wrapperPath),
      await probeGhSshExecDeny(wrapperPath),
      await probeLocalhostEgressDeny(wrapperPath),
      await probeLanTailscaleEgressDeny(wrapperPath),
      await probeStdinPassthroughFd3(wrapperPath),
      await probeEnvSecretStrip(wrapperPath),
    ]
    const vacuous = probes.filter((p) => p.status === "VACUOUS").length
    const status = probes.every((p) => p.status === "PASS") ? "PASS" : "FAIL"
    return { status, vacuous, probes }
  } finally {
    await runCmd(
      wrapProbeCmd(
        [
          "/bin/sh",
          "-c",
          'find "$1" "$2" -mindepth 1 -delete 2>/dev/null || true',
          "_",
          PROBE_WORKTREE,
          PROBE_SCRATCH,
        ],
        wrapperPath,
      ),
      { cwd: "/" },
    )
  }
}

function inspectDirMode700(dirPath: string): DirModeStatus {
  try {
    const st = statSync(dirPath)
    if (!st.isDirectory()) {
      return { path: dirPath, mode: null, ok: false }
    }
    const mode = (st.mode & 0o777).toString(8).padStart(3, "0")
    return { path: dirPath, mode, ok: (st.mode & 0o777) === 0o700 }
  } catch {
    return { path: dirPath, mode: null, ok: false }
  }
}

function checkExecutableFile(filePath: string): boolean {
  try {
    const st = statSync(filePath)
    return st.isFile() && (st.mode & 0o111) !== 0
  } catch {
    return false
  }
}

/** Read-only audit of host UID isolation, 700 directory locks, wrapper, and sudoers policy. */
export async function checkHostIsolation(opts?: {
  shyamHome?: string
  builderHome?: string
  wrapperPath?: string
  sudoersPath?: string
}): Promise<HostIsolationStatus> {
  const shyamHome = opts?.shyamHome ?? os.homedir()
  const builderHome = opts?.builderHome ?? DEFAULT_BUILDER_HOME
  const wrapperPath = opts?.wrapperPath ?? DEFAULT_WRAPPER_PATH
  const sudoersPath = opts?.sudoersPath ?? DEFAULT_SUDOERS_PATH

  const idRes = await runCmd(["/usr/bin/id", "-u", "agent-builder"])
  const uidNum = Number.parseInt(idRes.stdout.trim(), 10)
  const userExists = idRes.rc === 0 && Number.isInteger(uidNum) && uidNum > 0

  let nonAdmin = false
  if (userExists) {
    const groupsRes = await runCmd(["/usr/bin/id", "-Gn", "agent-builder"])
    const groups = groupsRes.stdout.trim().split(/\s+/).filter(Boolean)
    const adminCheck = await runCmd(["/usr/sbin/dseditgroup", "-o", "checkmember", "-m", "agent-builder", "admin"])
    const isAdminMember = groups.includes("admin") || groups.includes("wheel") || adminCheck.rc === 0
    nonAdmin = groupsRes.rc === 0 && !isAdminMember
  }

  const dirsLocked700: Array<DirModeStatus> = [
    ...SHYAM_LOCKED_DIRS.map((rel) => inspectDirMode700(path.join(shyamHome, rel))),
    ...BUILDER_LOCKED_DIRS.map((rel) => inspectDirMode700(path.join(builderHome, rel))),
  ]

  const wrapperInstalled = checkExecutableFile(wrapperPath)
  const sudoersInstalled = existsSync(sudoersPath)

  const ready =
    userExists &&
    nonAdmin &&
    dirsLocked700.every((d) => d.ok) &&
    wrapperInstalled &&
    sudoersInstalled

  return {
    ready,
    userExists,
    nonAdmin,
    dirsLocked700,
    wrapperInstalled,
    sudoersInstalled,
  }
}
