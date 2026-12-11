import { spawn } from "node:child_process"
import { existsSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import { Cause, Effect, Exit } from "effect"
import { recordUiManifest, runCheckSuite, verifyUiManifest } from "./gate"
import { collectGhPrOutcomes, collectGitReverts, parseSinceWindowMs, planSelfHeal, scoreWindow } from "./improve"
import { initCoordConfig, installCoordinator, loadTicketRepos, prewarmHostCheck, type PrewarmHostCheckOptions, type PrewarmHostCheckResult, replayJournalWindow, runTicketCli, runTick, runWatchdog } from "./loop"
import {
  DEFAULT_ACP_CONFIG_PATH, DEFAULT_SCRATCH_ROOT, DEFAULT_WRAPPER_PATH, buildIsolatedCommand,
  checkHostIsolation, cleanupAcpWorktree, deliverAcpWorktree, isGateJob, killAgentPid, prepareAcpWorktree,
  runIsolationProbes, serveAcpSupervisor
} from "./sandbox"
import { type CoordEvent, DEFAULT_JOURNAL_DIR, HEAD_RE, JOURNAL_SCHEMA_VERSION, appendEvents, checkInvariants, execCmd, foldState, isRecord, readJournal, resolveRepoRoot, resolveSelfRepo, sOpt } from "./state"

export const CLI_VERSION = "0.2.0"
export interface CliOutput { readonly code: number; readonly stdout?: string; readonly stderr?: string }
type FlagSpec = { readonly bools: ReadonlySet<string>; readonly vals: ReadonlySet<string> }
const flagSpec = (bools: ReadonlyArray<string>, vals: ReadonlyArray<string>): FlagSpec => ({ bools: new Set(bools), vals: new Set(vals) })
const UI_EVIDENCE_FLAGS: Record<string, FlagSpec> = { verify: flagSpec(["--json"], ["--dir", "--head", "--repo", "--min"]), record: flagSpec(["--json"], ["--dir", "--head", "--repo"]) }
const CMD_FLAGS: Record<string, FlagSpec> = {
  version: flagSpec(["--json"], []), "--version": flagSpec(["--json"], []),
  status: flagSpec(["--json"], ["--journal"]),
  tick: flagSpec(["--dry-run", "--json"], ["--journal", "--state-dir", "--now", "--repo"]),
  "acp-serve": flagSpec([], ["--state-dir", "--log-dir", "--journal-dir", "--journal", "--config", "--poll-interval"]),
  check: flagSpec(["--full", "--dry-run", "--json"], ["--proof", "--repo"]),
  score: flagSpec(["--json", "--gh", "--help", "-h"], ["--since", "--day", "--journal", "--now", "--repo"]),
  improve: flagSpec(["--daily", "--dry-run", "--json"], ["--since", "--day", "--journal", "--now", "--repo"]),
  watchdog: flagSpec(["--dry-run", "--json"], ["--home", "--journal", "--now", "--max-stale-ms"]),
  replay: flagSpec(["--json"], ["--days", "--journal", "--now"]),
  probe: flagSpec(["--json"], []),
  init: flagSpec(["--force", "--json"], ["--dir", "--repo"]),
  install: flagSpec(["--dry-run", "--verify", "--json"], ["--home", "--checkout", "--interval"]),
}

function parseArgs(args: ReadonlyArray<string>, spec: FlagSpec): { vals: Record<string, string>; bools: Set<string>; pos: Array<string>; error?: string } {
  const vals: Record<string, string> = {}, bools = new Set<string>(), pos: Array<string> = []
  for (let i = 0; i < args.length; i += 1) {
    const a = args[i]!
    if (spec.bools.has(a)) { bools.add(a); continue }
    if (a.startsWith("--") && a.includes("=")) { const eq = a.indexOf("="), f = a.slice(0, eq), v = a.slice(eq + 1); if (!spec.vals.has(f) || !v) return { vals, bools, pos, error: `Invalid flag: ${a}` }; vals[f] = v }
    else if (spec.vals.has(a)) { const next = args[++i]; if (!next || next.startsWith("-")) return { vals, bools, pos, error: `Missing value for ${a}` }; vals[a] = next }
    else if (a.startsWith("-")) return { vals, bools, pos, error: `Unknown or unsupported flag: ${a}` }
    else pos.push(a)
  }
  return { vals, bools, pos }
}
const optNum = (raw: string | undefined, label: string): { val?: number; err?: string } => raw === undefined ? {} : Number.isFinite(Number(raw)) ? { val: Number(raw) } : { err: `Invalid ${label}: ${raw}` }
const errStr = (e: unknown) => (e instanceof Error ? e.message : String(e))

export function resolveCoordTickCommand(opts?: { readonly stateDir?: string; readonly journalDir?: string; readonly execPath?: string; readonly scriptPath?: string }): Array<string> {
  const execPath = opts?.execPath ?? process.execPath, candidate = opts?.scriptPath ?? process.argv[1], isBun = /^bun(?:$|\.)/i.test(path.basename(execPath))
  const base = isBun && candidate && !candidate.startsWith("/$bunfs/") && existsSync(candidate) ? [execPath, candidate] : [execPath]
  return [...base, "tick", ...(opts?.journalDir ? ["--journal", opts.journalDir] : []), ...(opts?.stateDir ? ["--state-dir", opts.stateDir] : [])]
}

export function extractPrewarmTargets(events: ReadonlyArray<CoordEvent>, stateDir?: string): Array<PrewarmHostCheckOptions> {
  const seen = new Set<string>(), out: Array<PrewarmHostCheckOptions> = []
  for (const ev of events) {
    if (ev.event !== "run_ended" || (ev.kind !== "build" && ev.kind !== "fix")) continue
    const d = isRecord(ev.data) ? ev.data : null, outcome = sOpt(d?.outcome); if (outcome && outcome !== "finished" && outcome !== "completed") continue
    const repo = sOpt(ev.repo), head = sOpt(ev.head); if (!repo || !head || !HEAD_RE.test(head)) continue
    const key = `${repo}@${head}`; if (seen.has(key)) continue; seen.add(key)
    const checkout = sOpt(d?.checkout); out.push({ repo, head, ...(checkout ? { checkout } : {}), ...(stateDir ? { stateDir } : {}) })
  }
  return out
}

export function makePrewarmWakeHook(opts?: { readonly stateDir?: string; readonly prewarm?: (req: PrewarmHostCheckOptions) => Promise<PrewarmHostCheckResult | unknown> }): (events: ReadonlyArray<CoordEvent>) => void {
  const runPrewarm = opts?.prewarm ?? prewarmHostCheck
  return (events) => { for (const t of extractPrewarmTargets(events, opts?.stateDir)) Promise.resolve().then(() => runPrewarm(t)).catch(() => {}) }
}

export function makeAcpWakeHandler(opts?: { readonly stateDir?: string; readonly journalDir?: string; readonly execPath?: string; readonly scriptPath?: string; readonly spawnTick?: (argv: ReadonlyArray<string>) => void; readonly extraHooks?: ReadonlyArray<(events: ReadonlyArray<CoordEvent>) => void> }): (events: ReadonlyArray<CoordEvent>) => void {
  const tickCmd = resolveCoordTickCommand({ stateDir: opts?.stateDir, journalDir: opts?.journalDir, execPath: opts?.execPath, scriptPath: opts?.scriptPath })
  const triggerTick = opts?.spawnTick ?? ((argv) => { const c = spawn(argv[0]!, [...argv.slice(1)], { detached: true, stdio: "ignore" }); c.on("error", () => {}); c.unref() })
  return (events) => { if (events.length === 0) return; try { triggerTick(tickCmd) } catch {}; if (opts?.extraHooks) for (const h of opts.extraHooks) { try { h(events) } catch {} } }
}

const helpText = () => [
  "coord (coordinator CLI)", "Usage:",
  "  coord version [--json]",
  "  coord status [--journal <p>] [--json]",
  "  coord tick [--dry-run] [--json] [--journal <p>] [--state-dir <p>] [--repo <owner/repo>] [--now <ms>]",
  "  coord acp-serve [--state-dir <p>] [--log-dir <p>] [--journal-dir <p>] [--journal <p>] [--config <p>] [--poll-interval <ms>]",
  "  coord check [--full] [--dry-run] [--proof <p>] [--repo <p>] [--json]",
  "  coord score [--since 14d] [--day YYYY-MM-DD] [--journal <p>] [--now <ms>] [--repo <owner/repo>] [--gh] [--json]",
  "  coord improve [--daily] [--dry-run] [--since 14d] [--day YYYY-MM-DD] [--journal <p>] [--now <ms>] [--repo <owner/repo>] [--json]",
  "  coord watchdog [--home <p>] [--journal <p>] [--now <ms>] [--max-stale-ms <ms>] [--dry-run] [--json]",
  "  coord replay [--days 7] [--journal <p>] [--now <ms>] [--json]",
  "  coord probe [--json]",
  "  coord init [--dir <p>] [--repo <owner/repo>] [--force] [--json]",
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
    if ((rest[0] === "--help" || rest[0] === "-h") && (cmd === "ui-evidence" || Object.hasOwn(CMD_FLAGS, cmd))) return { code: 0, stdout: helpText() }
    if (cmd === "ui-evidence") {
      const [sub, ...sr] = rest, uiSpec = sub ? UI_EVIDENCE_FLAGS[sub] : undefined
      if (!uiSpec) return { code: 1, stderr: "coord ui-evidence: expected <record|verify>" }
      const p = parseArgs(sr, uiSpec); if (p.error) return { code: 1, stderr: `coord ui-evidence ${sub}: ${p.error}` }
      const json = p.bools.has("--json"), dir = p.vals["--dir"], head = p.vals["--head"], repo = p.vals["--repo"]
      if (sub === "verify") {
        if (!dir || !head) return { code: 1, stderr: "coord ui-evidence verify: --dir and --head are required" }
        const minN = p.vals["--min"] ? Number.parseInt(p.vals["--min"], 10) : 1
        const res = verifyUiManifest(dir, { expectedHead: head, expectedRepo: repo, minScreenshots: Number.isInteger(minN) && minN > 0 ? minN : 1 })
        return { code: res.ok ? 0 : 1, stdout: json ? JSON.stringify(res, null, 2) : res.ok ? "OK" : `FAIL: ${res.errors.join("; ")}` }
      }
      if (!dir || !head || !repo || p.pos.length === 0) return { code: 1, stderr: "coord ui-evidence record: --dir, --repo, --head, and <path,viewport,route> entries are required" }
      try { const m = recordUiManifest(dir, { repo, head, entries: p.pos.map((e) => { const [rel = "", vp = "", rt = ""] = e.split(",", 3); return [rel, vp, rt] as const }) }); return { code: 0, stdout: json ? JSON.stringify(m, null, 2) : `recorded ${m.screenshots.length} screenshot(s)` } }
      catch (err) { return { code: 1, stderr: `coord ui-evidence record: ${errStr(err)}` } }
    }
    const spec = CMD_FLAGS[cmd]; if (!spec) return { code: 1, stderr: `coord: unknown command ${cmd}` }
    const p = parseArgs(rest, spec), json = p.bools.has("--json"), dryRun = p.bools.has("--dry-run"); if (p.error) return { code: 1, stderr: `coord ${cmd}: ${p.error}` }
    if (cmd === "version" || cmd === "--version") return { code: 0, stdout: json ? JSON.stringify({ version: CLI_VERSION, schema_version: JOURNAL_SCHEMA_VERSION }) : `coord ${CLI_VERSION} (schema v${JOURNAL_SCHEMA_VERSION})` }
    if (cmd === "status") {
      const jp = p.vals["--journal"] ?? DEFAULT_JOURNAL_DIR
      try {
        const res = yield* Effect.promise(() => readJournal(jp)), st = foldState(res.events), active = st.activeLeases().length
        const payload = { path: path.resolve(jp), events: res.events.length, unknown: res.unknown.length, unreadable: res.unreadable, active_leases: active, merged: st.merged.size, decisions: st.decisions.size }
        return { code: 0, stdout: json ? JSON.stringify(payload) : `journal: ${payload.path}\nevents=${payload.events} active_leases=${active} merged=${payload.merged} decisions=${payload.decisions}` }
      } catch (err) { return { code: 1, stderr: `coord status: ${errStr(err)}` } }
    }
    if (cmd === "tick") {
      const pNow = optNum(p.vals["--now"], "--now"); if (pNow.err) return { code: 1, stderr: `coord tick: ${pNow.err}` }
      try {
        const res = yield* Effect.promise(() => runTick({ dryRun, journalDir: p.vals["--journal"], stateDir: p.vals["--state-dir"], repoRoot: resolveRepoRoot(), nowMs: pNow.val, repo: p.vals["--repo"] }))
        return { code: res.ok ? 0 : 1, stdout: json ? JSON.stringify(res, null, 2) : `tick [${dryRun ? "DRY-RUN" : "LIVE"}] headroom=${res.headroomOk} expired=${res.expired} admitted=${res.admitted.length} completed=${res.completed.length} decisions=${res.decisionsOpened.length}` }
      } catch (err) { return { code: 1, stderr: `coord tick: ${errStr(err)}` } }
    }
    if (cmd === "acp-serve") {
      const pPoll = optNum(p.vals["--poll-interval"], "--poll-interval"); if (pPoll.err) return { code: 1, stderr: `coord acp-serve: ${pPoll.err}` }
      const journalDir = p.vals["--journal-dir"] ?? p.vals["--journal"]
      try {
        const res = yield* Effect.promise(() => serveAcpSupervisor({
          stateDir: p.vals["--state-dir"], logDir: p.vals["--log-dir"], journalDir, configPath: p.vals["--config"] ?? DEFAULT_ACP_CONFIG_PATH, pollIntervalMs: pPoll.val,
          onWake: makeAcpWakeHandler({ stateDir: p.vals["--state-dir"], journalDir, extraHooks: [makePrewarmWakeHook({ stateDir: p.vals["--state-dir"] })] }),
          workspaceHooks: { prepare: prepareAcpWorktree, deliver: deliverAcpWorktree, cleanup: cleanupAcpWorktree },
          isolateCommand: (argv, cwd, job) => { const isGate = isGateJob(job?.kind, job?.taskType), scratch = path.join(DEFAULT_SCRATCH_ROOT, job?.attempt?.replace(/[^A-Za-z0-9_.-]/g, "_") || "default"); return buildIsolatedCommand({ worktree: cwd, scratch, cmd: argv, mkdirWorktree: true, allowCheckoutWrite: !isGate, allowGitExec: !isGate, role: isGate ? "gate" : undefined }) },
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
    if (cmd === "score" || cmd === "improve") {
      if (p.bools.has("--help") || p.bools.has("-h")) return { code: 0, stdout: helpText() }
      const pNow = optNum(p.vals["--now"], "--now"); if (pNow.err) return { code: 1, stderr: `coord ${cmd}: ${pNow.err}` }
      const nowMs = pNow.val ?? Date.now(), journalDir = p.vals["--journal"] ?? DEFAULT_JOURNAL_DIR, repoRoot = resolveRepoRoot()
      const since = p.vals["--since"] ?? (cmd === "improve" && p.bools.has("--daily") ? "1d" : "14d"), day = p.vals["--day"]
      try {
        const sinceMs = day ? Date.parse(`${day}T00:00:00Z`) : parseSinceWindowMs(since, nowMs), sinceIso = new Date(sinceMs).toISOString()
        const ghRepos = cmd === "score" && p.bools.has("--gh") ? (p.vals["--repo"] ? [p.vals["--repo"]] : loadTicketRepos(repoRoot).repos.map((r) => r.repo)) : []
        const [jr, gitReverts, prOutcomes] = yield* Effect.promise(() => Promise.all([
          readJournal(journalDir),
          collectGitReverts(repoRoot, sinceIso, p.vals["--repo"]).catch(() => []),
          ghRepos.length > 0 ? Promise.all(ghRepos.map((r) => collectGhPrOutcomes(r, sinceMs).catch(() => []))).then((xs) => xs.flat()) : Promise.resolve(undefined),
        ]))
        const score = scoreWindow(jr.events, { ...(day ? { day } : { since }), nowMs, gitReverts, ...(prOutcomes ? { prOutcomes } : {}) })
        if (cmd === "score") return { code: 0, stdout: json ? JSON.stringify(score, null, 2) : `score ${score.since}: escaped=${score.escaped_defects.count} gate=${score.gate_calibration.agree}/${score.gate_calibration.labeled} (${score.gate_calibration.status}) zero_touch=${score.zero_touch.zero_touch_merges}/${score.zero_touch.admitted_tickets} stuck=${score.stuck_leases} violations=${score.invariant_violations}` }
        const targetRepo = p.vals["--repo"] ?? resolveSelfRepo(repoRoot), violations = checkInvariants(foldState(jr.events, nowMs), { nowMs }).violations
        if (!targetRepo) return { code: 1, stderr: "coord improve: pass --repo <owner/repo> or configure selfRepo in tickets.json" }
        let openTickets: Array<{ title: string; labels?: ReadonlyArray<string> }> = []
        if (!dryRun) {
          const ghLs = yield* Effect.promise(() => execCmd(["gh", "issue", "list", "-R", targetRepo, "--state", "open", "--json", "title,labels", "--limit", "100"]))
          if (ghLs.code === 0) try { const raw: unknown = JSON.parse(ghLs.stdout); if (Array.isArray(raw)) openTickets = raw.filter(isRecord).map((x) => ({ title: String(x.title ?? ""), labels: Array.isArray(x.labels) ? x.labels.map((l) => isRecord(l) ? String(l.name ?? "") : String(l)) : [] })) } catch {}
        }
        const plan = planSelfHeal(jr.events, violations, { nowMs, openTickets })
        if (!dryRun && plan.proposals.length > 0) {
          const prop = plan.proposals[0]!, ghCr = yield* Effect.promise(() => execCmd(["gh", "issue", "create", "-R", targetRepo, "--title", prop.title, "--body", prop.body, ...(prop.labels.length ? ["--label", prop.labels.join(",")] : [])]))
          if (ghCr.code === 0) { const m = /\/issues\/(\d+)/.exec(ghCr.stdout); yield* Effect.promise(() => appendEvents(journalDir, [{ v: JOURNAL_SCHEMA_VERSION, ts: nowMs, event: "selfheal_ticket_opened", actor: "improve", repo: targetRepo, ticket: m?.[1] ? Number(m[1]) : null, data: { key: prop.key, title: prop.title, url: ghCr.stdout.trim() } }], nowMs)) }
        }
        return { code: 0, stdout: json ? JSON.stringify({ score, plan }, null, 2) : `improve: violations=${violations.length} proposals=${plan.proposals.length} openedToday=${plan.openedToday}` }
      } catch (err) { return { code: 1, stderr: `coord ${cmd}: ${errStr(err)}` } }
    }
    if (cmd === "watchdog") {
      const pNow = optNum(p.vals["--now"], "--now"), pStale = optNum(p.vals["--max-stale-ms"], "--max-stale-ms"); if (pNow.err || pStale.err) return { code: 1, stderr: `coord watchdog: ${pNow.err ?? pStale.err}` }
      try {
        const res = yield* Effect.promise(() => runWatchdog({ home: p.vals["--home"], journalDir: p.vals["--journal"], nowMs: pNow.val, maxStaleMs: pStale.val, dryRun }))
        return { code: res.ok ? 0 : 1, stdout: json ? JSON.stringify(res, null, 2) : `watchdog: ${res.action}${res.detail ? ` (${res.detail})` : ""}` }
      } catch (err) { return { code: 1, stderr: `coord watchdog: ${errStr(err)}` } }
    }
    if (cmd === "replay") {
      const pNow = optNum(p.vals["--now"], "--now"), pDays = optNum(p.vals["--days"], "--days"); if (pNow.err || pDays.err) return { code: 1, stderr: `coord replay: ${pNow.err ?? pDays.err}` }
      try {
        const jr = yield* Effect.promise(() => readJournal(p.vals["--journal"] ?? DEFAULT_JOURNAL_DIR)), res = replayJournalWindow(jr.events, { days: pDays.val, nowMs: pNow.val })
        return { code: res.ok ? 0 : 1, stdout: json ? JSON.stringify(res, null, 2) : `replay: days=${res.days} ticks=${res.totalTicks} identical=${res.identicalTicks} diffs=${res.diffCount}` }
      } catch (err) { return { code: 1, stderr: `coord replay: ${errStr(err)}` } }
    }
    if (cmd === "probe") {
      const [pr, host] = yield* Effect.promise(() => Promise.all([runIsolationProbes(), checkHostIsolation()])), ok = pr.status === "PASS" && pr.vacuous === 0
      return { code: ok ? 0 : 1, stdout: json ? JSON.stringify({ ...pr, host }, null, 2) : [...pr.probes.map((x) => `${x.status} ${x.name}: ${x.detail}`), `status=${pr.status} vacuous=${pr.vacuous} host_ready=${host.ready}`].join("\n") }
    }
    if (cmd === "init") {
      try {
        const res = yield* Effect.promise(() => initCoordConfig({ dir: p.vals["--dir"], repo: p.vals["--repo"], force: p.bools.has("--force") }))
        return { code: 0, stdout: json ? JSON.stringify(res, null, 2) : `init ${res.dir}: created=${res.created.length} skipped=${res.skipped.length}` }
      } catch (err) { return { code: 1, stderr: `coord init: ${errStr(err)}` } }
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
