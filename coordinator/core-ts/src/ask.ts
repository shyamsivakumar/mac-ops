import { Effect } from "effect"
import { isRecord, type UnknownRecord } from "./gate"
import { KNOWN_EVENTS } from "./journal_views"

export const DEFAULT_REPOS: Readonly<Record<string, string>> = {
  "shyamsivakumar/mac-ops": "MO",
  "shyamsivakumar/strategy-replay-workbench": "SRW",
  "shyamsivakumar/tunerise": "TNR",
  "shyamsivakumar/sams-llm-wiki": "LMW",
  "shyamsivakumar/scrapers": "SCR",
  "shyamsivakumar/scripture-scroll": "STS",
  "shyamsivakumar/CineJar": "JAR",
  "shyamsivakumar/fantasy-football-toolkit": "FFBT",
  "shyamsivakumar/openscan": "OPN",
  "shyamsivakumar/recoup": "RCP",
  "shyamsivakumar/catalouge": "CTL",
  "digitized/Concerning": "NING"
}

export const OWNER_REPO = "shyamsivakumar/mac-ops"
export const OWNER_SESSION = "t1j"

const OWNER_ID_RE =
  /^(?:factory-zero-merge|factory-overnight-stall|factory-watchdog|harness-install-mismatch|partial-mac-ops-[0-9]+-[0-9]+|lane-gate-rounds-shyamsivakumar-mac-ops-[0-9]+|close-check-mac-ops-[0-9]+-[0-9]+|.+-MO-[0-9]+|overnight-selftest|learner-fast-speed|lane-fix-idle-.+|lane-repo-access-.+)$/
const OP_ALARM_RE =
  /^(?:factory-overnight-stall|factory-zero-merge|factory-watchdog|tick-dead|harness-watchdog-stale|harness-install-mismatch|overnight-selftest|learner-fast-speed|herdr-build-.+|proof-.+|recut-.+|dead-run-.+|judge-canary-.+|dirty-primary-.+|lane-fix-idle-.+|merge-pass-stuck-.+|lane-repo-access-.+|promoted-.+)$/
const MERGE_HOLD_ID_RE =
  /^(prompt-merge|manual-merge|closed-not-planned|lane-gate-split|base-moved)-([A-Za-z0-9]+)-([0-9]+)$/
const MERGE_HOLD_SUBJ_RE = /^merge_hold:([^#:\s]+)#([0-9]+)$/
const ROUND_CAP_ID_RE = /^(?:lane-gate-rounds|design-note)-(.+)-([0-9]+)$/
const SHORT_TK_RE = /^(partial|close-check)-([A-Za-z0-9_.-]+)-([0-9]+)-([0-9]+)$/
const LANE_PR_RE = /^lane-(close-failed|merged-unreviewed)-([A-Za-z0-9]+)-([0-9]+)$/
const PROMOTE_CLICK_RE = /^promote-click-(.+)$/
const AUTOCONTINUE_RE = /^autocontinue-stuck:(.+)$/
const REPO_RE = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/

const IRREVERSIBLE_CATS: ReadonlySet<string> = new Set([
  "merge_hold",
  "round_cap",
  "partial_ticket",
  "close_failed",
  "promote_click",
  "spend",
  "permissions",
  "delete_data",
  "merge_authority",
  "deny_rules",
  "force_push",
  "ascend",
  "approval",
  "action"
])

const CAT_ALIASES: Readonly<Record<string, string>> = {
  merge_holds: "merge_hold",
  deleting_data: "delete_data",
  permission: "permissions",
  deny_rule: "deny_rules"
}

const MERGED_EVS: ReadonlySet<string> = new Set([
  "merged",
  "merged_outside_lane",
  "partial_merged"
])
const TICKET_CLOSED_EVS: ReadonlySet<string> = new Set([
  "ticket_closed",
  "issue_already_closed",
  "ticket_abandoned"
])
const VERDICT_EVS: ReadonlySet<string> = new Set(["gate_verdict", "gate", "review"])
const HEAD_TRACK_EVS: ReadonlySet<string> = new Set([
  "pr_opened",
  "pr_updated",
  "gate_queued",
  "gate_verdict",
  "gate",
  "review",
  "merge_held",
  "merge_hold",
  "round_cap"
])

const CARD_DEFAULTS = {
  merge_hold: { default: "hold", options: ["merge", "hold", "close"] },
  round_cap: { default: "hold", options: ["waive cap", "re-cut", "close"] },
  partial_ticket: {
    default: "keep open",
    options: ["cut remaining ticket", "close ticket"]
  }
} as const

export interface Card {
  readonly id: string
  readonly category: string
  readonly board: string
  readonly owner: string
  readonly title: string
  readonly why: string
  readonly group: string
  readonly kind: string
  readonly repo: string | null
  readonly ticket: number | null
  readonly pr: number | null
  readonly prs: ReadonlyArray<number>
  readonly head: string | null
  readonly default: string | null
  readonly deadline: number | null
  readonly options: ReadonlyArray<string>
  readonly legacy_ids: ReadonlyArray<string>
  readonly since_ts: number
}

export interface Withdrawal {
  readonly id: string
  readonly reason: string
  readonly ts: number
  readonly answer: string | null
  readonly by: string | null
}

export interface AskState {
  readonly cards: ReadonlyArray<Card>
  readonly by_board: {
    readonly decisions: ReadonlyArray<Card>
    readonly owner: ReadonlyArray<Card>
  }
  readonly withdrawn: ReadonlyArray<Withdrawal>
  readonly deduped: ReadonlyArray<UnknownRecord>
  readonly events: ReadonlyArray<UnknownRecord>
  readonly unknown: ReadonlyArray<UnknownRecord>
}

export interface EvaluateOptions {
  readonly now?: number | null
  readonly board?: string | null
}

export interface CardsOptions extends EvaluateOptions {
  readonly unknown?: Array<UnknownRecord>
}

const finite = (val: unknown): number | null =>
  typeof val === "number" && Number.isFinite(val) ? val : null

const nonempty = (val: unknown): string | null => {
  if (typeof val !== "string") return null
  const s = val.trim()
  return s.length > 0 && !s.includes("\x00") ? s : null
}

const isSeq = (v: unknown): v is Iterable<unknown> =>
  typeof v === "object" &&
  v !== null &&
  Symbol.iterator in v &&
  !(v instanceof Uint8Array) &&
  !isRecord(v)

function posInt(val: unknown, allowDigits = false): readonly [number | null, boolean] {
  if (val === undefined || val === null) return [null, true]
  if (typeof val === "number" && Number.isInteger(val) && val > 0 && val <= 1e18) {
    return [val, true]
  }
  if (allowDigits && typeof val === "string" && val.length <= 18 && /^[0-9]+$/.test(val)) {
    const n = Number.parseInt(val, 10)
    if (n > 0) return [n, true]
  }
  return [null, false]
}

const cmpStr = (a: string, b: string): number => (a < b ? -1 : a > b ? 1 : 0)

const rsplit1 = (s: string, sep: string): readonly [string, string] | readonly [string] => {
  const idx = s.lastIndexOf(sep)
  return idx === -1 ? [s] : [s.slice(0, idx), s.slice(idx + sep.length)]
}

const partition1 = (s: string, sep: string): readonly [string, string, string] => {
  const idx = s.indexOf(sep)
  return idx === -1 ? [s, "", ""] : [s.slice(0, idx), sep, s.slice(idx + sep.length)]
}

function normCat(raw: unknown): string | null {
  const txt = nonempty(raw)
  if (txt === null) return null
  const n = txt.toLowerCase().replace(/[\s-]+/g, "_")
  return CAT_ALIASES[n] ?? n
}

function safeCat(raw: unknown, fallback = "action"): string {
  const cat = normCat(raw)
  return cat !== null && IRREVERSIBLE_CATS.has(cat) ? cat : fallback
}

function normOptions(raw: unknown): readonly [ReadonlyArray<string> | null, boolean] {
  if (raw === undefined || raw === null) return [[], true]
  if (!Array.isArray(raw)) return [null, false]
  const out: Array<string> = []
  for (const e of raw) {
    const label =
      typeof e === "string" ? nonempty(e) : isRecord(e) ? nonempty(e.label) : null
    if (label === null) return [null, false]
    out.push(label)
  }
  return [out, true]
}

function badCardFields(d: UnknownRecord): boolean {
  if (Object.prototype.hasOwnProperty.call(d, "deadline") && d.deadline !== null && d.deadline !== undefined) {
    const f = finite(d.deadline)
    if (f === null || f <= 0) return true
  }
  if (Object.prototype.hasOwnProperty.call(d, "options") && !normOptions(d.options)[1]) {
    return true
  }
  return false
}

function cardKw(d: UnknownRecord) {
  return {
    title: nonempty(d.title),
    why: nonempty(d.why),
    group: nonempty(d.group),
    default: nonempty(d.default),
    owner: nonempty(d.owner),
    deadline: finite(d.deadline),
    options: normOptions(d.options)[0] ?? []
  }
}

const isEligibleSubject = (rawId: string): boolean =>
  rawId.length > 0 && !OP_ALARM_RE.test(rawId)

function boardAndOwner(
  cid: string,
  repo: string | null,
  explicitOwner: string | null = null,
  legacyId: string | null = null
): readonly [string, string] {
  if (explicitOwner) {
    const low = explicitOwner.trim().toLowerCase()
    if (low) {
      if (low !== "shyam") return ["owner", low]
      if (repo !== OWNER_REPO) return ["decisions", "shyam"]
    }
  }
  if (
    repo === OWNER_REPO ||
    OWNER_ID_RE.test(cid) ||
    (legacyId !== null && OWNER_ID_RE.test(legacyId))
  ) {
    return ["owner", OWNER_SESSION]
  }
  return ["decisions", "shyam"]
}

export function toBoardDict(card: Card): UnknownRecord {
  const out: UnknownRecord = {
    id: card.id,
    group: card.group,
    kind: card.kind,
    title: card.title,
    why: card.why
  }
  if (card.board === "owner") out.owner = card.owner
  if (card.default !== null) out.default = card.default
  if (card.deadline !== null) out.deadline = card.deadline
  if (card.options.length > 0) out.options = card.options.map((o) => ({ label: o }))
  return out
}

class RepoIndex {
  readonly k: Map<string, string>
  readonly d: Map<string, string>
  readonly s: Map<string, string>

  constructor(extra: unknown = null) {
    const r2k: Record<string, string> = { ...DEFAULT_REPOS }
    if (isRecord(extra)) {
      for (const [r, v] of Object.entries(extra)) {
        const k = typeof v === "string" ? v : isRecord(v) ? v.key : null
        if (REPO_RE.test(r) && typeof k === "string" && k.trim().length > 0) {
          r2k[r] = k.trim()
        }
      }
    }
    this.k = new Map()
    this.d = new Map()
    this.s = new Map()
    for (const [r, k] of Object.entries(r2k)) {
      this.k.set(k.toUpperCase(), r)
      const dash = r.replace(/\//g, "-").toLowerCase()
      this.d.set(dash, r)
      this.s.set(dash, r)
    }
    for (const r of Object.keys(r2k)) {
      const leaf = partition1(r, "/")[2].toLowerCase()
      this.s.set(leaf, r)
    }
  }
}

interface SubjectHint {
  category?: string
  repo?: string
  ticket?: number | null
  pr?: number
  reason?: string
  default?: string
  unreviewed?: boolean
  experiment?: string
}

function canonicalSubject(
  rawId: string,
  repos: RepoIndex,
  prToTicket: Map<string, number>
): readonly [string, SubjectHint] {
  let m = MERGE_HOLD_SUBJ_RE.exec(rawId)
  if (m) {
    const pr = Number.parseInt(m[2]!, 10)
    return [`merge-hold:${m[1]}#${pr}`, { category: "merge_hold", repo: m[1]!, pr, default: "hold" }]
  }
  m = MERGE_HOLD_ID_RE.exec(rawId)
  if (m) {
    const repo = repos.k.get(m[2]!.toUpperCase())
    const pr = Number.parseInt(m[3]!, 10)
    return [
      repo ? `merge-hold:${repo}#${pr}` : rawId,
      { category: "merge_hold", ...(repo ? { repo } : {}), pr, reason: m[1]!, default: "hold" }
    ]
  }
  m = ROUND_CAP_ID_RE.exec(rawId)
  if (m) {
    const repo = repos.d.get(m[1]!.toLowerCase())
    const pr = Number.parseInt(m[2]!, 10)
    return [
      repo ? `round-cap:${repo}#${pr}` : rawId,
      { category: "round_cap", ...(repo ? { repo } : {}), pr, default: "hold" }
    ]
  }
  m = SHORT_TK_RE.exec(rawId)
  if (m) {
    const pfx = m[1] === "partial" ? "partial" : "close-failed"
    const cat = m[1] === "partial" ? "partial_ticket" : "close_failed"
    const repo = repos.s.get(m[2]!.toLowerCase())
    const tk = Number.parseInt(m[3]!, 10)
    const pr = Number.parseInt(m[4]!, 10)
    return [
      repo ? `${pfx}:${repo}#${tk}` : rawId,
      { category: cat, ...(repo ? { repo } : {}), ticket: tk, pr, default: "keep open" }
    ]
  }
  m = LANE_PR_RE.exec(rawId)
  if (m) {
    const kind = m[1]!
    const repo = repos.k.get(m[2]!.toUpperCase())
    const pr = Number.parseInt(m[3]!, 10)
    const cat = kind === "close-failed" ? "close_failed" : "merge_hold"
    const extra: SubjectHint = kind === "close-failed" ? {} : { unreviewed: true }
    if (!repo) {
      return [rawId, { category: cat, pr, default: "keep open", ...extra }]
    }
    const tk = prToTicket.get(`${repo}#${pr}`) ?? null
    return [
      tk !== null ? `${kind}:${repo}#${tk}` : `${kind}:${repo}#pr-${pr}`,
      { category: cat, repo, ticket: tk, pr, default: "keep open", ...extra }
    ]
  }
  m = PROMOTE_CLICK_RE.exec(rawId)
  if (m) {
    return [`promote-click:${m[1]}`, { category: "promote_click", experiment: m[1]! }]
  }
  m = AUTOCONTINUE_RE.exec(rawId)
  if (m) {
    const parts = m[1]!
      .split(",")
      .map((p) => p.trim())
      .filter((p) => p.startsWith("waiting="))
    return [
      parts.length > 0 ? `autocontinue-stuck:${parts.join(",")}` : "autocontinue-stuck",
      { category: "merge_hold", default: "hold" }
    ]
  }
  return [rawId, {}]
}

interface ParsedMeta {
  ts: number
  repo: string | null
  pr: number | null
  tk: number | null
  head: string | null
  kind: string | null
  subj: string | null
}

function parseEvent(
  raw: unknown
): readonly [string | null, UnknownRecord, ParsedMeta | null, string | null] {
  if (!isRecord(raw)) return [null, {}, null, "not_a_mapping"]
  const ev = nonempty(raw.event)
  if (ev === null) return [null, {}, null, "missing_event"]
  const ts = raw.ts === undefined || raw.ts === null ? 0.0 : finite(raw.ts)
  if (ts === null || ts < 0) return [ev, {}, null, "bad_ts"]
  const rawData = raw.data
  if (rawData !== undefined && rawData !== null && !isRecord(rawData)) {
    return [ev, {}, null, "bad_data"]
  }
  const d: UnknownRecord = isRecord(rawData) ? rawData : {}
  if (!KNOWN_EVENTS.has(ev)) return [ev, d, null, "unknown_event"]

  const item = raw.item
  const repoRaw = raw.repo
  const headRaw = raw.head
  const actor = raw.actor
  if (
    item !== undefined &&
    item !== null &&
    typeof item !== "string" &&
    !(typeof item === "number" && Number.isInteger(item))
  ) {
    return [ev, d, null, "bad_item"]
  }
  if (repoRaw !== undefined && repoRaw !== null && typeof repoRaw !== "string") {
    return [ev, d, null, "bad_repo"]
  }
  if (headRaw !== undefined && headRaw !== null && typeof headRaw !== "string") {
    return [ev, d, null, "bad_head"]
  }
  const [pr, prOk] = posInt(raw.pr)
  const [tk, tkOk] = posInt(raw.ticket, true)
  if (!prOk || !tkOk) return [ev, d, null, "bad_target_id"]

  const repo = repoRaw || null
  const head = headRaw || null
  const kind = typeof raw.kind === "string" ? raw.kind : null
  const itemS = typeof item === "string" ? item : null
  let subj: string | null = null

  if (
    ((ev === "merge_held" ||
      ev === "merge_hold" ||
      ev === "round_cap" ||
      ev === "gate_cap_waived" ||
      ev === "round_cap_extended") &&
      (!repo || pr === null)) ||
    ((ev === "partial_merged" || ev === "close_failed") && (!repo || tk === null))
  ) {
    return [ev, d, null, "missing_required_fields"]
  }
  if (ev === "alarm_raised" || ev === "alarm_withdrawn") {
    subj = nonempty(d.alarm)
    if (subj === null) return [ev, d, null, "missing_alarm_id"]
  }
  if (ev === "approval_wait_started" || ev === "approval_wait_ended") {
    subj = nonempty(d.wait_id ?? itemS)
    if (subj === null) return [ev, d, null, "missing_wait_id"]
  }
  if (ev === "board_cli") {
    const cd = d.card
    const verb = d.verb
    subj = nonempty(d.id)
    if (
      typeof verb !== "string" ||
      (verb !== "raise" && verb !== "remove" && verb !== "patch") ||
      subj === null ||
      (cd !== undefined && cd !== null && !isRecord(cd)) ||
      (isRecord(cd) && badCardFields(cd))
    ) {
      return [ev, d, null, "bad_board_cli"]
    }
  } else if (ev === "decision") {
    subj = nonempty(d.subject)
    if (subj === null || nonempty(d.answer) === null) {
      return [ev, d, null, "bad_decision_payload"]
    }
  } else if (
    ev === "decision_answered" ||
    ev === "decision_cleared" ||
    ev === "decision_expired" ||
    ev === "decision_queue_cleared" ||
    ev === "decision_queued" ||
    ev === "decision_raised"
  ) {
    subj = nonempty(d.subject ?? itemS)
    if (subj === null) return [ev, d, null, "missing_subject"]
    const badAns =
      ev === "decision_answered" &&
      nonempty(d.answer) === null &&
      !(d.answer === null && actor === "coordq")
    const badCard =
      (ev === "decision_queued" || ev === "decision_raised") &&
      (badCardFields(d) ||
        ["title", "default"].some(
          (k) => d[k] !== undefined && d[k] !== null && typeof d[k] !== "string"
        ) ||
        (ev === "decision_raised" &&
          d.category !== undefined &&
          d.category !== null &&
          !IRREVERSIBLE_CATS.has(normCat(d.category) ?? "")))
    if (badAns || badCard) return [ev, d, null, "bad_decision_payload"]
  }

  return [ev, d, { ts, repo, pr, tk, head, kind, subj }, null]
}

function defaultCopy(
  cid: string,
  cat: string,
  repo: string | null,
  tk: number | null,
  pr: number | null,
  prs: ReadonlyArray<number>,
  head: string | null,
  reason: string | null
): readonly [string, string] {
  const short = (head ?? "").slice(0, 8) || "unknown"
  const prList =
    prs.length > 0 ? prs.map((n) => `#${n}`).join(", ") : pr !== null ? `#${pr}` : ""
  if (cat === "merge_hold") {
    if (cid.startsWith("merged-unreviewed:") && repo) {
      const target = tk !== null ? `${repo}#${tk}` : `${repo} ${prList}`
      return [
        `${target} merged without a recorded gate PASS (${prList}): verify and close or follow up.`,
        "Ticket stays open until a reviewed merge or explicit decision closes it."
      ]
    }
    return [
      `Merge hold for ${repo}#${pr} (${reason || "held"}): merge, hold, or close.`,
      `Auto-merge stopped on head ${short} because of ${reason || "held"}.`
    ]
  }
  if (cat === "round_cap") {
    return [
      `Gate round cap reached on ${repo}#${pr}: bring a design note, waive cap, or re-cut.`,
      `Stopped automatic fix rounds on head ${short} after hitting the convergence cap.`
    ]
  }
  if (cat === "partial_ticket") {
    return [
      `${repo}#${tk} merged partially in ${prList}: cut the remaining work into its own ticket.`,
      "Partial pull requests keep the parent ticket open until the remaining scope is cut or closed."
    ]
  }
  if (cat === "close_failed") {
    const target = tk !== null ? `${repo}#${tk}` : `${repo}#${pr}`
    return [
      `${target} close checklist failed after ${prList || "merge"}: review and close.`,
      `Close check failed${reason ? ` (${reason})` : ""}; the ticket remains open.`
    ]
  }
  if (cat === "promote_click") {
    const exp = partition1(cid, ":")[2]
    return [
      `Gate experiment ${exp} won and awaits promotion approval.`,
      "Gate-side experiments never auto-promote without an explicit click."
    ]
  }
  return [`Decision required: ${cid}`, "Irreversible decision awaiting resolution."]
}

export function raiseEvent(
  card: Card | UnknownRecord,
  opts?: { readonly actor?: string; readonly ts?: number }
): UnknownRecord {
  const actor = opts?.actor ?? "ask"
  const ts = opts?.ts ?? 0.0
  const cid = isRecord(card) ? nonempty(card.id) : null
  const tsNum = finite(ts)
  if (cid === null || tsNum === null || tsNum < 0) {
    throw new Error("valid card id and non-negative finite ts required")
  }
  const cat = safeCat(card.category)
  const data: UnknownRecord = {
    subject: cid,
    category: cat,
    board: card.board || "decisions",
    owner: card.owner || "shyam",
    title: card.title || cid,
    why: card.why || ""
  }
  if (card.default !== undefined && card.default !== null) data.default = card.default
  if (card.deadline !== undefined && card.deadline !== null) data.deadline = card.deadline
  if (Array.isArray(card.options) && card.options.length > 0) {
    data.options = [...card.options]
  }
  return {
    v: 1,
    ts: tsNum,
    event: "decision_raised",
    actor,
    repo: card.repo ?? null,
    ticket: card.ticket ?? null,
    pr: card.pr ?? null,
    head: card.head ?? null,
    item: cid,
    kind: cat,
    data
  }
}

export function answerEvent(
  subject: string,
  answer: string,
  opts?: {
    readonly by?: string
    readonly source?: string
    readonly actor?: string
    readonly ts?: number
  }
): UnknownRecord {
  const subj = nonempty(subject)
  const ans = nonempty(answer)
  const who = nonempty(opts?.by ?? "shyam")
  const src = nonempty(opts?.source ?? "board")
  const actor = opts?.actor ?? "ask"
  const tsNum = finite(opts?.ts ?? 0.0)
  if (!subj || !ans || !who || !src || tsNum === null || tsNum < 0) {
    throw new Error("subject, answer, by, source must be non-empty and ts non-negative finite")
  }
  return {
    v: 1,
    ts: tsNum,
    event: "decision_answered",
    actor,
    item: subj,
    data: { subject: subj, answer: ans, by: who, source: src }
  }
}

interface MutableOpenCard {
  id: string
  category: string
  board: string
  owner: string
  group: string
  repo: string | null
  ticket: number | null
  pr: number | null
  prs: Array<number>
  head: string | null
  title: string | null
  why: string | null
  default: string | null
  deadline: number | null
  options: Array<string>
  reason: string | null
  legacy_ids: Array<string>
  alarm_contributors: Set<string>
  since_ts: number
}

class Tracker {
  readonly repos: RepoIndex
  readonly openCards = new Map<string, MutableOpenCard>()
  readonly settled = new Map<string, readonly [string, number]>()
  readonly recordedRaises = new Set<string>()
  readonly recordedAnswers = new Set<string>()
  readonly withdrawn: Array<Withdrawal> = []
  readonly deduped: Array<UnknownRecord> = []
  readonly prToTicket = new Map<string, number>()
  readonly headVerdict = new Map<string, string>()
  readonly prHead = new Map<string, string>()
  readonly prHeadsSeen = new Map<string, Set<string>>()
  readonly closedTickets = new Set<string>()
  readonly settledPrs = new Set<string>()
  readonly partialPrs = new Set<string>()

  constructor(repos: RepoIndex) {
    this.repos = repos
  }

  expireDue(atTs: number): void {
    const due: Array<readonly [number, string]> = []
    for (const [k, r] of this.openCards.entries()) {
      if (r.deadline !== null && r.default && atTs >= r.deadline) {
        due.push([r.deadline, k])
      }
    }
    due.sort((a, b) => a[0] - b[0] || cmpStr(a[1], b[1]))
    for (const [dl, cid] of due) {
      const rec = this.openCards.get(cid)
      if (rec) {
        this.withdraw(cid, "expired", dl, {
          answer: rec.default,
          by: "default",
          rememberSettled: true
        })
      }
    }
  }

  mergePrFallback(prefix: string, repo: string, pr: number, tk: number): void {
    const oldCid = `${prefix}:${repo}#pr-${pr}`
    const newCid = `${prefix}:${repo}#${tk}`
    if (this.settled.has(oldCid) && !this.settled.has(newCid)) {
      this.settled.set(newCid, this.settled.get(oldCid)!)
    }
    if (this.recordedRaises.has(oldCid)) {
      this.recordedRaises.delete(oldCid)
      this.recordedRaises.add(newCid)
    }
    if (this.recordedAnswers.has(oldCid)) {
      this.recordedAnswers.add(newCid)
    }
    const old = this.openCards.get(oldCid)
    if (!old) return
    this.openCards.delete(oldCid)
    if (this.closedTickets.has(`${repo}#${tk}`)) {
      this.withdrawn.push({
        id: newCid,
        reason: "moot_ticket_closed",
        ts: old.since_ts,
        answer: null,
        by: null
      })
      return
    }
    const s = this.settled.get(newCid)
    if (s && (s[0] === "answered" || s[0] === "cleared" || s[0] === "expired")) {
      this.deduped.push({ id: newCid, legacy_id: oldCid, reason: `already_${s[0]}` })
      return
    }
    const dst = this.openCards.get(newCid)
    if (dst) {
      this.absorb(dst, old, "duplicate_ticket_coalesce")
    } else {
      old.id = newCid
      old.ticket = tk
      this.openCards.set(newCid, old)
    }
  }

  private absorb(
    dst: MutableOpenCard,
    src: {
      id?: string
      legacy_id?: string | null
      prs: Array<number>
      pr?: number | null
      head?: string | null
      legacy_ids: Array<string>
      alarm_contributors: Set<string>
      title?: string | null
      why?: string | null
      default?: string | null
      deadline?: number | null
      options?: Array<string>
      reason?: string | null
      _explicit_copy?: boolean
    },
    why: string
  ): void {
    this.deduped.push({
      id: dst.id,
      legacy_id: src.legacy_id ?? src.id ?? null,
      reason: why
    })
    for (const n of [...src.prs, ...(src.pr !== undefined && src.pr !== null ? [src.pr] : [])]) {
      if (!dst.prs.includes(n)) dst.prs.push(n)
    }
    if (src.head) dst.head = src.head
    for (const l of src.legacy_ids) {
      if (l !== dst.id && !dst.legacy_ids.includes(l)) dst.legacy_ids.push(l)
    }
    for (const a of src.alarm_contributors) dst.alarm_contributors.add(a)

    const exp = Boolean(src._explicit_copy)
    if (src.title && (!dst.title || exp)) dst.title = src.title
    if (src.why && (!dst.why || exp)) dst.why = src.why
    if (src.default && !dst.default) dst.default = src.default
    if (src.deadline !== undefined && src.deadline !== null && (dst.deadline === null || exp)) {
      dst.deadline = src.deadline
    }
    if (src.options && src.options.length > 0 && (dst.options.length === 0 || exp)) {
      dst.options = [...src.options]
    }
    if (src.reason && !dst.reason) dst.reason = src.reason
  }

  openOrDedup(
    cid: string,
    cat: string,
    ts: number,
    kw: {
      repo?: string | null
      tk?: number | null
      pr?: number | null
      head?: string | null
      title?: string | null
      why?: string | null
      default?: string | null
      deadline?: number | null
      options?: ReadonlyArray<string>
      reason?: string | null
      owner?: string | null
      group?: string | null
      legacy_id?: string | null
      reopen?: boolean
      recorded_raise?: boolean
      alarm_contributor?: string | null
    } = {}
  ): void {
    const repo = kw.repo ?? null
    const tk = kw.tk ?? null
    const pr = kw.pr ?? null
    const legacyId = kw.legacy_id ?? null
    const isTk =
      cat === "partial_ticket" || cat === "close_failed" || cid.startsWith("merged-unreviewed:")
    if (isTk && repo && tk !== null && this.closedTickets.has(`${repo}#${tk}`)) {
      this.deduped.push({ id: cid, legacy_id: legacyId, reason: "already_moot_ticket_closed" })
      return
    }
    if (
      !isTk &&
      (cat === "merge_hold" || cat === "round_cap") &&
      repo &&
      pr !== null &&
      this.settledPrs.has(`${repo}#${pr}`)
    ) {
      this.deduped.push({ id: cid, legacy_id: legacyId, reason: "already_moot_pr_settled" })
      return
    }
    if (this.settled.has(cid)) {
      if (kw.reopen) {
        this.settled.delete(cid)
        this.recordedRaises.delete(cid)
        this.recordedAnswers.delete(cid)
      } else {
        const sRsn = this.settled.get(cid)![0]
        if (sRsn === "answered" || sRsn === "cleared" || sRsn === "expired") {
          this.deduped.push({ id: cid, legacy_id: legacyId, reason: `already_${sRsn}` })
          return
        }
      }
    }
    if (kw.recorded_raise) this.recordedRaises.add(cid)

    const prs = pr !== null ? [pr] : []
    const options = kw.options ? [...kw.options] : []
    const legacyIds = legacyId && legacyId !== cid ? [legacyId] : []
    const alarmContributors = new Set<string>(
      kw.alarm_contributor ? [kw.alarm_contributor] : []
    )
    const existing = this.openCards.get(cid)
    if (existing) {
      this.absorb(
        existing,
        {
          pr,
          head: kw.head ?? null,
          title: kw.title ?? null,
          why: kw.why ?? null,
          default: kw.default ?? null,
          deadline: kw.deadline ?? null,
          reason: kw.reason ?? null,
          prs,
          options,
          legacy_ids: legacyIds,
          alarm_contributors: alarmContributors,
          legacy_id: legacyId,
          _explicit_copy: Boolean(kw.title || kw.why)
        },
        "duplicate_open"
      )
      return
    }
    const [board, owner] = boardAndOwner(cid, repo, kw.owner ?? null, legacyId)
    this.openCards.set(cid, {
      id: cid,
      category: safeCat(cat),
      board,
      owner,
      group: kw.group || "Coordinator",
      repo,
      ticket: tk,
      pr,
      prs,
      head: kw.head ?? null,
      title: kw.title ?? null,
      why: kw.why ?? null,
      default: kw.default ?? null,
      deadline: kw.deadline ?? null,
      options,
      reason: kw.reason ?? null,
      legacy_ids: legacyIds,
      alarm_contributors: alarmContributors,
      since_ts: ts
    })
  }

  openSubject(
    subj: string,
    ts: number,
    opts: {
      cat_hint?: unknown
      fallback_cat?: string
      require_hint?: boolean
      use_hint_reason?: boolean
      repo?: string | null
      tk?: number | null
      pr?: number | null
      head?: string | null
      title?: string | null
      why?: string | null
      default?: string | null
      deadline?: number | null
      options?: ReadonlyArray<string>
      owner?: string | null
      group?: string | null
      reopen?: boolean
      recorded_raise?: boolean
      alarm_contributor?: string | null
    } = {}
  ): void {
    const [cid, h] = canonicalSubject(subj, this.repos, this.prToTicket)
    if (opts.require_hint && Object.keys(h).length === 0) return
    const {
      cat_hint,
      fallback_cat = "action",
      require_hint: _rh,
      use_hint_reason = false,
      repo: repoV,
      tk: tkV,
      pr: prV,
      default: defV,
      ...rest
    } = opts
    this.openOrDedup(cid, h.category ?? safeCat(cat_hint, fallback_cat), ts, {
      ...rest,
      repo: repoV ?? h.repo ?? null,
      tk: tkV !== undefined && tkV !== null ? tkV : (h.ticket ?? null),
      pr: prV !== undefined && prV !== null ? prV : (h.pr ?? null),
      default: defV ?? h.default ?? null,
      reason: use_hint_reason ? (h.reason ?? null) : null,
      legacy_id: subj
    })
  }

  withdraw(
    cid: string,
    reason: string,
    ts: number,
    opts: {
      answer?: string | null
      by?: string | null
      rememberSettled?: boolean
      clearSettled?: boolean
      recordedAnswer?: boolean
    } = {}
  ): void {
    if (opts.clearSettled) {
      this.settled.delete(cid)
      this.recordedRaises.delete(cid)
      this.recordedAnswers.delete(cid)
    }
    const alreadyExpired = this.settled.get(cid)?.[0] === "expired"
    if (opts.rememberSettled && !alreadyExpired) {
      this.settled.set(cid, [reason, ts])
    }
    if (opts.recordedAnswer && (!alreadyExpired || opts.by === "default")) {
      this.recordedAnswers.add(cid)
    }
    if (this.openCards.has(cid)) {
      this.openCards.delete(cid)
      this.recordedRaises.delete(cid)
      this.withdrawn.push({
        id: cid,
        reason,
        ts,
        answer: opts.answer ?? null,
        by: opts.by ?? null
      })
    }
  }

  withdrawAlarm(
    cid: string,
    aid: string,
    reason: string,
    ts: number,
    pr: number | null = null
  ): void {
    const rec = this.openCards.get(cid)
    if (!rec) return
    if (rec.alarm_contributors.has(aid)) {
      rec.alarm_contributors.delete(aid)
      const li = rec.legacy_ids.indexOf(aid)
      if (li !== -1) rec.legacy_ids.splice(li, 1)
      if (pr !== null && rec.prs.includes(pr) && rec.prs.length > 1) {
        rec.prs = rec.prs.filter((p) => p !== pr)
      }
      if (rec.alarm_contributors.size > 0) return
    }
    this.withdraw(cid, reason, ts)
  }

  withdrawPr(repo: string, pr: number, reason: string, ts: number): void {
    const cids = new Set<string>([`merge-hold:${repo}#${pr}`, `round-cap:${repo}#${pr}`])
    for (const [c, r] of this.openCards.entries()) {
      if (
        r.repo === repo &&
        r.pr === pr &&
        (r.category === "merge_hold" || r.category === "round_cap") &&
        !c.startsWith("merged-unreviewed:")
      ) {
        cids.add(c)
      }
    }
    for (const cid of cids) this.withdraw(cid, reason, ts)
  }

  withdrawTicket(repo: string, tk: number, reason: string, ts: number): void {
    const cids = new Set<string>([
      `partial:${repo}#${tk}`,
      `close-failed:${repo}#${tk}`,
      `merged-unreviewed:${repo}#${tk}`
    ])
    for (const [c, r] of this.openCards.entries()) {
      if (
        r.repo === repo &&
        r.ticket === tk &&
        (r.category === "partial_ticket" ||
          r.category === "close_failed" ||
          c.startsWith("merged-unreviewed:"))
      ) {
        cids.add(c)
      }
    }
    for (const cid of cids) this.withdraw(cid, reason, ts)
  }

  finalize(
    now: number | null,
    boardFilter: string | null,
    unk: Array<UnknownRecord>
  ): AskState {
    if (now !== null) this.expireDue(now)
    const sortedIds = Array.from(this.openCards.keys()).sort((a, b) => {
      const ra = this.openCards.get(a)!
      const rb = this.openCards.get(b)!
      return ra.since_ts - rb.since_ts || cmpStr(a, b)
    })
    const built: Array<Card> = []
    const evOut: Array<UnknownRecord> = []
    for (const cid of sortedIds) {
      const r = this.openCards.get(cid)!
      const prs = Array.from(new Set(r.prs)).sort((a, b) => a - b)
      const [dTitle, dWhy] = defaultCopy(
        cid,
        r.category,
        r.repo,
        r.ticket,
        r.pr,
        prs,
        r.head,
        r.reason
      )
      const card: Card = {
        id: cid,
        category: r.category,
        board: r.board,
        owner: r.owner,
        title: r.title || dTitle,
        why: r.why || dWhy,
        group: r.group,
        kind: "action",
        repo: r.repo,
        ticket: r.ticket,
        pr: r.pr,
        prs,
        head: r.head,
        default: r.default,
        deadline: r.deadline,
        options: [...(r.options ?? [])],
        legacy_ids: [...r.legacy_ids],
        since_ts: r.since_ts
      }
      if (boardFilter === null || card.board === boardFilter) {
        built.push(card)
        if (!this.recordedRaises.has(cid)) {
          evOut.push(raiseEvent(card, { ts: r.since_ts }))
        }
      }
    }
    for (const w of this.withdrawn) {
      if (
        (w.reason === "answered" || w.reason === "expired") &&
        w.answer !== null &&
        !this.recordedAnswers.has(w.id)
      ) {
        evOut.push(
          answerEvent(w.id, w.answer, {
            by: w.by || (w.reason === "expired" ? "default" : "shyam"),
            source: "ask",
            ts: w.ts
          })
        )
      }
    }
    return {
      cards: built,
      by_board: {
        decisions: built.filter((c) => c.board === "decisions"),
        owner: built.filter((c) => c.board === "owner")
      },
      withdrawn: this.withdrawn,
      deduped: this.deduped,
      events: evOut,
      unknown: unk
    }
  }
}

function applyEvents(
  events: Iterable<unknown>,
  repos: RepoIndex,
  now: number | null,
  boardFilter: string | null,
  initialUnk: ReadonlyArray<UnknownRecord> = []
): AskState {
  const tr = new Tracker(repos)
  const unk: Array<UnknownRecord> = [...initialUnk]

  let idx = -1
  for (const raw of events) {
    idx += 1
    const [ev, d, meta, err] = parseEvent(raw)
    if (err !== null || ev === null || meta === null) {
      unk.push({ index: idx, event: ev, reason: err })
      continue
    }
    const { ts, repo, pr, tk, head, kind, subj } = meta
    if (ts > 0) tr.expireDue(ts)
    if (repo && pr !== null && tk !== null) {
      tr.prToTicket.set(`${repo}#${pr}`, tk)
      tr.mergePrFallback("close-failed", repo, pr, tk)
      tr.mergePrFallback("merged-unreviewed", repo, pr, tk)
    }
    if (repo && pr !== null && head && HEAD_TRACK_EVS.has(ev)) {
      const pk = `${repo}#${pr}`
      let seen = tr.prHeadsSeen.get(pk)
      if (!seen) {
        seen = new Set()
        tr.prHeadsSeen.set(pk, seen)
      }
      const prevH = tr.prHead.get(pk)
      if (!seen.has(head) || ev === "pr_opened" || ev === "pr_updated") {
        if (prevH && prevH !== head) {
          const mhCid = `merge-hold:${repo}#${pr}`
          if (tr.openCards.has(mhCid) && tr.openCards.get(mhCid)!.head === prevH) {
            tr.withdraw(mhCid, "moot_head_changed", ts, { clearSettled: true })
          } else {
            tr.settled.delete(mhCid)
          }
        }
        tr.prHead.set(pk, head)
        seen.add(head)
      }
    }

    if (VERDICT_EVS.has(ev) && kind !== "prereview" && repo && pr !== null) {
      const v = typeof d.verdict === "string" ? d.verdict.toUpperCase() : ""
      const curH = tr.prHead.get(`${repo}#${pr}`)
      if (head && v) tr.headVerdict.set(`${repo}#${pr}#${head}`, v)
      const rcCid = `round-cap:${repo}#${pr}`
      const rc = tr.openCards.get(rcCid)
      if (
        v === "PASS" &&
        rc &&
        (!head || !rc.head || rc.head === head || head === curH)
      ) {
        tr.withdraw(rcCid, "moot_gate_pass", ts, { clearSettled: true })
      } else if (v === "SPLIT" && (!head || !curH || head === curH)) {
        tr.openOrDedup(`merge-hold:${repo}#${pr}`, "merge_hold", ts, {
          repo,
          tk,
          pr,
          head,
          reason: "split",
          ...CARD_DEFAULTS.merge_hold
        })
      }
    } else if (MERGED_EVS.has(ev) && repo && pr !== null) {
      tr.settledPrs.add(`${repo}#${pr}`)
      tr.withdrawPr(repo, pr, "moot_merged", ts)
      if (ev === "partial_merged") {
        tr.partialPrs.add(`${repo}#${pr}`)
        if (tk !== null) {
          const unrev = `merged-unreviewed:${repo}#${tk}`
          const unrevRec = tr.openCards.get(unrev)
          if (unrevRec && unrevRec.prs.includes(pr)) {
            unrevRec.prs = unrevRec.prs.filter((p) => p !== pr)
            if (unrevRec.prs.length === 0) tr.withdraw(unrev, "superseded", ts)
          }
          tr.openOrDedup(`partial:${repo}#${tk}`, "partial_ticket", ts, {
            repo,
            tk,
            pr,
            head,
            ...CARD_DEFAULTS.partial_ticket
          })
        }
      } else if (tk !== null) {
        const vEv = typeof d.verdict === "string" ? d.verdict.toUpperCase() : ""
        const hv = head ? (tr.headVerdict.get(`${repo}#${pr}#${head}`) ?? "") : ""
        if (vEv !== "PASS" && hv !== "PASS" && !tr.partialPrs.has(`${repo}#${pr}`)) {
          tr.openOrDedup(`merged-unreviewed:${repo}#${tk}`, "merge_hold", ts, {
            repo,
            tk,
            pr,
            head,
            default: "keep open",
            reason: `merged with verdict ${vEv || "none"}`
          })
        }
      }
    } else if (ev === "pr_closed" && repo && pr !== null) {
      tr.settledPrs.add(`${repo}#${pr}`)
      tr.withdrawPr(repo, pr, "moot_closed", ts)
    } else if (TICKET_CLOSED_EVS.has(ev) && repo && tk !== null) {
      tr.closedTickets.add(`${repo}#${tk}`)
      tr.withdrawTicket(repo, tk, "moot_ticket_closed", ts)
    } else if ((ev === "merge_held" || ev === "merge_hold") && repo && pr !== null) {
      const rsn = nonempty(d.reason) ?? "held"
      if (rsn.toLowerCase() !== "head moved") {
        tr.openOrDedup(`merge-hold:${repo}#${pr}`, "merge_hold", ts, {
          repo,
          tk,
          pr,
          head,
          reason: rsn,
          ...CARD_DEFAULTS.merge_hold
        })
      }
    } else if (ev === "round_cap" && repo && pr !== null) {
      tr.openOrDedup(`round-cap:${repo}#${pr}`, "round_cap", ts, {
        repo,
        tk,
        pr,
        head,
        ...CARD_DEFAULTS.round_cap
      })
    } else if (
      (ev === "gate_cap_waived" || ev === "round_cap_extended" || ev === "recut") &&
      repo &&
      pr !== null
    ) {
      tr.withdraw(
        `round-cap:${repo}#${pr}`,
        ev === "recut" ? "moot_recut" : "moot_waived",
        ts,
        { clearSettled: true }
      )
    } else if (ev === "close_failed" && repo && tk !== null) {
      tr.openOrDedup(`close-failed:${repo}#${tk}`, "close_failed", ts, {
        repo,
        tk,
        pr,
        head,
        default: "keep open",
        reason: nonempty(d.check)
      })
    } else if (ev === "experiment_needs_click") {
      const exp = nonempty(d.experiment)
      if (exp) {
        tr.openOrDedup(`promote-click:${exp}`, "promote_click", ts, { default: "leave" })
      }
    } else if (ev === "experiment_promoted" || ev === "experiment_undone") {
      const exp = nonempty(d.experiment)
      if (exp) tr.withdraw(`promote-click:${exp}`, "moot_experiment_settled", ts)
    } else if (
      (ev === "decision_queued" || ev === "decision_raised") &&
      subj &&
      isEligibleSubject(subj)
    ) {
      tr.openSubject(subj, ts, {
        cat_hint: d.category ?? kind,
        use_hint_reason: true,
        repo,
        tk,
        pr,
        head,
        reopen: Boolean(d.reopen),
        recorded_raise: ev === "decision_raised",
        ...cardKw(d)
      })
    } else if (
      (ev === "decision" ||
        ev === "decision_answered" ||
        ev === "decision_cleared" ||
        ev === "decision_expired" ||
        ev === "decision_queue_cleared") &&
      subj
    ) {
      const cid = canonicalSubject(subj, repos, tr.prToTicket)[0]
      const rsn =
        ev === "decision" || ev === "decision_answered"
          ? "answered"
          : ev === "decision_expired"
            ? "expired"
            : "cleared"
      tr.withdraw(cid, rsn, ts, {
        answer: nonempty(d.answer),
        by: nonempty(d.by),
        rememberSettled: true,
        recordedAnswer: ev === "decision" || ev === "decision_answered"
      })
    } else if (ev === "approval_wait_started" && subj && isEligibleSubject(subj)) {
      tr.openSubject(subj, ts, {
        fallback_cat: "approval",
        title: nonempty(d.title) ?? `Approval needed: ${subj}`,
        why: nonempty(d.why) ?? "Waiting for explicit approval.",
        default: "hold",
        options: ["approve", "hold", "close"],
        owner: nonempty(d.owner) ?? "shyam"
      })
    } else if (ev === "approval_wait_ended" && subj) {
      const cid = canonicalSubject(subj, repos, tr.prToTicket)[0]
      tr.withdraw(cid, "answered", ts, { rememberSettled: true, recordedAnswer: true })
    } else if ((ev === "alarm_raised" || ev === "alarm_withdrawn") && subj && isEligibleSubject(subj)) {
      if (ev === "alarm_withdrawn") {
        const [cid, h] = canonicalSubject(subj, repos, tr.prToTicket)
        tr.withdrawAlarm(cid, subj, nonempty(d.reason) ?? "healed", ts, h.pr ?? null)
      } else {
        tr.openSubject(subj, ts, {
          require_hint: true,
          use_hint_reason: true,
          group: nonempty(d.group),
          alarm_contributor: subj
        })
      }
    } else if (ev === "board_cli" && subj && isEligibleSubject(subj)) {
      const verb = d.verb as string
      const cd: UnknownRecord = isRecord(d.card) ? d.card : {}
      const cid = canonicalSubject(subj, repos, tr.prToTicket)[0]
      if (verb === "remove") {
        tr.withdraw(cid, "cleared", ts, { rememberSettled: true })
      } else if (verb === "raise" && String(cd.kind ?? "").toLowerCase() !== "info") {
        tr.openSubject(subj, ts, {
          cat_hint: cd.category,
          reopen: tr.settled.get(cid)?.[0] === "cleared",
          ...cardKw(cd)
        })
      } else if (verb === "patch" && tr.openCards.has(cid)) {
        if (String(cd.kind ?? "").toLowerCase() === "info") {
          tr.withdraw(cid, "changed_to_info", ts)
          continue
        }
        const rec = tr.openCards.get(cid)!
        if (Object.prototype.hasOwnProperty.call(cd, "options")) {
          rec.options = [...(normOptions(cd.options)[0] ?? [])]
        }
        if (Object.prototype.hasOwnProperty.call(cd, "deadline")) {
          rec.deadline = finite(cd.deadline)
        }
        const newOwner = nonempty(cd.owner)
        if (newOwner !== null) {
          const [b, o] = boardAndOwner(cid, rec.repo, newOwner, subj)
          rec.board = b
          rec.owner = o
        }
        for (const f of ["title", "why", "group", "default"] as const) {
          const v = nonempty(cd[f])
          if (v !== null) rec[f] = v
        }
      }
    }
  }

  return tr.finalize(now, boardFilter, unk)
}

function iterMapRepoNum(
  raw: unknown,
  numField: "pr" | "ticket"
): Array<readonly [string, number, UnknownRecord]> {
  const out: Array<readonly [string, number, UnknownRecord]> = []
  const pushEntry = (kStr: string, v: unknown) => {
    if (!isRecord(v)) return
    const r = asString(v.repo)
    const n = typeof v[numField] === "number" ? (v[numField] as number) : null
    if (r && n !== null) {
      out.push([r, n, v])
      return
    }
    const parts = rsplit1(kStr, "#")
    if (parts.length === 2 && /^[0-9]+$/.test(parts[1])) {
      out.push([parts[0], Number.parseInt(parts[1], 10), v])
    }
  }
  if (raw instanceof Map) {
    for (const [k, v] of raw.entries()) {
      const kStr = Array.isArray(k) ? `${String(k[0])}#${String(k[1])}` : String(k)
      pushEntry(kStr, v)
    }
  } else if (isRecord(raw)) {
    for (const [k, v] of Object.entries(raw)) {
      pushEntry(k, v)
    }
  }
  return out
}

const asString = (v: unknown): string | null =>
  typeof v === "string" && v.length > 0 ? v : null

function applyJournalState(
  st: UnknownRecord,
  repos: RepoIndex,
  now: number | null,
  boardFilter: string | null
): AskState {
  const tr = new Tracker(repos)
  const unk: Array<UnknownRecord> = Array.isArray(st.unknown)
    ? [...(st.unknown as Array<UnknownRecord>)]
    : []

  for (const [repo, tk, tv] of iterMapRepoNum(st.tickets, "ticket")) {
    if (tv.stage === "closed" || tv.stage === "abandoned") {
      tr.closedTickets.add(`${repo}#${tk}`)
    }
  }
  for (const [repo, pr] of iterMapRepoNum(st.closed_prs, "pr")) {
    tr.settledPrs.add(`${repo}#${pr}`)
  }
  for (const [repo, pr, pv] of iterMapRepoNum(st.merged_prs, "pr")) {
    tr.settledPrs.add(`${repo}#${pr}`)
    const tk = typeof pv.ticket === "number" ? pv.ticket : null
    if (tk !== null) {
      tr.prToTicket.set(`${repo}#${pr}`, tk)
      const mts = Number(pv.merged_ts || 0.0)
      if (pv.partial) {
        tr.openOrDedup(`partial:${repo}#${tk}`, "partial_ticket", mts, {
          repo,
          tk,
          pr,
          head: asString(pv.head),
          ...CARD_DEFAULTS.partial_ticket
        })
      } else if (pv.gate !== "PASS") {
        tr.openOrDedup(`merged-unreviewed:${repo}#${tk}`, "merge_hold", mts, {
          repo,
          tk,
          pr,
          head: asString(pv.head),
          default: "keep open"
        })
      }
    }
  }
  for (const [repo, pr, pv] of iterMapRepoNum(st.open_prs, "pr")) {
    const tk = typeof pv.ticket === "number" ? pv.ticket : null
    const head = asString(pv.head)
    const ts = Number(pv.last_ts || 0.0)
    if (tk !== null) tr.prToTicket.set(`${repo}#${pr}`, tk)
    const hr = nonempty(pv.held_reason)
    if (hr && hr.toLowerCase() !== "head moved") {
      tr.openOrDedup(`merge-hold:${repo}#${pr}`, "merge_hold", ts, {
        repo,
        tk,
        pr,
        head,
        reason: hr,
        ...CARD_DEFAULTS.merge_hold
      })
    }
    if (pv.round_cap) {
      tr.openOrDedup(`round-cap:${repo}#${pr}`, "round_cap", ts, {
        repo,
        tk,
        pr,
        head,
        ...CARD_DEFAULTS.round_cap
      })
    }
  }
  if (isRecord(st.decisions)) {
    for (const [subj, dv] of Object.entries(st.decisions)) {
      if (!isEligibleSubject(subj.trim()) || !isRecord(dv)) continue
      const status = typeof dv.status === "string" ? dv.status : "pending"
      if (status === "answered" || status === "cleared" || status === "expired") {
        tr.withdraw(canonicalSubject(subj, repos, tr.prToTicket)[0], status, Number(dv.resolved_ts || 0.0), {
          answer: (dv.answer as string | null) ?? null,
          by: (dv.by as string | null) ?? null,
          rememberSettled: true,
          recordedAnswer: status === "answered"
        })
      } else if (status === "pending") {
        tr.openSubject(subj, Number(dv.since_ts || 0.0), {
          title: (dv.title as string | null) ?? null,
          default: (dv.default as string | null) ?? null,
          deadline: (dv.deadline as number | null) ?? null,
          owner: (dv.owner as string | null) ?? null
        })
      }
    }
  }
  return tr.finalize(now, boardFilter, unk)
}

function emptyError(reason: string): AskState {
  return {
    cards: [],
    by_board: { decisions: [], owner: [] },
    withdrawn: [],
    deduped: [],
    events: [],
    unknown: [{ index: null, event: null, reason }]
  }
}

export function evaluate(state: unknown, opts?: EvaluateOptions): AskState {
  const nowArg = opts?.now
  const board = opts?.board ?? null
  let effNow = nowArg !== undefined && nowArg !== null ? finite(nowArg) : null
  if (nowArg !== undefined && nowArg !== null && effNow === null) {
    return emptyError("bad_now")
  }
  if (board !== null && board !== "decisions" && board !== "owner") {
    return emptyError("bad_board")
  }
  if (typeof state === "string" || state instanceof Uint8Array) {
    return emptyError("bad_state")
  }

  let rawEvs: unknown
  let extraR: unknown = null
  if (isRecord(state)) {
    if (
      "now" in state &&
      effNow === null &&
      state.now !== undefined &&
      state.now !== null
    ) {
      effNow = finite(state.now)
      if (effNow === null) return emptyError("bad_now")
    }
    if (
      !("events" in state) &&
      !("rows" in state) &&
      "open_prs" in state &&
      "merged_prs" in state &&
      "tickets" in state &&
      "decisions" in state
    ) {
      return applyJournalState(state, new RepoIndex(state.repos), effNow, board)
    }
    rawEvs = "events" in state ? state.events : state.rows
    extraR = isRecord(state.repos) ? state.repos : null
  } else if (Array.isArray(state) || isSeq(state)) {
    rawEvs = state
  } else {
    return emptyError("bad_state")
  }

  if (
    rawEvs === undefined ||
    rawEvs === null ||
    typeof rawEvs === "string" ||
    rawEvs instanceof Uint8Array ||
    isRecord(rawEvs) ||
    (!Array.isArray(rawEvs) && !isSeq(rawEvs))
  ) {
    return emptyError("bad_state")
  }

  const initialUnk =
    isRecord(state) && Array.isArray(state.unknown)
      ? (state.unknown as ReadonlyArray<UnknownRecord>)
      : []
  return applyEvents(rawEvs as Iterable<unknown>, new RepoIndex(extraR), effNow, board, initialUnk)
}

export function cards(state: unknown, opts?: CardsOptions): ReadonlyArray<Card> {
  const res = evaluate(state, opts)
  if (opts?.unknown) opts.unknown.push(...res.unknown)
  return res.cards
}

export const evaluateEffect = (state: unknown, opts?: EvaluateOptions): Effect.Effect<AskState> =>
  Effect.sync(() => evaluate(state, opts))

export const cardsEffect = (
  state: unknown,
  opts?: CardsOptions
): Effect.Effect<ReadonlyArray<Card>> => Effect.sync(() => cards(state, opts))
