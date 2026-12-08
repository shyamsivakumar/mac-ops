import { describe, expect, test } from "bun:test"
import { readFileSync } from "node:fs"
import path from "node:path"
import { Effect } from "effect"
import * as claims from "../src/claims"
import * as fix from "../src/fix"
import * as journalViews from "../src/journal_views"
import * as route from "../src/route"

const coreTsRoot = path.resolve(import.meta.dir, "..")
const repoRoot = path.resolve(coreTsRoot, "../..")

const REPO = "shyamsivakumar/alpha-agent"
const REPO_B = "shyamsivakumar/mac-ops"
const HEAD_1 = "1".repeat(40)
const HEAD_2 = "2".repeat(40)
const HEAD_3 = "3".repeat(40)
const HEAD_4 = "4".repeat(40)

const PY_BRIDGE = `
import dataclasses, json, math, sys
from collections.abc import Mapping
from coordinator.v2 import claims, fix, journal, route

def norm(obj):
    if isinstance(obj, float):
        if math.isinf(obj):
            return "__INF__" if obj > 0 else "__NINF__"
        return obj
    if isinstance(obj, journal.Event):
        return norm(obj.to_dict() | {"source": obj.source})
    if dataclasses.is_dataclass(obj):
        return norm(dataclasses.asdict(obj))
    if isinstance(obj, tuple) and hasattr(obj, "_asdict"):
        return norm(obj._asdict())
    if isinstance(obj, (tuple, list)):
        return [norm(x) for x in obj]
    if isinstance(obj, Mapping):
        out = {}
        for k, v in obj.items():
            sk = f"{k[0]}#{k[1]}" if isinstance(k, tuple) and len(k) == 2 else (
                json.dumps(list(k), separators=(",", ":")) if isinstance(k, tuple) else str(k)
            )
            out[sk] = norm(v)
        return out
    return obj

def serialize_jstate(st):
    return {
        "open_prs": norm(st.open_prs),
        "merged_prs": norm(st.merged_prs),
        "closed_prs": norm(st.closed_prs),
        "tickets": norm(st.tickets),
        "runs": norm(st.runs),
        "claims": norm(st.claims),
        "stale_claims": norm(st.stale_claims),
        "decisions": norm(st.decisions),
        "findings": norm(st.findings),
        "unknown": norm(st.unknown),
        "unreadable": st.unreadable,
        "views": {
            "active_runs": norm(st.active_runs),
            "queued_items": norm(st.queued_items),
            "pending_decisions": norm(st.pending_decisions),
            "prs_at_gate": norm(st.prs_at_gate),
            "round_cap_prs": norm(st.round_cap_prs),
            "stalled_tickets": norm(st.stalled_tickets),
        },
    }

payload = json.loads(sys.stdin.read())
mode = payload["mode"]

if mode == "journal_parse":
    st = journal.parse(
        payload["lines"],
        source=payload.get("source"),
        since=payload.get("since"),
        until=payload.get("until"),
    )
    out = {"events": norm(list(st)), "unknown": norm(st.unknown), "unreadable": st.unreadable}

elif mode == "journal_state":
    st = journal.state(
        payload["events"],
        now=payload.get("now"),
        stall_minutes=payload.get("stall_minutes", 120.0),
    )
    out = serialize_jstate(st)

elif mode == "journal_record_merge":
    ev = journal.record_merge(
        payload["events"],
        payload["repo"],
        payload["pr"],
        payload["head"],
        ticket=payload.get("ticket"),
        base=payload.get("base"),
        landed_base=payload.get("landed_base"),
        actor=payload.get("actor", "land"),
        ts=payload.get("ts", 0.0),
        partial=bool(payload.get("partial", False)),
        outside_lane=bool(payload.get("outside_lane", False)),
    )
    out = {"result": norm(ev.to_dict() | {"source": ev.source}) if ev is not None else None}

elif mode == "journal_reconcile":
    st = journal.state(payload["events"], now=payload.get("now"))
    cur_raw = payload["current"]
    def split_keys(d):
        if not d: return {}
        res = {}
        for k, v in d.items():
            repo, num = k.rsplit("#", 1)
            res[(repo, int(num))] = v
        return res
    cur = {
        "open_prs": split_keys(cur_raw.get("open_prs")),
        "open_issues": split_keys(cur_raw.get("open_issues")),
        "unsettled_threads": cur_raw.get("unsettled_threads") or {},
    }
    out = serialize_jstate(journal.reconcile(st, cur))

elif mode == "claims_reduce":
    st = claims.reduce(payload["events"], now=payload.get("now"))
    out = norm(st)

elif mode == "claims_expire":
    st = claims.reduce(payload["events"], now=payload.get("now"))
    out = norm(claims.expire(st, payload["expire_now"]))

elif mode == "claims_release_events":
    st = claims.reduce(payload["events"], now=payload.get("now"))
    out = {"result": norm(claims.release_events(st))}

elif mode == "claims_conflicts":
    st = claims.reduce(payload["events"], now=payload.get("now"))
    out = {"result": norm(claims.conflicts(st, payload["request"], now=payload.get("check_now")))}

elif mode == "claims_admit":
    st = claims.reduce(payload["events"], now=payload.get("now"))
    out = norm(claims.admit(st, payload["requests"], now=payload.get("admit_now")))

elif mode == "claims_helpers":
    st = claims.reduce(payload.get("events", []), now=payload.get("now"))
    out = {
        "scope_paths": norm(claims.scope_paths(payload["files"], allow_root=bool(payload.get("allow_root", False)))),
        "overlap": claims.overlap(payload["overlap_a"], payload["overlap_b"]),
        "matches": claims.matches(payload["match_path"], payload["match_scope"]),
        "owner_pr": claims.owner_pr(payload["owner"], payload["repo"]),
        "lease_seconds": claims.lease_seconds(st, payload.get("task_type")),
    }

elif mode == "route_fold":
    st = route.fold(
        payload["events"],
        models=payload.get("models"),
        now=payload.get("now"),
        blocked=payload.get("blocked"),
        active_counts=payload.get("active_counts"),
    )
    out = {
        "limits": norm(st.limits),
        "capacity": norm(st.capacity),
        "active_counts": norm(st.active_counts),
        "now": norm(st.now),
        "unknown": norm(st.unknown),
        "open_runs": norm(st.open_runs),
        "stats": norm(st.stats),
        "events_seen": st.events_seen,
    }

elif mode == "route_pick":
    state_arg = payload["state"]
    dec = route.pick(state_arg, payload["task"])
    out = norm(dec)

elif mode == "route_helpers":
    out = {
        "identity": route.identity(payload["selection"]),
        "is_retired_morph": route.is_retired_morph(payload["morph_val"]),
        "vendor_of": route.vendor_of(payload["vendor_arg"]),
        "observe_event": norm(route.observe_event(
            payload["selection"],
            demand=payload.get("demand", 1),
            success=payload.get("success", True),
            ts=payload.get("ts"),
        )),
        "learn_refusal": norm(route.learn_refusal(
            payload["selection"],
            payload["failure"],
            now=payload["now"],
            prev_strikes=payload.get("prev_strikes", 0),
        )),
    }

elif mode == "fix_decide":
    state_in = payload["state"]
    if isinstance(state_in, dict) and "prs" in state_in and isinstance(state_in["prs"], dict):
        prs_mapped = {}
        for k, v in state_in["prs"].items():
            repo_p, num_p = k.rsplit("#", 1)
            prs_mapped[(repo_p, int(num_p))] = v
        state_in = {**state_in, "prs": prs_mapped}
    pr_arg = tuple(payload["pr"]) if isinstance(payload["pr"], list) else payload["pr"]
    dec = fix.decide(state_in, pr_arg, ui_visual=bool(payload.get("ui_visual", False)))
    out = norm(dec)

else:
    raise ValueError(f"unknown mode: {mode}")

print(json.dumps(out))
`

function normTs(val: unknown): unknown {
  if (typeof val === "number") {
    if (val === Infinity) return "__INF__"
    if (val === -Infinity) return "__NINF__"
    return val
  }
  if (Array.isArray(val)) return val.map(normTs)
  if (val !== null && typeof val === "object") {
    const out: Record<string, unknown> = {}
    for (const [k, v] of Object.entries(val)) {
      out[k] = normTs(v)
    }
    return out
  }
  return val
}

function runPython<T>(payload: Record<string, unknown>): T {
  const proc = Bun.spawnSync(["/usr/bin/python3", "-c", PY_BRIDGE], {
    cwd: repoRoot,
    env: { ...process.env, PYTHONPATH: repoRoot },
    stdin: new TextEncoder().encode(JSON.stringify(payload)),
    stdout: "pipe",
    stderr: "pipe"
  })
  if (proc.exitCode !== 0) {
    const stderr = new TextDecoder().decode(proc.stderr)
    throw new Error(`Python bridge failed (exit ${proc.exitCode}): ${stderr}`)
  }
  return JSON.parse(new TextDecoder().decode(proc.stdout)) as T
}

function serializeTsJournalState(st: journalViews.JournalState) {
  return normTs({
    open_prs: st.open_prs,
    merged_prs: st.merged_prs,
    closed_prs: st.closed_prs,
    tickets: st.tickets,
    runs: st.runs,
    claims: st.claims,
    stale_claims: st.stale_claims,
    decisions: st.decisions,
    findings: st.findings,
    unknown: st.unknown,
    unreadable: st.unreadable,
    views: {
      active_runs: journalViews.activeRuns(st),
      queued_items: journalViews.queuedItems(st),
      pending_decisions: journalViews.pendingDecisions(st),
      prs_at_gate: journalViews.prsAtGate(st),
      round_cap_prs: journalViews.roundCapPrs(st),
      stalled_tickets: journalViews.stalledTickets(st)
    }
  })
}

describe("journal_views Python-to-Effect-TS differential parity", () => {
  test("1. parse(): valid lines, since/until filtering, unknown shapes & unreadable lines", () => {
    const lines = [
      "",
      "   ",
      JSON.stringify({ ts: 100, event: "ticket_opened", repo: REPO, ticket: "42", data: { key: "AA-42", labels: ["stage:ready", "type:build"] } }),
      JSON.stringify({ ts: 50, event: "tick" }),
      JSON.stringify({ ts: 500, event: "tick" }),
      "{not-json",
      JSON.stringify({ ts: 120, event: "totally_unknown_event" }),
      JSON.stringify({ ts: 130, event: "pr_opened", repo: REPO }),
      JSON.stringify({ ts: "bad", event: "tick" }),
      JSON.stringify({ ts: 140, event: "tick", pr: 0 }),
      JSON.stringify({ ts: 150, event: "tick", v: 1.5 }),
      JSON.stringify({ ts: 160, event: "tick", item: true }),
      JSON.stringify({ ts: 170, event: "tick", actor: 999 })
    ]

    const tsParsed = journalViews.parse(lines, { source: "test.jsonl", since: 80, until: 300 })
    const pyParsed = runPython({ mode: "journal_parse", lines, source: "test.jsonl", since: 80, until: 300 })
    expect(normTs(tsParsed)).toEqual(pyParsed)
    expect(tsParsed.events.length).toBe(1)
    expect(tsParsed.events[0]!.ticket).toBe(42)
  })

  test("2. state(): PR, ticket, run aliasing/merging, claims, decisions, findings & stall views", async () => {
    const events: Array<unknown> = [
      "bad-row",
      { ts: 100, event: "ticket_opened", repo: REPO, ticket: 10, data: { key: "AA-10", labels: ["stage:queued", "type:build"] } },
      { ts: 110, event: "ticket_started", repo: REPO, ticket: 10, pr: 101, attempt: 1 },
      { ts: 120, event: "enqueued", repo: REPO, ticket: 10, pr: 101, head: HEAD_1, item: 777, kind: "build" },
      { ts: 125, event: "attempt_started", repo: REPO, ticket: 10, pr: 101, head: HEAD_1, item: 777, attempt: "ticket:alpha#10:a1", model: "gpt-6.2-sol", kind: "build" },
      { ts: 130, event: "launched", repo: REPO, pr: 101, head: HEAD_1, thread: "thr-b1", attempt: "ticket:alpha#10:a1" },
      { ts: 140, event: "pr_opened", repo: REPO, pr: 101, head: HEAD_1, ticket: 10, data: { base: "main" } },
      { ts: 150, event: "gate_queued", repo: REPO, pr: 101, head: HEAD_1 },
      { ts: 160, event: "gate_finding", repo: REPO, pr: 101, head: HEAD_1, data: { finding_index: 0, severity: "major", text: "Bug" } },
      { ts: 165, event: "gate_finding_label", repo: REPO, pr: 101, head: HEAD_1, data: { finding_index: 0, mode: "fix" } },
      { ts: 170, event: "gate_verdict", repo: REPO, pr: 101, head: HEAD_1, data: { verdict: "FAIL" } },
      { ts: 180, event: "round_cap", repo: REPO, pr: 101, head: HEAD_1 },
      { ts: 190, event: "merge_held", repo: REPO, pr: 101, head: HEAD_1, data: { reason: "manual_hold" } },
      // Stale head event ignored for PR state
      { ts: 195, event: "gate_verdict", repo: REPO, pr: 101, head: HEAD_1, data: { verdict: "PASS" } },
      // New head clears held_reason and gate
      { ts: 200, event: "pr_updated", repo: REPO, pr: 101, head: HEAD_2, data: { base: "main" } },
      { ts: 205, event: "merge_intent", repo: REPO, pr: 101, head: HEAD_2 },
      // Ticket 11 stalled & closed PR 102
      { ts: 210, event: "ticket_opened", repo: REPO, ticket: 11, data: { labels: ["stage:todo"] } },
      { ts: 220, event: "ticket_started", repo: REPO, ticket: 11, attempt: 1 },
      { ts: 230, event: "pr_closed", repo: REPO, pr: 102, head: HEAD_1 },
      // Claims: one live, one merged-stale, one bad payload
      { ts: 240, event: "claim", repo: REPO, ticket: 10, data: { claim_id: "c-live", action: "acquire", owner: "fix:shyamsivakumar/alpha-agent#101", files: ["src/a.ts"], expires_at: 2000, thread: "thr-fix" } },
      { ts: 241, event: "claim", repo: REPO, ticket: 12, data: { claim_id: "c-merged", action: "acquire", owner: "ticket:shyamsivakumar/alpha-agent#12", files: ["src/b.ts"], expires_at: 2000 } },
      { ts: 242, event: "merged", repo: REPO, pr: 103, ticket: 12, head: HEAD_1, actor: "land", data: { base: "main", landed_base: "main" } },
      { ts: 243, event: "claim", repo: REPO, ticket: 13, data: { claim_id: "", action: "acquire" } },
      // Decisions & approval waits
      { ts: 250, event: "decision_queued", item: "dec-1", data: { title: "Ship?", default: "no", deadline: 500 } },
      { ts: 255, event: "decision_answered", item: "dec-1", data: { answer: "yes", by: "shyam", source: "board" } },
      { ts: 260, event: "decision_raised", data: { subject: "dec-2", title: "Hold?" } },
      { ts: 265, event: "approval_wait_started", data: { wait_id: "wait-1", owner: "Shyam" } },
      // Queued run
      { ts: 270, event: "enqueued", repo: REPO, ticket: 14, attempt: "q-14" }
    ]

    const tsState = journalViews.state(events, { now: 10000, stallMinutes: 120.0 })
    const pyState = runPython({ mode: "journal_state", events, now: 10000, stall_minutes: 120.0 })
    expect(serializeTsJournalState(tsState)).toEqual(pyState)

    // recordMerge & reconcile parity
    const tsMergeEv = journalViews.recordMerge(tsState, REPO, 101, HEAD_2, { ticket: 10, base: "main", ts: 300 })
    const pyMergeEv = runPython<{ result: unknown }>({ mode: "journal_record_merge", events, repo: REPO, pr: 101, head: HEAD_2, ticket: 10, base: "main", ts: 300 })
    expect(normTs(tsMergeEv)).toEqual(pyMergeEv.result)

    // Duplicate merge returns null
    const tsMergeDup = journalViews.recordMerge(tsState, REPO, 103, HEAD_1, { ticket: 12 })
    const pyMergeDup = runPython<{ result: unknown }>({ mode: "journal_record_merge", events, repo: REPO, pr: 103, head: HEAD_1, ticket: 12 })
    expect(tsMergeDup).toBeNull()
    expect(pyMergeDup.result).toBeNull()

    const current = {
      open_prs: { [`${REPO}#101`]: { head: HEAD_2, base: "main", ticket: 10 } },
      open_issues: { [`${REPO}#10`]: { key: "AA-10", labels: ["stage:in-review"] } },
      unsettled_threads: { "thr-b1": true }
    }
    const tsRec = journalViews.reconcile(tsState, current)
    const pyRec = runPython({ mode: "journal_reconcile", events, now: 10000, current })
    expect(serializeTsJournalState(tsRec)).toEqual(pyRec)

    const effState = await Effect.runPromise(journalViews.stateEffect(events, { now: 10000 }))
    expect(effState).toEqual(tsState)
  })

  test("3. state(): real coordinator/replay/scenarios/gate-pass-flip/journal.jsonl fixture", () => {
    const fixturePath = path.join(repoRoot, "coordinator", "replay", "scenarios", "gate-pass-flip", "journal.jsonl")
    const lines = readFileSync(fixturePath, "utf8").split(/\r?\n/)
    const tsParsed = journalViews.parse(lines)
    const pyParsed = runPython({ mode: "journal_parse", lines })
    expect(normTs(tsParsed)).toEqual(pyParsed)

    const tsState = journalViews.state(tsParsed)
    const pyState = runPython({ mode: "journal_state", events: lines.filter((l) => l.trim()).map((l) => JSON.parse(l)) })
    expect(serializeTsJournalState(tsState)).toEqual(pyState)
  })
})

describe("claims Python-to-Effect-TS differential parity", () => {
  test("1. reduce(), expire(), releaseEvents(), conflicts() with handover, thread_ended, pr_merged, lease_expired", () => {
    const events: Array<unknown> = [
      { ts: 10, event: "claim_lease_learned", data: { limits: { "": 600, rca: 1200 } } },
      { ts: 20, event: "claim", repo: REPO_B, ticket: 100, data: { claim_id: "c1", action: "acquire", owner: "ticket:shyamsivakumar/mac-ops#100:a1", files: ["coordinator/v2/gate.py", "coordinator/v2/*"], expires_at: 1000 } },
      { ts: 30, event: "claim", repo: REPO_B, ticket: 100, data: { claim_id: "c1", action: "handover", owner: "fix:shyamsivakumar/mac-ops#50", files: ["coordinator/v2/gate.py::decide"], expires_at: 1200, thread: "t-fix-1", pr: 50 } },
      // Orphan handover -> unknown
      { ts: 35, event: "claim", repo: REPO_B, ticket: 999, data: { claim_id: "c-missing", action: "handover", owner: "x", files: ["a.py"], expires_at: 1000 } },
      // Claim expired by thread_ended
      { ts: 40, event: "claim", repo: REPO_B, ticket: 101, data: { claim_id: "c2", action: "acquire", owner: "fix:shyamsivakumar/mac-ops#51", files: ["scripts/a.py"], expires_at: 1500, thread: "t-dead" } },
      { ts: 50, event: "thread_ended", thread: "t-dead", data: { status: "completed" } },
      // Claim expired by merged
      { ts: 60, event: "claim", repo: REPO_B, ticket: 102, data: { claim_id: "c3", action: "acquire", owner: "ticket:shyamsivakumar/mac-ops#102:a1", files: ["docs/a.md"], expires_at: 1500 } },
      { ts: 70, event: "merged", repo: REPO_B, ticket: 102, pr: 52 },
      // Malformed claim events
      { ts: 75, event: "claim_future_unknown" },
      { ts: 76, event: "claim_released", data: { claim_id: "" } },
      { ts: 77, event: "claim_lease_learned", data: { limits: { "": -5 } } },
      { ts: 78, event: "merged", repo: REPO_B },
      { ts: 79, event: "thread_ended", thread: "", data: { status: "completed" } }
    ]

    const tsState = claims.reduce(events, { now: 500 })
    const pyState = runPython({ mode: "claims_reduce", events, now: 500 })
    expect(normTs(tsState)).toEqual(pyState)

    const tsExp = claims.expire(tsState, 1200)
    const pyExp = runPython({ mode: "claims_expire", events, now: 500, expire_now: 1200 })
    expect(normTs(tsExp)).toEqual(pyExp)

    const tsRel = claims.releaseEvents(tsState)
    const pyRel = runPython<{ result: unknown }>({ mode: "claims_release_events", events, now: 500 })
    expect(normTs(tsRel)).toEqual(pyRel.result)

    const reqMatch = { repo: REPO_B, ticket: 200, files: ["coordinator/v2/gate.py::decide"] }
    expect(normTs(claims.conflicts(tsState, reqMatch))).toEqual(
      runPython<{ result: unknown }>({ mode: "claims_conflicts", events, now: 500, request: reqMatch }).result
    )

    const reqDisjointFunc = { repo: REPO_B, ticket: 200, files: ["coordinator/v2/gate.py::parse_reply"] }
    expect(normTs(claims.conflicts(tsState, reqDisjointFunc))).toEqual(
      runPython<{ result: unknown }>({ mode: "claims_conflicts", events, now: 500, request: reqDisjointFunc }).result
    )
  })

  test("2. admit(): deadlock-breaking yield of unthreaded reservation, priority tie-break & admission", async () => {
    const events = [
      // Lower-priority ticket 20 holds a pending (thread: null) reservation on a.py
      { ts: 10, event: "claim", repo: REPO_B, ticket: 20, data: { claim_id: "c20", action: "acquire", owner: "ticket:shyamsivakumar/mac-ops#20:a1", files: ["a.py"], expires_at: 2000 } },
      // Active threaded claim on b.py held by ticket 30 (cannot yield)
      { ts: 15, event: "claim", repo: REPO_B, ticket: 30, data: { claim_id: "c30", action: "acquire", owner: "fix:shyamsivakumar/mac-ops#30", files: ["b.py"], expires_at: 2000, thread: "t-30" } }
    ]
    const requests = [
      { repo: REPO_B, ticket: 20, files: ["a.py", "b.py"], owner: "ticket:20", requested_at: 100 },
      { repo: REPO_B, ticket: 10, files: ["a.py"], owner: "ticket:10", requested_at: 110 },
      { repo: REPO_B, ticket: 15, files: ["c.py"], owner: "ticket:15", requested_at: 105 },
      { repo: REPO_B, ticket: 25, files: ["a.py", "c.py"], owner: "ticket:25", requested_at: 105 }
    ]

    const st = claims.reduce(events, { now: 200 })
    const tsAdm = claims.admit(st, requests)
    const pyAdm = runPython({ mode: "claims_admit", events, now: 200, requests })
    expect(normTs(tsAdm)).toEqual(pyAdm)
    expect(tsAdm.yielded.map((c) => c.claim_id)).toEqual(["c20"])
    expect(tsAdm.admitted.map((r) => r.ticket)).toEqual([10, 15])

    const effAdm = await Effect.runPromise(claims.admitEffect(st, requests))
    expect(effAdm).toEqual(tsAdm)
  })

  test("3. scopePaths, overlap, matches, ownerPr, leaseSeconds parity", () => {
    const events = [
      { ts: 10, event: "claim_lease_learned", data: { limits: { "": 500, hard: 900 } } }
    ]
    const st = claims.reduce(events, { now: 100 })
    const files = ["src/a.ts::foo,bar", "src/a.ts", "src/sub/*", "dir/./b.ts"]
    const pyHelpers = runPython<{
      scope_paths: ReadonlyArray<string>
      overlap: boolean
      matches: boolean
      owner_pr: number | null
      lease_seconds: number
    }>({
      mode: "claims_helpers",
      events,
      now: 100,
      files,
      overlap_a: "src/a.ts::foo",
      overlap_b: "src/a.ts::bar,baz",
      match_path: "src/sub/file.ts",
      match_scope: "src/sub/",
      owner: "fix:shyamsivakumar/mac-ops#77:abc",
      repo: REPO_B,
      task_type: "hard"
    })
    expect(claims.scopePaths(files)).toEqual(pyHelpers.scope_paths)
    expect(claims.overlap("src/a.ts::foo", "src/a.ts::bar,baz")).toBe(pyHelpers.overlap)
    expect(claims.matches("src/sub/file.ts", "src/sub/")).toBe(pyHelpers.matches)
    expect(claims.ownerPr("fix:shyamsivakumar/mac-ops#77:abc", REPO_B)).toBe(pyHelpers.owner_pr)
    expect(claims.leaseSeconds(st, "hard")).toBe(pyHelpers.lease_seconds)
  })
})

describe("route Python-to-Effect-TS differential parity", () => {
  test("1. fold() + pick(): cooldowns, exhaustion, capacity pressure, route_result stats & fallback ordering", async () => {
    const events: Array<unknown> = [
      { ts: 100, event: "provider_blocked", data: { provider: "antigravity:gemini-4-neon", seconds: 300, reason: "quota" } },
      { ts: 105, event: "provider_rate_limited", data: { provider: "cursor:default" } },
      { ts: 110, event: "provider_rate_limited", data: { provider: "cursor:default" } },
      { ts: 115, event: "provider_probe_failed", data: { provider: "codex:gpt-6.1-terra", error: "probe_err" } },
      { ts: 120, event: "route_observed", model: "claude-sonnet-5-5", data: { provider: "claudeAgent", demand: 4, success: true } },
      { ts: 125, event: "route_result", model: "claude-sonnet-5-5", kind: "build", data: { provider: "claudeAgent", taskType: "standard", verified: true, outcome: "completed", cost_usd: 0.25, seconds: 45 } },
      { ts: 130, event: "route_result", model: "gemini-4-carbon", kind: "build", data: { provider: "antigravity", taskType: "standard", verified: false, outcome: "failed", cost_usd: 0.5, seconds: 100 } },
      { ts: 135, event: "attempt_started", attempt: "att-1", item: 1, model: "claude-sonnet-5-5", data: { provider: "claudeAgent" } },
      { ts: 136, event: "launched", attempt: "att-1", thread: "thr-1" },
      { ts: 140, event: "job_ended", thread: "thr-1", data: { provider: "antigravity:gemini-4-carbon", outcome: "refused", kind: "rate_limit" } },
      // Reset & unblocked
      { ts: 145, kind: "reset", provider: "codex:gpt-6.2-sol", at: 400 },
      // Malformed route events
      { ts: 150, event: "route_future_unknown" },
      { ts: 151, event: "route_observed", data: { provider: "codex", success: "yes" } },
      { ts: 152, event: "limit_learned", data: { provider: "codex", capacity: -1 } }
    ]

    const tsFold = route.fold(events, { now: 160 })
    const pyFold = runPython({ mode: "route_fold", events, now: 160 })
    expect(normTs(tsFold)).toEqual(expect.objectContaining(pyFold as Record<string, unknown>))

    // Pick standard at t=160 -> sonnet wins (neon/cursor/terra blocked)
    const tsPickStd = route.pick(tsFold, { task_type: "standard", now: 160 })
    const pyPickStd = runPython({ mode: "route_pick", state: { events, now: 160 }, task: { task_type: "standard", now: 160 } })
    expect(normTs(tsPickStd)).toEqual(pyPickStd)
    expect(tsPickStd.entry_id).toBe("sonnet")

    // Hard task (rca) where neon is blocked & sol reset at 400 -> opus wins
    const tsPickHard = route.pick(tsFold, { task_type: "rca", now: 160 })
    const pyPickHard = runPython({ mode: "route_pick", state: { events, now: 160 }, task: { task_type: "rca", now: 160 } })
    expect(normTs(tsPickHard)).toEqual(pyPickHard)
    expect(tsPickHard.entry_id).toBe("opus")

    // Review vendor independence & hard exclusion
    const tsRev = route.pick(tsFold, { task_type: "review", builder_models: ["gpt-6.2-sol", "claude-opus-5-5"], now: 160 })
    const pyRev = runPython({ mode: "route_pick", state: { events, now: 160 }, task: { task_type: "review", builder_models: ["gpt-6.2-sol", "claude-opus-5-5"], now: 160 } })
    expect(normTs(tsRev)).toEqual(pyRev)

    const tsRevAll = route.pick(tsFold, { task_type: "review", builder_models: ["gpt-6.2-sol", "claude-opus-5-5", "gemini-4-neon"], now: 160 })
    const pyRevAll = runPython({ mode: "route_pick", state: { events, now: 160 }, task: { task_type: "review", builder_models: ["gpt-6.2-sol", "claude-opus-5-5", "gemini-4-neon"], now: 160 } })
    expect(normTs(tsRevAll)).toEqual(pyRevAll)
    expect(tsRevAll.reason).toBe("no_permitted_model")

    // All blocked -> earliest finite expiry ahead of indefinite & refused
    const allBlocked = [
      { ts: 100, event: "provider_probe_failed", data: { provider: "antigravity:gemini-4-neon", error: "down" } },
      { ts: 101, event: "provider_blocked", data: { provider: "cursor:default", seconds: 600 } },
      { ts: 102, event: "provider_rate_limited", data: { provider: "codex:gpt-6.1-terra", seconds: 200 } },
      { ts: 103, event: "provider_blocked", data: { provider: "claudeAgent:claude-sonnet-5-5", seconds: 1000 } },
      { ts: 104, event: "provider_blocked", data: { provider: "antigravity:gemini-4-carbon", seconds: 900 } }
    ]
    const tsFallback = route.pick(allBlocked, { task_type: "standard", refused: ["codex:gpt-6.1-terra"], now: 150 })
    const pyFallback = runPython({ mode: "route_pick", state: allBlocked, task: { task_type: "standard", refused: ["codex:gpt-6.1-terra"], now: 150 } })
    expect(normTs(tsFallback)).toEqual(pyFallback)
    expect(tsFallback.fallback).toBe(true)
    expect(tsFallback.reason).toBe("all_blocked_earliest_expiry")

    const effPick = await Effect.runPromise(route.pickEffect(tsFold, { task_type: "standard", now: 160 }))
    expect(effPick).toEqual(tsPickStd)
  })

  test("2. blocked seeding with ISO moment, observeEvent, learnRefusal (429 headers, retry delay, resets UTC, quota words)", () => {
    const blocked = {
      blocked: {
        "antigravity:gemini-4-neon": { until: "2026-12-08T12:00:00Z", reason: "daily" },
        "cursor:default": { cooldown: true, expires_at: 1796730000, blocked_at: 1796720000 }
      }
    }
    const tsSeed = route.fold([], { blocked, now: 1796725000 })
    const pySeed = runPython({ mode: "route_fold", events: [], blocked, now: 1796725000 })
    expect(normTs(tsSeed)).toEqual(expect.objectContaining(pySeed as Record<string, unknown>))

    const sel = { instanceId: "codex", model: "gpt-6.2-sol" }
    const failures = [
      { statusCode: 429, headers: { "Retry-After": "420" }, message: "Too many requests" },
      "Error: requested 500s retry delay due to daily usage limit",
      "Rate limit reached, resets at 14:30 UTC",
      { error: { message: "insufficient_quota: no credits remaining" } },
      { status: 400, message: "bad request" },
      { thread: { latestRunId: "r1" }, recentRuns: [{ runId: "r1", status: "failed", error: { status: 429, message: "service_overloaded" } }] }
    ]

    for (const failure of failures) {
      const tsObs = route.observeEvent(sel, { demand: 2, success: true, ts: 1796725000 })
      const tsLearn = route.learnRefusal(sel, failure, { now: 1796725000, prevStrikes: 1 })
      const pyH = runPython<{
        identity: string
        is_retired_morph: boolean
        vendor_of: string | null
        observe_event: unknown
        learn_refusal: unknown
      }>({
        mode: "route_helpers",
        selection: sel,
        morph_val: "morph/morph-fast",
        vendor_arg: "openrouter/anthropic/claude-opus-5-5",
        demand: 2,
        success: true,
        ts: 1796725000,
        failure,
        now: 1796725000,
        prev_strikes: 1
      })
      expect(route.identity(sel)).toBe(pyH.identity)
      expect(route.isRetiredMorph("morph/morph-fast")).toBe(pyH.is_retired_morph)
      expect(route.vendorOf("openrouter/anthropic/claude-opus-5-5")).toBe(pyH.vendor_of)
      expect<unknown>(tsObs).toEqual(pyH.observe_event)
      expect<unknown>(tsLearn).toEqual(pyH.learn_refusal)
    }
  })
})

describe("fix Python-to-Effect-TS differential parity", () => {
  const failVerdict = (pr: number, head: string, extra?: Record<string, unknown>) => ({
    event: "gate_verdict",
    repo: REPO,
    pr,
    head,
    thread: `T-g-${head.slice(0, 6)}`,
    kind: "gate",
    data: { verdict: "FAIL", class: "logic", ...(extra ?? {}) }
  })

  const finding = (pr: number, head: string, severity: string | null, text: string, pathStr = "a.py", line: number | null = 10) => ({
    event: "gate_finding",
    repo: REPO,
    pr,
    head,
    data: { severity, path: pathStr, paths: pathStr ? [pathStr] : [], line, text }
  })

  test("1. send-fix brief skipping minors, round cap, waivers & extensions", async () => {
    const events1 = [
      finding(10, HEAD_1, "critical", "Crash on null payload", "bot.py", 12),
      finding(10, HEAD_1, "major", "Missing retry backoff", "bot.py", 44),
      finding(10, HEAD_1, "minor", "Nit: rename temp var", "bot.py", 88),
      failVerdict(10, HEAD_1)
    ]
    for (const prArg of [
      `${REPO}#10`,
      `${REPO}#10@${HEAD_1}`,
      [REPO, 10] as const,
      [REPO, 10, HEAD_1] as const,
      { repo: REPO, pr: 10, head: HEAD_1 }
    ]) {
      const tsDec = fix.decide(events1, prArg)
      const pyDec = runPython({ mode: "fix_decide", state: events1, pr: prArg })
      expect(normTs(tsDec)).toEqual(pyDec)
      expect(tsDec.action).toBe("send-fix")
    }

    // Round cap (3 failed non-minor heads -> give-up round_cap)
    const capEvents = [
      finding(12, HEAD_1, "major", "bug 1"), failVerdict(12, HEAD_1),
      finding(12, HEAD_2, "major", "bug 2"), failVerdict(12, HEAD_2),
      finding(12, HEAD_3, "major", "bug 3"), failVerdict(12, HEAD_3)
    ]
    expect(normTs(fix.decide(capEvents, [REPO, 12, HEAD_3]))).toEqual(
      runPython({ mode: "fix_decide", state: capEvents, pr: [REPO, 12, HEAD_3] })
    )

    // Waived by label & event, extended by round_cap_extended
    const waivedByLabel = fix.decide(capEvents, { repo: REPO, pr: 12, head: HEAD_3, labels: [{ name: "gate:keep-fixing" }] })
    expect(normTs(waivedByLabel)).toEqual(
      runPython({ mode: "fix_decide", state: capEvents, pr: { repo: REPO, pr: 12, head: HEAD_3, labels: [{ name: "gate:keep-fixing" }] } })
    )

    const extEvents = [...capEvents, { event: "round_cap_extended", repo: REPO, pr: 12, head: HEAD_3, data: { base: "main" } }]
    expect(normTs(fix.decide(extEvents, [REPO, 12, HEAD_3]))).toEqual(
      runPython({ mode: "fix_decide", state: extEvents, pr: [REPO, 12, HEAD_3] })
    )

    const effDec = await Effect.runPromise(fix.decideEffect(events1, `${REPO}#10`))
    expect(effDec).toEqual(fix.decide(events1, `${REPO}#10`))
  })

  test("2. minor_only, no_open_findings, repo_access_blocked, owned, fix_in_flight, idle_resend, dropped_retry, fix_idle_exhausted", () => {
    const minorJson = JSON.stringify({ verdict: "FAIL", findings: [{ severity: "minor", path: "a.py", line: 3, text: "nit" }] })
    const minorEvents = [failVerdict(11, HEAD_1, { reply: `\`\`\`json\n${minorJson}\n\`\`\`\nCHECK: PASS ${HEAD_1}\nVERDICT: FAIL` })]
    expect(normTs(fix.decide(minorEvents, [REPO, 11, HEAD_1]))).toEqual(
      runPython({ mode: "fix_decide", state: minorEvents, pr: [REPO, 11, HEAD_1] })
    )

    const noOpenEvents = [failVerdict(11, HEAD_1, { reply: `CHECK: PASS ${HEAD_1}\nOpen critical or major findings: none\nVERDICT: FAIL` })]
    expect(normTs(fix.decide(noOpenEvents, [REPO, 11, HEAD_1]))).toEqual(
      runPython({ mode: "fix_decide", state: noOpenEvents, pr: [REPO, 11, HEAD_1] })
    )

    const repoAccessEvents = [
      finding(14, HEAD_1, "critical", "fatal: repository 'https://github.com/org/priv.git' not found", "", null),
      failVerdict(14, HEAD_1)
    ]
    expect(normTs(fix.decide(repoAccessEvents, [REPO, 14, HEAD_1]))).toEqual(
      runPython({ mode: "fix_decide", state: repoAccessEvents, pr: [REPO, 14, HEAD_1] })
    )

    // In-flight -> idle_resend -> fix_idle_exhausted
    const baseFail = [finding(15, HEAD_1, "major", "bug"), failVerdict(15, HEAD_1)]
    const activeFix = [...baseFail, { event: "fix_sent", repo: REPO, pr: 15, head: HEAD_1, item: 50, attempt: "fix:1", thread: "t-fix" }]
    expect(normTs(fix.decide(activeFix, [REPO, 15, HEAD_1]))).toEqual(
      runPython({ mode: "fix_decide", state: activeFix, pr: [REPO, 15, HEAD_1] })
    )

    const endedFix = [...activeFix, { event: "attempt_ended", attempt: "fix:1" }]
    expect(normTs(fix.decide(endedFix, [REPO, 15, HEAD_1]))).toEqual(
      runPython({ mode: "fix_decide", state: endedFix, pr: [REPO, 15, HEAD_1] })
    )

    const droppedFix = [...baseFail, { event: "fix_sent", repo: REPO, pr: 15, head: HEAD_1, item: 51 }, { event: "dropped", item: 51 }]
    expect(normTs(fix.decide(droppedFix, [REPO, 15, HEAD_1]))).toEqual(
      runPython({ mode: "fix_decide", state: droppedFix, pr: [REPO, 15, HEAD_1] })
    )

    const resentEnded = [...endedFix, { event: "fix_resent", repo: REPO, pr: 15, head: HEAD_1, item: 52 }, { event: "attempt_ended", item: 52 }]
    expect(normTs(fix.decide(resentEnded, [REPO, 15, HEAD_1]))).toEqual(
      runPython({ mode: "fix_decide", state: resentEnded, pr: [REPO, 15, HEAD_1] })
    )
  })

  test("3. malformed shapes, invalid state/pr, state.prs head fallback, recut, owned & closed/merged", () => {
    const mixedEvents: Array<unknown> = [
      "bad",
      { event: "fix_future_unknown" },
      { event: "totally_unknown_ev" },
      { event: "gate_finding", data: { severity: "bogus" } },
      { event: "round_cap", data: { reviews: 0 } },
      { event: "fix_sent", repo: REPO },
      finding(16, HEAD_1, "major", "real bug"),
      { event: "gate_verdict", repo: REPO, pr: 16, head: HEAD_1, data: { verdict: "BOGUS" } },
      failVerdict(16, HEAD_1)
    ]
    const stateObj = { events: mixedEvents, prs: { [`${REPO}#16`]: { head: HEAD_1 } } }
    expect(normTs(fix.decide(stateObj, [REPO, 16]))).toEqual(
      runPython({ mode: "fix_decide", state: stateObj, pr: [REPO, 16] })
    )

    expect(normTs(fix.decide({ bad: true } as unknown as fix.FixStateInput, [REPO, 16]))).toEqual(
      runPython({ mode: "fix_decide", state: { bad: true }, pr: [REPO, 16] })
    )
    expect(normTs(fix.decide(mixedEvents, "not-a-pr"))).toEqual(
      runPython({ mode: "fix_decide", state: mixedEvents, pr: "not-a-pr" })
    )
  })
})
