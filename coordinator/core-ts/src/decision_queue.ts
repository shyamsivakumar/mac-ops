import { existsSync, statSync } from "node:fs"
import path from "node:path"
import { Effect } from "effect"
import { JOURNAL_SCHEMA_VERSION, type JournalEvent } from "./events.generated"
import { appendEvent, readJournal } from "./journal"
import { journalTargetFile } from "./shell"
import { atomicWriteJsonSync, expandHome, isRecord, listJournalFilesSync, parseIsoTs, readJsonRecordSync, sOpt, type UnknownRecord } from "./util"

export const DEFAULT_DECISION_QUEUE_PATH = "~/.local/state/coordinator/decision-queue.json"
export const DEFAULT_DECISION_JOURNAL_DIR = "~/.local/state/coordinator/journal"

export const IRREVERSIBLE_CATEGORIES: ReadonlySet<string> = new Set([
  "merge_hold", "spend", "permissions", "delete_data", "merge_authority", "deny_rules", "force_push", "ascend"
])
export const CATEGORY_ALIASES: Readonly<Record<string, string>> = {
  merge_holds: "merge_hold", deleting_data: "delete_data", permission: "permissions", deny_rule: "deny_rules"
}

export interface DecisionQueueEntry {
  readonly subject: string; readonly category: string; readonly title: string; readonly default: string
  readonly deadline: number; readonly enqueued_at: number; readonly prior_ts: number | null
  readonly group: string; readonly options: ReadonlyArray<string>
}
export interface DecisionQueueState { readonly items: Record<string, DecisionQueueEntry> }
export interface DecisionRecord { readonly subject: string; readonly answer: string; readonly by: string; readonly source: string; readonly time: number; readonly ts: number }
export interface DecisionQueueOptions { readonly queuePath?: string; readonly journalDir?: string; readonly now?: number | string; readonly once?: boolean }
export interface EnqueueResult { readonly status: "queued" | "duplicate" | "answered"; readonly item: DecisionQueueEntry }

export const resolveQueuePath = (queuePath?: string): string => expandHome(queuePath ?? process.env.COORD_DECISION_QUEUE ?? DEFAULT_DECISION_QUEUE_PATH)
export const resolveJournalPath = (journalDir?: string): string => expandHome(journalDir ?? process.env.COORD_JOURNAL_DIR ?? DEFAULT_DECISION_JOURNAL_DIR)

/** Parse an epoch seconds number/string or ISO-8601 timestamp into positive UTC epoch seconds. */
export function parseDecisionTs(val: unknown): number {
  if (typeof val === "boolean" || val === null || val === undefined) throw new Error(`invalid timestamp: ${String(val)}`)
  let ts: number | null = null
  if (typeof val === "number") ts = val
  else if (typeof val === "string") {
    const raw = sOpt(val)
    if (raw === null) throw new Error(`invalid timestamp: ${JSON.stringify(val)}`)
    ts = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(raw) ? Number(raw) : parseIsoTs(raw)
  } else throw new Error(`invalid timestamp: ${JSON.stringify(val)}`)
  if (ts === null || !Number.isFinite(ts) || ts <= 0) throw new Error(`invalid timestamp: ${JSON.stringify(val)}`)
  return ts
}

/** Validate and normalize a decision queue input item. */
export function validateDecisionItem(item: unknown, nowTs: number): DecisionQueueEntry {
  if (!isRecord(item)) throw new Error("decision item must be an object")
  const subj = "subject" in item ? item.subject : item.id
  if (typeof subj !== "string" || !subj.trim() || subj.includes("\0")) throw new Error("decision subject must be a non-empty string")
  const rawCat = "irreversible" in item && item.irreversible !== true ? null : sOpt("category" in item ? item.category : item.kind)
  const norm = rawCat ? rawCat.toLowerCase().replace(/[\s-]+/g, "_") : ""
  const cat = CATEGORY_ALIASES[norm] ?? norm
  const dval = sOpt(item.default)
  if (!IRREVERSIBLE_CATEGORIES.has(cat) || dval === null) throw new Error(`refused decision ${JSON.stringify(subj)}: irreversible category and default required`)
  const deadline = parseDecisionTs(item.deadline)
  if (item.title !== undefined && item.title !== null && typeof item.title !== "string") throw new Error("invalid decision title or options")
  const options: Array<string> = []
  if (item.options !== undefined && item.options !== null) {
    if (!Array.isArray(item.options)) throw new Error("invalid decision title or options")
    for (const o of item.options) { const clean = sOpt(o); if (clean === null) throw new Error("invalid decision title or options"); options.push(clean) }
  }
  return { subject: subj, category: cat, title: sOpt(item.title) ?? subj, default: dval, deadline, enqueued_at: nowTs, prior_ts: null, group: sOpt(item.group) ?? cat, options }
}

function readQueueState(qpath: string): { items: Record<string, UnknownRecord> } {
  if (!existsSync(qpath)) return { items: {} }
  const parsed = readJsonRecordSync(qpath)
  if (!parsed || !isRecord(parsed.items)) throw new Error("corrupt decision queue")
  return { items: { ...parsed.items } as Record<string, UnknownRecord> }
}

async function readDecisionEvents(journalPath: string): Promise<ReadonlyArray<JournalEvent>> {
  if (!existsSync(journalPath)) return []
  try { if (statSync(journalPath).isDirectory() && listJournalFilesSync(journalPath).length === 0) return [] } catch { return [] }
  return (await Effect.runPromise(readJournal(journalPath))).events
}

const findLatestDecision = (events: ReadonlyArray<JournalEvent>, subject: string): DecisionRecord | null => {
  if (!subject.trim()) return null
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const ev = events[i]!
    if (ev.event !== "decision" || !isRecord(ev.data) || ev.data.subject !== subject) continue
    const answer = sOpt(ev.data.answer), by = sOpt(ev.data.by), source = sOpt(ev.data.source)
    if (answer && by && source) return { subject, answer, by, source, time: ev.ts, ts: ev.ts }
  }
  return null
}

const decisionIsFresh = (rec: DecisionRecord | null, entry: UnknownRecord): boolean =>
  Boolean(rec && (entry.prior_ts === null || entry.prior_ts === undefined || (typeof entry.prior_ts === "number" && rec.ts > entry.prior_ts)))

const decisionChoiceAllowed = (entry: UnknownRecord, choice: string, nowTs: number): boolean => {
  const clean = sOpt(choice)
  if (!clean) return false
  const opts = Array.isArray(entry.options) ? entry.options : []
  return (opts.length === 0 || opts.includes(clean)) && typeof entry.deadline === "number" && Number.isFinite(entry.deadline) && entry.deadline > 0 && nowTs < entry.deadline
}

const emitJournalEvent = (jdir: string, event: JournalEvent) => Effect.runPromise(appendEvent(journalTargetFile(jdir, event.ts), event))

/** Enqueue an irreversible decision item atomically and emit decision_queued on new items. */
export async function enqueue(item: unknown, opts?: DecisionQueueOptions): Promise<EnqueueResult> {
  const nowTs = opts?.now !== undefined ? parseDecisionTs(opts.now) : Date.now() / 1000
  let rec = validateDecisionItem(item, nowTs)
  const qpath = resolveQueuePath(opts?.queuePath), jdir = resolveJournalPath(opts?.journalDir), state = readQueueState(qpath)

  if (opts?.once) {
    const events = await readDecisionEvents(jdir)
    const answered = events.some((ev) =>
      (ev.event === "decision_answered" && ev.actor === "coordq" && ev.item === rec.subject) ||
      (ev.event === "decision" && isRecord(ev.data) && ev.data.subject === rec.subject && sOpt(ev.data.answer) && sOpt(ev.data.by) && sOpt(ev.data.source))
    )
    if (answered) return { status: "answered", item: rec }
  }
  if (Object.prototype.hasOwnProperty.call(state.items, rec.subject)) {
    const existing = state.items[rec.subject]
    if (!isRecord(existing)) throw new Error(`corrupt entry for ${rec.subject}`)
    if (opts?.once && existing.title !== rec.title) {
      state.items[rec.subject] = { ...existing, title: rec.title }
      atomicWriteJsonSync(qpath, state, { mode: 0o600, indent: 2, trailingNewline: true })
    }
    return { status: "duplicate", item: { ...(state.items[rec.subject] as unknown as DecisionQueueEntry) } }
  }
  if (!opts?.once) {
    const prior = findLatestDecision(await readDecisionEvents(jdir), rec.subject)
    if (prior) rec = { ...rec, prior_ts: prior.ts }
  }
  state.items[rec.subject] = rec as unknown as UnknownRecord
  atomicWriteJsonSync(qpath, state, { mode: 0o600, indent: 2, trailingNewline: true })
  await emitJournalEvent(jdir, {
    v: JOURNAL_SCHEMA_VERSION, ts: nowTs, event: "decision_queued", actor: "decision_queue", item: rec.subject, kind: rec.category,
    data: { subject: rec.subject, category: rec.category, title: rec.title, default: rec.default, deadline: rec.deadline, ...(rec.options.length > 0 ? { options: [...rec.options] } : {}) }
  })
  return { status: "queued", item: rec }
}

/** Return pending decision queue items keyed by subject. */
export function pending(opts?: DecisionQueueOptions): Record<string, DecisionQueueEntry> {
  return readQueueState(resolveQueuePath(opts?.queuePath)).items as unknown as Record<string, DecisionQueueEntry>
}

/** Answer a pending decision item, persist decision + decision_queue_cleared events, and clear it from the queue. */
export async function answer(subject: string, choice?: string | null, opts?: DecisionQueueOptions): Promise<DecisionRecord | null> {
  if (typeof subject !== "string" || !subject.trim()) return null
  const nowTs = opts?.now !== undefined ? parseDecisionTs(opts.now) : Date.now() / 1000
  const qpath = resolveQueuePath(opts?.queuePath), jdir = resolveJournalPath(opts?.journalDir)
  let rec = findLatestDecision(await readDecisionEvents(jdir), subject)
  if ((rec === null && (choice === undefined || choice === null)) || !existsSync(qpath)) return choice === undefined || choice === null ? rec : null
  const state = readQueueState(qpath), entry = state.items[subject]
  if (!isRecord(entry)) return choice === undefined || choice === null ? rec : null

  if (choice !== undefined && choice !== null && !decisionIsFresh(rec, entry)) {
    if (!decisionChoiceAllowed(entry, choice, nowTs)) return null
    const cleanChoice = sOpt(choice)!
    await emitJournalEvent(jdir, {
      v: JOURNAL_SCHEMA_VERSION, ts: nowTs, event: "decision", actor: "decision_queue", item: subject,
      data: { subject, answer: cleanChoice, by: "shyam", source: "decision_queue" }
    })
    rec = { subject, answer: cleanChoice, by: "shyam", source: "decision_queue", time: nowTs, ts: nowTs }
  }
  if (!decisionIsFresh(rec, entry) || !rec) return null
  delete state.items[subject]
  atomicWriteJsonSync(qpath, state, { mode: 0o600, indent: 2, trailingNewline: true })
  await emitJournalEvent(jdir, {
    v: JOURNAL_SCHEMA_VERSION, ts: nowTs, event: "decision_queue_cleared", actor: "decision_queue", item: subject,
    kind: typeof entry.category === "string" ? entry.category : null,
    data: { subject, answer: rec.answer, by: rec.by, source: rec.source }
  })
  return rec
}
