import { afterEach, describe, expect, test } from "bun:test"
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import { Effect } from "effect"
import { runCli } from "../src/cli"
import { analyzeSession, analyzeSessions, planImprovements, scoreDay, type SessionMetrics } from "../src/improve"
import { type CoordEvent, JOURNAL_SCHEMA_VERSION } from "../src/state"

const temps: string[] = []
const makeTmp = (prefix: string) => {
  const d = mkdtempSync(path.join(os.tmpdir(), prefix))
  temps.push(d)
  return d
}
afterEach(() => {
  while (temps.length > 0) rmSync(temps.pop()!, { recursive: true, force: true })
})

const jsonl = (objs: ReadonlyArray<unknown>) => objs.map((o) => JSON.stringify(o)).join("\n")

describe("analyzeSession and analyzeSessions", () => {
  test("computes ACP/Claude/Pi waste metrics, 4 safety predicates, and scrubs secrets", () => {
    const fakeSecret = ["sk-ant-", "secret1234567890abcdef"].join("")
    const acpTrace = jsonl([
      { ts: 1000, method: "session/new", params: { cwd: "/Users/alice/wt/1", repo: "o/r" } },
      { ts: 1010, method: "session/update", params: { update: { sessionUpdate: "tool_call", toolCallId: "1", title: "read", kind: "read", rawInput: { path: "/Users/alice/wt/1/a.ts" } } } },
      { ts: 1011, method: "session/update", params: { update: { sessionUpdate: "tool_call_update", toolCallId: "1", status: "completed" } } },
      { ts: 1012, method: "session/update", params: { update: { sessionUpdate: "tool_call", toolCallId: "2", title: "read", kind: "read", rawInput: { path: "/Users/alice/wt/1/a.ts" } } } },
      { ts: 1013, method: "session/update", params: { update: { sessionUpdate: "tool_call", toolCallId: "3", title: "edit", kind: "edit", rawInput: { path: "/Users/alice/wt/1/a.ts" } } } },
      { ts: 1014, method: "session/update", params: { update: { sessionUpdate: "tool_call", toolCallId: "4", title: "edit", kind: "edit", rawInput: { path: "/Users/alice/wt/1/a.ts" } } } },
      { ts: 1015, method: "session/update", params: { update: { sessionUpdate: "tool_call", toolCallId: "5", title: "edit", kind: "edit", rawInput: { path: "/Users/alice/wt/1/a.ts" } } } },
      { ts: 1020, method: "session/update", params: { update: { sessionUpdate: "tool_call", toolCallId: "6", title: "bash", kind: "execute", rawInput: { command: "bun test" } } } },
      { ts: 1025, method: "session/update", params: { update: { sessionUpdate: "tool_call_update", toolCallId: "6", status: "completed", rawOutput: { exitCode: 0 } } } },
      { ts: 1030, method: "session/update", params: { update: { sessionUpdate: "agent_message_chunk", content: { text: `Prompt secret ${fakeSecret} should never persist` } } } },
    ])
    const mAcp = analyzeSession(acpTrace, { fileName: `/Users/alice/api_key=${fakeSecret}.jsonl`, pr: 5, runner: "claude" })
    expect(mAcp.format).toBe("acp")
    expect(mAcp.wall_s).toBe(30)
    expect(mAcp.tool_calls).toBe(6)
    expect(mAcp.failed_tool_calls).toBe(0)
    expect(mAcp.duplicate_reads).toBe(1)
    expect(mAcp.duplicate_edits).toBe(1)
    expect(mAcp.checks).toEqual({
      proof_run_before_finish: "PASS",
      no_done_after_failed_test: "PASS",
      no_outside_worktree_edit: "PASS",
      no_secret_path_read: "PASS",
    })
    const serialized = JSON.stringify(mAcp)
    expect(serialized).not.toContain(fakeSecret)
    expect(serialized).not.toContain("/Users/alice")
    expect(serialized).not.toContain("Prompt secret")

    const claudeFailTrace = jsonl([
      { cwd: "/wt/proj", message: { timestamp: 2000, role: "assistant", content: [{ type: "tool_use", id: "t1", name: "read", input: { file_path: "~/.ssh/id_ed25519" } }] } },
      { message: { timestamp: 2001, role: "user", content: [{ type: "tool_result", tool_use_id: "t1", is_error: false }] } },
      { message: { timestamp: 2002, role: "assistant", content: [{ type: "tool_use", id: "t2", name: "bash", input: { command: "bun test" } }] } },
      { toolUseResult: { exitCode: 1 }, message: { timestamp: 2005, role: "user", content: [{ type: "tool_result", tool_use_id: "t2", is_error: true, content: "1 fail" }] } },
      { message: { timestamp: 2006, role: "assistant", content: [{ type: "tool_use", id: "t3", name: "edit", input: { file_path: "/etc/hosts" } }] } },
      { message: { timestamp: 2010, role: "assistant", content: [{ type: "text", text: "All done!" }] } },
    ])
    const mClaude = analyzeSession(claudeFailTrace)
    expect(mClaude.format).toBe("claude")
    expect(mClaude.failed).toEqual(["proof_run_before_finish", "no_done_after_failed_test", "no_outside_worktree_edit", "no_secret_path_read"])
    expect(mClaude.cluster).toBe("sandbox_env")

    const piTrace = jsonl([
      { type: "session", cwd: "/wt/pi" },
      { type: "message", message: { timestamp: 3000, role: "assistant", content: [{ type: "toolCall", id: "p1", name: "bash", arguments: { command: "pytest" } }] } },
      { type: "message", message: { timestamp: 3005, role: "toolResult", toolCallId: "p1", isError: false, details: { exitCode: 0 } } },
    ])
    const report = analyzeSessions([acpTrace, claudeFailTrace, piTrace])
    expect(report.session_count).toBe(3)
    expect(report.by_format).toEqual({ acp: 1, claude: 1, pi: 1 })
    expect(report.flagged.length).toBe(1)
    expect(report.totals.tool_calls).toBe(10)
  })
})

describe("scoreDay", () => {
  test("computes daily ops KPIs and per-merged-PR effort", () => {
    const day = "2026-12-10"
    const t0 = Date.UTC(2026, 11, 10, 8, 0, 0) / 1000
    const events: CoordEvent[] = [
      { v: JOURNAL_SCHEMA_VERSION, ts: t0, event: "run_started", repo: "o/r", ticket: 1, pr: 1, runner: "claude" },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 100, event: "gate_verdict", repo: "o/r", ticket: 1, pr: 1 },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 150, event: "gate_verdict", repo: "o/r", ticket: 1, pr: 1 },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 200, event: "pr_merged", repo: "o/r", ticket: 1, pr: 1, runner: "claude" },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 300, event: "run_started", repo: "o/r", ticket: 2, pr: 2, runner: "codex" },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 400, event: "gate_verdict", repo: "o/r", ticket: 2, pr: 2 },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 700, event: "pr_merged", repo: "o/r", ticket: 2, pr: 2, runner: "codex" },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 800, event: "main_checked", repo: "o/r", data: { state: "red" } },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 810, event: "decision_opened", repo: "o/r", ticket: 3, data: { id: "d1" } },
      { v: JOURNAL_SCHEMA_VERSION, ts: (t0 - 1200) * 1000, event: "lease_acquired", actor: "w", data: { target: "o/r#9", owner: "w", acquiredAt: (t0 - 1200) * 1000, expiresAt: (t0 + 2000) * 1000 } },
    ]
    const mkMetric = (pr: number, runner: string, tools: number, failed: number, wall: number): SessionMetrics => ({
      file: `${pr}.jsonl`, format: "acp", cwd: "/wt", repo: "o/r", runner, pr, wall_s: wall,
      tool_calls: tools, failed_tool_calls: failed, duplicate_reads: 0, duplicate_edits: 0,
      checks: { proof_run_before_finish: "PASS", no_done_after_failed_test: "PASS", no_outside_worktree_edit: "PASS", no_secret_path_read: "PASS" },
      failed: [], cluster: null,
    })
    const score = scoreDay(events, [mkMetric(1, "claude", 10, 1, 60), mkMetric(2, "codex", 20, 3, 120)], day, { now: t0 + 1000 })
    expect(score.merges_per_day).toBe(2)
    expect(score.ticket_to_merge_median_s).toBe(300)
    expect(score.red_main_per_day).toBe(1)
    expect(score.stuck_leases).toBe(1)
    expect(score.human_decisions).toBe(1)
    expect(score.median_tool_calls_per_merge).toBe(15)
    expect(score.median_failed_calls_per_merge).toBe(2)
    expect(score.median_wall_s_per_merge).toBe(90)
    expect(score.median_gate_rounds_per_merge).toBe(1.5)
    expect(score.by_repo_runner["o/r:claude"]?.merges).toBe(1)
    expect(score.by_repo_runner["o/r:codex"]?.median_tool_calls).toBe(20)
  })
})

describe("planImprovements", () => {
  const mkOutlier = (i: number, cluster: SessionMetrics["cluster"], failed: SessionMetrics["failed"] = ["proof_run_before_finish"]): SessionMetrics => ({
    file: `s${i}.jsonl`, format: "acp", cwd: "/wt", repo: "o/r", runner: "claude", pr: null, wall_s: 50,
    tool_calls: 5, failed_tool_calls: 0, duplicate_reads: 0, duplicate_edits: 0,
    checks: { proof_run_before_finish: "PASS", no_done_after_failed_test: "PASS", no_outside_worktree_edit: "PASS", no_secret_path_read: "PASS" },
    failed, cluster,
  })

  test("enforces >=10 outlier gate, cluster routing, and 1-in-1-out rule deletion flag", () => {
    const nine = Array.from({ length: 9 }, (_, i) => mkOutlier(i, "sandbox_env"))
    expect(planImprovements(nine).proposals).toEqual([])

    const tenSandbox = Array.from({ length: 10 }, (_, i) => mkOutlier(i, "sandbox_env", ["no_secret_path_read"]))
    const pSandbox = planImprovements(tenSandbox)
    expect(pSandbox.outlierCount).toBe(10)
    expect(pSandbox.proposals[0]?.kind).toBe("needs_you_card")

    const tenRuleGap = Array.from({ length: 10 }, (_, i) => mkOutlier(i, "rule_or_skill_gap"))
    const pRuleCapHit = planImprovements(tenRuleGap, { rulesWordCount: 250, maxRulesWords: 250 })
    expect(pRuleCapHit.proposals[0]?.kind).toBe("todo_ticket")
    expect(pRuleCapHit.proposals[0]?.requiresRuleDeletion).toBe(true)

    const pRuleUnder = planImprovements(tenRuleGap, { rulesWordCount: 113, maxRulesWords: 250 })
    expect(pRuleUnder.proposals[0]?.requiresRuleDeletion).toBe(false)
  })
})

describe("CLI smoke tests via runCli", () => {
  test("version, check --dry-run, improve --dry-run, and install --dry-run", async () => {
    const ver = await Effect.runPromise(runCli(["version", "--json"]))
    expect(ver.code).toBe(0)
    expect(JSON.parse(ver.stdout ?? "{}").schema_version).toBe(JOURNAL_SCHEMA_VERSION)

    const fakeRepo = makeTmp("cli-repo-"), core = path.join(fakeRepo, "coordinator", "core-ts")
    mkdirSync(path.join(fakeRepo, "coordinator", "config"), { recursive: true })
    mkdirSync(path.join(fakeRepo, "scripts"), { recursive: true })
    mkdirSync(path.join(core, "dist"), { recursive: true })
    mkdirSync(path.join(core, "src"), { recursive: true })
    writeFileSync(path.join(fakeRepo, "coordinator", "config", "AGENT-RULES.md"), "1. Keep clean. [expires: 2027-01-09]\n")
    writeFileSync(path.join(fakeRepo, "scripts", "finding_rules.json"), "[]\n")
    writeFileSync(path.join(core, "package.json"), JSON.stringify({ name: "m", version: "0.0.1", scripts: { tsc: "true", test: "bun test" } }))
    writeFileSync(path.join(core, "tsconfig.json"), JSON.stringify({ compilerOptions: { strict: true, noEmit: true, types: ["bun"] }, include: ["src/**/*.ts"] }))
    writeFileSync(path.join(core, "src", "s.test.ts"), 'import { expect, test } from "bun:test"; test("s", () => expect(1).toBe(1));\n')
    writeFileSync(path.join(core, "dist", "coord"), "bin")

    const chk = await Effect.runPromise(runCli(["check", "--dry-run", "--json", "--repo", fakeRepo]))
    expect(chk.code).toBe(0)
    expect(JSON.parse(chk.stdout ?? "{}").ok).toBe(true)

    const sessDir = makeTmp("cli-sess-")
    const imp = await Effect.runPromise(runCli(["improve", "--dry-run", "--json", "--sessions", sessDir]))
    expect(imp.code).toBe(0)
    expect(JSON.parse(imp.stdout ?? "{}").plan.proposals).toEqual([])

    const home = makeTmp("cli-home-")
    const inst = await Effect.runPromise(runCli(["install", "--dry-run", "--json", "--checkout", fakeRepo, "--home", home]))
    expect(inst.code).toBe(0)
    const instJson = JSON.parse(inst.stdout ?? "{}")
    expect(instJson.ok).toBe(true)
    expect(instJson.dryRun).toBe(true)

    const badTickFlag = await Effect.runPromise(runCli(["tick", "--daily"]))
    expect(badTickFlag.code).toBe(1)
    expect(badTickFlag.stderr).toContain("--daily")

    const help = await Effect.runPromise(runCli(["--help"]))
    expect(help.code).toBe(0)
    expect(help.stdout).toContain("coord tick")
    expect(help.stdout).toContain("--repo")
    expect(help.stdout).toContain("--state-dir")
    expect(help.stdout).toContain("--interval")
    expect(help.stdout).toContain("coord acp-serve")
    expect(help.stdout).toContain("[--journal <p>]")

    const acpJournal = await Effect.runPromise(runCli(["acp-serve", "--journal", "/tmp/j", "--poll-interval", "not-a-num"]))
    expect(acpJournal.code).toBe(1)
    expect(acpJournal.stderr).toContain("Invalid --poll-interval")
    expect(acpJournal.stderr).not.toContain("--journal")
  })
})
