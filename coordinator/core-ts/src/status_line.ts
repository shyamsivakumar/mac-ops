import { existsSync, readdirSync, readFileSync, statSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import { cmpStr, isRecord, splitLines, type UnknownRecord } from "./util"

const MERGED_EVS: ReadonlySet<string> = new Set(["merged", "merged_outside_lane", "partial_merged"])
const GATE_OPEN_EVS: ReadonlySet<string> = new Set(["gate_queued", "gate", "prereview_queued", "pr_opened", "pr_head"])
const ATT_START_EVS: ReadonlySet<string> = new Set(["attempt_started", "launched", "ticket_started"])
const ATT_END_EVS: ReadonlySet<string> = new Set(["attempt_ended", "job_ended", "thread_ended", "launch_failed", "run_reaped", "dropped"])
const DEC_CLOSE_EVS: ReadonlySet<string> = new Set(["decision", "decision_answered", "decision_cleared", "decision_expired"])
const DONE_CARD_STATUS: ReadonlySet<string> = new Set(["answered", "cleared", "resolved", "closed", "done", "expired"])

export interface OldestWaitingCard {
  readonly id: string
  readonly age_minutes: number
}

export interface StatusSnapshot {
  readonly merges: number
  readonly open_prs_at_gate: number
  readonly round_cap_prs: number
  readonly stalled_attempts: number
  readonly blocked_providers: number
  readonly unreadable_lines: number
  readonly oldest_waiting_on_shyam: OldestWaitingCard | null
}

export interface StatusLineOptions {
  readonly journalDir?: string
  readonly blockedFile?: string
  readonly decisionsFile?: string
  readonly now?: number
  readonly hours?: number
  readonly stallMinutes?: number
}

function expandHome(p: string): string {
  if (p === "~") return os.homedir()
  if (p.startsWith("~/")) return path.join(os.homedir(), p.slice(2))
  return p
}

function finiteNum(val: unknown): number | null {
  return typeof val === "number" && Number.isFinite(val) ? val : null
}

function parseTs(val: unknown): number | null {
  const num = finiteNum(val)
  if (num !== null) return num
  if (typeof val !== "string") return null
  const s = val.trim()
  if (!s) return null
  const withT = s.includes(" ") && !s.includes("T") ? s.replace(" ", "T") : s
  const normalized = withT.includes("T") && !/(?:[zZ]|[+-]\d{2}(?::?\d{2})?)$/.test(withT) ? `${withT}Z` : withT
  const ms = Date.parse(normalized)
  return Number.isFinite(ms) ? ms / 1000 : null
}

function loadJson(filePath: string): unknown {
  try {
    return JSON.parse(readFileSync(filePath, "utf8"))
  } catch {
    return null
  }
}

function readBlockedFile(blockedPath: string, now: number): { active: Set<string>; cleared: Set<string> } {
  const raw = loadJson(blockedPath)
  const active = new Set<string>()
  const cleared = new Set<string>()
  if (!isRecord(raw)) return { active, cleared }
  const entries = isRecord(raw.blocked) ? raw.blocked : raw
  for (const [key, info] of Object.entries(entries)) {
    if (!key) continue
    const exp = isRecord(info) ? finiteNum(info.expires_at) : finiteNum(info)
    if (exp !== null && exp > now) active.add(key)
    else cleared.add(key)
  }
  return { active, cleared }
}

function oldestCard(decisionsPath: string, raisedTs: ReadonlyMap<string, number>, now: number): OldestWaitingCard | null {
  const raw = loadJson(decisionsPath)
  let cards: Array<UnknownRecord> = []
  let fallbackTs: number | null = null

  if (isRecord(raw)) {
    fallbackTs = parseTs(raw.updated)
    const items = raw.items ?? raw.cards
    if (isRecord(items)) {
      cards = Object.entries(items)
        .filter((entry): entry is [string, UnknownRecord] => isRecord(entry[1]))
        .map(([k, v]) => ({ ...v, id: String(v.id ?? k) }))
    } else if (Array.isArray(items)) {
      cards = items.filter(isRecord)
    }
  } else if (Array.isArray(raw)) {
    cards = raw.filter(isRecord)
  }

  const candidates: Array<readonly [number, string]> = []
  if (cards.length > 0) {
    for (const card of cards) {
      const cid = String(card.id ?? "").trim()
      const status = String(card.status ?? "").trim().toLowerCase()
      if (!cid || DONE_CARD_STATUS.has(status) || card.answered === true || Boolean(card.answer)) continue
      let ts: number | null = null
      for (const k of ["created_at", "createdAt", "ts", "updated_at", "updatedAt"] as const) {
        const parsed = parseTs(card[k])
        if (parsed !== null) {
          ts = parsed
          break
        }
      }
      if (ts === null) ts = raisedTs.get(cid) ?? fallbackTs
      if (ts !== null) candidates.push([ts, cid])
    }
  } else if (raw === null) {
    for (const [cid, ts] of raisedTs.entries()) candidates.push([ts, cid])
  }

  if (candidates.length === 0) return null
  candidates.sort((a, b) => (a[0] !== b[0] ? a[0] - b[0] : cmpStr(a[1], b[1])))
  const [oldestTs, oldestId] = candidates[0]!
  return { id: oldestId, age_minutes: Math.max(0, Math.floor((now - oldestTs) / 60)) }
}

/** Summarize v2 factory status from journal events-*.jsonl, blocked providers, and decisions files. */
export function summarizeStatus(opts?: StatusLineOptions): StatusSnapshot {
  const effNow = opts?.now !== undefined ? opts.now : Date.now() / 1000
  const hours = opts?.hours ?? 24.0
  const stallMinutes = opts?.stallMinutes ?? 120.0
  const cutoff = effNow - hours * 3600.0
  const stallSec = stallMinutes * 60.0

  const jdir = expandHome(opts?.journalDir ?? process.env.COORD_JOURNAL_DIR ?? "~/.local/state/coordinator/journal")
  const blockedFile = expandHome(
    opts?.blockedFile ?? path.join(process.env.COORDQ_DIR ?? "~/Code/coordinator/queue", "providers-blocked.json")
  )
  const decisionsFile = expandHome(
    opts?.decisionsFile ?? process.env.COORDINATOR_DECISIONS ?? "~/Code/coordinator/decisions.json"
  )

  let merges = 0
  let unreadable = 0
  const gatePrs = new Set<string>()
  const capPrs = new Set<string>()
  const activeAtts = new Map<string, number>()
  const blocked = new Map<string, number>()
  const raisedDecisions = new Map<string, number>()

  let isDir = false
  try {
    isDir = existsSync(jdir) && statSync(jdir).isDirectory()
  } catch {
    isDir = false
  }

  if (isDir) {
    const files = readdirSync(jdir)
      .filter((name) => name.startsWith("events-") && name.endsWith(".jsonl"))
      .sort()
      .map((name) => path.join(jdir, name))

    for (const filePath of files) {
      let content: string
      try {
        content = readFileSync(filePath, "utf8")
      } catch {
        continue
      }
      for (const line of splitLines(content)) {
        if (!line.trim()) continue
        let row: unknown
        try {
          row = JSON.parse(line)
        } catch {
          unreadable += 1
          continue
        }
        if (!isRecord(row) || typeof row.event !== "string") {
          unreadable += 1
          continue
        }
        const ev = row.event
        const data = isRecord(row.data) ? row.data : {}
        const ts = parseTs(row.ts)
        const inWindow = ts !== null && cutoff <= ts && ts <= effNow
        const repo = typeof row.repo === "string" ? row.repo : ""
        const pr = typeof row.pr === "number" && Number.isInteger(row.pr) ? row.pr : null
        const prKey = repo && pr !== null ? `${repo}#${pr}` : null
        const att = typeof row.attempt === "string" && row.attempt ? row.attempt : null

        if (MERGED_EVS.has(ev)) {
          if (inWindow) merges += 1
          if (prKey) {
            gatePrs.delete(prKey)
            capPrs.delete(prKey)
          }
        } else if (GATE_OPEN_EVS.has(ev) && prKey && inWindow) {
          gatePrs.add(prKey)
        } else if (ev === "gate_verdict" && prKey) {
          const verdict = String(data.verdict ?? "").trim().toUpperCase()
          if (verdict === "PASS") gatePrs.delete(prKey)
          else if (verdict === "FAIL" && inWindow) gatePrs.add(prKey)
        } else if (ev === "pr_closed" && prKey) {
          gatePrs.delete(prKey)
          capPrs.delete(prKey)
        } else if (ev === "round_cap" && prKey) {
          capPrs.add(prKey)
        } else if ((ev === "round_cap_extended" || ev === "gate_cap_waived") && prKey) {
          capPrs.delete(prKey)
        }

        if (ATT_START_EVS.has(ev) && att && ts !== null) {
          if (!activeAtts.has(att)) activeAtts.set(att, ts)
        } else if (ATT_END_EVS.has(ev) && att) {
          activeAtts.delete(att)
        }

        const prov = typeof data.provider === "string" ? data.provider : ""
        if (ev === "provider_blocked" && prov) {
          const exp = finiteNum(data.expires_at)
          if (exp !== null) blocked.set(prov, exp)
        } else if (ev === "provider_unblocked" && prov) {
          blocked.delete(prov)
        }

        const subj = typeof data.subject === "string" ? data.subject : (typeof row.item === "string" ? row.item : "")
        if ((ev === "decision_raised" || ev === "decision_shown") && subj && ts !== null) {
          if (!raisedDecisions.has(subj)) raisedDecisions.set(subj, ts)
        } else if (DEC_CLOSE_EVS.has(ev) && subj) {
          raisedDecisions.delete(subj)
        }
      }
    }
  }

  let stalled = 0
  for (const started of activeAtts.values()) {
    if (effNow - started >= stallSec) stalled += 1
  }

  const { active: fileActive, cleared: fileCleared } = readBlockedFile(blockedFile, effNow)
  const liveBlocked = new Set<string>(fileActive)
  for (const [prov, exp] of blocked.entries()) {
    if (exp > effNow && !fileCleared.has(prov)) liveBlocked.add(prov)
  }

  return {
    merges,
    open_prs_at_gate: gatePrs.size,
    round_cap_prs: capPrs.size,
    stalled_attempts: stalled,
    blocked_providers: liveBlocked.size,
    unreadable_lines: unreadable,
    oldest_waiting_on_shyam: oldestCard(decisionsFile, raisedDecisions, effNow),
  }
}

/** Format a StatusSnapshot into the single-line coordinator footer string. */
export function formatStatusLine(snap: StatusSnapshot): string {
  const oldest = snap.oldest_waiting_on_shyam
  let wait = "none"
  if (oldest && oldest.id) {
    const mins = Math.trunc(oldest.age_minutes || 0)
    const h = Math.floor(mins / 60)
    const r = mins % 60
    const age = h === 0 ? `${r}m` : r !== 0 ? `${h}h${r}m` : `${h}h`
    wait = `${oldest.id}(${age})`
  }
  return (
    `merges=${snap.merges} gate=${snap.open_prs_at_gate} round_cap=${snap.round_cap_prs} ` +
    `stalled=${snap.stalled_attempts} blocked=${snap.blocked_providers} ` +
    `waiting_shyam=${wait} unreadable=${snap.unreadable_lines}`
  )
}
