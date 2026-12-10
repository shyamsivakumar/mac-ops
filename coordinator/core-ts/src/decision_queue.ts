import { closeSync, existsSync, fsyncSync, mkdirSync, openSync, readdirSync, readFileSync, renameSync, statSync, unlinkSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import { Effect } from "effect"
import { JOURNAL_SCHEMA_VERSION, type JournalEvent } from "./events.generated"
import { appendEvent, readJournal } from "./journal"
import { journalTargetFile } from "./shell"
import { isRecord, sOpt, type UnknownRecord } from "./util"

export const DEFAULT_DECISION_QUEUE_PATH = "~/.local/state/coordinator/decision-queue.json"
export const DEFAULT_DECISION_JOURNAL_DIR = "~/.local/state/coordinator/journal"

export const IRREVERSIBLE_CATEGORIES: ReadonlySet<string> = new Set([
  "merge_hold",
  "spend",
  "permissions",
  "delete_data",
  "merge_authority",
  "deny_rules",
  "force_push",
  "ascend",
])

export const CATEGORY_ALIASES: Readonly<Record<string, string>> = {
  merge_holds: "merge_hold",
  deleting_data: "delete_data",
  permission: "permissions",
  deny_rule: "deny_rules",
}

export interface DecisionQueueEntry {
  readonly subject: string
  readonly category: string
  readonly title: string
  readonly default: string
  readonly deadline: number
  readonly enqueued_at: number
  readonly prior_ts: number | null
  readonly group: string
  readonly options: ReadonlyArray<string>
}

export interface DecisionQueueState {
  readonly items: Record<string, DecisionQueueEntry>
}

export interface DecisionRecord {
  readonly subject: string
  readonly answer: string
  readonly by: string
  readonly source: string
  readonly time: number
  readonly ts: number
}

export interface DecisionQueueOptions {
  readonly queuePath?: string
  readonly journalDir?: string
  readonly now?: number | string
  readonly once?: boolean
}

export interface EnqueueResult {
  readonly status: "queued" | "duplicate" | "answered"
  readonly item: DecisionQueueEntry
}

function expandHome(p: string): string {
  if (p === "~") return os.homedir()
  if (p.startsWith("~/")) return path.join(os.homedir(), p.slice(2))
  return p
}

export function resolveQueuePath(queuePath?: string): string {
  return expandHome(queuePath ?? process.env.COORD_DECISION_QUEUE ?? DEFAULT_DECISION_QUEUE_PATH)
}

export function resolveJournalPath(journalDir?: string): string {
  return expandHome(journalDir ?? process.env.COORD_JOURNAL_DIR ?? DEFAULT_DECISION_JOURNAL_DIR)
}

function isPositiveFinite(val: unknown): val is number {
  return typeof val === "number" && Number.isFinite(val) && val > 0
}

/** Parse an epoch seconds number/string or ISO-8601 timestamp into positive UTC epoch seconds. */
export function parseDecisionTs(val: unknown): number {
  if (typeof val === "boolean" || val === null || val === undefined) {
    throw new Error(`invalid timestamp: ${String(val)}`)
  }
  let ts: number
  if (typeof val === "number") {
    ts = val
  } else if (typeof val === "string") {
    const raw = sOpt(val)
    if (raw === null) throw new Error(`invalid timestamp: ${JSON.stringify(val)}`)
    if (/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(raw)) {
      ts = Number(raw)
    } else {
      const withT = raw.includes(" ") && !raw.includes("T") ? raw.replace(" ", "T") : raw
      const norm = withT.includes("T") && !/(?:[zZ]|[+-]\d{2}(?::?\d{2})?)$/.test(withT) ? `${withT}Z` : withT
      const ms = Date.parse(norm)
      ts = ms / 1000
    }
  } else {
    throw new Error(`invalid timestamp: ${JSON.stringify(val)}`)
  }
  if (!Number.isFinite(ts) || ts <= 0) {
    throw new Error(`invalid timestamp: ${JSON.stringify(val)}`)
  }
  return ts
}

/** Validate and normalize a decision queue input item. */
export function validateDecisionItem(item: unknown, nowTs: number): DecisionQueueEntry {
  if (!isRecord(item)) throw new Error("decision item must be an object")
  const subj = "subject" in item ? item.subject : item.id
  if (typeof subj !== "string" || !subj.trim() || subj.includes("\0")) {
    throw new Error("decision subject must be a non-empty string")
  }
  const rawCat = "irreversible" in item && item.irreversible !== true
    ? null
    : sOpt("category" in item ? item.category : item.kind)
  const norm = rawCat ? rawCat.toLowerCase().replace(/[\s-]+/g, "_") : ""
  const cat = CATEGORY_ALIASES[norm] ?? norm
  const dval = sOpt(item.default)
  if (!IRREVERSIBLE_CATEGORIES.has(cat) || dval === null) {
    throw new Error(`refused decision ${JSON.stringify(subj)}: irreversible category and default required`)
  }
  const deadline = parseDecisionTs(item.deadline)
  const rawTitle = item.title
  const rawOpts = item.options
  if (rawTitle !== undefined && rawTitle !== null && typeof rawTitle !== "string") {
    throw new Error("invalid decision title or options")
  }
  const options: Array<string> = []
  if (rawOpts !== undefined && rawOpts !== null) {
    if (!Array.isArray(rawOpts)) throw new Error("invalid decision title or options")
    for (const o of rawOpts) {
      const clean = sOpt(o)
      if (clean === null) throw new Error("invalid decision title or options")
      options.push(clean)
    }
  }
  return {
    subject: subj,
    category: cat,
    title: sOpt(rawTitle) ?? subj,
    default: dval,
    deadline,
    enqueued_at: nowTs,
    prior_ts: null,
    group: sOpt(item.group) ?? cat,
    options,
  }
}

function readQueueState(qpath: string): { items: Record<string, UnknownRecord> } {
  if (!existsSync(qpath)) return { items: {} }
  const parsed: unknown = JSON.parse(readFileSync(qpath, "utf8"))
  if (!isRecord(parsed) || !isRecord(parsed.items)) {
    throw new Error("corrupt decision queue")
  }
  return { items: { ...parsed.items } as Record<string, UnknownRecord> }
}

function atomicWriteJson(targetPath: string, payload: UnknownRecord): void {
  const dir = path.dirname(targetPath)
  mkdirSync(dir, { recursive: true })
  const tmpPath = path.join(dir, `.${path.basename(targetPath)}.${process.pid}.${Date.now()}.${Math.random().toString(36).slice(2, 8)}.tmp`)
  let fd: number | null = null
  try {
    fd = openSync(tmpPath, "w", 0o600)
    writeFileSync(fd, `${JSON.stringify(payload, null, 2)}\n`, "utf8")
    fsyncSync(fd)
    closeSync(fd)
    fd = null
    renameSync(tmpPath, targetPath)
  } catch (err) {
    if (fd !== null) {
      try { closeSync(fd) } catch {}
    }
    try { unlinkSync(tmpPath) } catch {}
    throw err
  }
}

async function readDecisionEvents(journalPath: string): Promise<ReadonlyArray<JournalEvent>> {
  if (!existsSync(journalPath)) return []
  try {
    if (statSync(journalPath).isDirectory()) {
      const hasEvents = readdirSync(journalPath).some((n) => n.startsWith("events-") && n.endsWith(".jsonl"))
      if (!hasEvents) return []
    }
  } catch {
    return []
  }
  const res = await Effect.runPromise(readJournal(journalPath))
  return res.events
}

async function latestDecision(subject: string, journalPath: string): Promise<DecisionRecord | null> {
  if (!subject.trim()) return null
  const events = await readDecisionEvents(journalPath)
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const ev = events[i]!
    if (ev.event !== "decision" || !isRecord(ev.data) || ev.data.subject !== subject) continue
    const answer = sOpt(ev.data.answer)
    const by = sOpt(ev.data.by)
    const source = sOpt(ev.data.source)
    if (answer && by && source) {
      return { subject, answer, by, source, time: ev.ts, ts: ev.ts }
    }
  }
  return null
}

async function wasAnswered(subject: string, journalPath: string): Promise<boolean> {
  const events = await readDecisionEvents(journalPath)
  for (const ev of events) {
    if (ev.event === "decision_answered" && ev.actor === "coordq" && ev.item === subject) return true
    if (ev.event === "decision" && isRecord(ev.data) && ev.data.subject === subject) {
      if (sOpt(ev.data.answer) && sOpt(ev.data.by) && sOpt(ev.data.source)) return true
    }
  }
  return false
}

function decisionIsFresh(rec: DecisionRecord | null, entry: UnknownRecord): boolean {
  if (!rec) return false
  const priorTs = entry.prior_ts
  return priorTs === null || priorTs === undefined || (typeof priorTs === "number" && rec.ts > priorTs)
}

function decisionChoiceAllowed(entry: UnknownRecord, choice: string, nowTs: number): boolean {
  const clean = sOpt(choice)
  if (!clean) return false
  const opts = Array.isArray(entry.options) ? entry.options : []
  if (opts.length > 0 && !opts.includes(clean)) return false
  return isPositiveFinite(entry.deadline) && nowTs < entry.deadline
}

async function emitJournalEvent(journalPath: string, event: JournalEvent): Promise<void> {
  const target = journalTargetFile(journalPath, event.ts)
  await Effect.runPromise(appendEvent(target, event))
}

/** Enqueue an irreversible decision item atomically and emit decision_queued on new items. */
export async function enqueue(item: unknown, opts?: DecisionQueueOptions): Promise<EnqueueResult> {
  const nowTs = opts?.now !== undefined ? parseDecisionTs(opts.now) : Date.now() / 1000
  let rec = validateDecisionItem(item, nowTs)
  const qpath = resolveQueuePath(opts?.queuePath)
  const jdir = resolveJournalPath(opts?.journalDir)
  const state = readQueueState(qpath)

  if (opts?.once && (await wasAnswered(rec.subject, jdir))) {
    return { status: "answered", item: rec }
  }

  if (Object.prototype.hasOwnProperty.call(state.items, rec.subject)) {
    const existing = state.items[rec.subject]
    if (!isRecord(existing)) throw new Error(`corrupt entry for ${rec.subject}`)
    if (opts?.once && existing.title !== rec.title) {
      state.items[rec.subject] = { ...existing, title: rec.title }
      atomicWriteJson(qpath, state)
    }
    return { status: "duplicate", item: { ...(state.items[rec.subject] as unknown as DecisionQueueEntry) } }
  }

  if (!opts?.once) {
    const prior = await latestDecision(rec.subject, jdir)
    if (prior) rec = { ...rec, prior_ts: prior.ts }
  }

  state.items[rec.subject] = rec as unknown as UnknownRecord
  atomicWriteJson(qpath, state)

  await emitJournalEvent(jdir, {
    v: JOURNAL_SCHEMA_VERSION,
    ts: nowTs,
    event: "decision_queued",
    actor: "decision_queue",
    item: rec.subject,
    kind: rec.category,
    data: {
      subject: rec.subject,
      category: rec.category,
      title: rec.title,
      default: rec.default,
      deadline: rec.deadline,
      ...(rec.options.length > 0 ? { options: [...rec.options] } : {}),
    },
  })

  return { status: "queued", item: rec }
}

/** Return pending decision queue items keyed by subject. */
export function pending(opts?: DecisionQueueOptions): Record<string, DecisionQueueEntry> {
  const qpath = resolveQueuePath(opts?.queuePath)
  return readQueueState(qpath).items as unknown as Record<string, DecisionQueueEntry>
}

/** Answer a pending decision item, persist decision + decision_queue_cleared events, and clear it from the queue. */
export async function answer(
  subject: string,
  choice?: string | null,
  opts?: DecisionQueueOptions
): Promise<DecisionRecord | null> {
  if (typeof subject !== "string" || !subject.trim()) return null
  const nowTs = opts?.now !== undefined ? parseDecisionTs(opts.now) : Date.now() / 1000
  const qpath = resolveQueuePath(opts?.queuePath)
  const jdir = resolveJournalPath(opts?.journalDir)
  let rec = await latestDecision(subject, jdir)

  if ((rec === null && (choice === undefined || choice === null)) || !existsSync(qpath)) {
    return choice === undefined || choice === null ? rec : null
  }

  const state = readQueueState(qpath)
  const entry = state.items[subject]
  if (!isRecord(entry)) {
    return choice === undefined || choice === null ? rec : null
  }

  if (choice !== undefined && choice !== null) {
    rec = await latestDecision(subject, jdir)
    if (!decisionIsFresh(rec, entry)) {
      if (!decisionChoiceAllowed(entry, choice, nowTs)) return null
      const cleanChoice = sOpt(choice)!
      await emitJournalEvent(jdir, {
        v: JOURNAL_SCHEMA_VERSION,
        ts: nowTs,
        event: "decision",
        actor: "decision_queue",
        item: subject,
        data: {
          subject,
          answer: cleanChoice,
          by: "shyam",
          source: "decision_queue",
        },
      })
      rec = { subject, answer: cleanChoice, by: "shyam", source: "decision_queue", time: nowTs, ts: nowTs }
    }
  }

  if (!decisionIsFresh(rec, entry) || !rec) return null

  delete state.items[subject]
  atomicWriteJson(qpath, state)

  await emitJournalEvent(jdir, {
    v: JOURNAL_SCHEMA_VERSION,
    ts: nowTs,
    event: "decision_queue_cleared",
    actor: "decision_queue",
    item: subject,
    kind: typeof entry.category === "string" ? entry.category : null,
    data: {
      subject,
      answer: rec.answer,
      by: rec.by,
      source: rec.source,
    },
  })

  return rec
}
