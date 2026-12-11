import { afterEach, describe, expect, test } from "bun:test"
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import {
  BASE_CHECK_MANIFEST,
  type BlindGateInput,
  buildBlindGatePrompt,
  checkAgentRulesCap,
  checkFindingRules,
  checkNoCiWorkflows,
  checkRuntimeCodeCap,
  computeCheckCacheKey,
  decideGate,
  DEFAULT_CHECK_BUDGET_MS,
  extractEvidenceSections,
  type GroundedReply,
  parseGateReply,
  readCheckReceipt,
  recordUiManifest,
  runCheckSuite,
  verifyCheckManifest,
  verifyGateQuoteGrounding,
  verifyUiManifest,
  writeCheckReceipt,
} from "../src/gate"
import { execCmd, resolveRepoRoot } from "../src/state"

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
    const gatePrompt = buildBlindGatePrompt({
      repo: "o/r",
      ticket: 1,
      pr: 2,
      head: HEAD,
      acceptanceCriteria: "AC",
      diff: "+export const ok = true",
      checkCommand: "bun test",
      checkExitCode: 0,
      checkOutput: "1 pass",
    })
    const ground = (reply: string): GroundedReply => {
      const res = verifyGateQuoteGrounding(reply, gatePrompt)
      expect(res.ok).toBe(true)
      if (!res.ok) throw new Error(res.reason)
      return res.grounded
    }

    const passReply = mkReply("PASS")
    const failReply = mkReply("FAIL")
    const passGrounded = ground(passReply)
    const failGrounded = ground(failReply)

    // Compile-time check: ungrounded raw `reply` must be rejected by TypeScript
    const _compileGuard = () => {
      // @ts-expect-error raw reply without GroundedReply must not compile
      decideGate([{ reply: passReply, reviewerModel: "gpt-6.2-sol", thread: "g1" }], { head: HEAD })
    }
    void _compileGuard

    const rejVendor = decideGate(
      [{ grounded: passGrounded, reviewerModel: "claude-sonnet-4", thread: "g1" }],
      { head: HEAD, builderVendor: "anthropic", builderThread: "b1" },
    )
    expect(rejVendor).toEqual({ verdict: "none", rejected: ["same_vendor"] })

    const rejThread = decideGate(
      [{ grounded: passGrounded, reviewerModel: "gpt-6.2-sol", thread: "b1" }],
      { head: HEAD, builderVendor: "anthropic", builderThread: "b1" },
    )
    expect(rejThread).toEqual({ verdict: "none", rejected: ["same_thread"] })

    const rejUnknown = decideGate(
      [{ grounded: passGrounded, reviewerModel: "mystery-model", thread: "g2" }],
      { head: HEAD, builderVendor: "anthropic", builderThread: "b1" },
    )
    expect(rejUnknown).toEqual({ verdict: "none", rejected: ["unknown_reviewer_vendor"] })

    const split = decideGate(
      [
        { grounded: passGrounded, reviewerModel: "gpt-6.2-sol", thread: "g1" },
        { grounded: failGrounded, reviewerModel: "gemini-4-neon", thread: "g2" },
      ],
      { head: HEAD, builderVendor: "anthropic", builderThread: "b1" },
    )
    expect(split).toEqual({ verdict: "SPLIT", rejected: [] })

    const pass = decideGate(
      [{ grounded: passGrounded, reviewerModel: "gpt-6.2-sol", thread: "g1" }],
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

    const castRes = await checkFindingRules(root, rulesPath, {
      "coordinator/core-ts/src/x.ts": "const a: any = 1\nconst b = a as any\nconst c = b as unknown\n",
      "coordinator/core-ts/src/clean.ts": "const x: number = 1\n",
    })
    expect(castRes.ok).toBe(false)
    expect(castRes.violations).toEqual([
      {
        ruleId: "no-ts-any-or-unsafe-cast",
        path: "coordinator/core-ts/src/x.ts",
        message: "TypeScript any and unsafe casts (as any / as unknown) are banned in coordinator/core-ts/src/*.ts",
      },
    ])
  })

  test("checkRuntimeCodeCap enforces 6 files / 2500 LOC and passes when src dir absent", async () => {
    const emptyRepo = makeTmp("loc-empty-")
    const na = await checkRuntimeCodeCap(emptyRepo)
    expect(na.ok).toBe(true)
    expect(na.detail).toContain("not applicable")

    const makeRepo = (files: number, linesPerFile: number[]) => {
      const repo = makeTmp("loc-cap-")
      const srcDir = path.join(repo, "coordinator", "core-ts", "src")
      mkdirSync(srcDir, { recursive: true })
      for (let i = 0; i < files; i += 1) {
        const n = linesPerFile[i] ?? 1
        writeFileSync(path.join(srcDir, `f${i}.ts`), Array.from({ length: n }, (_, j) => `export const v${i}_${j} = ${j}`).join("\n") + "\n")
      }
      return repo
    }

    const okRepo = makeRepo(6, [500, 500, 500, 500, 250, 250])
    const okRes = await checkRuntimeCodeCap(okRepo)
    expect(okRes.ok).toBe(true)
    expect(okRes.fileCount).toBe(6)
    expect(okRes.totalLines).toBe(2500)

    const sevenFiles = makeRepo(7, [1, 1, 1, 1, 1, 1, 1])
    const sevenRes = await checkRuntimeCodeCap(sevenFiles)
    expect(sevenRes.ok).toBe(false)
    expect(sevenRes.fileCount).toBe(7)

    const overLoc = makeRepo(6, [500, 500, 500, 500, 250, 251])
    const overLocRes = await checkRuntimeCodeCap(overLoc)
    expect(overLocRes.ok).toBe(false)
    expect(overLocRes.totalLines).toBe(2501)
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
    expect(suite.checks.map((c) => c.name)).toEqual([...BASE_CHECK_MANIFEST])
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

describe("verifyGateQuoteGrounding and malformed/timeout fail-closed invariant", () => {
  const prompt = buildBlindGatePrompt({
    repo: "o/r",
    ticket: 99,
    pr: 101,
    head: HEAD,
    acceptanceCriteria: "Endpoint /health must return 200 OK.",
    diff: "diff --git a/server.ts b/server.ts\n+export const status = 200\n+export const route = '/health'",
    checkCommand: "bun test",
    checkExitCode: 0,
    checkOutput: "3 pass, 0 fail",
  })

  test("passes when cited quotes exist verbatim in diff/check sections and fails on ungrounded or rubric quotes", () => {
    const groundedReply = [
      "```json",
      JSON.stringify({
        verdict: "FAIL",
        findings: [
          {
            severity: "major",
            path: "server.ts",
            line: 2,
            quote: "+export const status = 200",
            text: 'Check reported "3 pass, 0 fail" near `export const route`',
          },
        ],
      }),
      "```",
      `CHECK: PASS ${HEAD}`,
      "VERDICT: FAIL",
    ].join("\n")
    const gOk = verifyGateQuoteGrounding(groundedReply, prompt)
    expect(gOk.ok).toBe(true)
    expect(gOk.checkedQuotes).toBe(3)
    expect(gOk.ungroundedQuotes).toEqual([])
    if (gOk.ok) {
      expect(gOk.grounded.__brand).toBe("GroundedReply")
      expect(gOk.grounded.reply).toBe(groundedReply)
    }

    const hallucinatedReply = [
      "```json",
      JSON.stringify({
        verdict: "FAIL",
        findings: [
          {
            severity: "critical",
            path: "server.ts",
            line: 9,
            quote: "deleteAllUsers()",
            text: 'Hallucinated call `totallyFakeHelper()` and "fabricated error line"',
          },
        ],
      }),
      "```",
      `CHECK: PASS ${HEAD}`,
      "VERDICT: FAIL",
    ].join("\n")
    const gBad = verifyGateQuoteGrounding(hallucinatedReply, prompt)
    expect(gBad.ok).toBe(false)
    if (!gBad.ok) {
      expect(gBad.reason).toBe("ungrounded_quote")
      expect(gBad.ungroundedQuotes).toEqual(["deleteAllUsers()", "totallyFakeHelper()", "fabricated error line"])
    }

    // Even if a GroundedReply was obtained from a different prompt, decideGate with opts.prompt re-verifies and rejects
    const foreignPrompt = buildBlindGatePrompt({
      repo: "o/r", ticket: 99, pr: 101, head: HEAD, acceptanceCriteria: "AC",
      diff: "deleteAllUsers() totallyFakeHelper() fabricated error line",
      checkCommand: "bun test", checkExitCode: 0, checkOutput: "ok",
    })
    const foreignG = verifyGateQuoteGrounding(hallucinatedReply, foreignPrompt)
    expect(foreignG.ok).toBe(true)
    if (foreignG.ok) {
      const dec = decideGate(
        [{ grounded: foreignG.grounded, reviewerModel: "gpt-6.2-sol", thread: "g-halluc" }],
        { head: HEAD, builderVendor: "anthropic", builderThread: "b-1", prompt },
      )
      expect(dec).toEqual({ verdict: "none", rejected: ["ungrounded_quote"] })
    }
  })

  test("quote mutation property test and rubric/acceptance exclusion", () => {
    // extractEvidenceSections excludes Acceptance Criteria and Required Output Format
    const ev = extractEvidenceSections(prompt)
    expect(ev).toContain("+export const status = 200")
    expect(ev).toContain("3 pass, 0 fail")
    expect(ev).not.toContain("Endpoint /health must return 200 OK.")
    expect(ev).not.toContain("Judge strictly from the quoted acceptance criteria")
    expect(ev).not.toContain("Final line: VERDICT: PASS")
    expect(extractEvidenceSections("## Acceptance Criteria\nonly ac\n## Required Output Format\nrubric")).toBe("")
    expect(extractEvidenceSections("+minimal diff line")).toBe("+minimal diff line")

    // Quoting text from acceptance criteria or rubric must fail grounding
    for (const nonEvidenceQuote of [
      "Endpoint /health must return 200 OK.",
      "Judge strictly from the quoted acceptance criteria",
      "Final line: VERDICT: PASS or VERDICT: FAIL",
    ]) {
      const r = [
        "```json",
        JSON.stringify({
          verdict: "FAIL",
          findings: [{ severity: "minor", path: "server.ts", line: 2, quote: nonEvidenceQuote, text: "nit" }],
        }),
        "```",
        `CHECK: PASS ${HEAD}`,
        "VERDICT: FAIL",
      ].join("\n")
      const res = verifyGateQuoteGrounding(r, prompt)
      expect(res.ok).toBe(false)
      if (!res.ok) expect(res.reason).toBe("ungrounded_quote")
    }

    // Mutating any 1 character of any cited quote prevents GroundedReply / PASS
    const baseQuotes = ["+export const status = 200", "export const route = '/health'", "3 pass, 0 fail"]
    for (const orig of baseQuotes) {
      for (let i = 0; i < orig.length; i += 1) {
        const replacement = orig[i] === "X" ? "Y" : "X"
        const mutated = orig.slice(0, i) + replacement + orig.slice(i + 1)
        const reply = [
          "```json",
          JSON.stringify({
            verdict: "FAIL",
            findings: [{ severity: "minor", path: "server.ts", line: 2, quote: mutated, text: "minor nit" }],
          }),
          "```",
          `CHECK: PASS ${HEAD}`,
          "VERDICT: FAIL",
        ].join("\n")
        const g = verifyGateQuoteGrounding(reply, prompt)
        expect(g.ok).toBe(false)
        if (!g.ok) expect(g.reason).toBe("ungrounded_quote")
      }
    }
  })

  test("timeout, empty, and malformed/truncated replies always yield null / none (never false PASS)", () => {
    const malformedSamples = [
      "",
      "   \n\t  ",
      "codex timed out after 300000ms",
      "```json\n{\"verdict\":\"PASS\",\"findings\":[{\"severity\":\"critical\"",
      `\`\`\`json\n{not valid json}\n\`\`\`\nCHECK: PASS ${HEAD}\nVERDICT: PASS`,
      `VERDICT: PASS`,
    ]
    for (const sample of malformedSamples) {
      expect(parseGateReply(sample, HEAD)).toBeNull()
      expect(verifyGateQuoteGrounding(sample, prompt).ok).toBe(false)
    }
  })
})

describe("runCheckSuite per-check timing, 15s budget, and step manifest ratchet", () => {
  const mkMiniRepo = () => {
    const repo = makeTmp("chk-ratchet-")
    const core = path.join(repo, "coordinator", "core-ts")
    mkdirSync(path.join(repo, "coordinator", "config"), { recursive: true })
    mkdirSync(path.join(repo, "scripts"), { recursive: true })
    mkdirSync(path.join(core, "src"), { recursive: true })
    writeFileSync(path.join(repo, "coordinator", "config", "AGENT-RULES.md"), "1. Clean rule. [expires: 2027-01-09]\n")
    writeFileSync(path.join(repo, "scripts", "finding_rules.json"), "[]\n")
    writeFileSync(path.join(core, "package.json"), JSON.stringify({ name: "mini", version: "0.0.1", scripts: { tsc: "true", test: "bun test" } }))
    writeFileSync(path.join(core, "src", "ok.test.ts"), 'import { expect, test } from "bun:test"; test("ok", () => expect(1).toBe(1));\n')
    return { repo, core }
  }

  test("records per-check elapsed_ms and fails closed with budget_exceeded when budget is exceeded", async () => {
    const { repo, core } = mkMiniRepo()
    expect(DEFAULT_CHECK_BUDGET_MS).toBe(15_000)

    const okSuite = await runCheckSuite({
      repoRoot: repo,
      coreTsDir: core,
      dryRun: true,
      enforceBudget: true,
      checkOverrides: {
        typecheck: async () => ({ ok: true, detail: "ok" }),
        tests: async () => ({ ok: true, detail: "ok" }),
      },
    })
    expect(okSuite.ok).toBe(true)
    expect(okSuite.budget_ms).toBe(15_000)
    expect(okSuite.checks.every((c) => typeof c.elapsed_ms === "number" && c.elapsed_ms >= 0)).toBe(true)

    const slowSuite = await runCheckSuite({
      repoRoot: repo,
      coreTsDir: core,
      dryRun: true,
      enforceBudget: true,
      budgetMs: 25,
      checkOverrides: {
        typecheck: async () => { await new Promise((r) => setTimeout(r, 45)); return { ok: true, detail: "slow pass" } },
        tests: async () => ({ ok: true, detail: "fast pass" }),
      },
    })
    expect(slowSuite.ok).toBe(false)
    const budgetFail = slowSuite.checks.find((c) => c.name === "budget_exceeded")
    expect(budgetFail).toBeDefined()
    expect(budgetFail?.status).toBe("FAIL")
    expect(budgetFail?.ok).toBe(false)
    expect(budgetFail?.detail).toContain("exceeded budget 25ms")
  })

  test("step manifest ratchet fails closed when any required check step is missing or skipped", async () => {
    const partial = verifyCheckManifest(
      BASE_CHECK_MANIFEST.slice(0, -1).map((name) => ({ name, status: "PASS" })),
      BASE_CHECK_MANIFEST,
    )
    expect(partial.ok).toBe(false)
    expect(partial.missing).toEqual(["tests"])

    const { repo, core } = mkMiniRepo()
    const missingSuite = await runCheckSuite({
      repoRoot: repo,
      coreTsDir: core,
      dryRun: true,
      expectedManifest: [...BASE_CHECK_MANIFEST, "required_security_step"],
      checkOverrides: {
        typecheck: async () => ({ ok: true, detail: "ok" }),
        tests: async () => ({ ok: true, detail: "ok" }),
      },
    })
    expect(missingSuite.ok).toBe(false)
    expect(missingSuite.missing_checks).toEqual(["required_security_step"])
    const ratchet = missingSuite.checks.find((c) => c.name === "manifest_ratchet")
    expect(ratchet?.status).toBe("FAIL")
    expect(ratchet?.detail).toContain("required_security_step")

    const skippedSuite = await runCheckSuite({
      repoRoot: repo,
      coreTsDir: core,
      dryRun: true,
      checkOverrides: {
        typecheck: async () => ({ ok: true, status: "SKIP", detail: "skipped" }),
        tests: async () => ({ ok: true, detail: "ok" }),
      },
    })
    expect(skippedSuite.ok).toBe(false)
    expect(skippedSuite.missing_checks).toEqual(["typecheck"])
  })
})

describe("computeCheckCacheKey invalidation fuzz/property tests and receipt store", () => {
  const initGitRepo = async (dir: string) => {
    await execCmd(["git", "init", "-b", "main"], { cwd: dir })
    await execCmd(["git", "config", "user.email", "test@example.com"], { cwd: dir })
    await execCmd(["git", "config", "user.name", "Test"], { cwd: dir })
  }

  test("mutating tree SHA, lockfile, node/bun version, arch, or check.sh always invalidates cache key", async () => {
    const repo = makeTmp("cache-key-fuzz-")
    await initGitRepo(repo)
    mkdirSync(path.join(repo, "scripts"), { recursive: true })
    mkdirSync(path.join(repo, "bot1"), { recursive: true })
    writeFileSync(path.join(repo, "index.ts"), "export const v = 1\n")
    writeFileSync(path.join(repo, "package-lock.json"), '{"lockfileVersion":3,"v":1}\n')
    writeFileSync(path.join(repo, "bot1", "package-lock.json"), '{"lockfileVersion":3,"bot":1}\n')
    writeFileSync(path.join(repo, "scripts", "check.sh"), "#!/usr/bin/env bash\necho ok\n")
    await execCmd(["git", "add", "."], { cwd: repo })
    await execCmd(["git", "commit", "-m", "init"], { cwd: repo })

    const baseKey = await computeCheckCacheKey(repo, repo, { nodeVersion: "22.10.0", bunVersion: "1.4.2", arch: "arm64" })
    expect(baseKey).toMatch(/^[0-9a-f]{64}$/)
    // Determinism: same inputs yield identical key
    expect(await computeCheckCacheKey(repo, repo, { nodeVersion: "22.10.0", bunVersion: "1.4.2", arch: "arm64" })).toBe(baseKey)

    // Fuzz 20 distinct mutations across every cache-key dimension: all MUST produce unique keys != baseKey
    const seenKeys = new Set<string>([baseKey!])
    const expectNewKey = (k: string | null, label: string) => {
      expect(k, label).toMatch(/^[0-9a-f]{64}$/)
      expect(seenKeys.has(k!), `${label} collided with previous key`).toBe(false)
      seenKeys.add(k!)
    }

    // 1. Node version mutations
    for (const nv of ["20.18.0", "22.11.0", "24.0.0"]) {
      expectNewKey(await computeCheckCacheKey(repo, repo, { nodeVersion: nv, bunVersion: "1.4.2", arch: "arm64" }), `node=${nv}`)
    }
    // 2. Bun version mutations
    for (const bv of ["1.3.0", "1.4.3", "1.5.0"]) {
      expectNewKey(await computeCheckCacheKey(repo, repo, { nodeVersion: "22.10.0", bunVersion: bv, arch: "arm64" }), `bun=${bv}`)
    }
    // 3. Arch mutations
    for (const arch of ["x64", "ia32"]) {
      expectNewKey(await computeCheckCacheKey(repo, repo, { nodeVersion: "22.10.0", bunVersion: "1.4.2", arch }), `arch=${arch}`)
    }
    // 4. Tree SHA mutations (via override and real git commits)
    for (let i = 0; i < 4; i += 1) {
      writeFileSync(path.join(repo, "index.ts"), `export const v = ${i + 2}\n`)
      await execCmd(["git", "add", "index.ts"], { cwd: repo })
      await execCmd(["git", "commit", "-m", `tree-${i}`], { cwd: repo })
      expectNewKey(await computeCheckCacheKey(repo, repo, { nodeVersion: "22.10.0", bunVersion: "1.4.2", arch: "arm64" }), `tree-${i}`)
    }
    // 5. Lockfile mutations (root + bot1 + bun.lock)
    for (let i = 0; i < 3; i += 1) {
      writeFileSync(path.join(repo, "package-lock.json"), `{"lockfileVersion":3,"v":${i + 10}}\n`)
      expectNewKey(await computeCheckCacheKey(repo, repo, { nodeVersion: "22.10.0", bunVersion: "1.4.2", arch: "arm64" }), `root-lock-${i}`)
    }
    writeFileSync(path.join(repo, "bot1", "package-lock.json"), '{"lockfileVersion":3,"bot":99}\n')
    expectNewKey(await computeCheckCacheKey(repo, repo, { nodeVersion: "22.10.0", bunVersion: "1.4.2", arch: "arm64" }), "bot1-lock")
    writeFileSync(path.join(repo, "bun.lock"), "bun-lock-v1\n")
    expectNewKey(await computeCheckCacheKey(repo, repo, { nodeVersion: "22.10.0", bunVersion: "1.4.2", arch: "arm64" }), "bun-lock")

    // 6. scripts/check.sh mutations + removal
    for (let i = 0; i < 3; i += 1) {
      writeFileSync(path.join(repo, "scripts", "check.sh"), `#!/usr/bin/env bash\necho v${i}\n`)
      expectNewKey(await computeCheckCacheKey(repo, repo, { nodeVersion: "22.10.0", bunVersion: "1.4.2", arch: "arm64" }), `check-sh-${i}`)
    }
    rmSync(path.join(repo, "scripts", "check.sh"))
    expectNewKey(await computeCheckCacheKey(repo, repo, { nodeVersion: "22.10.0", bunVersion: "1.4.2", arch: "arm64" }), "check-sh-removed")

    // 7. scripts/finding_rules.json mutations + coordBinarySha mutations
    writeFileSync(path.join(repo, "scripts", "finding_rules.json"), "[]\n")
    expectNewKey(await computeCheckCacheKey(repo, repo, { nodeVersion: "22.10.0", bunVersion: "1.4.2", arch: "arm64" }), "finding-rules-empty")
    writeFileSync(path.join(repo, "scripts", "finding_rules.json"), '[{"id":"r1"}]\n')
    expectNewKey(await computeCheckCacheKey(repo, repo, { nodeVersion: "22.10.0", bunVersion: "1.4.2", arch: "arm64" }), "finding-rules-r1")
    expectNewKey(await computeCheckCacheKey(repo, repo, { nodeVersion: "22.10.0", bunVersion: "1.4.2", arch: "arm64", coordBinarySha: "1".repeat(64) }), "coord-bin-1")
    expectNewKey(await computeCheckCacheKey(repo, repo, { nodeVersion: "22.10.0", bunVersion: "1.4.2", arch: "arm64", coordBinarySha: "2".repeat(64) }), "coord-bin-2")

    // Non-git directory fails closed (returns null)
    const nonGit = makeTmp("non-git-")
    expect(await computeCheckCacheKey(nonGit, nonGit)).toBeNull()
  })

  test("receipt store writes atomically, reads valid receipts, and rejects corrupted/mismatched receipts", async () => {
    const receiptsDir = makeTmp("receipts-")
    const key = "a".repeat(64)
    expect(await readCheckReceipt(key, receiptsDir)).toBeNull()
    expect(await readCheckReceipt("../escape", receiptsDir)).toBeNull()

    await writeCheckReceipt({ v: 1, key, command: "bash scripts/check.sh", exitCode: 0, output: "all green", elapsedMs: 120, recordedAt: 1_700_000_000_000 }, receiptsDir)
    const got = await readCheckReceipt(key, receiptsDir)
    expect(got).toMatchObject({ v: 1, key, command: "bash scripts/check.sh", exitCode: 0, output: "all green", elapsedMs: 120 })

    // Corrupt receipt fails closed (returns null -> forces re-run)
    writeFileSync(path.join(receiptsDir, `${key}.json`), "{corrupt")
    expect(await readCheckReceipt(key, receiptsDir)).toBeNull()

    // Mismatched key inside receipt fails closed
    writeFileSync(path.join(receiptsDir, `${key}.json`), JSON.stringify({ v: 1, key: "b".repeat(64), command: "x", exitCode: 0, output: "" }))
    expect(await readCheckReceipt(key, receiptsDir)).toBeNull()
  })
})

describe("adversarial fuzz tests: gate reply/grounding & agent rules cap", () => {
  const mulberry32 = (seed: number) => {
    let a = seed >>> 0
    return () => {
      a = (a + 0x6d2b79f5) >>> 0
      let t = Math.imul(a ^ (a >>> 15), 1 | a)
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296
    }
  }

  const prompt = buildBlindGatePrompt({
    repo: "o/r",
    ticket: 7,
    pr: 8,
    head: HEAD,
    acceptanceCriteria: "Secret AC token: ONLY_IN_AC",
    diff: "diff --git a/app.ts b/app.ts\n+export const route = '/health'\n+export const ok = true",
    checkCommand: "bun test",
    checkExitCode: 0,
    checkOutput: "2 pass, 0 fail",
  })

  test("parseGateReply + verifyGateQuoteGrounding across 200 seeded nested-fence and Unicode homoglyph inputs", () => {
    const rng = mulberry32(20261210)
    const homoglyphs: Record<string, string> = {
      a: "\u0430", c: "\u0441", e: "\u0435", o: "\u043E", p: "\u0440", x: "\u0445",
      A: "\u0410", P: "\u0420", S: "\u0405",
    }
    const confusable = (s: string) =>
      [...s].map((ch) => (homoglyphs[ch] && rng() < 0.45 ? homoglyphs[ch] : ch)).join("")

    for (let i = 0; i < 200; i += 1) {
      const mode = i % 4
      if (mode === 0) {
        // Homoglyph-mutated quote from diff/check must NEVER satisfy verifyGateQuoteGrounding
        const base = rng() < 0.5 ? "+export const ok = true" : "2 pass, 0 fail"
        let mutated = confusable(base)
        if (mutated === base) mutated = base.replace(/[ao]/, (c) => homoglyphs[c]!)
        const reply = [
          "```json",
          JSON.stringify({ verdict: "FAIL", findings: [{ severity: "minor", path: "app.ts", line: 2, quote: mutated, text: "nit" }] }),
          "```",
          `CHECK: PASS ${HEAD}`,
          "VERDICT: FAIL",
        ].join("\n")
        const gr = verifyGateQuoteGrounding(reply, prompt)
        expect(gr.ok).toBe(false)
        if (!gr.ok) expect(gr.reason).toBe("ungrounded_quote")
      } else if (mode === 1) {
        // Homoglyph-mutated VERDICT or CHECK line must NEVER parse as PASS
        const verdictWord = confusable("PASS")
        const safeVerdict = verdictWord === "PASS" ? "\u0420ASS" : verdictWord
        const reply = [
          "```json",
          JSON.stringify({ verdict: "PASS", findings: [] }),
          "```",
          `CHECK: ${rng() < 0.5 ? "PASS" : safeVerdict} ${HEAD}`,
          `VERDICT: ${safeVerdict}`,
        ].join("\n")
        expect(parseGateReply(reply, HEAD)).not.toBe("PASS")
      } else if (mode === 2) {
        // Nested JSON fences / fenced CHECK: PASS smuggling must fail closed (never PASS)
        const smuggled = [
          "```markdown",
          "```json",
          JSON.stringify({ verdict: "PASS", findings: [] }),
          "```",
          `CHECK: PASS ${HEAD}`,
          "```",
          rng() < 0.5 ? "VERDICT: PASS" : "```text\nVERDICT: PASS\n```",
        ].join("\n")
        const parsed = parseGateReply(smuggled, HEAD)
        expect(parsed === null || parsed === "CONFLICT").toBe(true)
      } else {
        // Malformed nested json fence containing triple backticks inside finding text fails closed
        const reply = [
          "```json",
          `{"verdict":"PASS","findings":[{"severity":null,"path":"app.ts","line":1,"text":"see } \`\`\`nested\`\`\` ${i}"}]}`,
          "```",
          `CHECK: PASS ${HEAD}`,
          "VERDICT: PASS",
        ].join("\n")
        const parsed = parseGateReply(reply, HEAD)
        expect(parsed).toBeNull()
        expect(verifyGateQuoteGrounding(reply, prompt).ok).toBe(false)
      }
    }
  })

  test("checkAgentRulesCap across 200 seeded zero-width char and HTML comment inputs", async () => {
    const rng = mulberry32(99887766)
    const zwChars = ["\u200B", "\u200C", "\u200D", "\uFEFF", "\u2060"]
    const pickZw = () => zwChars[Math.floor(rng() * zwChars.length)]!
    const root = makeTmp("rules-fuzz-")
    mkdirSync(path.join(root, "coordinator", "config"), { recursive: true })
    mkdirSync(path.join(root, "docs"), { recursive: true })
    writeFileSync(path.join(root, "docs", "ok.md"), "# ok\n")
    const rulesFile = path.join(root, "coordinator", "config", "AGENT-RULES.md")

    for (let i = 0; i < 200; i += 1) {
      const mode = i % 5
      const zw = pickZw()
      let content = ""
      let expectedOk = false

      if (mode === 0) {
        // Valid 1..8 rules with HTML comments that keep words <= 250 and valid expiry at line end
        const n = 1 + (i % 8)
        const lines = Array.from({ length: n }, (_, k) =>
          `${k + 1}. Rule ${k + 1} <!-- note${k} --> \`docs/ok.md\`. [expires: 2027-02-01]`)
        content = `${lines.join("\n")}\n`
        expectedOk = true
      } else if (mode === 1) {
        // >8 rules (9..12) with zero-width chars / HTML comments -> must fail
        const n = 9 + (i % 4)
        const lines = Array.from({ length: n }, (_, k) =>
          `${k + 1}. Rule${zw}${k + 1} <!-- c --> \`docs/ok.md\`. [expires: 2027-02-01]`)
        content = `${lines.join("\n")}\n`
        expectedOk = false
      } else if (mode === 2) {
        // >250 words via HTML comments or filler -> must fail
        const commentWords = Array.from({ length: 255 }, (_, k) => `w${k}`).join(" ")
        content = `1. Rule \`docs/ok.md\`. [expires: 2027-02-01]\n<!-- ${commentWords} -->\n`
        expectedOk = false
      } else if (mode === 3) {
        // Zero-width char smuggling (leading zw before 9th/expired rule, zw-joined >250 words, or trailing HTML comment) -> must fail
        if (rng() < 0.34) {
          content = `1. Rule \`docs/ok.md\`. [expires: 2027-02-01] <!-- trailing -->\n`
        } else if (rng() < 0.5) {
          content = `${zw}1. Rule \`docs/ok.md\`. [expires: 2025-01-01]\n`
        } else {
          content = `1. Rule \`docs/ok.md\`. [expires: 2027-02-01]\n${Array.from({ length: 255 }, (_, k) => `w${k}`).join(zw)}\n`
        }
        expectedOk = false
      } else {
        // Expired date or missing backticked ref inside/outside HTML comment -> must fail
        const expiredRule = rng() < 0.5
          ? `1. Rule \`docs/ok.md\`. [expires: 2025-01-01]`
          : `1. Rule \`docs/nope_${i}.md\`. [expires: 2027-02-01]`
        content = `${expiredRule}\n<!-- ${zw} comment -->\n`
        expectedOk = false
      }

      writeFileSync(rulesFile, content, "utf8")
      const res = await checkAgentRulesCap(root, "2026-12-10")
      expect(res.ok).toBe(expectedOk)
    }
  })

  test("buildBlindGatePrompt documents quote-grounding rule and clean PASS findings", () => {
    const prompt = buildBlindGatePrompt({
      repo: "o/r",
      ticket: 1,
      pr: 2,
      head: HEAD,
      acceptanceCriteria: "AC",
      diff: "+export const x = 1\n",
      checkCommand: "coord check",
      checkExitCode: 0,
      checkOutput: "PASS",
    })
    expect(prompt).toContain("Grounding rule:")
    expect(prompt).toContain('never abbreviate quotes with "..."')
    expect(prompt).toContain('"findings":[]')
  })
})
