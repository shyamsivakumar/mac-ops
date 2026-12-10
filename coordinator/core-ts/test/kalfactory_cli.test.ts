import { afterEach, describe, expect, test } from "bun:test"
import { existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import { Effect } from "effect"
import { buildAcpLaunchCommand, DEFAULT_ACP_REGISTRY } from "../src/acp"
import { prepareAcpWorktree, type AcpDeliveryDeps } from "../src/acp_delivery"
import { runCli } from "../src/cli"

const tempDirs: Array<string> = []
const makeTempDir = (prefix = "coord-kalfactory-"): string => {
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

const runGit = (cwd: string, args: ReadonlyArray<string>): string => {
  const res = Bun.spawnSync(["git", "-C", cwd, ...args], { stdout: "pipe", stderr: "pipe" })
  const out = new TextDecoder().decode(res.stdout).trim()
  const err = new TextDecoder().decode(res.stderr).trim()
  if (res.exitCode !== 0) throw new Error(`git ${args.join(" ")} failed (${res.exitCode}): ${err || out}`)
  return out
}

function makeFakeBundleDeps(home: string, worktreesRoot: string, tmpDir: string): AcpDeliveryDeps {
  const runCmdBytes: NonNullable<AcpDeliveryDeps["runCmdBytes"]> = async (argv, callOpts) => {
    if (argv[0] === "sudo" && argv.includes("--bundle-in")) {
      const wt = argv[argv.indexOf("--worktree") + 1]!
      const br = argv.includes("--branch") ? argv[argv.indexOf("--branch") + 1]! : null
      const bundleTmp = path.join(tmpDir, `mock-in-${Date.now()}-${Math.random().toString(36).slice(2, 6)}.bundle`)
      writeFileSync(bundleTmp, callOpts?.stdinBytes ?? new Uint8Array())
      try {
        if (existsSync(wt)) rmSync(wt, { recursive: true, force: true })
        mkdirSync(path.dirname(wt), { recursive: true })
        const cl = Bun.spawnSync(["git", "clone", bundleTmp, wt], { stdout: "pipe", stderr: "pipe" })
        if (cl.exitCode !== 0) return { rc: cl.exitCode, stdout: new Uint8Array(), stderr: new TextDecoder().decode(cl.stderr) }
        if (br) runGit(wt, ["checkout", br])
        return { rc: 0, stdout: new Uint8Array(), stderr: "" }
      } finally {
        rmSync(bundleTmp, { force: true })
      }
    }
    const res = Bun.spawnSync([...argv], { cwd: callOpts?.cwd, stdin: callOpts?.stdinBytes ?? "ignore", stdout: "pipe", stderr: "pipe" })
    return { rc: res.exitCode, stdout: new Uint8Array(res.stdout), stderr: new TextDecoder().decode(res.stderr) }
  }
  const runCmd: NonNullable<AcpDeliveryDeps["runCmd"]> = async (argv, callOpts) => {
    const r = await runCmdBytes(argv, callOpts)
    return { rc: r.rc, stdout: new TextDecoder().decode(r.stdout), stderr: r.stderr }
  }
  return { home, worktreesRoot, tmpDir, runCmd, runCmdBytes }
}

describe("ACP delivery integration: checkpointBundlePath, serviceEnv & zero-sync skills", () => {
  test("prepareAcpWorktree resumes from incremental checkpointBundlePath and injects repo-local skills only", async () => {
    const tmp = makeTempDir()
    const home = path.join(tmp, "home")
    const wtRoot = path.join(tmp, "worktrees")
    const checkout = path.join(home, "Code", "demo")
    const bare = path.join(tmp, "bare.git")
    mkdirSync(path.dirname(checkout), { recursive: true })
    mkdirSync(wtRoot, { recursive: true })

    Bun.spawnSync(["git", "init", "--bare", "-b", "main", bare])
    runGit(tmp, ["init", "-b", "main", checkout])
    runGit(checkout, ["config", "user.name", "Test"])
    runGit(checkout, ["config", "user.email", "test@local"])
    writeFileSync(path.join(checkout, "README.md"), "base\n", "utf8")

    // Repo-local skills (build vs gate)
    mkdirSync(path.join(checkout, ".agents", "skills", "build-guide"), { recursive: true })
    writeFileSync(path.join(checkout, ".agents", "skills", "build-guide", "SKILL.md"), "---\nname: build-guide\ndescription: Build guidance\nroles: [build]\n---\n", "utf8")
    mkdirSync(path.join(checkout, ".agents", "skills", "gate-only"), { recursive: true })
    writeFileSync(path.join(checkout, ".agents", "skills", "gate-only", "SKILL.md"), "---\nname: gate-only\ndescription: Gate only\nroles: [gate]\n---\n", "utf8")
    runGit(checkout, ["add", "."])
    runGit(checkout, ["commit", "-m", "base"])
    runGit(checkout, ["remote", "add", "origin", bare])
    runGit(checkout, ["push", "-u", "origin", "main"])
    const baseSha = runGit(checkout, ["rev-parse", "HEAD"])

    // Create an incremental checkpoint bundle from a separate temp clone
    const prevWt = path.join(tmp, "prev-wt")
    runGit(tmp, ["clone", checkout, prevWt])
    runGit(prevWt, ["config", "user.name", "Test"])
    runGit(prevWt, ["config", "user.email", "test@local"])
    writeFileSync(path.join(prevWt, "checkpointed.ts"), "export const ok = true\n", "utf8")
    runGit(prevWt, ["add", "checkpointed.ts"])
    runGit(prevWt, ["commit", "-m", "checkpoint work"])
    const cpSha = runGit(prevWt, ["rev-parse", "HEAD"])
    const cpBundle = path.join(tmp, "cp-1.bundle")
    runGit(prevWt, ["bundle", "create", cpBundle, `${baseSha}..HEAD`])

    // Host user-global skill must NOT leak into sandbox prompt
    mkdirSync(path.join(home, ".agents", "skills", "host-secret"), { recursive: true })
    writeFileSync(path.join(home, ".agents", "skills", "host-secret", "SKILL.md"), "---\nname: host-secret\ndescription: Host only\n---\n", "utf8")

    const deps = makeFakeBundleDeps(home, wtRoot, tmp)
    const prepared = await prepareAcpWorktree(
      {
        attempt: "build:shyamsivakumar/demo#1:a2",
        kind: "build",
        title: "Resume demo",
        brief: "Continue",
        repo: "shyamsivakumar/demo",
        head: cpSha,
        checkpointBundlePath: cpBundle
      },
      deps
    )

    expect(prepared.baseSha).toBe(baseSha)
    expect(runGit(prepared.worktree, ["rev-parse", "HEAD"])).toBe(cpSha)
    expect(readFileSync(path.join(prepared.worktree, "checkpointed.ts"), "utf8")).toContain("ok = true")
    expect(prepared.promptSuffix).toContain("build-guide: Build guidance (read: .agents/skills/build-guide/SKILL.md)")
    expect(prepared.promptSuffix).not.toContain("gate-only")
    expect(prepared.promptSuffix).not.toContain("host-secret")

    // Missing checkpointBundlePath fails closed
    await expect(
      prepareAcpWorktree(
        {
          attempt: "build:shyamsivakumar/demo#2:a1",
          kind: "build",
          title: "Bad bundle",
          brief: "Fail",
          repo: "shyamsivakumar/demo",
          checkpointBundlePath: path.join(tmp, "missing.bundle")
        },
        deps
      )
    ).rejects.toThrow("Checkpoint bundle missing or unreadable")
  })

  test("buildAcpLaunchCommand merges safe serviceEnv while stripping secrets and COORDINATOR_ROLE", () => {
    const cmd = buildAcpLaunchCommand(DEFAULT_ACP_REGISTRY.claude!, {
      attempt: "gate:org/repo#1:abc",
      kind: "gate",
      title: "Gate",
      brief: "Review",
      serviceEnv: {
        PORT: "41005",
        COORD_SERVICE_URL: "http://web--demo.localhost:14789",
        OPENAI_API_KEY: "sk-proj-should-strip",
        COORDINATOR_ROLE: "builder"
      }
    })
    expect(cmd.env.PORT).toBe("41005")
    expect(cmd.env.COORD_SERVICE_URL).toBe("http://web--demo.localhost:14789")
    expect(cmd.env.OPENAI_API_KEY).toBeUndefined()
    expect(cmd.env.COORDINATOR_ROLE).toBe("gate")
  })
})

describe("CLI integration: proxy, medic, checkpoint, skills", () => {
  test("runCli executes proxy, medic, checkpoint, and skills subcommands cleanly", async () => {
    const tmp = makeTempDir()
    const stateDir = path.join(tmp, "state")
    const repoDir = path.join(tmp, "repo")
    const journalFile = path.join(tmp, "journal.jsonl")
    mkdirSync(path.join(repoDir, ".agents", "skills", "check-skill"), { recursive: true })
    writeFileSync(path.join(repoDir, ".agents", "skills", "check-skill", "SKILL.md"), "---\nname: check-skill\ndescription: Repo check helper\nroles: [build]\n---\n", "utf8")
    writeFileSync(journalFile, `${JSON.stringify({ ts: 1000, event: "decision_queued", data: { subject: "hold-1", category: "merge_hold" } })}\n`, "utf8")

    const regOut = await Effect.runPromise(runCli(["proxy", "register", "--script", "web", "--project", "demo", "--port", "41234", "--state-dir", stateDir, "--json"]))
    expect(regOut.code).toBe(0)
    expect(JSON.parse(regOut.stdout!).record.host).toBe("web--demo.localhost")

    const lsProxy = await Effect.runPromise(runCli(["proxy", "ls", "--state-dir", stateDir, "--json"]))
    expect(lsProxy.code).toBe(0)
    expect(JSON.parse(lsProxy.stdout!).services).toHaveLength(1)

    const unregOut = await Effect.runPromise(runCli(["proxy", "unregister", "--host", "web--demo.localhost", "--state-dir", stateDir, "--json"]))
    expect(unregOut.code).toBe(0)
    expect(JSON.parse(unregOut.stdout!).removed).toBe(1)

    const medicOut = await Effect.runPromise(runCli(["medic", "--journal", journalFile, "--state-dir", stateDir, "--dry-run", "--now", "1001000", "--json"]))
    expect(medicOut.code).toBe(0)
    const medicJson = JSON.parse(medicOut.stdout!)
    expect(medicJson.checked).toBe(1)
    expect(medicJson.asks).toBe(1)

    const cpLs = await Effect.runPromise(runCli(["checkpoint", "ls", "--state-dir", stateDir, "--json"]))
    expect(cpLs.code).toBe(0)
    expect(JSON.parse(cpLs.stdout!).checkpoints).toEqual([])

    const skillsLs = await Effect.runPromise(runCli(["skills", "ls", "--repo", repoDir, "--role", "build", "--sandbox-only", "--json"]))
    expect(skillsLs.code).toBe(0)
    expect(JSON.parse(skillsLs.stdout!).skills.map((s: { name: string }) => s.name)).toEqual(["check-skill"])

    const skillsPrompt = await Effect.runPromise(runCli(["skills", "prompt", "--repo", repoDir, "--role", "build", "--sandbox-only"]))
    expect(skillsPrompt.code).toBe(0)
    expect(skillsPrompt.stdout).toContain("check-skill: Repo check helper (read: .agents/skills/check-skill/SKILL.md)")
  })
})
