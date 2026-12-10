import { existsSync, readdirSync } from "node:fs"
import { readdir, readFile, stat } from "node:fs/promises"
import os from "node:os"
import path from "node:path"
import { gunzipSync } from "node:zlib"
import { Cause, Effect, Exit } from "effect"
import { loadAcpRegistry, serveAcpSupervisor } from "./acp"
import { deliverAcpWorktree, prepareAcpWorktree } from "./acp_delivery"
import * as ask from "./ask"
import { evaluateSessions } from "./behavioral"
import { discardCheckpoint, listCheckpoints, pauseAndCheckpoint, resumeFromCheckpoint, type CaptureMode, type PausedBy } from "./checkpoint"
import { runCheckSuite } from "./ci"
import * as claims from "./claims"
import { answer as answerDecision, enqueue as enqueueDecision, pending as pendingDecisions } from "./decision_queue"
import { EVENT_KINDS, JOURNAL_SCHEMA_VERSION } from "./events.generated"
import * as fix from "./fix"
import * as gate from "./gate"
import { getHeavyStatus, runHeavyCommand } from "./heavy"
import { installCoordinator } from "./install"
import { JournalReadError, readJournal } from "./journal"
import { parse as parseJournalStream, state as foldJournalState, type CoercedEvent, type ParsedEventStream } from "./journal_views"
import * as land from "./land"
import * as launch from "./launch"
import { loadEvalCases, runSelfHealingEvals } from "./learn"
import { runMedicCheck } from "./medic"
import * as place from "./place"
import * as props from "./props"
import * as reap from "./reap"
import * as route from "./route"
import { buildIsolatedCommand, checkHostIsolation, DEFAULT_BUILDER_HOME, DEFAULT_WRAPPER_PATH, killAgentPid, runIsolationProbes } from "./sandbox"
import * as score from "./score"
import { listServices, registerService, startServiceProxy, unregisterService } from "./service_proxy"
import { DEFAULT_MAX_IN_FLIGHT, collectReplayTargets, makeFakeAdapters, makeSyntheticDryRunPlan, planActivitiesFromJournal, runShell, type TargetRef } from "./shell"
import { discoverSkills, filterSkillsForRole, renderSkillsPromptBlock } from "./skills"
import * as start from "./start"
import { formatStatusLine, summarizeStatus } from "./status_line"
import { checkGateTamper, verifyWorktreeDelivery, type PrSnapshot } from "./tamper"
import { DEFAULT_DECISIONS_PATH, DEFAULT_JOURNAL_DIR, DEFAULT_RUNNERS_CFG, readTickJournal, runTick, workflowState, type TickResult } from "./tick"
import { runTicketCli } from "./ticket"
import { recordManifest, verifyManifest } from "./ui_evidence"
import { cmpStr, isRecord, resolveRepoRoot, splitLines, type UnknownRecord } from "./util"

export const CLI_VERSION = "0.1.0"
const DECIDE_MODULES = ["gate", "land", "claims", "route", "fix", "props", "score"] as const
type DecideModule = (typeof DECIDE_MODULES)[number]
const SUPPORTED_MUTATIONS: ReadonlySet<string> = new Set(["gate-pass-flip"])
interface CliOutput { readonly code: number; readonly stdout?: string; readonly stderr?: string }

const VALUE_FLAG_MAP: Readonly<Record<string, keyof FlagValues>> = {
  "--decisions": "decisions", "--owner-board": "ownerBoard", "--config": "configPath", "--models": "modelsPath",
  "--since": "since", "--until": "until", "--workflow": "workflow", "--module": "moduleName", "--repo": "repo",
  "--pr": "pr", "--head": "head", "--base": "base", "--mutate": "mutate", "--max-in-flight": "maxInFlight", "--day": "day", "--now": "now",
  "--state-dir": "stateDir", "--log-dir": "logDir", "--journal-dir": "journalDir", "--poll-interval": "pollInterval",
  "--worktree": "worktree", "--allowed": "allowed", "--before": "before", "--after": "after",
  "--dir": "dir", "--min": "min", "--limit": "limit", "--cases": "cases", "--out": "out",
  "--proof": "proof", "--home": "home", "--checkout": "checkout",
  "--blocked-file": "blockedFile", "--decisions-file": "decisionsFile", "--hours": "hours", "--stall-minutes": "stallMinutes", "--queue": "queuePath",
  "--script": "script", "--project": "project", "--branch": "branch", "--port": "port", "--pid": "pid", "--host": "host", "--health-path": "healthPath",
  "--proxy-port": "proxyPort", "--session": "session", "--id": "id", "--reason": "reason", "--by": "by", "--runner": "runner", "--model": "model",
  "--steer": "steer", "--revision": "revision", "--capture-mode": "captureMode", "--roots": "roots", "--manifest": "manifest", "--role": "role", "--max-bytes": "maxBytes"
}
const BOOL_FLAG_MAP: Readonly<Record<string, keyof FlagBools>> = {
  "--json": "json", "--dry-run": "dryRun", "--offline-replay": "offlineReplay", "--all-deciders": "allDeciders",
  "--props": "withProps", "--assert-aplus": "assertAplus", "--auto": "auto", "--full": "full", "--verify": "verify",
  "--once": "once", "--include-user": "includeUser", "--sandbox-only": "sandboxOnly"
}
interface FlagValues {
  journalPath?: string; decisions?: string; ownerBoard?: string; configPath?: string; modelsPath?: string; since?: string; until?: string; workflow?: string
  moduleName?: string; repo?: string; pr?: string; head?: string; base?: string; mutate?: string; maxInFlight?: string; day?: string; now?: string
  stateDir?: string; logDir?: string; journalDir?: string; pollInterval?: string; worktree?: string; allowed?: string; before?: string; after?: string
  dir?: string; min?: string; limit?: string; cases?: string; out?: string; proof?: string; home?: string; checkout?: string
  blockedFile?: string; decisionsFile?: string; hours?: string; stallMinutes?: string; queuePath?: string; script?: string; project?: string; branch?: string
  port?: string; pid?: string; host?: string; healthPath?: string; proxyPort?: string; session?: string; id?: string; reason?: string; by?: string
  runner?: string; model?: string; steer?: string; revision?: string; captureMode?: string; roots?: string; manifest?: string; role?: string; maxBytes?: string
}
interface FlagBools {
  json: boolean; dryRun: boolean; offlineReplay: boolean; allDeciders: boolean; withProps: boolean; assertAplus: boolean
  auto: boolean; full: boolean; verify: boolean; once: boolean; includeUser: boolean; sandboxOnly: boolean
}
interface ParsedFlags extends FlagValues, FlagBools { readonly positional: Array<string>; readonly journalPaths: Array<string>; readonly error?: string }

const parseFlags = (args: ReadonlyArray<string>, allowedFlags: ReadonlySet<string>): ParsedFlags => {
  const bools: FlagBools = { json: false, dryRun: false, offlineReplay: false, allDeciders: false, withProps: false, assertAplus: false, auto: false, full: false, verify: false, once: false, includeUser: false, sandboxOnly: false }
  const vals: FlagValues = {}
  const positional: Array<string> = []
  const journalPaths: Array<string> = []
  const assign = (flag: string, val: string) => {
    if (flag === "--journal") { vals.journalPath = val; journalPaths.push(val); return }
    const k = VALUE_FLAG_MAP[flag]
    if (k) vals[k] = val
  }
  const fail = (error: string): ParsedFlags => ({ ...bools, positional, journalPaths, error })
  for (let i = 0; i < args.length; i += 1) {
    const arg = args[i]
    if (arg === undefined) continue
    const bKey = BOOL_FLAG_MAP[arg]
    if (bKey && allowedFlags.has(arg)) { bools[bKey] = true; continue }
    if (arg.startsWith("--") && arg.includes("=")) {
      const eq = arg.indexOf("=")
      const flag = arg.slice(0, eq), val = arg.slice(eq + 1)
      if (!allowedFlags.has(flag) || (flag !== "--journal" && !(flag in VALUE_FLAG_MAP))) return fail(`Unknown flag: ${flag}`)
      if (!val) return fail(`Missing value for ${flag}`)
      assign(flag, val)
    } else if ((arg === "--journal" || arg in VALUE_FLAG_MAP) && allowedFlags.has(arg)) {
      const next = args[i + 1]
      if (next === undefined || next.startsWith("-")) return fail(`Missing value for ${arg}`)
      assign(arg, next)
      i += 1
    } else if (arg.startsWith("-")) return fail(`Unknown flag: ${arg}`)
    else positional.push(arg)
  }
  return { ...bools, ...vals, positional, journalPaths }
}

const formatHelp = (): string => [
  "coord (coordinator CLI)", "Usage:",
  "  coord version [--json]", "  coord status [--journal <path>] [--json]",
  "  coord status-line [--journal-dir <p>] [--blocked-file <p>] [--decisions-file <p>] [--hours <n>] [--stall-minutes <n>] [--now <ts>] [--json]",
  "  coord decision-queue <enqueue|pending|answer> [--queue <p>] [--journal-dir <p>] [--now <ts>] [--once] [--json] ...",
  "  coord journal validate <path> [--json]",
  "  coord replay <journal.jsonl[.gz]> [--mutate <mode>] [--all-deciders] [--props] [--json]",
  "  coord decide --module <gate|land|claims|route|fix|props|score> --journal <path> [--repo <owner/repo>] [--pr <n>] [--head <sha>] [--base <branch>] [--day YYYY-MM-DD] [--json]",
  "  coord props <journal.jsonl> [--now <ts>] [--json]",
  "  coord score --day YYYY-MM-DD [--journal <path>] [--now <ts>] [--assert-aplus] [--json]",
  "  coord shell --dry-run [--journal <path>] [--json]",
  "  coord tick [--dry-run] [--offline-replay] [--journal <path>] [--workflow <owner/repo#n>] [--json]",
  "  coord probe [--json]",
  "  coord acp-serve [--state-dir <p>] [--log-dir <p>] [--journal-dir <p>] [--config <p>] [--poll-interval <ms>]",
  "  coord tamper-check [--worktree <p>] [--base <ref>] [--allowed <csv>] [--before <json>] [--after <json>] [--json]",
  "  coord ui-evidence <record|verify> --dir <p> --head <sha> [--repo <owner/repo>] [--min <n>] [--json]",
  "  coord behavioral [--auto] [--limit <n>] [--json] [<path>...]",
  "  coord learn [--cases <p>] [--json]",
  "  coord check [--full] [--dry-run] [--proof <p>] [--repo <p>] [--json]",
  "  coord heavy <status|run> ...",
  "  coord ticket <list|view|status|validate|open|close> ...",
  "  coord install [--dry-run] [--verify] [--home <p>] [--checkout <p>] [--json]",
  "  coord proxy <register|unregister|ls|serve> ...",
  "  coord medic [--journal <p>] [--state-dir <p>] [--models <p>] [--dry-run] [--now <ms>] [--json]",
  "  coord checkpoint <pause|resume|ls|discard> ...",
  "  coord skills <ls|prompt> [--repo <p>] [--role <r>] [--sandbox-only] [--include-user] [--json]",
  "  coord auth <status|setup|claude|codex|cursor> [--dry-run] [--json]"
].join("\n")

const collectAutoSessionPaths = (): Array<string> => {
  const home = os.homedir(), out: Array<string> = []
  const pushJsonl = (dir: string) => {
    if (!existsSync(dir)) return
    try { for (const f of readdirSync(dir)) if (f.endsWith(".jsonl")) out.push(path.join(dir, f)) } catch {}
  }
  try { for (const d of readdirSync(path.join(home, ".pi"))) if (d.startsWith("agent") && existsSync(path.join(home, ".pi", d, "sessions"))) for (const s of readdirSync(path.join(home, ".pi", d, "sessions"))) pushJsonl(path.join(home, ".pi", d, "sessions", s)) } catch {}
  const claudeProj = path.join(home, ".claude", "projects")
  if (existsSync(claudeProj)) { try { for (const p of readdirSync(claudeProj)) pushJsonl(path.join(claudeProj, p)) } catch {} }
  const sessDir = path.join(home, "Library", "Logs", "coordinator", "sessions")
  if (existsSync(sessDir)) { try { for (const f of readdirSync(sessDir)) if (f.endsWith(".log")) out.push(path.join(sessDir, f)) } catch {} }
  return out.sort(cmpStr)
}

const errMsg = (c: unknown): string => (c instanceof Error ? c.message : String(c))

const readJournalStream = Effect.fn("readJournalStream")(function*(targetPath: string): Effect.fn.Return<ParsedEventStream, JournalReadError> {
  const resolved = path.resolve(targetPath)
  const info = yield* Effect.tryPromise({ try: () => stat(resolved), catch: (c) => new JournalReadError({ path: resolved, message: `Cannot stat journal path: ${errMsg(c)}` }) })
  let files: ReadonlyArray<string> = [resolved]
  if (info.isDirectory()) {
    const entries = yield* Effect.tryPromise({ try: () => readdir(resolved), catch: (c) => new JournalReadError({ path: resolved, message: `Cannot read journal directory: ${errMsg(c)}` }) })
    files = entries.filter((n) => n.startsWith("events-") && n.endsWith(".jsonl")).sort().map((n) => path.join(resolved, n))
    if (files.length === 0) return yield* new JournalReadError({ path: resolved, message: `No events-*.jsonl files found in ${resolved}` })
  }
  const allLines: Array<string> = []
  for (const fp of files) {
    const content = yield* Effect.tryPromise({
      try: async () => (fp.endsWith(".gz") ? gunzipSync(await readFile(fp)).toString("utf8") : await readFile(fp, "utf8")),
      catch: (c) => new JournalReadError({ path: fp, message: `Failed to read journal file: ${errMsg(c)}` })
    })
    allLines.push(...splitLines(content))
  }
  return parseJournalStream(allLines)
})

const pathExists = async (p: string): Promise<boolean> => { try { await stat(path.resolve(p)); return true } catch { return false } }
const withReadErr = (cmd: string, eff: Effect.Effect<CliOutput, JournalReadError>): Effect.Effect<CliOutput> =>
  eff.pipe(Effect.catchTag("JournalReadError", (err) => Effect.succeed<CliOutput>({ code: 1, stderr: `${cmd}: ${err.message}` })))

const handleStatus = (journalPath: string, json: boolean): Effect.Effect<CliOutput> =>
  withReadErr("coord status", readJournal(journalPath).pipe(Effect.map((res): CliOutput => {
    let latestTs: number | null = null
    const countsByKind: Record<string, number> = {}
    for (const ev of res.events) {
      if (latestTs === null || ev.ts > latestTs) latestTs = ev.ts
      countsByKind[ev.event] = (countsByKind[ev.event] ?? 0) + 1
    }
    const payload = { path: path.resolve(journalPath), events: res.events.length, malformed: res.malformedCount, unknown_kinds: res.unknownCount, latest_ts: latestTs, counts_by_kind: countsByKind }
    return { code: 0, stdout: json ? JSON.stringify(payload) : `journal: ${payload.path}\nevents: ${payload.events}, malformed: ${payload.malformed}, unknown_kinds: ${payload.unknown_kinds}\nlatest_ts: ${payload.latest_ts ?? "none"}` }
  })))

const handleJournalValidate = (targetPath: string, json: boolean): Effect.Effect<CliOutput> =>
  withReadErr("coord journal validate", readJournal(targetPath).pipe(Effect.map((res): CliOutput => {
    const ok = res.malformedCount === 0
    const payload = { ok, path: path.resolve(targetPath), events: res.events.length, malformed: res.malformedCount, unknown_kinds: res.unknownCount, unknown_kind_counts: res.unknownKinds }
    return { code: ok ? 0 : 1, stdout: json ? JSON.stringify(payload) : `${ok ? "VALID" : "INVALID"} ${payload.path}: events=${payload.events} malformed=${payload.malformed} unknown_kinds=${payload.unknown_kinds}` }
  })))

const computeAllDecidersSnapshot = (stream: ParsedEventStream, effNow: number) => {
  const claimsSt = claims.reduce(stream.events, { now: effNow })
  const routeSt = route.fold(stream.events, { now: effNow })
  const launchPl = launch.plan({ events: stream.events, now: effNow }, [])
  const reapPl = reap.dead(stream.events, effNow)
  const startRes = start.ready({ events: stream.events, now: effNow })
  const askSt = ask.evaluate(stream.events, { now: effNow })
  const probes = {
    macops_gate: place.place(stream.events, { repo: "shyamsivakumar/mac-ops", kind: "gate" }, DEFAULT_RUNNERS_CFG, { now: effNow }),
    macops_build: place.place(stream.events, { repo: "shyamsivakumar/mac-ops", kind: "build" }, DEFAULT_RUNNERS_CFG, { now: effNow }),
    ios_build: place.place(stream.events, { repo: "shyamsivakumar/tunerise", kind: "build" }, DEFAULT_RUNNERS_CFG, { now: effNow })
  }
  return {
    claims: { live: claimsSt.live.map((c) => c.claim_id).sort(cmpStr), expired: claimsSt.expired.map((c) => c.claim_id).sort(cmpStr), release_count: claims.releaseEvents(claimsSt).length },
    route: { build: route.pick(routeSt, { task_type: "standard" }).entry_id, gate: route.pick(routeSt, { kind: "gate" }).entry_id, fix: route.pick(routeSt, { kind: "fix" }).entry_id, blocked: Object.keys(routeSt.limits).sort(cmpStr) },
    launch: { attempts: launchPl.attempts.map((a) => `${String(a.event ?? "")}:${String(a.attempt ?? "")}:${String(a.thread ?? "")}`).sort(cmpStr), requests: launchPl.requests.map((r) => r.attempt).sort(cmpStr), skipped: launchPl.skipped.length },
    reap: { runs: reapPl.runs.map((r) => `${r.run_id}|${r.category}|${r.reason}|${r.action}`).sort(cmpStr), claims: reapPl.claims.map((c) => `${c.claim_id}|${c.reason}`).sort(cmpStr) },
    start: { start: startRes.start.map((c) => `${c.repo}#${c.ticket}:${c.attempt}`).sort(cmpStr), refused: startRes.refused.map((r) => `${r.repo}#${r.ticket}:${r.reason}:${r.category}`).sort(cmpStr), parked: startRes.parked.map((p) => `${p.repo}#${p.ticket}:${p.label}`).sort(cmpStr) },
    ask: { cards: askSt.cards.map((c) => `${c.id}|${c.board}|${c.category}|${c.kind}`).sort(cmpStr), withdrawn: askSt.withdrawn.map((w) => `${w.id}|${w.reason}`).sort(cmpStr) },
    place: Object.fromEntries(Object.entries(probes).map(([k, p]) => [k, `${p.status}|${p.runner ?? "-"}|${p.reason}`]))
  }
}

const handleReplay = (targetPath: string, mutate: string | null, json: boolean, allDeciders = false, withProps = false): Effect.Effect<CliOutput> => {
  if (mutate !== null && !SUPPORTED_MUTATIONS.has(mutate)) return Effect.succeed({ code: 1, stderr: `coord replay: unknown mutate mode ${mutate}` })
  return withReadErr("coord replay", readJournalStream(targetPath).pipe(Effect.map((stream): CliOutput => {
    const jstate = foldJournalState(stream)
    const prDecisions: Record<string, { readonly gate: gate.GateVerdict; readonly fix: fix.FixAction; readonly land: land.LandAction; readonly land_reason: string }> = {}
    for (const { repo, pr, head, base } of collectReplayTargets(jstate, stream)) {
      const g = gate.decide(stream.events, repo, pr, head, { base })
      const f = fix.decide(stream.events, { repo, pr, head, base })
      const l = land.decide(stream.events, repo, pr, { head, base })
      prDecisions[`${repo}#${pr}@${head}`] = { gate: mutate === "gate-pass-flip" && g.verdict === "PASS" ? "FAIL" : g.verdict, fix: f.action, land: l.action, land_reason: l.reason }
    }
    const maxTs = stream.events.reduce((m, e) => (e.ts > m ? e.ts : m), -1)
    const effNow = maxTs >= 0 ? maxTs + 1 : 0
    const p = withProps || allDeciders ? props.check(stream.events, { now: effNow }) : null
    const payload = {
      pr_decisions: prDecisions,
      open_prs: Object.keys(jstate.open_prs).sort(cmpStr),
      merged_prs: Object.keys(jstate.merged_prs).sort(cmpStr),
      closed_prs: Object.keys(jstate.closed_prs).sort(cmpStr),
      unknown_count: jstate.unknown.length,
      unreadable: jstate.unreadable,
      mutate,
      ...(allDeciders ? { deciders: computeAllDecidersSnapshot(stream, effNow) } : {}),
      ...(p ? { props: { ok: props.propsOk(p), counts: props.propsCounts(p), violation_count: p.violations.length, heal_count: p.heals.length, fix_ticket_count: p.fix_tickets.length } } : {})
    }
    if (json) return { code: 0, stdout: JSON.stringify(payload) }
    const lines = Object.entries(prDecisions).map(([k, d]) => `${k}: gate=${d.gate} fix=${d.fix} land=${d.land} (${d.land_reason})`)
    lines.push(`open=${payload.open_prs.length} merged=${payload.merged_prs.length} closed=${payload.closed_prs.length} unknown=${payload.unknown_count} unreadable=${payload.unreadable}`)
    return { code: 0, stdout: lines.join("\n") }
  })))
}

const parseOptNum = (raw: string | undefined, label = "--now"): { readonly value?: number; readonly error?: string } => {
  if (raw === undefined) return {}
  const num = Number(raw)
  return Number.isFinite(num) ? { value: num } : { error: `Invalid numeric ${label} value: ${raw}` }
}

const handleProps = (journalPath: string, nowTs: number | undefined, json: boolean): Effect.Effect<CliOutput> =>
  withReadErr("coord props", readJournalStream(journalPath).pipe(Effect.map((stream): CliOutput => {
    const res = props.check(stream.events, nowTs === undefined ? undefined : { now: nowTs })
    return { code: 0, stdout: json ? JSON.stringify({ module: "props", ...props.propsToDict(res) }) : `props: violations=${res.violations.length} heals=${res.heals.length} fix_tickets=${res.fix_tickets.length}` }
  })))

const handleScore = (journalPath: string, day: string, nowTs: number | undefined, doAssertAplus: boolean, json: boolean): Effect.Effect<CliOutput> =>
  withReadErr("coord score", readJournalStream(journalPath).pipe(Effect.map((stream): CliOutput => {
    const card = score.scoreDay(stream.events, day, nowTs === undefined ? undefined : { now: nowTs })
    const aplus = score.assertAplus(card)
    return { code: doAssertAplus && !aplus.ok ? 1 : 0, stdout: json ? JSON.stringify({ module: "score", scorecard: score.scorecardToDict(card), aplus: score.aplusToDict(aplus) }) : `score ${day}: aplus=${aplus.ok ? "PASS" : "FAIL"} failed_rows=[${aplus.failed_rows.join(",")}]` }
  })))

const handleDecide = (args: {
  readonly moduleName: DecideModule; readonly journalPath: string; readonly repo?: string; readonly pr?: number
  readonly head?: string; readonly base?: string; readonly day?: string; readonly now?: number; readonly assertAplus?: boolean; readonly json: boolean
}): Effect.Effect<CliOutput> => {
  if (args.moduleName === "props") return handleProps(args.journalPath, args.now, args.json)
  if (args.moduleName === "score") return handleScore(args.journalPath, args.day ?? new Date().toISOString().slice(0, 10), args.now, Boolean(args.assertAplus), args.json)
  return withReadErr("coord decide", readJournalStream(args.journalPath).pipe(Effect.map((stream): CliOutput => {
    const { moduleName } = args
    if (moduleName === "claims") {
      const res = claims.reduce(stream.events)
      return { code: 0, stdout: args.json ? JSON.stringify({ module: "claims", ...res }) : `claims: live=${res.live.length} expired=${res.expired.length} unknown=${res.unknown.length}` }
    }
    if (moduleName === "route") {
      const res = route.pick(route.fold(stream.events), { task_type: "standard" })
      return { code: 0, stdout: args.json ? JSON.stringify({ module: "route", ...res }) : `route: entry=${res.entry_id} identity=${res.identity} reason=${res.reason}` }
    }
    const jstate = foldJournalState(stream)
    const runDecider = (t: { readonly repo: string; readonly pr: number; readonly head: string | null; readonly base: string | null }) =>
      moduleName === "gate" ? gate.decide(stream.events, t.repo, t.pr, t.head!, { base: t.base })
        : moduleName === "land" ? land.decide(stream.events, t.repo, t.pr, { head: t.head, base: t.base })
        : fix.decide(stream.events, { repo: t.repo, pr: t.pr, head: t.head, base: t.base })
    const decideSingle = (t: { readonly repo: string; readonly pr: number; readonly head: string | null; readonly base: string | null }): CliOutput => {
      if (moduleName === "gate" && !t.head) return { code: 1, stderr: `coord decide: no head found for ${t.repo}#${t.pr}; pass --head <sha>` }
      const dec = runDecider(t)
      const payload = moduleName === "gate" ? { module: moduleName, repo: t.repo, pr: t.pr, head: t.head, base: t.base, ...dec } : { module: moduleName, repo: t.repo, pr: t.pr, base: t.base, ...dec }
      const text = moduleName === "gate" ? `gate ${t.repo}#${t.pr}@${t.head}: ${(dec as gate.GateDecision).verdict}` : `${moduleName} ${t.repo}#${t.pr}@${(dec as { head?: string | null }).head ?? "-"}: ${(dec as { action: string }).action} (${(dec as { reason: string }).reason})`
      return { code: 0, stdout: args.json ? JSON.stringify(payload) : text }
    }
    if (args.repo && args.pr !== undefined) {
      const pv = jstate.open_prs[`${args.repo}#${args.pr}`] ?? jstate.merged_prs[`${args.repo}#${args.pr}`] ?? jstate.closed_prs[`${args.repo}#${args.pr}`]
      let latestHead: string | null = null
      for (const ev of stream.events) if (ev.repo === args.repo && ev.pr === args.pr && ev.head) latestHead = ev.head
      return decideSingle({ repo: args.repo, pr: args.pr, head: args.head ?? pv?.head ?? latestHead, base: args.base ?? pv?.base ?? null })
    }
    const matching: Array<TargetRef> = collectReplayTargets(jstate, stream).filter((t) => (args.repo === undefined || t.repo === args.repo) && (args.pr === undefined || t.pr === args.pr) && (args.head === undefined || t.head === args.head))
    if (matching.length === 1) {
      const o = matching[0]!
      return decideSingle({ repo: o.repo, pr: o.pr, head: args.head ?? o.head, base: args.base ?? o.base })
    }
    if (matching.length === 0) {
      const empty = moduleName === "gate"
        ? { module: "gate", repo: args.repo ?? null, pr: args.pr ?? null, head: args.head ?? null, base: args.base ?? null, verdict: "none" as const, unknown: [], threads: [], rejected: [] }
        : moduleName === "land"
          ? { module: "land", repo: args.repo ?? null, pr: args.pr ?? null, base: args.base ?? null, action: "wait" as const, reason: "no_head", head: null, ticket: null, unknown: [] }
          : { module: "fix", repo: args.repo ?? null, pr: args.pr ?? null, base: args.base ?? null, action: "wait" as const, reason: "no_head", brief: null, head: null, rounds: 0, findings: [], unknown: [] }
      return { code: 0, stdout: args.json ? JSON.stringify(empty) : `${moduleName}: ${moduleName === "gate" ? "none (no targets)" : "wait (no_head)"}` }
    }
    const decisions = Object.fromEntries(matching.map((t) => [`${t.repo}#${t.pr}@${t.head}`, runDecider({ ...t, base: args.base ?? t.base })]))
    return { code: 0, stdout: args.json ? JSON.stringify({ module: moduleName, decisions }) : `${moduleName}: ${matching.length} target(s)` }
  })))
}

const handleShellDryRun = (journalPath: string | undefined, maxInFlight: number, json: boolean): Effect.Effect<CliOutput> =>
  withReadErr("coord shell", Effect.gen(function*() {
    let source: "journal" | "synthetic_dry_run" = "synthetic_dry_run", resolvedPath: string | null = null, plan = makeSyntheticDryRunPlan()
    const candPath = journalPath ?? process.env.COORD_JOURNAL_DIR ?? ((yield* Effect.promise(() => pathExists(DEFAULT_JOURNAL_DIR))) ? DEFAULT_JOURNAL_DIR : undefined)
    if (candPath !== undefined) {
      plan = planActivitiesFromJournal(yield* readJournalStream(candPath))
      source = "journal"
      resolvedPath = path.resolve(candPath)
    }
    const fake = makeFakeAdapters({ dryRun: true, baseTs: plan.baseTs })
    const res = yield* runShell(plan.activities, fake.adapters, { dryRun: true, maxInFlight, baseTs: plan.baseTs }).pipe(Effect.mapError((err) => new JournalReadError({ path: resolvedPath ?? "<synthetic>", message: err.message })))
    const payload = {
      dry_run: true, source, journal_path: resolvedPath,
      planned: res.planned.map((a) => ({ id: a.id, kind: a.payload.kind, repo: a.payload.repo, pr: a.payload.pr, head: a.payload.head, action: a.payload.actionDetail, source: a.payload.source })),
      executed: res.executed, events: res.events,
      concurrency: { max_in_flight: res.concurrency.maxInFlight, peak_in_flight: res.concurrency.peakInFlight, total: res.concurrency.total, succeeded: res.concurrency.succeeded, failed: res.concurrency.failed }
    }
    if (json) return { code: 0, stdout: JSON.stringify(payload) }
    return { code: 0, stdout: [`shell --dry-run (${source}${resolvedPath ? `: ${resolvedPath}` : ""})`, `planned=${payload.planned.length} executed=${payload.executed.length} events=${payload.events.length} peak_in_flight=${payload.concurrency.peak_in_flight}/${payload.concurrency.max_in_flight}`, ...payload.executed.map((e) => `  ${e.activityId} -> ${e.outcome} (attempts=${e.attempts})`)].join("\n") }
  }))

export const runCli = (argv: ReadonlyArray<string>): Effect.Effect<CliOutput> =>
  Effect.gen(function*() {
    const [cmd, ...rest] = argv
    if (!cmd || cmd === "help" || cmd === "--help" || cmd === "-h") return { code: 0, stdout: formatHelp() }
    if (cmd === "version" || cmd === "--version") {
      const f = parseFlags(rest, new Set(["--json"]))
      if (f.error) return { code: 1, stderr: `coord version: ${f.error}` }
      return { code: 0, stdout: f.json ? JSON.stringify({ version: CLI_VERSION, schema_version: JOURNAL_SCHEMA_VERSION, event_kinds: EVENT_KINDS.length }) : `coord ${CLI_VERSION} (schema v${JOURNAL_SCHEMA_VERSION}, ${EVENT_KINDS.length} event kinds)` }
    }
    if (cmd === "status") {
      const f = parseFlags(rest, new Set(["--json", "--journal"]))
      if (f.error) return { code: 1, stderr: `coord status: ${f.error}` }
      if (f.positional.length > 0) return { code: 1, stderr: `coord status: unexpected argument ${f.positional[0]}` }
      return yield* handleStatus(f.journalPath ?? DEFAULT_JOURNAL_DIR, f.json)
    }
    if (cmd === "journal") {
      const [subcmd, ...subrest] = rest
      if (subcmd !== "validate") return { code: 1, stderr: `coord journal: unknown subcommand ${subcmd ?? "(missing)"}. Expected: validate` }
      const f = parseFlags(subrest, new Set(["--json"]))
      if (f.error) return { code: 1, stderr: `coord journal validate: ${f.error}` }
      if (!f.positional[0] || f.positional.length > 1) return { code: 1, stderr: "coord journal validate: expected exactly one <path> argument" }
      return yield* handleJournalValidate(f.positional[0], f.json)
    }
    if (cmd === "replay") {
      const f = parseFlags(rest, new Set(["--json", "--mutate", "--all-deciders", "--props"]))
      if (f.error) return { code: 1, stderr: `coord replay: ${f.error}` }
      if (!f.positional[0] || f.positional.length > 1) return { code: 1, stderr: "coord replay: expected exactly one <journal.jsonl> argument" }
      return yield* handleReplay(f.positional[0], f.mutate ?? null, f.json, f.allDeciders, f.withProps)
    }
    if (cmd === "decide") {
      const f = parseFlags(rest, new Set(["--json", "--journal", "--module", "--repo", "--pr", "--head", "--base", "--day", "--now", "--assert-aplus"]))
      if (f.error) return { code: 1, stderr: `coord decide: ${f.error}` }
      if (f.positional.length > 0) return { code: 1, stderr: `coord decide: unexpected argument ${f.positional[0]}` }
      if (!f.moduleName || !(DECIDE_MODULES as ReadonlyArray<string>).includes(f.moduleName)) return { code: 1, stderr: `coord decide: --module must be one of ${DECIDE_MODULES.join("|")}` }
      if (!f.journalPath) return { code: 1, stderr: "coord decide: --journal <path> is required" }
      if (f.pr !== undefined && !/^[1-9][0-9]*$/.test(f.pr)) return { code: 1, stderr: `coord decide: --pr must be a positive integer, got ${f.pr}` }
      const pNow = parseOptNum(f.now)
      if (pNow.error) return { code: 1, stderr: `coord decide: ${pNow.error}` }
      return yield* handleDecide({ moduleName: f.moduleName as DecideModule, journalPath: f.journalPath, repo: f.repo, pr: f.pr ? Number.parseInt(f.pr, 10) : undefined, head: f.head, base: f.base, day: f.day, now: pNow.value, assertAplus: f.assertAplus, json: f.json })
    }
    if (cmd === "props") {
      const f = parseFlags(rest, new Set(["--json", "--journal", "--now"]))
      if (f.error) return { code: 1, stderr: `coord props: ${f.error}` }
      const target = f.journalPath ?? f.positional[0]
      if (!target || f.positional.length > (f.journalPath ? 0 : 1)) return { code: 1, stderr: "coord props: expected one <journal.jsonl> path" }
      const pNow = parseOptNum(f.now)
      if (pNow.error) return { code: 1, stderr: `coord props: ${pNow.error}` }
      return yield* handleProps(target, pNow.value, f.json)
    }
    if (cmd === "score") {
      const f = parseFlags(rest, new Set(["--json", "--journal", "--day", "--now", "--assert-aplus"]))
      if (f.error) return { code: 1, stderr: `coord score: ${f.error}` }
      if (f.positional.length > 0) return { code: 1, stderr: `coord score: unexpected argument ${f.positional[0]}` }
      if (!f.day || !/^\d{4}-\d{2}-\d{2}$/.test(f.day)) return { code: 1, stderr: "coord score: --day YYYY-MM-DD is required" }
      const pNow = parseOptNum(f.now)
      if (pNow.error) return { code: 1, stderr: `coord score: ${pNow.error}` }
      return yield* handleScore(f.journalPath ?? DEFAULT_JOURNAL_DIR, f.day, pNow.value, f.assertAplus, f.json)
    }
    if (cmd === "shell") {
      const f = parseFlags(rest, new Set(["--json", "--journal", "--dry-run", "--max-in-flight"]))
      if (f.error) return { code: 1, stderr: `coord shell: ${f.error}` }
      if (f.positional.length > 0) return { code: 1, stderr: `coord shell: unexpected argument ${f.positional[0]}` }
      if (!f.dryRun) return { code: 1, stderr: "coord shell: --dry-run is required (live shell execution is disabled)" }
      if (f.maxInFlight !== undefined && !/^[1-9][0-9]*$/.test(f.maxInFlight)) return { code: 1, stderr: `coord shell: --max-in-flight must be a positive integer, got ${f.maxInFlight}` }
      return yield* handleShellDryRun(f.journalPath, f.maxInFlight ? Number.parseInt(f.maxInFlight, 10) : DEFAULT_MAX_IN_FLIGHT, f.json)
    }
    if (cmd === "tick") {
      const f = parseFlags(rest, new Set(["--json", "--dry-run", "--offline-replay", "--journal", "--decisions", "--owner-board", "--config", "--models", "--since", "--until", "--now", "--workflow"]))
      if (f.error) return { code: 1, stderr: `coord tick: ${f.error}` }
      if (f.positional.length > 0) return { code: 1, stderr: `coord tick: unexpected argument ${f.positional[0]}` }
      if (f.offlineReplay && !f.dryRun) return { code: 1, stderr: "coord tick: --offline-replay requires --dry-run" }
      const pNow = parseOptNum(f.now, "--now"), pSince = parseOptNum(f.since, "--since"), pUntil = parseOptNum(f.until, "--until")
      for (const p of [pNow, pSince, pUntil]) if (p.error) return { code: 1, stderr: `coord tick: ${p.error}` }
      const readJsonObj = async (flag: string, p: string | undefined): Promise<{ readonly obj?: UnknownRecord; readonly err?: string }> => {
        if (p === undefined) return {}
        try { const parsed = JSON.parse(await readFile(path.resolve(p), "utf8")); return isRecord(parsed) ? { obj: parsed } : { err: `${flag} ${p} must be a JSON object` } }
        catch (err) { return { err: `failed reading ${flag} ${p}: ${errMsg(err)}` } }
      }
      const cfgLoaded = yield* Effect.promise(() => readJsonObj("--config", f.configPath))
      if (cfgLoaded.err) return { code: 1, stderr: `coord tick: ${cfgLoaded.err}` }
      const modLoaded = yield* Effect.promise(() => readJsonObj("--models", f.modelsPath))
      if (modLoaded.err) return { code: 1, stderr: `coord tick: ${modLoaded.err}` }
      const jpaths = f.journalPaths.length > 0 ? f.journalPaths : [DEFAULT_JOURNAL_DIR]
      for (const jp of jpaths) if (!(yield* Effect.promise(() => pathExists(jp)))) return { code: 1, stderr: `coord tick: journal path not found: ${jp}` }
      if (f.workflow !== undefined) {
        const m = /^([A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+)#([1-9][0-9]*)$/.exec(f.workflow.trim())
        if (!m) return { code: 1, stderr: `coord tick: invalid --workflow target ${f.workflow} (expected owner/repo#ticket)` }
        const wf = workflowState(yield* Effect.promise(() => readTickJournal(jpaths, { since: pSince.value, until: pUntil.value })), m[1]!, Number(m[2]), pNow.value)
        return { code: 0, stdout: f.json ? JSON.stringify(wf) : `${wf.key}: ${wf.state}${wf.reason ? ` (${wf.reason})` : ""}` }
      }
      const defResolved = path.resolve(DEFAULT_JOURNAL_DIR)
      const fetchCur = !f.offlineReplay && pSince.value === undefined && pUntil.value === undefined && (f.journalPaths.length === 0 || jpaths.some((jp) => path.resolve(jp) === defResolved || !jp.endsWith(".jsonl")))
      let res: TickResult
      try {
        res = yield* Effect.promise(() => runTick({ journalPath: jpaths, dryRun: f.dryRun, now: pNow.value, since: pSince.value, until: pUntil.value, config: cfgLoaded.obj, models: modLoaded.obj, decisionsPath: f.decisions ?? DEFAULT_DECISIONS_PATH, ownerBoardPath: f.ownerBoard, fetchCurrent: fetchCur }))
      } catch (err) { return { code: 1, stderr: `coord tick: ${errMsg(err)}` } }
      const failed = res.results.filter((r) => !r.ok).length
      const ok = !res.error && (res.dry_run || failed === 0)
      if (f.json) {
        return { code: ok ? 0 : 1, stderr: res.error ? `tick: ${res.error}` : undefined, stdout: JSON.stringify({ ts: res.ts, elapsed_seconds: res.elapsed_seconds, dry_run: res.dry_run, tiers: res.tiers, counts: res.counts, failed, appended: res.appended.length, unknown_count: res.unknown.length, unknown: res.unknown.slice(0, 50), unreadable: res.unreadable, ...(res.error ? { error: res.error } : {}), actions: res.results.map((r) => ({ kind: r.action.kind, target: r.action.target, detail: r.action.detail, ok: r.ok, skipped: r.skipped, output: r.output })) }, null, 2) }
      }
      const summary = [`tick [${res.dry_run ? "DRY-RUN" : "LIVE"}] elapsed=${res.elapsed_seconds.toFixed(3)}s tiers=${res.tiers.join(" -> ")}`, `actions=${res.actions.length} failed=${failed} appended=${res.appended.length} unknown=${res.unknown.length} unreadable=${res.unreadable}`]
      for (const r of res.results) summary.push(`  [${r.skipped && res.dry_run ? "DRY" : r.skipped ? "SKIP" : r.ok ? "OK" : "FAIL"}] [${r.action.kind}] ${r.action.target}: ${r.action.detail}${!r.ok && r.output ? ` (${r.output})` : ""}`)
      return { code: ok ? 0 : 1, stderr: res.error ? `tick: ${res.error}` : undefined, stdout: res.error ? undefined : summary.join("\n") }
    }
    if (cmd === "probe") {
      const f = parseFlags(rest, new Set(["--json"]))
      if (f.error) return { code: 1, stderr: `coord probe: ${f.error}` }
      if (f.positional.length > 0) return { code: 1, stderr: `coord probe: unexpected argument ${f.positional[0]}` }
      const [probeReport, host] = yield* Effect.promise(() => Promise.all([runIsolationProbes(), checkHostIsolation()]))
      const ok = probeReport.status === "PASS" && probeReport.vacuous === 0
      const payload = { ...probeReport, host }
      if (f.json) return { code: ok ? 0 : 1, stdout: JSON.stringify(payload, null, 2) }
      const lines = probeReport.probes.map((p) => `${p.status} ${p.name}: ${p.detail}`)
      lines.push(`status=${probeReport.status} vacuous=${probeReport.vacuous} host_ready=${host.ready}`)
      return { code: ok ? 0 : 1, stdout: lines.join("\n") }
    }
    if (cmd === "acp-serve") {
      const f = parseFlags(rest, new Set(["--state-dir", "--log-dir", "--journal-dir", "--config", "--poll-interval"]))
      if (f.error) return { code: 1, stderr: `coord acp-serve: ${f.error}` }
      if (f.positional.length > 0) return { code: 1, stderr: `coord acp-serve: unexpected argument ${f.positional[0]}` }
      const pPoll = parseOptNum(f.pollInterval, "--poll-interval")
      if (pPoll.error) return { code: 1, stderr: `coord acp-serve: ${pPoll.error}` }
      try {
        const res = yield* Effect.promise(() => serveAcpSupervisor({
          stateDir: f.stateDir,
          logDir: f.logDir,
          journalPath: f.journalDir,
          configPath: f.configPath ?? path.join(resolveRepoRoot(), "coordinator", "config", "acp_runners.json"),
          pollIntervalMs: pPoll.value,
          workspaceHooks: { prepare: prepareAcpWorktree, deliver: deliverAcpWorktree },
          isolateCommand: (argv, cwd, job) => {
            const kind = (job?.kind ?? "").toLowerCase()
            const taskType = (job?.taskType ?? job?.task_type ?? "").toLowerCase()
            const isGate = ["gate", "review", "prereview", "vote"].includes(kind) || taskType === "review"
            const scratch = path.join("/Users/agent-builder/scratch", job?.attempt ? job.attempt.replace(/[^A-Za-z0-9_.-]/g, "_") : "default")
            return buildIsolatedCommand({
              worktree: cwd,
              scratch,
              cmd: argv,
              mkdirWorktree: true,
              allowCheckoutWrite: !isGate,
              allowGitExec: !isGate,
              role: isGate ? "gate" : undefined
            })
          },
          killPid: async (pid) => { await killAgentPid(pid, DEFAULT_WRAPPER_PATH) }
        }))
        return { code: 0, stdout: JSON.stringify({ ok: true, ...res }) }
      } catch (err) { return { code: 1, stderr: `coord acp-serve: ${errMsg(err)}` } }
    }
    if (cmd === "tamper-check") {
      const f = parseFlags(rest, new Set(["--worktree", "--base", "--allowed", "--before", "--after", "--json"]))
      if (f.error) return { code: 1, stderr: `coord tamper-check: ${f.error}` }
      if (f.before || f.after) {
        if (!f.before || !f.after) return { code: 1, stderr: "coord tamper-check: both --before and --after are required" }
        const loadSnap = async (raw: string): Promise<PrSnapshot> => JSON.parse(existsSync(raw) ? await readFile(raw, "utf8") : raw) as PrSnapshot
        try {
          const [before, after] = yield* Effect.promise(() => Promise.all([loadSnap(f.before!), loadSnap(f.after!)]))
          const res = checkGateTamper(before, after)
          return { code: res.tampered ? 1 : 0, stdout: f.json ? JSON.stringify(res, null, 2) : `tampered=${res.tampered} verdictVoid=${res.verdictVoid} reasons=[${res.reasons.join(",")}]` }
        } catch (err) { return { code: 1, stderr: `coord tamper-check: ${errMsg(err)}` } }
      }
      const wt = f.worktree ?? process.cwd(), allowed = f.allowed ? f.allowed.split(",").map((s) => s.trim()).filter(Boolean) : undefined
      const res = yield* Effect.promise(() => verifyWorktreeDelivery({ worktree: wt, baseRef: f.base ?? "origin/main", allowedPaths: allowed }))
      return { code: res.ok ? 0 : 1, stdout: f.json ? JSON.stringify(res, null, 2) : `ok=${res.ok} ahead=${res.aheadCommits} clean=${res.clean} reasons=[${res.reasons.join(",")}]` }
    }
    if (cmd === "ui-evidence") {
      const [sub, ...subrest] = rest
      if (sub === "verify") {
        const f = parseFlags(subrest, new Set(["--dir", "--head", "--repo", "--min", "--json"]))
        if (f.error) return { code: 1, stderr: `coord ui-evidence verify: ${f.error}` }
        if (!f.dir || !f.head) return { code: 1, stderr: "coord ui-evidence verify: --dir and --head are required" }
        const minN = f.min ? Number.parseInt(f.min, 10) : 1
        const res = verifyManifest(f.dir, { expectedHead: f.head, expectedRepo: f.repo, minScreenshots: Number.isInteger(minN) && minN > 0 ? minN : 1 })
        return { code: res.ok ? 0 : 1, stdout: f.json ? JSON.stringify(res, null, 2) : (res.ok ? "OK" : `FAIL: ${res.errors.join("; ")}`) }
      }
      if (sub === "record") {
        const f = parseFlags(subrest, new Set(["--dir", "--head", "--repo", "--json"]))
        if (f.error) return { code: 1, stderr: `coord ui-evidence record: ${f.error}` }
        if (!f.dir || !f.head || !f.repo || f.positional.length === 0) return { code: 1, stderr: "coord ui-evidence record: --dir, --repo, --head, and <path,viewport,route> entries are required" }
        try {
          const entries = f.positional.map((p) => { const [rel = "", vp = "", rt = ""] = p.split(",", 3); return [rel, vp, rt] as const })
          const m = recordManifest(f.dir, { repo: f.repo, head: f.head, entries })
          return { code: 0, stdout: f.json ? JSON.stringify(m, null, 2) : `recorded ${m.screenshots.length} screenshot(s)` }
        } catch (err) { return { code: 1, stderr: `coord ui-evidence record: ${errMsg(err)}` } }
      }
      return { code: 1, stderr: "coord ui-evidence: expected subcommand <record|verify>" }
    }
    if (cmd === "behavioral") {
      const f = parseFlags(rest, new Set(["--auto", "--limit", "--json"]))
      if (f.error) return { code: 1, stderr: `coord behavioral: ${f.error}` }
      const pLim = parseOptNum(f.limit, "--limit")
      if (pLim.error) return { code: 1, stderr: `coord behavioral: ${pLim.error}` }
      const paths = [...f.positional, ...(f.auto ? collectAutoSessionPaths() : [])]
      const rep = evaluateSessions(paths, { limit: pLim.value })
      return { code: 0, stdout: f.json ? JSON.stringify(rep, null, 2) : `sessions=${rep.session_count} flagged=${rep.flagged.length}` }
    }
    if (cmd === "learn") {
      const f = parseFlags(rest, new Set(["--cases", "--json"]))
      if (f.error) return { code: 1, stderr: `coord learn: ${f.error}` }
      if (f.positional.length > 0) return { code: 1, stderr: `coord learn: unexpected argument ${f.positional[0]}` }
      const casesPath = f.cases ?? path.join(resolveRepoRoot(), "coordinator", "core-ts", "evals", "cases", "seed-cases.json")
      try {
        const res = runSelfHealingEvals(loadEvalCases(casesPath))
        const ok = res.precisionGatePassed
        return {
          code: ok ? 0 : 1,
          stdout: f.json
            ? JSON.stringify(res, null, 2)
            : `cases=${res.total} tp=${res.tpCount} fn=${res.fnCount} fp=${res.fpCount} tn=${res.tnCount} precision=${res.precision.toFixed(3)} recall=${res.recall.toFixed(3)} gate=${ok ? "PASS" : "FAIL"}`
        }
      } catch (err) { return { code: 1, stderr: `coord learn: ${errMsg(err)}` } }
    }
    if (cmd === "status-line") {
      const f = parseFlags(rest, new Set(["--json", "--journal-dir", "--blocked-file", "--decisions-file", "--hours", "--stall-minutes", "--now"]))
      if (f.error) return { code: 1, stderr: `coord status-line: ${f.error}` }
      if (f.positional.length > 0) return { code: 1, stderr: `coord status-line: unexpected argument ${f.positional[0]}` }
      const pHours = parseOptNum(f.hours, "--hours"), pStall = parseOptNum(f.stallMinutes, "--stall-minutes"), pNow = parseOptNum(f.now, "--now")
      for (const p of [pHours, pStall, pNow]) if (p.error) return { code: 1, stderr: `coord status-line: ${p.error}` }
      if ((pHours.value !== undefined && pHours.value <= 0) || (pStall.value !== undefined && pStall.value < 0)) {
        return { code: 1, stderr: "coord status-line: invalid numeric option" }
      }
      const snap = summarizeStatus({
        journalDir: f.journalDir,
        blockedFile: f.blockedFile,
        decisionsFile: f.decisionsFile,
        hours: pHours.value,
        stallMinutes: pStall.value,
        now: pNow.value
      })
      return { code: 0, stdout: f.json ? JSON.stringify(snap) : formatStatusLine(snap) }
    }
    if (cmd === "decision-queue") {
      const [sub, ...subrest] = rest
      if (sub === "enqueue") {
        const f = parseFlags(subrest, new Set(["--json", "--queue", "--journal-dir", "--now", "--once"]))
        if (f.error) return { code: 1, stderr: `coord decision-queue enqueue: ${f.error}` }
        if (f.positional.length !== 1) return { code: 1, stderr: "coord decision-queue enqueue: expected exactly one <json> item argument" }
        const pNow = parseOptNum(f.now, "--now")
        if (pNow.error) return { code: 1, stderr: `coord decision-queue enqueue: ${pNow.error}` }
        try {
          const item = JSON.parse(f.positional[0]!) as unknown
          const res = yield* Effect.promise(() => enqueueDecision(item, { queuePath: f.queuePath, journalDir: f.journalDir, now: pNow.value, once: f.once }))
          return { code: 0, stdout: f.json ? JSON.stringify(res) : `${res.status}: ${res.item.subject} (${res.item.category})` }
        } catch (err) { return { code: 1, stderr: `coord decision-queue enqueue: ${errMsg(err)}` } }
      }
      if (sub === "pending") {
        const f = parseFlags(subrest, new Set(["--json", "--queue", "--journal-dir"]))
        if (f.error) return { code: 1, stderr: `coord decision-queue pending: ${f.error}` }
        if (f.positional.length > 0) return { code: 1, stderr: `coord decision-queue pending: unexpected argument ${f.positional[0]}` }
        try {
          const items = pendingDecisions({ queuePath: f.queuePath, journalDir: f.journalDir })
          const entries = Object.values(items)
          return {
            code: 0,
            stdout: f.json
              ? JSON.stringify({ items })
              : entries.length === 0 ? "none" : entries.map((e) => `${e.subject} [${e.category}] default=${e.default} deadline=${e.deadline}`).join("\n")
          }
        } catch (err) { return { code: 1, stderr: `coord decision-queue pending: ${errMsg(err)}` } }
      }
      if (sub === "answer") {
        const f = parseFlags(subrest, new Set(["--json", "--queue", "--journal-dir", "--now"]))
        if (f.error) return { code: 1, stderr: `coord decision-queue answer: ${f.error}` }
        if (f.positional.length !== 2) return { code: 1, stderr: "coord decision-queue answer: expected <subject> <choice>" }
        const pNow = parseOptNum(f.now, "--now")
        if (pNow.error) return { code: 1, stderr: `coord decision-queue answer: ${pNow.error}` }
        try {
          const rec = yield* Effect.promise(() => answerDecision(f.positional[0]!, f.positional[1]!, { queuePath: f.queuePath, journalDir: f.journalDir, now: pNow.value }))
          if (!rec) return { code: 1, stderr: "coord decision-queue answer: decision not recorded" }
          return { code: 0, stdout: f.json ? JSON.stringify(rec) : `Decision recorded for ${rec.subject}.` }
        } catch (err) { return { code: 1, stderr: `coord decision-queue answer: ${errMsg(err)}` } }
      }
      return { code: 1, stderr: "coord decision-queue: expected subcommand <enqueue|pending|answer>" }
    }
    if (cmd === "check") {
      const f = parseFlags(rest, new Set(["--full", "--dry-run", "--proof", "--repo", "--json"]))
      if (f.error) return { code: 1, stderr: `coord check: ${f.error}` }
      if (f.positional.length > 0) return { code: 1, stderr: `coord check: unexpected argument ${f.positional[0]}` }
      try {
        const res = yield* Effect.promise(() => runCheckSuite({ repoRoot: f.repo ?? resolveRepoRoot(), full: f.full, dryRun: f.dryRun, proofPath: f.proof }))
        if (f.json) return { code: res.ok ? 0 : 1, stdout: JSON.stringify(res, null, 2) }
        return { code: res.ok ? 0 : 1, stdout: [`check [${res.ok ? "PASS" : "FAIL"}] elapsed=${res.elapsed_ms}ms`, ...res.checks.map((c) => `  [${c.status}] ${c.name}: ${c.detail} (${c.elapsed_ms}ms)`)].join("\n") }
      } catch (err) { return { code: 1, stderr: `coord check: ${errMsg(err)}` } }
    }
    if (cmd === "heavy") {
      const [sub, ...subrest] = rest
      if (sub === "status") {
        const f = parseFlags(subrest, new Set(["--state-dir", "--json"]))
        if (f.error) return { code: 1, stderr: `coord heavy status: ${f.error}` }
        const st = yield* Effect.promise(() => getHeavyStatus({ stateDir: f.stateDir }))
        return { code: 0, stdout: f.json ? JSON.stringify(st, null, 2) : `slots=${st.activeSlots}/${st.maxSlots} load=${st.telemetry.load1.toFixed(2)} cpus=${st.telemetry.cpuCount} ios_override=${st.iosOverrideActive}` }
      }
      if (sub === "run") {
        const dashIdx = subrest.indexOf("--")
        const ownArgs = dashIdx >= 0 ? subrest.slice(0, dashIdx) : []
        const childCmd = dashIdx >= 0 ? subrest.slice(dashIdx + 1) : subrest
        const f = parseFlags(ownArgs, new Set(["--state-dir", "--json"]))
        if (f.error) return { code: 1, stderr: `coord heavy run: ${f.error}` }
        const res = yield* Effect.promise(() => runHeavyCommand(childCmd, { stateDir: f.stateDir }))
        return { code: res.exitCode, stdout: f.json ? JSON.stringify(res) : undefined, stderr: !res.admitted ? `coord heavy run: ${res.reason}` : undefined }
      }
      return { code: 1, stderr: "coord heavy: expected subcommand <status|run>" }
    }
    if (cmd === "ticket") {
      const res = yield* Effect.promise(() => runTicketCli(rest))
      return { code: res.code, stdout: res.stdout, stderr: res.stderr }
    }
    if (cmd === "install") {
      const f = parseFlags(rest, new Set(["--dry-run", "--verify", "--home", "--checkout", "--json"]))
      if (f.error) return { code: 1, stderr: `coord install: ${f.error}` }
      if (f.positional.length > 0) return { code: 1, stderr: `coord install: unexpected argument ${f.positional[0]}` }
      try {
        const res = yield* Effect.promise(() => installCoordinator({ checkout: f.checkout ?? resolveRepoRoot(), home: f.home ?? os.homedir(), dryRun: f.dryRun, verifyOnly: f.verify }))
        if (f.json) return { code: res.ok ? 0 : 1, stdout: JSON.stringify(res, null, 2) }
        return { code: res.ok ? 0 : 1, stdout: [`install [${res.dryRun ? "DRY-RUN" : res.verifyOnly ? "VERIFY" : "LIVE"}] ok=${res.ok} release=${res.releaseTag}`, `bin=${res.binLink}`, ...res.plists.map((p) => `plist=${p}`), ...(res.issues?.length ? res.issues.map((i) => `issue: ${i}`) : [])].join("\n") }
      } catch (err) { return { code: 1, stderr: `coord install: ${errMsg(err)}` } }
    }
    if (cmd === "proxy") {
      const [sub, ...sr] = rest
      if (sub === "ls") {
        const f = parseFlags(sr, new Set(["--state-dir", "--json"]))
        if (f.error || f.positional.length > 0) return { code: 1, stderr: `coord proxy ls: ${f.error ?? `unexpected argument ${f.positional[0]}`}` }
        const services = listServices({ stateDir: f.stateDir })
        return { code: 0, stdout: f.json ? JSON.stringify({ services }, null, 2) : services.length === 0 ? "none" : services.map((s) => `${s.host} -> 127.0.0.1:${s.port} (pid=${s.pid}, worktree=${s.worktree})`).join("\n") }
      }
      if (sub === "register") {
        const f = parseFlags(sr, new Set(["--script", "--project", "--branch", "--worktree", "--port", "--pid", "--health-path", "--proxy-port", "--state-dir", "--json"]))
        if (f.error) return { code: 1, stderr: `coord proxy register: ${f.error}` }
        if (!f.script || !f.project) return { code: 1, stderr: "coord proxy register: --script and --project are required" }
        const pPort = parseOptNum(f.port, "--port"), pPid = parseOptNum(f.pid, "--pid"), pProxy = parseOptNum(f.proxyPort, "--proxy-port")
        for (const p of [pPort, pPid, pProxy]) if (p.error) return { code: 1, stderr: `coord proxy register: ${p.error}` }
        try {
          const res = yield* Effect.promise(() => registerService({ script: f.script!, project: f.project!, branch: f.branch, worktree: f.worktree, port: pPort.value, pid: pPid.value, healthPath: f.healthPath, proxyPort: pProxy.value, stateDir: f.stateDir }))
          return { code: 0, stdout: f.json ? JSON.stringify(res, null, 2) : `${res.record.host} -> 127.0.0.1:${res.record.port} (${res.record.url})` }
        } catch (err) { return { code: 1, stderr: `coord proxy register: ${errMsg(err)}` } }
      }
      if (sub === "unregister") {
        const f = parseFlags(sr, new Set(["--host", "--worktree", "--script", "--state-dir", "--json"]))
        if (f.error) return { code: 1, stderr: `coord proxy unregister: ${f.error}` }
        if (!f.host && !f.worktree && !f.script) return { code: 1, stderr: "coord proxy unregister: pass at least one of --host, --worktree, or --script" }
        const res = unregisterService({ host: f.host, worktree: f.worktree, script: f.script, stateDir: f.stateDir })
        return { code: 0, stdout: f.json ? JSON.stringify(res) : `removed=${res.removed}` }
      }
      if (sub === "serve") {
        const f = parseFlags(sr, new Set(["--host", "--port", "--state-dir", "--json"])), pPort = parseOptNum(f.port, "--port")
        if (f.error || pPort.error) return { code: 1, stderr: `coord proxy serve: ${f.error ?? pPort.error}` }
        try {
          const handle = startServiceProxy({ listenHost: f.host, listenPort: pPort.value, stateDir: f.stateDir })
          console.log(f.json ? JSON.stringify({ ok: true, host: handle.host, port: handle.port }) : `service proxy listening on http://${handle.host}:${handle.port}`)
          yield* Effect.promise(() => new Promise<void>((resolve) => { const stop = () => { process.off("SIGINT", stop); process.off("SIGTERM", stop); void handle.stop().finally(resolve) }; process.on("SIGINT", stop); process.on("SIGTERM", stop) }))
          return { code: 0 }
        } catch (err) { return { code: 1, stderr: `coord proxy serve: ${errMsg(err)}` } }
      }
      return { code: 1, stderr: "coord proxy: expected subcommand <register|unregister|ls|serve>" }
    }
    const readModelsArg = async (p: string | undefined): Promise<{ readonly obj?: UnknownRecord; readonly err?: string }> => {
      if (!p) return {}
      try { const raw = JSON.parse(await readFile(path.resolve(p), "utf8")); return isRecord(raw) ? { obj: raw } : { err: "--models must be a JSON object" } }
      catch (err) { return { err: `failed reading --models: ${errMsg(err)}` } }
    }
    if (cmd === "medic") {
      const f = parseFlags(rest, new Set(["--journal", "--state-dir", "--models", "--dry-run", "--now", "--json"])), pNow = parseOptNum(f.now, "--now")
      if (f.error || f.positional.length > 0 || pNow.error) return { code: 1, stderr: `coord medic: ${f.error ?? pNow.error ?? `unexpected argument ${f.positional[0]}`}` }
      const mods = yield* Effect.promise(() => readModelsArg(f.modelsPath))
      if (mods.err) return { code: 1, stderr: `coord medic: ${mods.err}` }
      try {
        const res = yield* Effect.promise(() => runMedicCheck({ journalPath: f.journalPath, stateDir: f.stateDir, models: mods.obj, dryRun: f.dryRun, now: pNow.value }))
        return { code: 0, stdout: f.json ? JSON.stringify(res, null, 2) : [`medic [${f.dryRun ? "DRY-RUN" : "LIVE"}]: checked=${res.checked} soaking=${res.soaking} heals=${res.heals} asks=${res.asks}`, ...res.diagnoses.map((d) => `  [${d.action}] ${d.targetId}: rule=${d.rule?.id ?? "none"} heal=${d.heal ?? "-"} (${d.reason})`)].join("\n") }
      } catch (err) { return { code: 1, stderr: `coord medic: ${errMsg(err)}` } }
    }
    if (cmd === "checkpoint") {
      const [sub, ...sr] = rest
      if (sub === "ls") {
        const f = parseFlags(sr, new Set(["--state-dir", "--json"]))
        if (f.error || f.positional.length > 0) return { code: 1, stderr: `coord checkpoint ls: ${f.error ?? `unexpected argument ${f.positional[0]}`}` }
        const cps = listCheckpoints(f.stateDir)
        return { code: 0, stdout: f.json ? JSON.stringify({ checkpoints: cps }, null, 2) : cps.length === 0 ? "none" : cps.map((c) => `${c.checkpointId} [${c.status} rev=${c.revision}] ${c.fromRunner ?? "-"}:${c.fromModel ?? "-"} -> ${c.swappedToRunner ?? "-"}:${c.swappedToModel ?? "-"} (${c.reason})`).join("\n") }
      }
      if (sub === "pause") {
        const f = parseFlags(sr, new Set(["--session", "--id", "--state-dir", "--by", "--reason", "--steer", "--capture-mode", "--dry-run", "--now", "--json"])), pNow = parseOptNum(f.now, "--now")
        if (f.error || pNow.error || !f.session) return { code: 1, stderr: `coord checkpoint pause: ${f.error ?? pNow.error ?? "--session <id> is required"}` }
        const res = yield* Effect.promise(() => pauseAndCheckpoint({ sessionId: f.session, checkpointId: f.id, stateDir: f.stateDir, pausedBy: (f.by === "medic" || f.by === "governor" ? f.by : "user") as PausedBy, reason: f.reason, steerNote: f.steer, captureMode: (f.captureMode === "local" || f.captureMode === "bundle-out" ? f.captureMode : "auto") as CaptureMode, dryRun: f.dryRun, now: pNow.value }))
        return res.ok ? { code: 0, stdout: f.json ? JSON.stringify(res, null, 2) : `${res.dryRun ? "[DRY-RUN] " : ""}paused ${res.checkpoint.checkpointId} rev=${res.checkpoint.revision} sha=${res.checkpoint.capturedSha ?? "-"}` } : { code: 1, stderr: `coord checkpoint pause: ${res.error}` }
      }
      if (sub === "resume") {
        const f = parseFlags(sr, new Set(["--id", "--state-dir", "--revision", "--runner", "--model", "--steer", "--models", "--dry-run", "--now", "--json"])), pRev = parseOptNum(f.revision, "--revision"), pNow = parseOptNum(f.now, "--now")
        if (f.error || pRev.error || pNow.error || !f.id) return { code: 1, stderr: `coord checkpoint resume: ${f.error ?? pRev.error ?? pNow.error ?? "--id <checkpointId> is required"}` }
        const mods = yield* Effect.promise(() => readModelsArg(f.modelsPath))
        if (mods.err) return { code: 1, stderr: `coord checkpoint resume: ${mods.err}` }
        const res = yield* Effect.promise(() => resumeFromCheckpoint({ checkpointId: f.id!, stateDir: f.stateDir, expectedRevision: pRev.value, runner: f.runner, model: f.model, steerNote: f.steer, routeState: mods.obj ? route.fold([], { models: mods.obj }) : undefined, dryRun: f.dryRun, now: pNow.value }))
        return res.ok ? { code: 0, stdout: f.json ? JSON.stringify(res, null, 2) : `${res.dryRun ? "[DRY-RUN] " : ""}resumed ${res.checkpoint.checkpointId} rev=${res.checkpoint.revision} -> ${res.targetRunner}/${res.targetModel ?? "default"}` } : { code: 1, stdout: f.json ? JSON.stringify(res) : undefined, stderr: f.json ? undefined : `coord checkpoint resume: ${res.error}` }
      }
      if (sub === "discard") {
        const f = parseFlags(sr, new Set(["--id", "--state-dir", "--revision", "--json"])), pRev = parseOptNum(f.revision, "--revision")
        if (f.error || pRev.error || !f.id) return { code: 1, stderr: `coord checkpoint discard: ${f.error ?? pRev.error ?? "--id <checkpointId> is required"}` }
        const res = discardCheckpoint(f.id, f.stateDir, pRev.value)
        return res.ok ? { code: 0, stdout: f.json ? JSON.stringify(res, null, 2) : `discarded ${res.checkpoint.checkpointId} rev=${res.checkpoint.revision}` } : { code: 1, stdout: f.json ? JSON.stringify(res) : undefined, stderr: f.json ? undefined : `coord checkpoint discard: ${res.error}` }
      }
      return { code: 1, stderr: "coord checkpoint: expected subcommand <pause|resume|ls|discard>" }
    }
    if (cmd === "skills") {
      const [sub, ...sr] = rest
      if (sub === "ls" || sub === "prompt") {
        const f = parseFlags(sr, new Set(["--repo", "--roots", "--manifest", "--worktree", "--include-user", "--sandbox-only", "--role", "--max-bytes", "--json"])), pMax = parseOptNum(f.maxBytes, "--max-bytes")
        if (f.error || pMax.error) return { code: 1, stderr: `coord skills ${sub}: ${f.error ?? pMax.error}` }
        const extraRoots = f.roots ? f.roots.split(",").map((s) => s.trim()).filter(Boolean) : undefined, repoRoot = f.repo ?? resolveRepoRoot()
        if (sub === "ls") {
          const disc = discoverSkills({ repoRoot, extraRoots, manifestPath: f.manifest, sandboxWorktree: f.worktree, includeUserGlobal: f.includeUser })
          const skills = filterSkillsForRole(disc.skills, { role: f.role, sandboxOnly: f.sandboxOnly, roleMap: disc.manifest.roleMap })
          return { code: 0, stdout: f.json ? JSON.stringify({ skills, skipped: disc.skipped, warnings: disc.warnings }, null, 2) : skills.length === 0 ? "none" : skills.map((s) => `${s.name} [${s.source}${s.readableInSandbox ? ",sandbox" : ""}] ${s.description}`).join("\n") }
        }
        const res = renderSkillsPromptBlock({ repoRoot, extraRoots, manifestPath: f.manifest, sandboxWorktree: f.worktree, includeUserGlobal: f.includeUser, sandboxOnly: f.sandboxOnly, role: f.role, maxBytes: pMax.value, relativeToRoot: true })
        return { code: 0, stdout: f.json ? JSON.stringify(res, null, 2) : res.text }
      }
      return { code: 1, stderr: "coord skills: expected subcommand <ls|prompt>" }
    }
    if (cmd === "auth") {
      const AUTH_LOGIN_CMDS: Readonly<Record<string, ReadonlyArray<string>>> = {
        claude: ["sudo", "-iu", "agent-builder", `${DEFAULT_BUILDER_HOME}/.local/bin/claude`, "auth", "login"],
        codex: ["sudo", "-iu", "agent-builder", `${DEFAULT_BUILDER_HOME}/.local/bin/codex`, "login"],
        cursor: ["sudo", "-iu", "agent-builder", `${DEFAULT_BUILDER_HOME}/.local/bin/cursor-agent`, "login"]
      }
      const sub = rest[0] && !rest[0].startsWith("-") ? rest[0] : "status"
      const subrest = rest[0] && !rest[0].startsWith("-") ? rest.slice(1) : rest
      const f = parseFlags(subrest, new Set(["--dry-run", "--json"]))
      if (f.error) return { code: 1, stderr: `coord auth ${sub}: ${f.error}` }
      if (f.positional.length > 0) return { code: 1, stderr: `coord auth ${sub}: unexpected argument ${f.positional[0]}` }

      const repoRoot = resolveRepoRoot()
      if (sub === "status") {
        const reg = loadAcpRegistry(undefined, path.join(repoRoot, "coordinator", "config", "acp_runners.json"))
        const host = yield* Effect.promise(() => checkHostIsolation())
        const pfAnchorInstalled = existsSync("/etc/pf.anchors/agent-builder")
        const providers = Object.entries(reg).map(([name, spec]) => ({
          name,
          enabled: spec.enabled !== false,
          auth: spec.auth ?? null,
          loginCommand: name in AUTH_LOGIN_CMDS ? `coord auth ${name}` : null
        }))
        const payload = { hostReady: host.ready, pfAnchorInstalled, providers }
        if (f.json) return { code: 0, stdout: JSON.stringify(payload, null, 2) }
        const lines = [
          `host_ready=${host.ready} pf_anchor=${pfAnchorInstalled}`,
          ...providers.map((p) => `  ${p.name}: enabled=${p.enabled}${p.loginCommand ? ` login="${p.loginCommand}"` : ""}`)
        ]
        return { code: 0, stdout: lines.join("\n") }
      }

      if (sub === "setup") {
        const cmds: Array<ReadonlyArray<string>> = [
          ["sudo", path.join(repoRoot, "scripts", "host-isolation-setup.sh")],
          ["sudo", path.join(repoRoot, "scripts", "install-agent-builder-pf.sh")]
        ]
        if (f.dryRun) {
          return {
            code: 0,
            stdout: f.json
              ? JSON.stringify({ dryRun: true, commands: cmds }, null, 2)
              : cmds.map((c) => `[dry-run] ${c.join(" ")}`).join("\n")
          }
        }
        for (const argv of cmds) {
          const code = yield* Effect.promise(() =>
            Bun.spawn([...argv], { stdin: "inherit", stdout: "inherit", stderr: "inherit" }).exited
          )
          if (code !== 0) return { code, stderr: `coord auth setup: command failed (${code}): ${argv.join(" ")}` }
        }
        return { code: 0, stdout: f.json ? JSON.stringify({ ok: true, commands: cmds }) : "coord auth setup: complete" }
      }

      const loginArgv = AUTH_LOGIN_CMDS[sub]
      if (!loginArgv) return { code: 1, stderr: "coord auth: expected subcommand <status|setup|claude|codex|cursor>" }
      if (f.dryRun) {
        return {
          code: 0,
          stdout: f.json
            ? JSON.stringify({ dryRun: true, provider: sub, command: loginArgv }, null, 2)
            : `[dry-run] ${loginArgv.join(" ")}`
        }
      }
      const code = yield* Effect.promise(() =>
        Bun.spawn([...loginArgv], { stdin: "inherit", stdout: "inherit", stderr: "inherit" }).exited
      )
      return {
        code,
        stdout: code === 0 ? (f.json ? JSON.stringify({ ok: true, provider: sub }) : `coord auth ${sub}: ok`) : undefined,
        stderr: code !== 0 ? `coord auth ${sub}: exited with code ${code}` : undefined
      }
    }
    return { code: 1, stderr: `coord: unknown command ${cmd}` }
  })

if (import.meta.main) {
  const exit = await Effect.runPromiseExit(runCli(process.argv.slice(2)))
  if (Exit.isSuccess(exit)) {
    if (exit.value.stdout !== undefined) console.log(exit.value.stdout)
    if (exit.value.stderr !== undefined) console.error(exit.value.stderr)
    process.exit(exit.value.code)
  } else {
    console.error(`coord: unexpected error: ${Cause.pretty(exit.cause)}`)
    process.exit(1)
  }
}
