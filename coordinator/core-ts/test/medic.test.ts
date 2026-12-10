import { afterEach, describe, expect, test } from "bun:test"
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import {
  collectMedicObservations,
  diagnoseObservation,
  HUMAN_DECISION_FENCE,
  MEDIC_RULES,
  pickHealerModel,
  runMedicCheck,
  runReadOnlyHealer,
  type MedicObservation,
  type ReadOnlyInvokeRequest
} from "../src/medic"
import type { ModelEntry, RouteState } from "../src/route"

const tempDirs: Array<string> = []
const makeTempDir = (): string => {
  const dir = mkdtempSync(path.join(os.tmpdir(), "coord-medic-test-"))
  tempDirs.push(dir)
  return dir
}

afterEach(() => {
  while (tempDirs.length > 0) {
    const dir = tempDirs.pop()
    if (dir) rmSync(dir, { recursive: true, force: true })
  }
})

const obs = (overrides: Partial<MedicObservation> = {}): MedicObservation => ({
  targetId: "ticket:org/repo#1:a1",
  status: "running",
  quietMs: 0,
  ...overrides
})

const makeEntry = (id: string, instanceId: string, model: string, vendor: string): ModelEntry => ({
  id,
  selection: { instanceId, model },
  vendor
})

const makeRouteState = (models: RouteState["models"], limits: RouteState["limits"] = {}, now = 1_000): RouteState => ({
  models,
  limits,
  capacity: {},
  active_counts: {},
  now,
  unknown: [],
  open_runs: {},
  stats: {},
  events_seen: 0
})

describe("HUMAN_DECISION_FENCE & MEDIC_RULES", () => {
  test("HUMAN_DECISION_FENCE covers all 11 protected categories and never auto-heals", () => {
    const expected = [
      "merge_hold",
      "merge_authority",
      "accept_plan",
      "accept_gap",
      "round_cap",
      "gate_split",
      "merge_candidate_red",
      "paid_dependency",
      "credentials_missing",
      "archived_restart",
      "review_exhausted"
    ]
    expect(Array.from(HUMAN_DECISION_FENCE).sort()).toEqual([...expected].sort())
    const nowMs = 1_700_000_000_000
    for (const cat of expected) {
      const d = diagnoseObservation(obs({ status: "waiting", decisionCategory: cat, symptomSinceMs: nowMs }), { nowMs })
      expect(d.matched).toBe(true)
      expect(d.rule?.id).toBe("human_decision_fence")
      expect(d.rule?.holdsForMs).toBe(0)
      expect(d.rule?.heals).toEqual([])
      expect(d.action).toBe("ask_human")
      expect(d.heal).toBe("ask_human")
      expect(d.ask?.target).toBe("decision")
    }
  })

  test("MEDIC_RULES are ordered specific-before-general and match all 9 rules", () => {
    expect(MEDIC_RULES.map((r) => r.id)).toEqual([
      "human_decision_fence",
      "credentials_missing",
      "review_exhausted",
      "provider_quota_or_rate_limit",
      "paused_interrupted_checkpoint",
      "stale_silent_worker",
      "dead_session_process",
      "environment_or_port_conflict",
      "unclassified_failure"
    ])

    const nowMs = 2_000_000_000
    // 2. credentials_missing
    const cred = diagnoseObservation(obs({ status: "failed", failureCode: "401", failureMessage: "Invalid API key" }), { nowMs })
    expect(cred.rule?.id).toBe("credentials_missing")
    expect(cred.action).toBe("ask_human")
    expect(cred.ask?.target).toBe("provider_setup")

    // 3. review_exhausted (without decisionCategory)
    const rev = diagnoseObservation(obs({ status: "failed", failureCode: "round_cap", failureMessage: "gate round cap" }), { nowMs })
    expect(rev.rule?.id).toBe("review_exhausted")
    expect(rev.action).toBe("ask_human")
    expect(rev.ask?.target).toBe("decision")

    // 4. provider_quota_or_rate_limit
    const quota = diagnoseObservation(obs({ status: "failed", failureMessage: "HTTP 429 rate limit exceeded" }), { nowMs })
    expect(quota.rule?.id).toBe("provider_quota_or_rate_limit")
    expect(quota.action).toBe("heal")
    expect(quota.heal).toBe("swap_model")

    // 5. paused_interrupted_checkpoint (both pausedBy=interrupted and paused+hasCheckpoint)
    const paused1 = diagnoseObservation(obs({ status: "ended", pausedBy: "interrupted" }), { nowMs })
    expect(paused1.rule?.id).toBe("paused_interrupted_checkpoint")
    expect(paused1.heal).toBe("resume_checkpoint")
    const paused2 = diagnoseObservation(obs({ status: "paused", hasCheckpoint: true }), { nowMs })
    expect(paused2.rule?.id).toBe("paused_interrupted_checkpoint")
    expect(paused2.heal).toBe("resume_checkpoint")

    // 6. stale_silent_worker (also wins over dead_session_process when both match)
    const stale = diagnoseObservation(obs({ status: "running", quietMs: 650_000, processAlive: false }), { nowMs })
    expect(stale.rule?.id).toBe("stale_silent_worker")
    expect(stale.heal).toBe("pause_checkpoint")

    // 7. dead_session_process
    const dead = diagnoseObservation(obs({ status: "running", quietMs: 10_000, processAlive: false }), { nowMs })
    expect(dead.rule?.id).toBe("dead_session_process")
    expect(dead.heal).toBe("reap_and_relaunch")

    // 8. environment_or_port_conflict
    for (const msg of ["listen EADDRINUSE :::3000", "port 4173 already in use", "visual inspection unavailable", "sandbox error: EROFS"]) {
      const env = diagnoseObservation(obs({ status: "failed", failureMessage: msg }), { nowMs })
      expect(env.rule?.id).toBe("environment_or_port_conflict")
      expect(env.heal).toBe("diagnose_readonly")
    }

    // 9. unclassified_failure & healthy unmatched
    const unk = diagnoseObservation(obs({ status: "failed", failureMessage: "boom" }), { nowMs })
    expect(unk.rule?.id).toBe("unclassified_failure")
    expect(unk.heal).toBe("diagnose_readonly")

    const ok = diagnoseObservation(obs({ status: "running", quietMs: 5_000, processAlive: true }), { nowMs })
    expect(ok.matched).toBe(false)
    expect(ok.action).toBe("none")
    expect(ok.heal).toBeNull()
  })
})

describe("diagnoseObservation soak, triedHeals, and budget", () => {
  test("enforces holdsForMs soak window before healing", () => {
    const nowMs = 1_000_000
    const soaking = diagnoseObservation(
      obs({ status: "failed", failureMessage: "429 Too Many Requests", symptomSinceMs: nowMs - 10_000 }),
      { nowMs }
    )
    expect(soaking.action).toBe("soaking")
    expect(soaking.heal).toBeNull()
    expect(soaking.waitRemainingMs).toBe(20_000)

    const ready = diagnoseObservation(
      obs({ status: "failed", failureMessage: "429 Too Many Requests", symptomSinceMs: nowMs - 30_000 }),
      { nowMs }
    )
    expect(ready.action).toBe("heal")
    expect(ready.heal).toBe("swap_model")
    expect(ready.waitRemainingMs).toBe(0)
  })

  test("walks rule.heals skipping triedHeals and escalates when exhausted", () => {
    const nowMs = 1_000_000
    const quotaObs = obs({ status: "failed", failureMessage: "quota exceeded" })
    expect(diagnoseObservation(quotaObs, { nowMs, triedHeals: ["swap_model"] }).heal).toBe("reap_and_relaunch")

    const exhausted = diagnoseObservation(quotaObs, { nowMs, triedHeals: ["swap_model", "reap_and_relaunch"] })
    expect(exhausted.action).toBe("ask_human")
    expect(exhausted.reason).toBe("heals_exhausted")

    const envObs = obs({ status: "failed", failureMessage: "EADDRINUSE" })
    const envEscalated = diagnoseObservation(envObs, {
      nowMs,
      triedHeals: { [`${envObs.targetId}:environment_or_port_conflict`]: ["diagnose_readonly"] }
    })
    expect(envEscalated.action).toBe("ask_human")
    expect(envEscalated.reason).toBe("rule_escalated_to_human")
  })

  test("enforces per-target heal budget within windowMs", () => {
    const nowMs = 10_000_000
    const targetObs = obs({ targetId: "tk-99", status: "running", quietMs: 700_000 })
    const history = [
      { targetId: "tk-99", ruleId: "other", heal: "swap_model" as const, tsMs: nowMs - 300_000 },
      { targetId: "tk-99", ruleId: "other", heal: "reap_and_relaunch" as const, tsMs: nowMs - 200_000 },
      { targetId: "tk-99", ruleId: "other", heal: "resume_checkpoint" as const, tsMs: nowMs - 100_000 },
      { targetId: "other-target", ruleId: "other", heal: "swap_model" as const, tsMs: nowMs - 50_000 }
    ]
    const overBudget = diagnoseObservation(targetObs, { nowMs, history })
    expect(overBudget.action).toBe("ask_human")
    expect(overBudget.reason).toBe("heal_budget_exhausted")

    const expiredHistory = history.map((h) => ({ ...h, tsMs: nowMs - 4_000_000 }))
    const withinBudget = diagnoseObservation(targetObs, { nowMs, history: expiredHistory })
    expect(withinBudget.action).toBe("heal")
    expect(withinBudget.heal).toBe("pause_checkpoint")
  })
})

describe("pickHealerModel", () => {
  test("filters retired morph & limited providers, prefers small models, and avoids failed provider/vendor", () => {
    const state = makeRouteState(
      {
        build: [
          makeEntry("morph-fast", "morph", "morph/morph-mini", "morph"),
          makeEntry("opus", "claudeAgent", "claude-opus-5-5", "anthropic"),
          makeEntry("haiku", "claudeAgent", "claude-haiku-4-5", "anthropic"),
          makeEntry("mini", "codex", "gpt-5-mini", "openai"),
          makeEntry("carbon", "antigravity", "gemini-4-carbon", "google"),
          makeEntry("sonnet", "claudeAgent", "claude-sonnet-5-5", "anthropic")
        ]
      },
      {
        "antigravity:gemini-4-carbon": { provider: "antigravity:gemini-4-carbon", kind: "rate_limit", until: 1500, since: 900, strikes: 1, reason: "429" }
      },
      1000
    )

    // carbon is limited, morph is retired -> haiku (tier 0) wins
    const p1 = pickHealerModel(state)
    expect(p1?.entry.id).toBe("haiku")
    expect(p1?.avoidedFailedProvider).toBe(false)

    // Avoid failedVendor "anthropic" -> skips haiku/sonnet/opus and picks mini (codex/openai tier 0)
    const p2 = pickHealerModel(state, { failedVendor: "anthropic" })
    expect(p2?.entry.id).toBe("mini")
    expect(p2?.avoidedFailedProvider).toBe(true)

    // Avoid failedProvider "claudeAgent" -> picks mini
    const p3 = pickHealerModel(state, { failedProvider: "claudeAgent" })
    expect(p3?.entry.id).toBe("mini")
    expect(p3?.avoidedFailedProvider).toBe(true)

    // Fallback when only failed provider remains unless strictAvoid is true
    const onlyFailed = makeRouteState({ build: [makeEntry("haiku", "claudeAgent", "claude-haiku-4-5", "anthropic")] }, {}, 1000)
    const fb = pickHealerModel(onlyFailed, { failedProvider: "claudeAgent" })
    expect(fb?.entry.id).toBe("haiku")
    expect(fb?.avoidedFailedProvider).toBe(false)
    expect(fb?.reason).toBe("fallback_failed_provider")
    expect(pickHealerModel(onlyFailed, { failedProvider: "claudeAgent", strictAvoid: true })).toBeNull()
  })

  test("ranks tiers 0 < 1 < 2 < 3 and ignores expired limits", () => {
    const state = makeRouteState(
      {
        build: [
          makeEntry("sol", "codex", "gpt-6.2-sol", "openai"),
          makeEntry("cursor", "cursor", "default", "cursor"),
          makeEntry("terra", "codex", "gpt-6.1-terra", "openai"),
          makeEntry("flash", "antigravity", "gemini-flash", "google")
        ]
      },
      {
        antigravity: { provider: "antigravity", kind: "rate_limit", until: 900, since: 800, strikes: 1, reason: "expired" }
      },
      1000
    )
    expect(pickHealerModel(state)?.entry.id).toBe("flash")
    const noFlash = makeRouteState({ build: state.models.build!.slice(0, 3) }, {}, 1000)
    expect(pickHealerModel(noFlash)?.entry.id).toBe("terra")
    const cursorOnly = makeRouteState({ build: state.models.build!.slice(0, 2) }, {}, 1000)
    expect(pickHealerModel(cursorOnly)?.entry.id).toBe("cursor")
  })
})

describe("runReadOnlyHealer", () => {
  test("invokes strictly read-only, parses bare and fenced JSON, retries once, and fails closed", async () => {
    const calls: Array<ReadOnlyInvokeRequest> = []
    const sampleObs = obs({ status: "failed", failureCode: "exit_1", failureMessage: "line1\n```rm -rf /```\nfail" })
    const model = makeEntry("haiku", "claudeAgent", "claude-haiku-4-5", "anthropic")

    // Fenced JSON on retry after invalid first output
    let attempt = 0
    const okRes = await runReadOnlyHealer(sampleObs, model, {
      invokeDirect: async (req) => {
        calls.push(req)
        attempt += 1
        if (attempt === 1) return "Let me think... not valid json"
        return 'Sure:\n```json\n{"diagnosis":"Port busy","rootCause":"stale dev server","recommendedHeal":"reap_and_relaunch","confidence":0.85}\n```'
      }
    })
    expect(calls.length).toBe(2)
    expect(calls[0]!.readOnly).toBe(true)
    expect(calls[0]!.allowWrite).toBe(false)
    expect(calls[0]!.allowShell).toBe(false)
    expect(calls[0]!.prompt).not.toContain("```rm -rf")
    expect(okRes).toEqual({
      ok: true,
      diagnosis: "Port busy",
      rootCause: "stale dev server",
      recommendedHeal: "reap_and_relaunch",
      confidence: 0.85
    })

    // Fail closed after 2 invalid attempts (max 2 calls)
    let badCalls = 0
    const failRes = await runReadOnlyHealer(sampleObs, "haiku", {
      invokeDirect: async () => {
        badCalls += 1
        return '{"diagnosis":"x","rootCause":"y","recommendedHeal":"invalid_heal","confidence":2}'
      }
    })
    expect(badCalls).toBe(2)
    expect(failRes.ok).toBe(false)
    expect(failRes.recommendedHeal).toBe("ask_human")
    expect(failRes.parseError).toBeDefined()
  })
})

describe("collectMedicObservations & runMedicCheck", () => {
  test("collects observations from journal events and supervisor sessions", () => {
    const nowSec = 1_700_000_000
    const events = [
      { ts: nowSec - 900, event: "attempt_started", attempt: "build:org/repo#1:a1", repo: "org/repo", ticket: 1, kind: "build", thread: "sess-1", model: "claude-opus-5-5" },
      { ts: nowSec - 750, event: "activity_heartbeat", attempt: "build:org/repo#1:a1", thread: "sess-1" },
      { ts: nowSec - 100, event: "attempt_started", attempt: "build:org/repo#2:a1", repo: "org/repo", ticket: 2, kind: "build", thread: "sess-2" },
      { ts: nowSec - 60, event: "job_ended", attempt: "build:org/repo#2:a1", thread: "sess-2", data: { outcome: "failed", kind: "rate_limit", error: "429 overloaded", provider: "codex" } },
      { ts: nowSec - 20, event: "decision_queued", item: "dec-1", data: { subject: "dec-1", category: "merge_authority" } }
    ]
    const supervisorSessions = {
      sessions: {
        "sess-1": { session_id: "sess-1", pid: 44444, runner: "claude", attempt: "build:org/repo#1:a1", started_at: nowSec - 900 },
        "sess-orphan": { session_id: "sess-orphan", pid: 55555, runner: "codex", attempt: "fix:org/repo#3:a1", started_at: nowSec - 120 }
      }
    }
    const collected = collectMedicObservations({
      events,
      supervisorSessions,
      nowMs: nowSec * 1000,
      isPidAlive: (pid) => pid === 44444
    })

    const decObs = collected.find((o) => o.targetId === "dec-1")
    expect(decObs?.decisionCategory).toBe("merge_authority")

    const staleObs = collected.find((o) => o.targetId === "build:org/repo#1:a1")
    expect(staleObs?.status).toBe("running")
    expect(staleObs?.quietMs).toBe(750_000)
    expect(staleObs?.processAlive).toBe(true)

    const quotaObs = collected.find((o) => o.targetId === "build:org/repo#2:a1")
    expect(quotaObs?.status).toBe("failed")
    expect(quotaObs?.provider).toBe("codex")

    const deadObs = collected.find((o) => o.targetId === "fix:org/repo#3:a1")
    expect(deadObs?.processAlive).toBe(false)
  })

  test("excludes merged/closed PR runs, closed ticket runs, and stale runs beyond lookbackMs", () => {
    const nowSec = 1_700_000_000
    const events = [
      { ts: nowSec - 100, event: "attempt_started", attempt: "pr-merged", repo: "org/repo", pr: 10, kind: "fix" },
      { ts: nowSec - 90, event: "job_ended", attempt: "pr-merged", repo: "org/repo", pr: 10, data: { outcome: "failed", error: "boom" } },
      { ts: nowSec - 80, event: "merged", repo: "org/repo", pr: 10, head: "abcdef1" },
      { ts: nowSec - 100, event: "attempt_started", attempt: "pr-closed", repo: "org/repo", pr: 11, kind: "gate" },
      { ts: nowSec - 90, event: "job_ended", attempt: "pr-closed", repo: "org/repo", pr: 11, data: { outcome: "failed", error: "boom" } },
      { ts: nowSec - 80, event: "pr_closed", repo: "org/repo", pr: 11 },
      { ts: nowSec - 100, event: "attempt_started", attempt: "tk-closed", repo: "org/repo", ticket: 12, kind: "build" },
      { ts: nowSec - 90, event: "job_ended", attempt: "tk-closed", repo: "org/repo", ticket: 12, data: { outcome: "failed", error: "boom" } },
      { ts: nowSec - 80, event: "ticket_closed", repo: "org/repo", ticket: 12 },
      { ts: nowSec - 100_000, event: "attempt_started", attempt: "stale-ended", repo: "org/repo", ticket: 13, kind: "build" },
      { ts: nowSec - 99_000, event: "job_ended", attempt: "stale-ended", repo: "org/repo", ticket: 13, data: { outcome: "failed", error: "old fail" } },
      { ts: nowSec - 100_000, event: "attempt_started", attempt: "stale-orphan", repo: "org/repo", ticket: 14, kind: "build" },
      { ts: nowSec - 100_000, event: "attempt_started", attempt: "live-old-sup", repo: "org/repo", ticket: 15, kind: "build", thread: "sess-live" },
      { ts: nowSec - 200, event: "attempt_started", attempt: "recent-fail", repo: "org/repo", ticket: 16, kind: "build" },
      { ts: nowSec - 150, event: "job_ended", attempt: "recent-fail", repo: "org/repo", ticket: 16, data: { outcome: "failed", error: "recent fail" } }
    ]
    const collected = collectMedicObservations({
      events,
      supervisorSessions: { sessions: { "sess-live": { session_id: "sess-live", pid: 77777, attempt: "live-old-sup", started_at: nowSec - 100_000 } } },
      nowMs: nowSec * 1000,
      lookbackMs: 86_400_000,
      isPidAlive: () => true
    })
    expect(collected.map((o) => o.targetId).sort()).toEqual(["live-old-sup", "recent-fail"])
  })

  test("runMedicCheck dryRun writes nothing and non-dryRun appends ledger and tracks history", async () => {
    const dir = makeTempDir()
    const journalPath = path.join(dir, "journal.jsonl")
    const stateDir = path.join(dir, "state-missing")
    const nowSec = 1_700_000_000

    writeFileSync(
      journalPath,
      [
        JSON.stringify({ ts: nowSec - 10, event: "decision_queued", data: { subject: "hold-1", category: "merge_hold" } }),
        "{malformed json line",
        JSON.stringify({ ts: nowSec - 200, event: "attempt_started", attempt: "att-fail", repo: "org/repo", ticket: 7, kind: "build" }),
        JSON.stringify({ ts: nowSec - 150, event: "job_ended", attempt: "att-fail", data: { outcome: "failed", error: "unexpected segfault" } }),
        JSON.stringify({ ts: nowSec - 10, event: "attempt_started", attempt: "att-soak", repo: "org/repo", ticket: 8, kind: "build" }),
        JSON.stringify({ ts: nowSec - 5, event: "job_ended", attempt: "att-soak", data: { outcome: "failed", error: "429 rate limit" } })
      ].join("\n") + "\n",
      "utf8"
    )

    // dryRun=true MUST NOT create stateDir or medic-ledger.jsonl
    const dryRes = await runMedicCheck({ journalPath, stateDir, dryRun: true, now: nowSec * 1000 })
    expect(dryRes.checked).toBe(3)
    expect(dryRes.asks).toBe(1)
    expect(dryRes.heals).toBe(1)
    expect(dryRes.soaking).toBe(1)
    expect(existsSync(stateDir)).toBe(false)

    // Real run writes medic-ledger.jsonl and runs invokeDirect for diagnose_readonly
    mkdirSync(stateDir, { recursive: true })
    let invokeCount = 0
    const liveRes = await runMedicCheck({
      journalPath,
      stateDir,
      dryRun: false,
      now: nowSec * 1000,
      invokeDirect: async () => {
        invokeCount += 1
        return JSON.stringify({ diagnosis: "OOM", rootCause: "heap", recommendedHeal: "ask_human", confidence: 0.9 })
      }
    })
    expect(invokeCount).toBe(1)
    expect(liveRes.diagnoses.find((d) => d.targetId === "att-fail")?.readonlyDiagnosis?.ok).toBe(true)

    const ledgerPath = path.join(stateDir, "medic-ledger.jsonl")
    expect(existsSync(ledgerPath)).toBe(true)
    const ledgerLines = readFileSync(ledgerPath, "utf8").trim().split("\n")
    expect(ledgerLines.length).toBe(2)

    // Second run sees att-fail already tried diagnose_readonly -> escalates to ask_human
    const secondRes = await runMedicCheck({ journalPath, stateDir, dryRun: true, now: (nowSec + 1) * 1000 })
    const attFail2 = secondRes.diagnoses.find((d) => d.targetId === "att-fail")
    expect(attFail2?.action).toBe("ask_human")
    expect(attFail2?.reason).toBe("heals_exhausted")
  })
})
