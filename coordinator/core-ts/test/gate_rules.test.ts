import { afterEach, describe, expect, test } from "bun:test"
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import {
  type BlindGateInput,
  buildBlindGatePrompt,
  checkAgentRulesCap,
  checkFindingRules,
  checkNoCiWorkflows,
  decideGate,
  parseGateReply,
  recordUiManifest,
  runCheckSuite,
  verifyUiManifest,
} from "../src/gate"
import { resolveRepoRoot } from "../src/state"

const temps: string[] = []
const makeTmp = (prefix: string) => {
  const d = mkdtempSync(path.join(os.tmpdir(), prefix))
  temps.push(d)
  return d
}
afterEach(() => {
  while (temps.length > 0) rmSync(temps.pop()!, { recursive: true, force: true })
})

const HEAD = "a1b2c3d4e5f6".padEnd(40, "0")
const OTHER_HEAD = "f".repeat(40)
const PNG_BYTES = new Uint8Array([
  0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a,
  0x00, 0x00, 0x00, 0x0d, 0x49, 0x48, 0x44, 0x52,
  ...new Array<number>(20).fill(0),
])

describe("buildBlindGatePrompt", () => {
  test("includes criteria, diff, verbatim check stdout/exit, and excludes builder prose/verdicts", () => {
    const input = {
      repo: "o/r",
      ticket: 12,
      pr: 34,
      head: HEAD,
      acceptanceCriteria: "Return 200 on /health",
      diff: "diff --git a/a.ts b/a.ts\n+export const ok = true",
      checkCommand: "bun test",
      checkExitCode: 1,
      checkOutput: "FAIL src/a.test.ts: expected 200 got 500",
      builderProse: "I carefully verified everything and it looks great!",
      builderCheck: "Builder check: PASS all green",
      selfReview: "Self-review verdict: PASS",
      priorCommentary: "Prior round: reviewer liked it",
    } as unknown as BlindGateInput

    const prompt = buildBlindGatePrompt(input)
    expect(prompt).toContain(`Blind review for o/r#34 at exact head ${HEAD}.`)
    expect(prompt).toContain("Return 200 on /health")
    expect(prompt).toContain("+export const ok = true")
    expect(prompt).toContain("## Host Check (bun test, exit 1)")
    expect(prompt).toContain("FAIL src/a.test.ts: expected 200 got 500")
    expect(prompt).toContain("Judge strictly from the quoted acceptance criteria")
    expect(prompt).toContain('"severity":"critical"|"major"|"minor"|null')
    expect(prompt).not.toContain("I carefully verified")
    expect(prompt).not.toContain("Builder check:")
    expect(prompt).not.toContain("Self-review verdict:")
    expect(prompt).not.toContain("Prior round:")
  })

  test("truncates oversized diff (head) and checkOutput (tail) with marker and advertises minor", () => {
    const bigDiff = "HEAD_MARKER\n" + "a".repeat(60_500) + "\nEND_DIFF_MARKER"
    const bigOut = "START_OUT_MARKER\n" + "b".repeat(16_500) + "\nTAIL_OUT_MARKER"
    const prompt = buildBlindGatePrompt({
      repo: "o/r",
      ticket: 1,
      pr: null,
      head: HEAD,
      acceptanceCriteria: "AC",
      diff: bigDiff,
      checkCommand: "bun test",
      checkExitCode: 1,
      checkOutput: bigOut,
    })
    expect(prompt).toContain("HEAD_MARKER")
    expect(prompt).not.toContain("END_DIFF_MARKER")
    expect(prompt).toContain("[...truncated ")
    expect(prompt).toContain("TAIL_OUT_MARKER")
    expect(prompt).not.toContain("START_OUT_MARKER")
    expect(prompt).toContain('"minor"')
  })
})

describe("parseGateReply and decideGate", () => {
  const mkReply = (verdict: "PASS" | "FAIL", head = HEAD, findings: Array<Record<string, unknown>> = [], checkStatus = verdict) =>
    [
      "```json",
      JSON.stringify({ verdict, findings }),
      "```",
      `CHECK: ${checkStatus} ${head}`,
      `VERDICT: ${verdict}`,
    ].join("\n")

  test("enforces exact head SHA, minor-only PASS, and CONFLICT detection", () => {
    expect(parseGateReply(mkReply("PASS", HEAD), HEAD)).toBe("PASS")
    expect(parseGateReply(mkReply("PASS", OTHER_HEAD), HEAD)).toBeNull()
    expect(parseGateReply(mkReply("FAIL", HEAD), HEAD)).toBe("FAIL")

    const minorOnly = mkReply("FAIL", HEAD, [{ severity: "minor", path: "a.ts", line: 3, text: "nit" }], "PASS")
    expect(parseGateReply(minorOnly, HEAD)).toBe("PASS")

    const conflict = mkReply("PASS", HEAD, [], "FAIL")
    expect(parseGateReply(conflict, HEAD)).toBe("CONFLICT")
  })

  test("decideGate rejects same_vendor, same_thread, unknown vendor, and splits on conflict", () => {
    const passReply = mkReply("PASS")
    const failReply = mkReply("FAIL")

    const rejVendor = decideGate(
      [{ reply: passReply, reviewerModel: "claude-sonnet-4", thread: "g1" }],
      { head: HEAD, builderVendor: "anthropic", builderThread: "b1" },
    )
    expect(rejVendor).toEqual({ verdict: "none", rejected: ["same_vendor"] })

    const rejThread = decideGate(
      [{ reply: passReply, reviewerModel: "gpt-6.2-sol", thread: "b1" }],
      { head: HEAD, builderVendor: "anthropic", builderThread: "b1" },
    )
    expect(rejThread).toEqual({ verdict: "none", rejected: ["same_thread"] })

    const rejUnknown = decideGate(
      [{ reply: passReply, reviewerModel: "mystery-model", thread: "g2" }],
      { head: HEAD, builderVendor: "anthropic", builderThread: "b1" },
    )
    expect(rejUnknown).toEqual({ verdict: "none", rejected: ["unknown_reviewer_vendor"] })

    const split = decideGate(
      [
        { reply: passReply, reviewerModel: "gpt-6.2-sol", thread: "g1" },
        { reply: failReply, reviewerModel: "gemini-4-neon", thread: "g2" },
      ],
      { head: HEAD, builderVendor: "anthropic", builderThread: "b1" },
    )
    expect(split).toEqual({ verdict: "SPLIT", rejected: [] })

    const pass = decideGate(
      [{ reply: passReply, reviewerModel: "gpt-6.2-sol", thread: "g1" }],
      { head: HEAD, builderVendor: "anthropic", builderThread: "b1" },
    )
    expect(pass).toEqual({ verdict: "PASS", rejected: [] })
  })
})

describe("repo rules, CI ban, finding rules, UI manifest, and check suite", () => {
  test("checkAgentRulesCap passes on real repo and catches cap/expiry/ref failures", async () => {
    const real = await checkAgentRulesCap(resolveRepoRoot())
    expect(real.ok).toBe(true)
    expect(real.ruleCount).toBeLessThanOrEqual(8)
    expect(real.wordCount).toBeLessThanOrEqual(250)

    const root = makeTmp("rules-cap-")
    mkdirSync(path.join(root, "coordinator", "config"), { recursive: true })
    const rulesFile = path.join(root, "coordinator", "config", "AGENT-RULES.md")
    const nineRules = Array.from({ length: 9 }, (_, i) => `${i + 1}. Rule ${i + 1} \`docs/missing.md\`. [expires: 2025-01-01]`).join("\n")
    const filler = Array.from({ length: 240 }, () => "word").join(" ")
    writeFileSync(rulesFile, `${nineRules}\n${filler}\n`)

    const bad = await checkAgentRulesCap(root, "2026-12-10")
    expect(bad.ok).toBe(false)
    expect(bad.ruleCount).toBe(9)
    expect(bad.wordCount).toBeGreaterThan(250)
    expect(bad.expired).toHaveLength(9)
    expect(bad.missingRefs).toEqual(["docs/missing.md"])
  })

  test("checkNoCiWorkflows and checkFindingRules detect violations", async () => {
    const root = makeTmp("ci-rules-")
    expect((await checkNoCiWorkflows(root)).ok).toBe(true)
    mkdirSync(path.join(root, ".github", "workflows"), { recursive: true })
    writeFileSync(path.join(root, ".github", "workflows", "ci.yml"), "name: ci\n")
    writeFileSync(path.join(root, ".woodpecker.yml"), "steps: []\n")

    const ci = await checkNoCiWorkflows(root)
    expect(ci.ok).toBe(false)
    expect(ci.files).toEqual([".github/workflows/ci.yml", ".woodpecker.yml"])

    const rulesPath = path.join(resolveRepoRoot(), "scripts", "finding_rules.json")
    const fakePat = ["ghp_", "A".repeat(36)].join("")
    const res = await checkFindingRules(root, rulesPath, {
      "src/a.ts": `// git ${"stash"} pop\nconst t = "${fakePat}"\n`,
      ".github/workflows/ci.yml": "on: push\n",
    })
    expect(res.ok).toBe(false)
    expect(res.violations.map((v) => v.ruleId).sort()).toEqual(["no-git-stash", "no-github-pat", "no-github-workflows"])
  })

  test("recordUiManifest and verifyUiManifest validate PNG bytes and SHA-256", () => {
    const uiDir = makeTmp("ui-man-")
    writeFileSync(path.join(uiDir, "home.png"), PNG_BYTES)
    const man = recordUiManifest(uiDir, { repo: "o/r", head: HEAD, entries: [["home.png", "1280x800", "/"]] })
    expect(man.screenshots).toHaveLength(1)
    expect(verifyUiManifest(uiDir, { expectedHead: HEAD, expectedRepo: "o/r" }).ok).toBe(true)
    expect(verifyUiManifest(uiDir, { expectedHead: OTHER_HEAD }).ok).toBe(false)

    writeFileSync(path.join(uiDir, "home.png"), new Uint8Array([...PNG_BYTES, 1]))
    const tampered = verifyUiManifest(uiDir, { expectedHead: HEAD })
    expect(tampered.ok).toBe(false)
    expect(tampered.errors.some((e) => e.includes("mismatch"))).toBe(true)
  })

  test("runCheckSuite with dryRun skips writing proof receipt", async () => {
    const repo = makeTmp("chk-suite-")
    const core = path.join(repo, "coordinator", "core-ts")
    mkdirSync(path.join(repo, "coordinator", "config"), { recursive: true })
    mkdirSync(path.join(repo, "scripts"), { recursive: true })
    mkdirSync(path.join(core, "src"), { recursive: true })
    writeFileSync(path.join(repo, "coordinator", "config", "AGENT-RULES.md"), "1. Clean rule. [expires: 2027-01-09]\n")
    writeFileSync(path.join(repo, "scripts", "finding_rules.json"), "[]\n")
    writeFileSync(path.join(core, "package.json"), JSON.stringify({
      name: "mini", version: "0.0.1", scripts: { tsc: "true", test: "bun test" },
    }))
    writeFileSync(path.join(core, "tsconfig.json"), JSON.stringify({ compilerOptions: { strict: true, noEmit: true, types: ["bun"] }, include: ["src/**/*.ts"] }))
    writeFileSync(path.join(core, "src", "mini.test.ts"), 'import { expect, test } from "bun:test"; test("ok", () => expect(1).toBe(1));\n')

    const proofPath = path.join(repo, "receipt.md")
    const suite = await runCheckSuite({ repoRoot: repo, coreTsDir: core, dryRun: true, proofPath })
    expect(suite.ok).toBe(true)
    expect(suite.checks.map((c) => c.name)).toEqual(["no_ci_workflows", "finding_rules", "agent_rules_cap", "typecheck", "tests"])
    expect(suite.checks.every((c) => c.status === "PASS")).toBe(true)
    expect(existsSync(proofPath)).toBe(false)
    expect(readFileSync(path.join(repo, "coordinator", "config", "AGENT-RULES.md"), "utf8")).toContain("Clean rule")
  })

  test("runCheckSuite preserves multi-line failure diagnostics and bounds tail to 4000 chars", async () => {
    const repo = makeTmp("chk-fail-")
    const core = path.join(repo, "coordinator", "core-ts")
    mkdirSync(path.join(repo, "coordinator", "config"), { recursive: true })
    mkdirSync(path.join(repo, "scripts"), { recursive: true })
    mkdirSync(path.join(core, "src"), { recursive: true })
    writeFileSync(path.join(repo, "coordinator", "config", "AGENT-RULES.md"), "1. Clean rule. [expires: 2027-01-09]\n")
    writeFileSync(path.join(repo, "scripts", "finding_rules.json"), "[]\n")
    writeFileSync(path.join(core, "package.json"), JSON.stringify({
      name: "mini",
      version: "0.0.1",
      scripts: {
        tsc: `bun -e 'console.log("TSC_" + "HEAD_LINE\\n" + "x".repeat(4500) + "\\nTSC_" + "TAIL_LINE_2"); process.exit(1)'`,
        test: "bun test",
      },
    }))
    writeFileSync(path.join(core, "src", "fail.test.ts"), 'import { expect, test } from "bun:test"; test("multiline fail", () => expect(1).toBe(2));\n')

    const suite = await runCheckSuite({ repoRoot: repo, coreTsDir: core, dryRun: true })
    expect(suite.ok).toBe(false)
    const tc = suite.checks.find((c) => c.name === "typecheck")
    const ts = suite.checks.find((c) => c.name === "tests")
    expect(tc?.status).toBe("FAIL")
    expect(tc?.detail).toContain("TSC_TAIL_LINE_2")
    expect(tc?.detail).toContain("[...truncated ")
    expect(tc?.detail).not.toContain("TSC_HEAD_LINE")
    expect(ts?.status).toBe("FAIL")
    expect(ts?.detail).toContain("Expected: 2")
    expect(ts?.detail).toContain("Received: 1")
  })
})
