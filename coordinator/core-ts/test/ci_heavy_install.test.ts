import { afterEach, describe, expect, test } from "bun:test"
import { existsSync, lstatSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, readlinkSync, rmSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import { checkFindingRules, checkNoCiWorkflows, runCheckSuite } from "../src/ci"
import {
  admitHeavySlot,
  checkIosLaptopGuard,
  getHeavyStatus,
  getHostTelemetry,
  parseVmStat,
  releaseHeavySlot,
  runHeavyCommand
} from "../src/heavy"
import {
  ACP_SUPERVISOR_LABEL,
  installCoordinator,
  reloadLaunchdJob,
  renderLaunchdPlist,
  shouldReloadLaunchd,
  V2_TICK_LABEL
} from "../src/install"

const coreTsRoot = path.resolve(import.meta.dir, "..")
const repoRoot = path.resolve(coreTsRoot, "../..")
const realFindingRules = path.join(repoRoot, "scripts", "finding_rules.json")
const tempDirs: Array<string> = []

const makeTempDir = (prefix = "coord-chi-test-"): string => {
  const dir = mkdtempSync(path.join(os.tmpdir(), prefix))
  tempDirs.push(dir)
  return dir
}

afterEach(() => {
  while (tempDirs.length > 0) {
    const dir = tempDirs.pop()
    if (dir) rmSync(dir, { recursive: true, force: true })
  }
})

describe("ci.ts native CI runner", () => {
  test("checkNoCiWorkflows passes on clean repo and catches GitHub/Woodpecker workflows", async () => {
    const cleanRoot = makeTempDir()
    const clean = await checkNoCiWorkflows(cleanRoot)
    expect(clean.ok).toBe(true)
    expect(clean.files).toEqual([])

    const repoClean = await checkNoCiWorkflows(repoRoot)
    expect(repoClean.ok).toBe(true)

    const ghRoot = makeTempDir()
    mkdirSync(path.join(ghRoot, ".github", "workflows"), { recursive: true })
    writeFileSync(path.join(ghRoot, ".github", "workflows", "ci.yml"), "name: ci\n", "utf8")
    writeFileSync(path.join(ghRoot, ".woodpecker.yml"), "steps: []\n", "utf8")

    const dirty = await checkNoCiWorkflows(ghRoot)
    expect(dirty.ok).toBe(false)
    expect(dirty.files).toEqual([".github/workflows/ci.yml", ".woodpecker.yml"])
  })

  test("checkFindingRules passes clean files and catches violations via real rules", async () => {
    const root = makeTempDir()
    const passRes = await checkFindingRules(root, realFindingRules, [
      { path: "scripts/clean.py", content: "def pair(a, b):\n    return list(zip(a, b))\n" },
      { path: "coordinator/core-ts/src/ok.ts", content: "export const ok = true\n" }
    ])
    expect(passRes.ok).toBe(true)
    expect(passRes.checkedFiles).toBe(2)
    expect(passRes.violations).toEqual([])

    const fakeToken = ["ghp", "A".repeat(36)].join("_")
    const failRes = await checkFindingRules(root, realFindingRules, [
      { path: "scripts/bad_zip.py", content: "items = list(zip(a, b, strict=True))\n" },
      { path: "scripts/bad_stash.py", content: 'cmd = "git stash pop"\n' },
      { path: "scripts/bad_pat.py", content: `TOKEN = "${fakeToken}"\n` }
    ])
    expect(failRes.ok).toBe(false)
    expect(failRes.violations.map((v) => v.ruleId).sort()).toEqual([
      "no-git-stash",
      "no-github-pat",
      "zip-strict-py39"
    ])
  })

  test("runCheckSuite runs all checks with injected runners and respects dryRun vs proofPath", async () => {
    const tmp = makeTempDir()
    const dryProof = path.join(tmp, "receipts", "dry-proof.md")
    const liveProof = path.join(tmp, "receipts", "live-proof.md")
    const execCalls: Array<string> = []

    const execFn = async (cmd: ReadonlyArray<string>, _cwd: string) => {
      execCalls.push(cmd.join(" "))
      return { code: 0, stdout: "ok\n", stderr: "" }
    }
    const runProbesFn = async () => ({
      status: "PASS" as const,
      vacuous: 0,
      probes: [{ name: "worktree_write_allow", status: "PASS" as const }]
    })
    const runEvalsFn = async () => ({
      precision: 0.98,
      recall: 1.0,
      tpCount: 10,
      fnCount: 0,
      fpCount: 0,
      tnCount: 10,
      precisionGatePassed: true
    })

    const dryResult = await runCheckSuite({
      repoRoot,
      coreTsDir: coreTsRoot,
      full: true,
      dryRun: true,
      proofPath: dryProof,
      files: [{ path: "scripts/clean.py", content: "x = 1\n" }],
      execFn,
      runProbesFn,
      runEvalsFn
    })
    expect(dryResult.ok).toBe(true)
    expect(dryResult.proof_path).toBeNull()
    expect(existsSync(dryProof)).toBe(false)
    expect(execCalls).toEqual(["bun run tsc --noEmit", "bun test"])
    expect(dryResult.checks.map((c) => c.name)).toEqual([
      "typecheck",
      "unit_tests",
      "isolation_probe",
      "self_healing_evals",
      "finding_rules",
      "no_ci_workflows",
      "replay_scenarios"
    ])
    expect(dryResult.checks.every((c) => c.ok && c.status === "PASS")).toBe(true)

    const liveResult = await runCheckSuite({
      repoRoot,
      coreTsDir: coreTsRoot,
      full: true,
      dryRun: false,
      proofPath: liveProof,
      files: [{ path: "scripts/clean.py", content: "x = 1\n" }],
      execFn,
      runProbesFn,
      runEvalsFn
    })
    expect(liveResult.ok).toBe(true)
    expect(liveResult.proof_path).toBe(liveProof)
    expect(existsSync(liveProof)).toBe(true)
    const md = readFileSync(liveProof, "utf8")
    expect(md).toContain("Overall: **PASS**")
    expect(md).toContain("replay_scenarios")
  })

  test("runCheckSuite fails on vacuous isolation probes or sub-threshold eval precision", async () => {
    const res = await runCheckSuite({
      repoRoot,
      coreTsDir: coreTsRoot,
      full: false,
      files: [],
      execFn: async () => ({ code: 0, stdout: "ok", stderr: "" }),
      runProbesFn: async () => ({ status: "PASS", vacuous: 1 }),
      runEvalsFn: async () => ({ precision: 0.85, precisionGatePassed: false })
    })
    expect(res.ok).toBe(false)
    const byName = Object.fromEntries(res.checks.map((c) => [c.name, c]))
    expect(byName.isolation_probe?.ok).toBe(false)
    expect(byName.self_healing_evals?.ok).toBe(false)
  })
})

describe("heavy.ts slim host admission guard", () => {
  test("getHostTelemetry and parseVmStat report load, cores, memory, and vm_stat", () => {
    const vm = parseVmStat(
      [
        "Mach Virtual Memory Statistics: (page size of 16384 bytes)",
        "Pages free:                               1000.",
        "Pages inactive:                           2000.",
        "Pages speculative:                         500."
      ].join("\n")
    )
    expect(vm?.pageSize).toBe(16384)
    expect(vm?.availableBytes).toBe(3500 * 16384)

    const tel = getHostTelemetry({
      loadavgFn: () => [4.0, 2.0, 1.0],
      cpusFn: () => [{}, {}, {}, {}],
      totalmemFn: () => 16 * 1024 ** 3,
      freememFn: () => 4 * 1024 ** 3,
      vmStatOutput: null
    })
    expect(tel.cpuCount).toBe(4)
    expect(tel.loadPerCore).toBe(1)
    expect(tel.usedMemPct).toBe(75)
  })

  test("admitHeavySlot enforces maxSlots, load limit, and cleans stale dead-PID lock records", async () => {
    const stateDir = makeTempDir()
    const jobsDir = path.join(stateDir, "heavy-jobs")
    mkdirSync(jobsDir, { recursive: true })

    // Seed two stale dead-PID lock files and one malformed file
    writeFileSync(
      path.join(jobsDir, "stale-dead-1.json"),
      JSON.stringify({ taskId: "dead-1", pid: 999991, startedAt: 1000 }),
      "utf8"
    )
    writeFileSync(
      path.join(jobsDir, "stale-dead-2.json"),
      JSON.stringify({ taskId: "dead-2", pid: 999992, startedAt: 1000 }),
      "utf8"
    )
    writeFileSync(path.join(jobsDir, "corrupt.json"), "{not-json", "utf8")

    const livePids = new Set<number>([process.pid])
    const lowLoad = getHostTelemetry({
      loadavgFn: () => [2.0, 1.5, 1.0],
      cpusFn: () => [{}, {}, {}, {}],
      totalmemFn: () => 16_000,
      freememFn: () => 8_000,
      vmStatOutput: null
    })

    const first = await admitHeavySlot({
      stateDir,
      taskId: "job-1",
      pid: process.pid,
      maxSlots: 2,
      maxLoadPerCore: 2.0,
      telemetry: lowLoad,
      isPidAliveFn: (pid) => livePids.has(pid)
    })
    expect(first.admitted).toBe(true)
    expect(first.cleanedStale).toBe(3)
    expect(first.activeSlots).toBe(1)
    expect(existsSync(first.slotPath!)).toBe(true)

    const second = await admitHeavySlot({
      stateDir,
      taskId: "job-2",
      pid: process.pid,
      maxSlots: 2,
      maxLoadPerCore: 2.0,
      telemetry: lowLoad,
      isPidAliveFn: (pid) => livePids.has(pid)
    })
    expect(second.admitted).toBe(true)
    expect(second.activeSlots).toBe(2)

    const third = await admitHeavySlot({
      stateDir,
      taskId: "job-3",
      pid: process.pid,
      maxSlots: 2,
      maxLoadPerCore: 2.0,
      telemetry: lowLoad,
      isPidAliveFn: (pid) => livePids.has(pid)
    })
    expect(third.admitted).toBe(false)
    expect(third.reason).toContain("max_slots_reached")

    // Release one slot and verify high-load rejection
    await releaseHeavySlot(second.slotPath)
    const highLoad = getHostTelemetry({
      loadavgFn: () => [12.0, 8.0, 6.0],
      cpusFn: () => [{}, {}, {}, {}],
      totalmemFn: () => 16_000,
      freememFn: () => 8_000,
      vmStatOutput: null
    })
    const overload = await admitHeavySlot({
      stateDir,
      taskId: "job-over",
      pid: process.pid,
      maxSlots: 2,
      maxLoadPerCore: 2.0,
      telemetry: highLoad,
      isPidAliveFn: (pid) => livePids.has(pid)
    })
    expect(overload.admitted).toBe(false)
    expect(overload.reason).toContain("load_above_limit")

    const status = await getHeavyStatus({
      stateDir,
      maxSlots: 2,
      telemetry: lowLoad,
      isPidAliveFn: (pid) => livePids.has(pid)
    })
    expect(status.activeSlots).toBe(1)
    await releaseHeavySlot(first.slotPath)
  })

  test("checkIosLaptopGuard blocks iOS commands on M4 and allows with laptop-ios-ok or on M1", () => {
    const stateDir = makeTempDir()
    const m4Chip = "Apple M4 Pro"

    const blockedXcode = checkIosLaptopGuard(
      ["xcodebuild", "-sdk", "iphonesimulator", "build"],
      stateDir,
      { chip: m4Chip }
    )
    expect(blockedXcode.allowed).toBe(false)
    expect(blockedXcode.isIos).toBe(true)

    const blockedSimctl = checkIosLaptopGuard(
      ["env", "FOO=1", "xcrun", "simctl", "boot", "iPhone"],
      stateDir,
      { chip: m4Chip }
    )
    expect(blockedSimctl.allowed).toBe(false)
    expect(blockedSimctl.isIos).toBe(true)

    const nonIos = checkIosLaptopGuard(["bun", "test"], stateDir, { chip: m4Chip })
    expect(nonIos.allowed).toBe(true)
    expect(nonIos.isIos).toBe(false)

    const m1Allowed = checkIosLaptopGuard(["xcrun", "simctl", "boot", "iPhone"], stateDir, {
      chip: "Apple M1 Max"
    })
    expect(m1Allowed.allowed).toBe(true)
    expect(m1Allowed.reason).toBe("m1_host")

    // Enable laptop-ios-ok switch
    writeFileSync(path.join(stateDir, "laptop-ios-ok"), "", "utf8")
    const overridden = checkIosLaptopGuard(
      ["xcodebuild", "-sdk", "iphonesimulator", "build"],
      stateDir,
      { chip: m4Chip }
    )
    expect(overridden.allowed).toBe(true)
    expect(overridden.overrideActive).toBe(true)
    expect(overridden.reason).toBe("laptop_ios_ok")
  })

  test("runHeavyCommand enforces guard, forwards exit code, and always releases slot", async () => {
    const stateDir = makeTempDir()
    let spawned = false
    const refused = await runHeavyCommand(["xcrun", "simctl", "boot", "iPhone"], {
      stateDir,
      chip: "Apple M4 Pro",
      spawnFn: async () => {
        spawned = true
        return 0
      }
    })
    expect(refused.exitCode).toBe(1)
    expect(refused.admitted).toBe(false)
    expect(spawned).toBe(false)

    const lowLoad = getHostTelemetry({
      loadavgFn: () => [1.0, 1.0, 1.0],
      cpusFn: () => [{}, {}, {}, {}],
      totalmemFn: () => 16_000,
      freememFn: () => 8_000,
      vmStatOutput: null
    })
    const ran = await runHeavyCommand(["echo", "ok"], {
      stateDir,
      chip: "Apple M4 Pro",
      telemetry: lowLoad,
      spawnFn: async () => 42
    })
    expect(ran.admitted).toBe(true)
    expect(ran.exitCode).toBe(42)
    expect(readdirSync(path.join(stateDir, "heavy-jobs"))).toEqual([])
  })
})

describe("install.ts native atomic release installer", () => {
  test("renderLaunchdPlist targets coord tick and coord acp-serve without acp_supervisor.py", () => {
    const home = "/Users/example"
    const tickPlist = renderLaunchdPlist({ label: V2_TICK_LABEL, home })
    expect(tickPlist).toContain("<string>dev.coordinator.v2.tick</string>")
    expect(tickPlist).toContain("<string>/Users/example/.local/bin/coord</string>")
    expect(tickPlist).toContain("<string>tick</string>")

    const acpPlist = renderLaunchdPlist({ label: ACP_SUPERVISOR_LABEL, home })
    expect(acpPlist).toContain("<string>dev.coordinator.acp-supervisor</string>")
    expect(acpPlist).toContain("<string>/Users/example/.local/bin/coord</string>")
    expect(acpPlist).toContain("<string>acp-serve</string>")
    expect(acpPlist).not.toContain("acp_supervisor.py")
  })

  test("shouldReloadLaunchd refuses temp HOME, dryRun, and verifyOnly", () => {
    const realHome = os.homedir()
    expect(shouldReloadLaunchd("/tmp/fake-home", false, false)).toBe(false)
    expect(shouldReloadLaunchd(realHome, true, false)).toBe(false)
    expect(shouldReloadLaunchd(realHome, false, true)).toBe(false)
    expect(shouldReloadLaunchd(realHome, false, false)).toBe(true)
  })

  test("installCoordinator --dry-run writes zero files and never calls launchctl", async () => {
    const checkout = makeTempDir("coord-checkout-")
    const fakeHome = makeTempDir("coord-home-")
    const distDir = path.join(checkout, "coordinator", "core-ts", "dist")
    mkdirSync(distDir, { recursive: true })
    writeFileSync(path.join(distDir, "coord"), "#!/bin/sh\necho coord\n", { mode: 0o755 })

    const cmdCalls: Array<ReadonlyArray<string>> = []
    const res = await installCoordinator({
      checkout,
      home: fakeHome,
      dryRun: true,
      now: 1765300000,
      runCmd: async (argv) => {
        cmdCalls.push(argv)
        return { code: 0, stdout: "", stderr: "" }
      }
    })

    expect(res.ok).toBe(true)
    expect(res.dryRun).toBe(true)
    expect(res.launchctlReloaded).toBe(false)
    expect(res.wouldWrite?.length).toBeGreaterThanOrEqual(6)
    expect(cmdCalls).toEqual([])
    expect(readdirSync(fakeHome)).toEqual([])
  })

  test("installCoordinator performs atomic release install into temp HOME without launchctl", async () => {
    const checkout = makeTempDir("coord-checkout-")
    const fakeHome = makeTempDir("coord-home-")
    const distDir = path.join(checkout, "coordinator", "core-ts", "dist")
    mkdirSync(distDir, { recursive: true })
    writeFileSync(path.join(distDir, "coord"), "#!/bin/sh\necho coord-native\n", { mode: 0o755 })

    const cmdCalls: Array<ReadonlyArray<string>> = []
    const res = await installCoordinator({
      checkout,
      home: fakeHome,
      dryRun: false,
      now: 1765300000,
      runCmd: async (argv) => {
        cmdCalls.push(argv)
        return { code: 0, stdout: "", stderr: "" }
      }
    })

    expect(res.ok).toBe(true)
    expect(res.launchctlReloaded).toBe(false)
    expect(cmdCalls).toEqual([])

    expect(existsSync(res.stagedBinary)).toBe(true)
    expect(lstatSync(res.currentLink).isSymbolicLink()).toBe(true)
    expect(readlinkSync(res.currentLink)).toBe(`releases/${res.releaseTag}`)
    expect(lstatSync(res.binLink).isSymbolicLink()).toBe(true)
    expect(readlinkSync(res.binLink)).toBe("../lib/coordinator/current/coord")
    expect(readFileSync(res.binLink, "utf8")).toBe("#!/bin/sh\necho coord-native\n")

    const tickPlistPath = path.join(fakeHome, "Library", "LaunchAgents", `${V2_TICK_LABEL}.plist`)
    const acpPlistPath = path.join(fakeHome, "Library", "LaunchAgents", `${ACP_SUPERVISOR_LABEL}.plist`)
    expect(readFileSync(tickPlistPath, "utf8")).toContain(`${fakeHome}/.local/bin/coord`)
    expect(readFileSync(acpPlistPath, "utf8")).toContain("<string>acp-serve</string>")
    expect(readFileSync(acpPlistPath, "utf8")).not.toContain("acp_supervisor.py")

    const receipt = JSON.parse(readFileSync(res.receiptPath, "utf8")) as {
      harness: string
      native: boolean
      acp_job: string
      release: string
    }
    expect(receipt.harness).toBe("v2")
    expect(receipt.native).toBe(true)
    expect(receipt.acp_job).toBe(ACP_SUPERVISOR_LABEL)
    expect(receipt.release).toBe(res.releaseTag)

    const verified = await installCoordinator({ checkout, home: fakeHome, verifyOnly: true })
    expect(verified.ok).toBe(true)
    expect(verified.verified).toBe(true)
    expect(verified.issues).toEqual([])

    writeFileSync(acpPlistPath, "<plist>tampered</plist>", "utf8")
    const tampered = await installCoordinator({ checkout, home: fakeHome, verifyOnly: true })
    expect(tampered.ok).toBe(false)
    expect(tampered.verified).toBe(false)
    expect(tampered.issues?.some((i) => i.includes("plist drift"))).toBe(true)
  })

  test("reloadLaunchdJob waits for launchctl print release and retries transient bootstrap exit 5", async () => {
    const calls: Array<string> = []
    let printCount = 0
    let bootstrapCount = 0

    await reloadLaunchdJob(
      ACP_SUPERVISOR_LABEL,
      "/tmp/dev.coordinator.acp-supervisor.plist",
      501,
      async (argv) => {
        calls.push(argv.join(" "))
        if (argv[1] === "bootout") return { code: 0, stdout: "", stderr: "" }
        if (argv[1] === "print") {
          printCount += 1
          return { code: printCount <= 2 ? 0 : 113, stdout: "", stderr: "" }
        }
        if (argv[1] === "bootstrap") {
          bootstrapCount += 1
          if (bootstrapCount === 1) return { code: 5, stdout: "", stderr: "Bootstrap failed: 5: Input/output error" }
          return { code: 0, stdout: "", stderr: "" }
        }
        return { code: 1, stdout: "", stderr: "unexpected" }
      },
      { pollMs: 1, retryDelayMs: 5, timeoutMs: 500 }
    )

    expect(printCount).toBe(4)
    expect(bootstrapCount).toBe(2)
    expect(calls[0]).toBe("launchctl bootout gui/501/dev.coordinator.acp-supervisor")
    expect(calls[calls.length - 1]).toBe("launchctl bootstrap gui/501 /tmp/dev.coordinator.acp-supervisor.plist")
  })
})
