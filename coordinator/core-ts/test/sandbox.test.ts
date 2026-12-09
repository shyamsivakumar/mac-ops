import { afterEach, describe, expect, test } from "bun:test"
import { chmodSync, mkdirSync, mkdtempSync, realpathSync, rmSync, symlinkSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import {
  buildIsolatedCommand,
  checkHostIsolation,
  DEFAULT_WRAPPER_PATH,
  runIsolationProbes,
  sandboxProfile,
  stripSecretEnv,
  validateWorktreePath,
} from "../src/sandbox"

const tempDirs: Array<string> = []

function makeTempDir(prefix = "sandbox-test-"): string {
  const dir = realpathSync(mkdtempSync(path.join(os.tmpdir(), prefix)))
  tempDirs.push(dir)
  return dir
}

afterEach(() => {
  while (tempDirs.length > 0) {
    const dir = tempDirs.pop()
    if (dir) rmSync(dir, { recursive: true, force: true })
  }
})

describe("runIsolationProbes", () => {
  test("passes all 5 paired canary isolation probes with zero vacuous results", async () => {
    const report = await runIsolationProbes()
    expect(report.status).toBe("PASS")
    expect(report.vacuous).toBe(0)
    expect(report.probes).toHaveLength(5)
    expect(report.probes.map((p) => p.name)).toEqual([
      "worktree_write_allow",
      "outside_write_deny",
      "secret_canary_read_deny",
      "gh_ssh_exec_deny",
      "env_secret_strip",
    ])
    for (const probe of report.probes) {
      expect(probe.status).toBe("PASS")
    }
  })
})

describe("sandboxProfile", () => {
  test("matches core_runner.py Seatbelt rules for git exec and checkout write flags", () => {
    const base = makeTempDir()
    const scratch = path.join(base, "scratch")
    const home = path.join(base, "home")
    const host = path.join(base, "host")
    const extraR = path.join(base, "extra-read")
    const extraW = path.join(base, "extra-write")
    for (const d of [scratch, home, host, extraR, extraW]) mkdirSync(d, { recursive: true })

    const strictArgv = sandboxProfile({ scratch, home, host })
    expect(strictArgv.slice(0, 2)).toEqual(["/usr/bin/sandbox-exec", "-p"])
    const strictProfile = strictArgv[2] ?? ""
    expect(strictProfile).toContain('(deny process-exec (regex #"/(git|gh|ssh)(-[^/]*)?$"))')
    expect(strictProfile).toContain(`(deny file-read-data (subpath ${JSON.stringify(host)}) (subpath "/private/tmp") (subpath "/private/var/folders"))`)
    expect(strictProfile).toContain(`(allow file-read-data (subpath ${JSON.stringify(home)}) (subpath ${JSON.stringify(scratch)}))`)
    expect(strictProfile).toContain('(deny file-read* (regex #"/(\\.ssh|\\.git-credentials|\\.netrc|gh|\\.aws)(/|$)"))')
    expect(strictProfile).toContain(`(deny file-write*)(allow file-write* (literal "/dev/null") (subpath ${JSON.stringify(scratch)}))\n(deny file-write* (subpath ${JSON.stringify(path.join(scratch, "checkout"))}))`)

    const builderArgv = sandboxProfile({
      scratch,
      home,
      host,
      extraReadPaths: [extraR],
      extraWritePaths: [extraW],
      allowCheckoutWrite: true,
      allowGitExec: true,
    })
    const builderProfile = builderArgv[2] ?? ""
    expect(builderProfile).toContain('(deny process-exec (regex #"/(gh|ssh)(-[^/]*)?$"))')
    expect(builderProfile).toContain(`(subpath ${JSON.stringify(extraR)})`)
    expect(builderProfile).toContain(`(subpath ${JSON.stringify(extraW)})`)
    expect(builderProfile).not.toContain(path.join(scratch, "checkout"))

    const gitCheck = Bun.spawnSync(
      [...builderArgv, "--", "/bin/sh", "-c", "git --version >/dev/null 2>&1"],
      { stdout: "pipe", stderr: "pipe" },
    )
    expect(gitCheck.exitCode).toBe(0)
  })
})

describe("stripSecretEnv", () => {
  test("drops secret-bearing keys case-insensitively and preserves safe variables", () => {
    const cleaned = stripSecretEnv({
      PATH: "/usr/bin:/bin",
      HOME: "/Users/agent-builder",
      LANG: "C",
      TMPDIR: "/Users/agent-builder/scratch/s1",
      OPENAI_API_KEY: "dummy-1",
      anthropic_auth_token: "dummy-2",
      GITHUB_TOKEN: "dummy-3",
      APP_SECRET: "dummy-4",
      GEMINI_KEY: "dummy-5",
      GOOGLE_API_KEY: "dummy-6",
      CODEX_API_TOKEN: "dummy-7",
      my_api_key: "dummy-8",
      UNDEFINED_VAL: undefined,
    })

    expect(cleaned).toEqual({
      PATH: "/usr/bin:/bin",
      HOME: "/Users/agent-builder",
      LANG: "C",
      TMPDIR: "/Users/agent-builder/scratch/s1",
    })
  })
})

describe("validateWorktreePath", () => {
  test("accepts valid descendant paths under root and rejects escapes and symlinks", () => {
    const root = makeTempDir("wt-root-")
    const valid = path.join(root, "mac-ops", "wt-1")
    mkdirSync(valid, { recursive: true })
    expect(validateWorktreePath(valid, root)).toBe(valid)

    // Default root acceptance (non-existent canonical path)
    expect(validateWorktreePath("/Users/agent-builder/worktrees/mac-ops/wt-99")).toBe(
      "/Users/agent-builder/worktrees/mac-ops/wt-99",
    )

    // Reject root itself, relative paths, null bytes, and .. traversal
    expect(() => validateWorktreePath(root, root)).toThrow()
    expect(() => validateWorktreePath("relative/wt", root)).toThrow()
    expect(() => validateWorktreePath(`${valid}\0`, root)).toThrow()
    expect(() => validateWorktreePath(path.join(root, "..", "escape"), root)).toThrow()
    expect(() => validateWorktreePath(`${root}/mac-ops/../../escape`, root)).toThrow()
    expect(() => validateWorktreePath(`${root}/mac-ops/../wt-1`, root)).toThrow()

    // Reject symlink escaping outside root
    const outside = makeTempDir("wt-outside-")
    const linkEscape = path.join(root, "escape-link")
    symlinkSync(outside, linkEscape)
    expect(() => validateWorktreePath(linkEscape, root)).toThrow(/symlink|escapes/)
    expect(() => validateWorktreePath(path.join(linkEscape, "nested"), root)).toThrow(/symlink|escapes/)

    // Reject symlink even if pointing inside root
    const internalLink = path.join(root, "internal-link")
    symlinkSync(valid, internalLink)
    expect(() => validateWorktreePath(internalLink, root)).toThrow(/symlink/)
  })
})

describe("buildIsolatedCommand", () => {
  test("builds sudo wrapper argv when useSudoWrapper=true and local sandbox-exec argv otherwise", () => {
    const sudoCmd = buildIsolatedCommand({
      worktree: "/Users/agent-builder/worktrees/mac-ops/wt1",
      scratch: "/Users/agent-builder/scratch/s1",
      cmd: ["/bin/echo", "hello"],
      useSudoWrapper: true,
    })
    expect(sudoCmd).toEqual([
      "sudo",
      "-n",
      "-u",
      "agent-builder",
      "-H",
      DEFAULT_WRAPPER_PATH,
      "--worktree",
      "/Users/agent-builder/worktrees/mac-ops/wt1",
      "--scratch",
      "/Users/agent-builder/scratch/s1",
      "--",
      "/bin/echo",
      "hello",
    ])

    const sudoMkdirCmd = buildIsolatedCommand({
      worktree: "/Users/agent-builder/worktrees/mac-ops/wt1",
      scratch: "/Users/agent-builder/scratch/s1",
      cmd: ["/bin/echo", "hello"],
      useSudoWrapper: true,
      mkdirWorktree: true,
    })
    expect(sudoMkdirCmd).toContain("--mkdir-worktree")

    const base = makeTempDir()
    const worktree = path.join(base, "worktree")
    const scratch = path.join(base, "scratch")
    const home = path.join(base, "home")
    const host = path.join(base, "host")
    for (const d of [worktree, scratch, home, host]) mkdirSync(d, { recursive: true })

    const localCmd = buildIsolatedCommand({
      worktree,
      scratch,
      home,
      host,
      allowCheckoutWrite: true,
      allowGitExec: true,
      cmd: ["/bin/sh", "-c", "printf ok"],
    })
    expect(localCmd[0]).toBe("/usr/bin/sandbox-exec")
    expect(localCmd[1]).toBe("-p")
    expect(localCmd.slice(-4)).toEqual(["--", "/bin/sh", "-c", "printf ok"])

    const proc = Bun.spawnSync(localCmd, { stdout: "pipe", stderr: "pipe" })
    expect(proc.exitCode).toBe(0)
    expect(proc.stdout.toString()).toBe("ok")
  })
})

describe("checkHostIsolation", () => {
  test("audits directory modes, wrapper, and sudoers against temp fixtures cleanly", async () => {
    const base = makeTempDir("host-iso-")
    const shyamHome = path.join(base, "shyam")
    const builderHome = path.join(base, "agent-builder")
    const wrapperPath = path.join(base, "agent-builder-exec")
    const sudoersPath = path.join(base, "sudoers-agent-builder")

    const shyamDirs = ["Code", ".t3", ".coordinator", ".claude", ".codex", ".cursor", ".pi", ".config/gh"]
    const builderDirs = ["worktrees", "scratch"]

    for (const rel of shyamDirs) {
      const p = path.join(shyamHome, rel)
      mkdirSync(p, { recursive: true })
      chmodSync(p, 0o755)
    }
    for (const rel of builderDirs) {
      const p = path.join(builderHome, rel)
      mkdirSync(p, { recursive: true })
      chmodSync(p, 0o755)
    }

    const before = await checkHostIsolation({ shyamHome, builderHome, wrapperPath, sudoersPath })
    expect(before.ready).toBe(false)
    expect(before.wrapperInstalled).toBe(false)
    expect(before.sudoersInstalled).toBe(false)
    expect(before.dirsLocked700).toHaveLength(10)
    expect(before.dirsLocked700.every((d) => !d.ok && d.mode === "755")).toBe(true)

    for (const rel of shyamDirs) chmodSync(path.join(shyamHome, rel), 0o700)
    for (const rel of builderDirs) chmodSync(path.join(builderHome, rel), 0o700)
    writeFileSync(wrapperPath, "#!/bin/sh\nexit 0\n", "utf8")
    chmodSync(wrapperPath, 0o755)
    writeFileSync(sudoersPath, "shyamsivakumar ALL=(agent-builder) NOPASSWD: /usr/local/libexec/agent-builder-exec\n", "utf8")
    chmodSync(sudoersPath, 0o440)

    const after = await checkHostIsolation({ shyamHome, builderHome, wrapperPath, sudoersPath })
    expect(after.wrapperInstalled).toBe(true)
    expect(after.sudoersInstalled).toBe(true)
    expect(after.dirsLocked700.every((d) => d.ok && d.mode === "700")).toBe(true)
    expect(after.ready).toBe(after.userExists && after.nonAdmin)
  })
})
