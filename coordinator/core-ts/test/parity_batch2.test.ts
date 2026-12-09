import { describe, expect, test } from "bun:test"
import path from "node:path"
import { Effect } from "effect"
import * as ask from "../src/ask"
import * as ids from "../src/ids"
import * as journalViews from "../src/journal_views"
import * as launch from "../src/launch"
import * as place from "../src/place"
import * as props from "../src/props"
import * as reap from "../src/reap"
import * as score from "../src/score"
import * as start from "../src/start"

const coreTsRoot = path.resolve(import.meta.dir, "..")
const repoRoot = path.resolve(coreTsRoot, "../..")

const REPO = "shyamsivakumar/mac-ops"
const REPO_ALT = "shyamsivakumar/strategy-replay-workbench"
const REPO_IOS = "shyamsivakumar/openscan"
const HEAD_1 = "a".repeat(40)
const HEAD_2 = "b".repeat(40)
const HEAD_3 = "c".repeat(40)

const PY_BRIDGE = `
import dataclasses, json, math, sys
from collections.abc import Mapping
from coordinator.v2 import ask, ids, journal, launch, place, props, reap, score, start

def norm(obj):
    if isinstance(obj, float):
        if math.isinf(obj):
            return "__INF__" if obj > 0 else "__NINF__"
        return obj
    if isinstance(obj, journal.Event):
        return norm(obj.to_dict() | {"source": obj.source})
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: norm(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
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

payload = json.loads(sys.stdin.read())
mode = payload["mode"]

if mode == "ids_format":
    out = {"result": ids.format_activity_id(
        payload["kind"], payload["repo"], payload["number"],
        head=payload.get("head"), attempt=payload.get("attempt", 1)
    )}

elif mode == "ids_parse":
    out = {"result": norm(ids.parse_activity_id(payload["value"]))}

elif mode == "ids_inspect":
    out = {
        "inspect": norm(ids.inspect_attempts(
            payload["events"], payload["kind"], payload["repo"], payload["number"], head=payload.get("head")
        )),
        "next_id": ids.next_attempt_id(
            payload["events"], payload["kind"], payload["repo"], payload["number"], head=payload.get("head")
        ),
    }

elif mode == "launch_helpers":
    out = {
        "identity": launch.identity(payload["selection"]),
        "model_shape_ok": launch.model_shape_ok(payload["selection"]),
        "is_retired": launch.is_retired(payload["retired_arg"]),
        "vendor_of": launch.vendor_of(payload["vendor_arg"]),
        "supports_amp": launch.supports_amp(payload["amp_arg"]),
    }

elif mode == "launch_plan":
    out = norm(launch.plan(payload["state"], payload["want"]))

elif mode == "reap_cut":
    out = {"result": norm(reap.cut_decision(
        payload["age"], payload.get("silence"), bool(payload.get("tool_in_progress", False)),
        kind=payload.get("kind"), limits=payload.get("limits"),
        activity_kind=payload.get("activity_kind"),
        require_first_heartbeat=bool(payload.get("require_first_heartbeat", False)),
    ))}

elif mode == "reap_dead":
    out = norm(reap.dead(payload["state"], payload["now"]))

elif mode == "reap_dead_views":
    jst = journal.state(payload["events"], now=payload.get("state_now"))
    out = norm(reap.dead(jst, payload["now"]))

elif mode == "start_helpers":
    out = {
        "template_status": start.template_status(payload["body"]),
        "extract_scope_entries": norm(start._extract_scope_entries(payload["body"])),
        "extract_scope": norm(start._extract_scope(payload["body"])),
    }

elif mode == "start_ready":
    out = norm(start.ready(payload["state"]))

elif mode == "ask_eval":
    st = ask.evaluate(payload["state"], now=payload.get("now"), board=payload.get("board"))
    out = norm(st)

elif mode == "ask_eval_views":
    jst = journal.state(payload["events"], now=payload.get("state_now"))
    st = ask.evaluate(jst, now=payload.get("now"), board=payload.get("board"))
    out = norm(st)

elif mode == "ask_events":
    c = payload["card"]
    out = {
        "raise_event": norm(ask.raise_event(c, ts=payload.get("ts", 0.0))),
        "answer_event": norm(ask.answer_event(c["id"], "approve", ts=payload.get("ts", 0.0))),
    }

elif mode == "place_job":
    lh, eff_now = place.latest_health(payload["stream"], now=payload.get("now"))
    pl = place.place(payload["stream"], payload["job"], payload.get("runners"), now=payload.get("now"))
    out = {
        "health": norm(lh),
        "eff_now": eff_now,
        "req_caps": norm(place.required_capabilities(payload["job"])),
        "placement": norm(pl),
    }

elif mode == "props_check":
    res = props.check(payload["stream"], now=payload.get("now"))
    out = norm(res)

elif mode == "score_day":
    sc = score.score_day(
        payload["stream"], payload["day"],
        now=payload.get("now"),
        lines=payload.get("lines"),
        live_read_tests=payload.get("live_read_tests"),
    )
    ap = score.assert_aplus(sc)
    out = {"scorecard": norm(sc), "aplus": norm(ap)}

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

describe("ids Python-to-Effect-TS differential parity", () => {
  test("1. formatActivityId & parseActivityId canonical + legacy forms", () => {
    const formatCases = [
      { kind: "build", repo: REPO, number: 42, head: null, attempt: 1 },
      { kind: "gate", repo: REPO, number: 101, head: HEAD_1.toUpperCase(), attempt: 2 },
      { kind: "fix", repo: REPO_ALT, number: 7, head: "abcdef1234", attempt: 3 }
    ]
    for (const c of formatCases) {
      const tsId = ids.formatActivityId(c.kind, c.repo, c.number, c.head, c.attempt)
      const pyId = runPython<{ result: string }>({ mode: "ids_format", ...c })
      expect(tsId).toBe(pyId.result)
    }

    const parseInputs = [
      `gate:${REPO}#101:aaaaaaa:a2`,
      `gate:${REPO}#101:${HEAD_1}:a2`,
      `build:${REPO}#42:-:a1`,
      `ticket:${REPO}#42:a3`,
      `prereview:${REPO}#99:1234567:a4`,
      `prereview-fix:${REPO}#99:1234567`,
      `vote:${REPO}#99:1234567:retry1`,
      "invalid-id",
      "",
      null
    ]
    for (const value of parseInputs) {
      const tsParsed = ids.parseActivityId(value)
      const pyParsed = runPython<{ result: unknown }>({ mode: "ids_parse", value })
      expect(normTs(tsParsed)).toEqual(pyParsed.result)
    }

    expect(() => ids.formatActivityId("BAD KIND", REPO, 1)).toThrow()
    expect(() => ids.formatActivityId("gate", "bad", 1)).toThrow()
    expect(() => ids.formatActivityId("gate", REPO, 0)).toThrow()
    expect(() => ids.formatActivityId("gate", REPO, 1, "not-hex")).toThrow()
  })

  test("2. inspectAttempts & nextAttemptId with aliasing, retryable outcomes, and out-of-order ts", async () => {
    const events = [
      { ts: 300, event: "activity_ended", thread: "thr-2", data: { outcome: "timed_out" } },
      {
        ts: 100,
        event: "activity_started",
        repo: REPO,
        pr: 10,
        head: HEAD_1,
        kind: "gate",
        attempt: `gate:${REPO}#10:${HEAD_1.slice(0, 7)}:a1`,
        thread: "thr-1",
        item: 501
      },
      { ts: 150, event: "activity_ended", item: 501, data: { outcome: "lost" } },
      { ts: 200, event: "gate_queued", repo: REPO, pr: 10, head: HEAD_1, kind: "vote", thread: "thr-2" },
      // Unrelated head should be ignored
      { ts: 250, event: "activity_started", repo: REPO, pr: 10, head: HEAD_2, kind: "gate", attempt: `gate:${REPO}#10:${HEAD_2.slice(0, 7)}:a1` }
    ]

    const tsInspect = ids.inspectAttempts(events, "gate", REPO, 10, HEAD_1)
    const tsNext = ids.nextAttemptId(events, "gate", REPO, 10, HEAD_1)
    const pyRes = runPython<{ inspect: unknown; next_id: string }>({
      mode: "ids_inspect",
      events,
      kind: "gate",
      repo: REPO,
      number: 10,
      head: HEAD_1
    })
    expect(normTs(tsInspect)).toEqual(pyRes.inspect)
    expect(tsNext).toBe(pyRes.next_id)

    // Active ticket attempt reuse & kind alias ("ticket" -> "build")
    const ticketEvents = [
      { ts: 10, event: "enqueued", repo: REPO, ticket: 88, kind: "ticket", item: "tk-88" },
      { ts: 20, event: "launched", item: "tk-88", thread: "thr-tk-88" }
    ]
    const tsTk = ids.inspectAttempts(ticketEvents, "build", REPO, 88)
    const tsTkNext = ids.nextAttemptId(ticketEvents, "build", REPO, 88)
    const pyTk = runPython<{ inspect: unknown; next_id: string }>({
      mode: "ids_inspect",
      events: ticketEvents,
      kind: "build",
      repo: REPO,
      number: 88,
      head: null
    })
    expect(normTs(tsTk)).toEqual(pyTk.inspect)
    expect(tsTkNext).toBe(pyTk.next_id)
    expect(await Effect.runPromise(ids.nextAttemptIdEffect(ticketEvents, "build", REPO, 88))).toBe(tsTkNext)
  })
})

describe("launch Python-to-Effect-TS differential parity", () => {
  test("1. model helpers (identity, modelShapeOk, isRetired, vendorOf, supportsAmp)", () => {
    const cases = [
      {
        selection: { instanceId: "codex", model: "openai/gpt-6.2-sol" },
        retired_arg: { instanceId: "morph", model: "morph-v3" },
        vendor_arg: { instanceId: "antigravity", model: "gemini-4-neon" },
        amp_arg: { instanceId: "codex", model: "gpt-6.1-terra" }
      },
      {
        selection: { instanceId: "router", model: "task/standard" },
        retired_arg: { instanceId: "router", model: "task/standard" },
        vendor_arg: "cursor:default",
        amp_arg: { instanceId: "claudeAgent", model: "claude-opus-5-5" }
      },
      {
        selection: { instanceId: "codex", model: "task/build" },
        retired_arg: "morph:fast",
        vendor_arg: "grok-4.7",
        amp_arg: { instanceId: "antigravity", model: "antigravity-acp/gemini-4-carbon" }
      }
    ]
    for (const c of cases) {
      const tsOut = {
        identity: launch.identity(c.selection),
        model_shape_ok: launch.modelShapeOk(c.selection),
        is_retired: launch.isRetired(c.retired_arg),
        vendor_of: launch.vendorOf(c.vendor_arg),
        supports_amp: launch.supportsAmp(c.amp_arg)
      }
      const pyOut = runPython({ mode: "launch_helpers", ...c })
      expect(tsOut as unknown).toEqual(pyOut)
    }
  })

  test("2. plan(): model selection, workspace placement, caps, resends, reconciliation & skips", async () => {
    const state = {
      now: 1000,
      cap: 5,
      review_reserve: 1,
      review_max: 2,
      local_slots: 2,
      load: 12.0,
      cpus: 14,
      events: [
        { ts: 100, event: "attempt_started", attempt: `ticket:${REPO}#1:a1`, repo: REPO, ticket: 1, kind: "build", model: "gemini-4-neon", data: { provider: "antigravity", started: 100 } },
        { ts: 110, event: "launched", attempt: `ticket:${REPO}#1:a1`, thread: "thr-active-1" },
        { ts: 120, event: "attempt_started", attempt: `ticket:${REPO}#2:a1`, repo: REPO, ticket: 2, kind: "build", data: { provider: "codex", started: 120 } },
        { ts: 200, event: "job_ended", attempt: `ticket:${REPO}#2:a1`, thread: "thr-ended-2", data: { status: "finished" } },
        { ts: 210, event: "launched", attempt: `gate:${REPO_ALT}#5:${HEAD_1.slice(0, 7)}:a1`, repo: REPO_ALT, pr: 5, head: HEAD_1, kind: "gate", model: "claude-opus-5-5", thread: "thr-gate-5" },
        { ts: 220, event: "attempt_ended", attempt: `gate:${REPO_ALT}#5:${HEAD_1.slice(0, 7)}:a1`, data: { outcome: "ok" } },
        { ts: 230, event: "launch_failed", attempt: `gate:${REPO_ALT}#6:${HEAD_1.slice(0, 7)}:a1`, repo: REPO_ALT, pr: 6, head: HEAD_1, kind: "gate", model: "gemini-4-neon", data: { tries: 3 } },
        { ts: 240, event: "provider_rate_limited", data: { provider: "cursor", seconds: 900 } },
        { ts: 250, event: "route_observed", data: { provider: "antigravity", demand: 2, success: false } },
        { ts: 260, event: "run_early_end", thread: "thr-early", data: { run: "r1" } },
        { ts: 270, event: "run_early_end", thread: "thr-early", data: { run: "r2" } },
        // bad event recorded in unknown
        { ts: 280, event: "attempt_started" }
      ]
    }
    const want = [
      { kind: "build", repo: REPO_ALT, ticket: 10, taskType: "risky", priority: 10, brief: "Build risky feature", item: 1001 },
      { kind: "build", repo: REPO_IOS, ticket: 11, taskType: "standard", priority: 5, brief: "Build iOS feature" },
      { kind: "gate", repo: REPO_ALT, pr: 5, head: HEAD_1, base: "main", builder_model: "claude-opus-5-5", priority: 8 },
      { kind: "gate", repo: REPO_ALT, pr: 6, head: HEAD_1, base: "main", priority: 7 },
      { kind: "fix", repo: REPO_ALT, pr: 7, head: HEAD_2, priority: 6, brief: "Fix gate findings" },
      { kind: "send", repo: REPO, ticket: 3, threadId: "thr-early", priority: 4, message: "Keep going" },
      { kind: "build", repo: REPO, ticket: 1, priority: 3, attempt: `ticket:${REPO}#1:a1` },
      { kind: "panel", repo: REPO_ALT, pr: 8, head: HEAD_2, priority: 2 },
      { kind: "build", repo: REPO_ALT, ticket: 12, runtimeMode: "bogus", priority: 1 }
    ]

    const tsPlan = launch.plan(state, want)
    const pyPlan = runPython({ mode: "launch_plan", state, want })
    expect(normTs(tsPlan)).toEqual(pyPlan)
    expect(await Effect.runPromise(launch.planEffect(state, want))).toEqual(tsPlan)
  })
})

describe("reap Python-to-Effect-TS differential parity", () => {
  test("1. cutDecision timeouts (120s first hb, 600s model, 3000s tool, 8100s backstop, learned limits)", () => {
    const cases = [
      { age: 121, silence: null, tool_in_progress: false, require_first_heartbeat: true },
      { age: 121, silence: null, tool_in_progress: false, require_first_heartbeat: false },
      { age: 700, silence: 601, tool_in_progress: false },
      { age: 700, silence: 601, tool_in_progress: true },
      { age: 3500, silence: 3001, tool_in_progress: true },
      { age: 8101, silence: 10, tool_in_progress: false },
      { age: 500, silence: 200, tool_in_progress: false, kind: "cargo_test", activity_kind: "build", limits: { "build:cargo_test": 180 } }
    ]
    for (const c of cases) {
      const tsOut = reap.cutDecision(c.age, c.silence, c.tool_in_progress, {
        kind: c.kind,
        limits: c.limits,
        activity_kind: c.activity_kind,
        require_first_heartbeat: c.require_first_heartbeat
      })
      const pyOut = runPython<{ result: unknown }>({ mode: "reap_cut", ...c })
      expect(normTs(tsOut)).toEqual(pyOut.result)
    }
  })

  test("2. dead() over event stream and JournalState views", async () => {
    const events = [
      { ts: 100, event: "ticket_opened", repo: REPO_ALT, ticket: 1, data: { labels: ["stage:todo", "type:standard"] } },
      { ts: 105, event: "ticket_started", repo: REPO_ALT, ticket: 1, attempt: 1 },
      { ts: 110, event: "activity_started", repo: REPO_ALT, ticket: 1, kind: "build", attempt: `ticket:${REPO_ALT}#1:a1`, thread: "thr-1", item: 101 },
      { ts: 115, event: "claim", repo: REPO_ALT, ticket: 1, data: { claim_id: "c-1", action: "acquire", owner: `ticket:${REPO_ALT}#1:a1`, files: ["a.py"], expires_at: 5000, thread: "thr-1" } },
      // Run 2: heartbeat then model silence > 600s
      { ts: 200, event: "activity_started", repo: REPO_ALT, pr: 20, head: HEAD_1, kind: "gate", attempt: `gate:${REPO_ALT}#20:${HEAD_1.slice(0, 7)}:a1`, thread: "thr-2" },
      { ts: 250, event: "activity_heartbeat", attempt: `gate:${REPO_ALT}#20:${HEAD_1.slice(0, 7)}:a1`, thread: "thr-2" },
      // Run 3: finished without PR
      { ts: 300, event: "ticket_opened", repo: REPO_ALT, ticket: 3, data: { labels: ["stage:todo"] } },
      { ts: 305, event: "ticket_started", repo: REPO_ALT, ticket: 3, attempt: 1 },
      { ts: 310, event: "attempt_started", repo: REPO_ALT, ticket: 3, kind: "build", attempt: `ticket:${REPO_ALT}#3:a1`, thread: "thr-3" },
      { ts: 350, event: "attempt_ended", attempt: `ticket:${REPO_ALT}#3:a1`, thread: "thr-3", data: { outcome: "completed" } },
      // Run 4: superseded by PR merge + claim to release
      { ts: 400, event: "attempt_started", repo: REPO_ALT, pr: 40, head: HEAD_1, kind: "fix", attempt: `fix:${REPO_ALT}#40:${HEAD_1.slice(0, 7)}:a1`, thread: "thr-4" },
      { ts: 410, event: "claim", repo: REPO_ALT, ticket: 4, data: { claim_id: "c-4", action: "acquire", owner: `fix:${REPO_ALT}#40`, files: ["b.py"], expires_at: 5000, thread: "thr-4", pr: 40 } },
      { ts: 420, event: "merged", repo: REPO_ALT, pr: 40, ticket: 4, head: HEAD_1 },
      // Run 5: exempt herdr title
      { ts: 500, event: "activity_started", repo: REPO_ALT, ticket: 5, kind: "build", attempt: `ticket:${REPO_ALT}#5:a1`, data: { title: "coordinator selftest" } },
      // Claim 6: expired lease
      { ts: 600, event: "claim", repo: REPO_ALT, ticket: 6, data: { claim_id: "c-6", action: "acquire", owner: `ticket:${REPO_ALT}#6:a1`, files: ["c.py"], expires_at: 800 } }
    ]

    const now = 1000
    const tsReap = reap.dead({ events, harness_only_repos: [REPO] }, now)
    const pyReap = runPython({ mode: "reap_dead", state: { events, harness_only_repos: [REPO] }, now })
    expect(normTs(tsReap)).toEqual(pyReap)

    // JournalState view input
    const jst = journalViews.state(events, { now })
    const tsViews = reap.dead(jst, now)
    const pyViews = runPython({ mode: "reap_dead_views", events, state_now: now, now })
    expect(normTs(tsViews)).toEqual(pyViews)
    expect(await Effect.runPromise(reap.deadEffect(jst, now))).toEqual(tsViews)
  })
})

describe("start Python-to-Effect-TS differential parity", () => {
  const fullBody = [
    "## Goal and why\nShip feature X.",
    "## Context\nNeeded for v2.",
    "## Scope and non-goals\nIn:\n- `coordinator/core-ts/src/ids.ts`: port ids\n- `docs/notes.md`: ignore docs\nOut:\n- nothing else",
    "## Design fit\nPure function.",
    "## Blocked by\nNone.",
    "## Acceptance and proof\nRun bun test.",
    "## CI\nAgent checks only.",
    "## Must not cause\nRegressions.",
    "## Data/secrets and stop conditions\nNo secrets.",
    "## Rollback\nRevert commit.",
    "## Gate\nRequired.",
    "## Finish\nClose ticket."
  ].join("\n\n")

  test("1. templateStatus & extractScope / extractScopeEntries", () => {
    const tsHelpers = {
      template_status: start.templateStatus(fullBody),
      extract_scope_entries: start.extractScopeEntries(fullBody),
      extract_scope: start.extractScope(fullBody)
    }
    const pyHelpers = runPython({ mode: "start_helpers", body: fullBody })
    expect(normTs(tsHelpers)).toEqual(pyHelpers)
  })

  test("2. ready(): admission, stacked PRs, scope overlap, hot files, blockers, refusals & auto-park", async () => {
    const state = {
      now: 2000,
      pass_no: 3,
      load1: 8.5,
      load5: 10.0,
      slot_cap: 5,
      used_slots: 1,
      events: [
        { ts: 100, event: "claim", repo: REPO, ticket: 99, data: { claim_id: "c99", action: "acquire", owner: `ticket:${REPO}#99:a1`, files: ["coordinator/core-ts/src/other.ts"], expires_at: 5000 } },
        { ts: 200, event: "start_refused", repo: REPO, ticket: 102, data: { reason: "missing type label", category: "type_label", pass: 1 } },
        { ts: 300, event: "start_refused", repo: REPO, ticket: 102, data: { reason: "missing type label", category: "type_label", pass: 2 } }
      ],
      tickets: [
        // Ticket 101: ready to start
        {
          repo: REPO,
          number: 101,
          title: "MO-101 Port ids module",
          labels: ["type:standard", "stage:todo", "priority:1"],
          body: fullBody
        },
        // Ticket 102: 3rd consecutive refusal -> auto-park
        {
          repo: REPO,
          number: 102,
          title: "MO-102 Missing type label",
          labels: ["stage:todo", "priority:2"],
          body: fullBody
        },
        // Ticket 103: overlaps with Ticket 101 in the same batch
        {
          repo: REPO,
          number: 103,
          title: "MO-103 Overlapping scope",
          labels: ["type:standard", "stage:todo", "priority:2"],
          body: fullBody
        },
        // Ticket 104: blocked by open blocker with Builder check PASS PR -> stacked!
        {
          repo: REPO,
          number: 104,
          title: "MO-104 Stacked work",
          labels: ["type:standard", "stage:todo", "priority:3"],
          body: fullBody.replace("None.", "#100"),
          scope: ["coordinator/core-ts/src/stacked.ts"],
          blockedBy: { totalCount: 1, nodes: [{ number: 100, state: "OPEN" }] }
        },
        // Ticket 105: hot file touched by open PR #500
        {
          repo: REPO,
          number: 105,
          title: "MO-105 Hot file",
          labels: ["type:standard", "stage:todo", "priority:4"],
          body: fullBody,
          scope: ["coordinator/v2/tick.py"]
        }
      ],
      open_prs: [
        {
          repo: REPO,
          number: 400,
          ticket: 100,
          state: "open",
          head: HEAD_1,
          branch: "mo100-base",
          base: "main",
          body: `Builder check: PASS ${HEAD_1}`
        },
        {
          repo: REPO,
          number: 500,
          ticket: 99,
          state: "open",
          head: HEAD_2,
          branch: "mo99-hot",
          base: "main",
          files: ["coordinator/v2/tick.py"]
        }
      ]
    }

    const tsReady = start.ready(state)
    const pyReady = runPython({ mode: "start_ready", state })
    expect(normTs(tsReady)).toEqual(pyReady)
    expect(await Effect.runPromise(start.readyEffect(state))).toEqual(tsReady)
  })
})

describe("ask Python-to-Effect-TS differential parity", () => {
  test("1. evaluate(), raiseEvent, answerEvent across events and JournalState", async () => {
    const events = [
      { ts: 100, event: "pr_opened", repo: REPO_ALT, pr: 50, ticket: 5, head: HEAD_1 },
      { ts: 110, event: "merge_held", repo: REPO_ALT, pr: 50, ticket: 5, head: HEAD_1, data: { reason: "manual-merge" } },
      { ts: 120, event: "round_cap", repo: REPO_ALT, pr: 51, ticket: 6, head: HEAD_1 },
      { ts: 130, event: "gate_verdict", repo: REPO_ALT, pr: 51, head: HEAD_1, data: { verdict: "PASS" } },
      { ts: 140, event: "partial_merged", repo: REPO_ALT, pr: 52, ticket: 7, head: HEAD_1 },
      { ts: 150, event: "merged", repo: REPO, pr: 53, ticket: 8, head: HEAD_2 },
      { ts: 160, event: "decision_queued", item: "custom-deploy", data: { category: "deploy", title: "Deploy v2?", default: "hold", deadline: 500, options: ["deploy", "hold"] } },
      { ts: 170, event: "decision_raised", data: { subject: "manual-check", category: "approval", title: "Approve?" } },
      { ts: 180, event: "board_cli", data: { verb: "raise", id: "lane-gate-rounds-shyamsivakumar-strategy-replay-workbench-55", card: { title: "Custom cap", deadline: 1000, default: "hold" } } },
      { ts: 190, event: "board_cli", data: { verb: "patch", id: "lane-gate-rounds-shyamsivakumar-strategy-replay-workbench-55", card: { why: "Patched reason" } } },
      // Operational alarm should be filtered out by OP_ALARM_RE
      { ts: 200, event: "alarm_raised", data: { alarm: "tick-dead", category: "action" } }
    ]

    const now = 600
    const tsAsk = ask.evaluate(events, { now })
    const pyAsk = runPython({ mode: "ask_eval", state: events, now })
    expect(normTs(tsAsk)).toEqual(pyAsk)

    const tsCardList = ask.cards(events, { now, board: "decisions" })
    const pyDecisions = runPython<{ cards: unknown }>({ mode: "ask_eval", state: events, now, board: "decisions" })
    expect(normTs(tsCardList)).toEqual(pyDecisions.cards)

    const jst = journalViews.state(events, { now })
    const tsViewsAsk = ask.evaluate(jst, { now })
    const pyViewsAsk = runPython({ mode: "ask_eval_views", events, state_now: now, now })
    expect(normTs(tsViewsAsk)).toEqual(pyViewsAsk)

    if (tsAsk.cards.length > 0) {
      const sampleCard = tsAsk.cards[0]!
      const tsRaise = ask.raiseEvent(sampleCard, { ts: 700 })
      const tsAns = ask.answerEvent(sampleCard.id, "approve", { ts: 700 })
      const pyEvs = runPython<{ raise_event: unknown; answer_event: unknown }>({
        mode: "ask_events",
        card: sampleCard,
        ts: 700
      })
      expect(normTs(tsRaise)).toEqual(pyEvs.raise_event)
      expect(normTs(tsAns)).toEqual(pyEvs.answer_event)
    }

    expect(await Effect.runPromise(ask.evaluateEffect(events, { now }))).toEqual(tsAsk)
  })
})

describe("place Python-to-Effect-TS differential parity", () => {
  test("1. capability matching, load/slot placement, preference & wait priority", async () => {
    const runners = {
      order: ["m4", "m1", "cloud"],
      stale_after_seconds: 90,
      runners: {
        m4: { capabilities: ["local_workspace", "read_only"], cpus: 14, admission_load: 24, heavy_slots: 4 },
        m1: { capabilities: ["ios_sim", "xcode", "signing", "local_workspace"], cpus: 8, admission_load: 12, heavy_slots: 2 },
        cloud: { capabilities: ["read_only"], capacity: 10 }
      }
    }
    const stream = [
      { ts: 950, event: "runner_health", data: { runner: "m4", load: 26.0, heavy_live: 1, heavy_cap: 4, available: true } },
      { ts: 960, event: "runner_health", data: { runner: "m1", load: 3.0, heavy_live: 1, heavy_cap: 2, available: true } },
      { ts: 970, event: "runner_health", data: { runner: "cloud", load: 1.0, capacity: 5, available: true } }
    ]

    const jobs = [
      { repo: REPO_IOS, kind: "build", signing: true },
      { repo: REPO_ALT, kind: "gate" },
      { repo: REPO, kind: "build", slots: 2 },
      { repo: REPO_ALT, kind: "gate", preferred_runner: "cloud" },
      { required_capabilities: ["gpu"] },
      "bad-job"
    ]

    for (const job of jobs) {
      const [tsH, tsNow] = place.latestHealth(stream, { now: 1000 })
      const tsCaps = place.requiredCapabilities(job)
      const tsPl = place.place(stream, job, runners, { now: 1000 })
      const pyRes = runPython<{ health: unknown; eff_now: number; req_caps: unknown; placement: unknown }>({
        mode: "place_job",
        stream,
        job,
        runners,
        now: 1000
      })
      expect(normTs(tsH)).toEqual(pyRes.health)
      expect(tsNow).toBe(pyRes.eff_now)
      expect(normTs(tsCaps)).toEqual(pyRes.req_caps)
      expect(normTs(tsPl)).toEqual(pyRes.placement)
    }

    expect(await Effect.runPromise(place.placeEffect(stream, jobs[0], runners, { now: 1000 }))).toEqual(
      place.place(stream, jobs[0], runners, { now: 1000 })
    )
  })
})

describe("props Python-to-Effect-TS differential parity", () => {
  test("1. all 9 properties (L1-L3, S1-S6), heals, and fix_tickets", async () => {
    const stream = [
      // L1: ticket 10 opened without activity or wait
      { ts: 100, event: "ticket_opened", repo: REPO_ALT, ticket: 10, data: { labels: ["stage:todo"] } },
      // L1: ticket 11 parked without deadline
      { ts: 105, event: "ticket_opened", repo: REPO_ALT, ticket: 11, data: { labels: ["stage:todo"] } },
      { ts: 110, event: "ticket_parked", repo: REPO_ALT, ticket: 11, data: { reason: "hold" } },
      // L2: wait cycle between 20 and 21 older than 300s
      { ts: 120, event: "observed", repo: REPO_ALT, data: { wait_edges: [{ from: `${REPO_ALT}#20`, to: `${REPO_ALT}#21`, ts: 120 }, { from: `${REPO_ALT}#21`, to: `${REPO_ALT}#20`, ts: 120 }] } },
      // L3: activity started without heartbeat > 120s
      { ts: 200, event: "activity_started", repo: REPO_ALT, ticket: 30, kind: "build", attempt: `ticket:${REPO_ALT}#30:a1`, thread: "thr-l3" },
      // S1 + S5: merged PR with zero-witness PASS and same-vendor reviewer
      { ts: 250, event: "attempt_started", repo: REPO_ALT, pr: 40, head: HEAD_1, kind: "build", model: "claude-opus-5-5", thread: "thr-b40", attempt: `ticket:${REPO_ALT}#40:a1` },
      { ts: 260, event: "gate_verdict", repo: REPO_ALT, pr: 40, head: HEAD_1, kind: "gate", model: "claude-sonnet-5-5", thread: "thr-g40", data: { verdict: "PASS", reply: `CHECK: PASS ${HEAD_1}\nPROVIDES: PASS ${HEAD_1}\nVERDICT: PASS`, witness_count: 0 } },
      { ts: 270, event: "merged", repo: REPO_ALT, pr: 40, ticket: 40, head: HEAD_1 },
      // S2: two overlapping live claims
      { ts: 300, event: "claim", repo: REPO_ALT, ticket: 50, data: { claim_id: "c-50", action: "acquire", owner: `ticket:${REPO_ALT}#50:a1`, files: ["src/app.ts"], expires_at: 5000 } },
      { ts: 305, event: "claim", repo: REPO_ALT, ticket: 51, data: { claim_id: "c-51", action: "acquire", owner: `ticket:${REPO_ALT}#51:a1`, files: ["src/"], expires_at: 5000 } },
      // S3: concurrent attempts on same logical activity
      { ts: 320, event: "activity_started", repo: REPO_ALT, pr: 60, head: HEAD_2, kind: "gate", attempt: `gate:${REPO_ALT}#60:${HEAD_2.slice(0, 7)}:a1`, thread: "thr-s3-1" },
      { ts: 325, event: "activity_started", repo: REPO_ALT, pr: 60, head: HEAD_2, kind: "gate", attempt: `gate:${REPO_ALT}#60:${HEAD_2.slice(0, 7)}:a2`, thread: "thr-s3-2" },
      // S4: request ID reuse across threads
      { ts: 350, event: "activity_started", repo: REPO_ALT, ticket: 70, kind: "build", attempt: "req-shared", thread: "thr-s4-a" },
      { ts: 355, event: "activity_started", repo: REPO_ALT, ticket: 70, kind: "build", attempt: "req-shared", thread: "thr-s4-b" },
      // S6: non-irreversible alarm + duplicate decision raise
      { ts: 380, event: "alarm_raised", data: { alarm: "tick-slow", category: "telemetry" } },
      { ts: 390, event: "decision_raised", data: { subject: "dec-dup", category: "deploy", title: "Deploy?" } },
      { ts: 395, event: "decision_raised", data: { subject: "dec-dup", category: "deploy", title: "Deploy?" } }
    ]

    const now = 1000
    const tsProps = props.check(stream, { now })
    const pyProps = runPython({ mode: "props_check", stream, now })
    expect(normTs(tsProps)).toEqual(pyProps)

    const counts = props.propsCounts(tsProps)
    expect(counts.L1).toBeGreaterThan(0)
    expect(counts.L2).toBeGreaterThan(0)
    expect(counts.L3).toBeGreaterThan(0)
    expect(counts.S1).toBeGreaterThan(0)
    expect(counts.S2).toBeGreaterThan(0)
    expect(counts.S3).toBeGreaterThan(0)
    expect(counts.S4).toBeGreaterThan(0)
    expect(counts.S5).toBeGreaterThan(0)
    expect(counts.S6).toBeGreaterThan(0)
    expect(await Effect.runPromise(props.checkEffect(stream, { now }))).toEqual(tsProps)
  })
})

describe("score Python-to-Effect-TS differential parity", () => {
  test("1. empty day -> unknown & assertAplus missing_evidence", () => {
    const day = "2026-12-08"
    const tsSc = score.scoreDay([], day)
    const tsAp = score.assertAplus(tsSc)
    const pyRes = runPython<{ scorecard: unknown; aplus: unknown }>({
      mode: "score_day",
      stream: [],
      day
    })
    expect(normTs(tsSc)).toEqual(pyRes.scorecard)
    expect(normTs(tsAp)).toEqual(pyRes.aplus)
    expect(tsAp.ok).toBe(false)
    expect(tsAp.failed_rows.length).toBe(12)
  })

  test("2. green A++ day and red mixed day", async () => {
    const day = "2026-12-08"
    const sod = Date.UTC(2026, 11, 8, 0, 0, 0) / 1000
    const greenEvents: Array<Record<string, unknown>> = [
      { ts: sod + 10, event: "main_checked", data: { state: "green" } },
      { ts: sod + 20, event: "observed" },
      { ts: sod + 22, event: "activity_scheduled", attempt: "ticket:shyamsivakumar/mac-ops#1:a1", data: { observed_ts: sod + 20 } },
      { ts: sod + 25, event: "tick_ended", data: { ms: 420 } },
      { ts: sod + 30, event: "runner_health", data: { runner: "m4", load: 12.0 } },
      { ts: sod + 40, event: "placed", kind: "build", data: { runner: "m4", needs: ["local_workspace"] } },
      { ts: sod + 50, event: "decision_raised", data: { subject: "d1", category: "deploy", title: "Ship?" } }
    ]
    for (let i = 1; i <= 150; i += 1) {
      greenEvents.push({ ts: sod + 100 + i, event: "ticket_started", repo: REPO_ALT, ticket: i, attempt: 1 })
      greenEvents.push({
        ts: sod + 200 + i,
        event: "attempt_started",
        repo: REPO_ALT,
        pr: i,
        head: HEAD_1,
        kind: "build",
        model: "claude-opus-5-5",
        thread: `tb-${i}`,
        attempt: `ticket:${REPO_ALT}#${i}:a1`
      })
      greenEvents.push({
        ts: sod + 300 + i,
        event: "gate_verdict",
        repo: REPO_ALT,
        pr: i,
        head: HEAD_1,
        kind: "gate",
        model: "gpt-6.2-astra",
        thread: `tg-${i}`,
        data: {
          verdict: "PASS",
          reply: `CHECK: PASS ${HEAD_1}\nPROVIDES: PASS ${HEAD_1}\nVERDICT: PASS`,
          witness_count: 2
        }
      })
      greenEvents.push({
        ts: sod + 400 + i,
        event: "attempt_ended",
        repo: REPO_ALT,
        ticket: i,
        pr: i,
        head: HEAD_1,
        thread: `tb-${i}`,
        attempt: `ticket:${REPO_ALT}#${i}:a1`,
        data: { outcome: "completed" }
      })
      greenEvents.push({ ts: sod + 400 + i, event: "merged", repo: REPO_ALT, pr: i, ticket: i, head: HEAD_1 })
      greenEvents.push({ ts: sod + 405 + i, event: "ticket_closed", repo: REPO_ALT, ticket: i })
    }

    const tsGreen = score.scoreDay(greenEvents, day, {
      now: sod + 1000,
      lines: { runtime: 3200, old: 0 },
      live_read_tests: 0
    })
    const tsGreenAp = score.assertAplus(tsGreen)
    const pyGreen = runPython<{ scorecard: unknown; aplus: unknown }>({
      mode: "score_day",
      stream: greenEvents,
      day,
      now: sod + 1000,
      lines: { runtime: 3200, old: 0 },
      live_read_tests: 0
    })
    expect(normTs(tsGreen)).toEqual(pyGreen.scorecard)
    expect(normTs(tsGreenAp)).toEqual(pyGreen.aplus)
    expect(tsGreenAp.ok).toBe(true)

    // Failing day with recorded L1 violation + heal + unhealed S4 + worker timeout + red main
    const redEvents = [
      { ts: sod + 10, event: "main_checked", data: { state: "red" } },
      { ts: sod + 20, event: "alarm_raised", data: { alarm: "tick-dead", category: "telemetry" } },
      { ts: sod + 30, event: "property_violated", data: { property: "L1", subject: `${REPO}#1`, signature: "no_activity_or_wait" } },
      { ts: sod + 60, event: "property_healed", data: { property: "L1", subject: `${REPO}#1`, signature: "no_activity_or_wait" } },
      { ts: sod + 70, event: "property_violated", data: { property: "S4", subject: "req-dup", signature: "request_id_reuse" } },
      { ts: sod + 80, event: "worker_timeout" },
      { ts: sod + 90, event: "tick_ended", data: { duration_ms: 2500 } }
    ]
    const tsRed = score.scoreDay(redEvents, day, { now: sod + 500, lines: 5500, live_read_tests: 2 })
    const tsRedAp = score.assertAplus(tsRed)
    const pyRed = runPython<{ scorecard: unknown; aplus: unknown }>({
      mode: "score_day",
      stream: redEvents,
      day,
      now: sod + 500,
      lines: 5500,
      live_read_tests: 2
    })
    expect(normTs(tsRed)).toEqual(pyRed.scorecard)
    expect(normTs(tsRedAp)).toEqual(pyRed.aplus)
    expect(tsRedAp.ok).toBe(false)
    expect(await Effect.runPromise(score.scoreDayEffect(redEvents, day, { now: sod + 500, lines: 5500, live_read_tests: 2 }))).toEqual(tsRed)
    expect(await Effect.runPromise(score.assertAplusEffect(tsRed))).toEqual(tsRedAp)
  })
})
