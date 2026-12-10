import { closeSync, existsSync, openSync, readdirSync, readFileSync, statSync, unlinkSync, writeSync } from "node:fs"
import { mkdir, readdir, readFile, stat } from "node:fs/promises"
import os from "node:os"
import path from "node:path"
import { gunzipSync } from "node:zlib"
import { makeAcpAdapter } from "./acp"
import * as ask from "./ask"
import * as claims from "./claims"
import * as fix from "./fix"
import * as gate from "./gate"
import * as ids from "./ids"
import { parse as parseJournalStream, prKey, reconcile, recordMerge, state as foldJournalState, ticketKey, type CoercedEvent, type JournalState, type PRView, type ParsedEventStream } from "./journal_views"
import * as land from "./land"
import * as launch from "./launch"
import * as place from "./place"
import * as props from "./props"
import * as reap from "./reap"
import * as route from "./route"
import { runSelfHealingCapture, type SelfHealOpenTicketFn } from "./self_heal"
import { appendJournalRows, LIVE_T3_STATUSES, makeT3Adapter, readBoardItems, reconcileBoard, runGh, syncBoardFile, validSessionId, type T3Adapter, type T3SessionStatus } from "./shell"
import * as start from "./start"
import { checkGateTamper, type PrSnapshot } from "./tamper"
import { asFinite, asPosInt, cmpStr, HEAD_RE, isRecord, normRow, REPO_RE, resolveRepoRoot, sOpt, type UnknownRecord } from "./util"

export const TIERS = ["journal", "claims", "route", "launch", "gate", "fix", "land", "reap", "start", "ask"] as const
export const DEFAULT_JOURNAL_DIR = process.env.COORD_JOURNAL_DIR ?? path.join(os.homedir(), ".local", "state", "coordinator", "journal")
export const DEFAULT_DECISIONS_PATH = process.env.COORDINATOR_DECISIONS ?? path.join(os.homedir(), "Code", "coordinator", "decisions.json")
const HEAVY_STATE_DIR = path.join(os.homedir(), ".local", "state", "mac-ops")

const LABEL_RE = /^[A-Za-z0-9_.:/-]{1,80}$/
const ATT_PR_RE = /^(?:gate|review|prereview|vote|fix|prereview-fix|check|continue):([^#:\s]+\/[^#:\s]+)#(\d+):/
const TITLE_TK_RE = /\b[A-Z]{2,6}-(\d+)\s+review\s+#(\d+)\b/
const PR_REF_RE = /\b(?:refs?|fixes|fixed|closes?|closed|resolves?|resolved)\s*:?\s*(?:([A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+))?#(\d+)/gi
const CLIMB_READY = "climb:ready"
const CLIMB_TITLE_RE = /\bdesign passes\b|\bhill climb\b/i
const GATE_FAIL_OUTCOMES = new Set(["reaped", "timed_out", "failed", "lost", "dropped", "launch_failed", "interrupted", "cut", "stopped"])
const RETRYABLE_SET = new Set([...ids.RETRYABLE_OUTCOMES, "reaped", "interrupted", "stopped", "cut", "dropped", "refused"])
const LAUNCH_EXTRA_KEYS = ["stopped", "kill_switch", "m1_available", "cap", "review_max", "review_reserve", "local_slots", "load", "cpus", "blocked"] as const
const REAP_EXTRA_KEYS = ["limits", "activity", "stall_ticks", "excluded_repos", "harness_only_repos", "no_pr_grace", "open_prs"] as const
const START_EXTRA_KEYS = [
  "tickets", "candidates", "issues", "prs", "pulls", "open_prs", "merged_prs", "claims", "runs", "ref_states",
  "load", "load1", "load5", "max_starts_per_pass", "max_builders", "kill_switch", "dispatch_stopped", "hold_starts",
  "frozen", "plan_tickets", "live_builders", "used_slots", "slot_cap", "cap", "build_slots", "build_cap", "park_after",
  "park_label", "pass_no", "strict_repos", "enforce_attempt_cap"
] as const

export const DEFAULT_RUNNERS_CFG = {
  runners: {
    m4: { capabilities: ["local_workspace", "follow_up", "read_only"], cpus: 14, memory_gb: 48, admission_load: 28.0, heavy_slots: 4, stale_after_seconds: 90 },
    m1: { capabilities: ["ios_sim", "xcode", "signing", "local_workspace", "follow_up", "read_only"], cpus: 8, memory_gb: 16, admission_load: 12.0, heavy_slots: 2, stale_after_seconds: 90 },
    cloud: { capabilities: ["follow_up", "read_only"], cpus: 8, memory_gb: 16, admission_load: 100.0, heavy_slots: 8, stale_after_seconds: 90 }
  },
  order: ["m4", "m1", "cloud"],
  stale_after_seconds: 90
} as const

type Rec = UnknownRecord
export interface TickAction { readonly kind: string; readonly target: string; readonly detail: string; readonly payload: Rec }
export interface TickActionResult { readonly action: TickAction; readonly ok: boolean; readonly output: string; readonly events: ReadonlyArray<Rec>; readonly skipped: boolean }
export interface TickResult {
  readonly ts: number; readonly elapsed_seconds: number; readonly dry_run: boolean; readonly tiers: ReadonlyArray<string>
  readonly actions: ReadonlyArray<TickAction>; readonly results: ReadonlyArray<TickActionResult>; readonly appended: ReadonlyArray<Rec>
  readonly unknown: ReadonlyArray<Rec>; readonly unreadable: number; readonly counts: Readonly<Record<string, number>>; readonly error?: string
}
export interface WorkflowState {
  readonly repo: string; readonly ticket: number; readonly key: string; readonly state: string; readonly reason: string | null
  readonly owner: string | null; readonly deadline: number | null; readonly runner: string | null; readonly pr: number | null
  readonly head: string | null; readonly attempt: string | null; readonly last_ts: number | null
}
export type GhFn = (args: ReadonlyArray<string>) => Promise<readonly [number, string]>
export type AppendFn = (rows: ReadonlyArray<Rec>) => Promise<void> | void
export type BoardSyncFn = (board: "decisions" | "owner", cards: ReadonlyArray<ask.Card>, withdrawals: ReadonlyArray<ask.Withdrawal>) => Promise<boolean>
export interface CurrentState {
  readonly open_prs: Record<string, Rec>; readonly open_issues: Record<string, Rec>
  readonly unsettled_threads: Record<string, Rec>; readonly loadavg?: readonly [number, number]; readonly error?: string
}
export interface TickOptions {
  readonly journalPath?: string | ReadonlyArray<string>; readonly dryRun?: boolean; readonly now?: number
  readonly since?: number; readonly until?: number; readonly wants?: ReadonlyArray<Rec>; readonly models?: Rec
  readonly config?: Rec; readonly runnersConfig?: Rec; readonly decisionsPath?: string; readonly ownerBoardPath?: string
  readonly fetchCurrent?: boolean; readonly currentState?: CurrentState; readonly loadavg?: readonly [number, number]
  readonly extraState?: Rec; readonly gh?: GhFn; readonly t3?: T3Adapter; readonly runners?: Record<string, T3Adapter>
  readonly appendBatch?: AppendFn; readonly syncBoard?: BoardSyncFn; readonly healthStateDir?: string
  readonly scenariosDir?: string; readonly openTicketFn?: SelfHealOpenTicketFn
}

const REVIEW_RUNNER_KINDS = new Set(["gate", "review", "prereview", "vote"])
const FIX_RUNNER_KINDS = new Set(["fix", "check", "prereview-fix"])

/** Resolve configured runner name for a repository and activity kind. */
export function resolveRepoRunner(
  config: unknown,
  repo?: string | null,
  kind?: string | null
): string {
  const cfg = isRecord(config) ? config : null
  const repos = cfg && isRecord(cfg.repos) ? cfg.repos : null
  const repoKey = sOpt(repo)
  let repoCfg: Rec | null = null
  if (repos && repoKey) {
    if (isRecord(repos[repoKey])) repoCfg = repos[repoKey]
    else if (repoKey.includes("/")) {
      const shortName = repoKey.slice(repoKey.lastIndexOf("/") + 1)
      if (shortName && isRecord(repos[shortName])) repoCfg = repos[shortName]
    } else {
      const qualified = `shyamsivakumar/${repoKey}`
      if (isRecord(repos[qualified])) repoCfg = repos[qualified]
    }
  }
  if (repoCfg) {
    const k = (sOpt(kind) ?? "build").toLowerCase()
    const perKind = REVIEW_RUNNER_KINDS.has(k)
      ? sOpt(repoCfg.gateRunner)
      : FIX_RUNNER_KINDS.has(k)
        ? sOpt(repoCfg.fixRunner)
        : (k === "build" || launch.BUILD_TASK_TYPES.has(k))
          ? sOpt(repoCfg.buildRunner)
          : null
    if (perKind) return perKind
    const repoRunner = sOpt(repoCfg.runner)
    if (repoRunner) return repoRunner
  }
  return (cfg ? sOpt(cfg.runner) : null) ?? "t3"
}

/** Capture a live PR snapshot via GitHub CLI for gate tamper comparison. */
export async function capturePrSnapshot(repo: string, pr: number, gh: GhFn): Promise<PrSnapshot | null> {
  const cleanRepo = validRepo(repo)
  const prNum = asPosInt(pr)
  if (!cleanRepo || prNum === null) return null
  const [rc, out] = await gh(["pr", "view", String(prNum), "-R", cleanRepo, "--json", "headRefOid,state,labels,commits"])
  if (rc !== 0) return null
  let raw: unknown
  try { raw = JSON.parse(out) } catch { return null }
  if (!isRecord(raw)) return null
  const head = validHead(raw.headRefOid)
  if (!head) return null
  const state = (sOpt(raw.state) ?? "OPEN").toUpperCase()
  const labelNames: Array<string> = []
  if (Array.isArray(raw.labels)) {
    for (const item of raw.labels) {
      if (typeof item === "string" && item.trim()) labelNames.push(item.trim())
      else if (isRecord(item) && typeof item.name === "string" && item.name.trim()) labelNames.push(item.name.trim())
    }
  }
  return {
    repo: cleanRepo,
    pr: prNum,
    head,
    state,
    merged: state === "MERGED",
    labels: labelNames,
    ...(Array.isArray(raw.commits) ? { commitCount: raw.commits.length } : {})
  }
}

const validRepo = (v: unknown): string | null => (typeof v === "string" && !v.startsWith("-") && REPO_RE.test(v) ? v : null)
const validHead = (v: unknown): string | null => (typeof v === "string" && HEAD_RE.test(v) ? v : null)
const validLabel = (v: unknown): string | null => (typeof v === "string" && !v.startsWith("-") && LABEL_RE.test(v) ? v : null)
const readJsonSyncOpt = (p: string): Rec | null => { try { const r = JSON.parse(readFileSync(p, "utf8")); return isRecord(r) ? r : null } catch { return null } }
const findJson = (cands: ReadonlyArray<string | undefined>): Rec | null => {
  for (const p of cands) if (p && existsSync(p)) { const r = readJsonSyncOpt(p); if (r) return r }
  return null
}

export async function readTickJournal(paths: ReadonlyArray<string>, opts?: { readonly since?: number; readonly until?: number }): Promise<ParsedEventStream> {
  const files: Array<string> = []
  const unknownFiles: Array<{ index: number; line: number | null; event: string | null; reason: string; source: string }> = []
  let unreadable = 0
  for (const rawPath of paths) {
    const resolved = path.resolve(rawPath)
    try {
      const st = await stat(resolved)
      if (st.isDirectory()) for (const n of (await readdir(resolved)).filter((f) => f.startsWith("events-") && f.endsWith(".jsonl")).sort()) files.push(path.join(resolved, n))
      else files.push(resolved)
    } catch { unreadable += 1; unknownFiles.push({ index: -1, line: null, event: null, reason: "unreadable_file", source: resolved }) }
  }
  const lines: Array<string> = []
  for (const f of files) {
    try {
      const txt = f.endsWith(".gz") ? gunzipSync(await readFile(f)).toString("utf8") : await readFile(f, "utf8")
      lines.push(...txt.split(/\r?\n/))
    } catch { unreadable += 1; unknownFiles.push({ index: -1, line: null, event: null, reason: "unreadable_file", source: f }) }
  }
  const stream = parseJournalStream(lines, { since: opts?.since, until: opts?.until })
  return unreadable === 0 ? stream : { ...stream, unknown: [...unknownFiles, ...stream.unknown], unreadable: stream.unreadable + unreadable }
}

export function workflowState(stream: ParsedEventStream | ReadonlyArray<CoercedEvent>, repo: string, ticket: number, now?: number): WorkflowState {
  if (!validRepo(repo) || asPosInt(ticket) === null) throw new Error(`invalid workflow target: repo=${repo}, ticket=${ticket}`)
  const events = Array.isArray(stream) ? stream : (stream as ParsedEventStream).events
  const ordered = events.map((ev, idx) => ({ ev, idx })).filter(({ ev }) => now === undefined || ev.ts <= now).sort((a, b) => (a.ev.ts !== b.ev.ts ? a.ev.ts - b.ev.ts : a.idx - b.idx))
  const ticketPrs = new Set<number>()
  for (const { ev } of ordered) {
    if (ev.repo !== repo || ev.pr === null) continue
    if (ev.ticket === ticket) ticketPrs.add(ev.pr)
    else if (ev.ticket === null && (ev.event === "launched" || ev.event === "enqueued") && typeof ev.data.title === "string") {
      const m = TITLE_TK_RE.exec(ev.data.title)
      if (m && Number(m[2]) === ev.pr && Number(m[1]) === ticket) ticketPrs.add(ev.pr)
    }
  }
  let st = "queued", reason: string | null = null, owner: string | null = null, deadline: number | null = null
  let runner: string | null = null, pr: number | null = null, head: string | null = null, attempt: string | null = null, lastTs: number | null = null
  const reset = (nextSt: string) => { st = nextSt; reason = owner = deadline = null }
  const WAIT_EVS = new Set(["place_wait", "ticket_parked", "start_deferred", "start_refused", "approval_wait_started", "decision_queued", "decision_raised", "merge_held", "merge_hold", "round_cap", "close_failed", "fix_idle", "repo_access_blocked", "partial_merged"])
  const HUMAN_WAITS = new Set(["approval_wait_started", "decision_queued", "decision_raised", "merge_held", "merge_hold", "round_cap", "close_failed"])
  for (const { ev } of ordered) {
    const parsedAtt = typeof ev.attempt === "string" ? ids.parseActivityId(ev.attempt) : null
    const attMatches = parsedAtt !== null && String(parsedAtt.repo ?? "").toLowerCase() === repo.toLowerCase() && ((parsedAtt.head === null && parsedAtt.number === ticket) || (parsedAtt.head !== null && parsedAtt.number !== null && ticketPrs.has(parsedAtt.number)))
    if ((ev.repo !== null && ev.repo !== repo) || (ev.ticket !== null && ev.ticket !== ticket)) continue
    if (!(ev.ticket === ticket || (ev.pr !== null && ticketPrs.has(ev.pr)) || attMatches)) continue
    const d = ev.data, name = ev.event
    lastTs = ev.ts
    if (ev.pr !== null) pr = ev.pr
    if (ev.head) head = ev.head
    if (typeof ev.attempt === "string" && ev.attempt) attempt = ev.attempt
    if (["ticket_opened", "ticket_unparked", "decision_answered", "decision_cleared", "approval_wait_ended"].includes(name)) reset("queued")
    else if (name === "ticket_stage") {
      const stg = (sOpt(d.stage) ?? "").toLowerCase()
      reset(stg === "closed" || stg === "abandoned" ? "closed" : stg === "started" ? "building" : stg === "todo" ? "queued" : st)
    } else if (name === "placed") { runner = sOpt(d.runner) ?? sOpt(ev.arm) ?? runner; reset("placed") }
    else if (WAIT_EVS.has(name)) {
      st = "waiting"; reason = sOpt(d.reason) ?? sOpt(d.wait) ?? name
      owner = sOpt(d.owner) ?? (HUMAN_WAITS.has(name) ? "human" : name === "partial_merged" ? "builder" : sOpt(ev.actor) ?? "harness")
      deadline = asFinite(d.deadline)
    } else if (name === "ticket_started") reset("building")
    else if (name === "activity_scheduled" || name === "enqueued") {
      if (!["placed", "building", "gating", "fixing", "landing", "closed"].includes(st)) reset("queued")
    } else if (["activity_started", "attempt_started", "launched", "activity_heartbeat"].includes(name)) {
      const ak = (sOpt(ev.kind) ?? sOpt(d.kind) ?? (parsedAtt?.kind ? String(parsedAtt.kind) : "") ?? "build").toLowerCase()
      runner = sOpt(d.runner) ?? runner
      reset(["gate", "review", "prereview", "vote"].includes(ak) ? "gating" : ak === "fix" || ak === "prereview-fix" || ak === "check" ? "fixing" : ["land", "merge"].includes(ak) ? "landing" : "building")
    } else if (["pr_opened", "pr_updated", "pr_new_head", "scope_checked", "gate_queued"].includes(name)) reset("gating")
    else if (["fix_sent", "fix_resent", "conflict_sent"].includes(name)) reset("fixing")
    else if ((name === "gate_verdict" || name === "gate" || name === "review") && ev.kind !== "prereview") {
      const rtxt = typeof d.reply === "string" ? d.reply : typeof d.text === "string" ? d.text : typeof d.lines === "string" ? d.lines : null
      const pv = rtxt !== null && ev.head ? gate.parseReply(rtxt, ev.head) : null
      const effV = pv === "PASS" || pv === "FAIL" || pv === "CONFLICT" ? pv : String(d.verdict ?? "").toUpperCase()
      if (effV === "PASS") reset("landing")
      else if (effV === "FAIL") reset("fixing")
      else if (effV === "SPLIT" || effV === "CONFLICT") { st = "waiting"; reason = "gate_split"; owner = "human"; deadline = null }
    } else if (["merge_intent", "merged", "merged_outside_lane"].includes(name)) reset("landing")
    else if (name === "main_checked" && (d.state === "red" || d.ok === false)) { st = "waiting"; reason = "merge_candidate_red"; owner = "human"; deadline = null }
    else if (["activity_ended", "attempt_ended", "job_ended", "run_reaped"].includes(name)) {
      const outS = String(d.outcome ?? d.status ?? d.reason ?? "").trim().toLowerCase()
      if (["timed_out", "lost", "failed", "load_timeout", "reaped", "interrupted"].includes(outS) && !["landing", "closed", "waiting"].includes(st)) {
        st = "queued"; reason = outS; owner = deadline = null
      }
    } else if (["ticket_closed", "issue_already_closed", "ticket_abandoned"].includes(name)) reset("closed")
  }
  return { repo, ticket, key: `${repo}#${ticket}`, state: st, reason, owner, deadline, runner, pr, head, attempt, last_ts: lastTs }
}

function collectM4Health(effNow: number, stateDir = HEAVY_STATE_DIR): Rec {
  const load = Math.round((os.loadavg()[0] ?? 0) * 100) / 100
  const cpus = Math.max(1, os.cpus().length)
  const admissionLoad = 2.0 * cpus
  const cap = readJsonSyncOpt(path.join(stateDir, "capacity.json"))
  const heavyCap = cap && typeof cap.heavy_slots === "number" && Number.isInteger(cap.heavy_slots) ? cap.heavy_slots : null
  let heavyLive = 0
  const jobsDir = path.join(stateDir, "heavy-jobs")
  if (existsSync(jobsDir)) {
    try { for (const entry of readdirSync(jobsDir)) if (readJsonSyncOpt(path.join(jobsDir, entry, "record.json"))?.state === "running") heavyLive += 1 } catch {}
  }
  const data: Rec = { runner: "m4", load, cpus, admission_load: admissionLoad, overloaded: load > admissionLoad }
  if (heavyCap !== null) Object.assign(data, { heavy_limit: heavyCap, heavy_live: heavyLive, heavy_free: Math.max(0, heavyCap - heavyLive) })
  return { v: 1, ts: effNow, event: "runner_health", actor: "tick", data }
}

function connNodes(conn: unknown, label: string): readonly [Array<Rec> | null, string | null] {
  if (!isRecord(conn)) return [null, `${label} missing mapping`]
  if (!isRecord(conn.pageInfo) || typeof conn.pageInfo.hasNextPage !== "boolean" || !Array.isArray(conn.nodes)) return [null, `${label} malformed connection`]
  return conn.pageInfo.hasNextPage ? [null, `${label} truncated`] : [conn.nodes as Array<Rec>, null]
}

function extractLabels(raw: unknown, label: string): readonly [Array<string> | null, string | null] {
  const [nodes, err] = connNodes(raw, label)
  if (err || !nodes) return [null, err]
  const out: Array<string> = []
  for (const n of nodes) { if (!isRecord(n) || typeof n.name !== "string" || !n.name) return [null, `${label} malformed label row`]; out.push(n.name) }
  return [out, null]
}

async function readCurrentState(reposCfg: Rec, gh: GhFn, runners: Record<string, T3Adapter>): Promise<{ readonly cur?: CurrentState; readonly error?: string }> {
  const repos = Object.keys(reposCfg).filter((r) => validRepo(r) !== null)
  if (repos.length === 0) return { error: "no valid configured repositories for current state" }
  const qBody = repos.map((r, i) => {
    const [owner, name] = r.split("/", 2)
    return `r${i}: repository(owner:"${owner}",name:"${name}"){pullRequests(states:OPEN,first:100){pageInfo{hasNextPage}nodes{number headRefOid baseRefName headRefName isDraft title body createdAt labels(first:100){pageInfo{hasNextPage}nodes{name}}closingIssuesReferences(first:50){pageInfo{hasNextPage}nodes{number repository{nameWithOwner}}}}}issues(states:OPEN,first:100){pageInfo{hasNextPage}nodes{number title body state labels(first:100){pageInfo{hasNextPage}nodes{name}}blockedBy(first:20){totalCount nodes{number state repository{nameWithOwner}}}}}}`
  }).join(" ")
  const [rc, out] = await gh(["api", "graphql", "-f", `query=query{${qBody}}`])
  if (rc !== 0) return { error: `github current state read failed: ${out.slice(0, 200) || `exit ${rc}`}` }
  let gql: unknown
  try { gql = JSON.parse(out) } catch { return { error: "github current state returned malformed JSON" } }
  if (!isRecord(gql) || gql.errors || !isRecOr(gql.data)) return { error: `github current state error: ${String(isRecord(gql) ? gql.errors : "bad response").slice(0, 200)}` }
  const openPrs: Record<string, Rec> = {}, openIssues: Record<string, Rec> = {}
  for (let i = 0; i < repos.length; i += 1) {
    const r = repos[i]!, rd = gql.data[`r${i}`]
    if (!isRecord(rd)) return { error: `github current state malformed for ${r}` }
    const [prNodes, prErr] = connNodes(rd.pullRequests, `github ${r} pullRequests`)
    if (prErr || !prNodes) return { error: prErr ?? "pullRequests error" }
    const [issNodes, issErr] = connNodes(rd.issues, `github ${r} issues`)
    if (issErr || !issNodes) return { error: issErr ?? "issues error" }
    for (const pr of prNodes) {
      const pn = isRecord(pr) ? asPosInt(pr.number) : null
      if (!isRecord(pr) || pn === null) return { error: `github current state malformed PR row in ${r}` }
      if (!pr.isDraft && !validHead(pr.headRefOid)) return { error: `github current state missing headRefOid for ${r}#${pn}` }
      const [lbls, lErr] = extractLabels(pr.labels, `github ${r}#${pn} labels`)
      if (lErr || !lbls) return { error: lErr ?? "labels error" }
      const [cNodes, cErr] = connNodes(pr.closingIssuesReferences, `github ${r}#${pn} closingIssuesReferences`)
      if (cErr || !cNodes) return { error: cErr ?? "closingIssues error" }
      const body = String(pr.body ?? ""), title = String(pr.title ?? ""), tks: Array<number> = []
      for (const m of `${title}\n${body}`.replace(/```[\s\S]*?```/g, " ").matchAll(PR_REF_RE)) {
        if ((!m[1] || m[1].toLowerCase() === r.toLowerCase()) && Number(m[2]) > 0) tks.push(Number(m[2]))
      }
      for (const cn of cNodes) {
        const cnum = isRecord(cn) ? asPosInt(cn.number) : null
        if (!isRecord(cn) || cnum === null) return { error: `github current state malformed closing issue ref in ${r}#${pn}` }
        const crepo = isRecord(cn.repository) ? cn.repository.nameWithOwner : null
        if (!crepo || String(crepo).toLowerCase() === r.toLowerCase()) tks.push(cnum)
      }
      const uniqTks = Array.from(new Set(tks))
      openPrs[prKey(r, pn)] = { repo: r, number: pn, state: "open", head: pr.headRefOid, base: pr.baseRefName || "main", branch: pr.headRefName, draft: Boolean(pr.isDraft), title, body, createdAt: pr.createdAt, labels: lbls, ticket: uniqTks[0] ?? null, tickets: uniqTks }
    }
    for (const iss of issNodes) {
      const inum = isRecord(iss) ? asPosInt(iss.number) : null
      if (!isRecord(iss) || inum === null) return { error: `github current state malformed issue row in ${r}` }
      const [lbls, lErr] = extractLabels(iss.labels, `github ${r}#${inum} labels`)
      if (lErr || !lbls) return { error: lErr ?? "labels error" }
      openIssues[ticketKey(r, inum)] = { repo: r, number: inum, state: String(iss.state ?? "OPEN").toUpperCase(), title: String(iss.title ?? ""), body: String(iss.body ?? ""), labels: lbls, blockedBy: iss.blockedBy }
    }
  }
  const unsettled: Record<string, Rec> = {}
  for (const adapter of new Set(Object.values(runners))) {
    let sessions: Record<string, T3SessionStatus>
    try { sessions = await adapter.list() } catch (err) { return { error: err instanceof Error ? err.message : String(err) } }
    for (const [sid, st] of Object.entries(sessions)) {
      const tid = validSessionId(sid)
      if (!tid || !st.status) return { error: `${adapter.name} current state malformed session row` }
      if (!st.settled) unsettled[tid] = { status: st.status, title: st.title, projectId: st.projectId, updatedAt: st.updatedAt, runner: st.runner || adapter.name }
    }
  }
  return { cur: { open_prs: openPrs, open_issues: openIssues, unsettled_threads: unsettled } }
}
const isRecOr = (v: unknown): v is Rec => isRecord(v)

function unresolvedTextBlockerRefs(tickets: ReadonlyArray<unknown>, cur: CurrentState, stream: ParsedEventStream, reposCfg: Rec): Array<readonly [string, number]> {
  const keyMap = new Map<string, number>(), journalClosed = new Set<string>()
  for (const ev of stream.events) {
    if (!ev.repo) continue
    if (ev.event === "ticket_opened" && ev.ticket !== null) {
      journalClosed.delete(`${ev.repo}#${ev.ticket}`)
      if (typeof ev.data.key === "string" && ev.data.key) keyMap.set(`${ev.repo}#${ev.data.key}`, ev.ticket)
    } else if (ev.event === "ticket_updated" && ev.ticket !== null && String(ev.data.state ?? "").toUpperCase() === "OPEN") {
      journalClosed.delete(`${ev.repo}#${ev.ticket}`)
    } else if (ev.event === "ticket_closed" && ev.ticket !== null) {
      journalClosed.add(`${ev.repo}#${ev.ticket}`)
    } else if ((ev.event === "pr_opened" || ev.event === "pr_head") && ev.pr !== null) {
      journalClosed.delete(`${ev.repo}#${ev.pr}`)
    } else if ((ev.event === "pr_closed" || ev.event === "merged" || ev.event === "merged_outside_lane") && ev.pr !== null) {
      journalClosed.add(`${ev.repo}#${ev.pr}`)
    }
  }
  const openLower = new Set<string>([
    ...Object.keys(cur.open_issues).map((k) => k.toLowerCase()),
    ...Object.keys(cur.open_prs).map((k) => k.toLowerCase())
  ])
  const refs: Array<readonly [string, number]> = [], seen = new Set<string>()
  for (const t of tickets) {
    if (!isRecord(t)) continue
    const lbls = new Set(Array.isArray(t.labels) ? t.labels.filter((x): x is string => typeof x === "string") : [])
    if (!lbls.has("stage:todo") || lbls.has("stage:started") || lbls.has("stage:backlog")) continue
    const repo = sOpt(t.repo), body = typeof t.body === "string" ? t.body : ""
    if (!repo || !body) continue
    const rcfg = isRecord(reposCfg[repo]) ? reposCfg[repo] : isRecord(start.DEFAULT_REPOS[repo]) ? start.DEFAULT_REPOS[repo] : {}
    const rkey = isRecord(rcfg) && typeof rcfg.key === "string" && rcfg.key ? rcfg.key : null
    for (const [tr, tn] of start.textBlockerRefs(repo, body, { repoKey: rkey, keyMap })) {
      if (!tr || tn === null) continue
      const k = `${tr}#${tn}`
      if (seen.has(k) || openLower.has(k.toLowerCase()) || journalClosed.has(k)) continue
      seen.add(k); refs.push([tr, tn])
    }
  }
  return refs
}

async function readRefStates(refs: ReadonlyArray<readonly [string, number]>, gh: GhFn): Promise<Record<string, string>> {
  const byRepo = new Map<string, Array<number>>()
  for (const [r, n] of refs) {
    if (!validRepo(r) || n <= 0) continue
    const arr = byRepo.get(r) ?? []; if (!arr.includes(n)) arr.push(n); byRepo.set(r, arr)
  }
  if (byRepo.size === 0) return {}
  const entries = Array.from(byRepo.entries())
  const qBody = entries.map(([r, nums], i) => {
    const [owner, name] = r.split("/", 2)
    return `r${i}: repository(owner:"${owner}",name:"${name}"){${nums.map((n, j) => `n${j}: issueOrPullRequest(number:${n}){... on Issue{state} ... on PullRequest{state}}`).join(" ")}}`
  }).join(" ")
  const [rc, out] = await gh(["api", "graphql", "-f", `query=query{${qBody}}`])
  if (rc !== 0) return {}
  let gql: unknown
  try { gql = JSON.parse(out) } catch { return {} }
  const data = isRecord(gql) && isRecord(gql.data) ? gql.data : null
  if (!data) return {}
  const states: Record<string, string> = {}
  for (let i = 0; i < entries.length; i += 1) {
    const [r, nums] = entries[i]!, rd = data[`r${i}`]
    if (!isRecord(rd)) continue
    for (let j = 0; j < nums.length; j += 1) {
      const node = rd[`n${j}`]
      if (isRecord(node) && typeof node.state === "string" && node.state.trim()) states[`${r}#${nums[j]}`] = node.state.trim().toLowerCase()
    }
  }
  return states
}

function buildPrIndex(events: ReadonlyArray<CoercedEvent>) {
  const prIdx = new Map<string, Array<number>>(), tkIdx = new Map<string, Array<number>>(), tkPrs = new Map<string, Set<string>>()
  const thrIdx = new Map<string, Array<number>>(), itemIdx = new Map<string, Array<number>>(), attIdx = new Map<string, Array<number>>()
  const links: Array<readonly [string | null, string | null, string | null, string | null, string | null]> = []
  const add = <K>(m: Map<K, Array<number>>, k: K, idx: number) => { const a = m.get(k); if (a) a.push(idx); else m.set(k, [idx]) }
  for (let i = 0; i < events.length; i += 1) {
    const ev = events[i]!
    let pk: string | null = ev.repo && ev.pr !== null ? prKey(ev.repo, ev.pr) : null
    if (!pk && typeof ev.attempt === "string") { const m = ATT_PR_RE.exec(ev.attempt); if (m) pk = prKey(m[1]!, Number(m[2])) }
    let tkKey: string | null = null
    if (pk) {
      add(prIdx, pk, i)
      const [repoSlug, prStr] = pk.split("#", 2)
      let tkNum = ev.ticket
      if (tkNum === null && typeof ev.data.title === "string") { const tm = TITLE_TK_RE.exec(ev.data.title); if (tm && Number(tm[2]) === Number(prStr)) tkNum = Number(tm[1]) }
      if (tkNum !== null) {
        tkKey = ticketKey(repoSlug!, tkNum)
        let s = tkPrs.get(tkKey); if (!s) { s = new Set(); tkPrs.set(tkKey, s) }; s.add(pk)
      }
    } else if (ev.repo && ev.ticket !== null) tkKey = ticketKey(ev.repo, ev.ticket)
    const attS = typeof ev.attempt === "string" && ev.attempt ? ev.attempt : null
    const itemK = ev.item !== null && ev.item !== "" ? String(ev.item) : null
    if (tkKey) add(tkIdx, tkKey, i)
    if (ev.thread) add(thrIdx, ev.thread, i)
    if (itemK) add(itemIdx, itemK, i)
    if (attS) add(attIdx, attS, i)
    links.push([pk, tkKey, ev.thread, itemK, attS])
  }
  return (repo: string, prNum: number) => {
    const pk = prKey(repo, prNum), seenIdx = new Set<number>(), seenThr = new Set<string>(), seenItem = new Set<string>(), seenAtt = new Set<string>(), prTks = new Set<string>()
    const queue = [...(prIdx.get(pk) ?? [])]
    while (queue.length > 0) {
      const i = queue.pop()!
      if (seenIdx.has(i)) continue
      const [rPk, rTk, rThr, rItem, rAtt] = links[i]!
      if (rPk && rPk !== pk) continue
      seenIdx.add(i)
      if (rTk) prTks.add(rTk)
      if (rThr && !seenThr.has(rThr)) { seenThr.add(rThr); queue.push(...(thrIdx.get(rThr) ?? [])) }
      if (rItem && !seenItem.has(rItem)) { seenItem.add(rItem); queue.push(...(itemIdx.get(rItem) ?? [])) }
      if (rAtt && !seenAtt.has(rAtt)) { seenAtt.add(rAtt); queue.push(...(attIdx.get(rAtt) ?? [])) }
    }
    for (const tkKey of prTks) {
      for (const j of tkIdx.get(tkKey) ?? []) seenIdx.add(j)
      for (const sib of tkPrs.get(tkKey) ?? []) if (sib !== pk) {
        for (const j of prIdx.get(sib) ?? []) if (["merged", "gate_verdict", "gate", "review"].includes(events[j]!.event)) seenIdx.add(j)
      }
    }
    const ordered = Array.from(seenIdx).sort((a, b) => a - b)
    return { sub: ordered.map((i) => events[i]!), origIdxs: ordered }
  }
}

function gateRetryState(sub: ReadonlyArray<CoercedEvent>, repo: string, prNum: number, head: string, models: Rec) {
  const leafToIdent = new Map<string, string>()
  for (const entry of Array.isArray(models.review) ? models.review : []) {
    if (isRecord(entry) && isRecord(entry.selection)) {
      const leaf = (String(entry.selection.model ?? "").split("/").pop() ?? "").toLowerCase()
      if (leaf && !leafToIdent.has(leaf)) leafToIdent.set(leaf, route.identity(entry.selection))
    }
  }
  const attIdent = new Map<string, string>(), thrKey = new Map<string, string>(), failedKeys: Array<string> = [], seenFailed = new Set<string>()
  for (let idx = 0; idx < sub.length; idx += 1) {
    const ev = sub[idx]!
    if (ev.repo !== repo || ev.pr !== prNum || (ev.head !== null && ev.head !== head)) continue
    const attStr = typeof ev.attempt === "string" && ev.attempt ? ev.attempt : null
    const isGateHint = ev.kind === "gate" || Boolean(attStr?.startsWith("gate:"))
    const attK = attStr ?? (ev.thread ? `thr:${ev.thread}` : null)
    if ((ev.event === "launched" || ev.event === "attempt_started" || ev.event === "activity_started") && isGateHint) {
      const prov = sOpt(ev.data.provider), mod = sOpt(ev.model) ?? sOpt(ev.data.model)
      const ident = prov && mod ? route.identity({ instanceId: prov, model: mod }) : mod ? (leafToIdent.get((mod.split("/").pop() ?? "").toLowerCase()) ?? mod) : ""
      if (ident && attK) attIdent.set(attK, ident)
      if (ev.thread && attK) thrKey.set(ev.thread, attK)
    }
    const match = isGateHint || Boolean(ev.thread && thrKey.has(ev.thread)) || Boolean(attStr && attIdent.has(attStr))
    const outS = String(ev.data.outcome ?? ev.data.status ?? "").trim().toLowerCase()
    const isFail = match && (ev.event === "run_reaped" || (["activity_ended", "attempt_ended", "job_ended", "launch_failed", "dropped"].includes(ev.event) && (ev.event === "launch_failed" || ev.event === "dropped" || GATE_FAIL_OUTCOMES.has(outS))))
    if (isFail) {
      const key = attK ?? (ev.thread ? thrKey.get(ev.thread) : undefined) ?? `idx:${idx}`
      if (!seenFailed.has(key)) { seenFailed.add(key); failedKeys.push(key) }
    }
  }
  const failCounts = new Map<string, number>()
  for (const key of failedKeys) { const id = attIdent.get(key); if (id) failCounts.set(id, (failCounts.get(id) ?? 0) + 1) }
  return { refusedIdents: Array.from(failCounts.entries()).filter(([, c]) => c >= 2).map(([id]) => id).sort(cmpStr), failedAttempts: failedKeys.length }
}

function acquireLock(lockFile: string): void {
  for (let tries = 0; tries < 25; tries += 1) {
    try {
      const fd = openSync(lockFile, "wx", 0o600)
      try { writeSync(fd, `${process.pid}\n`) } finally { closeSync(fd) }
      return
    } catch (err) {
      if ((err as NodeJS.ErrnoException).code !== "EEXIST") throw err
      try {
        const pid = Number.parseInt(readFileSync(lockFile, "utf8").trim(), 10)
        if (Number.isInteger(pid) && pid > 0) {
          try { process.kill(pid, 0) } catch (kerr) { if ((kerr as NodeJS.ErrnoException).code === "ESRCH") { unlinkSync(lockFile); continue } }
        } else if (Date.now() - statSync(lockFile).mtimeMs > 5_000) {
          unlinkSync(lockFile)
          continue
        }
      } catch {}
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 50)
    }
  }
  throw new Error(`live tick locked: ${lockFile}`)
}

export async function runTick(opts: TickOptions = {}): Promise<TickResult> {
  const startedMs = performance.now()
  const effNow = opts.now !== undefined ? asFinite(opts.now) : Date.now() / 1000
  if (effNow === null || effNow < 0) throw new Error(`now must be a non-negative finite number, got ${String(opts.now)}`)
  const dryRun = Boolean(opts.dryRun)
  if (!dryRun && (opts.since !== undefined || opts.until !== undefined)) throw new Error("live tick forbids --since/--until; use --dry-run for bounded replay")
  const jpaths = opts.journalPath ? (Array.isArray(opts.journalPath) ? [...opts.journalPath] : [opts.journalPath]) : [DEFAULT_JOURNAL_DIR]
  const firstPath = path.resolve(jpaths[0]!)
  const jbase = firstPath.endsWith(".jsonl") ? path.dirname(firstPath) : firstPath
  let lockFile: string | null = null
  if (!dryRun && !opts.appendBatch) { await mkdir(jbase, { recursive: true }); lockFile = path.join(jbase, ".v2-tick.lock"); acquireLock(lockFile) }
  try { return await runTickLocked({ ...opts, jpaths, jbase: firstPath.endsWith(".jsonl") ? firstPath : jbase, startedMs, effNow, dryRun }) }
  finally { if (lockFile) try { unlinkSync(lockFile) } catch {} }
}

async function runTickLocked(opts: TickOptions & { readonly jpaths: ReadonlyArray<string>; readonly jbase: string; readonly startedMs: number; readonly effNow: number; readonly dryRun: boolean }): Promise<TickResult> {
  const { effNow, dryRun, startedMs } = opts
  const emptyErr = (error: string): TickResult => ({ ts: effNow, elapsed_seconds: Math.round(((performance.now() - startedMs) / 1000) * 10000) / 10000, dry_run: dryRun, tiers: [], actions: [], results: [], appended: [], unknown: [], unreadable: 0, counts: {}, error })
  const repoRoot = resolveRepoRoot()
  const cfg = opts.config ?? findJson([process.env.COORDQ_TICKETS_CONFIG, path.resolve(process.cwd(), "coordinator", "config", "tickets.json"), path.join(repoRoot, "coordinator", "config", "tickets.json"), path.join(os.homedir(), ".coordinator", "tickets.json")]) ?? {}
  const effModels = opts.models ?? findJson([path.join(os.homedir(), ".coordinator", "models.json"), path.resolve(process.cwd(), "coordinator", "models.json")]) ?? (route.DEFAULT_MODELS as unknown as Rec)
  const extra = opts.extraState ?? {}
  const effRunnersCfg = opts.runnersConfig ?? (isRecord(extra.runners_config) ? extra.runners_config : null) ?? findJson([path.resolve(process.cwd(), "coordinator", "config", "runners.json"), path.join(repoRoot, "coordinator", "config", "runners.json"), path.join(os.homedir(), ".coordinator", "runners.json")]) ?? (isRecord(cfg.runners) ? cfg.runners : (DEFAULT_RUNNERS_CFG as unknown as Rec))
  const reposCfg = isRecord(cfg.repos) ? cfg.repos : (start.DEFAULT_REPOS as unknown as Rec)
  const gh: GhFn = opts.gh ?? ((args) => runGh(args))
  const defaultT3 = opts.t3 ?? makeT3Adapter()
  const runners: Record<string, T3Adapter> = opts.runners ?? { t3: defaultT3, acp: makeAcpAdapter() }

  let cur: CurrentState | undefined = opts.currentState
  if (cur?.error) return emptyErr(cur.error)
  if (!cur && opts.fetchCurrent) {
    const fetched = await readCurrentState(reposCfg, gh, runners)
    if (fetched.error || !fetched.cur) return emptyErr(fetched.error ?? "failed to read current state")
    cur = fetched.cur
  }

  const tiersRan: Array<string> = ["journal"]
  const stream = await readTickJournal(opts.jpaths, { since: opts.since, until: opts.until })
  if (!dryRun && stream.unknown.some((u) => u.reason === "unreadable_file")) throw new Error("live tick aborted: unreadable journal file")
  const rawJstate = foldJournalState(stream, { now: effNow })
  const rawClosedTks = new Set(Object.entries(rawJstate.tickets).filter(([, tv]) => tv.stage === "closed" || tv.stage === "abandoned").map(([k]) => k))
  const jstate: JournalState = cur ? reconcile(rawJstate, cur) : rawJstate

  const liveThrs: Record<string, Rec> = {}, liveTks = new Set<string>(), livePrs = new Set<string>(), openPrTks = new Set<string>()
  if (cur) {
    for (const [tid, t] of Object.entries(cur.unsettled_threads)) if (isRecord(t) && typeof t.status === "string" && LIVE_T3_STATUSES.has(t.status)) liveThrs[tid] = t
    const pidRepo = new Map<string, string>()
    for (const [r, v] of Object.entries(reposCfg)) if (isRecord(v) && typeof v.projectId === "string") pidRepo.set(v.projectId, r)
    for (const rv of Object.values(jstate.runs)) if (rv.thread && liveThrs[rv.thread] && rv.repo) { if (rv.ticket !== null) liveTks.add(ticketKey(rv.repo, rv.ticket)); if (rv.pr !== null) livePrs.add(prKey(rv.repo, rv.pr)) }
    for (const t of Object.values(liveThrs)) {
      const repo = typeof t.projectId === "string" ? pidRepo.get(t.projectId) : undefined, title = String(t.title ?? "")
      if (!repo || !title) continue
      if (CLIMB_TITLE_RE.test(title)) for (const [k, p] of Object.entries(cur.open_prs)) if (k.startsWith(`${repo}#`) && !(isRecord(p) && Array.isArray(p.labels) && p.labels.includes(CLIMB_READY))) livePrs.add(k)
      for (const m of title.matchAll(/#(\d+)/g)) { const ref = `${repo}#${Number(m[1])}`; if (cur.open_prs[ref]) livePrs.add(ref); if (cur.open_issues[ref]) liveTks.add(ref) }
      const km = /^([A-Za-z][A-Za-z0-9]*-\d+)\b/.exec(title)
      if (km) for (const [ik, info] of Object.entries(cur.open_issues)) if (ik.startsWith(`${repo}#`) && isRecord(info) && String(info.title ?? "").startsWith(km[1]!)) liveTks.add(ik)
    }
    for (const [pk, p] of Object.entries(cur.open_prs)) if (isRecord(p)) {
      const r = pk.slice(0, pk.lastIndexOf("#"))
      for (const tn of Array.isArray(p.tickets) && p.tickets.length > 0 ? p.tickets : p.ticket !== null ? [p.ticket] : []) { const ti = asPosInt(tn); if (ti !== null) openPrTks.add(ticketKey(r, ti)) }
    }
  }

  const sessionRunners: Record<string, string> = {}
  for (const ev of stream.events) if (ev.thread && typeof ev.data.runner === "string" && ev.data.runner.trim()) sessionRunners[ev.thread] = ev.data.runner.trim()
  if (cur) for (const [tid, info] of Object.entries(cur.unsettled_threads)) if (isRecord(info) && typeof info.runner === "string" && info.runner.trim()) sessionRunners[tid] = info.runner.trim()

  const uiVisualForPr = (repo: string, pv: PRView): boolean => {
    const rcfg = reposCfg[repo]
    if (!isRecord(rcfg) || !rcfg.uiVisualGate || pv.ticket === null) return false
    return Boolean(jstate.tickets[ticketKey(repo, pv.ticket)]?.labels.some((l) => l.trim().toLowerCase() === "type:ui"))
  }

  const sliceForPr = buildPrIndex(stream.events)
  const emitHealth = !dryRun && (Boolean(opts.fetchCurrent) || Boolean(extra.emit_runner_health))
  const emitProps = !dryRun && (Boolean(opts.fetchCurrent) || Boolean(extra.run_props))
  const pendingTelemetry: Array<Rec> = []
  let placeEvents: ReadonlyArray<CoercedEvent | Rec> = stream.events
  if (emitHealth) {
    const m4Row = collectM4Health(effNow, opts.healthStateDir)
    let lastM4 = -1
    for (const ev of stream.events) if (ev.event === "runner_health" && (ev.data.runner ?? ev.actor) === "m4" && ev.ts > lastM4) lastM4 = ev.ts
    if (lastM4 < 0 || effNow - lastM4 >= 30) pendingTelemetry.push(m4Row)
    placeEvents = [...stream.events, m4Row]
  }

  const activePlaceWaits = new Map<string, number | null>()
  for (const ev of stream.events) {
    if (ev.event === "place_wait") activePlaceWaits.set(`${ev.repo ?? ""}|${ev.ticket ?? ""}|${ev.pr ?? ""}|${String(ev.data.reason ?? "")}`, asFinite(ev.data.deadline))
    else if (["placed", "launched", "activity_started", "ticket_started", "ticket_closed"].includes(ev.event)) {
      for (const k of Array.from(activePlaceWaits.keys())) {
        const [kr, kt, kp] = k.split("|")
        if (kr === (ev.repo ?? "") && ((ev.ticket !== null && kt === String(ev.ticket)) || (ev.pr !== null && kp === String(ev.pr)))) activePlaceWaits.delete(k)
      }
    }
  }

  const actions: Array<TickAction> = []
  const planWithPlacement = (req: launch.LaunchRequest, attRow: Rec | null, reqExtra: Rec, labelAction?: TickAction) => {
    if (req.tool === "t3_thread_send" || req.tool === "send") {
      const rName = req.thread_id ? (sessionRunners[req.thread_id] ?? "t3") : "t3"
      actions.push({ kind: "t3_send", target: String(req.thread_id), detail: `send ${req.attempt} -> thread ${req.thread_id}`, payload: { req, attempt_row: attRow, extra: reqExtra, runner: rName, placed: null } })
      if (labelAction) actions.push(labelAction)
      return
    }
    const pl = place.place(placeEvents, { repo: req.repo, kind: req.kind, workspace: req.workspace, task_type: req.task_type }, effRunnersCfg, { now: effNow })
    const enforcePlace = Object.values(pl.rejected).some((r) => r !== "missing_capability" && r !== "no_health") || pl.reason === "no_capable_runner" || Boolean(cfg.require_runner_health) || Boolean(extra.require_runner_health)
    if (place.isWaitPlacement(pl) && enforcePlace) {
      const wKey = `${req.repo ?? ""}|${req.ticket ?? ""}|${req.pr ?? ""}|${pl.reason}`, prevDl = activePlaceWaits.get(wKey)
      if (activePlaceWaits.has(wKey) && (prevDl === null || prevDl === undefined || prevDl > effNow)) return
      actions.push({ kind: "journal_event", target: req.attempt, detail: `place_wait ${req.attempt} (${pl.reason})`, payload: { event: { event: "place_wait", actor: "place", repo: req.repo, ticket: req.ticket, pr: req.pr, head: req.head, kind: req.kind, attempt: req.attempt, data: { reason: pl.reason, owner: "place", deadline: effNow + 300, required_capabilities: [...pl.required_capabilities], rejected: { ...pl.rejected } } } } })
      return
    }
    const preferredRunner = resolveRepoRunner(cfg, req.repo, req.kind)
    const targetRunner = pl.status === "placed" && pl.runner && pl.runner !== "m4" ? pl.runner : preferredRunner
    if (!runners[targetRunner]) {
      actions.push({
        kind: "journal_event",
        target: req.attempt,
        detail: `launch_failed ${req.attempt} (unknown_runner:${targetRunner})`,
        payload: {
          event: {
            event: "launch_failed",
            actor: "tick",
            repo: req.repo,
            ticket: req.ticket,
            pr: req.pr,
            head: req.head,
            kind: req.kind,
            attempt: req.attempt,
            data: { error: `unknown_runner:${targetRunner}`, request: req.attempt, runner: targetRunner }
          }
        }
      })
      return
    }
    const effRunner = targetRunner
    actions.push({ kind: "t3_launch", target: req.attempt, detail: `launch ${req.kind} ${req.attempt} on ${req.workspace} (${req.model_selection?.model ?? "default"})`, payload: { req, attempt_row: attRow, extra: reqExtra, runner: effRunner, placed: { runner: pl.runner ?? effRunner, reason: pl.status === "placed" ? pl.reason : "no_health_fallback", capabilities: [...pl.required_capabilities] } } })
    if (labelAction) actions.push(labelAction)
  }

  tiersRan.push("claims")
  const claimsState = claims.reduce(stream.events, { now: effNow })
  const expiredClaims = claims.releaseEvents(claimsState)
  tiersRan.push("route")
  const routeState = route.fold(stream.events, { models: effModels, now: effNow })

  tiersRan.push("launch")
  const baseLaunch: Rec = { events: stream.events, models: effModels, repos: reposCfg, now: effNow }
  for (const k of LAUNCH_EXTRA_KEYS) if (k in extra) baseLaunch[k] = extra[k]
  const tier3Plan = launch.plan(baseLaunch, opts.wants ?? [])
  const t3Atts = new Map<string, Rec>()
  for (const ev of tier3Plan.attempts) {
    if (ev.event === "attempt_ended" && (!cur || (typeof ev.thread === "string" && cur.unsettled_threads[ev.thread]))) {
      actions.push({ kind: "journal_event", target: String(ev.attempt ?? "attempt"), detail: `reconcile attempt_ended ${String(ev.attempt)}`, payload: { event: ev, extra_events: [{ event: "activity_ended", attempt: ev.attempt, kind: ev.kind, repo: ev.repo, ticket: ev.ticket, pr: ev.pr, head: ev.head, thread: ev.thread, data: { outcome: (isRecord(ev.data) ? ev.data.outcome : undefined) ?? "ended" } }] } })
    }
    if (ev.event === "attempt_started" && typeof ev.attempt === "string") t3Atts.set(ev.attempt, ev)
  }
  for (const req of tier3Plan.requests) planWithPlacement(req, t3Atts.get(req.attempt) ?? null, {})

  tiersRan.push("gate", "fix", "land")
  const prEntries = Object.entries(jstate.open_prs).sort(([a], [b]) => cmpStr(a, b))
  const prSlices = new Map<string, { readonly sub: Array<CoercedEvent>; readonly origIdxs: Array<number> }>()
  const gateDecs = new Map<string, gate.GateDecision>(), fixDecs = new Map<string, fix.FixDecision>()
  for (const [k, pv] of prEntries) {
    if (!pv.head) continue
    const sliced = sliceForPr(pv.repo, pv.pr)
    prSlices.set(k, sliced)
    const isUi = uiVisualForPr(pv.repo, pv)
    gateDecs.set(k, gate.decide(sliced.sub, pv.repo, pv.pr, pv.head, { base: pv.base, uiVisual: isUi }))
    fixDecs.set(k, fix.decide(sliced.sub, { repo: pv.repo, pr: pv.pr, head: pv.head, base: pv.base }, { uiVisual: isUi }))
  }

  const genWants: Array<Rec> = [], wantExtras: Record<string, Rec> = {}, startLabels: Record<string, TickAction> = {}
  const makeRetryAttId = (kind: "gate" | "fix", repo: string, prNum: number, head: string) => {
    const info = ids.inspectAttempts(stream.events, kind, repo, prNum, { head })
    const retry = info.next_attempt > 1 && ((info.latest_outcome && RETRYABLE_SET.has(info.latest_outcome)) || stream.events.some((e) => e.thread !== null && e.attempt === info.latest_id))
    return retry ? ids.formatActivityId(kind, repo, prNum, { head, attempt: info.next_attempt }) : `${kind}:${repo}#${prNum}:${head}`
  }

  const liveGh = Boolean(opts.fetchCurrent || opts.gh !== undefined)
  let moMergedThisTick = false
  for (const [k, pv] of prEntries) {
    if (!pv.head) continue
    const sliced = prSlices.get(k)!, gd = gateDecs.get(k)!, fd = fixDecs.get(k)!, isUi = uiVisualForPr(pv.repo, pv)
    const gateTamperedOnHead = sliced.sub.some((e) => e.event === "gate_tampered" && e.head === pv.head)
    const ld = gateTamperedOnHead
      ? { action: "wait" as const, reason: "gate_tampered", head: pv.head, ticket: pv.ticket, unknown: [] }
      : land.decide(sliced.sub, pv.repo, pv.pr, { head: pv.head, base: pv.base, uiVisual: isUi })
    const hasGateJobEnded = sliced.sub.some((e) =>
      e.event === "job_ended" &&
      (e.head === pv.head || (e.head === null && typeof e.attempt === "string" && e.attempt.startsWith(`gate:${pv.repo}#${pv.pr}:${pv.head}`))) &&
      (e.kind === "gate" || (typeof e.attempt === "string" && e.attempt.startsWith("gate:")))
    )
    const hasGateVerdict = gd.verdict === "PASS" || gd.verdict === "FAIL" || gd.verdict === "SPLIT" || hasGateJobEnded
    let queuedBeforeSnap: PrSnapshot | null = null
    let latestGateAttempt: string | undefined
    for (const e of sliced.sub) {
      if (e.event === "gate_queued" && e.head === pv.head) {
        if (typeof e.attempt === "string" && e.attempt) latestGateAttempt = e.attempt
        if (isRecord(e.data.before_snapshot)) queuedBeforeSnap = e.data.before_snapshot as unknown as PrSnapshot
      }
    }
    const explicitSnap = isRecord(extra.gate_snapshots) && isRecord(extra.gate_snapshots[k]) ? (extra.gate_snapshots[k] as Rec) : null
    if (explicitSnap || (hasGateVerdict && (liveGh || queuedBeforeSnap !== null))) {
      const before = (explicitSnap && isRecord(explicitSnap.before) ? (explicitSnap.before as unknown as PrSnapshot) : null) ?? queuedBeforeSnap
      const after = (explicitSnap && isRecord(explicitSnap.after) ? (explicitSnap.after as unknown as PrSnapshot) : null) ?? (liveGh ? await capturePrSnapshot(pv.repo, pv.pr, gh) : null)
      if (!before || !after) {
        if (!gateTamperedOnHead) {
          actions.push({
            kind: "journal_event",
            target: k,
            detail: `gate_tampered ${k} (${!before ? "missing_before_snapshot" : "missing_after_snapshot"})`,
            payload: {
              event: {
                event: "gate_tampered",
                actor: "tamper",
                repo: pv.repo,
                pr: pv.pr,
                head: pv.head,
                ticket: pv.ticket,
                kind: "gate",
                data: {
                  reasons: [!before ? "missing_before_snapshot" : "missing_after_snapshot"],
                  verdict_void: true,
                  re_gate: true
                }
              }
            }
          })
        }
        continue
      }
      const tamperRes = checkGateTamper(before, after, {
        gateAttempt: (explicitSnap && typeof explicitSnap.gateAttempt === "string" ? explicitSnap.gateAttempt : undefined) ?? latestGateAttempt,
        ticket: pv.ticket,
        now: effNow
      })
      if (tamperRes.tampered) {
        if (!gateTamperedOnHead) {
          for (const tev of tamperRes.events) {
            actions.push({ kind: "journal_event", target: k, detail: `gate_tampered ${k} (${tamperRes.reasons.join(",")})`, payload: { event: tev } })
          }
        }
        continue
      }
    }
    if (ld.action === "wait" && ld.reason === "merge_in_flight" && pv.merge_intent) {
      const retryOk = gd.verdict === "PASS" || (gd.verdict === "FAIL" && pv.repo === "shyamsivakumar/mac-ops" && (ld.ticket ?? pv.ticket) !== null)
      actions.push({ kind: "gh_reconcile_merge", target: k, detail: `reconcile merge_intent ${k} at ${pv.head.slice(0, 8)}`, payload: { repo: pv.repo, pr: pv.pr, head: pv.head, ticket: ld.ticket ?? pv.ticket, base: pv.base ?? "main", retry_eligible: retryOk } })
      continue
    }
    if (ld.action === "merge" && ld.head) {
      if (pv.repo === "shyamsivakumar/mac-ops") { if (moMergedThisTick) continue; moMergedThisTick = true }
      actions.push({ kind: "gh_merge", target: k, detail: `merge ${k} at ${ld.head.slice(0, 8)} (${ld.reason})`, payload: { repo: pv.repo, pr: pv.pr, head: ld.head, ticket: ld.ticket ?? pv.ticket, base: pv.base ?? "main", reason: ld.reason } })
    } else if (fd.action === "send-fix" && fd.head && fd.brief && !livePrs.has(k)) {
      const rd = route.pick(routeState, { kind: "fix", now: effNow }), attId = makeRetryAttId("fix", pv.repo, pv.pr, fd.head)
      genWants.push({ kind: "fix", taskType: "fix", repo: pv.repo, pr: pv.pr, head: fd.head, base: pv.base ?? "main", clientRequestId: attId, title: `Fix ${pv.repo}#${pv.pr}`, brief: fd.brief, priority: 2, ...(!rd.fallback && rd.entry_id ? { preferred: rd.entry_id } : {}) })
      wantExtras[attId] = { fix_reason: fd.reason, base: pv.base ?? "main", branch: cur && isRecord(cur.open_prs[k]) ? sOpt(cur.open_prs[k]!.branch) : null }
    } else if (ld.action === "hold" && ld.head && pv.held_reason !== ld.reason) {
      actions.push({ kind: "journal_event", target: k, detail: `hold ${k} (${ld.reason})`, payload: { event: { event: "merge_held", repo: pv.repo, pr: pv.pr, head: ld.head, ticket: ld.ticket ?? pv.ticket, data: { reason: ld.reason } } } })
    } else if (gd.verdict === "none" && !pv.held_reason && !livePrs.has(k)) {
      const { refusedIdents, failedAttempts } = gateRetryState(sliced.sub, pv.repo, pv.pr, pv.head, effModels)
      const rd = route.pick(routeState, { kind: "gate", now: effNow, ...(refusedIdents.length > 0 ? { refused: refusedIdents } : {}) })
      if (failedAttempts >= 6 || (rd.fallback && Boolean(rd.why.refused_retry))) {
        actions.push({ kind: "journal_event", target: k, detail: `hold ${k} (gate_retry_cap)`, payload: { event: { event: "merge_held", repo: pv.repo, pr: pv.pr, head: pv.head, ticket: ld.ticket ?? pv.ticket, data: { reason: "gate_retry_cap", failed_attempts: failedAttempts } } } })
        if (!sliced.sub.some((e) => e.event === "fix_ticket_opened" && e.data.signature === "gate_retry_cap" && e.head === pv.head)) {
          actions.push({ kind: "journal_event", target: k, detail: `fix_ticket_opened ${k} (gate_retry_cap)`, payload: { event: { event: "fix_ticket_opened", actor: "tick", repo: pv.repo, pr: pv.pr, head: pv.head, ticket: ld.ticket ?? pv.ticket, data: { property: "L1", subject: `${pv.repo}#${pv.pr}@${pv.head}`, signature: "gate_retry_cap", failed_attempts: failedAttempts } } } })
        }
        continue
      }
      const attId = makeRetryAttId("gate", pv.repo, pv.pr, pv.head)
      const uiNote = isUi ? ` Verify UI screenshots via coord ui-evidence verify --dir evidence/<KEY>/ui --head ${pv.head} and end with UI_VISUAL: PASS ${pv.head}.` : ""
      genWants.push({ kind: "gate", taskType: "review", repo: pv.repo, pr: pv.pr, head: pv.head, base: pv.base ?? "main", clientRequestId: attId, title: `Gate ${pv.repo}#${pv.pr}`, brief: `Gate review ${pv.repo}#${pv.pr} head ${pv.head} against ${pv.base ?? "main"}.${uiNote}`, priority: 3, ...(!rd.fallback && rd.entry_id ? { preferred: rd.entry_id } : {}) })
      wantExtras[attId] = { base: pv.base ?? "main", branch: cur && isRecord(cur.open_prs[k]) ? sOpt(cur.open_prs[k]!.branch) : null, ui_visual: isUi }
    }
    if (fd.action === "give-up" && fd.head && ld.action !== "merge") {
      if (fd.reason === "round_cap" && !pv.round_cap) {
        actions.push({ kind: "gh_comment", target: k, detail: `comment round_cap on ${k}`, payload: { repo: pv.repo, pr: pv.pr, action_id: `round_cap:${k}:${fd.head}`, body: `Gate round cap reached on ${fd.head.slice(0, 8)} (${fd.rounds} rounds). Stopping automatic fixes.`, events: [{ event: "round_cap", repo: pv.repo, pr: pv.pr, head: fd.head, ticket: pv.ticket, data: { reviews: fd.rounds } }] } })
      } else if (fd.reason === "fix_idle_exhausted" && !sliced.sub.some((e) => e.event === "fix_idle" && e.head === fd.head)) {
        actions.push({ kind: "gh_comment", target: k, detail: `comment fix_idle on ${k}`, payload: { repo: pv.repo, pr: pv.pr, action_id: `fix_idle:${k}:${fd.head}`, body: `Fixer stopped on ${fd.head.slice(0, 8)}: fix_idle_exhausted.`, events: [{ event: "fix_idle", repo: pv.repo, pr: pv.pr, head: fd.head, ticket: pv.ticket, data: { reason: "fix_idle_exhausted" } }] } })
      } else if (fd.reason === "repo_access_blocked" && pv.held_reason !== "repo_access_blocked") {
        actions.push({ kind: "gh_comment", target: k, detail: `comment repo_access_blocked on ${k}`, payload: { repo: pv.repo, pr: pv.pr, action_id: `repo_access:${k}:${fd.head}`, body: `Fixer blocked on ${fd.head.slice(0, 8)}: repository access error.`, events: [{ event: "merge_held", repo: pv.repo, pr: pv.pr, head: fd.head, ticket: pv.ticket, data: { reason: "repo_access_blocked" } }] } })
      }
    }
  }

  for (const [, pv] of Object.entries(jstate.merged_prs).sort(([a], [b]) => cmpStr(a, b))) {
    if (pv.partial || pv.ticket === null) continue
    const tkKey = ticketKey(pv.repo, pv.ticket), tv = jstate.tickets[tkKey]
    if (tv && (tv.stage === "closed" || tv.stage === "abandoned")) continue
    if (cur && (!cur.open_issues[tkKey] || openPrTks.has(tkKey) || liveTks.has(tkKey) || rawClosedTks.has(tkKey) || (pv.merged_ts !== null && stream.events.some((e) => e.repo === pv.repo && e.ticket === pv.ticket && (e.event === "ticket_started" || e.event === "ticket_opened") && e.ts > pv.merged_ts!)))) continue
    const ld = land.decide(sliceForPr(pv.repo, pv.pr).sub, pv.repo, pv.pr, { head: pv.head, base: pv.base })
    if (ld.action === "close" && ld.ticket !== null) {
      actions.push({ kind: "gh_close", target: `${pv.repo}#${ld.ticket}`, detail: `close ${pv.repo}#${ld.ticket} via merged PR #${pv.pr} (${ld.reason})`, payload: { repo: pv.repo, ticket: ld.ticket, pr: pv.pr, head: ld.head ?? pv.head, reason: ld.reason, comment: `Closed after PR #${pv.pr} merged (${ld.reason}).` } })
    }
  }

  tiersRan.push("reap")
  const reapKw: Rec = { events: stream.events }
  for (const k of REAP_EXTRA_KEYS) if (k in extra) reapKw[k] = extra[k]
  if (cur) {
    const actMap: Record<string, Rec> = {}
    for (const [tid, t] of Object.entries(cur.unsettled_threads)) if (isRecord(t)) { const ua = asFinite(t.updatedAt); actMap[tid] = { title: String(t.title ?? ""), ...(ua !== null ? { last_activity_ts: ua } : {}) } }
    if (isRecord(extra.activity)) Object.assign(actMap, extra.activity)
    reapKw.activity = actMap
    reapKw.open_prs = new Set([...(Array.isArray(reapKw.open_prs) ? reapKw.open_prs : []), ...openPrTks])
  }
  const reapPlan = reap.dead(reapKw, effNow)
  const reapEvs = new Map<string, Rec>(), reapCEvs = new Map<string, Rec>()
  for (const ev of reapPlan.events) {
    if (ev.event === "run_reaped" && isRecord(ev.data) && typeof ev.data.run_id === "string") reapEvs.set(ev.data.run_id, ev)
    if (ev.event === "claim_released" && isRecord(ev.data) && typeof ev.data.claim_id === "string") reapCEvs.set(ev.data.claim_id, ev)
  }
  const settledThrs = new Set<string>()
  const canPark = (repo: string | null, ticket: number | null, label: string): boolean => {
    if (!repo || ticket === null) return false
    if (!cur) return true
    const tkKey = ticketKey(repo, ticket), info = cur.open_issues[tkKey]
    if (!isRecord(info) || liveTks.has(tkKey) || openPrTks.has(tkKey)) return false
    const lbls = new Set(Array.isArray(info.labels) ? (info.labels as Array<string>) : [])
    return !lbls.has(label) && !lbls.has("stage:started")
  }
  for (const dr of reapPlan.runs) {
    if (cur && (!dr.thread || !cur.unsettled_threads[dr.thread])) continue
    const rev = reapEvs.get(dr.run_id)
    const actEnd = rev && dr.run_id ? { event: "activity_ended", attempt: dr.run_id, repo: dr.repo, ticket: dr.ticket, pr: dr.pr, thread: dr.thread, data: { outcome: dr.reason.includes("timeout") ? "timed_out" : "reaped", reason: dr.reason } } : null
    const hasThr = Boolean(dr.thread && validSessionId(dr.thread) && ["settle", "release", "park"].includes(dr.action))
    if (hasThr && dr.thread && !settledThrs.has(dr.thread)) {
      settledThrs.add(dr.thread)
      actions.push({ kind: "t3_settle", target: dr.thread, detail: `settle dead run ${dr.run_id} (${dr.category}:${dr.reason})`, payload: { thread: dr.thread, run_id: dr.run_id, runner: sessionRunners[dr.thread] ?? "t3", events: [rev, actEnd].filter(Boolean) } })
    } else if (!hasThr && rev) {
      actions.push({ kind: "journal_event", target: dr.run_id, detail: `reap ${dr.run_id} (${dr.category}:${dr.reason})`, payload: { event: rev, ...(actEnd ? { extra_events: [actEnd] } : {}) } })
    }
    if (dr.action === "park" && canPark(dr.repo, dr.ticket, start.PARK_LABEL)) {
      actions.push({ kind: "gh_label", target: `${dr.repo}#${dr.ticket}`, detail: `label ${dr.repo}#${dr.ticket} ${start.PARK_LABEL} (${dr.reason})`, payload: { repo: dr.repo, ticket: dr.ticket, label: start.PARK_LABEL, ...(hasThr ? { require_key: dr.run_id } : {}) } })
    }
  }
  const seenCids = new Set<string>(), activeCids = cur ? new Set(Object.values(jstate.claims).map((c) => c.claim_id)) : null
  for (const cev of expiredClaims) {
    const d = isRecord(cev.data) ? cev.data : {}, cid = String(d.claim_id ?? "")
    if (cid && !seenCids.has(cid)) { seenCids.add(cid); actions.push({ kind: "claim_release", target: `claim:${cid}`, detail: `release claim ${cid} (${String(d.reason ?? "")})`, payload: { claim_id: cid, event: cev } }) }
  }
  for (const cl of reapPlan.claims) {
    if (!seenCids.has(cl.claim_id) && (!activeCids || activeCids.has(cl.claim_id))) {
      seenCids.add(cl.claim_id)
      const cev = reapCEvs.get(cl.claim_id) ?? ({ event: "claim_released", repo: cl.repo, ticket: cl.ticket, pr: cl.pr, thread: cl.thread, data: { claim_id: cl.claim_id, owner: cl.owner, reason: cl.reason } } as Rec)
      actions.push({ kind: "claim_release", target: `claim:${cl.claim_id}`, detail: `release claim ${cl.claim_id} (${cl.reason})`, payload: { claim_id: cl.claim_id, event: cev } })
    }
  }

  tiersRan.push("start")
  const startKw: Rec = { events: stream.events, now: effNow, config: cfg }
  for (const k of START_EXTRA_KEYS) if (k in extra) startKw[k] = extra[k]
  if (cur) {
    const tkPulls = new Map<string, Array<Rec>>()
    for (const [pk, p] of Object.entries(cur.open_prs)) if (isRecord(p)) {
      const r = pk.slice(0, pk.lastIndexOf("#")), n = Number(pk.slice(pk.lastIndexOf("#") + 1))
      for (const tn of Array.isArray(p.tickets) && p.tickets.length > 0 ? p.tickets : p.ticket !== null ? [p.ticket] : []) {
        const ti = asPosInt(tn)
        if (ti !== null) { const tk = ticketKey(r, ti), arr = tkPulls.get(tk) ?? []; arr.push({ repo: r, number: n, ...p, ticket: ti }); tkPulls.set(tk, arr) }
      }
    }
    if (!("tickets" in startKw)) startKw.tickets = Object.entries(cur.open_issues).sort(([a], [b]) => cmpStr(a, b))
      .filter(([, i]) => isRecord(i) && Array.isArray(i.labels) && i.labels.includes("stage:todo") && !i.labels.includes("stage:started") && !i.labels.includes("stage:backlog"))
      .map(([ik, i]) => ({ repo: ik.slice(0, ik.lastIndexOf("#")), number: Number(ik.slice(ik.lastIndexOf("#") + 1)), ...i, ...(tkPulls.get(ik) ? { pulls: tkPulls.get(ik) } : {}) }))
    if (!("open_prs" in startKw)) startKw.open_prs = Object.entries(cur.open_prs).map(([pk, p]) => ({ repo: pk.slice(0, pk.lastIndexOf("#")), number: Number(pk.slice(pk.lastIndexOf("#") + 1)), ...p }))
    if (!("ref_states" in startKw) && (opts.fetchCurrent || opts.gh !== undefined) && Array.isArray(startKw.tickets)) {
      const refTargets = unresolvedTextBlockerRefs(startKw.tickets, cur, stream, reposCfg)
      if (refTargets.length > 0) {
        const refStates = await readRefStates(refTargets, gh)
        if (Object.keys(refStates).length > 0) startKw.ref_states = refStates
      }
    }
    if (!("load" in startKw || "load1" in startKw || "load5" in startKw)) {
      const la = opts.loadavg ?? cur.loadavg ?? (os.loadavg().slice(0, 2) as [number, number])
      startKw.load1 = la[0]; startKw.load5 = la[1]
    }
    if (!("live_builders" in startKw)) startKw.live_builders = Object.keys(liveThrs).length
    const maxLive = asPosInt(cfg.maxLiveThreads)
    if (maxLive !== null) { if (!("used_slots" in startKw)) startKw.used_slots = Object.keys(liveThrs).length; if (!("slot_cap" in startKw)) startKw.slot_cap = maxLive }
  }
  const startRes = start.ready(startKw), relScopes = new Map<string, Array<string>>(), claimReqs: Array<claims.Request> = []
  for (const c of startRes.start) {
    const rel = c.scope.filter((p) => !p.startsWith("/") && !p.split("/").includes(".."))
    relScopes.set(ticketKey(c.repo, c.ticket), rel)
    if (rel.length > 0) claimReqs.push({ repo: c.repo, ticket: c.ticket, files: rel, owner: `ticket:${c.repo}#${c.ticket}:a${c.attempt}`, requested_at: effNow, task_type: c.ticket_type })
  }
  const admitted = new Set((claimReqs.length > 0 ? claims.admit(claimsState, claimReqs, { now: effNow }).admitted : []).map((r) => ticketKey(r.repo.toLowerCase(), r.ticket)))
  for (const cand of startRes.start) {
    const tk = ticketKey(cand.repo, cand.ticket), cscope = relScopes.get(tk) ?? []
    if (liveTks.has(tk) || (cand.scope.length > 0 && cscope.length === 0) || (cscope.length > 0 && !admitted.has(ticketKey(cand.repo.toLowerCase(), cand.ticket)))) continue
    const rd = route.pick(routeState, { kind: "build", task_type: cand.ticket_type ?? "standard", now: effNow }), attId = `ticket:${cand.repo}#${cand.ticket}:a${cand.attempt}`
    genWants.push({ kind: "build", taskType: cand.ticket_type ?? "standard", repo: cand.repo, ticket: cand.ticket, attempt_num: cand.attempt, clientRequestId: attId, title: `${cand.key ?? `#${cand.ticket}`} build`, brief: `Build ${cand.repo}#${cand.ticket} (attempt ${cand.attempt}).`, priority: 1, ...(!rd.fallback && rd.entry_id ? { preferred: rd.entry_id } : {}), ...(cand.stack_ref ? { workspaceStrategy: { type: "worktree", baseRef: cand.stack_ref, startFromOrigin: true } } : {}) })
    wantExtras[attId] = { scope: cscope, attempt_num: cand.attempt, lease_seconds: claims.leaseSeconds(claimsState, cand.ticket_type), base: cand.stack_ref ? cand.stack_ref.replace(/^origin\//, "") : "main" }
    const issLbls = cur && isRecord(cur.open_issues[tk]) && Array.isArray(cur.open_issues[tk]!.labels) ? (cur.open_issues[tk]!.labels as Array<string>) : []
    if (!cur || !issLbls.includes("stage:started")) startLabels[attId] = { kind: "gh_label", target: tk, detail: `label ${tk} stage:started`, payload: { repo: cand.repo, ticket: cand.ticket, label: "stage:started", remove_label: "stage:todo", require_key: attId } }
  }
  for (const park of startRes.parked) {
    if (!canPark(park.repo, park.ticket, park.label)) continue
    const tk = ticketKey(park.repo, park.ticket), pkey = `park-label:${tk}`
    actions.push({ kind: "gh_label", target: tk, detail: `park ${tk} (${park.label})`, payload: { repo: park.repo, ticket: park.ticket, label: park.label, provides_key: pkey } })
    actions.push({ kind: "gh_comment", target: tk, detail: `comment parked on ${tk}`, payload: { repo: park.repo, ticket: park.ticket, body: park.comment, action_id: `park:${tk}`, require_key: pkey, events: [{ event: "start_refused", repo: park.repo, ticket: park.ticket, data: { reason: park.reason, category: "parked", consecutive: park.consecutive, parked: true, label: park.label } }] } })
  }
  const parkedSet = new Set(startRes.parked.map((p) => ticketKey(p.repo, p.ticket)))
  for (const sev of startRes.events) if (sev.event === "start_refused" && !parkedSet.has(`${String(sev.repo)}#${String(sev.ticket)}`)) {
    actions.push({ kind: "journal_event", target: `${String(sev.repo)}#${String(sev.ticket)}`, detail: `start_refused ${String(sev.repo)}#${String(sev.ticket)} (${String((isRecord(sev.data) ? sev.data.reason : undefined) ?? "")})`, payload: { event: sev } })
  }
  if (genWants.length > 0) {
    const genPlan = launch.plan({ ...baseLaunch, events: [...stream.events, ...tier3Plan.attempts] }, genWants)
    const genAtts = new Map<string, Rec>()
    for (const ev of genPlan.attempts) if (ev.event === "attempt_started" && typeof ev.attempt === "string") genAtts.set(ev.attempt, ev)
    for (const req of genPlan.requests) planWithPlacement(req, genAtts.get(req.attempt) ?? null, wantExtras[req.attempt] ?? {}, startLabels[req.attempt])
  }

  const decPath = path.resolve(opts.decisionsPath ?? DEFAULT_DECISIONS_PATH)
  const ownPath = path.resolve(opts.ownerBoardPath ?? path.join(path.dirname(decPath), "mac-ops-owner.json"))
  const syncBoardFn: BoardSyncFn = opts.syncBoard ?? ((b, cards, withdrawals) => syncBoardFile(b === "owner" ? ownPath : decPath, cards.map((c) => ({ id: c.id, legacy_ids: c.legacy_ids, toBoard: ask.toBoardDict(c) })), withdrawals, effNow))
  const results: Array<TickActionResult> = [], appended: Array<Rec> = [], previewEvents: Array<Rec> = [...stream.events] as unknown as Array<Rec>
  const failedKeys = new Set<string>(), inTickProv = new Map<string, number>()

  const recordBatch = async (rows: ReadonlyArray<Rec>) => {
    if (rows.length === 0) return
    const dicts = rows.map((r) => normRow(r, effNow))
    if (opts.appendBatch) await opts.appendBatch(dicts); else await appendJournalRows(opts.jbase, dicts)
    appended.push(...dicts); previewEvents.push(...dicts)
  }
  const provDemand = (prov: string, extraDem = 0) =>
    Math.max(1, Object.entries(routeState.active_counts).filter(([ak]) => ak.startsWith(`${prov}:`)).reduce((acc, [, v]) => acc + v, 0) + (inTickProv.get(prov) ?? 0) + extraDem)

  const executeOne = async (action: TickAction): Promise<TickActionResult> => {
    if (dryRun) return { action, ok: true, output: "dry-run", events: [], skipped: true }
    const p = action.payload
    if (typeof p.require_key === "string" && failedKeys.has(p.require_key)) {
      if (typeof p.provides_key === "string") failedKeys.add(p.provides_key)
      return { action, ok: false, output: `skipped: dependency ${p.require_key} failed`, events: [], skipped: true }
    }
    if (action.kind === "journal_event" || action.kind === "claim_release") {
      const row = normRow(p.event as Rec, effNow)
      const batch = [row, ...(Array.isArray(p.extra_events) ? (p.extra_events as Array<Rec>).map((e) => normRow(e, effNow)) : [])]
      await recordBatch(batch)
      return { action, ok: true, output: action.kind === "journal_event" ? String(row.event) : `released ${String(p.claim_id ?? "")}`, events: batch, skipped: false }
    }
    if (action.kind === "gh_merge" || action.kind === "gh_reconcile_merge") {
      const repo = validRepo(p.repo), pr = asPosInt(p.pr), head = validHead(p.head), ticket = asPosInt(p.ticket), base = String(p.base ?? "main")
      if (!repo || pr === null || !head || base.startsWith("-")) return { action, ok: false, output: "invalid merge target", events: [], skipped: false }
      const prior: Array<Rec> = []
      const tryMerge = async () => {
        const [rc, out] = await gh(["pr", "merge", String(pr), "-R", repo, "--squash", "--match-head-commit", head])
        if (rc === 0) return null
        const held = normRow({ event: "merge_held", repo, pr, head, ticket, data: { reason: `merge_failed: ${out.slice(0, 160) || `exit ${rc}`}` } }, effNow)
        await recordBatch([held])
        return { out, held }
      }
      if (action.kind === "gh_merge") {
        const intent = normRow({ event: "merge_intent", repo, pr, head, ticket, data: { base, reason: p.reason } }, effNow)
        prior.push(intent); await recordBatch([intent])
        const err = await tryMerge()
        if (err) return { action, ok: false, output: err.out, events: [intent, err.held], skipped: false }
      }
      const [vrc, vout] = await gh(["pr", "view", String(pr), "-R", repo, "--json", "state,mergedAt,baseRefName,headRefOid"])
      if (vrc !== 0) return { action, ok: false, output: `merge state unverified: ${vout}`, events: prior, skipped: false }
      let view: Rec
      try { view = JSON.parse(vout) as Rec } catch { return { action, ok: false, output: "malformed gh pr view output", events: prior, skipped: false } }
      const stateS = String(view.state ?? "").toUpperCase(), actualHead = validHead(view.headRefOid), landedBase = sOpt(view.baseRefName)
      if (stateS === "MERGED" || Boolean(view.mergedAt)) {
        if (!actualHead || !landedBase) return { action, ok: false, output: "merge state unverified: missing baseRefName or headRefOid", events: prior, skipped: false }
        const mergedEv = recordMerge(jstate, repo, pr, actualHead, { ticket, base, landedBase, actor: "tick", ts: effNow })
        const batch: Array<Rec> = mergedEv ? [normRow(mergedEv as unknown as Rec, effNow)] : []
        if (landedBase !== base) batch.push(normRow({ event: "merge_held", repo, pr, head: actualHead, ticket, data: { reason: `base_moved:${landedBase}` } }, effNow))
        await recordBatch(batch)
        return { action, ok: landedBase === base, output: `merged into ${landedBase}`, events: [...prior, ...batch], skipped: false }
      }
      if (stateS === "CLOSED") {
        const ev = normRow({ event: "pr_closed", repo, pr, head: actualHead ?? head, ticket, data: {} }, effNow)
        await recordBatch([ev]); return { action, ok: false, output: "pr closed without merge", events: [...prior, ev], skipped: false }
      }
      if (action.kind === "gh_reconcile_merge") {
        if (actualHead && actualHead !== head) {
          const ev = normRow({ event: "merge_held", repo, pr, head, ticket, data: { reason: "head_moved" } }, effNow)
          await recordBatch([ev]); return { action, ok: true, output: `head moved to ${actualHead.slice(0, 8)}`, events: [ev], skipped: false }
        }
        if (landedBase && landedBase !== base) {
          const ev = normRow({ event: "merge_held", repo, pr, head, ticket, data: { reason: `base_moved:${landedBase}` } }, effNow)
          await recordBatch([ev]); return { action, ok: true, output: `base moved to ${landedBase}`, events: [ev], skipped: false }
        }
        if (p.retry_eligible && stateS === "OPEN" && actualHead && landedBase) {
          const err = await tryMerge()
          if (err) return { action, ok: false, output: err.out, events: [err.held], skipped: false }
        }
      }
      return { action, ok: true, output: `merge pending (state=${stateS || "OPEN"})`, events: prior, skipped: false }
    }
    if (action.kind === "gh_close") {
      const repo = validRepo(p.repo), ticket = asPosInt(p.ticket), pr = asPosInt(p.pr), head = validHead(p.head)
      if (!repo || ticket === null) return { action, ok: false, output: "invalid close target", events: [], skipped: false }
      const [rc, out] = await gh(["issue", "close", String(ticket), "-R", repo, "--comment", String(p.comment ?? `Closed after PR #${String(pr)} merged.`)])
      const ev = normRow(rc === 0 ? { event: "ticket_closed", repo, ticket, pr, head, data: { reason: p.reason } } : out.toLowerCase().includes("already closed") ? { event: "issue_already_closed", repo, ticket, pr, head, data: {} } : { event: "close_failed", repo, ticket, pr, head, data: { check: "gh_close", error: out.slice(0, 200) || `exit ${rc}` } }, effNow)
      await recordBatch([ev])
      return { action, ok: rc === 0 || out.toLowerCase().includes("already closed"), output: out, events: [ev], skipped: false }
    }
    if (action.kind === "gh_label") {
      const repo = validRepo(p.repo), ticket = asPosInt(p.ticket), label = validLabel(p.label), rem = validLabel(p.remove_label)
      if (!repo || ticket === null || !label) { if (typeof p.provides_key === "string") failedKeys.add(p.provides_key); return { action, ok: false, output: "invalid label target", events: [], skipped: false } }
      const [rc, out] = await gh(["issue", "edit", String(ticket), "-R", repo, "--add-label", label, ...(rem ? ["--remove-label", rem] : [])])
      if (rc !== 0 && typeof p.provides_key === "string") failedKeys.add(p.provides_key)
      const evs = rc === 0 && Array.isArray(p.events) ? (p.events as Array<Rec>).map((e) => normRow(e, effNow)) : []
      await recordBatch(evs); return { action, ok: rc === 0, output: out, events: evs, skipped: false }
    }
    if (action.kind === "gh_comment") {
      const repo = validRepo(p.repo), body = String(p.body ?? ""), pr = asPosInt(p.pr), ticket = asPosInt(p.ticket)
      if (!repo || !body || (pr === null && ticket === null)) return { action, ok: false, output: "invalid comment target", events: [], skipped: false }
      const marker = typeof p.action_id === "string" && p.action_id ? `\n<!-- v2-tick:${p.action_id} -->` : ""
      const [rc, out] = await gh([pr !== null ? "pr" : "issue", "comment", String(pr ?? ticket), "-R", repo, "--body", body + marker])
      const evs = rc === 0 && Array.isArray(p.events) ? (p.events as Array<Rec>).map((e) => normRow(e, effNow)) : []
      await recordBatch(evs); return { action, ok: rc === 0, output: out, events: evs, skipped: false }
    }
    if (action.kind === "t3_settle") {
      const tid = validSessionId(p.thread)
      if (!tid) { if (typeof p.run_id === "string") failedKeys.add(p.run_id); return { action, ok: false, output: "invalid thread id", events: [], skipped: false } }
      const adapter = runners[String(p.runner ?? "t3")] ?? defaultT3
      try { const st = await adapter.status(tid); if (st.isLive) return { action, ok: true, output: `skipped: thread is live (${st.status})`, events: [], skipped: true } } catch {}
      try {
        const out = await adapter.stop(tid)
        const evs = Array.isArray(p.events) ? (p.events as Array<Rec>).map((e) => normRow(e, effNow)) : []
        await recordBatch(evs); return { action, ok: true, output: out || "stopped", events: evs, skipped: false }
      } catch (err) {
        if (typeof p.run_id === "string") failedKeys.add(p.run_id)
        return { action, ok: false, output: err instanceof Error ? err.message : String(err), events: [], skipped: false }
      }
    }
    if (action.kind === "t3_launch" || action.kind === "t3_send") {
      const req = p.req as launch.LaunchRequest, rExtra = isRecord(p.extra) ? p.extra : {}, attRow = isRecord(p.attempt_row) ? p.attempt_row : null
      const rName = String(p.runner ?? "t3"), adapter = runners[rName], sel = req.model_selection, mod = sel?.model ?? null, prov = sel?.instanceId ?? null
      let tidOut: string | null = null, errOut = "", errCode: string | null = null
      if (!adapter) {
        errOut = `unknown_runner:${rName}`
        errCode = "unknown_runner"
      } else {
        try {
          if (action.kind === "t3_send") {
            const tid = validSessionId(req.thread_id)
            if (!tid) { failedKeys.add(req.attempt); return { action, ok: false, output: "invalid thread id", events: [], skipped: false } }
            await adapter.send(tid, req.brief, req.attempt); tidOut = tid
          } else {
            const repoCfg = req.repo && isRecord(reposCfg[req.repo]) ? (reposCfg[req.repo] as Rec) : null
            const repoCheckout = repoCfg ? sOpt(repoCfg.checkout) : null
            tidOut = await adapter.start({
              attempt: req.attempt,
              title: req.title,
              brief: req.brief,
              runtimeMode: req.runtime_mode,
              projectId: req.project_id,
              modelSelection: sel ? (sel as unknown as Rec) : null,
              workspaceStrategy: req.workspace_strategy,
              kind: req.kind,
              repo: req.repo,
              ticket: req.ticket,
              pr: req.pr,
              head: req.head,
              cwd: sOpt(rExtra.cwd),
              base: sOpt(rExtra.base),
              branch: sOpt(rExtra.branch),
              checkout: repoCheckout,
              allowedPaths: Array.isArray(rExtra.scope) ? (rExtra.scope as Array<string>) : null,
              uiVisual: Boolean(rExtra.ui_visual)
            })
          }
        } catch (err) {
          errOut = err instanceof Error ? err.message : String(err)
          errCode = errOut.includes("missing_thread_id_in_launch_response") ? "missing_thread_id_in_launch_response" : "adapter_error"
        }
      }
      const evs: Array<Rec> = [], baseFields = { attempt: req.attempt, kind: req.kind, repo: req.repo, ticket: req.ticket, pr: req.pr, head: req.head }
      if (!errCode && tidOut) {
        sessionRunners[tidOut] = rName
        const placed = isRecord(p.placed) ? p.placed : null, placedHost = placed ? String(placed.runner ?? rName) : null
        const hostField = placedHost ? { host: placedHost } : {}
        if (action.kind === "t3_launch") {
          if (placed) evs.push(normRow({ event: "placed", ...baseFields, arm: placedHost ?? rName, data: { runner: placedHost ?? rName, adapter: rName, reason: placed.reason ?? "ok", capabilities: placed.capabilities ?? [] } }, effNow))
          evs.push(normRow({ event: "activity_scheduled", ...baseFields, model: mod, data: { runner: rName, ...hostField, workspace: req.workspace } }, effNow))
        }
        if (attRow) evs.push(normRow({ ...attRow, thread: tidOut }, effNow))
        if (action.kind === "t3_launch") evs.push(normRow({ event: "activity_started", ...baseFields, thread: tidOut, model: mod, data: { runner: rName, ...hostField, workspace: req.workspace } }, effNow))
        evs.push(normRow({ event: "launched", ...baseFields, thread: tidOut, model: mod, data: { request: req.attempt, provider: prov, workspace: req.workspace, title: req.title, runner: rName, ...hostField } }, effNow))
        if (sel && prov && mod) { inTickProv.set(prov, (inTickProv.get(prov) ?? 0) + 1); evs.push(normRow(route.observeEvent(sel as unknown as Rec, { demand: provDemand(prov), success: true, ts: effNow, actor: "tick" }), effNow)) }
        if (req.kind === "gate" && req.repo && req.pr && req.head) {
          const gateRepo = validRepo(req.repo), gatePr = asPosInt(req.pr)
          const beforeSnap = gateRepo && gatePr !== null && liveGh ? await capturePrSnapshot(gateRepo, gatePr, gh) : null
          evs.push(normRow({ event: "gate_queued", ...baseFields, thread: tidOut, model: mod, data: { base: rExtra.base ?? "main", ...(liveGh ? { before_snapshot: beforeSnap } : {}) } }, effNow))
        }
        else if (req.kind === "fix" && req.repo && req.pr && req.head) evs.push(normRow({ event: "fix_sent", ...baseFields, thread: tidOut, model: mod, data: { reason: rExtra.fix_reason ?? "failed_gate" } }, effNow))
        else if (req.kind === "build" && req.repo && req.ticket !== null) {
          const scope = Array.isArray(rExtra.scope) ? (rExtra.scope as Array<string>) : []
          evs.push(normRow({ event: "ticket_started", repo: req.repo, ticket: req.ticket, attempt: asPosInt(rExtra.attempt_num) ?? 1, thread: tidOut, kind: "build", model: mod, data: { taskType: req.task_type ?? "standard", scope } }, effNow))
          if (scope.length > 0) evs.push(normRow({ event: "claim", repo: req.repo, ticket: req.ticket, thread: tidOut, data: { claim_id: `claim:${req.attempt}`, action: "acquire", owner: req.attempt, files: scope, expires_at: effNow + (asFinite(rExtra.lease_seconds) ?? claims.DEFAULT_LEASE), thread: tidOut } }, effNow))
        }
        await recordBatch(evs); return { action, ok: true, output: tidOut, events: evs, skipped: false }
      }
      failedKeys.add(req.attempt)
      const errReason = errCode === "missing_thread_id_in_launch_response" ? errCode : errOut.slice(0, 300) || "adapter_error"
      evs.push(normRow({ event: "launch_failed", ...baseFields, model: mod, data: { error: errReason, request: req.attempt, runner: rName } }, effNow))
      if (action.kind === "t3_launch") evs.push(normRow({ event: "activity_ended", ...baseFields, model: mod, data: { outcome: "failed", reason: errReason, runner: rName } }, effNow))
      if (errCode !== "missing_thread_id_in_launch_response" && sel && prov && mod) {
        evs.push(normRow(route.observeEvent(sel as unknown as Rec, { demand: provDemand(prov, 1), success: false, ts: effNow, actor: "tick" }), effNow))
        const prevLim = routeState.limits[route.identity(sel)] ?? routeState.limits[prov]
        const refusal = route.learnRefusal(sel as unknown as Rec, errOut, { now: effNow, prevStrikes: prevLim?.strikes ?? 0, actor: "tick" })
        if (refusal) evs.push(normRow(refusal, effNow))
      }
      await recordBatch(evs); return { action, ok: false, output: errOut || errReason, events: evs, skipped: false }
    }
    if (action.kind === "board_sync") {
      try {
        const wrote = await syncBoardFn(p.board === "owner" ? "owner" : "decisions", p.cards as ReadonlyArray<ask.Card>, p.withdrawals as ReadonlyArray<ask.Withdrawal>)
        const evs = Array.isArray(p.events) ? (p.events as Array<Rec>).map((e) => normRow(e, effNow)) : []
        await recordBatch(evs); return { action, ok: true, output: wrote ? "wrote" : "unchanged", events: evs, skipped: false }
      } catch (err) { return { action, ok: false, output: err instanceof Error ? err.message : String(err), events: [], skipped: false } }
    }
    return { action, ok: false, output: `unknown action kind: ${action.kind}`, events: [], skipped: false }
  }

  if (emitProps) {
    const recent24h = stream.events.filter((ev) => ev.ts >= effNow - 86400), propsRes = props.check(recent24h, { now: effNow })
    const propKey = (evName: unknown, d: Rec) => `${String(evName ?? "")}|${String(d.property ?? "")}|${String(d.subject ?? "")}|${String(d.signature ?? "")}`
    const seenPropKeys = new Set(recent24h.filter((e) => e.event === "property_violated" || e.event === "property_healed").map((e) => propKey(e.event, e.data)))
    const propRows: Array<Rec> = []
    for (const pev of [...propsRes.violations, ...propsRes.heals]) {
      const pk = propKey(pev.event, isRecord(pev.data) ? pev.data : {})
      if (!seenPropKeys.has(pk)) { seenPropKeys.add(pk); propRows.push(normRow(pev, effNow)); if (propRows.length >= 10) break }
    }
    pendingTelemetry.push(...propRows)
  }
  if (pendingTelemetry.length > 0) await recordBatch(pendingTelemetry)
  for (const act of actions) results.push(await executeOne(act))

  if (!dryRun && (Boolean(opts.fetchCurrent) || Boolean(extra.run_self_heal))) {
    const healRes = await runSelfHealingCapture(previewEvents, {
      dryRun,
      scenariosDir: opts.scenariosDir,
      openTicketFn: opts.openTicketFn,
      now: effNow,
      ghFn: gh
    })
    if (healRes.events.length > 0) await recordBatch(healRes.events)
  }

  tiersRan.push("ask")
  const askState = ask.evaluate(previewEvents, { now: effNow })
  const existingByBoard: Record<"decisions" | "owner", Array<Rec> | null> = { decisions: opts.syncBoard ? null : await readBoardItems(decPath), owner: opts.syncBoard ? null : await readBoardItems(ownPath) }
  const existingIds = new Set(Object.values(existingByBoard).flatMap((items) => items ?? []).map((it) => it.id).filter((id): id is string => typeof id === "string"))
  const keptCards = cur
    ? askState.cards.filter((c) => (c.repo && c.pr !== null && Boolean(cur!.open_prs[prKey(c.repo, c.pr)])) || (c.repo && c.pr === null && c.ticket !== null && Boolean(cur!.open_issues[ticketKey(c.repo, c.ticket)])) || (!c.repo && (Boolean(jstate.decisions[c.id]?.status === "pending") || existingIds.has(c.id))))
    : askState.cards
  const keptIds = new Set(keptCards.map((c) => c.id)), cardBoard = new Map(keptCards.map((c) => [c.id, c.board]))
  const askByBoard: Record<"decisions" | "owner", Array<Rec>> = { decisions: [], owner: [] }
  for (const aev of askState.events) {
    const d = isRecord(aev.data) ? aev.data : {}, subj = String(d.subject ?? aev.item ?? "")
    if (cur && aev.event === "decision_raised" && !keptIds.has(subj)) continue
    askByBoard[(d.board ?? cardBoard.get(subj) ?? "decisions") === "owner" ? "owner" : "decisions"].push(aev)
  }
  const askActions: Array<TickAction> = [], syncedBoards = new Set<string>()
  for (const bname of ["decisions", "owner"] as const) {
    const bcards = keptCards.filter((c) => c.board === bname), existing = existingByBoard[bname]
    const needsSync = opts.syncBoard !== undefined || existing === null ? bcards.length > 0 || askState.withdrawn.length > 0 : reconcileBoard(existing, bcards.map((c) => ({ id: c.id, legacy_ids: c.legacy_ids, toBoard: ask.toBoardDict(c) })), askState.withdrawn).changed
    if (needsSync) { syncedBoards.add(bname); askActions.push({ kind: "board_sync", target: `board:${bname}`, detail: `sync ${bname} board (${bcards.length} cards, ${askState.withdrawn.length} withdrawn)`, payload: { board: bname, cards: bcards, withdrawals: askState.withdrawn, events: askByBoard[bname] } }) }
  }
  for (const bname of ["decisions", "owner"] as const) if (!syncedBoards.has(bname)) {
    for (const aev of askByBoard[bname]) askActions.push({ kind: "journal_event", target: String(aev.item ?? "decision"), detail: `record ${String(aev.event)} ${String(aev.item)}`, payload: { event: aev } })
  }
  actions.push(...askActions)
  for (const act of askActions) results.push(await executeOne(act))

  const allUnk = [...stream.unknown, ...jstate.unknown, ...claimsState.unknown, ...routeState.unknown, ...tier3Plan.unknown]
  if (!dryRun) await recordBatch([normRow({ event: "tick_ended", actor: "tick", data: { ms: Math.round((performance.now() - startedMs) * 100) / 100, unknown_kinds: allUnk.filter((u) => String(u.reason ?? "").startsWith("unknown_")).length, unknown_count: allUnk.length, actions: actions.length } }, effNow)])
  const counts: Record<string, number> = {}
  for (const a of actions) counts[a.kind] = (counts[a.kind] ?? 0) + 1
  return { ts: effNow, elapsed_seconds: Math.round(((performance.now() - startedMs) / 1000) * 10000) / 10000, dry_run: dryRun, tiers: tiersRan, actions, results, appended, unknown: allUnk as unknown as ReadonlyArray<Rec>, unreadable: stream.unreadable, counts }
}
