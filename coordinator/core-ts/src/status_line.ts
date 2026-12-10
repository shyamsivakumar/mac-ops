import { existsSync, readFileSync, statSync } from "node:fs"
import path from "node:path"
import { asFinite, cmpStr, expandHome, isRecord, listJournalFilesSync, parseIsoTs, splitLines, type UnknownRecord } from "./util"

const MERGED_EVS = new Set(["merged", "merged_outside_lane", "partial_merged"])
const GATE_OPEN_EVS = new Set(["gate_queued", "gate", "prereview_queued", "pr_opened", "pr_head"])
const ATT_START_EVS = new Set(["attempt_started", "launched", "ticket_started"])
const ATT_END_EVS = new Set(["attempt_ended", "job_ended", "thread_ended", "launch_failed", "run_reaped", "dropped"])
const DEC_CLOSE_EVS = new Set(["decision", "decision_answered", "decision_cleared", "decision_expired"])
const DONE_CARD_STATUS = new Set(["answered", "cleared", "resolved", "closed", "done", "expired"])

export interface OldestWaitingCard { readonly id: string; readonly age_minutes: number }
export interface StatusSnapshot {
  readonly merges: number; readonly open_prs_at_gate: number; readonly round_cap_prs: number
  readonly stalled_attempts: number; readonly blocked_providers: number; readonly unreadable_lines: number
  readonly oldest_waiting_on_shyam: OldestWaitingCard | null
}
export interface StatusLineOptions {
  readonly journalDir?: string; readonly blockedFile?: string; readonly decisionsFile?: string
  readonly now?: number; readonly hours?: number; readonly stallMinutes?: number
}

const loadJson = (filePath: string): unknown => { try { return JSON.parse(readFileSync(filePath, "utf8")) } catch { return null } }

function readBlockedFile(blockedPath: string, now: number): { active: Set<string>; cleared: Set<string> } {
  const raw = loadJson(blockedPath), active = new Set<string>(), cleared = new Set<string>()
  if (!isRecord(raw)) return { active, cleared }
  for (const [key, info] of Object.entries(isRecord(raw.blocked) ? raw.blocked : raw)) {
    if (!key) continue
    const exp = isRecord(info) ? asFinite(info.expires_at) : asFinite(info)
    if (exp !== null && exp > now) active.add(key); else cleared.add(key)
  }
  return { active, cleared }
}

function oldestCard(decisionsPath: string, raisedTs: ReadonlyMap<string, number>, now: number): OldestWaitingCard | null {
  const raw = loadJson(decisionsPath)
  let cards: Array<UnknownRecord> = [], fallbackTs: number | null = null
  if (isRecord(raw)) {
    fallbackTs = parseIsoTs(raw.updated)
    const items = raw.items ?? raw.cards
    if (isRecord(items)) cards = Object.entries(items).filter((e): e is [string, UnknownRecord] => isRecord(e[1])).map(([k, v]) => ({ ...v, id: String(v.id ?? k) }))
    else if (Array.isArray(items)) cards = items.filter(isRecord)
  } else if (Array.isArray(raw)) cards = raw.filter(isRecord)

  const candidates: Array<readonly [number, string]> = []
  if (cards.length > 0) {
    for (const card of cards) {
      const cid = String(card.id ?? "").trim(), status = String(card.status ?? "").trim().toLowerCase()
      if (!cid || DONE_CARD_STATUS.has(status) || card.answered === true || Boolean(card.answer)) continue
      let ts: number | null = null
      for (const k of ["created_at", "createdAt", "ts", "updated_at", "updatedAt"] as const) { const p = parseIsoTs(card[k]); if (p !== null) { ts = p; break } }
      ts ??= raisedTs.get(cid) ?? fallbackTs
      if (ts !== null) candidates.push([ts, cid])
    }
  } else if (raw === null) for (const [cid, ts] of raisedTs.entries()) candidates.push([ts, cid])

  if (candidates.length === 0) return null
  candidates.sort((a, b) => (a[0] !== b[0] ? a[0] - b[0] : cmpStr(a[1], b[1])))
  return { id: candidates[0]![1], age_minutes: Math.max(0, Math.floor((now - candidates[0]![0]) / 60)) }
}

/** Summarize v2 factory status from journal events-*.jsonl, blocked providers, and decisions files. */
export function summarizeStatus(opts?: StatusLineOptions): StatusSnapshot {
  const effNow = opts?.now !== undefined ? opts.now : Date.now() / 1000, cutoff = effNow - (opts?.hours ?? 24.0) * 3600.0, stallSec = (opts?.stallMinutes ?? 120.0) * 60.0
  const jdir = expandHome(opts?.journalDir ?? process.env.COORD_JOURNAL_DIR ?? "~/.local/state/coordinator/journal")
  const blockedFile = expandHome(opts?.blockedFile ?? path.join(process.env.COORDQ_DIR ?? "~/Code/coordinator/queue", "providers-blocked.json"))
  const decisionsFile = expandHome(opts?.decisionsFile ?? process.env.COORDINATOR_DECISIONS ?? "~/Code/coordinator/decisions.json")

  let merges = 0, unreadable = 0
  const gatePrs = new Set<string>(), capPrs = new Set<string>(), activeAtts = new Map<string, number>(), blocked = new Map<string, number>(), raisedDecisions = new Map<string, number>()

  let isDir = false
  try { isDir = existsSync(jdir) && statSync(jdir).isDirectory() } catch {}
  if (isDir) {
    for (const filePath of listJournalFilesSync(jdir)) {
      let content: string; try { content = readFileSync(filePath, "utf8") } catch { continue }
      for (const line of splitLines(content)) {
        if (!line.trim()) continue
        let row: unknown; try { row = JSON.parse(line) } catch { unreadable += 1; continue }
        if (!isRecord(row) || typeof row.event !== "string") { unreadable += 1; continue }
        const ev = row.event, data = isRecord(row.data) ? row.data : {}, ts = parseIsoTs(row.ts), inWindow = ts !== null && cutoff <= ts && ts <= effNow
        const repo = typeof row.repo === "string" ? row.repo : "", pr = typeof row.pr === "number" && Number.isInteger(row.pr) ? row.pr : null
        const pk = repo && pr !== null ? `${repo}#${pr}` : null, att = typeof row.attempt === "string" && row.attempt ? row.attempt : null

        if (MERGED_EVS.has(ev)) { if (inWindow) merges += 1; if (pk) { gatePrs.delete(pk); capPrs.delete(pk) } }
        else if (GATE_OPEN_EVS.has(ev) && pk && inWindow) gatePrs.add(pk)
        else if (ev === "gate_verdict" && pk) { const v = String(data.verdict ?? "").trim().toUpperCase(); if (v === "PASS") gatePrs.delete(pk); else if (v === "FAIL" && inWindow) gatePrs.add(pk) }
        else if (ev === "pr_closed" && pk) { gatePrs.delete(pk); capPrs.delete(pk) }
        else if (ev === "round_cap" && pk) capPrs.add(pk)
        else if ((ev === "round_cap_extended" || ev === "gate_cap_waived") && pk) capPrs.delete(pk)

        if (ATT_START_EVS.has(ev) && att && ts !== null && !activeAtts.has(att)) activeAtts.set(att, ts)
        else if (ATT_END_EVS.has(ev) && att) activeAtts.delete(att)

        const prov = typeof data.provider === "string" ? data.provider : ""
        if (ev === "provider_blocked" && prov) { const exp = asFinite(data.expires_at); if (exp !== null) blocked.set(prov, exp) }
        else if (ev === "provider_unblocked" && prov) blocked.delete(prov)

        const subj = typeof data.subject === "string" ? data.subject : typeof row.item === "string" ? row.item : ""
        if ((ev === "decision_raised" || ev === "decision_shown") && subj && ts !== null && !raisedDecisions.has(subj)) raisedDecisions.set(subj, ts)
        else if (DEC_CLOSE_EVS.has(ev) && subj) raisedDecisions.delete(subj)
      }
    }
  }

  let stalled = 0; for (const started of activeAtts.values()) if (effNow - started >= stallSec) stalled += 1
  const { active: fileActive, cleared: fileCleared } = readBlockedFile(blockedFile, effNow), liveBlocked = new Set<string>(fileActive)
  for (const [prov, exp] of blocked.entries()) if (exp > effNow && !fileCleared.has(prov)) liveBlocked.add(prov)

  return { merges, open_prs_at_gate: gatePrs.size, round_cap_prs: capPrs.size, stalled_attempts: stalled, blocked_providers: liveBlocked.size, unreadable_lines: unreadable, oldest_waiting_on_shyam: oldestCard(decisionsFile, raisedDecisions, effNow) }
}

/** Format a StatusSnapshot into the single-line coordinator footer string. */
export function formatStatusLine(snap: StatusSnapshot): string {
  const oldest = snap.oldest_waiting_on_shyam
  let wait = "none"
  if (oldest?.id) {
    const mins = Math.trunc(oldest.age_minutes || 0), h = Math.floor(mins / 60), r = mins % 60
    wait = `${oldest.id}(${h === 0 ? `${r}m` : r !== 0 ? `${h}h${r}m` : `${h}h`})`
  }
  return `merges=${snap.merges} gate=${snap.open_prs_at_gate} round_cap=${snap.round_cap_prs} stalled=${snap.stalled_attempts} blocked=${snap.blocked_providers} waiting_shyam=${wait} unreadable=${snap.unreadable_lines}`
}
