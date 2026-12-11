import { afterEach, describe, expect, test } from "bun:test"
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import { Effect } from "effect"
import {
  collectGhPrOutcomes,
  collectGitReverts,
  diffTickDecisions,
  type GitRevertRef,
  parseGhPrOutcomes,
  parseSinceWindowMs,
  planSelfHeal,
  type PrOutcome,
  scoreWindow,
} from "../src/improve"
import { type CoordEvent, execCmd, JOURNAL_SCHEMA_VERSION } from "../src/state"

const temps: string[] = []
const makeTmp = (prefix: string) => {
  const d = mkdtempSync(path.join(os.tmpdir(), prefix))
  temps.push(d)
  return d
}
afterEach(() => {
  while (temps.length > 0) rmSync(temps.pop()!, { recursive: true, force: true })
})

describe("parseSinceWindowMs", () => {
  test("parses Nd, Nh, Nm and rejects invalid windows", () => {
    const now = Date.UTC(2026, 11, 10, 12, 0, 0)
    expect(parseSinceWindowMs("14d", now)).toBe(now - 14 * 86_400_000)
    expect(parseSinceWindowMs("60d", now)).toBe(now - 60 * 86_400_000)
    expect(parseSinceWindowMs("24h", now)).toBe(now - 24 * 3_600_000)
    expect(parseSinceWindowMs("30m", now)).toBe(now - 30 * 60_000)
    for (const bad of ["", "0d", "-5d", "14w", "abc"]) {
      expect(() => parseSinceWindowMs(bad, now)).toThrow()
    }
  })
})

describe("scoreWindow", () => {
  test("computes escaped defects, gate calibration with declared-partial separation, zero-touch, effort, stuck leases, and invariants", () => {
    const now = Date.UTC(2026, 11, 10, 12, 0, 0)
    const t0 = now - 3_600_000
    const events: CoordEvent[] = [
      // Out-of-window merge (20d ago) should be ignored by 14d window
      { v: JOURNAL_SCHEMA_VERSION, ts: now - 20 * 86_400_000, event: "pr_merged", repo: "o/r", ticket: 99, pr: 99 },
      // Ticket 1 -> PR 1: PASS + merged (zero-touch, 1 attempt, 120s wall)
      { v: JOURNAL_SCHEMA_VERSION, ts: t0, event: "lease_acquired", repo: "o/r", ticket: 1, actor: "w", data: { target: "o/r#1", owner: "w", acquiredAt: t0, expiresAt: t0 + 300_000 } },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0, event: "run_started", repo: "o/r", ticket: 1, kind: "build", runner: "claude" },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 60_000, event: "run_started", repo: "o/r", ticket: 1, pr: 1, kind: "gate", runner: "codex" },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 90_000, event: "gate_verdict", repo: "o/r", ticket: 1, pr: 1, model: "gpt-5.4", data: { verdict: "FAIL" } },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 100_000, event: "gate_verdict", repo: "o/r", ticket: 1, pr: 1, model: "gpt-5.4", data: { verdict: "PASS" } },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 120_000, event: "pr_merged", repo: "o/r", ticket: 1, pr: 1, runner: "claude" },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 120_000, event: "lease_released", repo: "o/r", ticket: 1, data: { target: "o/r#1", owner: "w" } },
      // Ticket 2 -> PR 2: PASS + merged_declared_partial (has decision -> NOT zero-touch; 3 attempts, 360s wall)
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 200_000, event: "run_started", repo: "o/r2", ticket: 2, kind: "build" },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 250_000, event: "run_started", repo: "o/r2", ticket: 2, kind: "build" },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 300_000, event: "run_started", repo: "o/r2", ticket: 2, kind: "build" },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 320_000, event: "decision_opened", repo: "o/r2", ticket: 2, data: { id: "d-2" } },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 500_000, event: "gate_verdict", repo: "o/r2", ticket: 2, pr: 2, model: "gemini-3", data: { verdict: "PASS" } },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 560_000, event: "pr_merged", repo: "o/r2", ticket: 2, pr: 2 },
      // PR 3: PASS + merged_undeclared_partial -> judge_looser
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 600_000, event: "gate_verdict", repo: "o/r", pr: 3, model: "gpt-5.4", data: { verdict: "PASS" } },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 610_000, event: "pr_merged", repo: "o/r", pr: 3, ticket: 3 },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 600_000, event: "run_started", repo: "o/r", ticket: 3, kind: "build" },
      // PR 4: FAIL + merged -> judge_stricter
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 700_000, event: "gate_verdict", repo: "o/r", pr: 4, model: "gemini-3", data: { verdict: "FAIL" } },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 710_000, event: "pr_merged", repo: "o/r", pr: 4, ticket: 4 },
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 700_000, event: "run_started", repo: "o/r", ticket: 4, kind: "build" },
      // PR 5: PASS + closed -> judge_looser
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 800_000, event: "gate_verdict", repo: "o/r", pr: 5, model: "gpt-5.4", data: { verdict: "PASS" } },
      // PR 6: FAIL + closed -> agree
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 900_000, event: "gate_verdict", repo: "o/r2", pr: 6, model: "gemini-3", data: { verdict: "FAIL" } },
      // Escaped defect in journal + stuck lease (>15m active) + invariant violation (lease_ttl_exceeded)
      { v: JOURNAL_SCHEMA_VERSION, ts: t0 + 1_000_000, event: "pr_reverted", repo: "o/r", pr: 1, head: "abc111" },
      { v: JOURNAL_SCHEMA_VERSION, ts: now - 1_200_000, event: "lease_acquired", repo: "o/r", ticket: 10, actor: "w", data: { target: "o/r#10", owner: "w", acquiredAt: now - 1_200_000, expiresAt: now + 600_000 } },
    ]
    const prOutcomes: PrOutcome[] = [
      { repo: "o/r2", pr: 2, outcome: "merged_declared_partial" },
      { repo: "o/r", pr: 3, outcome: "merged_undeclared_partial" },
      { repo: "o/r", pr: 5, outcome: "closed", closedAt: t0 + 850_000 },
      { repo: "o/r2", pr: 6, outcome: "closed", closedAt: t0 + 950_000 },
    ]
    const gitReverts: GitRevertRef[] = [
      // Duplicate of journal pr_reverted for o/r#1 -> deduped
      { repo: "o/r", pr: 1, head: "rev111", ts: t0 + 1_100_000, kind: "revert", ref: "rev111" },
      // Distinct caused-by commit in window
      { repo: "o/r2", pr: 8, head: "fix888", ts: t0 + 1_200_000, kind: "caused_by", ref: "fix888" },
      // Out-of-window git revert -> ignored
      { repo: "o/r", pr: 77, head: "old77", ts: now - 20 * 86_400_000, kind: "revert", ref: "old77" },
    ]

    const score = scoreWindow(events, { since: "14d", nowMs: now, prOutcomes, gitReverts })
    expect(score.escaped_defects.count).toBe(2)
    expect(score.gate_calibration.declared_partial).toBe(1)
    expect(score.gate_calibration.labeled).toBe(5)
    expect(score.gate_calibration.agree).toBe(2) // PR 1 + PR 6
    expect(score.gate_calibration.judge_stricter).toBe(1) // PR 4
    expect(score.gate_calibration.judge_looser).toBe(2) // PR 3 + PR 5
    expect(score.gate_calibration.verified).toBe(false)
    expect(score.gate_calibration.status).toBe("UNVERIFIED")
    expect(score.gate_calibration.disagreements).toHaveLength(3)
    expect(score.gate_calibration.by_model["gpt-5.4"]).toEqual({ labeled: 3, agree: 1, judge_stricter: 0, judge_looser: 2, declared_partial: 0 })
    expect(score.gate_calibration.by_model["gemini-3"]).toEqual({ labeled: 2, agree: 1, judge_stricter: 1, judge_looser: 0, declared_partial: 1 })
    expect(score.gate_calibration.by_repo["o/r"]).toEqual({ labeled: 4, agree: 1, judge_stricter: 1, judge_looser: 2, declared_partial: 0 })
    expect(score.gate_calibration.by_repo["o/r2"]).toEqual({ labeled: 1, agree: 1, judge_stricter: 0, judge_looser: 0, declared_partial: 1 })
    expect(score.zero_touch).toEqual({ zero_touch_merges: 3, admitted_tickets: 5, rate: 0.6 })
    expect(score.effort.median_attempts_per_merge).toBe(1)
    expect(score.effort.median_wall_s_per_merge).toBe(65) // sorted [10, 10, 120, 360] -> (10+120)/2
    expect(score.stuck_leases).toBe(1)
    expect(score.invariant_violations).toBeGreaterThanOrEqual(1)
  })

  test("marks gate_calibration VERIFIED at >= 20 labeled PRs and supports day window", () => {
    const day = "2026-12-10"
    const sod = Date.UTC(2026, 11, 10, 0, 0, 0)
    const events: CoordEvent[] = Array.from({ length: 20 }, (_, i) => {
      const pr = i + 1
      return [
        { v: JOURNAL_SCHEMA_VERSION, ts: sod + pr * 1000, event: "gate_verdict", repo: "o/r", pr, model: "gpt-5.4", data: { verdict: "PASS" } },
        { v: JOURNAL_SCHEMA_VERSION, ts: sod + pr * 1000 + 500, event: "pr_merged", repo: "o/r", pr, ticket: pr },
      ]
    }).flat()
    // Event at exact eod should be excluded by [sod, eod)
    events.push({ v: JOURNAL_SCHEMA_VERSION, ts: sod + 86_400_000, event: "pr_reverted", repo: "o/r", pr: 1 })

    const sc = scoreWindow(events, { day })
    expect(sc.since).toBe(day)
    expect(sc.gate_calibration.labeled).toBe(20)
    expect(sc.gate_calibration.verified).toBe(true)
    expect(sc.gate_calibration.status).toBe("VERIFIED")
    expect(sc.escaped_defects.count).toBe(0)
    expect(() => scoreWindow([], { day: "12/10/2026" })).toThrow()
  })
})

describe("planSelfHeal", () => {
  test("deduplicates against openTickets and 24h journal events, caps 1 per run and 3 per 24h", () => {
    const now = Date.UTC(2026, 11, 10, 12, 0, 0)
    const violations = [
      { key: "v_open", detail: "already open" },
      { key: "v_recent", detail: "opened 2h ago" },
      { key: "v_new_1", detail: "first new" },
      { key: "v_new_2", detail: "second new" },
    ]
    const events: CoordEvent[] = [
      { v: JOURNAL_SCHEMA_VERSION, ts: now - 2 * 3_600_000, event: "selfheal_ticket_opened", data: { key: "v_recent", title: "[self-heal] v_recent" } },
      { v: JOURNAL_SCHEMA_VERSION, ts: now - 30 * 3_600_000, event: "selfheal_ticket_opened", data: { key: "v_new_1", title: "[self-heal] v_new_1" } },
    ]
    const res = planSelfHeal(events, violations, {
      nowMs: now,
      openTickets: [{ title: "[self-heal] v_open", labels: ["self-originated"] }],
    })
    expect(res.openedToday).toBe(1)
    expect(res.skippedDuplicates).toBe(2)
    expect(res.proposals).toHaveLength(1)
    expect(res.proposals[0]?.key).toBe("v_new_1")
    expect(res.cappedReason).toBe("max_1_per_run")

    const threeToday: CoordEvent[] = [1, 2, 3].map((i) => ({
      v: JOURNAL_SCHEMA_VERSION, ts: now - i * 3_600_000, event: "selfheal_ticket_opened", data: { key: `old_${i}` },
    }))
    const cappedDay = planSelfHeal(threeToday, [{ key: "v_new_1", detail: "blocked by daily cap" }], { nowMs: now })
    expect(cappedDay.openedToday).toBe(3)
    expect(cappedDay.proposals).toEqual([])
    expect(cappedDay.cappedReason).toBe("daily_cap_reached")
  })
})

describe("collectGitReverts", () => {
  test("collects revert and caused-by commits in a git repo and returns [] outside a git repo", async () => {
    const nonGit = makeTmp("non-git-")
    expect(await collectGitReverts(nonGit, "2026-01-01T00:00:00Z", "o/r")).toEqual([])

    const repoDir = makeTmp("git-rev-")
    await execCmd(["git", "-C", repoDir, "init"])
    await execCmd(["git", "-C", repoDir, "config", "user.email", "t@example.com"])
    await execCmd(["git", "-C", repoDir, "config", "user.name", "Tester"])
    writeFileSync(path.join(repoDir, "a.txt"), "1\n")
    await execCmd(["git", "-C", repoDir, "add", "a.txt"])
    await execCmd(["git", "-C", repoDir, "commit", "-m", "init (#10)"])
    writeFileSync(path.join(repoDir, "a.txt"), "2\n")
    await execCmd(["git", "-C", repoDir, "commit", "-am", 'Revert "bad change" (#12)'])
    writeFileSync(path.join(repoDir, "a.txt"), "3\n")
    await execCmd(["git", "-C", repoDir, "commit", "-am", "fix: follow-up (#14)\n\ncaused-by: #12"])
    writeFileSync(path.join(repoDir, "a.txt"), "4\n")
    await execCmd(["git", "-C", repoDir, "commit", "-am", "chore: polish collectGitReverts caused-by matcher (#15)"])

    const refs = await collectGitReverts(repoDir, "2020-01-01T00:00:00Z", "o/r")
    expect(refs).toHaveLength(2)
    expect(refs.find((r) => r.pr === 12)?.kind).toBe("revert")
    expect(refs.find((r) => r.pr === 14)?.kind).toBe("caused_by")
    expect(refs.some((r) => r.pr === 15)).toBe(false)
    expect(refs.every((r) => r.repo === "o/r" && r.head === r.ref && r.ts > 0)).toBe(true)
  })

  test("parseGhPrOutcomes and collectGhPrOutcomes classify merged, declared-partial, and closed PRs", async () => {
    const raw = JSON.stringify([
      { number: 1, state: "MERGED", mergedAt: "2026-12-10T10:00:00Z", title: "Normal", body: "" },
      { number: 2, state: "MERGED", mergedAt: "2026-12-10T11:00:00Z", title: "Docs", body: "Partial: yes" },
      { number: 3, state: "CLOSED", closedAt: "2026-12-10T12:00:00Z", title: "Aborted", body: "" },
      { number: 4, state: "MERGED", mergedAt: "2026-11-01T00:00:00Z", title: "Too old", body: "" },
    ])
    const parsed = parseGhPrOutcomes(raw, "o/r", Date.parse("2026-12-01T00:00:00Z"))
    expect(parsed.map((p) => [p.pr, p.outcome])).toEqual([
      [1, "merged"],
      [2, "merged_declared_partial"],
      [3, "closed"],
    ])
    const fetched = await collectGhPrOutcomes("o/r", 0, async () => ({ code: 0, stdout: raw, stderr: "" }))
    expect(fetched).toHaveLength(4)
  })
})

describe("diffTickDecisions", () => {
  test("reports identical ticks and surfaces diffs on changed actions or tick count", () => {
    const identical = diffTickDecisions(
      [{ ts: 1000, actions: [{ kind: "admit_build", target: "o/r#1" }, { kind: "expire_lease", target: "o/r#2" }] }],
      [{ ts: 1000, actions: [{ kind: "expire_lease", target: "o/r#2" }, { kind: "admit_build", target: "o/r#1" }] }],
    )
    expect(identical).toEqual({ totalTicks: 1, identicalTicks: 1, diffCount: 0, diffs: [] })

    const diverged = diffTickDecisions(
      [{ ts: 1000, actions: [{ kind: "admit_build", target: "o/r#1" }] }, { ts: 2000, actions: [] }],
      [{ ts: 1000, actions: [{ kind: "open_decision", target: "o/r#1", detail: "max_attempts_reached" }] }],
    )
    expect(diverged.totalTicks).toBe(2)
    expect(diverged.identicalTicks).toBe(0)
    expect(diverged.diffCount).toBe(2)
    expect(diverged.diffs[0]?.ts).toBe(1000)
  })
})

describe("CLI smoke tests via runCli", () => {
  test("known subcommands show usage with --help and -h", async () => {
    const { runCli } = await import("../src/cli")
    const commands = ["tick", "score", "status", "check", "improve", "watchdog", "replay", "probe", "init", "install", "acp-serve", "version", "ui-evidence"]
    for (const command of commands) {
      for (const flag of ["--help", "-h"]) {
        const help = await Effect.runPromise(runCli([command, flag]))
        expect(help.code).toBe(0)
        expect(help.stdout).toContain("Usage:")
        expect(help.stdout).toContain(`  coord ${command} `)
        if (command === "score") expect(help.stdout).toMatch(/^  coord score .*\[--gh\]/m)
      }
    }
    const unknown = await Effect.runPromise(runCli(["nonexistent", "--help"]))
    expect(unknown.code).toBe(1)
    expect(unknown.stderr).toContain("unknown command")
  })

  test("coord score --json --help prints usage", async () => {
    const { runCli } = await import("../src/cli")
    const help = await Effect.runPromise(runCli(["score", "--json", "--help"]))
    expect(help.code).toBe(0)
    expect(help.stdout).toMatch(/^  coord score .*\[--json\]/m)
  })

  test("version, check --dry-run, score, improve --dry-run, and install --dry-run", async () => {
    const { runCli } = await import("../src/cli")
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

    const jDir = makeTmp("cli-journal-")
    const sc = await Effect.runPromise(runCli(["score", "--since", "14d", "--journal", jDir, "--json"]))
    expect(sc.code).toBe(0)
    expect(JSON.parse(sc.stdout ?? "{}").since).toBe("14d")

    const imp = await Effect.runPromise(runCli(["improve", "--dry-run", "--json", "--journal", jDir]))
    expect(imp.code).toBe(0)
    const impJson = JSON.parse(imp.stdout ?? "{}")
    expect(impJson.score.since).toBe("14d")
    expect(impJson.plan.proposals).toEqual([])

    const home = makeTmp("cli-home-"), cfgDir = makeTmp("cli-cfg-")
    const initCli = await Effect.runPromise(runCli(["init", "--dir", cfgDir, "--repo", "octo/demo", "--json"]))
    expect(initCli.code).toBe(0)
    expect(JSON.parse(initCli.stdout ?? "{}").created).toHaveLength(3)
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

  test("v1 merged + gate_verdict calibration and backfill-safe zero_touch rate <= 1", () => {
    const now = Date.UTC(2026, 11, 10, 12, 0, 0)
    const v1Events: CoordEvent[] = [
      { v: 1, ts: now - 5_000_000, event: "attempt_started", repo: "o/r", ticket: 1, kind: "build" },
      { v: 1, ts: now - 4_000_000, event: "gate_verdict", repo: "o/r", ticket: 1, pr: 11, model: "claude-opus", data: { verdict: "PASS" } },
      { v: 1, ts: now - 3_000_000, event: "merged", actor: "merge_watch", repo: "o/r", ticket: 1, pr: 11 },
      { v: 1, ts: now - 2_000_000, event: "merged", actor: "backfill", repo: "o/r", pr: 12 },
    ]
    const sc = scoreWindow(v1Events, { since: "14d", nowMs: now })
    expect(sc.gate_calibration.labeled).toBe(1)
    expect(sc.gate_calibration.agree).toBe(1)
    expect(sc.zero_touch.zero_touch_merges).toBe(1)
    expect(sc.zero_touch.admitted_tickets).toBe(1)
    expect(sc.zero_touch.rate).toBe(1)
    expect(sc.effort.median_attempts_per_merge).toBe(1)
  })
})
