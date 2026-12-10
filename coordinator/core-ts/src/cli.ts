import { spawn } from "node:child_process"
import { existsSync, readdirSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import { Cause, Effect, Exit } from "effect"
import { checkAgentRulesCap, recordUiManifest, runCheckSuite, verifyUiManifest } from "./gate"
import { analyzeSessions, planImprovements, scoreDay } from "./improve"
import { installCoordinator, prewarmHostCheck, type PrewarmHostCheckOptions, type PrewarmHostCheckResult, runTicketCli, runTick } from "./loop"
import {
  DEFAULT_ACP_CONFIG_PATH, DEFAULT_SCRATCH_ROOT, DEFAULT_WRAPPER_PATH, buildIsolatedCommand,
  checkHostIsolation, cleanupAcpWorktree, deliverAcpWorktree, isGateJob, killAgentPid, prepareAcpWorktree,
  runIsolationProbes, serveAcpSupervisor
} from "./sandbox"
import { type CoordEvent, DEFAULT_JOURNAL_DIR, HEAD_RE, isRecord, JOURNAL_SCHEMA_VERSION, foldState, readJournal, resolveRepoRoot, sOpt } from "./state"

export const CLI_VERSION = "0.2.0"
export interface CliOutput { readonly code: number; readonly stdout?: string; readonly stderr?: string }

type FlagSpec = { readonly bools: ReadonlySet<string>; readonly vals: ReadonlySet<string> }
const flagSpec = (bools: ReadonlyArray<string>, vals: ReadonlyArray<string>): FlagSpec => ({ bools: new Set(bools), vals: new Set(vals) })

const UI_EVIDENCE_FLAGS: Record<string, FlagSpec> = {
  verify: flagSpec(["--json"], ["--dir", "--head", "--repo", "--min"]),
  record: flagSpec(["--json"], ["--dir", "--head", "--repo"]),
}

const CMD_FLAGS: Record<string, FlagSpec> = {
  version: flagSpec(["--json"], []),
  "--version": flagSpec(["--json"], []),
  status: flagSpec(["--json"], ["--journal"]),
  tick: flagSpec(["--dry-run", "--json"], ["--journal", "--state-dir", "--now", "--repo"]),
  "acp-serve": flagSpec([], ["--state-dir", "--log-dir", "--journal-dir", "--journal", "--config", "--poll-interval"]),
  check: flagSpec(["--full", "--dry-run", "--json"], ["--proof", "--repo"]),
  score: flagSpec(["--json"], ["--day", "--journal", "--now", "--sessions"]),
  improve: flagSpec(["--daily", "--dry-run", "--json"], ["--day", "--journal", "--sessions", "--min-outliers"]),
  probe: flagSpec(["--json"], []),
  install: flagSpec(["--dry-run", "--verify", "--json"], ["--home", "--checkout", "--interval"]),
}

function parseArgs(args: ReadonlyArray<string>, spec: FlagSpec): { vals: Record<string, string>; bools: Set<string>; pos: Array<string>; error?: string } {
  const vals: Record<string, string> = {}, bools = new Set<string>(), pos: Array<string> = []
  for (let i = 0; i < args.length; i += 1) {
    const a = args[i]!
    if (spec.bools.has(a)) { bools.add(a); continue }
    if (a.startsWith("--") && a.includes("=")) {
      const eq = a.indexOf("="), flag = a.slice(0, eq), val = a.slice(eq + 1)
      if (!spec.vals.has(flag) || !val) return { vals, bools, pos, error: `Invalid flag: ${a}` }
      vals[flag] = val
    } else if (spec.vals.has(a)) {
      const next = args[++i]
      if (!next || next.startsWith("-")) return { vals, bools, pos, error: `Missing value for ${a}` }
      vals[a] = next
    } else if (a.startsWith("-")) return { vals, bools, pos, error: `Unknown or unsupported flag: ${a}` }
    else pos.push(a)
  }
  return { vals, bools, pos }
}

const optNum = (raw: string | undefined, label: string): { val?: number; err?: string } => {
  if (raw === undefined) return {}
  const n = Number(raw)
  return Number.isFinite(n) ? { val: n } : { err: `Invalid ${label}: ${raw}` }
}
const errStr = (e: unknown) => (e instanceof Error ? e.message : String(e))

export function resolveCoordTickCommand(opts?: {
  readonly stateDir?: string
  readonly journalDir?: string
  readonly execPath?: string
  readonly scriptPath?: string
}): Array<string> {
  const execPath = opts?.execPath ?? process.execPath
  const candidateScript = opts?.scriptPath ?? process.argv[1]
  const isBunRuntime = /^bun(?:$|\.)/i.test(path.basename(execPath))
  const base = isBunRuntime && candidateScript && !candidateScript.startsWith("/$bunfs/") && existsSync(candidateScript)
    ? [execPath, candidateScript]
    : [execPath]
  return [
    ...base,
    "tick",
    ...(opts?.journalDir ? ["--journal", opts.journalDir] : []),
    ...(opts?.stateDir ? ["--state-dir", opts.stateDir] : []),
  ]
}

export function extractPrewarmTargets(events: ReadonlyArray<CoordEvent>, stateDir?: string): Array<PrewarmHostCheckOptions> {
  const seen = new Set<string>(), out: Array<PrewarmHostCheckOptions> = []
  for (const ev of events) {
    if (ev.event !== "run_ended" || (ev.kind !== "build" && ev.kind !== "fix")) continue
    const d = isRecord(ev.data) ? ev.data : null
    const outcome = sOpt(d?.outcome)
    if (outcome && outcome !== "finished" && outcome !== "completed") continue
    const repo = sOpt(ev.repo), head = sOpt(ev.head)
    if (!repo || !head || !HEAD_RE.test(head)) continue
    const key = `${repo}@${head}`
    if (seen.has(key)) continue
    seen.add(key)
    const checkout = sOpt(d?.checkout)
    out.push({ repo, head, ...(checkout ? { checkout } : {}), ...(stateDir ? { stateDir } : {}) })
  }
  return out
}

export function makePrewarmWakeHook(opts?: {
  readonly stateDir?: string
  readonly prewarm?: (req: PrewarmHostCheckOptions) => Promise<PrewarmHostCheckResult | unknown>
}): (events: ReadonlyArray<CoordEvent>) => void {
  const runPrewarm = opts?.prewarm ?? prewarmHostCheck
  return (events) => {
    for (const target of extractPrewarmTargets(events, opts?.stateDir)) {
      Promise.resolve().then(() => runPrewarm(target)).catch(() => {})
    }
  }
}

export function makeAcpWakeHandler(opts?: {
  readonly stateDir?: string
  readonly journalDir?: string
  readonly execPath?: string
  readonly scriptPath?: string
  readonly spawnTick?: (argv: ReadonlyArray<string>) => void
  readonly extraHooks?: ReadonlyArray<(events: ReadonlyArray<CoordEvent>) => void>
}): (events: ReadonlyArray<CoordEvent>) => void {
  const tickCmd = resolveCoordTickCommand({ stateDir: opts?.stateDir, journalDir: opts?.journalDir, execPath: opts?.execPath, scriptPath: opts?.scriptPath })
  const triggerTick = opts?.spawnTick ?? ((argv) => {
    const child = spawn(argv[0]!, [...argv.slice(1)], { detached: true, stdio: "ignore" })
    child.on("error", () => {})
    child.unref()
  })
  return (events) => {
    if (events.length === 0) return
    try { triggerTick(tickCmd) } catch {}
    if (opts?.extraHooks) for (const hook of opts.extraHooks) { try { hook(events) } catch {} }
  }
}

function collectSessionFiles(dir?: string): Array<string> {
  const out: Array<string> = []
  const pushDir = (d: string, ext = ".jsonl") => {
    if (!existsSync(d)) return
    try { for (const f of readdirSync(d)) if (f.endsWith(ext)) out.push(path.join(d, f)) } catch {}
  }
  if (dir) { pushDir(path.resolve(dir)); return out.sort() }
  const home = os.homedir()
  try { for (const d of readdirSync(path.join(home, ".pi"))) if (d.startsWith("agent")) for (const s of readdirSync(path.join(home, ".pi", d, "sessions"))) pushDir(path.join(home, ".pi", d, "sessions", s)) } catch {}
  try { for (const p of readdirSync(path.join(home, ".claude", "projects"))) pushDir(path.join(home, ".claude", "projects", p)) } catch {}
  pushDir(path.join(home, "Library", "Logs", "coordinator", "sessions"))
  return out.sort()
}

const helpText = () => [
  "coord (coordinator CLI)", "Usage:",
  "  coord version [--json]",
  "  coord status [--journal <p>] [--json]",
  "  coord tick [--dry-run] [--json] [--journal <p>] [--state-dir <p>] [--repo <owner/repo>] [--now <ms>]",
  "  coord acp-serve [--state-dir <p>] [--log-dir <p>] [--journal-dir <p>] [--journal <p>] [--config <p>] [--poll-interval <ms>]",
  "  coord check [--full] [--dry-run] [--proof <p>] [--repo <p>] [--json]",
  "  coord score [--day YYYY-MM-DD] [--journal <p>] [--now <ms>] [--sessions <dir>] [--json]",
  "  coord improve [--daily] [--dry-run] [--day YYYY-MM-DD] [--journal <p>] [--sessions <dir>] [--min-outliers <n>] [--json] [<path>...]",
  "  coord probe [--json]",
  "  coord install [--dry-run] [--verify] [--home <p>] [--checkout <p>] [--interval <s>] [--json]",
  "  coord ticket <list|open|close> ...",
  "  coord ui-evidence <record|verify> --dir <p> --head <sha> [--repo <owner/repo>] [--min <n>] [--json]"
].join("\n")

/** Dispatch a `coord` CLI subcommand inside an Effect boundary. */
export const runCli = (argv: ReadonlyArray<string>): Effect.Effect<CliOutput> =>
  Effect.gen(function*() {
    const [cmd, ...rest] = argv
    if (!cmd || cmd === "help" || cmd === "--help" || cmd === "-h") return { code: 0, stdout: helpText() }
    if (cmd === "ticket") return yield* Effect.promise(() => runTicketCli(rest))

    if (cmd === "ui-evidence") {
      const [sub, ...sr] = rest, uiSpec = sub ? UI_EVIDENCE_FLAGS[sub] : undefined
      if (!uiSpec) return { code: 1, stderr: "coord ui-evidence: expected <record|verify>" }
      const p = parseArgs(sr, uiSpec)
      if (p.error) return { code: 1, stderr: `coord ui-evidence ${sub}: ${p.error}` }
      const json = p.bools.has("--json"), dir = p.vals["--dir"], head = p.vals["--head"], repo = p.vals["--repo"]
      if (sub === "verify") {
        if (!dir || !head) return { code: 1, stderr: "coord ui-evidence verify: --dir and --head are required" }
        const minN = p.vals["--min"] ? Number.parseInt(p.vals["--min"], 10) : 1
        const res = verifyUiManifest(dir, { expectedHead: head, expectedRepo: repo, minScreenshots: Number.isInteger(minN) && minN > 0 ? minN : 1 })
        return { code: res.ok ? 0 : 1, stdout: json ? JSON.stringify(res, null, 2) : res.ok ? "OK" : `FAIL: ${res.errors.join("; ")}` }
      }
      if (!dir || !head || !repo || p.pos.length === 0) return { code: 1, stderr: "coord ui-evidence record: --dir, --repo, --head, and <path,viewport,route> entries are required" }
      try {
        const m = recordUiManifest(dir, { repo, head, entries: p.pos.map((e) => { const [rel = "", vp = "", rt = ""] = e.split(",", 3); return [rel, vp, rt] as const }) })
        return { code: 0, stdout: json ? JSON.stringify(m, null, 2) : `recorded ${m.screenshots.length} screenshot(s)` }
      } catch (err) { return { code: 1, stderr: `coord ui-evidence record: ${errStr(err)}` } }
    }

    const spec = CMD_FLAGS[cmd]
    if (!spec) return { code: 1, stderr: `coord: unknown command ${cmd}` }
    const p = parseArgs(rest, spec), json = p.bools.has("--json"), dryRun = p.bools.has("--dry-run")
    if (p.error) return { code: 1, stderr: `coord ${cmd}: ${p.error}` }

    if (cmd === "version" || cmd === "--version") {
      return { code: 0, stdout: json ? JSON.stringify({ version: CLI_VERSION, schema_version: JOURNAL_SCHEMA_VERSION }) : `coord ${CLI_VERSION} (schema v${JOURNAL_SCHEMA_VERSION})` }
    }
    if (cmd === "status") {
      const jp = p.vals["--journal"] ?? DEFAULT_JOURNAL_DIR
      try {
        const res = yield* Effect.promise(() => readJournal(jp))
        const st = foldState(res.events), active = st.activeLeases().length
        const payload = { path: path.resolve(jp), events: res.events.length, unknown: res.unknown.length, unreadable: res.unreadable, active_leases: active, merged: st.merged.size, decisions: st.decisions.size }
        return { code: 0, stdout: json ? JSON.stringify(payload) : `journal: ${payload.path}\nevents=${payload.events} active_leases=${active} merged=${payload.merged} decisions=${payload.decisions}` }
      } catch (err) { return { code: 1, stderr: `coord status: ${errStr(err)}` } }
    }
    if (cmd === "tick") {
      const pNow = optNum(p.vals["--now"], "--now")
      if (pNow.err) return { code: 1, stderr: `coord tick: ${pNow.err}` }
      try {
        const res = yield* Effect.promise(() => runTick({ dryRun, journalDir: p.vals["--journal"], stateDir: p.vals["--state-dir"], repoRoot: resolveRepoRoot(), nowMs: pNow.val, repo: p.vals["--repo"] }))
        return { code: res.ok ? 0 : 1, stdout: json ? JSON.stringify(res, null, 2) : `tick [${dryRun ? "DRY-RUN" : "LIVE"}] headroom=${res.headroomOk} expired=${res.expired} admitted=${res.admitted.length} completed=${res.completed.length} decisions=${res.decisionsOpened.length}` }
      } catch (err) { return { code: 1, stderr: `coord tick: ${errStr(err)}` } }
    }
    if (cmd === "acp-serve") {
      const pPoll = optNum(p.vals["--poll-interval"], "--poll-interval")
      if (pPoll.err) return { code: 1, stderr: `coord acp-serve: ${pPoll.err}` }
      const journalDir = p.vals["--journal-dir"] ?? p.vals["--journal"]
      try {
        const res = yield* Effect.promise(() => serveAcpSupervisor({
          stateDir: p.vals["--state-dir"], logDir: p.vals["--log-dir"], journalDir,
          configPath: p.vals["--config"] ?? DEFAULT_ACP_CONFIG_PATH, pollIntervalMs: pPoll.val,
          onWake: makeAcpWakeHandler({
            stateDir: p.vals["--state-dir"],
            journalDir,
            extraHooks: [makePrewarmWakeHook({ stateDir: p.vals["--state-dir"] })],
          }),
          workspaceHooks: { prepare: prepareAcpWorktree, deliver: deliverAcpWorktree, cleanup: cleanupAcpWorktree },
          isolateCommand: (argv, cwd, job) => {
            const isGate = isGateJob(job?.kind, job?.taskType)
            const scratch = path.join(DEFAULT_SCRATCH_ROOT, job?.attempt?.replace(/[^A-Za-z0-9_.-]/g, "_") || "default")
            return buildIsolatedCommand({ worktree: cwd, scratch, cmd: argv, mkdirWorktree: true, allowCheckoutWrite: !isGate, allowGitExec: !isGate, role: isGate ? "gate" : undefined })
          },
          killPid: async (pid) => { await killAgentPid(pid, DEFAULT_WRAPPER_PATH) }
        }))
        return { code: 0, stdout: JSON.stringify({ ok: true, ...res }) }
      } catch (err) { return { code: 1, stderr: `coord acp-serve: ${errStr(err)}` } }
    }
    if (cmd === "check") {
      try {
        const repoRoot = p.vals["--repo"] ?? resolveRepoRoot()
        const res = yield* Effect.promise(() => runCheckSuite({ repoRoot, coreTsDir: path.join(repoRoot, "coordinator", "core-ts"), full: p.bools.has("--full"), dryRun, proofPath: p.vals["--proof"] }))
        return { code: res.ok ? 0 : 1, stdout: json ? JSON.stringify(res, null, 2) : [`check [${res.ok ? "PASS" : "FAIL"}] elapsed=${res.elapsed_ms}ms`, ...res.checks.map((c) => `  [${c.status}] ${c.name}: ${c.detail}`)].join("\n") }
      } catch (err) { return { code: 1, stderr: `coord check: ${errStr(err)}` } }
    }
    if (cmd === "score") {
      const pNow = optNum(p.vals["--now"], "--now"); if (pNow.err) return { code: 1, stderr: `coord score: ${pNow.err}` }
      const day = p.vals["--day"] ?? new Date().toISOString().slice(0, 10)
      try {
        const jr = yield* Effect.promise(() => readJournal(p.vals["--journal"] ?? DEFAULT_JOURNAL_DIR))
        const sess = p.vals["--sessions"] || p.pos.length > 0 ? analyzeSessions(p.pos.length > 0 ? p.pos : collectSessionFiles(p.vals["--sessions"])).sessions : []
        const sc = scoreDay(jr.events, sess, day, pNow.val !== undefined ? { now: pNow.val } : undefined)
        return { code: 0, stdout: json ? JSON.stringify(sc, null, 2) : `score ${sc.day}: merges=${sc.merges_per_day} ttm_med_s=${sc.ticket_to_merge_median_s ?? "-"} red_main=${sc.red_main_per_day} stuck_leases=${sc.stuck_leases} decisions=${sc.human_decisions} med_tools=${sc.median_tool_calls_per_merge ?? "-"}` }
      } catch (err) { return { code: 1, stderr: `coord score: ${errStr(err)}` } }
    }
    if (cmd === "improve") {
      const pMin = optNum(p.vals["--min-outliers"], "--min-outliers"); if (pMin.err) return { code: 1, stderr: `coord improve: ${pMin.err}` }
      try {
        const files = p.pos.length > 0 ? p.pos : collectSessionFiles(p.vals["--sessions"])
        const report = analyzeSessions(files), repoRoot = resolveRepoRoot()
        const rulesCap = yield* Effect.promise(() => checkAgentRulesCap(repoRoot).catch(() => ({ wordCount: 0 })))
        const plan = planImprovements(report.sessions, { minOutliers: pMin.val, rulesWordCount: rulesCap.wordCount })
        const day = p.vals["--day"] ?? new Date().toISOString().slice(0, 10)
        const dailyScore = p.bools.has("--daily") ? scoreDay((yield* Effect.promise(() => readJournal(p.vals["--journal"] ?? DEFAULT_JOURNAL_DIR).catch(() => ({ events: [] })))).events, report.sessions, day) : undefined
        const payload = { report, plan, ...(dailyScore ? { score: dailyScore } : {}) }
        return { code: 0, stdout: json ? JSON.stringify(payload, null, 2) : `improve: sessions=${report.session_count} flagged=${report.flagged.length} outliers=${plan.outlierCount}/${plan.minOutliers} proposals=${plan.proposals.length}` }
      } catch (err) { return { code: 1, stderr: `coord improve: ${errStr(err)}` } }
    }
    if (cmd === "probe") {
      const [probeReport, host] = yield* Effect.promise(() => Promise.all([runIsolationProbes(), checkHostIsolation()]))
      const ok = probeReport.status === "PASS" && probeReport.vacuous === 0
      return { code: ok ? 0 : 1, stdout: json ? JSON.stringify({ ...probeReport, host }, null, 2) : [...probeReport.probes.map((x) => `${x.status} ${x.name}: ${x.detail}`), `status=${probeReport.status} vacuous=${probeReport.vacuous} host_ready=${host.ready}`].join("\n") }
    }
    if (cmd === "install") {
      const pInt = optNum(p.vals["--interval"], "--interval"); if (pInt.err) return { code: 1, stderr: `coord install: ${pInt.err}` }
      try {
        const res = yield* Effect.promise(() => installCoordinator({ checkout: p.vals["--checkout"] ?? resolveRepoRoot(), home: p.vals["--home"] ?? os.homedir(), dryRun, verifyOnly: p.bools.has("--verify"), intervalSeconds: pInt.val }))
        return { code: res.ok ? 0 : 1, stdout: json ? JSON.stringify(res, null, 2) : [`install [${res.dryRun ? "DRY-RUN" : res.verifyOnly ? "VERIFY" : "LIVE"}] ok=${res.ok} release=${res.releaseTag}`, `bin=${res.binLink}`, ...(res.issues?.map((i) => `issue: ${i}`) ?? [])].join("\n") }
      } catch (err) { return { code: 1, stderr: `coord install: ${errStr(err)}` } }
    }
    return { code: 1, stderr: `coord: unknown command ${cmd}` }
  })

if (import.meta.main) {
  const exit = await Effect.runPromiseExit(runCli(process.argv.slice(2)))
  if (Exit.isSuccess(exit)) { if (exit.value.stdout !== undefined) console.log(exit.value.stdout); if (exit.value.stderr !== undefined) console.error(exit.value.stderr); process.exit(exit.value.code) }
  else { console.error(`coord: unexpected error: ${Cause.pretty(exit.cause)}`); process.exit(1) }
}
