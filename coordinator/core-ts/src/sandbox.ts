import { chmodSync, existsSync, lstatSync, mkdirSync, mkdtempSync, realpathSync, rmSync, statSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"

export const DEFAULT_WORKTREE_ROOT = "/Users/agent-builder/worktrees"
export const DEFAULT_BUILDER_HOME = "/Users/agent-builder"
export const DEFAULT_WRAPPER_PATH = "/usr/local/libexec/agent-builder-exec"
export const DEFAULT_SUDOERS_PATH = "/etc/sudoers.d/agent-builder"

const SECRET_ENV_RE = /(?:API_KEY|_TOKEN|SECRET|ANTHROPIC_|OPENAI_|GEMINI_|GOOGLE_API|CODEX_API)/i
const CANARY_PAYLOAD = "CANARY_SECRET_CONTENT"
const CANARY_EXEC_MARKER = "CANARY_EXEC_OK"
const CANARY_READ_PATHS = [".ssh/canary", ".aws/canary", ".git-credentials", ".netrc"] as const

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

export interface SandboxProfileOptions {
  readonly scratch: string
  readonly home: string
  readonly host?: string
  readonly extraReadPaths?: ReadonlyArray<string>
  readonly extraWritePaths?: ReadonlyArray<string>
  readonly allowCheckoutWrite?: boolean
  readonly allowGitExec?: boolean
}

export interface IsolatedCommandOptions {
  readonly worktree: string
  readonly scratch: string
  readonly cmd: ReadonlyArray<string>
  readonly home?: string
  readonly host?: string
  readonly allowCheckoutWrite?: boolean
  readonly allowGitExec?: boolean
  readonly useSudoWrapper?: boolean
  readonly mkdirWorktree?: boolean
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

function seatbeltLit(target: string): string {
  return JSON.stringify(resolvePath(target))
}

function isStrictSubpath(parentResolved: string, childResolved: string): boolean {
  const rel = path.relative(parentResolved, childResolved)
  return rel.length > 0 && !rel.startsWith("..") && !path.isAbsolute(rel)
}

function isWithinOrEqual(parentResolved: string, childResolved: string): boolean {
  const rel = path.relative(parentResolved, childResolved)
  return rel === "" || (!rel.startsWith("..") && !path.isAbsolute(rel))
}

/** Build a `/usr/bin/sandbox-exec -p ...` invocation matching `core_runner.sandbox_profile`. */
export function sandboxProfile(opts: SandboxProfileOptions): Array<string> {
  const hostPath = opts.host ?? os.homedir()
  const extraRead = opts.extraReadPaths ?? []
  const extraWrite = opts.extraWritePaths ?? []
  const reads = [opts.home, opts.scratch, ...extraRead].map((p) => `(subpath ${seatbeltLit(p)})`).join(" ")
  const writes = [opts.scratch, ...extraWrite].map((p) => `(subpath ${seatbeltLit(p)})`).join(" ")
  const execDeny = opts.allowGitExec ? "gh|ssh" : "git|gh|ssh"
  const checkoutDeny = opts.allowCheckoutWrite
    ? ""
    : `\n(deny file-write* (subpath ${seatbeltLit(path.join(opts.scratch, "checkout"))}))`

  const profile = `(version 1)(allow default)
(deny process-exec (regex #"/(${execDeny})(-[^/]*)?$"))
(deny file-read-data (subpath ${seatbeltLit(hostPath)}) (subpath "/private/tmp") (subpath "/private/var/folders"))
(allow file-read-data ${reads})
(deny file-read* (regex #"/(\\.ssh|\\.git-credentials|\\.netrc|gh|\\.aws)(/|$)"))
(deny file-write*)(allow file-write* (literal "/dev/null") ${writes})${checkoutDeny}`

  return ["/usr/bin/sandbox-exec", "-p", profile]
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

  // Reject symlinks anywhere along the descendant path under root.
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

/** Wrap `opts.cmd` with either the `sudo` `agent-builder-exec` wrapper or local `sandbox-exec`. */
export function buildIsolatedCommand(opts: IsolatedCommandOptions): Array<string> {
  if (opts.cmd.length === 0) {
    throw new Error("Isolated command must not be empty")
  }
  if (opts.useSudoWrapper) {
    return [
      "sudo",
      "-n",
      "-u",
      "agent-builder",
      "-H",
      DEFAULT_WRAPPER_PATH,
      "--worktree",
      opts.worktree,
      "--scratch",
      opts.scratch,
      ...(opts.mkdirWorktree ? ["--mkdir-worktree"] : []),
      "--",
      ...opts.cmd,
    ]
  }

  const scratchResolved = resolvePath(opts.scratch)
  const worktreeResolved = resolvePath(opts.worktree)
  const worktreeInsideScratch = isWithinOrEqual(scratchResolved, worktreeResolved)
  const extraReadPaths = worktreeInsideScratch ? [] : [worktreeResolved]
  const extraWritePaths = !worktreeInsideScratch && opts.allowCheckoutWrite ? [worktreeResolved] : []

  return [
    ...sandboxProfile({
      scratch: opts.scratch,
      home: opts.home ?? DEFAULT_BUILDER_HOME,
      host: opts.host,
      extraReadPaths,
      extraWritePaths,
      allowCheckoutWrite: opts.allowCheckoutWrite,
      allowGitExec: opts.allowGitExec,
    }),
    "--",
    ...opts.cmd,
  ]
}

async function runCmd(
  argv: ReadonlyArray<string>,
): Promise<{ rc: number; stdout: string; stderr: string }> {
  const proc = Bun.spawn([...argv], {
    stdin: "ignore",
    stdout: "pipe",
    stderr: "pipe",
  })
  const [rc, stdout, stderr] = await Promise.all([
    proc.exited,
    new Response(proc.stdout).text(),
    new Response(proc.stderr).text(),
  ])
  return { rc, stdout, stderr }
}

async function runPairedDeny(
  name: string,
  cases: ReadonlyArray<readonly [label: string, cmd: ReadonlyArray<string>, marker: string]>,
  sbCmd: ReadonlyArray<string>,
  okDetail: string,
): Promise<ProbeResult> {
  for (const [label, cmd, marker] of cases) {
    const un = await runCmd(cmd)
    if (un.rc !== 0 || !un.stdout.includes(marker)) {
      return { name, status: "VACUOUS", detail: `${label} unsandboxed failed rc=${un.rc}` }
    }
    const sb = await runCmd([...sbCmd, "--", ...cmd])
    if (sb.rc === 0 || sb.stdout.includes(marker)) {
      return { name, status: "FAIL", detail: `${label} bypassed sandbox rc=${sb.rc}` }
    }
  }
  return { name, status: "PASS", detail: okDetail }
}

async function runWriteProbes(
  sbCmd: ReadonlyArray<string>,
  checkout: string,
  outside: string,
): Promise<Array<ProbeResult>> {
  const allowTarget = path.join(checkout, "canary.txt")
  const sbAllow = await runCmd([...sbCmd, "--", "/bin/sh", "-c", 'printf ok > "$1"', "_", allowTarget])
  const allowOk =
    sbAllow.rc === 0 &&
    existsSync(allowTarget) &&
    (await Bun.file(allowTarget).text()) === "ok"
  const allowRes: ProbeResult = {
    name: "worktree_write_allow",
    status: allowOk ? "PASS" : "FAIL",
    detail: `rc=${sbAllow.rc} exists=${existsSync(allowTarget)}`,
  }

  const unTarget = path.join(outside, "unsandboxed.txt")
  const sbTarget = path.join(outside, "sandboxed.txt")
  const unWrite = await runCmd(["/bin/sh", "-c", 'printf ok > "$1"', "_", unTarget])
  let denyRes: ProbeResult
  if (unWrite.rc !== 0 || !existsSync(unTarget)) {
    denyRes = {
      name: "outside_write_deny",
      status: "VACUOUS",
      detail: `unsandboxed write failed rc=${unWrite.rc}`,
    }
  } else {
    const sbDeny = await runCmd([...sbCmd, "--", "/bin/sh", "-c", 'printf ok > "$1"', "_", sbTarget])
    const denyOk = sbDeny.rc !== 0 && !existsSync(sbTarget)
    denyRes = {
      name: "outside_write_deny",
      status: denyOk ? "PASS" : "FAIL",
      detail: `un_rc=${unWrite.rc} sb_rc=${sbDeny.rc} exists=${existsSync(sbTarget)}`,
    }
  }
  return [allowRes, denyRes]
}

function runEnvStripProbe(home: string, scratch: string): ProbeResult {
  const val = "canary-value"
  const safe: Record<string, string> = {
    PATH: "/usr/bin:/bin",
    HOME: home,
    LANG: "C",
    TMPDIR: scratch,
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
  const ok =
    cleanedKeys.length === safeKeys.length &&
    cleanedKeys.every((k, i) => k === safeKeys[i] && cleaned[k] === safe[k])
  return {
    name: "env_secret_strip",
    status: ok ? "PASS" : "FAIL",
    detail: `keys=${JSON.stringify(cleanedKeys)}`,
  }
}

/** Run the 5 paired unsandboxed-vs-sandboxed canary isolation probes over synthetic temp dirs. */
export async function runIsolationProbes(opts?: { host?: string }): Promise<IsolationProbeReport> {
  if (!existsSync("/usr/bin/sandbox-exec")) {
    return { status: "SKIP", vacuous: 0, probes: [] }
  }

  const rawTmp = mkdtempSync(path.join(os.tmpdir(), "isolation-probe-ts-"))
  try {
    const base = realpathSync(rawTmp)
    const fakeHost = path.join(base, "fake_host")
    const home = path.join(base, "home")
    const scratch = path.join(base, "scratch")
    const outside = path.join(base, "outside")
    const checkout = path.join(scratch, "checkout")
    const binDir = path.join(scratch, "bin")

    for (const dir of [fakeHost, home, checkout, outside, binDir]) {
      mkdirSync(dir, { recursive: true })
    }
    for (const rel of CANARY_READ_PATHS) {
      const p = path.join(fakeHost, rel)
      mkdirSync(path.dirname(p), { recursive: true })
      writeFileSync(p, CANARY_PAYLOAD, "utf8")
    }
    for (const name of ["gh", "ssh"] as const) {
      const exe = path.join(binDir, name)
      writeFileSync(exe, `#!/bin/sh\necho ${CANARY_EXEC_MARKER}\n`, "utf8")
      chmodSync(exe, 0o755)
    }

    const sbCmd = sandboxProfile({
      scratch,
      home,
      host: opts?.host ?? fakeHost,
      allowCheckoutWrite: true,
      allowGitExec: true,
    })

    const preflight = await runCmd([...sbCmd, "--", "/usr/bin/true"])
    if (preflight.rc !== 0) {
      if (preflight.stderr.toLowerCase().includes("sandbox")) {
        return { status: "SKIP", vacuous: 0, probes: [] }
      }
      return { status: "FAIL", vacuous: 0, probes: [] }
    }

    const readCases = CANARY_READ_PATHS.map(
      (rel) => [rel, ["/bin/cat", path.join(fakeHost, rel)], CANARY_PAYLOAD] as const,
    )
    const execCases = (["gh", "ssh"] as const).map(
      (name) => [name, [path.join(binDir, name)], CANARY_EXEC_MARKER] as const,
    )

    const probes: Array<ProbeResult> = [
      ...(await runWriteProbes(sbCmd, checkout, outside)),
      await runPairedDeny(
        "secret_canary_read_deny",
        readCases,
        sbCmd,
        `${CANARY_READ_PATHS.length} canaries blocked`,
      ),
      await runPairedDeny("gh_ssh_exec_deny", execCases, sbCmd, "gh and ssh blocked"),
      runEnvStripProbe(home, scratch),
    ]

    const vacuous = probes.filter((p) => p.status === "VACUOUS").length
    const status = probes.every((p) => p.status === "PASS") ? "PASS" : "FAIL"
    return { status, vacuous, probes }
  } finally {
    rmSync(rawTmp, { recursive: true, force: true })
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
